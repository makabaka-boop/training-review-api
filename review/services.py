"""服务层：承载全部业务规则与版本状态机校验。

状态机规则：
    draft -> under_review   送审
    under_review -> draft   驳回（退回修改）
    under_review -> approved 批准
    approved -> published   发布
    published -> withdrawn  撤回
其余流转一律拒绝；已撤回（withdrawn）是终态，不能再次批准或发布。
"""
from django.db import transaction
from django.utils import timezone

from .exceptions import (
    ConflictError,
    NotFoundError,
    StateTransitionError,
    ValidationError,
)
from .models import (
    Material,
    RectificationRecord,
    ReleaseRecord,
    ReviewComment,
    ReviewTask,
    VersionDraft,
    WithdrawalRecord,
)

S = VersionDraft.Status

ALLOWED_TRANSITIONS = {
    (S.DRAFT, S.UNDER_REVIEW),
    (S.UNDER_REVIEW, S.DRAFT),
    (S.UNDER_REVIEW, S.APPROVED),
    (S.APPROVED, S.PUBLISHED),
    (S.PUBLISHED, S.WITHDRAWN),
}


def _check_transition(version, target):
    current = version.status
    if (current, target) not in ALLOWED_TRANSITIONS:
        raise StateTransitionError(
            f'版本当前状态为 {current}，不允许流转到 {target}'
        )


# ---------- 材料主档 ----------

def create_material(*, code, title, target_position, maintainer, business_line):
    if Material.objects.filter(code=code).exists():
        raise ConflictError(f'材料编号 {code} 已存在', code='duplicate_code')
    return Material.objects.create(
        code=code,
        title=title,
        target_position=target_position,
        maintainer=maintainer,
        business_line=business_line,
    )


def get_material(material_id):
    try:
        return Material.objects.get(pk=material_id)
    except Material.DoesNotExist:
        raise NotFoundError(f'材料 {material_id} 不存在')


def archive_material(material):
    if material.is_archived:
        raise ConflictError('材料已归档，不能重复归档', code='already_archived')
    material.is_archived = True
    material.save(update_fields=['is_archived'])
    return material


# ---------- 版本草稿 ----------

def create_version(material, *, version_no, content_summary, change_note=''):
    if material.is_archived:
        raise ConflictError('材料已归档，不能新增版本', code='material_archived')
    if material.versions.filter(version_no=version_no).exists():
        raise ConflictError(
            f'版本号 {version_no} 在该材料下已存在', code='duplicate_version'
        )
    return VersionDraft.objects.create(
        material=material,
        version_no=version_no,
        content_summary=content_summary,
        change_note=change_note,
    )


def get_version(version_id):
    try:
        return VersionDraft.objects.select_related('material').get(pk=version_id)
    except VersionDraft.DoesNotExist:
        raise NotFoundError(f'版本 {version_id} 不存在')


def unclosed_rectifications(version):
    """未完成闭环的 changes_requested 意见：
    无整改记录、未整改完成、或已整改但未经审校确认，均视为未闭环。"""
    qs = version.comments.filter(
        conclusion=ReviewComment.Conclusion.CHANGES_REQUESTED
    ).select_related('rectification')
    unclosed = []
    for comment in qs:
        rect = getattr(comment, 'rectification', None)
        if rect is None or not (
            rect.status == RectificationRecord.Status.RECTIFIED
            and rect.is_confirmed
        ):
            unclosed.append(comment)
    return unclosed


def _check_rectifications_closed(version):
    unclosed = unclosed_rectifications(version)
    if unclosed:
        raise ConflictError(
            f'仍有 {len(unclosed)} 条需整改意见未完成闭环确认',
            code='unclosed_rectifications',
        )


def submit_for_review(version):
    _check_transition(version, S.UNDER_REVIEW)
    _check_rectifications_closed(version)  # 重新送审前须完成整改闭环
    version.status = S.UNDER_REVIEW
    version.save(update_fields=['status'])
    return version


def approve_version(version):
    """批准：仅 under_review 可批准；所有未取消的审校任务必须已完成，
    且所有需整改意见必须已完成闭环确认。"""
    _check_transition(version, S.APPROVED)
    pending_count = version.review_tasks.filter(
        status=ReviewTask.Status.PENDING
    ).count()
    if pending_count:
        raise ConflictError(
            f'仍有 {pending_count} 个审校任务未完成，不能批准',
            code='unfinished_tasks',
        )
    _check_rectifications_closed(version)
    version.status = S.APPROVED
    version.save(update_fields=['status'])
    return version


