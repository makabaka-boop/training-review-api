"""Data models for the training material review workflow.

Five core models:
  * Material       - the master record for a training material.
  * VersionDraft   - a versioned draft that moves through the review state
                     machine (draft -> under_review -> approved -> published
                     -> withdrawn).
  * ReviewComment  - a single reviewer's opinion attached to a version.
  * PublishRecord  - an entry in the publish ledger for a version.
  * WithdrawRecord - a record of a published version being withdrawn.

Plus a review-task assignment model:
  * ReviewTask     - a review responsibility assigned to a reviewer for a
                     version (pending -> submitted, or cancelled).

The status transition rules themselves live in ``reviewflow.state_machine``;
the models only declare the allowed enum values and lightweight helpers.
"""
from django.db import models


class VersionStatus(models.TextChoices):
    """Allowed lifecycle states for a version draft."""

    DRAFT = "draft", "Draft"
    UNDER_REVIEW = "under_review", "Under Review"
    APPROVED = "approved", "Approved"
    PUBLISHED = "published", "Published"
    WITHDRAWN = "withdrawn", "Withdrawn"


class ReviewConclusion(models.TextChoices):
    """Conclusion recorded on a review comment."""

    APPROVE = "approve", "Approve"
    REJECT = "reject", "Reject"
    NEUTRAL = "neutral", "Neutral / Comment only"


class ReviewTaskStatus(models.TextChoices):
    """Lifecycle states for an assigned review task."""

    PENDING = "pending", "Pending"
    SUBMITTED = "submitted", "Submitted"
    CANCELLED = "cancelled", "Cancelled"


class RectificationStatus(models.TextChoices):
    """Processing states for a rectification against a changes-requested comment."""

    PENDING = "pending", "Pending"       # 待整改
    RECTIFIED = "rectified", "Rectified"  # 已整改
    REJECTED = "rejected", "Rejected"     # 已驳回


