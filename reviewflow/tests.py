"""Layered tests for the training material review workflow.

Coverage focus (per spec):
  * illegal state transitions (submit/approve/publish out of order);
  * the three key constraints: cannot approve without submitting, cannot
    publish without approving, cannot approve again after withdraw;
  * review comment aggregation;
  * publish/withdraw ledger records;
  * unified JSON errors (including wrong HTTP method) — never HTML.
"""
import json

from django.test import Client, TestCase

from .models import (
    Material,
    PublishRecord,
    ReviewComment,
    RectificationRecord,
    RectificationStatus,
    ReviewTask,
    ReviewTaskStatus,
    VersionDraft,
    VersionStatus,
    WithdrawRecord,
)
from . import services, state_machine
from .errors import ConflictError, InvalidTransitionError, NotFoundError, ValidationError


class StateMachineUnitTests(TestCase):
    """Direct unit tests on the transition table."""

    def test_legal_transitions(self):
        self.assertEqual(
            state_machine.next_status(VersionStatus.DRAFT, "submit"),
            VersionStatus.UNDER_REVIEW,
        )
        self.assertEqual(
            state_machine.next_status(VersionStatus.UNDER_REVIEW, "approve"),
            VersionStatus.APPROVED,
        )
        self.assertEqual(
            state_machine.next_status(VersionStatus.APPROVED, "publish"),
            VersionStatus.PUBLISHED,
        )
        self.assertEqual(
            state_machine.next_status(VersionStatus.PUBLISHED, "withdraw"),
            VersionStatus.WITHDRAWN,
        )

    def test_cannot_approve_a_draft(self):
        with self.assertRaises(InvalidTransitionError):
            state_machine.next_status(VersionStatus.DRAFT, "approve")

    def test_cannot_publish_under_review(self):
        with self.assertRaises(InvalidTransitionError):
            state_machine.next_status(VersionStatus.UNDER_REVIEW, "publish")

    def test_withdrawn_is_terminal(self):
        for action in ("submit", "approve", "publish", "withdraw"):
            with self.assertRaises(InvalidTransitionError):
                state_machine.next_status(VersionStatus.WITHDRAWN, action)


