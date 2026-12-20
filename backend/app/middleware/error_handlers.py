import logging

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

logger = logging.getLogger("tlearn.errors")


def _safe_errors(exc: RequestValidationError) -> list[dict[str, object]]:
    """Field path + message + type only. Pydantic's `input` (the raw submitted
    value -- may be a password) and `ctx` are dropped so they are never echoed."""
    return [
        {"loc": e.get("loc"), "msg": e.get("msg"), "type": e.get("type")}
        for e in jsonable_encoder(exc.errors())
    ]


INTERNAL_ERROR_BODY = {"message": "Đã có lỗi xảy ra ở máy chủ.", "code": "internal_error"}


class UnhandledErrorMiddleware:
    """Turn an unhandled exception into the same JSON 500 as the Exception handler below, but INSIDE the CORS
    middleware. Starlette runs the `Exception` handler in ServerErrorMiddleware, which sits outside every user
    middleware, so its 500 carried no CORS headers and the browser reported a CORS error instead of the 500
    (Round 16 defect R16-D04). Pure ASGI (not BaseHTTPMiddleware) so streaming responses (SSE chat) are untouched.
    If the response has already started, the exception is re-raised unchanged."""

    def __init__(self, app) -> None:  # noqa: ANN001
        self.app = app

    async def __call__(self, scope, receive, send) -> None:  # noqa: ANN001
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def _send(message) -> None:  # noqa: ANN001
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, _send)
        except Exception:
            if started:
                raise
            logger.exception("Unhandled exception on %s %s", scope.get("method"), scope.get("path"))
            await JSONResponse(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, content=INTERNAL_ERROR_BODY)(scope, receive, send)


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(HTTPException)
    async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"message": exc.detail, "code": "http_error"},
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content={
                "message": "Dữ liệu gửi lên không hợp lệ.",
                "code": "validation_error",
                "errors": _safe_errors(exc),
            },
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled exception on %s %s", request.method, request.url.path)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"message": "Đã có lỗi xảy ra ở máy chủ.", "code": "internal_error"},
        )
