"""视图层：仅做请求解析、参数校验与响应序列化，业务规则在 services 层。"""
import json
from functools import wraps

from django.http import JsonResponse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.csrf import csrf_exempt

from . import services
from .exceptions import ValidationError
from .middleware import error_response
from .models import ReviewComment, VersionDraft


# ---------- 工具 ----------

def require_methods(methods):
    """HTTP 方法校验：方法不允许时返回统一 JSON 405，而不是 Django 默认 HTML 页。"""
    def decorator(view_func):
        @wraps(view_func)
        def wrapper(request, *args, **kwargs):
            if request.method not in methods:
                return error_response(
                    405,
                    'method_not_allowed',
                    f'该接口不支持 {request.method} 方法，允许: {", ".join(methods)}',
                )
            return view_func(request, *args, **kwargs)
        return wrapper
    return decorator

def parse_json_body(request):
    if not request.body:
        return {}
    try:
        data = json.loads(request.body.decode('utf-8'))
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ValidationError('请求体不是合法的 JSON')
    if not isinstance(data, dict):
        raise ValidationError('请求体必须是 JSON 对象')
    return data


def require_fields(data, fields):
    missing = [f for f in fields if data.get(f) in (None, '')]
    if missing:
        raise ValidationError(f'缺少必填字段: {", ".join(missing)}')
    return {f: data[f] for f in fields}


def dt(value):
    return timezone_iso(value)


def timezone_iso(value):
    return value.isoformat() if value else None


def parse_deadline(value, field='deadline'):
    parsed = parse_datetime(str(value))
    if parsed is None:
        raise ValidationError(f'{field} 必须是 ISO 8601 日期时间格式')
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed)
    return parsed


# ---------- 序列化 ----------

def material_json(m):
    return {
        'id': m.id,
        'code': m.code,
        'title': m.title,
        'target_position': m.target_position,
        'maintainer': m.maintainer,
        'business_line': m.business_line,
        'is_archived': m.is_archived,
        'created_at': dt(m.created_at),
    }


def task_json(t):
    return {
        'id': t.id,
        'version_id': t.version_id,
        'reviewer': t.reviewer,
        'reviewer_role': t.reviewer_role,
        'deadline': dt(t.deadline),
        'status': t.status,
        'completed_at': dt(t.completed_at),
        'created_at': dt(t.created_at),
    }


def rectification_json(r):
    if r is None:
        return None
    return {
        'id': r.id,
        'comment_id': r.comment_id,
        'handler': r.handler,
        'note': r.note,
        'status': r.status,
        'rectified_at': dt(r.rectified_at),
        'is_confirmed': r.is_confirmed,
        'confirmed_by': r.confirmed_by,
        'confirmed_at': dt(r.confirmed_at),
        'created_at': dt(r.created_at),
        'updated_at': dt(r.updated_at),
    }


def comment_json(c):
    return {
        'id': c.id,
        'task_id': c.task_id,
        'reviewer': c.reviewer,
        'reviewer_role': c.reviewer_role,
        'content': c.content,
        'conclusion': c.conclusion,
        'rectification': rectification_json(
            getattr(c, 'rectification', None)
        ),
        'submitted_at': dt(c.submitted_at),
    }


def review_summary_json(v):
    """版本审校进度汇总：任务按状态计数、意见按结论计数、整改闭环统计。"""
    tasks = list(v.review_tasks.all())
    comments = list(v.comments.all())
    submitted = sum(1 for t in tasks if t.status == 'submitted')
    pending = sum(1 for t in tasks if t.status == 'pending')
    cancelled = sum(1 for t in tasks if t.status == 'cancelled')
    active = submitted + pending  # 未取消的任务数（需完成的任务）
    changes = [c for c in comments if c.conclusion == 'changes_requested']
    closed = sum(
        1 for c in changes
        if getattr(c, 'rectification', None) is not None
        and c.rectification.status == 'rectified'
        and c.rectification.is_confirmed
    )
    return {
        'task_total': len(tasks),
        'task_pending': pending,
        'task_submitted': submitted,
        'task_cancelled': cancelled,
        # 已完成 / 需完成，如 "2/3"；无待完成任务时视为完成
        'task_progress': f'{submitted}/{active}',
        'all_tasks_done': pending == 0,
        'comment_total': len(comments),
        'comment_pass': sum(1 for c in comments if c.conclusion == 'pass'),
        'comment_changes_requested': len(changes),
        # 整改闭环：需整改意见总数 / 已完成闭环确认数
        'rectification_total': len(changes),
        'rectification_closed': closed,
        'all_rectifications_closed': closed == len(changes),
    }