class ServiceLayerTests(TestCase):
    def setUp(self):
        self.material = services.create_material(
            {
                "code": "TRN-001",
                "title": "Onboarding Guide",
                "target_role": "New Hire",
                "maintainer": "Alice",
                "business_line": "HR",
            }
        )

    def _new_version(self):
        return services.add_version(self.material.id, {"version_no": "1.0"})

    # --- three key constraints -------------------------------------------

    def test_cannot_approve_without_submitting(self):
        version = self._new_version()
        with self.assertRaises(InvalidTransitionError):
            services.approve_version(version.id)

    def test_cannot_publish_without_approving(self):
        version = self._new_version()
        services.submit_version(version.id)
        with self.assertRaises(InvalidTransitionError):
            services.publish_version(version.id, {"scope": "all"})

    def test_cannot_approve_after_withdraw(self):
        version = self._new_version()
        services.submit_version(version.id)
        services.approve_version(version.id)
        services.publish_version(version.id, {"scope": "all"})
        services.withdraw_version(
            version.id, {"withdrawn_by": "Bob", "reason": "outdated"}
        )
        version.refresh_from_db()
        self.assertEqual(version.status, VersionStatus.WITHDRAWN)
        with self.assertRaises(InvalidTransitionError):
            services.approve_version(version.id)

    # --- happy path & records --------------------------------------------

    def test_full_lifecycle_creates_records(self):
        version = self._new_version()
        services.submit_version(version.id)
        services.approve_version(version.id)
        record = services.publish_version(
            version.id, {"scope": "全公司", "note": "上线"}
        )
        self.assertTrue(PublishRecord.objects.filter(id=record.id, is_active=True).exists())

        wr = services.withdraw_version(
            version.id, {"withdrawn_by": "Carol", "reason": "错误内容"}
        )
        self.assertTrue(WithdrawRecord.objects.filter(id=wr.id).exists())
        record.refresh_from_db()
        self.assertFalse(record.is_active)
        self.assertEqual(wr.publish_record_id, record.id)

    def test_publishing_deactivates_prior_active_record(self):
        v1 = self._new_version()
        services.submit_version(v1.id)
        services.approve_version(v1.id)
        r1 = services.publish_version(v1.id, {"scope": "all"})

        v2 = services.add_version(self.material.id, {"version_no": "2.0"})
        services.submit_version(v2.id)
        services.approve_version(v2.id)
        r2 = services.publish_version(v2.id, {"scope": "all"})

        r1.refresh_from_db()
        r2.refresh_from_db()
        self.assertFalse(r1.is_active)
        self.assertTrue(r2.is_active)

    # --- review comment aggregation --------------------------------------

    def test_review_comment_aggregation(self):
        version = self._new_version()
        services.submit_version(version.id)
        # Each comment must be tied to an assigned task.
        t1 = services.assign_review_task(version.id, {"reviewer": "R1"})
        t2 = services.assign_review_task(version.id, {"reviewer": "R2"})
        t3 = services.assign_review_task(version.id, {"reviewer": "R3"})
        services.add_review_comment(
            version.id,
            {"reviewer": "R1", "review_role": "lead", "content": "ok",
             "conclusion": "approve", "task_id": t1.id},
        )
        services.add_review_comment(
            version.id,
            {"reviewer": "R2", "review_role": "peer", "content": "issue",
             "conclusion": "reject", "task_id": t2.id},
        )
        services.add_review_comment(
            version.id,
            {"reviewer": "R3", "review_role": "peer", "content": "note",
             "conclusion": "neutral", "task_id": t3.id},
        )
        _material, versions = services.list_versions_with_history(self.material.id)
        summary = versions[0]["review_summary"]
        self.assertEqual(summary["total"], 3)
        self.assertEqual(summary["approvals"], 1)
        self.assertEqual(summary["rejections"], 1)

    def test_comment_requires_task_link(self):
        version = self._new_version()
        services.submit_version(version.id)
        with self.assertRaises(ValidationError):
            services.add_review_comment(
                version.id, {"reviewer": "R1", "content": "no task"}
            )

    def test_comment_rejected_while_draft(self):
        version = self._new_version()  # still draft, not submitted
        with self.assertRaises(ConflictError):
            services.add_review_comment(
                version.id, {"reviewer": "R1", "content": "x", "task_id": 1}
            )

    def test_reject_returns_version_to_draft(self):
        version = self._new_version()
        services.submit_version(version.id)
        services.reject_version(
            version.id, {"reviewer": "R1", "content": "redo"}
        )
        version.refresh_from_db()
        self.assertEqual(version.status, VersionStatus.DRAFT)
        self.assertEqual(ReviewComment.objects.filter(version=version).count(), 1)

    # --- guards ----------------------------------------------------------

    def test_duplicate_material_code_conflicts(self):
        with self.assertRaises(ConflictError):
            services.create_material(
                {
                    "code": "TRN-001",
                    "title": "dup",
                    "target_role": "New Hire",
                    "maintainer": "Alice",
                    "business_line": "HR",
                }
            )

    def test_all_master_fields_are_required(self):
        for missing in ("code", "title", "target_role", "maintainer", "business_line"):
            payload = {
                "code": "X",
                "title": "T",
                "target_role": "R",
                "maintainer": "M",
                "business_line": "B",
            }
            payload.pop(missing)
            with self.assertRaises(ValidationError):
                services.create_material(payload)

    def test_new_material_is_never_created_archived(self):
        # A client-supplied is_archived=True must be ignored on creation.
        material = services.create_material(
            {
                "code": "TRN-ARCH",
                "title": "T",
                "target_role": "R",
                "maintainer": "M",
                "business_line": "B",
                "is_archived": True,
            }
        )
        self.assertFalse(material.is_archived)

    def test_add_version_to_archived_material_conflicts(self):
        services.archive_material(self.material.id)
        with self.assertRaises(ConflictError):
            services.add_version(self.material.id, {"version_no": "9.9"})

    def test_missing_material_raises_not_found(self):
        with self.assertRaises(NotFoundError):
            services.get_material(99999)

    def test_pending_counts_by_business_line(self):
        v = self._new_version()
        services.submit_version(v.id)
        stats = services.pending_review_counts_by_business_line()
        self.assertEqual(stats, [{"business_line": "HR", "pending_review": 1}])


