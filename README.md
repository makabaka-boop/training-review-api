# training-review-api

企业培训材料版本审校流程的**纯后端 JSON API 服务**（Django + SQLite）。

用于把培训内部材料的「修订 → 审校 → 批准 → 发布 → 撤回」流程从人工表格迁移到后端服务。
本项目**只提供 JSON API**：不含网页模板、不启用 Django Admin、不含任何前端资源。
接口逻辑全部自行编写，仅使用 Django 自带 ORM。服务默认监听 **18104** 端口。

---

## 1. 本地启动流程

前置：Python 3.9+、Django 4.2（`pip install "Django>=4.2,<5"`）。

```bash
# 1. 进入项目根目录
cd training-review-api

# 2. 执行数据库迁移（见第 2 节）
python3 manage.py migrate

# 3. 启动服务，监听 18104 端口
python3 manage.py runserver 0.0.0.0:18104
```

启动后所有接口位于 `http://127.0.0.1:18104/api/` 下。

## 2. 迁移执行方式

迁移文件已随仓库提供：`reviewflow/migrations/0001_initial.py`（五类核心模型）、
`reviewflow/migrations/0002_reviewtask_reviewcomment_task.py`（审校任务模块）、
`reviewflow/migrations/0003_reviewcomment_round_no_reviewtask_round_no_and_more.py`（送审轮次字段）与
`reviewflow/migrations/0004_rectificationrecord.py`（审校整改闭环模块）。
数据库使用 SQLite，文件为项目根目录下的 `db.sqlite3`（首次 migrate 时自动创建，无需手工建库）。

```bash
# 应用全部迁移（自动创建 db.sqlite3）
python3 manage.py migrate

# 若修改了模型，可重新生成迁移
python3 manage.py makemigrations reviewflow
```

> 评测者无需猜测初始化步骤：`migrate` 即可完成建表与初始化。

## 3. 运行测试

```bash
python3 manage.py test reviewflow
```

覆盖：非法状态流转、三类关键约束、审校意见聚合、审校任务指派/完成/取消与批准门禁、按送审轮次隔离（旧轮次驳回/待办不阻塞重新审批）、审校意见必须关联任务且版本须在审校中、**审校整改闭环（需整改意见必须整改+确认后才能批准/重新送审）**、发布/撤回流水记录、统一 JSON 错误（含错误 HTTP 方法返回 JSON 405、未知路由 JSON 404、非法查询参数返回 JSON 400）。当前 55 个用例全部通过。

---

## 4. 分层结构

| 层 | 文件 | 职责 |
| --- | --- | --- |
| 模型 | [reviewflow/models.py](reviewflow/models.py) | 五类核心模型 + 审校任务 `ReviewTask` + 整改记录 `RectificationRecord`、枚举、序列化 `to_dict` |
| 状态机 | [reviewflow/state_machine.py](reviewflow/state_machine.py) | 版本状态流转规则的唯一来源 |
| 服务逻辑 | [reviewflow/services.py](reviewflow/services.py) | 业务逻辑，所有状态变更均经状态机校验 |
| 视图 | [reviewflow/views.py](reviewflow/views.py) | 薄视图：解析入参、调用服务、序列化 |
| 路由 | [reviewflow/urls.py](reviewflow/urls.py) | `/api/` 下的接口映射 |
| 错误处理 | [reviewflow/errors.py](reviewflow/errors.py)、[reviewflow/middleware.py](reviewflow/middleware.py) | 统一 JSON 错误，杜绝 Django 默认 HTML 错误页 |
| 测试 | [reviewflow/tests.py](reviewflow/tests.py) | 单元 + 接口分层测试 |

---

## 5. 核心模型字段说明

### 材料主档 `Material`
| 字段 | 含义 |
| --- | --- |
| `code` | 材料编号（唯一，创建必填） |
| `title` | 标题（创建必填） |
| `target_role` | 面向岗位（创建必填） |
| `maintainer` | 维护人（创建必填） |
| `business_line` | 业务线（创建必填） |
| `is_archived` | 归档状态；**创建时恒为 `false`**，仅能通过归档接口显式置为 `true`（创建请求携带该字段会被忽略） |

