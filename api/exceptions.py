"""API exception handling."""

from rest_framework.views import exception_handler


def harvest_exception_handler(exc, context):
    response = exception_handler(exc, context)
    if response is None:
        return None
    request = context.get("request")
    detail = response.data
    message = detail.get("detail", detail) if isinstance(detail, dict) else detail
    request_id = ""
    if request is not None:
        request_id = getattr(request, "request_id", "") or request.headers.get("X-Request-ID", "")
    response.data = {
        "error": {
            "code": getattr(exc, "default_code", "error"),
            "message": str(message),
            "request_id": request_id,
            "details": detail if isinstance(detail, dict) else {},
        }
    }
    return response
