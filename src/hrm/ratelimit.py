"""Giới hạn tần suất gọi, đếm trong bộ nhớ của từng tiến trình (chạy N bản thì mức thực tế tối đa gấp N lần)."""

import ipaddress
import time
from collections.abc import Callable
from typing import Literal

from starlette.responses import JSONResponse

MAX_KEYS = 50_000


class Limiter:
    """Cửa sổ cố định: mỗi khoá được `limit` lượt trong `seconds` giây."""

    def __init__(self, limit: int, seconds: int, clock: Callable[[], float] = time.monotonic):
        self.limit, self.seconds, self.clock = limit, seconds, clock
        self.window, self.counts = -1, {}

    def hit(self, key: str) -> Literal["ok", "first", "over"]:
        """`first`: lượt đầu tiên bị chặn trong cửa sổ này, để nơi gọi chỉ ghi nhật ký một lần."""
        now = int(self.clock() // self.seconds)
        if now != self.window:
            self.window, self.counts = now, {}
        if key not in self.counts and len(self.counts) >= MAX_KEYS:
            key = "*"  # quá nhiều khoá lạ: dùng chung một suất thay vì phình bộ nhớ
        n = self.counts[key] = self.counts.get(key, 0) + 1
        return "ok" if n <= self.limit else "first" if n == self.limit + 1 else "over"


def client_ip(scope: dict, hops: int) -> str:
    """Địa chỉ người gọi. `hops` là số proxy tin cậy phía trước; chỉ đọc phần X-Forwarded-For do chính các proxy đó ghi."""
    ip = (scope.get("client") or ("?",))[0]
    if hops:
        chain = [p.strip() for k, v in scope["headers"] if k == b"x-forwarded-for" for p in v.decode("latin-1").split(",")]
        if len(chain) >= hops:
            ip = chain[-hops]
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return ip[:64]
    # Một thuê bao IPv6 có cả dải /64, nên tính theo dải
    return str(ipaddress.ip_network((a, 64), strict=False)) if a.version == 6 else str(a)


class IpLimit:
    """Middleware ASGI. `rule(path)` trả (nhóm, số lượt mỗi phút), hoặc None nếu không giới hạn."""

    def __init__(self, app, rule: Callable[[str], tuple[str, int] | None], hops: int):
        self.app, self.rule, self.hops = app, rule, hops
        self.limiters: dict[str, Limiter] = {}

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and (r := self.rule(scope["path"])):
            group, limit = r
            limiter = self.limiters.setdefault(group, Limiter(limit, 60))
            if limiter.hit(client_ip(scope, self.hops)) != "ok":
                return await JSONResponse({"error": "too_many_requests"}, 429, {"retry-after": "60"})(scope, receive, send)
        await self.app(scope, receive, send)