def version_json(v, include_comments=False):
    data = {
        'id': v.id,
        'material_id': v.material_id,
        'version_no': v.version_no,
        'content_summary': v.content_summary,
        'change_note': v.change_note,
        'status': v.status,
        'created_at': dt(v.created_at),
    }
    if include_comments:
        data['review_summary'] = review_summary_json(v)
        data['review_tasks'] = [task_json(t) for t in v.review_tasks.all()]
        data['comments'] = [comment_json(c) for c in v.comments.all()]
    return data


def release_json(r):
    return {
        'id': r.id,
        'version_id': r.version_id,
        'published_at': dt(r.published_at),
        'scope': r.scope,
        'release_note': r.release_note,
        'is_active': r.is_active,
    }


def withdrawal_json(w):
    return {
        'id': w.id,
        'release_id': w.release_id,
        'withdrawn_by': w.withdrawn_by,
        'reason': w.reason,
        'withdrawn_at': dt(w.withdrawn_at),
        'impact_note': w.impact_note,
    }


# ---------- 材料 ----------

@csrf_exempt
@require_methods(['POST'])
def material_create(request):
    data = parse_json_body(request)
    fields = require_fields(
        data, ['code', 'title', 'target_position', 'maintainer', 'business_line']
    )
    material = services.create_material(**fields)
    return JsonResponse({'material': material_json(material)}, status=201)


@csrf_exempt
@require_methods(['POST'])
def material_archive(request, material_id):
    material = services.get_material(material_id)
    services.archive_material(material)
    return JsonResponse({'material': material_json(material)})


# ---------- 版本 ----------

@csrf_exempt
@require_methods(['POST'])
def version_create(request, material_id):
    material = services.get_material(material_id)
    data = parse_json_body(request)
    fields = require_fields(data, ['version_no', 'content_summary'])
    version = services.create_version(
        material, change_note=data.get('change_note', ''), **fields
    )
    return JsonResponse({'version': version_json(version)}, status=201)


@csrf_exempt
@require_methods(['POST'])
def version_submit(request, version_id):
    version = services.get_version(version_id)
    services.submit_for_review(version)
    return JsonResponse({'version': version_json(version)})


@csrf_exempt
@require_methods(['POST'])
def version_approve(request, version_id):
    version = services.get_version(version_id)
    services.approve_version(version)
    return JsonResponse({'version': version_json(version)})


@csrf_exempt
@require_methods(['POST'])
def version_reject(request, version_id):
    version = services.get_version(version_id)
    services.reject_version(version)
    return JsonResponse({'version': version_json(version)})


@csrf_exempt
@require_methods(['POST'])
def version_publish(request, version_id):
    version = services.get_version(version_id)
    data = parse_json_body(request)
    fields = require_fields(data, ['scope'])
    release = services.publish_version(
        version, release_note=data.get('release_note', ''), **fields
    )
    return JsonResponse(
        {'release': release_json(release), 'version': version_json(version)},
        status=201,
    )


@require_methods(['GET'])
def material_versions(request, material_id):
    """某材料所有版本及各自的审校历史。"""
    material = services.get_material(material_id)
    versions = services.material_versions_with_comments(material)
    return JsonResponse({
        'material': material_json(material),
        'versions': [version_json(v, include_comments=True) for v in versions],
    })


# ---------- 审校任务 ----------

@csrf_exempt
@require_methods(['POST'])
def task_assign(request, version_id):
    """指派审校任务，支持单个或批量：{"assignees": [{reviewer, reviewer_role, deadline}, ...]}
    也兼容单条 {"reviewer": ..., "reviewer_role": ..., "deadline": ...}。"""
    version = services.get_version(version_id)
    data = parse_json_body(request)
    if 'assignees' in data:
        assignees = data['assignees']
        if not isinstance(assignees, list) or not assignees:
            raise ValidationError('assignees 必须是非空数组')
    else:
        assignees = [data]
    normalized = []
    for i, item in enumerate(assignees):
        if not isinstance(item, dict):
            raise ValidationError(f'assignees[{i}] 必须是 JSON 对象')
        fields = require_fields(item, ['reviewer', 'reviewer_role', 'deadline'])
        fields['deadline'] = parse_deadline(
            fields['deadline'], field=f'assignees[{i}].deadline'
        )
        normalized.append(fields)
    tasks = services.assign_tasks(version, normalized)
    return JsonResponse({'tasks': [task_json(t) for t in tasks]}, status=201)


