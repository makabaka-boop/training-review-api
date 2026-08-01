import json

from django.test import Client, TestCase

from .models import Material, ReleaseRecord, VersionDraft, WithdrawalRecord


class ApiTestCase(TestCase):
    def setUp(self):
        self.client = Client()
        self.material = self._create_material()

    # ---------- 帮助方法 ----------

    def post(self, url, payload=None):
        return self.client.post(
            url,
            data=json.dumps(payload or {}),
            content_type='application/json',
        )

    def _create_material(self, code='TRN-001', business_line='客服线'):
        resp = self.post('/api/materials', {
            'code': code,
            'title': '客服入职培训手册',
            'target_position': '客服专员',
            'maintainer': '张三',
            'business_line': business_line,
        })
        assert resp.status_code == 201, resp.content
        return resp.json()['material']

    def _create_version(self, material_id, version_no='1.0'):
        resp = self.post(f'/api/materials/{material_id}/versions', {
            'version_no': version_no,
            'content_summary': '初版内容',
            'change_note': '首次创建',
        })
        assert resp.status_code == 201, resp.content
        return resp.json()['version']

    DEADLINE = '2030-01-01T00:00:00+08:00'

    def _assign_tasks(self, version_id, assignees):
        resp = self.post(f'/api/versions/{version_id}/tasks',
                         {'assignees': assignees})
        assert resp.status_code == 201, resp.content
        return resp.json()['tasks']

    def _assign_task(self, version_id, reviewer='赵六', role='合规审校'):
        return self._assign_tasks(version_id, [{
            'reviewer': reviewer,
            'reviewer_role': role,
            'deadline': self.DEADLINE,
        }])[0]

    def _comment(self, version_id, task_id, content='意见', conclusion='pass'):
        return self.post(f'/api/versions/{version_id}/comments', {
            'task_id': task_id, 'content': content, 'conclusion': conclusion,
        })

    def _drive_to_approved(self, version_id):
        assert self.post(f'/api/versions/{version_id}/submit').status_code == 200
        assert self.post(f'/api/versions/{version_id}/approve').status_code == 200

    def _drive_to_published(self, version_id, scope='全国客服中心'):
        self._drive_to_approved(version_id)
        resp = self.post(f'/api/versions/{version_id}/publish', {'scope': scope})
        assert resp.status_code == 201, resp.content
        return resp.json()['release']


# ---------- 材料 ----------

class MaterialTests(ApiTestCase):
    def test_create_material(self):
        self.assertEqual(self.material['code'], 'TRN-001')
        self.assertFalse(self.material['is_archived'])

    def test_duplicate_code_rejected(self):
        resp = self.post('/api/materials', {
            'code': 'TRN-001',
            'title': '重复编号',
            'target_position': '岗位',
            'maintainer': '李四',
            'business_line': '客服线',
        })
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()['error']['code'], 'duplicate_code')

    def test_missing_field_returns_json_error(self):
        resp = self.post('/api/materials', {'code': 'TRN-002'})
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()['error']['code'], 'validation_error')

    def test_archive_material(self):
        resp = self.post(f"/api/materials/{self.material['id']}/archive")
        self.assertTrue(resp.json()['material']['is_archived'])
        # 重复归档
        resp = self.post(f"/api/materials/{self.material['id']}/archive")
        self.assertEqual(resp.status_code, 409)
        # 归档后不能新增版本
        resp = self.post(f"/api/materials/{self.material['id']}/versions", {
            'version_no': '2.0', 'content_summary': 'x',
        })
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()['error']['code'], 'material_archived')


# ---------- 状态机：关键约束 ----------

