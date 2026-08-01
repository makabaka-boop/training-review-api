"""URL routing for the reviewflow API (all mounted under /api/)."""
from django.urls import path

from . import views

urlpatterns = [
    # Material master
    path("materials/create", views.create_material, name="create_material"),
    path(
        "materials/<int:material_id>/archive",
        views.archive_material,
        name="archive_material",
    ),
    # Versions
    path(
        "materials/<int:material_id>/versions/create",
        views.add_version,
        name="add_version",
    ),
    path(
        "materials/<int:material_id>/versions",
        views.list_versions,
        name="list_versions",
    ),
    path("versions/<int:version_id>/submit", views.submit_version, name="submit_version"),
    path("versions/<int:version_id>/approve", views.approve_version, name="approve_version"),
    path("versions/<int:version_id>/reject", views.reject_version, name="reject_version"),
    path("versions/<int:version_id>/publish", views.publish_version, name="publish_version"),
    path("versions/<int:version_id>/withdraw", views.withdraw_version, name="withdraw_version"),
    # Review comments
    path(
        "versions/<int:version_id>/reviews",
        views.add_review_comment,
        name="add_review_comment",
    ),
    # Review tasks
    path(
        "versions/<int:version_id>/tasks/assign",
        views.assign_review_task,
        name="assign_review_task",
    ),
    path(
        "versions/<int:version_id>/tasks",
        views.list_review_tasks,
        name="list_review_tasks",
    ),
    path("tasks/<int:task_id>/cancel", views.cancel_review_task, name="cancel_review_task"),
    # Rectification closed-loop
    path(
        "comments/<int:comment_id>/rectification",
        views.create_rectification,
        name="create_rectification",
    ),
    path(
        "rectifications/<int:rectification_id>/update",
        views.update_rectification,
        name="update_rectification",
    ),
    path(
        "rectifications/<int:rectification_id>/confirm",
        views.confirm_rectification,
        name="confirm_rectification",
    ),
    path(
        "versions/<int:version_id>/rectifications",
        views.list_rectifications,
        name="list_rectifications",
    ),
    # Queries / reports
    path("publications/active", views.active_publications, name="active_publications"),
    path("stats/pending-reviews", views.pending_review_stats, name="pending_review_stats"),
]