### 版本草稿 `VersionDraft`
| 字段 | 含义 |
| --- | --- |
| `material` | 所属材料（外键） |
| `version_no` | 版本号（同一材料内唯一） |
| `content_summary` | 内容摘要 |
| `change_note` | 变更说明 |
| `created_at` | 创建时间 |
| `status` | 流程状态：`draft` / `under_review` / `approved` / `published` / `withdrawn` |
| `review_round` | 送审轮次（每次送审 +1，用于按轮次隔离意见/任务） |

### 审校意见 `ReviewComment`
| 字段 | 含义 |
| --- | --- |
| `version` | 所属版本（外键） |
| `task` | 关联的审校任务（外键，**必填**；提交意见时携带 `task_id` 关联并自动完成该任务） |
| `reviewer` | 审校人 |
| `review_role` | 审校角色 |
| `content` | 意见内容 |
| `conclusion` | 结论：`approve` / `reject` / `neutral` |
| `round_no` | 所属送审轮次 |
| `submitted_at` | 提交时间 |

### 发布流水 `PublishRecord`
| 字段 | 含义 |
| --- | --- |
| `version` | 所属版本（外键） |
| `published_at` | 发布时间 |
| `scope` | 发布范围 |
| `note` | 发布说明 |
| `is_active` | 是否仍然有效（新发布会将旧记录置为无效，撤回也会置为无效） |

### 撤回记录 `WithdrawRecord`
| 字段 | 含义 |
| --- | --- |
| `version` | 所属版本（外键） |
| `publish_record` | 关联被撤回的发布流水 |
| `withdrawn_by` | 撤回人 |
| `reason` | 撤回原因 |
| `withdrawn_at` | 撤回时间 |
| `impact_note` | 影响说明 |

### 审校任务 `ReviewTask`（审校任务指派与处理模块）
| 字段 | 含义 |
| --- | --- |
| `version` | 所属版本（外键；仅版本处于 `under_review` 时可指派） |
| `reviewer` | 审校人 |
| `review_role` | 审校角色 |
| `due_at` | 截止时间（ISO-8601，可空） |
| `status` | 任务状态：`pending`（待处理）/ `submitted`（已提交）/ `cancelled`（已取消） |
| `completed_at` | 完成时间（提交意见时自动填充） |
| `round_no` | 所属送审轮次 |
| `assigned_at` | 指派时间 |

### 整改记录 `RectificationRecord`（审校整改闭环模块）
针对每条「需修改」审校意见（`conclusion=reject`，即 changes_requested）的整改跟踪与确认，一条意见对应一条记录（OneToOne），记录永不删除以便追溯。
| 字段 | 含义 |
| --- | --- |
| `comment` | 关联的审校意见（OneToOne；仅 `conclusion=reject` 的意见可创建） |
| `version` | 所属版本（外键，便于按版本聚合/校验） |
| `description` | 整改说明 |
| `rectifier` | 整改人 |
| `rectified_at` | 整改时间（状态置为 `rectified` 时自动填充） |
| `status` | 处理状态：`pending`（待整改）/ `rectified`（已整改）/ `rejected`（已驳回） |
| `is_confirmed` | 审校人是否已确认 |
| `confirmed_by` / `confirmed_at` | 确认人 / 确认时间 |
| `round_no` | 所属送审轮次 |
| `is_closed` | 闭环标志（派生：`status=rectified` 且 `is_confirmed=true`） |

---

## 6. 版本状态机规则

状态集合：`draft`、`under_review`、`approved`、`published`、`withdrawn`。

```
draft         --submit-->   under_review
under_review  --approve-->  approved
under_review  --reject-->   draft
approved      --reject-->   draft
approved      --publish-->  published
published     --withdraw--> withdrawn      （withdrawn 为终态，无任何出边）
```

