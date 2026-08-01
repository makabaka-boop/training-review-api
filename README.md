# training-review-api

企业培训材料版本审校流程后端服务。纯 JSON API（无模板、无 Admin 页面、无前端资源），Django 4.2 + SQLite，监听 **18104** 端口。

## 1. 本地启动流程

```bash
pip install -r requirements.txt          # 安装依赖（Django>=4.2,<5.0）
python3 manage.py migrate                # 初始化 SQLite 数据库（db.sqlite3）
python3 manage.py runserver 18104        # 启动服务，监听 18104
```

## 2. 迁移执行方式

迁移文件已提交在 `review/migrations/0001_initial.py`，无需手工建表：

```bash
python3 manage.py migrate        # 应用全部迁移
# 模型变更后重新生成迁移：
python3 manage.py makemigrations review
```

## 3. 核心模型字段说明

分层组织：`review/models.py`（模型）→ `review/services.py`（业务规则 + 状态机）→ `review/views.py`（请求解析/序列化）→ `review/urls.py`（路由）→ `review/middleware.py`（统一 JSON 错误）→ `review/tests.py`（测试）。

| 模型 | 说明 | 字段 |
| --- | --- | --- |
| `Material` | 材料主档 | `code` 材料编号（唯一）、`title` 标题、`target_position` 面向岗位、`maintainer` 维护人、`business_line` 业务线、`is_archived` 归档状态、`created_at` |
| `VersionDraft` | 版本草稿 | `material` 外键、`version_no` 版本号（材料内唯一）、`content_summary` 内容摘要、`change_note` 变更说明、`status` 流程状态、`created_at` 创建时间 |
| `ReviewTask` | 审校任务 | `version` 外键、`reviewer` 审校人、`reviewer_role` 审校角色、`deadline` 截止时间、`status` 任务状态（`pending` / `submitted` / `cancelled`）、`completed_at` 完成时间、`created_at` 指派时间 |
| `ReviewComment` | 审校意见 | `version` 外键、`task` 关联审校任务、`reviewer` 审校人、`reviewer_role` 审校角色、`content` 意见内容、`conclusion` 结论（`pass` / `changes_requested` / `comment`）、`submitted_at` 提交时间 |
| `RectificationRecord` | 整改记录 | `comment` 一对一（仅 changes_requested 意见）、`handler` 整改人、`note` 整改说明、`status` 处理状态（`pending` / `rectified` / `rejected`）、`rectified_at` 整改时间、`is_confirmed` 是否已确认、`confirmed_by` 确认人、`confirmed_at` 确认时间 |
| `ReleaseRecord` | 发布流水 | `version` 外键、`published_at` 发布时间、`scope` 发布范围、`release_note` 发布说明、`is_active` 是否仍然有效 |
| `WithdrawalRecord` | 撤回记录 | `release` 外键、`withdrawn_by` 撤回人、`reason` 撤回原因、`withdrawn_at` 撤回时间、`impact_note` 影响说明 |

## 4. 版本状态机规则

状态取值：`draft` → `under_review` → `approved` → `published` → `withdrawn`。

允许流转（其余一律返回 409 `invalid_state_transition`）：

| 操作 | 前置状态 | 目标状态 |
| --- | --- | --- |
| 送审 submit | `draft` | `under_review` |
| 驳回 reject | `under_review` | `draft` |
| 批准 approve | `under_review` | `approved` |
| 发布 publish | `approved` | `published` |
| 撤回 withdraw | `published` | `withdrawn` |

附加规则：