def reject_version(version):
    """驳回：under_review 退回 draft，并自动取消该轮未完成的审校任务。"""
    _check_transition(version, S.DRAFT)
    version.review_tasks.filter(status=ReviewTask.Status.PENDING).update(
        status=ReviewTask.Status.CANCELLED
    )
    version.status = S.DRAFT
    version.save(update_fields=['status'])
    return version


# ---------- 审校任务 ----------

def assign_tasks(version, assignees):
    """为审校中版本批量指派审校任务。assignees: [{reviewer, reviewer_role, deadline}]"""
    if version.status != S.UNDER_REVIEW:
        raise StateTransitionError(
            f'版本当前状态为 {version.status}，仅审校中(under_review)版本可指派审校任务'
        )
    tasks = [
        ReviewTask(
            version=version,
            reviewer=a['reviewer'],
            reviewer_role=a['reviewer_role'],
            deadline=a['deadline'],
        )
        for a in assignees
    ]
    return ReviewTask.objects.bulk_create(tasks)


def get_task(task_id):
    try:
        return ReviewTask.objects.select_related('version').get(pk=task_id)
    except ReviewTask.DoesNotExist:
        raise NotFoundError(f'审校任务 {task_id} 不存在')


def cancel_task(task):
    if task.status != ReviewTask.Status.PENDING:
        raise ConflictError(
            f'任务当前状态为 {task.status}，仅待处理(pending)任务可取消',
            code='task_not_cancellable',
        )
    task.status = ReviewTask.Status.CANCELLED
    task.save(update_fields=['status'])
    return task


# ---------- 审校意见 ----------

@transaction.atomic
def add_comment(version, task, *, content, conclusion):
    """提交审校意见：必须关联该版本的待处理审校任务，
    提交后任务自动置为已提交并记录完成时间。"""
    if version.status != S.UNDER_REVIEW:
        raise StateTransitionError(
            f'版本当前状态为 {version.status}，仅审校中(under_review)版本可提交审校意见'
        )
    if task.version_id != version.id:
        raise ConflictError('审校任务不属于该版本', code='task_version_mismatch')
    if task.status != ReviewTask.Status.PENDING:
        raise ConflictError(
            f'任务当前状态为 {task.status}，仅待处理(pending)任务可提交意见',
            code='task_already_closed',
        )
    comment = ReviewComment.objects.create(
        version=version,
        task=task,
        reviewer=task.reviewer,
        reviewer_role=task.reviewer_role,
        content=content,
        conclusion=conclusion,
    )
    task.status = ReviewTask.Status.SUBMITTED
    task.completed_at = timezone.now()
    task.save(update_fields=['status', 'completed_at'])
    return comment


# ---------- 整改闭环 ----------

def get_comment(comment_id):
    try:
        return ReviewComment.objects.select_related('version').get(pk=comment_id)
    except ReviewComment.DoesNotExist:
        raise NotFoundError(f'审校意见 {comment_id} 不存在')


def get_rectification(rectification_id):
    try:
        return RectificationRecord.objects.select_related('comment').get(
            pk=rectification_id
        )
    except RectificationRecord.DoesNotExist:
        raise NotFoundError(f'整改记录 {rectification_id} 不存在')


def create_rectification(comment, *, handler, note):
    """为 changes_requested 意见创建整改记录，初始状态为待整改。"""
    if comment.conclusion != ReviewComment.Conclusion.CHANGES_REQUESTED:
        raise ConflictError(
            '仅"需修改"(changes_requested)结论的意见可创建整改记录',
            code='rectification_not_applicable',
        )
    if hasattr(comment, 'rectification'):
        raise ConflictError(
            '该意见已存在整改记录', code='rectification_exists'
        )
    return RectificationRecord.objects.create(
        comment=comment, handler=handler, note=note
    )


