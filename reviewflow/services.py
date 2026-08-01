"""Service layer: all business logic and state transitions live here.

Views stay thin — they parse input, call a service function, and serialize the
result. Every mutation that changes a version's status goes through
``state_machine.next_status`` so the transition rules are enforced in one
place.
"""
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from . import state_machine
from .errors import ConflictError, NotFoundError, ValidationError
from .models import (
    Material,
    PublishRecord,
    ReviewComment,
    ReviewConclusion,
    RectificationRecord,
    RectificationStatus,
    ReviewTask,
    ReviewTaskStatus,
    VersionDraft,
    VersionStatus,
    WithdrawRecord,
)


# --- helpers --------------------------------------------------------------


def _require(data, field):
    value = data.get(field)
    if value is None or (isinstance(value, str) and value.strip() == ""):
        raise ValidationError(f"Field '{field}' is required.", details={"field": field})
    return value


def get_material(material_id):
    try:
        return Material.objects.get(pk=material_id)
    except Material.DoesNotExist:
        raise NotFoundError(f"Material {material_id} not found.")


def get_version(version_id):
    try:
        return VersionDraft.objects.select_related("material").get(pk=version_id)
    except VersionDraft.DoesNotExist:
        raise NotFoundError(f"Version {version_id} not found.")


def get_task(task_id):
    try:
        return ReviewTask.objects.select_related("version").get(pk=task_id)
    except ReviewTask.DoesNotExist:
        raise NotFoundError(f"Review task {task_id} not found.")


def get_comment(comment_id):
    try:
        return ReviewComment.objects.select_related("version").get(pk=comment_id)
    except ReviewComment.DoesNotExist:
        raise NotFoundError(f"Review comment {comment_id} not found.")


def get_rectification(rectification_id):
    try:
        return RectificationRecord.objects.select_related("comment", "version").get(
            pk=rectification_id
        )
    except RectificationRecord.DoesNotExist:
        raise NotFoundError(f"Rectification {rectification_id} not found.")


# --- material master ------------------------------------------------------


def create_material(data):
    # All descriptive fields of the master record are mandatory.
    code = _require(data, "code")
    title = _require(data, "title")
    target_role = _require(data, "target_role")
    maintainer = _require(data, "maintainer")
    business_line = _require(data, "business_line")
    # A freshly created material is always active; archival is a separate,
    # explicit action via archive_material(). Any client-supplied
    # is_archived value is ignored on creation.
    try:
        with transaction.atomic():
            material = Material.objects.create(
                code=code,
                title=title,
                target_role=target_role,
                maintainer=maintainer,
                business_line=business_line,
                is_archived=False,
            )
    except IntegrityError:
        raise ConflictError(f"Material code '{code}' already exists.")
    return material


def archive_material(material_id):
    material = get_material(material_id)
    if material.is_archived:
        raise ConflictError(f"Material {material_id} is already archived.")
    material.is_archived = True
    material.save(update_fields=["is_archived", "updated_at"])
    return material


# --- versions -------------------------------------------------------------


def add_version(material_id, data):
    material = get_material(material_id)
    if material.is_archived:
        raise ConflictError(
            f"Cannot add a version to archived material {material_id}."
        )
    version_no = _require(data, "version_no")
    try:
        with transaction.atomic():
            version = VersionDraft.objects.create(
                material=material,
                version_no=version_no,
                content_summary=data.get("content_summary", ""),
                change_note=data.get("change_note", ""),
                status=VersionStatus.DRAFT,
            )
    except IntegrityError:
        raise ConflictError(
            f"Version '{version_no}' already exists for material {material_id}."
        )
    return version


def _apply_transition(version, action):
    """Compute and persist the next status for ``version``."""
    new_status = state_machine.next_status(version.status, action)
    version.status = new_status
    version.save(update_fields=["status", "updated_at"])
    return version