class ReviewTaskServiceTests(TestCase):
    """Tests for the review-task assignment & processing module."""

    def setUp(self):
        self.material = services.create_material(
            {
                "code": "TRN-T",
                "title": "T",
                "target_role": "R",
                "maintainer": "M",
                "business_line": "Ops",
            }
        )
        self.version = services.add_version(self.material.id, {"version_no": "1.0"})

    def _submit(self):
        services.submit_version(self.version.id)

    # --- assignment guards -----------------------------------------------

    def test_cannot_assign_before_submit(self):
        with self.assertRaises(ConflictError):
            services.assign_review_task(self.version.id, {"reviewer": "R1"})

    def test_assign_multiple_reviewers(self):
        self._submit()
        t1 = services.assign_review_task(
            self.version.id, {"reviewer": "R1", "review_role": "lead"}
        )
        t2 = services.assign_review_task(
            self.version.id,
            {"reviewer": "R2", "review_role": "peer", "due_at": "2026-09-01T10:00:00Z"},
        )
        self.assertEqual(t1.status, ReviewTaskStatus.PENDING)
        self.assertIsNotNone(t2.due_at)
        self.assertEqual(self.version.review_tasks.count(), 2)

    def test_invalid_due_at_rejected(self):
        self._submit()
        with self.assertRaises(ValidationError):
            services.assign_review_task(
                self.version.id, {"reviewer": "R1", "due_at": "not-a-date"}
            )

    # --- comment completes task ------------------------------------------

    def test_comment_marks_task_submitted(self):
        self._submit()
        task = services.assign_review_task(self.version.id, {"reviewer": "R1"})
        services.add_review_comment(
            self.version.id,
            {"reviewer": "R1", "content": "ok", "conclusion": "approve", "task_id": task.id},
        )
        task.refresh_from_db()
        self.assertEqual(task.status, ReviewTaskStatus.SUBMITTED)
        self.assertIsNotNone(task.completed_at)

    def test_comment_task_must_belong_to_version(self):
        self._submit()
        other = services.add_version(self.material.id, {"version_no": "2.0"})
        services.submit_version(other.id)
        task = services.assign_review_task(other.id, {"reviewer": "R1"})
        with self.assertRaises(ValidationError):
            services.add_review_comment(
                self.version.id,
                {"reviewer": "R1", "content": "x", "task_id": task.id},
            )

    def test_comment_on_cancelled_task_conflicts(self):
        self._submit()
        task = services.assign_review_task(self.version.id, {"reviewer": "R1"})
        services.cancel_review_task(task.id)
        with self.assertRaises(ConflictError):
            services.add_review_comment(
                self.version.id,
                {"reviewer": "R1", "content": "x", "task_id": task.id},
            )

    # --- approval gating --------------------------------------------------

    def test_cannot_approve_with_pending_task(self):
        self._submit()
        services.assign_review_task(self.version.id, {"reviewer": "R1"})
        with self.assertRaises(ConflictError):
            services.approve_version(self.version.id)

    def test_can_approve_once_all_tasks_submitted(self):
        self._submit()
        task = services.assign_review_task(self.version.id, {"reviewer": "R1"})
        services.add_review_comment(
            self.version.id,
            {"reviewer": "R1", "content": "ok", "conclusion": "approve", "task_id": task.id},
        )
        version = services.approve_version(self.version.id)
        self.assertEqual(version.status, VersionStatus.APPROVED)

    def test_cancelled_task_does_not_block_approval(self):
        self._submit()
        done = services.assign_review_task(self.version.id, {"reviewer": "R1"})
        skip = services.assign_review_task(self.version.id, {"reviewer": "R2"})
        services.add_review_comment(
            self.version.id,
            {"reviewer": "R1", "content": "ok", "conclusion": "approve", "task_id": done.id},
        )
        services.cancel_review_task(skip.id)
        version = services.approve_version(self.version.id)
        self.assertEqual(version.status, VersionStatus.APPROVED)

    def test_rework_comment_still_blocks_approval(self):
        # All tasks done, but a reject comment requires changes.
        self._submit()
        task = services.assign_review_task(self.version.id, {"reviewer": "R1"})
        services.add_review_comment(
            self.version.id,
            {"reviewer": "R1", "content": "fix", "conclusion": "reject", "task_id": task.id},
        )
        with self.assertRaises(ConflictError):
            services.approve_version(self.version.id)

    # --- reject cancels unfinished tasks; re-submit re-assigns ------------

    def test_reject_cancels_pending_tasks_and_reassign(self):
        self._submit()
        task = services.assign_review_task(self.version.id, {"reviewer": "R1"})
        services.reject_version(self.version.id, {})
        task.refresh_from_db()
        self.assertEqual(task.status, ReviewTaskStatus.CANCELLED)
        self.version.refresh_from_db()
        self.assertEqual(self.version.status, VersionStatus.DRAFT)
        # Resubmit and assign a fresh reviewer.
        services.submit_version(self.version.id)
        new_task = services.assign_review_task(self.version.id, {"reviewer": "R2"})
        self.assertEqual(new_task.status, ReviewTaskStatus.PENDING)

    def test_rejection_from_previous_round_does_not_block_reapproval(self):
        # Round 1: assigned reviewer requests changes -> reject.
        self._submit()
        t1 = services.assign_review_task(self.version.id, {"reviewer": "R1"})
        comment = services.add_review_comment(
            self.version.id,
            {"reviewer": "R1", "content": "fix this", "conclusion": "reject", "task_id": t1.id},
        )
        # Close the changes-requested comment (rectify + confirm) so the version
        # can be resubmitted for the next round.
        rec = services.create_rectification(
            comment.id,
            {"description": "fixed", "rectifier": "M", "status": "rectified"},
        )
        services.confirm_rectification(rec.id, {"confirmed_by": "R1"})
        services.reject_version(self.version.id, {})
        self.version.refresh_from_db()
        self.assertEqual(self.version.status, VersionStatus.DRAFT)

        # Round 2: resubmit, new task, reviewer approves. The stale round-1
        # 'reject' comment must NOT block this approval.
        services.submit_version(self.version.id)
        t2 = services.assign_review_task(self.version.id, {"reviewer": "R1"})
        services.add_review_comment(
            self.version.id,
            {"reviewer": "R1", "content": "looks good", "conclusion": "approve", "task_id": t2.id},
        )
        version = services.approve_version(self.version.id)
        self.assertEqual(version.status, VersionStatus.APPROVED)

    def test_pending_task_from_previous_round_does_not_block(self):
        # Round 1 leaves a pending task; reject cancels it. Even if a stray
        # pending task from an old round existed, only current-round tasks gate.
        self._submit()
        services.assign_review_task(self.version.id, {"reviewer": "R1"})
        services.reject_version(self.version.id, {})
        services.submit_version(self.version.id)
        t2 = services.assign_review_task(self.version.id, {"reviewer": "R2"})
        services.add_review_comment(
            self.version.id,
            {"reviewer": "R2", "content": "ok", "conclusion": "approve", "task_id": t2.id},
        )
        version = services.approve_version(self.version.id)
        self.assertEqual(version.status, VersionStatus.APPROVED)

    def test_cannot_cancel_submitted_task(self):
        self._submit()
        task = services.assign_review_task(self.version.id, {"reviewer": "R1"})
        services.add_review_comment(
            self.version.id,
            {"reviewer": "R1", "content": "ok", "task_id": task.id},
        )
        with self.assertRaises(ConflictError):
            services.cancel_review_task(task.id)

    def test_task_summary_in_version_list(self):
        self._submit()
        done = services.assign_review_task(self.version.id, {"reviewer": "R1"})
        services.assign_review_task(self.version.id, {"reviewer": "R2"})
        services.add_review_comment(
            self.version.id,
            {"reviewer": "R1", "content": "ok", "task_id": done.id},
        )
        _m, versions = services.list_versions_with_history(self.material.id)
        summary = versions[0]["task_summary"]
        self.assertEqual(summary["total"], 2)
        self.assertEqual(summary["submitted"], 1)
        self.assertEqual(summary["pending"], 1)
        self.assertFalse(summary["all_completed"])


