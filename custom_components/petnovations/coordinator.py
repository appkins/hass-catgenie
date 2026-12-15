"""DataUpdateCoordinator for integration_blueprint."""

from __future__ import annotations

import time
from datetime import timedelta
from typing import TYPE_CHECKING

from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    CatGenieApiClient,
    CatGenieApiClientAuthenticationError,
    CatGenieApiClientError,
    CatGenieApiClientForbiddenError,
)
from .const import (
    CLEAN_CYCLE_SECONDS,
    CONF_SECRET,
    DOMAIN,
    LOCKOUT_RETRY_INTERVAL,
    LOGGER,
    NOTIFICATION_INTERVAL,
    SCAN_INTERVAL_ACTIVE,
    SCAN_INTERVAL_IDLE,
)
from .data import DeviceData, FirmwareUpdate, Notification

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant

type CatGenieConfigEntry = ConfigEntry[CatGenieCoordinator]

# Polls are not perfectly periodic; treat the feed as due slightly early so it
# is not pushed out by a whole extra poll.
_NOTIFICATION_SLACK = timedelta(seconds=5)


class UnknownError(Exception):
    """Raised when an unknown error occurs during update."""

    def __init__(self, *args: object) -> None:
        """Initialize the error."""
        super().__init__(f"Unknown error: {args}")


# https://developers.home-assistant.io/docs/integration_fetching_data#coordinated-single-api-poll-for-data-for-all-entities
class CatGenieCoordinator(DataUpdateCoordinator[DeviceData]):
    """Class to manage fetching data from the API."""

    config_entry: CatGenieConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: CatGenieConfigEntry,
        client: CatGenieApiClient,
    ) -> None:
        """Initialize."""
        super().__init__(
            hass=hass,
            logger=LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=SCAN_INTERVAL_IDLE,
            always_update=True,
        )
        self.client = client
        self.notifications: list[Notification] = []
        self._notifications_fetched: float | None = None
        self.pending_firmware_update: FirmwareUpdate | None = None
        # Assumed full-cycle length used to estimate remaining/finish time from
        # the device's progress %. Adjustable via the "Run time" number entity.
        self.run_time_seconds: int = CLEAN_CYCLE_SECONDS

    async def _async_update_data(self) -> DeviceData:
        """Update data via library."""
        try:
            result = await self.client.async_get_first_device()
            await self._async_update_notifications()
            data = DeviceData.from_dict(result)
        except CatGenieApiClientAuthenticationError as exception:
            # Only raised when the backend rejected the refresh token itself.
            raise ConfigEntryAuthFailed(exception) from exception
        except CatGenieApiClientForbiddenError as exception:
            # The credentials are fine but the cloud is refusing us for now.
            # Starting a re-auth here would stop polling for good, so back off
            # and keep probing: the entities recover once the block lifts.
            self.update_interval = LOCKOUT_RETRY_INTERVAL
            msg = (
                f"{exception}. This is a temporary server-side block, not a "
                f"login problem ({self.client.request_stats}); retrying every "
                f"{LOCKOUT_RETRY_INTERVAL.total_seconds() / 60:.0f} minutes"
            )
            raise UpdateFailed(msg) from exception
        except CatGenieApiClientError as exception:
            raise UpdateFailed(exception) from exception
        except Exception as exception:
            raise UnknownError from exception

        new_secret = self.client.consume_secret_update()
        if new_secret:
            self.hass.config_entries.async_update_entry(
                self.config_entry,
                data={**self.config_entry.data, CONF_SECRET: new_secret},
            )

        # Follow a running cycle closely; an idle device changes rarely.
        self.update_interval = (
            SCAN_INTERVAL_ACTIVE
            if data.operation_status.state > 0
            else SCAN_INTERVAL_IDLE
        )
        return data

    async def _async_update_notifications(self) -> None:
        """Refresh the push-notification feed (best effort, non-fatal).

        The feed is fetched less often than the device state to keep the
        request volume down.
        """
        now = time.monotonic()
        due = NOTIFICATION_INTERVAL - _NOTIFICATION_SLACK
        if (
            self._notifications_fetched is not None
            and now - self._notifications_fetched < due.total_seconds()
        ):
            return
        try:
            raw = await self.client.async_get_notifications()
        except CatGenieApiClientError as exception:
            LOGGER.debug("Could not fetch notifications: %s", exception)
            return
        self._notifications_fetched = now
        self.notifications = [Notification.from_dict(item) for item in raw]
        self.pending_firmware_update = next(
            (n.firmware_update for n in self.notifications if n.firmware_update),
            None,
        )