def submit_version(version_id):
    version = get_version(version_id)
    # Before re-submitting, every changes-requested comment from the round that
    # just finished must be closed (rectified + confirmed). On the very first
    # submission review_round is 0, so there are no prior comments to gate.
    open_issues = _open_rectification_issues(version)
    if open_issues:
        raise ConflictError(
            f"Cannot resubmit: {len(open_issues)} changes-requested comment(s) "
            "are not yet rectified and confirmed.",
            details={"open_rectification_comments": open_issues},
        )
    # A new review round begins on every submission. Comments/tasks are tagged
    # with this round so leftovers from earlier rounds never block approval.
    version.review_round += 1
    version.save(update_fields=["review_round", "updated_at"])
    return _apply_transition(version, "submit")


def approve_version(version_id):
    version = get_version(version_id)
    current_round = version.review_round
    # Business rule 1: every non-cancelled review task in the CURRENT round
    # must be completed (i.e. submitted) before the version can be approved.
    outstanding = version.review_tasks.filter(
        status=ReviewTaskStatus.PENDING, round_no=current_round
    ).count()
    if outstanding:
        raise ConflictError(
            f"Cannot approve: {outstanding} review task(s) are still pending.",
            details={"pending_tasks": outstanding},
        )
    # Business rule 2: every changes-requested comment in the CURRENT round
    # must have a closed rectification (rectified + confirmed). An unrectified
    # or unconfirmed "需修改" comment blocks approval. Earlier rounds do not
    # count because comments are tagged by round.
    open_issues = _open_rectification_issues(version)
    if open_issues:
        raise ConflictError(
            f"Cannot approve: {len(open_issues)} changes-requested comment(s) "
            "are not yet rectified and confirmed.",
            details={"open_rectification_comments": open_issues},
        )
    return _apply_transition(version, "approve")


def reject_version(version_id, data=None):
    """Reject a version under review (or an approved one) back to draft.

    Any still-pending review tasks from this review round are auto-cancelled,
    so a fresh set of assignees can be assigned after the version is
    resubmitted. An optional reviewer note is attached as a rejecting comment.
    """
    version = get_version(version_id)
    data = data or {}
    with transaction.atomic():
        _apply_transition(version, "reject")
        version.review_tasks.filter(status=ReviewTaskStatus.PENDING).update(
            status=ReviewTaskStatus.CANCELLED, updated_at=timezone.now()
        )
        reviewer = data.get("reviewer")
        if reviewer:
            ReviewComment.objects.create(
                version=version,
                reviewer=reviewer,
                review_role=data.get("review_role", ""),
                content=data.get("content", "Rejected."),
                conclusion=ReviewConclusion.REJECT,
                round_no=version.review_round,
            )
    return version


# --- review comments ------------------------------------------------------


def add_review_comment(version_id, data):
    version = get_version(version_id)
    # A review comment always belongs to a review round: the version must be
    # under review (not still a draft, and not already approved/published).
    if version.status != VersionStatus.UNDER_REVIEW:
        raise ConflictError(
            "Review comments can only be submitted while a version is "
            f"'under_review' (current: '{version.status}')."
        )
    reviewer = _require(data, "reviewer")
    content = _require(data, "content")
    conclusion = data.get("conclusion", ReviewConclusion.NEUTRAL)
    valid = {c for c, _ in ReviewConclusion.choices}
    if conclusion not in valid:
        raise ValidationError(
            f"Invalid conclusion '{conclusion}'.",
            details={"allowed": sorted(valid)},
        )

    # Every review comment must be tied to an assigned review task; submitting
    # the comment marks that task as completed (submitted).
    task_id = data.get("task_id")
    if task_id is None:
        raise ValidationError(
            "Field 'task_id' is required: a review comment must be linked to "
            "an assigned review task.",
            details={"field": "task_id"},
        )
    task = get_task(task_id)
    if task.version_id != version.id:
        raise ValidationError(
            f"Task {task_id} does not belong to version {version_id}.",
            details={"task_id": task_id, "version_id": version_id},
        )
    if task.status == ReviewTaskStatus.CANCELLED:
        raise ConflictError(f"Review task {task_id} has been cancelled.")

    with transaction.atomic():
        comment = ReviewComment.objects.create(
            version=version,
            task=task,
            reviewer=reviewer,
            review_role=data.get("review_role", ""),
            content=content,
            conclusion=conclusion,
            round_no=version.review_round,
        )
        if task.status != ReviewTaskStatus.SUBMITTED:
            task.status = ReviewTaskStatus.SUBMITTED
            task.completed_at = timezone.now()
            task.save(update_fields=["status", "completed_at", "updated_at"])
    return comment