class RectificationServiceTests(TestCase):
    """Tests for the review-rectification closed-loop module."""

    def setUp(self):
        self.material = services.create_material(
            {
                "code": "TRN-R",
                "title": "T",
                "target_role": "R",
                "maintainer": "M",
                "business_line": "Ops",
            }
        )
        self.version = services.add_version(self.material.id, {"version_no": "1.0"})
        services.submit_version(self.version.id)
        self.task = services.assign_review_task(self.version.id, {"reviewer": "R1"})

    def _changes_requested_comment(self):
        return services.add_review_comment(
            self.version.id,
            {
                "reviewer": "R1",
                "content": "please fix",
                "conclusion": "reject",
                "task_id": self.task.id,
            },
        )

    def test_create_rectification_only_for_changes_requested(self):
        # A neutral/approve comment cannot get a rectification.
        approve = services.add_review_comment(
            self.version.id,
            {"reviewer": "R1", "content": "ok", "conclusion": "approve", "task_id": self.task.id},
        )
        with self.assertRaises(ConflictError):
            services.create_rectification(approve.id, {"description": "x"})

    def test_create_rectification_is_one_per_comment(self):
        comment = self._changes_requested_comment()
        services.create_rectification(comment.id, {"description": "first"})
        with self.assertRaises(ConflictError):
            services.create_rectification(comment.id, {"description": "dup"})

    def test_pending_rectification_blocks_approval(self):
        self._changes_requested_comment()
        # No rectification yet -> approval blocked.
        with self.assertRaises(ConflictError):
            services.approve_version(self.version.id)

    def test_rectified_but_unconfirmed_blocks_approval(self):
        comment = self._changes_requested_comment()
        services.create_rectification(
            comment.id, {"description": "done", "rectifier": "M", "status": "rectified"}
        )
        # rectified but not confirmed -> still blocked.
        with self.assertRaises(ConflictError):
            services.approve_version(self.version.id)

    def test_closed_rectification_allows_approval(self):
        comment = self._changes_requested_comment()
        rec = services.create_rectification(
            comment.id, {"description": "done", "rectifier": "M", "status": "rectified"}
        )
        services.confirm_rectification(rec.id, {"confirmed_by": "R1"})
        version = services.approve_version(self.version.id)
        self.assertEqual(version.status, VersionStatus.APPROVED)

    def test_confirm_requires_rectified_status(self):
        comment = self._changes_requested_comment()
        rec = services.create_rectification(comment.id, {"description": "wip"})  # pending
        with self.assertRaises(ConflictError):
            services.confirm_rectification(rec.id, {"confirmed_by": "R1"})

    def test_update_reopens_confirmation(self):
        comment = self._changes_requested_comment()
        rec = services.create_rectification(
            comment.id, {"description": "done", "status": "rectified"}
        )
        services.confirm_rectification(rec.id, {"confirmed_by": "R1"})
        rec.refresh_from_db()
        self.assertTrue(rec.is_confirmed)
        # A later maintainer edit invalidates the prior confirmation.
        services.update_rectification(rec.id, {"description": "changed again"})
        rec.refresh_from_db()
        self.assertFalse(rec.is_confirmed)
        # Approval blocked again until re-confirmed.
        with self.assertRaises(ConflictError):
            services.approve_version(self.version.id)

    def test_pending_rectification_blocks_resubmit(self):
        comment = self._changes_requested_comment()
        services.create_rectification(comment.id, {"description": "wip"})  # pending
        services.reject_version(self.version.id, {})
        self.version.refresh_from_db()
        self.assertEqual(self.version.status, VersionStatus.DRAFT)
        with self.assertRaises(ConflictError):
            services.submit_version(self.version.id)

    def test_closed_rectification_allows_resubmit(self):
        comment = self._changes_requested_comment()
        rec = services.create_rectification(
            comment.id, {"description": "done", "status": "rectified"}
        )
        services.confirm_rectification(rec.id, {"confirmed_by": "R1"})
        services.reject_version(self.version.id, {})
        version = services.submit_version(self.version.id)
        self.assertEqual(version.status, VersionStatus.UNDER_REVIEW)

    def test_rectification_summary_and_history_in_version_list(self):
        comment = self._changes_requested_comment()
        rec = services.create_rectification(
            comment.id, {"description": "done", "status": "rectified"}
        )
        services.confirm_rectification(rec.id, {"confirmed_by": "R1"})
        _m, versions = services.list_versions_with_history(self.material.id)
        item = versions[0]
        self.assertEqual(len(item["rectifications"]), 1)
        summary = item["rectification_summary"]
        self.assertEqual(summary["total"], 1)
        self.assertEqual(summary["closed"], 1)
        self.assertTrue(summary["all_closed"])
        self.assertTrue(item["rectifications"][0]["is_closed"])