@csrf_exempt
@require_methods(['POST'])
def task_cancel(request, task_id):
    task = services.get_task(task_id)
    services.cancel_task(task)
    return JsonResponse({'task': task_json(task)})


@require_methods(['GET'])
def version_tasks(request, version_id):
    version = services.get_version(version_id)
    tasks = version.review_tasks.order_by('created_at', 'id')
    return JsonResponse({'tasks': [task_json(t) for t in tasks]})


# ---------- 审校意见 ----------

@csrf_exempt
@require_methods(['POST'])
def comment_create(request, version_id):
    """提交审校意见：必须关联该版本的待处理审校任务，
    审校人与角色取自任务，提交后任务自动完成。"""
    version = services.get_version(version_id)
    data = parse_json_body(request)
    fields = require_fields(data, ['task_id', 'content', 'conclusion'])
    valid = {c.value for c in ReviewComment.Conclusion}
    if fields['conclusion'] not in valid:
        raise ValidationError(
            f'conclusion 必须是以下之一: {", ".join(sorted(valid))}'
        )
    task = services.get_task(fields.pop('task_id'))
    comment = services.add_comment(version, task, **fields)
    return JsonResponse({'comment': comment_json(comment)}, status=201)


# ---------- 整改闭环 ----------

@csrf_exempt
@require_methods(['POST'])
def rectification_create(request, comment_id):
    """为 changes_requested 意见创建整改记录（body: handler, note）。"""
    comment = services.get_comment(comment_id)
    data = parse_json_body(request)
    fields = require_fields(data, ['handler', 'note'])
    rectification = services.create_rectification(comment, **fields)
    return JsonResponse(
        {'rectification': rectification_json(rectification)}, status=201
    )


@csrf_exempt
@require_methods(['POST'])
def rectification_update(request, rectification_id):
    """更新整改说明/整改人/状态（body 可选: handler, note, status=pending|rectified）。"""
    rectification = services.get_rectification(rectification_id)
    data = parse_json_body(request)
    status = data.get('status')
    if status is not None and status not in ('pending', 'rectified'):
        raise ValidationError('status 只允许设置为 pending 或 rectified')
    rectification = services.update_rectification(
        rectification,
        handler=data.get('handler'),
        note=data.get('note'),
        status=status,
    )
    return JsonResponse({'rectification': rectification_json(rectification)})


@csrf_exempt
@require_methods(['POST'])
def rectification_confirm(request, rectification_id):
    """审校人确认整改结果（body: confirmed_by, outcome=confirm|reject）。"""
    rectification = services.get_rectification(rectification_id)
    data = parse_json_body(request)
    fields = require_fields(data, ['confirmed_by', 'outcome'])
    rectification = services.confirm_rectification(rectification, **fields)
    return JsonResponse({'rectification': rectification_json(rectification)})


@require_methods(['GET'])
def version_rectifications(request, version_id):
    """某版本下所有需整改意见及其整改记录列表。"""
    version = services.get_version(version_id)
    comments = services.version_rectifications(version)
    return JsonResponse({
        'rectifications': [
            {
                'comment_id': c.id,
                'reviewer': c.reviewer,
                'content': c.content,
                'rectification': rectification_json(
                    getattr(c, 'rectification', None)
                ),
            }
            for c in comments
        ]
    })


# ---------- 发布 / 撤回 ----------

@csrf_exempt
@require_methods(['POST'])
def release_withdraw(request, release_id):
    data = parse_json_body(request)
    fields = require_fields(data, ['withdrawn_by', 'reason'])
    withdrawal = services.withdraw_release(
        release_id, impact_note=data.get('impact_note', ''), **fields
    )
    return JsonResponse({'withdrawal': withdrawal_json(withdrawal)}, status=201)


@require_methods(['GET'])
def material_current_release(request, material_id):
    material = services.get_material(material_id)
    release = services.current_release(material)
    if release is None:
        return JsonResponse({'release': None})
    data = release_json(release)
    data['version'] = version_json(release.version)
    return JsonResponse({'release': data})


# ---------- 统计 ----------

@require_methods(['GET'])
def pending_review_stats(request):
    return JsonResponse({'stats': services.pending_review_stats()})