# --- review tasks ---------------------------------------------------------


def assign_review_task(version_id, data):
    """Assign a review task to a reviewer for a submitted version."""
    version = get_version(version_id)
    if version.status != VersionStatus.UNDER_REVIEW:
        raise ConflictError(
            "Review tasks can only be assigned to a version that is under "
            f"review (current: '{version.status}'). Submit it first."
        )
    reviewer = _require(data, "reviewer")
    due_at = None
    raw_due = data.get("due_at")
    if raw_due:
        due_at = parse_datetime(raw_due)
        if due_at is None:
            raise ValidationError(
                "Field 'due_at' must be an ISO-8601 datetime.",
                details={"field": "due_at", "value": raw_due},
            )
    task = ReviewTask.objects.create(
        version=version,
        reviewer=reviewer,
        review_role=data.get("review_role", ""),
        due_at=due_at,
        status=ReviewTaskStatus.PENDING,
        round_no=version.review_round,
    )
    return task


def cancel_review_task(task_id):
    """Cancel a review task so it no longer blocks approval."""
    task = get_task(task_id)
    if task.status == ReviewTaskStatus.CANCELLED:
        raise ConflictError(f"Review task {task_id} is already cancelled.")
    if task.status == ReviewTaskStatus.SUBMITTED:
        raise ConflictError(
            f"Review task {task_id} is already submitted and cannot be cancelled."
        )
    task.status = ReviewTaskStatus.CANCELLED
    task.save(update_fields=["status", "updated_at"])
    return task


def list_review_tasks(version_id):
    """Return all review tasks for a version."""
    version = get_version(version_id)
    return version, list(version.review_tasks.all())


# --- rectification closed-loop --------------------------------------------

# The "changes-requested" review comment is modeled by the ``reject`` conclusion
# (结论=reject 表示"需修改"). Each such comment needs a rectification record that
# reaches closure (rectified + confirmed) before the version can be resubmitted
# or approved.
CHANGES_REQUESTED = ReviewConclusion.REJECT


def create_rectification(comment_id, data):
    """Create the rectification record for a changes-requested comment."""
    comment = get_comment(comment_id)
    if comment.conclusion != CHANGES_REQUESTED:
        raise ConflictError(
            "Rectification is only applicable to a changes-requested "
            f"(conclusion='{CHANGES_REQUESTED}') review comment.",
            details={"comment_id": comment_id, "conclusion": comment.conclusion},
        )
    if hasattr(comment, "rectification"):
        raise ConflictError(
            f"Comment {comment_id} already has a rectification record.",
            details={"rectification_id": comment.rectification.id},
        )
    status = data.get("status", RectificationStatus.PENDING)
    _validate_rectification_status(status)
    rectified_at = _parse_optional_dt(data, "rectified_at")
    record = RectificationRecord.objects.create(
        comment=comment,
        version=comment.version,
        description=data.get("description", ""),
        rectifier=data.get("rectifier", ""),
        rectified_at=rectified_at
        or (timezone.now() if status == RectificationStatus.RECTIFIED else None),
        status=status,
        round_no=comment.round_no,
    )
    return record


