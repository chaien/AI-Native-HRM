"""Test chạy qua HTTP + JWT + MCP client thật, trên PostgreSQL thật (HR_TEST_ADMIN_URL)."""

import asyncio
import json
import os
from types import SimpleNamespace

import httpx2
import psycopg
import pytest
from mcp.client.client import Client
from mcp.client.streamable_http import streamable_http_client

from hrm import cli
from hrm.config import Settings
from hrm.mcp_layer.server import build_app
from hrm.storage.db import migrate

ADMIN = os.environ.get("HR_TEST_ADMIN_URL", "postgresql://hradmin:x@localhost:5432/hrm_test")


@pytest.fixture(scope="module")  # mỗi tệp test bắt đầu từ dữ liệu mẫu mới
async def env(tmp_path_factory):
    with psycopg.connect(ADMIN, autocommit=True) as c:
        assert "test" in c.info.dbname, "Chỉ chạy test trên database có 'test' trong tên"
        c.execute("DROP SCHEMA IF EXISTS hr CASCADE")
    migrate(ADMIN, "hr_app")
    cli.seed_demo(ADMIN)
    keys = tmp_path_factory.mktemp("keys")
    cli.dev_keygen(keys)
    app_url = psycopg.conninfo.make_conninfo(ADMIN, user="hr_app", password="hr_app")
    cfg = Settings(_env_file=None, db_url=app_url, public_url="http://testserver/mcp", issuer="http://idp.test", jwks_file=keys / "jwks.json",
                   attendance_source="simulated", user_per_minute=100_000, user_per_hour=100_000, ip_per_minute=100_000, login_per_minute=100_000)
    app = build_app(cfg)
    # anyio đòi mở và đóng lifespan trong cùng một task
    ready, stop = asyncio.Event(), asyncio.Event()

    async def life():
        async with app.router.lifespan_context(app):
            ready.set()
            await stop.wait()

    task = asyncio.create_task(life())
    waiter = asyncio.create_task(ready.wait())
    await asyncio.wait({task, waiter}, return_when=asyncio.FIRST_COMPLETED)
    if task.done():
        task.result()
    yield SimpleNamespace(app=app, cfg=cfg, keys=keys, app_url=app_url)
    stop.set()
    await task


class As:
    """Người dùng gọi MCP."""

    def __init__(self, env, who):
        self.env, self.who = env, who

    def http(self, token=None):
        token = token or cli.dev_token(self.env.cfg, f"demo-{self.who}", d=self.env.keys)
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=self.env.app), base_url="http://testserver",
                                  headers={"Authorization": f"Bearer {token}"})

    async def tools(self):
        async with self.http() as h, Client(streamable_http_client("http://testserver/mcp", http_client=h)) as c:
            return {t.name: t for t in (await c.list_tools()).tools}

    async def __call__(self, tool, /, **args):
        async with self.http() as h, Client(streamable_http_client("http://testserver/mcp", http_client=h)) as c:
            r = await c.call_tool(tool, args)
        text = r.content[0].text
        return SimpleNamespace(error=text) if r.is_error else json.loads(text)


@pytest.fixture
def as_(env):
    return lambda who: As(env, who)


@pytest.fixture
def admin_db(env):
    with psycopg.connect(ADMIN, autocommit=True) as c:
        yield c
