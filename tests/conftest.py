"""Fixtures: a local, scriptable stand-in for the CatGenie cloud."""

from __future__ import annotations

import time
from collections import deque
from typing import TYPE_CHECKING, Any

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from custom_components.petnovations import api
from custom_components.petnovations.const import DEFAULT_SECRET, ENDPOINT_REFRESH

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

REFRESH_TOKEN = "refresh-token"

# Responses as the real service sends them (captured from the live API).
GATEWAY_UNAUTHORIZED = (401, {"message": "Unauthorized"})
GATEWAY_FORBIDDEN = (403, {"message": "Forbidden"})
TOKEN_NOT_VALID = (403, {"code": "TOKEN_NOT_VALID", "message": "token is not valid"})

DEVICES_PATH = "/device/device/v2"
NOTIFICATIONS_PATH = "/notification/v1/push/user"


class FakeCloud:
    """Stand-in for iot.petnovations.com.

    By default it behaves like the healthy service. Queue ``(status, body)``
    pairs in ``refresh_script`` / ``api_script`` to answer the next requests
    differently, or set ``api_default`` to answer every API request that way.
    """

    def __init__(self) -> None:
        """Initialize a healthy cloud."""
        self.url = ""
        self.refresh_script: deque[tuple[int, Any]] = deque()
        self.api_script: deque[tuple[int, Any]] = deque()
        self.api_default: tuple[int, Any] | None = None
        self.token_lifetime = 1800.0
        self.device: dict[str, Any] = {
            "manufacturerId": "CG0001",
            "name": "Litter Box",
            "fwVersion": "8.7.205R",
            "operationStatus": {"state": 0, "progress": 0},
        }
        # What the client sent: the Authorization header of each refresh, and
        # (path, Authorization header) of each API request.
        self.refresh_calls: list[str | None] = []
        self.api_calls: list[tuple[str, str | None]] = []

    def calls_to(self, path: str) -> int:
        """Return how many API requests hit ``path``."""
        return sum(1 for called, _ in self.api_calls if called == path)

    async def refresh(self, request: web.Request) -> web.Response:
        """Answer the token refresh endpoint."""
        self.refresh_calls.append(request.headers.get("Authorization"))
        if self.refresh_script:
            status, body = self.refresh_script.popleft()
            return web.json_response(body, status=status)
        expiration = int((time.time() + self.token_lifetime) * 1000)
        return web.json_response(
            {
                "token": f"access-{len(self.refresh_calls)}",
                "refreshToken": REFRESH_TOKEN,
                "expiration": str(expiration),
            },
        )

    async def api(self, request: web.Request) -> web.Response:
        """Answer every other endpoint."""
        authorization = request.headers.get("Authorization")
        self.api_calls.append((request.path, authorization))
        if authorization is None:
            # The real gateway refuses a request that carries no token.
            status, body = GATEWAY_FORBIDDEN
        elif self.api_script:
            status, body = self.api_script.popleft()
        elif self.api_default is not None:
            status, body = self.api_default
        elif request.path == DEVICES_PATH:
            status, body = 200, {"thingList": [self.device]}
        elif request.path == NOTIFICATIONS_PATH:
            status, body = 200, {"notifications": []}
        else:
            status, body = 200, {}
        return web.json_response(body, status=status)


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Let Home Assistant load the integration under test."""


@pytest.fixture(autouse=True)
def no_refresh_retry_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    """Do not wait before confirming a rejected refresh token."""
    monkeypatch.setattr(api, "REFRESH_REJECT_RETRY_DELAY", 0)


@pytest.fixture
async def cloud(socket_enabled: None) -> AsyncIterator[FakeCloud]:
    """Run a fake cloud on localhost (the test harness blocks sockets by default)."""
    fake = FakeCloud()
    app = web.Application()
    app.router.add_post(ENDPOINT_REFRESH, fake.refresh)
    app.router.add_route("*", "/{tail:.*}", fake.api)
    server = TestServer(app)
    await server.start_server()
    fake.url = str(server.make_url("/"))
    yield fake
    await server.close()


@pytest.fixture
async def client(cloud: FakeCloud) -> AsyncIterator[api.CatGenieApiClient]:
    """Return an API client talking to the fake cloud."""
    async with aiohttp.ClientSession(base_url=cloud.url) as session:
        yield api.CatGenieApiClient(
            refresh_token=REFRESH_TOKEN,
            secret=DEFAULT_SECRET,
            session=session,
        )
