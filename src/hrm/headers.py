"""Thêm header bảo mật vào mọi phản hồi."""


def hsts(scheme: str) -> list[tuple[bytes, bytes]]:
    """Trình duyệt chỉ vào bằng HTTPS trong một năm tới. Chỉ gửi khi địa chỉ thật là HTTPS; không áp cho tên miền con của công ty."""
    return [(b"strict-transport-security", b"max-age=31536000")] if scheme == "https" else []


class ExtraHeaders:
    def __init__(self, app, headers: list[tuple[bytes, bytes]]):
        self.app, self.headers = app, headers

    async def __call__(self, scope, receive, send):
        async def add(msg):
            if msg["type"] == "http.response.start":
                msg["headers"] = [*msg["headers"], *self.headers]
            await send(msg)
        await self.app(scope, receive, add if scope["type"] == "http" else send)