- 仅 `under_review` 版本可指派审校任务、提交审校意见。
- 提交审校意见必须关联该版本的待处理（`pending`）审校任务；审校人与角色取自任务；提交后任务自动置为 `submitted` 并记录完成时间，同一任务不能重复使用。
- 批准前校验：所有未取消（非 `cancelled`）的审校任务必须全部完成（409 `unfinished_tasks`）；且所有 changes_requested 意见必须完成整改闭环（409 `unclosed_rectifications`）。
- 整改闭环：changes_requested 意见可创建唯一整改记录（409 `rectification_not_applicable` / `rectification_exists`），状态流转 `pending → rectified`（可重复标记刷新整改时间）、`rejected → rectified`、`rectified → pending`；仅 `rectified` 可确认，`outcome=confirm` 闭环、`outcome=reject` 置为已驳回（409 `rectification_not_rectified`）；已确认记录不可再修改（409 `rectification_confirmed`）。闭环口径 = 记录存在且 `status=rectified` 且 `is_confirmed=true`。
- 驳回版本时自动取消该轮未完成（`pending`）的审校任务；重新送审前同样要求所有需整改意见已闭环（409 `unclosed_rectifications`），历史意见与整改记录保留可追溯。
- 仅 `pending` 任务可手动取消（409 `task_not_cancellable`）。
- 发布新版本时，同一材料的旧发布流水自动置为 `is_active=false`，保证“当前有效发布版本”唯一。
- 撤回时发布流水失效并生成撤回记录；`withdrawn` 是终态，不能再次送审、批准、发布或撤回。
- 已归档材料不能新增版本，也不能重复归档。

## 5. 接口一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/materials` | 创建材料主档 |
| POST | `/api/materials/{id}/archive` | 归档材料 |
| POST | `/api/materials/{id}/versions` | 为材料新增版本 |
| GET | `/api/materials/{id}/versions/list` | 查询某材料所有版本及审校历史（每个版本含 `review_summary` 进度汇总、`review_tasks`、`comments`） |
| POST | `/api/versions/{id}/submit` | 送审 |
| POST | `/api/versions/{id}/approve` | 批准 |
| POST | `/api/versions/{id}/reject` | 驳回 |
| POST | `/api/versions/{id}/publish` | 发布（body: `scope`, `release_note`） |
| POST | `/api/versions/{id}/tasks` | 指派审校任务（body: `assignees` 数组，元素含 `reviewer`/`reviewer_role`/`deadline`；也兼容单条字段） |
| GET | `/api/versions/{id}/tasks/list` | 查询版本审校任务列表 |
| POST | `/api/tasks/{id}/cancel` | 取消审校任务（仅 pending 可取消） |
| POST | `/api/versions/{id}/comments` | 提交审校意见（body: `task_id`, `content`, `conclusion`；审校人取自任务） |
| POST | `/api/comments/{id}/rectification` | 为 changes_requested 意见创建整改记录（body: `handler`, `note`） |
| POST | `/api/rectifications/{id}/update` | 更新整改说明/整改人/状态（body 可选: `handler`, `note`, `status=pending\|rectified`） |
| POST | `/api/rectifications/{id}/confirm` | 审校人确认整改（body: `confirmed_by`, `outcome=confirm\|reject`） |
| GET | `/api/versions/{id}/rectifications` | 版本需整改意见及整改记录列表 |
| POST | `/api/releases/{id}/withdraw` | 撤回已发布版本（body: `withdrawn_by`, `reason`, `impact_note`） |
| GET | `/api/materials/{id}/current-release` | 查询当前有效发布版本 |
| GET | `/api/stats/pending-review` | 按业务线统计待审（under_review）版本数量 |

所有错误统一返回 JSON（含未匹配路由的 404、方法不允许的 405 与服务器 500），不会暴露 Django 默认 HTML 错误页：

```json
{"error": {"code": "invalid_state_transition", "message": "版本当前状态为 draft，不允许流转到 approved"}}
```

## 6. 如何验证三类关键约束

方式一：跑自动化测试（推荐，共 37 个用例）：

```bash
python3 manage.py test
```

对应测试用例（见 `review/tests.py`）：

- 未送审不能批准 → `StateMachineTests.test_cannot_approve_before_submit`
- 未批准不能发布 → `StateMachineTests.test_cannot_publish_before_approve`
- 撤回后不能再次批准 → `StateMachineTests.test_cannot_reapprove_after_withdraw`

方式二：手工 curl 验证（服务启动后）：

