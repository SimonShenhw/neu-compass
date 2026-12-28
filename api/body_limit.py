"""Limit HTTP request bodies before admission. 中文：在分配名额前限制 HTTP 请求体大小。"""

import json

MAX_BODY_BYTES = 1024 * 1024
# Refusing 1 MB of unknown fields holds the event loop for about 0.2 s. /search and /chat take a place at the request
# guard first; the other writes do not, so theirs is no larger than a full request needs with every character escaped
# (12 bytes for an emoji): 30,000 characters for a Co-op upload, 8,000 for a draft check.
# 中文：驳回 1 MB 多余的字段要占住事件循环约 0.2 秒。/search、/chat 先过门禁；别的写接口不过，所以上限只留到「每一栏
# 都写满、每个字都转义」（一个表情 12 字节）：投稿 3 万字，核对草案 8,000 字。
_OTHER_BODY_BYTES = 128 * 1024
_BODY_BYTES = {"/search": MAX_BODY_BYTES, "/chat": MAX_BODY_BYTES, "/coop": 512 * 1024}
_BODY = json.dumps({"detail": "Request body is too large.", "error_type": "payload_too_large",
                    "status_code": 413}).encode("utf-8")


async def _refuse(send):
    await send({"type": "http.response.start", "status": 413, "headers": [
        (b"content-type", b"application/json"), (b"content-length", str(len(_BODY)).encode("ascii")),
        (b"cache-control", b"no-store")]})
    await send({"type": "http.response.body", "body": _BODY})


async def _read_request(receive, limit):
    # Reuse a single chunk and coalesce small chunks without keeping a list of ASGI messages.
    # 中文：单块直接复用，多块合并，避免保留一长串 ASGI 消息。
    body = bytearray()
    while True:
        message = await receive()
        chunk = message.get("body", b"")
        if len(body) + len(chunk) > limit:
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
        limit = _BODY_BYTES.get(scope.get("path", "").rstrip("/"), _OTHER_BODY_BYTES)
        for name, value in scope.get("headers", ()):
            if name.lower() == b"content-length":
                digits = value.strip(b" \t").lstrip(b"0")
                if digits.isdigit() and (len(digits) > len(str(limit)) or int(digits) > limit):
                    return await _refuse(send)

        # Finish counting before the guard spends a token or FastAPI starts parsing. Keep disconnects observable.
        # 中文：在门禁扣额度、FastAPI 解析之前数完字节，回放一次后仍能收到断开通知。
        request = await _read_request(receive, limit)
        if request is None:
            return await _refuse(send)

        async def replay():
            nonlocal request
            if request is None:
                return await receive()
            first, request = request, None
            return first

        await self.app(scope, replay, send)