class StateMachineTests(ApiTestCase):
    def test_cannot_approve_before_submit(self):
        """未送审不能批准。"""
        v = self._create_version(self.material['id'])
        resp = self.post(f"/api/versions/{v['id']}/approve")
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()['error']['code'], 'invalid_state_transition')
        self.assertEqual(
            VersionDraft.objects.get(pk=v['id']).status, 'draft'
        )

    def test_cannot_publish_before_approve(self):
        """未批准不能发布（draft / under_review 均不可发布）。"""
        v = self._create_version(self.material['id'])
        resp = self.post(f"/api/versions/{v['id']}/publish", {'scope': '华东区'})
        self.assertEqual(resp.status_code, 409)
        self.post(f"/api/versions/{v['id']}/submit")
        resp = self.post(f"/api/versions/{v['id']}/publish", {'scope': '华东区'})
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(
            VersionDraft.objects.get(pk=v['id']).status, 'under_review'
        )

    def test_cannot_reapprove_after_withdraw(self):
        """撤回后不能再次批准，withdrawn 为终态。"""
        v = self._create_version(self.material['id'])
        release = self._drive_to_published(v['id'])
        resp = self.post(f"/api/releases/{release['id']}/withdraw", {
            'withdrawn_by': '王五', 'reason': '内容过期',
        })
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(VersionDraft.objects.get(pk=v['id']).status, 'withdrawn')
        # 已撤回版本不能再次批准
        resp = self.post(f"/api/versions/{v['id']}/approve")
        self.assertEqual(resp.status_code, 409)
        # 不能再次送审 / 发布 / 撤回
        for action in ('submit', 'publish'):
            resp = self.post(f"/api/versions/{v['id']}/{action}", {'scope': 'x'})
            self.assertEqual(resp.status_code, 409)

    def test_full_happy_path(self):
        v = self._create_version(self.material['id'])
        self.assertEqual(v['status'], 'draft')
        self.post(f"/api/versions/{v['id']}/submit")
        self.post(f"/api/versions/{v['id']}/approve")
        resp = self.post(f"/api/versions/{v['id']}/publish", {'scope': '全国'})
        self.assertEqual(resp.json()['version']['status'], 'published')

    def test_reject_returns_to_draft_and_resubmit(self):
        v = self._create_version(self.material['id'])
        self.post(f"/api/versions/{v['id']}/submit")
        resp = self.post(f"/api/versions/{v['id']}/reject")
        self.assertEqual(resp.json()['version']['status'], 'draft')
        # 驳回后可重新送审并走完流程
        self._drive_to_published(v['id'])
        self.assertEqual(
            VersionDraft.objects.get(pk=v['id']).status, 'published'
        )


# ---------- 审校任务 ----------

class ReviewTaskTests(ApiTestCase):
    def _submitted_version(self):
        v = self._create_version(self.material['id'])
        self.post(f"/api/versions/{v['id']}/submit")
        return v

    def test_assign_only_when_under_review(self):
        v = self._create_version(self.material['id'])
        resp = self.post(f"/api/versions/{v['id']}/tasks", {
            'reviewer': '赵六', 'reviewer_role': '合规审校',
            'deadline': self.DEADLINE,
        })
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()['error']['code'], 'invalid_state_transition')

    def test_batch_assign_and_list(self):
        v = self._submitted_version()
        tasks = self._assign_tasks(v['id'], [
            {'reviewer': '赵六', 'reviewer_role': '合规审校', 'deadline': self.DEADLINE},
            {'reviewer': '钱七', 'reviewer_role': '业务审校', 'deadline': self.DEADLINE},
        ])
        self.assertEqual(len(tasks), 2)
        self.assertTrue(all(t['status'] == 'pending' for t in tasks))
        resp = self.client.get(f"/api/versions/{v['id']}/tasks/list")
        self.assertEqual(len(resp.json()['tasks']), 2)

    def test_pending_task_blocks_approve(self):
        """批准前所有未取消任务必须完成。"""
        v = self._submitted_version()
        self._assign_task(v['id'])
        resp = self.post(f"/api/versions/{v['id']}/approve")
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()['error']['code'], 'unfinished_tasks')

    def test_cancel_task_unblocks_approve(self):
        v = self._submitted_version()
        task = self._assign_task(v['id'])
        resp = self.post(f"/api/tasks/{task['id']}/cancel")
        self.assertEqual(resp.json()['task']['status'], 'cancelled')
        resp = self.post(f"/api/versions/{v['id']}/approve")
        self.assertEqual(resp.status_code, 200)

    def test_review_summary_in_versions_list(self):
        """版本列表返回每个版本的审校进度汇总。"""
        v = self._submitted_version()
        t1 = self._assign_task(v['id'], reviewer='赵六')
        t2 = self._assign_task(v['id'], reviewer='钱七', role='业务审校')
        t3 = self._assign_task(v['id'], reviewer='孙八', role='法务审校')
        t4 = self._assign_task(v['id'], reviewer='周九', role='合规审校')
        self._comment(v['id'], t1['id'], content='通过', conclusion='pass')
        self._comment(v['id'], t2['id'], content='数据需更新',
                      conclusion='changes_requested')
        self.post(f"/api/tasks/{t4['id']}/cancel")
        # t3 仍为 pending
        resp = self.client.get(f"/api/materials/{self.material['id']}/versions/list")
        summary = resp.json()['versions'][0]['review_summary']
        self.assertEqual(summary['task_total'], 4)
        self.assertEqual(summary['task_submitted'], 2)
        self.assertEqual(summary['task_pending'], 1)
        self.assertEqual(summary['task_cancelled'], 1)
        self.assertEqual(summary['task_progress'], '2/3')  # 已完成/未取消
        self.assertFalse(summary['all_tasks_done'])
        self.assertEqual(summary['comment_total'], 2)
        self.assertEqual(summary['comment_pass'], 1)
        self.assertEqual(summary['comment_changes_requested'], 1)

    def test_cancel_only_pending(self):
        v = self._submitted_version()
        task = self._assign_task(v['id'])
        self._comment(v['id'], task['id'])
        resp = self.post(f"/api/tasks/{task['id']}/cancel")
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()['error']['code'], 'task_not_cancellable')

    def test_reject_cancels_pending_tasks_and_reassign(self):
        """驳回自动取消未完成任务，重新送审后可重新指派。"""
        v = self._submitted_version()
        t1 = self._assign_task(v['id'], reviewer='赵六')
        t2 = self._assign_task(v['id'], reviewer='钱七', role='业务审校')
        self._comment(v['id'], t1['id'])  # t1 已提交
        self.post(f"/api/versions/{v['id']}/reject")
        tasks = {t['id']: t for t in
                 self.client.get(f"/api/versions/{v['id']}/tasks/list").json()['tasks']}
        self.assertEqual(tasks[t1['id']]['status'], 'submitted')  # 已提交不受影响
        self.assertEqual(tasks[t2['id']]['status'], 'cancelled')  # 未完成被取消
        # 重新送审后可重新指派并走完流程
        self.post(f"/api/versions/{v['id']}/submit")
        t3 = self._assign_task(v['id'], reviewer='孙八')
        self._comment(v['id'], t3['id'])
        resp = self.post(f"/api/versions/{v['id']}/approve")
        self.assertEqual(resp.status_code, 200)