def update_rectification(rectification, *, handler=None, note=None, status=None):
    """维护人更新整改说明/整改人/状态。
    标记为已整改时记录整改时间并重置确认信息；已确认的记录不允许再修改。"""
    if rectification.is_confirmed:
        raise ConflictError(
            '整改记录已确认闭环，不能再修改', code='rectification_confirmed'
        )
    update_fields = []
    if handler is not None:
        rectification.handler = handler
        update_fields.append('handler')
    if note is not None:
        rectification.note = note
        update_fields.append('note')
    if status is not None:
        R = RectificationRecord.Status
        allowed = {
            (R.PENDING, R.RECTIFIED),
            (R.REJECTED, R.RECTIFIED),
            (R.RECTIFIED, R.RECTIFIED),  # 重复标记：刷新整改时间并重置确认
            (R.RECTIFIED, R.PENDING),
        }
        if (rectification.status, status) not in allowed:
            raise ConflictError(
                f'整改状态不允许从 {rectification.status} 流转到 {status}',
                code='invalid_rectification_transition',
            )
        rectification.status = status
        update_fields.append('status')
        if status == R.RECTIFIED:
            # 重新整改后需再次确认
            rectification.rectified_at = timezone.now()
            rectification.is_confirmed = False
            rectification.confirmed_by = ''
            rectification.confirmed_at = None
            update_fields += [
                'rectified_at', 'is_confirmed', 'confirmed_by', 'confirmed_at',
            ]
    if update_fields:
        update_fields.append('updated_at')
        rectification.save(update_fields=update_fields)
    return rectification


def confirm_rectification(rectification, *, confirmed_by, outcome):
    """审校人确认整改结果：outcome=confirm 闭环确认；outcome=reject 驳回整改。"""
    if rectification.status != RectificationRecord.Status.RECTIFIED:
        raise ConflictError(
            f'整改记录当前状态为 {rectification.status}，仅已整改(rectified)记录可确认',
            code='rectification_not_rectified',
        )
    if outcome == 'confirm':
        rectification.is_confirmed = True
        rectification.confirmed_by = confirmed_by
        rectification.confirmed_at = timezone.now()
        rectification.save(
            update_fields=[
                'is_confirmed', 'confirmed_by', 'confirmed_at', 'updated_at',
            ]
        )
    elif outcome == 'reject':
        rectification.status = RectificationRecord.Status.REJECTED
        rectification.is_confirmed = False
        rectification.confirmed_by = confirmed_by
        rectification.confirmed_at = timezone.now()
        rectification.save(
            update_fields=[
                'status', 'is_confirmed', 'confirmed_by', 'confirmed_at',
                'updated_at',
            ]
        )
    else:
        raise ValidationError("outcome 必须是 confirm 或 reject")
    return rectification


def version_rectifications(version):
    """某版本下所有 changes_requested 意见及其整改记录（保留历史用于追溯）。"""
    return (
        version.comments.filter(
            conclusion=ReviewComment.Conclusion.CHANGES_REQUESTED
        )
        .select_related('rectification')
        .order_by('submitted_at', 'id')
    )


# ---------- 发布与撤回 ----------

@transaction.atomic
def publish_version(version, *, scope, release_note=''):
    _check_transition(version, S.PUBLISHED)
    # 同一材料的旧发布流水全部失效，保证"当前有效发布版本"唯一
    ReleaseRecord.objects.filter(
        version__material=version.material, is_active=True
    ).update(is_active=False)
    release = ReleaseRecord.objects.create(
        version=version, scope=scope, release_note=release_note
    )
    version.status = S.PUBLISHED
    version.save(update_fields=['status'])
    return release


@transaction.atomic
def withdraw_release(release_id, *, withdrawn_by, reason, impact_note=''):
    try:
        release = ReleaseRecord.objects.select_related('version').get(pk=release_id)
    except ReleaseRecord.DoesNotExist:
        raise NotFoundError(f'发布记录 {release_id} 不存在')
    version = release.version
    _check_transition(version, S.WITHDRAWN)
    if not release.is_active:
        raise ConflictError('该发布记录已失效，不能撤回', code='release_inactive')
    release.is_active = False
    release.save(update_fields=['is_active'])
    withdrawal = WithdrawalRecord.objects.create(
        release=release,
        withdrawn_by=withdrawn_by,
        reason=reason,
        impact_note=impact_note,
    )
    version.status = S.WITHDRAWN
    version.save(update_fields=['status'])
    return withdrawal


# ---------- 查询 ----------

def material_versions_with_comments(material):
    return (
        material.versions.prefetch_related('comments__rectification', 'review_tasks')
        .order_by('created_at', 'id')
    )


def current_release(material):
    return (
        ReleaseRecord.objects.filter(version__material=material, is_active=True)
        .select_related('version')
        .order_by('-published_at')
        .first()
    )


def pending_review_stats():
    """按业务线统计待审（under_review）版本数量。"""
    rows = (
        VersionDraft.objects.filter(status=S.UNDER_REVIEW)
        .values('material__business_line')
        .order_by('material__business_line')
    )
    stats = {}
    for row in rows:
        line = row['material__business_line']
        stats[line] = stats.get(line, 0) + 1
    return [{'business_line': k, 'under_review_count': v} for k, v in stats.items()]
