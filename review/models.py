from django.db import models


class Material(models.Model):
    """材料主档"""

    code = models.CharField('材料编号', max_length=64, unique=True)
    title = models.CharField('标题', max_length=255)
    target_position = models.CharField('面向岗位', max_length=128)
    maintainer = models.CharField('维护人', max_length=64)
    business_line = models.CharField('业务线', max_length=64, db_index=True)
    is_archived = models.BooleanField('归档状态', default=False)
    created_at = models.DateTimeField('创建时间', auto_now_add=True)

    def __str__(self):
        return f'{self.code} {self.title}'


class VersionDraft(models.Model):
    """版本草稿"""

    class Status(models.TextChoices):
        DRAFT = 'draft', '草稿'
        UNDER_REVIEW = 'under_review', '审校中'
        APPROVED = 'approved', '已批准'
        PUBLISHED = 'published', '已发布'
        WITHDRAWN = 'withdrawn', '已撤回'

    material = models.ForeignKey(
        Material, on_delete=models.CASCADE, related_name='versions'
    )
    version_no = models.CharField('版本号', max_length=32)
    content_summary = models.TextField('内容摘要')
    change_note = models.TextField('变更说明', blank=True, default='')
    status = models.CharField(
        '流程状态', max_length=32, choices=Status.choices, default=Status.DRAFT
    )
    created_at = models.DateTimeField('创建时间', auto_now_add=True)

    class Meta:
        unique_together = ('material', 'version_no')

    def __str__(self):
        return f'{self.material.code} v{self.version_no} ({self.status})'


class ReviewTask(models.Model):
    """审校任务：版本送审后指派给审校人的处理责任。"""

    class Status(models.TextChoices):
        PENDING = 'pending', '待处理'
        SUBMITTED = 'submitted', '已提交'
        CANCELLED = 'cancelled', '已取消'

    version = models.ForeignKey(
        VersionDraft, on_delete=models.CASCADE, related_name='review_tasks'
    )
    reviewer = models.CharField('审校人', max_length=64)
    reviewer_role = models.CharField('审校角色', max_length=64)
    deadline = models.DateTimeField('截止时间')
    status = models.CharField(
        '任务状态', max_length=32, choices=Status.choices, default=Status.PENDING
    )
    completed_at = models.DateTimeField('完成时间', null=True, blank=True)
    created_at = models.DateTimeField('指派时间', auto_now_add=True)

    def __str__(self):
        return f'{self.reviewer} task on {self.version} ({self.status})'


class ReviewComment(models.Model):
    """审校意见"""

    class Conclusion(models.TextChoices):
        PASS = 'pass', '通过'
        CHANGES_REQUESTED = 'changes_requested', '需修改'
        COMMENT = 'comment', '仅意见'

    version = models.ForeignKey(
        VersionDraft, on_delete=models.CASCADE, related_name='comments'
    )
    task = models.ForeignKey(
        ReviewTask,
        on_delete=models.SET_NULL,
        related_name='comments',
        null=True,
        blank=True,
    )
    reviewer = models.CharField('审校人', max_length=64)
    reviewer_role = models.CharField('审校角色', max_length=64)
    content = models.TextField('意见内容')
    conclusion = models.CharField(
        '结论', max_length=32, choices=Conclusion.choices
    )
    submitted_at = models.DateTimeField('提交时间', auto_now_add=True)

    def __str__(self):
        return f'{self.reviewer} on {self.version}'


class RectificationRecord(models.Model):
    """整改记录：针对 changes_requested 意见的整改落实与审校确认闭环。"""

    class Status(models.TextChoices):
        PENDING = 'pending', '待整改'
        RECTIFIED = 'rectified', '已整改'
        REJECTED = 'rejected', '已驳回'

    comment = models.OneToOneField(
        ReviewComment, on_delete=models.CASCADE, related_name='rectification'
    )
    handler = models.CharField('整改人', max_length=64)
    note = models.TextField('整改说明')
    status = models.CharField(
        '处理状态', max_length=32, choices=Status.choices, default=Status.PENDING
    )
    rectified_at = models.DateTimeField('整改时间', null=True, blank=True)
    is_confirmed = models.BooleanField('是否已确认', default=False)
    confirmed_by = models.CharField('确认人', max_length=64, blank=True, default='')
    confirmed_at = models.DateTimeField('确认时间', null=True, blank=True)
    created_at = models.DateTimeField('创建时间', auto_now_add=True)
    updated_at = models.DateTimeField('更新时间', auto_now=True)

    def __str__(self):
        return f'rectification for comment {self.comment_id} ({self.status})'


class ReleaseRecord(models.Model):
    """发布流水"""

    version = models.ForeignKey(
        VersionDraft, on_delete=models.CASCADE, related_name='releases'
    )
    published_at = models.DateTimeField('发布时间', auto_now_add=True)
    scope = models.CharField('发布范围', max_length=255)
    release_note = models.TextField('发布说明', blank=True, default='')
    is_active = models.BooleanField('是否仍然有效', default=True)

    def __str__(self):
        return f'{self.version} -> {self.scope}'


class WithdrawalRecord(models.Model):
    """撤回记录"""

    release = models.ForeignKey(
        ReleaseRecord, on_delete=models.CASCADE, related_name='withdrawals'
    )
    withdrawn_by = models.CharField('撤回人', max_length=64)
    reason = models.TextField('撤回原因')
    withdrawn_at = models.DateTimeField('撤回时间', auto_now_add=True)
    impact_note = models.TextField('影响说明', blank=True, default='')

    def __str__(self):
        return f'{self.release} withdrawn by {self.withdrawn_by}'