class Material(models.Model):
    """Master record for a training material (材料主档)."""

    code = models.CharField("材料编号", max_length=64, unique=True)
    title = models.CharField("标题", max_length=255)
    target_role = models.CharField("面向岗位", max_length=128)
    maintainer = models.CharField("维护人", max_length=128)
    business_line = models.CharField("业务线", max_length=128)
    is_archived = models.BooleanField("归档状态", default=False)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.code} - {self.title}"

    def to_dict(self):
        return {
            "id": self.id,
            "code": self.code,
            "title": self.title,
            "target_role": self.target_role,
            "maintainer": self.maintainer,
            "business_line": self.business_line,
            "is_archived": self.is_archived,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


class VersionDraft(models.Model):
    """A versioned draft of a material (版本草稿)."""

    material = models.ForeignKey(
        Material, related_name="versions", on_delete=models.CASCADE
    )
    version_no = models.CharField("版本号", max_length=64)
    content_summary = models.TextField("内容摘要", blank=True, default="")
    change_note = models.TextField("变更说明", blank=True, default="")
    created_at = models.DateTimeField("创建时间", auto_now_add=True)
    status = models.CharField(
        "流程状态",
        max_length=20,
        choices=VersionStatus.choices,
        default=VersionStatus.DRAFT,
    )
    # Incremented on every submit. Review tasks/comments are tagged with the
    # round they belong to so a new review round is not blocked by rejections
    # or tasks left over from an earlier round.
    review_round = models.PositiveIntegerField("送审轮次", default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["material", "version_no"],
                name="unique_version_per_material",
            )
        ]

    def __str__(self):
        return f"{self.material.code} v{self.version_no} [{self.status}]"

    def to_dict(self, include_comments=False):
        data = {
            "id": self.id,
            "material_id": self.material_id,
            "version_no": self.version_no,
            "content_summary": self.content_summary,
            "change_note": self.change_note,
            "status": self.status,
            "review_round": self.review_round,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
        if include_comments:
            data["review_comments"] = [c.to_dict() for c in self.comments.all()]
        return data


class ReviewComment(models.Model):
    """A single reviewer's opinion on a version (审校意见)."""

    version = models.ForeignKey(
        VersionDraft, related_name="comments", on_delete=models.CASCADE
    )
    task = models.ForeignKey(
        "ReviewTask",
        related_name="comments",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    reviewer = models.CharField("审校人", max_length=128)
    review_role = models.CharField("审校角色", max_length=128)
    content = models.TextField("意见内容")
    conclusion = models.CharField(
        "结论",
        max_length=20,
        choices=ReviewConclusion.choices,
        default=ReviewConclusion.NEUTRAL,
    )
    # The review round this comment was submitted in (see VersionDraft).
    round_no = models.PositiveIntegerField("送审轮次", default=0)
    submitted_at = models.DateTimeField("提交时间", auto_now_add=True)

    class Meta:
        ordering = ["submitted_at"]

    def __str__(self):
        return f"{self.reviewer} ({self.conclusion}) on version {self.version_id}"

    def to_dict(self):
        return {
            "id": self.id,
            "version_id": self.version_id,
            "task_id": self.task_id,
            "reviewer": self.reviewer,
            "review_role": self.review_role,
            "content": self.content,
            "conclusion": self.conclusion,
            "round_no": self.round_no,
            "submitted_at": self.submitted_at.isoformat()
            if self.submitted_at
            else None,
        }


class PublishRecord(models.Model):
    """An entry in the publish ledger for a version (发布流水)."""

    version = models.ForeignKey(
        VersionDraft, related_name="publish_records", on_delete=models.CASCADE
    )
    published_at = models.DateTimeField("发布时间", auto_now_add=True)
    scope = models.CharField("发布范围", max_length=255)
    note = models.TextField("发布说明", blank=True, default="")
    is_active = models.BooleanField("是否仍然有效", default=True)

    class Meta:
        ordering = ["-published_at"]

    def __str__(self):
        active = "active" if self.is_active else "inactive"
        return f"Publish of version {self.version_id} ({active})"

    def to_dict(self):
        return {
            "id": self.id,
            "version_id": self.version_id,
            "published_at": self.published_at.isoformat()
            if self.published_at
            else None,
            "scope": self.scope,
            "note": self.note,
            "is_active": self.is_active,
        }


class WithdrawRecord(models.Model):
    """A record of a published version being withdrawn (撤回记录)."""

    version = models.ForeignKey(
        VersionDraft, related_name="withdraw_records", on_delete=models.CASCADE
    )
    publish_record = models.ForeignKey(
        PublishRecord,
        related_name="withdraw_records",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    withdrawn_by = models.CharField("撤回人", max_length=128)
    reason = models.TextField("撤回原因")
    withdrawn_at = models.DateTimeField("撤回时间", auto_now_add=True)
    impact_note = models.TextField("影响说明", blank=True, default="")

    class Meta:
        ordering = ["-withdrawn_at"]

    def __str__(self):
        return f"Withdraw of version {self.version_id} by {self.withdrawn_by}"

    def to_dict(self):
        return {
            "id": self.id,
            "version_id": self.version_id,
            "publish_record_id": self.publish_record_id,
            "withdrawn_by": self.withdrawn_by,
            "reason": self.reason,
            "withdrawn_at": self.withdrawn_at.isoformat()
            if self.withdrawn_at
            else None,
            "impact_note": self.impact_note,
        }


class ReviewTask(models.Model):
    """A review responsibility assigned to a reviewer for a version (审校任务).

    Assigned only after a version has been submitted for review. A task is
    ``pending`` until its assignee submits a review comment (which flips it to
    ``submitted``), or it is ``cancelled`` (e.g. when the version is rejected
    or the assignment is retracted). Cancelled tasks no longer block approval.
    """

    version = models.ForeignKey(
        VersionDraft, related_name="review_tasks", on_delete=models.CASCADE
    )
    reviewer = models.CharField("审校人", max_length=128)
    review_role = models.CharField("审校角色", max_length=128)
    due_at = models.DateTimeField("截止时间", null=True, blank=True)
    status = models.CharField(
        "任务状态",
        max_length=20,
        choices=ReviewTaskStatus.choices,
        default=ReviewTaskStatus.PENDING,
    )
    completed_at = models.DateTimeField("完成时间", null=True, blank=True)
    # The review round this task was assigned in (see VersionDraft).
    round_no = models.PositiveIntegerField("送审轮次", default=0)
    assigned_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["assigned_at"]

    def __str__(self):
        return f"Task for {self.reviewer} on version {self.version_id} [{self.status}]"

    def to_dict(self):
        return {
            "id": self.id,
            "version_id": self.version_id,
            "reviewer": self.reviewer,
            "review_role": self.review_role,
            "due_at": self.due_at.isoformat() if self.due_at else None,
            "status": self.status,
            "round_no": self.round_no,
            "completed_at": self.completed_at.isoformat()
            if self.completed_at
            else None,
            "assigned_at": self.assigned_at.isoformat()
            if self.assigned_at
            else None,
        }


class RectificationRecord(models.Model):
    """Tracks the maintainer's rectification of a changes-requested comment
    and the reviewer's confirmation of that rectification (审校整改闭环).

    Exactly one record per changes-requested review comment (OneToOne). A
    comment's rectification is "closed" (闭环) only when its status is
    ``rectified`` AND the reviewer has confirmed it. Records are never deleted,
    so history is preserved for traceability.
    """

    comment = models.OneToOneField(
        ReviewComment, related_name="rectification", on_delete=models.CASCADE
    )
    # Denormalized FK to the version for cheap querying/gating.
    version = models.ForeignKey(
        VersionDraft, related_name="rectifications", on_delete=models.CASCADE
    )
    description = models.TextField("整改说明", blank=True, default="")
    rectifier = models.CharField("整改人", max_length=128, blank=True, default="")
    rectified_at = models.DateTimeField("整改时间", null=True, blank=True)
    status = models.CharField(
        "处理状态",
        max_length=20,
        choices=RectificationStatus.choices,
        default=RectificationStatus.PENDING,
    )
    is_confirmed = models.BooleanField("审校人已确认", default=False)
    confirmed_by = models.CharField("确认人", max_length=128, blank=True, default="")
    confirmed_at = models.DateTimeField("确认时间", null=True, blank=True)
    round_no = models.PositiveIntegerField("送审轮次", default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["created_at"]

    def __str__(self):
        return f"Rectification of comment {self.comment_id} [{self.status}]"

    @property
    def is_closed(self):
        """A rectification is closed when rectified and confirmed."""
        return self.status == RectificationStatus.RECTIFIED and self.is_confirmed

    def to_dict(self):
        return {
            "id": self.id,
            "comment_id": self.comment_id,
            "version_id": self.version_id,
            "description": self.description,
            "rectifier": self.rectifier,
            "rectified_at": self.rectified_at.isoformat()
            if self.rectified_at
            else None,
            "status": self.status,
            "is_confirmed": self.is_confirmed,
            "confirmed_by": self.confirmed_by,
            "confirmed_at": self.confirmed_at.isoformat()
            if self.confirmed_at
            else None,
            "round_no": self.round_no,
            "is_closed": self.is_closed,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
