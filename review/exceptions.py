"""业务错误类型，视图层统一转换为 JSON 错误响应。"""


class ApiError(Exception):
    status = 400
    code = 'bad_request'

    def __init__(self, message, status=None, code=None):
        super().__init__(message)
        self.message = message
        if status is not None:
            self.status = status
        if code is not None:
            self.code = code


class NotFoundError(ApiError):
    status = 404
    code = 'not_found'


class ValidationError(ApiError):
    status = 400
    code = 'validation_error'


class ConflictError(ApiError):
    status = 409
    code = 'conflict'


class StateTransitionError(ConflictError):
    code = 'invalid_state_transition'
