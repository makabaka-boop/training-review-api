from django.http import JsonResponse
from django.urls import include, path

urlpatterns = [
    path('api/', include('review.urls')),
]


def json_404(request, exception=None):
    """未匹配路由也返回统一 JSON，而不是 Django 默认 HTML 错误页。"""
    return JsonResponse(
        {'error': {'code': 'not_found', 'message': '资源不存在'}}, status=404
    )


handler404 = json_404