# ---------- 审校意见 ----------

class ReviewCommentTests(ApiTestCase):
    def test_comment_requires_task(self):
        v = self._create_version(self.material['id'])
        self.post(f"/api/versions/{v['id']}/submit")
        resp = self.post(f"/api/versions/{v['id']}/comments", {
            'content': '第 3 章表述不清', 'conclusion': 'comment',
        })
        self.assertEqual(resp.status_code, 400)  # 缺少 task_id

    def test_comment_submits_task(self):
        """提交意见后任务自动置为已提交并记录完成时间，且不能重复使用。"""
        v = self._create_version(self.material['id'])
        self.post(f"/api/versions/{v['id']}/submit")
        task = self._assign_task(v['id'], reviewer='赵六', role='合规审校')
        resp = self._comment(v['id'], task['id'], content='第 3 章表述不清',
                             conclusion='comment')
        self.assertEqual(resp.status_code, 201)
        comment = resp.json()['comment']
        self.assertEqual(comment['task_id'], task['id'])
        self.assertEqual(comment['reviewer'], '赵六')  # 审校人取自任务
        task_after = self.client.get(
            f"/api/versions/{v['id']}/tasks/list").json()['tasks'][0]
        self.assertEqual(task_after['status'], 'submitted')
        self.assertIsNotNone(task_after['completed_at'])
        # 同一任务不能重复提交
        resp = self._comment(v['id'], task['id'])
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()['error']['code'], 'task_already_closed')

    def test_comment_task_version_mismatch(self):
        v1 = self._create_version(self.material['id'], '1.0')
        v2 = self._create_version(self.material['id'], '2.0')
        self.post(f"/api/versions/{v1['id']}/submit")
        self.post(f"/api/versions/{v2['id']}/submit")
        task = self._assign_task(v1['id'])
        resp = self._comment(v2['id'], task['id'])
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()['error']['code'], 'task_version_mismatch')

    def test_changes_requested_blocks_approve(self):
        """存在未闭环的需整改意见时不能批准。"""
        v = self._create_version(self.material['id'])
        self.post(f"/api/versions/{v['id']}/submit")
        task = self._assign_task(v['id'])
        self._comment(v['id'], task['id'], content='数据需更新',
                      conclusion='changes_requested')
        resp = self.post(f"/api/versions/{v['id']}/approve")
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()['error']['code'], 'unclosed_rectifications')

    def test_versions_list_includes_task_and_comment_history(self):
        v = self._create_version(self.material['id'])
        self.post(f"/api/versions/{v['id']}/submit")
        task = self._assign_task(v['id'])
        self._comment(v['id'], task['id'], content='通过', conclusion='pass')
        resp = self.client.get(f"/api/materials/{self.material['id']}/versions/list")
        self.assertEqual(resp.status_code, 200)
        versions = resp.json()['versions']
        self.assertEqual(len(versions), 1)
        self.assertEqual(len(versions[0]['review_tasks']), 1)
        self.assertEqual(versions[0]['review_tasks'][0]['status'], 'submitted')
        self.assertEqual(len(versions[0]['comments']), 1)
        self.assertEqual(versions[0]['comments'][0]['task_id'], task['id'])

    def test_invalid_conclusion_rejected(self):
        v = self._create_version(self.material['id'])
        self.post(f"/api/versions/{v['id']}/submit")
        task = self._assign_task(v['id'])
        resp = self._comment(v['id'], task['id'], conclusion='maybe')
        self.assertEqual(resp.status_code, 400)