def update_rectification(rectification_id, data):
    """Maintainer updates rectification content/status.

    Any content change re-opens confirmation: updating resets ``is_confirmed``
    so the reviewer must confirm the latest rectification.
    """
    record = get_rectification(rectification_id)
    if "description" in data:
        record.description = data["description"]
    if "rectifier" in data:
        record.rectifier = data["rectifier"]
    if "status" in data:
        _validate_rectification_status(data["status"])
        record.status = data["status"]
    if "rectified_at" in data:
        record.rectified_at = _parse_optional_dt(data, "rectified_at")
    # Stamp rectified_at automatically when moving to 'rectified' without one.
    if record.status == RectificationStatus.RECTIFIED and record.rectified_at is None:
        record.rectified_at = timezone.now()
    # A fresh maintainer update invalidates any prior reviewer confirmation.
    record.is_confirmed = False
    record.confirmed_by = ""
    record.confirmed_at = None
    record.save()
    return record


def confirm_rectification(rectification_id, data):
    """Reviewer confirms a rectification. Only 'rectified' records can close."""
    record = get_rectification(rectification_id)
    if record.status != RectificationStatus.RECTIFIED:
        raise ConflictError(
            "Only a 'rectified' rectification can be confirmed "
            f"(current: '{record.status}').",
            details={"status": record.status},
        )
    record.is_confirmed = True
    record.confirmed_by = data.get("confirmed_by", "")
    record.confirmed_at = timezone.now()
    record.save(
        update_fields=["is_confirmed", "confirmed_by", "confirmed_at", "updated_at"]
    )
    return record


def list_rectifications(version_id):
    """Return all rectification records for a version (history preserved)."""
    version = get_version(version_id)
    records = version.rectifications.select_related("comment").all()
    return version, list(records)


def _validate_rectification_status(status):
    valid = {s for s, _ in RectificationStatus.choices}
    if status not in valid:
        raise ValidationError(
            f"Invalid rectification status '{status}'.",
            details={"allowed": sorted(valid)},
        )


def _parse_optional_dt(data, field):
    raw = data.get(field)
    if not raw:
        return None
    value = parse_datetime(raw)
    if value is None:
        raise ValidationError(
            f"Field '{field}' must be an ISO-8601 datetime.",
            details={"field": field, "value": raw},
        )
    return value


def _open_rectification_issues(version):
    """Return the changes-requested comments in the CURRENT round that are not
    yet closed (missing a rectification, or not rectified+confirmed)."""
    current_round = version.review_round
    open_issues = []
    comments = version.comments.filter(
        conclusion=CHANGES_REQUESTED, round_no=current_round
    ).select_related("rectification")
    for comment in comments:
        rectification = getattr(comment, "rectification", None)
        if rectification is None or not rectification.is_closed:
            open_issues.append(comment.id)
    return open_issues


# --- publish / withdraw ---------------------------------------------------


def publish_version(version_id, data):
    version = get_version(version_id)
    scope = _require(data, "scope")
    with transaction.atomic():
        # next_status enforces "only approved can be published".
        _apply_transition(version, "publish")
        # Any previously active publish record for this material becomes stale.
        PublishRecord.objects.filter(
            version__material_id=version.material_id, is_active=True
        ).update(is_active=False)
        record = PublishRecord.objects.create(
            version=version,
            scope=scope,
            note=data.get("note", ""),
            is_active=True,
        )
    return record


def withdraw_version(version_id, data):
    version = get_version(version_id)
    withdrawn_by = _require(data, "withdrawn_by")
    reason = _require(data, "reason")
    with transaction.atomic():
        # next_status enforces "only published can be withdrawn".
        _apply_transition(version, "withdraw")
        active_record = (
            PublishRecord.objects.filter(version=version, is_active=True)
            .order_by("-published_at")
            .first()
        )
        if active_record:
            active_record.is_active = False
            active_record.save(update_fields=["is_active"])
        record = WithdrawRecord.objects.create(
            version=version,
            publish_record=active_record,
            withdrawn_by=withdrawn_by,
            reason=reason,
            impact_note=data.get("impact_note", ""),
        )
    return record


# --- queries --------------------------------------------------------------


