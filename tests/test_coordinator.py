"""How the integration behaves in Home Assistant when the cloud misbehaves."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import patch

import aiohttp
import pytest
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_NAME, CONF_TOKEN, STATE_UNAVAILABLE
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.petnovations.const import (
    CONF_SECRET,
    DEFAULT_SECRET,
    DOMAIN,
    LOCKOUT_RETRY_INTERVAL,
    NOTIFICATION_INTERVAL,
    SCAN_INTERVAL_ACTIVE,
    SCAN_INTERVAL_IDLE,
)

from .conftest import (
    GATEWAY_FORBIDDEN,
    NOTIFICATIONS_PATH,
    REFRESH_TOKEN,
    TOKEN_NOT_VALID,
    FakeCloud,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from homeassistant.core import HomeAssistant

    from custom_components.petnovations.coordinator import CatGenieConfigEntry

PROGRESS_SENSOR = "sensor.litter_box_cycle_progress"


@pytest.fixture
async def entry(
    hass: HomeAssistant, cloud: FakeCloud
) -> AsyncIterator[MockConfigEntry]:
    """Set up the integration against the fake cloud."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_NAME: "Litter Box",
            CONF_TOKEN: REFRESH_TOKEN,
            CONF_SECRET: DEFAULT_SECRET,
        },
    )
    config_entry.add_to_hass(hass)
    with patch(
        "custom_components.petnovations.async_create_session",
        lambda: aiohttp.ClientSession(base_url=cloud.url),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        yield config_entry
        await hass.config_entries.async_unload(config_entry.entry_id)
        await hass.async_block_till_done()


def _reauth_flows(hass: HomeAssistant) -> list[dict]:
    return [
        flow
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"]["source"] == SOURCE_REAUTH
    ]


async def test_cloud_refusal_backs_off_and_recovers_without_reauth(
    hass: HomeAssistant, entry: CatGenieConfigEntry, cloud: FakeCloud
) -> None:
    """A 403 lockout makes entities unavailable but never asks for a login."""
    coordinator = entry.runtime_data
    await coordinator.async_refresh()
    assert hass.states.get(PROGRESS_SENSOR).state == "0"

    # The cloud starts refusing every request, as it does ~21 h after login.
    cloud.api_default = GATEWAY_FORBIDDEN
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert hass.states.get(PROGRESS_SENSOR).state == STATE_UNAVAILABLE
    assert coordinator.update_interval == LOCKOUT_RETRY_INTERVAL
    assert _reauth_flows(hass) == []
    assert entry.state is ConfigEntryState.LOADED

    # It keeps polling on its own and picks up again when the block lifts.
    cloud.api_default = None
    async_fire_time_changed(hass, dt_util.utcnow() + LOCKOUT_RETRY_INTERVAL)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(PROGRESS_SENSOR).state == "0"
    assert coordinator.update_interval == SCAN_INTERVAL_IDLE
    assert _reauth_flows(hass) == []


async def test_rejected_refresh_token_starts_reauth(
    hass: HomeAssistant, entry: CatGenieConfigEntry, cloud: FakeCloud
) -> None:
    """A refresh token the backend rejects still prompts for a new login."""
    coordinator = entry.runtime_data
    coordinator.client._access_token = None  # force a token refresh
    cloud.refresh_script.extend([TOKEN_NOT_VALID, TOKEN_NOT_VALID])

    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert len(_reauth_flows(hass)) == 1


async def test_poll_interval_follows_the_clean_cycle(
    entry: CatGenieConfigEntry, cloud: FakeCloud
) -> None:
    """Poll faster while a cycle runs, slower while the device is idle."""
    coordinator = entry.runtime_data
    assert coordinator.update_interval == SCAN_INTERVAL_IDLE

    cloud.device["operationStatus"] = {"state": 1, "progress": 40}
    await coordinator.async_refresh()
    assert coordinator.update_interval == SCAN_INTERVAL_ACTIVE

    cloud.device["operationStatus"] = {"state": 0, "progress": 0}
    await coordinator.async_refresh()
    assert coordinator.update_interval == SCAN_INTERVAL_IDLE


async def test_notification_feed_is_polled_less_often(
    entry: CatGenieConfigEntry, cloud: FakeCloud
) -> None:
    """The feed is not fetched on every device poll."""
    coordinator = entry.runtime_data
    assert cloud.calls_to(NOTIFICATIONS_PATH) == 1

    await coordinator.async_refresh()
    await coordinator.async_refresh()
    assert cloud.calls_to(NOTIFICATIONS_PATH) == 1

    with patch(
        "custom_components.petnovations.coordinator.time.monotonic",
        return_value=coordinator._notifications_fetched
        + NOTIFICATION_INTERVAL.total_seconds(),
    ):
        await coordinator.async_refresh()
    assert cloud.calls_to(NOTIFICATIONS_PATH) == 2