# ---------- 整改闭环 ----------

class RectificationTests(ApiTestCase):
    def _setup_changes_comment(self):
        """送审 + 指派任务 + 提交 changes_requested 意见，返回 (version, comment)。"""
        v = self._create_version(self.material['id'])
        self.post(f"/api/versions/{v['id']}/submit")
        task = self._assign_task(v['id'])
        resp = self._comment(v['id'], task['id'], content='第 2 章数据过期',
                             conclusion='changes_requested')
        assert resp.status_code == 201, resp.content
        return v, resp.json()['comment']

    def _create_rectification(self, comment_id, handler='张三', note='已更新数据'):
        resp = self.post(f'/api/comments/{comment_id}/rectification', {
            'handler': handler, 'note': note,
        })
        assert resp.status_code == 201, resp.content
        return resp.json()['rectification']

    def _close_rectification(self, rectification_id):
        """整改 → 确认，完成闭环。"""
        resp = self.post(f'/api/rectifications/{rectification_id}/update',
                         {'status': 'rectified'})
        assert resp.status_code == 200, resp.content
        resp = self.post(f'/api/rectifications/{rectification_id}/confirm', {
            'confirmed_by': '赵六', 'outcome': 'confirm',
        })
        assert resp.status_code == 200, resp.content
        return resp.json()['rectification']

    def test_create_only_for_changes_requested(self):
        v = self._create_version(self.material['id'])
        self.post(f"/api/versions/{v['id']}/submit")
        task = self._assign_task(v['id'])
        resp = self._comment(v['id'], task['id'], conclusion='pass')
        comment_id = resp.json()['comment']['id']
        resp = self.post(f'/api/comments/{comment_id}/rectification', {
            'handler': '张三', 'note': 'x',
        })
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()['error']['code'],
                         'rectification_not_applicable')

    def test_create_duplicate_rejected(self):
        _, comment = self._setup_changes_comment()
        self._create_rectification(comment['id'])
        resp = self.post(f"/api/comments/{comment['id']}/rectification", {
            'handler': '张三', 'note': 'x',
        })
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()['error']['code'], 'rectification_exists')

    def test_full_closure_flow(self):
        """创建(待整改) → 标记已整改 → 审校确认 → 闭环。"""
        _, comment = self._setup_changes_comment()
        rect = self._create_rectification(comment['id'])
        self.assertEqual(rect['status'], 'pending')
        self.assertFalse(rect['is_confirmed'])
        # 待整改状态不能直接确认
        resp = self.post(f"/api/rectifications/{rect['id']}/confirm", {
            'confirmed_by': '赵六', 'outcome': 'confirm',
        })
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()['error']['code'],
                         'rectification_not_rectified')
        # 标记已整改
        resp = self.post(f"/api/rectifications/{rect['id']}/update",
                         {'status': 'rectified'})
        rect = resp.json()['rectification']
        self.assertEqual(rect['status'], 'rectified')
        self.assertIsNotNone(rect['rectified_at'])
        # 确认闭环
        resp = self.post(f"/api/rectifications/{rect['id']}/confirm", {
            'confirmed_by': '赵六', 'outcome': 'confirm',
        })
        rect = resp.json()['rectification']
        self.assertTrue(rect['is_confirmed'])
        self.assertEqual(rect['confirmed_by'], '赵六')
        self.assertIsNotNone(rect['confirmed_at'])
        # 已确认后不能再修改
        resp = self.post(f"/api/rectifications/{rect['id']}/update",
                         {'note': '改'})
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()['error']['code'], 'rectification_confirmed')

    def test_reject_outcome_and_re_rectify(self):
        """确认驳回 → 状态已驳回 → 重新整改后需再次确认。"""
        _, comment = self._setup_changes_comment()
        rect = self._create_rectification(comment['id'])
        self.post(f"/api/rectifications/{rect['id']}/update",
                  {'status': 'rectified'})
        resp = self.post(f"/api/rectifications/{rect['id']}/confirm", {
            'confirmed_by': '赵六', 'outcome': 'reject',
        })
        rect = resp.json()['rectification']
        self.assertEqual(rect['status'], 'rejected')
        self.assertFalse(rect['is_confirmed'])
        # 非法流转：rejected → pending
        resp = self.post(f"/api/rectifications/{rect['id']}/update",
                         {'status': 'pending'})
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()['error']['code'],
                         'invalid_rectification_transition')
        # 重新整改 → 确认
        rect = self._close_rectification(rect['id'])
        self.assertTrue(rect['is_confirmed'])

    def test_unclosed_blocks_approve_and_resubmit(self):
        """批准与驳回后重新送审都要求整改闭环。"""
        v, comment = self._setup_changes_comment()
        # 无整改记录 → 不能批准
        resp = self.post(f"/api/versions/{v['id']}/approve")
        self.assertEqual(resp.json()['error']['code'], 'unclosed_rectifications')
        # 有记录但未确认 → 仍不能批准
        rect = self._create_rectification(comment['id'])
        self.post(f"/api/rectifications/{rect['id']}/update",
                  {'status': 'rectified'})
        resp = self.post(f"/api/versions/{v['id']}/approve")
        self.assertEqual(resp.json()['error']['code'], 'unclosed_rectifications')
        # 驳回版本后，未闭环不能重新送审
        self.post(f"/api/versions/{v['id']}/reject")
        resp = self.post(f"/api/versions/{v['id']}/submit")
        self.assertEqual(resp.json()['error']['code'], 'unclosed_rectifications')
        # 完成闭环后可重新送审并批准
        self._close_rectification(rect['id'])
        self.assertEqual(self.post(f"/api/versions/{v['id']}/submit").status_code, 200)
        resp = self.post(f"/api/versions/{v['id']}/approve")
        self.assertEqual(resp.status_code, 200)

    def test_version_rectifications_list_and_history(self):
        """列表返回意见与整改记录，历史可追溯。"""
        v, comment = self._setup_changes_comment()
        rect = self._create_rectification(comment['id'])
        self._close_rectification(rect['id'])
        resp = self.client.get(f"/api/versions/{v['id']}/rectifications")
        items = resp.json()['rectifications']
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['comment_id'], comment['id'])
        self.assertEqual(items[0]['rectification']['status'], 'rectified')
        self.assertTrue(items[0]['rectification']['is_confirmed'])
        # 版本列表中意见内嵌整改记录、汇总含闭环统计
        versions = self.client.get(
            f"/api/materials/{self.material['id']}/versions/list"
        ).json()['versions']
        self.assertEqual(
            versions[0]['comments'][0]['rectification']['id'], rect['id']
        )
        summary = versions[0]['review_summary']
        self.assertEqual(summary['rectification_total'], 1)
        self.assertEqual(summary['rectification_closed'], 1)
        self.assertTrue(summary['all_rectifications_closed'])

    def test_invalid_outcome_and_status_rejected(self):
        _, comment = self._setup_changes_comment()
        rect = self._create_rectification(comment['id'])
        self.post(f"/api/rectifications/{rect['id']}/update",
                  {'status': 'rectified'})
        resp = self.post(f"/api/rectifications/{rect['id']}/confirm", {
            'confirmed_by': '赵六', 'outcome': 'unknown',
        })
        self.assertEqual(resp.status_code, 400)
        resp = self.post(f"/api/rectifications/{rect['id']}/update",
                         {'status': 'rejected'})
        self.assertEqual(resp.status_code, 400)


