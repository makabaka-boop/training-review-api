"""统一 JSON 错误处理：任何未捕获异常都不会暴露 Django 默认 HTML 错误页。"""
import json
import logging

from django.http import Http404, JsonResponse
from django.core.exceptions import PermissionDenied

from .exceptions import ApiError

logger = logging.getLogger(__name__)


def error_response(status, code, message):
    return JsonResponse(
        {'error': {'code': code, 'message': message}}, status=status
    )


class JsonErrorMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_exception(self, request, exception):
        if isinstance(exception, ApiError):
            return error_response(exception.status, exception.code, exception.message)
        if isinstance(exception, Http404):
            return error_response(404, 'not_found', '资源不存在')
        if isinstance(exception, PermissionDenied):
            return error_response(403, 'forbidden', '没有访问权限')
        logger.exception('未处理异常: %s', exception)
        return error_response(500, 'internal_error', '服务器内部错误')
