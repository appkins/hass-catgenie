"""Sample API Client."""

from __future__ import annotations

import asyncio
import json
import socket
import time
from datetime import UTC, datetime
from typing import Any

import aiohttp

from .const import (
    ENDPOINT_REFRESH,
    ENDPOINT_REFRESH_SIGN_PATH,
    HOST,
    LOGGER,
    REFRESH_REJECT_RETRY_DELAY,
    TOKEN_REFRESH_MARGIN,
)
from .data import GenerateLoginCodeRequest, LoginRequest, LoginResponse
from .signing import build_phone_token, deobfuscate_secret, generate_signature_headers

# Default headers sent with every request (mirrors the mobile app).
DEFAULT_HEADERS: dict[str, str] = {
    aiohttp.hdrs.HOST: HOST,
    # The Android app uses React Native's OkHttp default UA (it sets none itself).
    aiohttp.hdrs.USER_AGENT: "okhttp/4.9.2",
    aiohttp.hdrs.CONNECTION: "keep-alive",
    aiohttp.hdrs.ACCEPT: "application/json, text/plain, */*",
    aiohttp.hdrs.ACCEPT_ENCODING: "gzip, deflate, br",
    aiohttp.hdrs.ACCEPT_LANGUAGE: "en-US",
}


def async_create_session() -> aiohttp.ClientSession:
    """Create the API ClientSession.

    A dedicated session is used (rather than Home Assistant's shared one)
    because it must use aiohttp's ``ThreadedResolver``. HA's shared session uses
    the async (aiodns/pycares) resolver, and ``pycares`` >= 5 changed
    ``Channel.getaddrinfo()`` in a way that crashes ``aiodns`` 3.5.0 (the version
    HA pins). The threaded resolver sidesteps that and keeps DNS working
    regardless of the installed ``pycares`` version.

    The caller owns the session and must close it (e.g. via
    ``entry.async_on_unload(session.close)``).
    """
    connector = aiohttp.TCPConnector(resolver=aiohttp.ThreadedResolver())
    return aiohttp.ClientSession(
        base_url=f"https://{HOST}",
        connector=connector,
        headers=DEFAULT_HEADERS,
    )


class CatGenieApiClientError(Exception):
    """Exception to indicate a general API error."""


class CatGenieApiClientCommunicationError(
    CatGenieApiClientError,
):
    """Exception to indicate a communication error."""


class CatGenieApiClientAuthenticationError(
    CatGenieApiClientError,
):
    """The credentials were rejected; the user has to log in again.

    Raised only when the backend turns down the refresh token itself (or a login
    code). A ``401``/``403`` on an ordinary API call never means this: refresh
    tokens are valid for years and are not rotated.
    """


class CatGenieApiClientForbiddenError(
    CatGenieApiClientError,
):
    """The API refused a request although the credentials are valid (403).

    The gateway does this for a while to a client it has stopped serving. It
    clears on its own, so callers should back off and retry, not re-authenticate.
    """


class _AccessTokenRejectedError(CatGenieApiClientError):
    """The API answered 401: the access token expired or is no longer accepted."""


def _verify_response_or_raise(response: aiohttp.ClientResponse) -> None:
    """Raise the matching client error for an unsuccessful API response.

    The gateway answers ``401 {"message": "Unauthorized"}`` for an expired or
    invalid access token and ``403 {"message": "Forbidden"}`` when it refuses the
    request whatever the token. Neither says anything about the refresh token.
    """
    if response.status == 401:
        msg = "Access token rejected by the API (401)"
        raise _AccessTokenRejectedError(msg)
    if response.status == 403:
        msg = "Request refused by the API (403 Forbidden)"
        raise CatGenieApiClientForbiddenError(msg)
    response.raise_for_status()


async def _decode_json(response: aiohttp.ClientResponse) -> Any:
    """Decode a response body as JSON.

    Centralised so every call site handles the API's quirks identically: some
    endpoints serve JSON with a ``text/plain`` content type (so the built-in
    ``response.json()`` content-type check is bypassed) and others return an
    empty ``200`` body (e.g. configuration writes). A non-JSON body is returned
    verbatim.
    """
    body = await response.text()
    if not body:
        return None
    try:
        return json.loads(body)
    except ValueError:
        return body


