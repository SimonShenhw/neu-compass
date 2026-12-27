"""Limit HTTP request bodies before admission. 中文：在分配名额前限制 HTTP 请求体大小。"""

import json

MAX_BODY_BYTES = 1024 * 1024
_BODY = json.dumps({"detail": "Request body exceeds 1 MiB.", "error_type": "payload_too_large",
                    "status_code": 413}).encode("utf-8")


async def _refuse(send):
    await send({"type": "http.response.start", "status": 413, "headers": [
        (b"content-type", b"application/json"), (b"content-length", str(len(_BODY)).encode("ascii")),
        (b"cache-control", b"no-store")]})
    await send({"type": "http.response.body", "body": _BODY})


async def _read_request(receive):
    # Reuse a single chunk and coalesce small chunks without keeping a list of ASGI messages.
    # 中文：单块直接复用，多块合并，避免保留一长串 ASGI 消息。
    body = bytearray()
    while True:
        message = await receive()
        chunk = message.get("body", b"")
        if len(body) + len(chunk) > MAX_BODY_BYTES:
            return None
        if not message.get("more_body", False):
            if not body or message["type"] == "http.disconnect":
                return message
            body.extend(chunk)
            return {"type": "http.request", "body": bytes(body)}
        body.extend(chunk)


class BodyLimitMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        for name, value in scope.get("headers", ()):
            if name.lower() == b"content-length":
                digits = value.strip(b" \t").lstrip(b"0")
                if digits.isdigit() and (len(digits) > len(str(MAX_BODY_BYTES)) or int(digits) > MAX_BODY_BYTES):
                    return await _refuse(send)

        # Finish counting before the guard spends a token or FastAPI starts parsing. Keep disconnects observable.
        # 中文：在门禁扣额度、FastAPI 解析之前数完字节，回放一次后仍能收到断开通知。
        request = await _read_request(receive)
        if request is None:
            return await _refuse(send)

        async def replay():
            nonlocal request
            if request is None:
                return await receive()
            first, request = request, None
            return first

        await self.app(scope, replay, send)