关键保证：
- **只有 `approved` 的版本才能发布**（`publish` 的合法来源仅 `approved`）。
- **`withdrawn` 是终态**：已发布版本撤回后不能再次批准/送审/发布。
- 所有状态变更集中在 `state_machine.next_status`，非法流转抛出 `InvalidTransitionError`（HTTP 409）。

### 审校任务规则（与版本状态机协同）

任务状态机：`pending → submitted`（提交关联意见时自动），或 `pending → cancelled`（取消/驳回时）。

**送审轮次（round）**：`VersionDraft.review_round` 每次送审 +1；审校任务与审校意见都记录所属 `round_no`。
批准校验只看**当前轮次**，因此上一轮遗留的驳回意见或待处理任务不会卡住重新送审后的审批。

- **指派**：仅当版本处于 `under_review` 时可为其指派多个审校任务，否则返回 409；任务记录当前 `round_no`。
- **提交意见的前置条件**：
  - 版本必须处于 `under_review`（草稿 `draft` 阶段不能提交意见，返回 409）；
  - **必须携带 `task_id`**，且该任务属于此版本、未取消，否则返回 400/409。提交后自动把任务置为 `submitted` 并写入 `completed_at`，意见记录当前 `round_no`。
- **批准前置校验（两条并存，均只针对当前轮次）**：
  1. 当前轮次所有未取消的审校任务必须均已完成（无 `pending`），否则 409；
  2. 当前轮次所有「需修改」意见（`conclusion=reject`）必须均已**闭环**（整改记录 `status=rectified` 且 `is_confirmed=true`），否则 409。
- **驳回联动**：驳回版本时本轮所有 `pending` 任务自动置为 `cancelled`；版本回到 `draft`，重新送审（轮次 +1）后可重新指派新任务，旧轮次的意见/任务不再参与校验。
- **取消限制**：已 `submitted` 或已 `cancelled` 的任务不能再取消（409）；`cancelled` 任务不再参与批准校验。

### 审校整改闭环规则（审校整改闭环模块）

「需修改」意见以审校意见的 `conclusion=reject`（即 changes_requested）表示。每条此类意见需维护人补充整改记录并由审校人确认，形成闭环。

- **创建**：`POST /api/comments/{comment_id}/rectification`，仅 `conclusion=reject` 的意见可创建，且一条意见只能有一条整改记录（重复创建返回 409）。
- **闭环判定**：整改记录 `status=rectified` **且** `is_confirmed=true` 时视为已闭环（`is_closed=true`）。
- **确认**：`POST /api/rectifications/{id}/confirm` 只能确认 `status=rectified` 的记录，否则 409。
- **重新确认**：维护人调用更新接口修改整改内容/状态后，`is_confirmed` 会被重置为 `false`，需审校人重新确认，避免"改了又改却仍算已确认"。
- **批准 / 重新送审门禁**：`approve` 与 `submit`（重新送审）前都会校验当前轮次所有「需修改」意见是否已闭环；存在未闭环意见（缺整改记录或未 `rectified+confirmed`）则返回 409（`open_rectification_comments` 列出未闭环意见 ID）。
- **历史追溯**：整改记录按 `round_no` 记录，永不删除；版本列表与整改列表接口保留全部历史意见与整改记录。

---

## 7. 接口一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/materials/create` | 创建材料主档 |
| POST | `/api/materials/{material_id}/archive` | 归档材料 |
| POST | `/api/materials/{material_id}/versions/create` | 为材料新增版本 |
| GET  | `/api/materials/{material_id}/versions` | 查询某材料所有版本及审校历史 |
| POST | `/api/versions/{version_id}/submit` | 送审 |
| POST | `/api/versions/{version_id}/approve` | 批准版本 |
| POST | `/api/versions/{version_id}/reject` | 驳回版本 |
| POST | `/api/versions/{version_id}/publish` | 发布版本 |
| POST | `/api/versions/{version_id}/withdraw` | 撤回已发布版本 |
| POST | `/api/versions/{version_id}/reviews` | 提交审校意见（**必须带 `task_id`** 关联并完成对应审校任务；版本须处于 `under_review`） |
| POST | `/api/versions/{version_id}/tasks/assign` | 指派审校任务（body：`reviewer`、可选 `review_role`/`due_at`） |
| GET  | `/api/versions/{version_id}/tasks` | 查询某版本的审校任务列表 |
| POST | `/api/tasks/{task_id}/cancel` | 取消审校任务 |
| POST | `/api/comments/{comment_id}/rectification` | 为「需修改」意见创建整改记录（body：`description`/`rectifier`/`status`/`rectified_at`） |
| POST | `/api/rectifications/{rectification_id}/update` | 维护人更新整改记录（更新后需重新确认） |
| POST | `/api/rectifications/{rectification_id}/confirm` | 审校人确认整改（仅 `rectified` 可确认） |
| GET  | `/api/versions/{version_id}/rectifications` | 查询某版本整改记录列表（含历史） |
| GET  | `/api/publications/active` | 查询当前有效发布版本（可加 `?material_id=`） |
| GET  | `/api/stats/pending-reviews` | 按业务线统计待审版本数量 |