class CatGenieApiClient:
    """Sample API Client."""

    def __init__(
        self,
        refresh_token: str,
        session: aiohttp.ClientSession,
        secret: str,
    ) -> None:
        """Sample API Client."""
        self._refresh_token = refresh_token
        self._secret = secret
        self._new_secret: str | None = None
        self._access_token: str | None = None
        self._session = session
        self._token_expiration = datetime.now(UTC)
        # Serializes token renewal so concurrent callers share one refresh.
        self._refresh_lock = asyncio.Lock()
        self._request_count = 0
        self._started = time.monotonic()

    @property
    def request_stats(self) -> str:
        """Describe the request volume of this client, for diagnostics."""
        hours = (time.monotonic() - self._started) / 3600
        return f"{self._request_count} requests sent in the last {hours:.1f} h"

    def _check_secret_rotation(self, response: aiohttp.ClientResponse) -> None:
        """Update the signing secret if the server sent a rotated one."""
        header = response.headers.get("x-access-control-allow-headers", "")
        if not header:
            return
        new_secret = deobfuscate_secret(header)
        if len(new_secret) == 84 and new_secret != self._secret:
            LOGGER.debug("Signing secret rotated by server")
            self._secret = new_secret
            self._new_secret = new_secret

    def consume_secret_update(self) -> str | None:
        """Return the rotated secret (if any) and clear the pending flag."""
        secret = self._new_secret
        self._new_secret = None
        return secret

    async def async_get_first_device(self) -> Any:
        """Get data from the API."""
        resp = await self.async_get_devices()
        return resp[0]

    async def async_get_devices(self) -> list[dict[str, Any]]:
        """Obtain the list of devices associated to a user."""
        resp = await self._api_wrapper(
            aiohttp.hdrs.METH_GET,
            url="/device/device/v2",
            params={"useFleetIndexAndGetRealConnectivity": "false"},
        )
        return resp["thingList"]

    async def async_get_device_status(self, device_id: str) -> Any:
        """Obtain the list of devices associated to a user."""
        return await self._api_wrapper(
            method=aiohttp.hdrs.METH_GET,
            url=f"/device/management/{device_id}/operation/status",
        )

    async def async_device_operation(self, device_id: str, state: int = 1) -> Any:
        """Obtain the list of devices associated to a user."""
        return await self._api_wrapper(
            method=aiohttp.hdrs.METH_POST,
            url=f"/device/management/{device_id}/operation",
            data={"state": state},
        )

    async def async_set_mode(
        self,
        device_id: str,
        *,
        mode: int,
        manual: int,
        schedule: list[str] | None = None,
    ) -> Any:
        """Set the device activation mode.

        ``mode``: 0 = cat activation, 1 = time activation.
        ``manual``: 1 enables manual mode (takes precedence over ``mode``).
        ``schedule``: required when ``mode`` is 1 (time activation),
        e.g. ``["08:31:00"]``.
        """
        body: dict[str, Any] = {"mode": mode, "manual": manual}
        if schedule is not None:
            body["schedule"] = schedule
        return await self._api_wrapper(
            method=aiohttp.hdrs.METH_PUT,
            url=f"/device/management/{device_id}/configuration",
            data=body,
        )

    async def async_set_child_lock(self, device_id: str, *, enabled: bool) -> Any:
        """Enable or disable the child lock.

        Sent as the ``childLock`` configuration field (1 = locked, 0 = open).
        """
        return await self.async_set_configuration(
            device_id, childLock=1 if enabled else 0
        )

    async def async_set_configuration(self, device_id: str, **fields: Any) -> Any:
        """Update arbitrary device configuration fields.

        ``fields`` are the camelCase API keys of the ``configuration`` object
        (e.g. ``catDelay``, ``volumeLevel``, ``extraDry``,
        ``binaryElements={"EXTRA_WASH": True}``). The device accepts partial
        updates, so only the supplied keys are changed.
        """
        return await self._api_wrapper(
            method=aiohttp.hdrs.METH_PUT,
            url=f"/device/management/{device_id}/configuration",
            data=fields,
        )

    async def async_get_notifications(self) -> list[dict[str, Any]]:
        """Return the user's push-notification feed (cat visits, cycles, etc.).

        This is the pollable counterpart to the app's ``notification/v1/mobile/
        attach`` registration: HA has no FCM token to register for real push, so
        we read the same events the cloud would have pushed.
        """
        resp = await self._api_wrapper(
            method=aiohttp.hdrs.METH_GET,
            url="/notification/v1/push/user",
        )
        if isinstance(resp, dict):
            for key in ("notifications", "pushList", "pushes", "content"):
                value = resp.get(key)
                if isinstance(value, list):
                    return value
            return []
        if isinstance(resp, list):
            return resp
        return []

    async def async_approve_firmware_update(
        self,
        device_id: str,
        version: str,
        configuration_id: str | None = None,
    ) -> Any:
        """Approve a pending firmware update.

        Mirrors the app's ``approveFirmwareUpdate(deviceId, version, configurationId)``
        call: ``PUT /device/update/{deviceId}/approve`` with the version and optional
        configurationId from the FW_UPDATE notification payload.
        """
        body: dict[str, Any] = {"version": version}
        if configuration_id is not None:
            body["configurationId"] = configuration_id
        return await self._api_wrapper(
            method=aiohttp.hdrs.METH_PUT,
            url=f"/device/update/{device_id}/approve",
            data=body,
        )

    async def async_get_pet_statistics(
        self,
        start_time: datetime | None = None,
    ) -> dict[str, Any]:
        """Get pet usage statistics (visits, cleaning cycles, pets).

        ``start_time`` is sent as an ISO-8601 UTC string with millisecond
        precision (e.g. ``2026-05-19T00:00:00.000Z``), matching the app.
        """
        params: dict[str, Any] = {}
        if start_time is not None:
            stamp = start_time.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")
            params["startTime"] = f"{stamp[:-3]}Z"
        return await self._api_wrapper(
            method=aiohttp.hdrs.METH_GET,
            url="/device/history/account/pet/statistics",
            params=params or None,
        )

    def _is_token_expired(self) -> bool:
        """Return True if there is no access token or it is about to expire."""
        if self._access_token is None:
            return True
        return self._token_expiration - TOKEN_REFRESH_MARGIN <= datetime.now(UTC)

    @property
    def headers(self) -> dict[str, str]:
        """Return the access token."""
        if self._access_token is not None:
            return {aiohttp.hdrs.AUTHORIZATION: f"Bearer {self._access_token}"}
        return {}

    def _signature_headers(
        self,
        method: str,
        path: str,
        data: dict[Any, Any] | None = None,
        params: dict[Any, Any] | None = None,
    ) -> dict[str, str]:
        """Build the per-request signature headers."""
        return generate_signature_headers(
            secret=self._secret,
            path=path,
            method=method,
            body=data,
            params=params,
        )

    def _enc_only_headers(
        self,
        method: str,
        path: str,
        data: dict[Any, Any] | None = None,
        params: dict[Any, Any] | None = None,
    ) -> dict[str, str]:
        """Signature headers without the HMAC pair (for the no-auth endpoints)."""
        sig = self._signature_headers(method, path, data=data, params=params)
        return {k: v for k, v in sig.items() if not k.startswith("y-pm-sg")}

    async def async_get_config_url(
        self,
        country_code: str,
        phone: str,
    ) -> dict[str, Any]:
        """Region/URL bootstrap the app calls before requesting a login code.

        ``country_code`` is the dialing code (e.g. ``+1``) and ``phone`` the
        national number. aiohttp encodes the ``+`` as ``%2B`` automatically.
        """
        path = "/config/v1/url"
        params = {"countryCode": country_code, "phone": phone}
        headers = self._enc_only_headers(aiohttp.hdrs.METH_GET, path, params=params)
        try:
            async with asyncio.timeout(10):
                response = await self._session.get(
                    url=path,
                    params=params,
                    headers=headers,
                )
                response.raise_for_status()
                return await _decode_json(response)
        except TimeoutError as exception:
            msg = f"Timeout fetching config url - {exception}"
            raise CatGenieApiClientCommunicationError(msg) from exception
        except (aiohttp.ClientError, socket.gaierror) as exception:
            msg = f"Error fetching config url - {exception}"
            raise CatGenieApiClientCommunicationError(msg) from exception

    async def async_generate_login_code(self, phone: str) -> None:
        """Request an SMS login code for an E.164 phone number (e.g. +1555…).

        The app sends no HMAC headers here: on a fresh install the keychain is
        empty, so the interceptor skips signing. The secret is delivered in the
        *response* via x-access-control-allow-headers and is only available
        from the next request (loginByPhoneNumber) onward.
        """
        path = "/ums/v1/users/generateLoginCode/v2"
        body = GenerateLoginCodeRequest(str1=build_phone_token(phone)).to_body()
        headers = self._enc_only_headers(aiohttp.hdrs.METH_POST, path, data=body)
        try:
            async with asyncio.timeout(10):
                response = await self._session.post(
                    url=path,
                    json=body,
                    headers=headers,
                )
                response.raise_for_status()
                # x-content-length: 0 is the server's silent signal that the
                # AES timestamp in x-pm-en-dec failed validation (clock skew).
                # The response is 200 but no SMS is dispatched.
                if response.headers.get("x-content-length") == "0":
                    msg = "Server rejected request (clock skew): no SMS sent"
                    raise CatGenieApiClientCommunicationError(msg)
        except CatGenieApiClientCommunicationError:
            raise
        except TimeoutError as exception:
            msg = f"Timeout requesting login code - {exception}"
            raise CatGenieApiClientCommunicationError(msg) from exception
        except (aiohttp.ClientError, socket.gaierror) as exception:
            msg = f"Error requesting login code - {exception}"
            raise CatGenieApiClientCommunicationError(msg) from exception

    async def async_login_by_phone(self, phone: str, code: str) -> LoginResponse:
        """Complete phone login with the SMS code; returns tokens + profile."""
        path = "/ums/v1/users/loginByPhoneNumber/v2"
        body = LoginRequest(str1=build_phone_token(phone), code=code).to_body()
        headers = self._signature_headers(aiohttp.hdrs.METH_POST, path, data=body)
        try:
            async with asyncio.timeout(10):
                response = await self._session.post(
                    url=path,
                    json=body,
                    headers=headers,
                )
                if response.status in (400, 401, 403):
                    msg = "Invalid or expired login code"
                    raise CatGenieApiClientAuthenticationError(msg)
                response.raise_for_status()
                data = await _decode_json(response)
                return LoginResponse.from_dict(data)
        except CatGenieApiClientAuthenticationError:
            raise
        except TimeoutError as exception:
            msg = f"Timeout during login - {exception}"
            raise CatGenieApiClientCommunicationError(msg) from exception
        except (aiohttp.ClientError, socket.gaierror) as exception:
            msg = f"Error during login - {exception}"
            raise CatGenieApiClientCommunicationError(msg) from exception

    async def async_refresh_token(self) -> None:
        """Obtain a new access token from the refresh token."""
        async with self._refresh_lock:
            await self._async_refresh_token()

    async def _async_ensure_access_token(self, rejected: str | None = None) -> None:
        """Hold a usable access token, renewing it when needed.

        ``rejected`` is a token the API just answered ``401`` for. It is replaced
        even if its expiry time has not passed, unless a concurrent caller
        already replaced it while this one waited for the lock.
        """
        async with self._refresh_lock:
            if self._access_token != rejected and not self._is_token_expired():
                return
            await self._async_refresh_token()

    async def _async_refresh_token(self) -> None:
        """Exchange the refresh token for an access token (lock must be held).

        The current access token is kept until its replacement arrives, so a
        failed or slow refresh never leaves requests going out unauthenticated.
        """
        try:
            try:
                data = await self._async_request_token()
            except CatGenieApiClientAuthenticationError as exception:
                # Re-authenticating costs the user an SMS login, so ask once
                # more before concluding the refresh token really is dead.
                LOGGER.debug("%s; confirming before giving up", exception)
                await asyncio.sleep(REFRESH_REJECT_RETRY_DELAY)
                data = await self._async_request_token()
            self._access_token = data["token"]
            self._token_expiration = datetime.fromtimestamp(
                int(data["expiration"]) / 1000,
                UTC,
            )
        except CatGenieApiClientError:
            raise
        except TimeoutError as exception:
            msg = f"Timeout refreshing token - {exception}"
            raise CatGenieApiClientCommunicationError(msg) from exception
        except (aiohttp.ClientError, socket.gaierror) as exception:
            msg = f"Error refreshing token - {exception}"
            raise CatGenieApiClientCommunicationError(msg) from exception
        except Exception as exception:  # pylint: disable=broad-except
            msg = f"Error refreshing token - {exception}"
            raise CatGenieApiClientError(msg) from exception

    async def _async_request_token(self) -> dict[str, Any]:
        """POST the refresh token and return the decoded token response."""
        body = {"refreshToken": self._refresh_token}
        self._request_count += 1
        async with asyncio.timeout(10):
            response = await self._session.post(
                url=ENDPOINT_REFRESH,
                json=body,
                # Like the app, send no Authorization header here: an expired
                # access token must not get the refresh request itself rejected.
                # The facade service signs relative to its /facade/v1/ base, so
                # x-render-t omits that prefix.
                headers=self._signature_headers(
                    aiohttp.hdrs.METH_POST,
                    ENDPOINT_REFRESH_SIGN_PATH,
                    data=body,
                ),
            )
            if response.status in (401, 403):
                payload = await _decode_json(response)
                code = payload.get("code") if isinstance(payload, dict) else None
                # The backend rejects a bad refresh token with
                # 403 {"code": "TOKEN_NOT_VALID", ...}. A bare gateway error
                # ({"message": "Forbidden"}) is not about the refresh token.
                if isinstance(code, str) and "TOKEN" in code.upper():
                    msg = f"Refresh token rejected ({response.status} {code})"
                    raise CatGenieApiClientAuthenticationError(msg)
                detail = f"{response.status} {code}" if code else response.status
                msg = f"Token refresh refused by the API ({detail})"
                raise CatGenieApiClientForbiddenError(msg)
            response.raise_for_status()
            data = await _decode_json(response)

        if not isinstance(data, dict) or not {"token", "expiration"} <= data.keys():
            msg = "Unexpected token refresh response"
            raise CatGenieApiClientError(msg)
        return data

    async def _api_wrapper_inner(
        self,
        method: str,
        url: str,
        data: dict[Any, Any] | None = None,
        params: dict[Any, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        """Get information from the API."""
        real_headers = self.headers
        real_headers.update(
            self._signature_headers(method, url, data=data, params=params),
        )
        if headers is not None:
            real_headers.update(headers)

        self._request_count += 1
        async with asyncio.timeout(10):
            response = await self._session.request(
                method=method,
                url=url,
                headers=real_headers,
                json=data,
                params=params,
            )
            self._check_secret_rotation(response)
            _verify_response_or_raise(response)
            return await _decode_json(response)

    async def _api_wrapper(
        self,
        method: str,
        url: str,
        data: dict[Any, Any] | None = None,
        params: dict[Any, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        """Call an authenticated endpoint, renewing the access token as needed."""
        try:
            await self._async_ensure_access_token()
            token = self._access_token
            try:
                return await self._api_wrapper_inner(
                    method=method,
                    url=url,
                    data=data,
                    params=params,
                    headers=headers,
                )
            except _AccessTokenRejectedError:
                # Expired or revoked early: renew it and retry once, as the
                # app does.
                await self._async_ensure_access_token(rejected=token)
                return await self._api_wrapper_inner(
                    method=method,
                    url=url,
                    data=data,
                    params=params,
                    headers=headers,
                )
        except _AccessTokenRejectedError as exception:
            # The API turned down a token it issued a moment ago. The refresh
            # token evidently still works, so this is no reason to log in again.
            msg = "API rejected a freshly issued access token (401)"
            raise CatGenieApiClientError(msg) from exception
        except CatGenieApiClientError:
            raise
        except TimeoutError as exception:
            msg = f"Timeout error fetching information - {exception}"
            raise CatGenieApiClientCommunicationError(
                msg,
            ) from exception
        except (aiohttp.ClientError, socket.gaierror) as exception:
            msg = f"Error fetching information - {exception}"
            raise CatGenieApiClientCommunicationError(
                msg,
            ) from exception
        except Exception as exception:  # pylint: disable=broad-except
            msg = f"Something really wrong happened! - {exception}"
            raise CatGenieApiClientError(
                msg,
            ) from exception
