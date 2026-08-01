from django.urls import path

from . import views

urlpatterns = [
    # 材料主档
    path('materials', views.material_create, name='material-create'),
    path('materials/<int:material_id>/archive', views.material_archive, name='material-archive'),
    # 版本
    path('materials/<int:material_id>/versions', views.version_create, name='version-create'),
    path('materials/<int:material_id>/versions/list', views.material_versions, name='material-versions'),
    path('versions/<int:version_id>/submit', views.version_submit, name='version-submit'),
    path('versions/<int:version_id>/approve', views.version_approve, name='version-approve'),
    path('versions/<int:version_id>/reject', views.version_reject, name='version-reject'),
    path('versions/<int:version_id>/publish', views.version_publish, name='version-publish'),
    # 审校任务
    path('versions/<int:version_id>/tasks', views.task_assign, name='task-assign'),
    path('versions/<int:version_id>/tasks/list', views.version_tasks, name='version-tasks'),
    path('tasks/<int:task_id>/cancel', views.task_cancel, name='task-cancel'),
    # 审校意见
    path('versions/<int:version_id>/comments', views.comment_create, name='comment-create'),
    # 整改闭环
    path('comments/<int:comment_id>/rectification', views.rectification_create, name='rectification-create'),
    path('rectifications/<int:rectification_id>/update', views.rectification_update, name='rectification-update'),
    path('rectifications/<int:rectification_id>/confirm', views.rectification_confirm, name='rectification-confirm'),
    path('versions/<int:version_id>/rectifications', views.version_rectifications, name='version-rectifications'),
    # 发布 / 撤回
    path('releases/<int:release_id>/withdraw', views.release_withdraw, name='release-withdraw'),
    path('materials/<int:material_id>/current-release', views.material_current_release, name='material-current-release'),
    # 统计
    path('stats/pending-review', views.pending_review_stats, name='pending-review-stats'),
]