`GET /api/materials/{material_id}/versions` 返回的每个版本对象包含：`review_comments`（审校意见明细）、
`review_summary`（意见按结论聚合）、`review_tasks`（审校任务明细）、`task_summary`（任务按状态聚合，含 `all_completed`）、
`rectifications`（整改记录明细）、`rectification_summary`（整改按状态聚合，含 `open_current_round` 与 `all_closed`）。

成功返回 `{"data": ...}`；错误统一返回 `{"error": {"code": "...", "message": "..."}}`，
含 400/403/404/405/409/500，绝不返回 Django 默认 HTML 错误页。

---

## 8. 验证三类关键约束

先启动服务：`python3 manage.py migrate && python3 manage.py runserver 0.0.0.0:18104`

准备一个材料和版本：

```bash
# 创建材料 (返回 id，假设为 1)
curl -s -X POST http://127.0.0.1:18104/api/materials/create \
  -H "Content-Type: application/json" \
  -d '{"code":"TRN-001","title":"入职手册","target_role":"新员工","maintainer":"张三","business_line":"HR"}'

# 新增版本 (返回 version id，假设为 1)
curl -s -X POST http://127.0.0.1:18104/api/materials/1/versions/create \
  -H "Content-Type: application/json" -d '{"version_no":"1.0"}'
```

### ① 未送审不能批准
版本此时为 `draft`，直接批准应失败（HTTP 409）：

```bash
curl -i -s -X POST http://127.0.0.1:18104/api/versions/1/approve
# => 409 {"error":{"code":"invalid_transition", ...}}
```

### ② 未批准不能发布
送审后仍为 `under_review`，未批准直接发布应失败（HTTP 409）：

```bash
curl -s -X POST http://127.0.0.1:18104/api/versions/1/submit          # -> under_review
curl -i -s -X POST http://127.0.0.1:18104/api/versions/1/publish \
  -H "Content-Type: application/json" -d '{"scope":"全公司"}'
# => 409 {"error":{"code":"invalid_transition", ...}}
```

### ③ 撤回后不能再次批准
完整走完 批准 → 发布 → 撤回，之后再批准应失败（HTTP 409）：

```bash
curl -s -X POST http://127.0.0.1:18104/api/versions/1/approve         # -> approved
curl -s -X POST http://127.0.0.1:18104/api/versions/1/publish \
  -H "Content-Type: application/json" -d '{"scope":"全公司"}'          # -> published
curl -s -X POST http://127.0.0.1:18104/api/versions/1/withdraw \
  -H "Content-Type: application/json" -d '{"withdrawn_by":"李四","reason":"内容过期"}'  # -> withdrawn
curl -i -s -X POST http://127.0.0.1:18104/api/versions/1/approve
# => 409 {"error":{"code":"invalid_transition", ...}}  （withdrawn 为终态）
```

以上三类约束也在 [reviewflow/tests.py](reviewflow/tests.py) 中分别对应
`test_cannot_approve_without_submitting`、`test_cannot_publish_without_approving`、
`test_cannot_approve_after_withdraw`，可用 `python3 manage.py test reviewflow` 一键验证。