class ApiEndpointTests(TestCase):
    def setUp(self):
        self.client = Client()

    def _create_material(self):
        resp = self.client.post(
            "/api/materials/create",
            data=json.dumps(
                {
                    "code": "TRN-100",
                    "title": "Safety",
                    "target_role": "Ops",
                    "maintainer": "Dana",
                    "business_line": "Manufacturing",
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 201)
        return resp.json()["data"]["id"]

    def _add_version(self, material_id):
        resp = self.client.post(
            f"/api/materials/{material_id}/versions/create",
            data=json.dumps({"version_no": "1.0"}),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 201)
        return resp.json()["data"]["id"]

    def test_full_lifecycle_via_http(self):
        mid = self._create_material()
        vid = self._add_version(mid)

        # cannot approve before submit -> 409 JSON
        resp = self.client.post(f"/api/versions/{vid}/approve")
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp["Content-Type"], "application/json")
        self.assertIn("error", resp.json())

        self.assertEqual(self.client.post(f"/api/versions/{vid}/submit").status_code, 200)
        # cannot publish before approve
        self.assertEqual(
            self.client.post(
                f"/api/versions/{vid}/publish",
                data=json.dumps({"scope": "all"}),
                content_type="application/json",
            ).status_code,
            409,
        )
        self.assertEqual(self.client.post(f"/api/versions/{vid}/approve").status_code, 200)
        pub = self.client.post(
            f"/api/versions/{vid}/publish",
            data=json.dumps({"scope": "all", "note": "go"}),
            content_type="application/json",
        )
        self.assertEqual(pub.status_code, 201)

        # active publications query
        active = self.client.get("/api/publications/active")
        self.assertEqual(active.status_code, 200)
        self.assertEqual(len(active.json()["data"]["active_publications"]), 1)

        # withdraw then cannot approve again
        wd = self.client.post(
            f"/api/versions/{vid}/withdraw",
            data=json.dumps({"withdrawn_by": "Eve", "reason": "bad"}),
            content_type="application/json",
        )
        self.assertEqual(wd.status_code, 201)
        self.assertEqual(self.client.post(f"/api/versions/{vid}/approve").status_code, 409)

        # active publications now empty
        active = self.client.get("/api/publications/active")
        self.assertEqual(len(active.json()["data"]["active_publications"]), 0)

    def test_list_versions_and_history(self):
        mid = self._create_material()
        vid = self._add_version(mid)
        self.client.post(f"/api/versions/{vid}/submit")
        assign = self.client.post(
            f"/api/versions/{vid}/tasks/assign",
            data=json.dumps({"reviewer": "R"}),
            content_type="application/json",
        )
        task_id = assign.json()["data"]["id"]
        self.client.post(
            f"/api/versions/{vid}/reviews",
            data=json.dumps(
                {"reviewer": "R", "content": "c", "conclusion": "approve", "task_id": task_id}
            ),
            content_type="application/json",
        )
        resp = self.client.get(f"/api/materials/{mid}/versions")
        self.assertEqual(resp.status_code, 200)
        versions = resp.json()["data"]["versions"]
        self.assertEqual(len(versions), 1)
        self.assertEqual(versions[0]["review_summary"]["approvals"], 1)
        self.assertEqual(len(versions[0]["review_comments"]), 1)

    def test_pending_review_stats_endpoint(self):
        mid = self._create_material()
        vid = self._add_version(mid)
        self.client.post(f"/api/versions/{vid}/submit")
        resp = self.client.get("/api/stats/pending-reviews")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()["data"]["pending_by_business_line"]
        self.assertEqual(data, [{"business_line": "Manufacturing", "pending_review": 1}])

    def test_review_task_endpoints_via_http(self):
        mid = self._create_material()
        vid = self._add_version(mid)
        self.client.post(f"/api/versions/{vid}/submit")

        # assign a task
        assign = self.client.post(
            f"/api/versions/{vid}/tasks/assign",
            data=json.dumps({"reviewer": "R1", "review_role": "lead"}),
            content_type="application/json",
        )
        self.assertEqual(assign.status_code, 201)
        task_id = assign.json()["data"]["id"]

        # list tasks
        listed = self.client.get(f"/api/versions/{vid}/tasks")
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(len(listed.json()["data"]["review_tasks"]), 1)

        # cannot approve while task pending
        self.assertEqual(self.client.post(f"/api/versions/{vid}/approve").status_code, 409)

        # submit comment linked to task completes it
        comment = self.client.post(
            f"/api/versions/{vid}/reviews",
            data=json.dumps(
                {"reviewer": "R1", "content": "ok", "conclusion": "approve", "task_id": task_id}
            ),
            content_type="application/json",
        )
        self.assertEqual(comment.status_code, 201)

        # now approve succeeds
        self.assertEqual(self.client.post(f"/api/versions/{vid}/approve").status_code, 200)

        # version list carries task_summary
        vlist = self.client.get(f"/api/materials/{mid}/versions")
        summary = vlist.json()["data"]["versions"][0]["task_summary"]
        self.assertEqual(summary["submitted"], 1)
        self.assertTrue(summary["all_completed"])

    def test_cancel_task_endpoint(self):
        mid = self._create_material()
        vid = self._add_version(mid)
        self.client.post(f"/api/versions/{vid}/submit")
        assign = self.client.post(
            f"/api/versions/{vid}/tasks/assign",
            data=json.dumps({"reviewer": "R1"}),
            content_type="application/json",
        )
        task_id = assign.json()["data"]["id"]
        cancel = self.client.post(f"/api/tasks/{task_id}/cancel")
        self.assertEqual(cancel.status_code, 200)
        self.assertEqual(cancel.json()["data"]["status"], "cancelled")
        # cancelled task no longer blocks approval
        self.assertEqual(self.client.post(f"/api/versions/{vid}/approve").status_code, 200)

    def test_rectification_endpoints_via_http(self):
        mid = self._create_material()
        vid = self._add_version(mid)
        self.client.post(f"/api/versions/{vid}/submit")
        assign = self.client.post(
            f"/api/versions/{vid}/tasks/assign",
            data=json.dumps({"reviewer": "R1"}),
            content_type="application/json",
        )
        task_id = assign.json()["data"]["id"]
        # changes-requested comment
        comment = self.client.post(
            f"/api/versions/{vid}/reviews",
            data=json.dumps(
                {"reviewer": "R1", "content": "fix", "conclusion": "reject", "task_id": task_id}
            ),
            content_type="application/json",
        )
        comment_id = comment.json()["data"]["id"]

        # pending rectification blocks approval
        self.assertEqual(self.client.post(f"/api/versions/{vid}/approve").status_code, 409)

        # create rectification
        rec = self.client.post(
            f"/api/comments/{comment_id}/rectification",
            data=json.dumps({"description": "done", "rectifier": "M", "status": "rectified"}),
            content_type="application/json",
        )
        self.assertEqual(rec.status_code, 201)
        rec_id = rec.json()["data"]["id"]

        # rectified but unconfirmed still blocks
        self.assertEqual(self.client.post(f"/api/versions/{vid}/approve").status_code, 409)

        # confirm -> closed
        confirm = self.client.post(
            f"/api/rectifications/{rec_id}/confirm",
            data=json.dumps({"confirmed_by": "R1"}),
            content_type="application/json",
        )
        self.assertEqual(confirm.status_code, 200)
        self.assertTrue(confirm.json()["data"]["is_closed"])

        # list rectifications
        listed = self.client.get(f"/api/versions/{vid}/rectifications")
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(len(listed.json()["data"]["rectifications"]), 1)

        # now approve succeeds
        self.assertEqual(self.client.post(f"/api/versions/{vid}/approve").status_code, 200)

        # version list carries rectification_summary
        vlist = self.client.get(f"/api/materials/{mid}/versions")
        summary = vlist.json()["data"]["versions"][0]["rectification_summary"]
        self.assertTrue(summary["all_closed"])
        self.assertEqual(summary["closed"], 1)

    def test_unknown_route_returns_json_404(self):
        resp = self.client.get("/api/does-not-exist")
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(resp["Content-Type"], "application/json")
        self.assertIn("error", resp.json())

    def test_wrong_method_returns_json_405(self):
        resp = self.client.get("/api/materials/create")
        self.assertEqual(resp.status_code, 405)
        self.assertEqual(resp["Content-Type"], "application/json")
        self.assertEqual(resp.json()["error"]["code"], "method_not_allowed")

    def test_missing_required_field_returns_json_400(self):
        resp = self.client.post(
            "/api/materials/create",
            data=json.dumps({"title": "no code"}),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["error"]["code"], "validation_error")

    def test_malformed_query_param_returns_json_400(self):
        # A non-numeric material_id must not blow up into an HTML 500.
        resp = self.client.get("/api/publications/active?material_id=abc")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp["Content-Type"], "application/json")
        self.assertEqual(resp.json()["error"]["code"], "validation_error")

    def test_empty_query_param_is_ignored(self):
        resp = self.client.get("/api/publications/active?material_id=")
        self.assertEqual(resp.status_code, 200)