# ---------- 发布 / 撤回 ----------

class ReleaseTests(ApiTestCase):
    def test_publish_supersedes_old_release(self):
        """发布新版本后旧发布流水失效，当前有效发布唯一。"""
        v1 = self._create_version(self.material['id'], '1.0')
        r1 = self._drive_to_published(v1['id'])
        v2 = self._create_version(self.material['id'], '2.0')
        r2 = self._drive_to_published(v2['id'])
        self.assertFalse(ReleaseRecord.objects.get(pk=r1['id']).is_active)
        self.assertTrue(ReleaseRecord.objects.get(pk=r2['id']).is_active)
        resp = self.client.get(
            f"/api/materials/{self.material['id']}/current-release"
        )
        self.assertEqual(resp.json()['release']['id'], r2['id'])
        self.assertEqual(resp.json()['release']['version']['version_no'], '2.0')

    def test_withdraw_creates_record_and_clears_current(self):
        v = self._create_version(self.material['id'])
        release = self._drive_to_published(v['id'])
        resp = self.post(f"/api/releases/{release['id']}/withdraw", {
            'withdrawn_by': '王五',
            'reason': '发现重大错误',
            'impact_note': '影响华东区培训安排',
        })
        self.assertEqual(resp.status_code, 201)
        body = resp.json()['withdrawal']
        self.assertEqual(body['withdrawn_by'], '王五')
        self.assertEqual(body['impact_note'], '影响华东区培训安排')
        self.assertEqual(WithdrawalRecord.objects.count(), 1)
        # 发布后无有效版本
        resp = self.client.get(
            f"/api/materials/{self.material['id']}/current-release"
        )
        self.assertIsNone(resp.json()['release'])
        # 不能重复撤回
        resp = self.post(f"/api/releases/{release['id']}/withdraw", {
            'withdrawn_by': '王五', 'reason': 'x',
        })
        self.assertEqual(resp.status_code, 409)

    def test_current_release_none_when_never_published(self):
        resp = self.client.get(
            f"/api/materials/{self.material['id']}/current-release"
        )
        self.assertIsNone(resp.json()['release'])