def list_versions_with_history(material_id):
    """Return all versions of a material plus their review comments/tasks."""
    material = get_material(material_id)
    versions = material.versions.all().prefetch_related(
        "comments",
        "comments__rectification",
        "publish_records",
        "withdraw_records",
        "review_tasks",
        "rectifications",
    )
    result = []
    for version in versions:
        item = version.to_dict(include_comments=True)
        item["review_summary"] = _summarize_comments(version)
        item["review_tasks"] = [t.to_dict() for t in version.review_tasks.all()]
        item["task_summary"] = _summarize_tasks(version)
        item["rectifications"] = [r.to_dict() for r in version.rectifications.all()]
        item["rectification_summary"] = _summarize_rectifications(version)
        item["publish_records"] = [r.to_dict() for r in version.publish_records.all()]
        item["withdraw_records"] = [
            r.to_dict() for r in version.withdraw_records.all()
        ]
        result.append(item)
    return material, result


def _summarize_comments(version):
    """Aggregate review comments by conclusion for a version."""
    comments = list(version.comments.all())
    counts = {c: 0 for c, _ in ReviewConclusion.choices}
    for comment in comments:
        counts[comment.conclusion] = counts.get(comment.conclusion, 0) + 1
    return {
        "total": len(comments),
        "by_conclusion": counts,
        "approvals": counts.get(ReviewConclusion.APPROVE, 0),
        "rejections": counts.get(ReviewConclusion.REJECT, 0),
    }


def _summarize_tasks(version):
    """Aggregate review tasks by status for a version."""
    tasks = list(version.review_tasks.all())
    counts = {s: 0 for s, _ in ReviewTaskStatus.choices}
    for task in tasks:
        counts[task.status] = counts.get(task.status, 0) + 1
    pending = counts.get(ReviewTaskStatus.PENDING, 0)
    cancelled = counts.get(ReviewTaskStatus.CANCELLED, 0)
    submitted = counts.get(ReviewTaskStatus.SUBMITTED, 0)
    return {
        "total": len(tasks),
        "by_status": counts,
        "pending": pending,
        "submitted": submitted,
        "cancelled": cancelled,
        # True when every non-cancelled task has been submitted.
        "all_completed": pending == 0,
    }


def _summarize_rectifications(version):
    """Aggregate rectification closure for a version.

    ``open_current_round`` reflects the gating used by approve/resubmit: the
    number of changes-requested comments in the current round that are not yet
    closed. ``all_closed`` is True when that count is zero.
    """
    records = list(version.rectifications.all())
    counts = {s: 0 for s, _ in RectificationStatus.choices}
    confirmed = 0
    closed = 0
    for record in records:
        counts[record.status] = counts.get(record.status, 0) + 1
        if record.is_confirmed:
            confirmed += 1
        if record.is_closed:
            closed += 1
    open_current = _open_rectification_issues(version)
    return {
        "total": len(records),
        "by_status": counts,
        "confirmed": confirmed,
        "closed": closed,
        "open_current_round": len(open_current),
        "all_closed": len(open_current) == 0,
    }


def current_active_publications(material_id=None):
    """Return the currently effective (active) publish records.

    Optionally scoped to a single material.
    """
    qs = PublishRecord.objects.filter(
        is_active=True, version__status=VersionStatus.PUBLISHED
    ).select_related("version", "version__material")
    if material_id is not None:
        get_material(material_id)  # validates existence -> 404 if missing
        qs = qs.filter(version__material_id=material_id)
    result = []
    for record in qs.order_by("-published_at"):
        item = record.to_dict()
        item["version"] = record.version.to_dict()
        item["material"] = record.version.material.to_dict()
        result.append(item)
    return result


def pending_review_counts_by_business_line():
    """Count versions in ``under_review`` grouped by material business line."""
    rows = (
        VersionDraft.objects.filter(status=VersionStatus.UNDER_REVIEW)
        .values("material__business_line")
        .annotate(pending=Count("id"))
        .order_by("material__business_line")
    )
    return [
        {
            "business_line": row["material__business_line"],
            "pending_review": row["pending"],
        }
        for row in rows
    ]
