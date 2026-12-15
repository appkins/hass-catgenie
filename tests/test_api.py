"""Token handling of the API client.

The service issues 30-minute access tokens from a refresh token that stays valid
for years. These tests pin down which responses mean "renew the access token",
which mean "the cloud is refusing us for now" and which (only one) means the
user really has to log in again.
"""

from __future__ import annotations

import asyncio

import pytest

from custom_components.petnovations.api import (
    CatGenieApiClient,
    CatGenieApiClientAuthenticationError,
    CatGenieApiClientCommunicationError,
    CatGenieApiClientError,
    CatGenieApiClientForbiddenError,
)

from .conftest import (
    DEVICES_PATH,
    GATEWAY_FORBIDDEN,
    GATEWAY_UNAUTHORIZED,
    TOKEN_NOT_VALID,
    FakeCloud,
)


async def test_token_is_fetched_once_and_reused(
    client: CatGenieApiClient, cloud: FakeCloud
) -> None:
    """One refresh serves many requests while the access token is valid."""
    await client.async_get_devices()
    await client.async_get_devices()

    # The refresh request itself carries no Authorization header (as the app).
    assert cloud.refresh_calls == [None]
    assert cloud.api_calls == [(DEVICES_PATH, "Bearer access-1")] * 2


async def test_token_is_renewed_before_it_expires(
    client: CatGenieApiClient, cloud: FakeCloud
) -> None:
    """A token about to expire is renewed up front, not after a 401."""
    cloud.token_lifetime = 30  # inside the refresh margin
    await client.async_get_devices()
    cloud.token_lifetime = 1800
    await client.async_get_devices()

    assert len(cloud.refresh_calls) == 2
    assert [auth for _, auth in cloud.api_calls] == [
        "Bearer access-1",
        "Bearer access-2",
    ]


async def test_401_renews_the_token_and_retries(
    client: CatGenieApiClient, cloud: FakeCloud
) -> None:
    """An access token the API no longer accepts is replaced transparently."""
    await client.async_get_devices()
    cloud.api_script.append(GATEWAY_UNAUTHORIZED)

    devices = await client.async_get_devices()

    assert devices == [cloud.device]
    assert len(cloud.refresh_calls) == 2
    assert cloud.api_calls[-2:] == [
        (DEVICES_PATH, "Bearer access-1"),
        (DEVICES_PATH, "Bearer access-2"),
    ]


async def test_403_is_a_refusal_not_an_authentication_failure(
    client: CatGenieApiClient, cloud: FakeCloud
) -> None:
    """A gateway 403 must not be mistaken for dead credentials."""
    await client.async_get_devices()
    cloud.api_default = GATEWAY_FORBIDDEN

    with pytest.raises(CatGenieApiClientForbiddenError) as err:
        await client.async_get_devices()

    assert not isinstance(err.value, CatGenieApiClientAuthenticationError)
    # Like the app, do not burn a token refresh on a 403.
    assert len(cloud.refresh_calls) == 1


async def test_401_on_a_fresh_token_is_not_an_authentication_failure(
    client: CatGenieApiClient, cloud: FakeCloud
) -> None:
    """If a just-issued token is turned down, the refresh token still works."""
    cloud.api_default = GATEWAY_UNAUTHORIZED

    with pytest.raises(CatGenieApiClientError) as err:
        await client.async_get_devices()

    assert not isinstance(
        err.value,
        (CatGenieApiClientAuthenticationError, CatGenieApiClientForbiddenError),
    )
    assert len(cloud.refresh_calls) == 2  # initial + one retry, no loop


async def test_rejected_refresh_token_is_an_authentication_failure(
    client: CatGenieApiClient, cloud: FakeCloud
) -> None:
    """Only the backend rejecting the refresh token calls for a new login."""
    cloud.refresh_script.extend([TOKEN_NOT_VALID, TOKEN_NOT_VALID])

    with pytest.raises(CatGenieApiClientAuthenticationError):
        await client.async_get_devices()

    assert len(cloud.refresh_calls) == 2  # rejected, then confirmed
    assert cloud.api_calls == []


async def test_single_refresh_rejection_is_survived(
    client: CatGenieApiClient, cloud: FakeCloud
) -> None:
    """One stray rejection does not force the user to log in again."""
    cloud.refresh_script.append(TOKEN_NOT_VALID)

    assert await client.async_get_devices() == [cloud.device]


async def test_gateway_403_on_refresh_is_not_an_authentication_failure(
    client: CatGenieApiClient, cloud: FakeCloud
) -> None:
    """A bare gateway refusal of the refresh says nothing about the token."""
    cloud.refresh_script.append(GATEWAY_FORBIDDEN)

    with pytest.raises(CatGenieApiClientForbiddenError):
        await client.async_get_devices()

    assert len(cloud.refresh_calls) == 1


async def test_failed_refresh_sends_nothing_unauthenticated(
    client: CatGenieApiClient, cloud: FakeCloud
) -> None:
    """A refresh that errors out is retried; no request goes out token-less."""
    cloud.token_lifetime = 30
    await client.async_get_devices()
    cloud.token_lifetime = 1800
    cloud.refresh_script.append((500, {"message": "Internal Server Error"}))

    with pytest.raises(CatGenieApiClientCommunicationError):
        await client.async_get_devices()
    await client.async_get_devices()

    assert all(auth is not None for _, auth in cloud.api_calls)
    assert cloud.api_calls[-1] == (DEVICES_PATH, "Bearer access-3")


async def test_concurrent_requests_share_one_refresh(
    client: CatGenieApiClient, cloud: FakeCloud
) -> None:
    """Simultaneous callers do not each fetch their own token."""
    await asyncio.gather(*(client.async_get_devices() for _ in range(5)))

    assert len(cloud.refresh_calls) == 1
    assert {auth for _, auth in cloud.api_calls} == {"Bearer access-1"}