# ---------- 统计 / 错误处理 ----------

class MiscTests(ApiTestCase):
    def test_pending_review_stats_by_business_line(self):
        m2 = self._create_material(code='TRN-002', business_line='销售线')
        v1 = self._create_version(self.material['id'], '1.0')
        v2 = self._create_version(self.material['id'], '1.1')
        v3 = self._create_version(m2['id'], '1.0')
        self.post(f"/api/versions/{v1['id']}/submit")
        self.post(f"/api/versions/{v2['id']}/submit")
        self.post(f"/api/versions/{v3['id']}/submit")
        resp = self.client.get('/api/stats/pending-review')
        stats = {s['business_line']: s['under_review_count']
                 for s in resp.json()['stats']}
        self.assertEqual(stats, {'客服线': 2, '销售线': 1})

    def test_404_returns_json(self):
        resp = self.client.get('/api/materials/9999/versions/list')
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(resp['Content-Type'], 'application/json')
        self.assertIn('error', resp.json())

    def test_unknown_route_returns_json(self):
        resp = self.client.get('/api/no-such-route')
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(resp['Content-Type'], 'application/json')

    def test_invalid_json_body(self):
        resp = self.client.post(
            '/api/materials', data='not-json', content_type='application/json'
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()['error']['code'], 'validation_error')

    def test_wrong_method_returns_json_405(self):
        """方法不允许时返回统一 JSON 405，而不是 Django 默认 HTML 页。"""
        resp = self.client.get('/api/materials')  # 该接口仅支持 POST
        self.assertEqual(resp.status_code, 405)
        self.assertEqual(resp['Content-Type'], 'application/json')
        self.assertEqual(resp.json()['error']['code'], 'method_not_allowed')
        resp = self.client.post('/api/stats/pending-review')  # 该接口仅支持 GET
        self.assertEqual(resp.status_code, 405)
        self.assertEqual(resp.json()['error']['code'], 'method_not_allowed')