```bash
# 创建材料与版本
curl -X POST localhost:18104/api/materials -H 'Content-Type: application/json' \
  -d '{"code":"TRN-001","title":"入职手册","target_position":"客服","maintainer":"张三","business_line":"客服线"}'
curl -X POST localhost:18104/api/materials/1/versions -H 'Content-Type: application/json' \
  -d '{"version_no":"1.0","content_summary":"初版"}'

# 约束1：draft 直接批准 → 409
curl -X POST localhost:18104/api/versions/1/approve

# 约束2：送审后未批准直接发布 → 409
curl -X POST localhost:18104/api/versions/1/submit
curl -X POST localhost:18104/api/versions/1/publish -H 'Content-Type: application/json' -d '{"scope":"全国"}'

# 走通流程并发布
curl -X POST localhost:18104/api/versions/1/approve
curl -X POST localhost:18104/api/versions/1/publish -H 'Content-Type: application/json' -d '{"scope":"全国"}'

# 约束3：撤回后再次批准 → 409
curl -X POST localhost:18104/api/releases/1/withdraw -H 'Content-Type: application/json' \
  -d '{"withdrawn_by":"王五","reason":"内容过期"}'
curl -X POST localhost:18104/api/versions/1/approve
```

## 7. 审校任务流程示例

```bash
# 送审后批量指派审校任务
curl -X POST localhost:18104/api/versions/2/tasks -H 'Content-Type: application/json' \
  -d '{"assignees":[{"reviewer":"赵六","reviewer_role":"合规审校","deadline":"2030-01-01T00:00:00+08:00"},{"reviewer":"钱七","reviewer_role":"业务审校","deadline":"2030-01-01T00:00:00+08:00"}]}'

# 有待处理任务时批准 → 409 unfinished_tasks
curl -X POST localhost:18104/api/versions/2/approve

# 审校人提交意见（task_id 关联任务，提交后任务自动完成）
curl -X POST localhost:18104/api/versions/2/comments -H 'Content-Type: application/json' \
  -d '{"task_id":1,"content":"第 3 章表述不清","conclusion":"pass"}'

# 取消另一个任务后批准 → 200
curl -X POST localhost:18104/api/tasks/2/cancel
curl -X POST localhost:18104/api/versions/2/approve

# 查询版本审校任务列表 / 材料版本汇总（含任务与意见）
curl localhost:18104/api/versions/2/tasks/list
curl localhost:18104/api/materials/1/versions/list
```

版本列表中每个版本携带 `review_summary` 进度汇总，示例：

```json
{
  "task_total": 4,
  "task_submitted": 2,
  "task_pending": 1,
  "task_cancelled": 1,
  "task_progress": "2/3",
  "all_tasks_done": false,
  "comment_total": 2,
  "comment_pass": 1,
  "comment_changes_requested": 1,
  "rectification_total": 1,
  "rectification_closed": 0,
  "all_rectifications_closed": false
}
```

其中 `task_progress` 为「已完成 / 未取消」任务数，`all_tasks_done` 表示是否还有待处理任务（与批准前校验口径一致）；`rectification_total` / `rectification_closed` / `all_rectifications_closed` 为整改闭环统计（与批准、重新送审的闭环校验口径一致）。

## 8. 整改闭环流程示例

```bash
# 审校意见为 changes_requested 后，维护人创建整改记录（初始待整改）
curl -X POST localhost:18104/api/comments/1/rectification -H 'Content-Type: application/json' \
  -d '{"handler":"张三","note":"已按意见更新第 2 章数据"}'

# 未闭环时批准 / 重新送审 → 409 unclosed_rectifications
curl -X POST localhost:18104/api/versions/1/approve

# 标记已整改（自动记录整改时间）
curl -X POST localhost:18104/api/rectifications/1/update -H 'Content-Type: application/json' \
  -d '{"status":"rectified"}'

# 审校人确认（outcome=confirm 闭环；outcome=reject 驳回整改）
curl -X POST localhost:18104/api/rectifications/1/confirm -H 'Content-Type: application/json' \
  -d '{"confirmed_by":"赵六","outcome":"confirm"}'

# 查询版本整改记录列表
curl localhost:18104/api/versions/1/rectifications
```
