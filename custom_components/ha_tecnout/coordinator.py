"""DataUpdateCoordinator for TecnoAlarm TecnoOut integration."""

from __future__ import annotations

import logging
import time
from datetime import timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CONF_HOST,
    CONF_LEGACY,
    CONF_PASSPHRASE,
    CONF_PORT,
    CONF_USER_CODE,
    CONF_WATCHDOG_INTERVAL,
    DOMAIN,
    UPDATE_INTERVAL,
)
from .tecnout.entities import (
    GeneralStatus,
    ProgramStatus,
    SetProgramStatusEnum,
    ZoneDetailedStatus,
)
from .tecnout.tecnout_client import TecnoOutClient

_LOGGER = logging.getLogger(__name__)

DESCRIPTIONS_UPDATE_INTERVAL = 300  # seconds


class TecnoOutCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Class to manage fetching TecnoOut data."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=UPDATE_INTERVAL),
        )
        self.entry = entry
        self.client: TecnoOutClient | None = None
        self._zones_count: int = 0
        self._programs_count: int = 0
        self._zones_descriptions: list[str] = []
        self._programs_descriptions: list[str] = []
        self._last_descriptions_update: float = 0.0

    async def _async_setup(self) -> None:
        """Set up the client and get initial info."""
        try:
            self.client = TecnoOutClient(
                host=self.entry.data[CONF_HOST],
                port=int(self.entry.data[CONF_PORT]),
                user_code=int(self.entry.data[CONF_USER_CODE]),
                passphrase=self.entry.data[CONF_PASSPHRASE],
                legacy=self.entry.data.get(CONF_LEGACY, False),
                watchdog_interval=self.entry.data.get(CONF_WATCHDOG_INTERVAL),
            )

            await self.hass.async_add_executor_job(self.client.connect)

            info = await self.hass.async_add_executor_job(self.client.get_info)
            self._zones_count = info.associated_zones
            self._programs_count = info.programs_count

            _LOGGER.info(
                "TecnoOut connected: %s zones, %s programs",
                self._zones_count,
                self._programs_count,
            )

            await self._async_update_descriptions()

        except Exception as err:
            _LOGGER.error("Error connecting to TecnoOut: %s", err)
            # Roll back any half-open client so the next retry starts fresh.
            if self.client is not None:
                try:
                    await self.hass.async_add_executor_job(self.client.close)
                except Exception:  # noqa: BLE001
                    _LOGGER.debug("Error closing half-open client", exc_info=True)
                self.client = None
            raise ConfigEntryNotReady(f"Error connecting to TecnoOut: {err}") from err

    async def _async_update_descriptions(self) -> None:
        """Update zones and programs descriptions from TecnoOut."""
        if self.client is None:
            return

        # Advance the timestamp up-front so the fast-loop gate does not spawn a
        # second task while this one is still in flight (tasks would stack up
        # behind the client lock on slow networks).
        self._last_descriptions_update = time.time()
        try:
            if self._zones_count > 0:
                self._zones_descriptions = await self.hass.async_add_executor_job(
                    self.client.get_zones_description, self._zones_count
                )
                _LOGGER.debug(
                    "Updated %s zone descriptions", len(self._zones_descriptions)
                )

            if self._programs_count > 0:
                self._programs_descriptions = await self.hass.async_add_executor_job(
                    self.client.get_programs_description, self._programs_count
                )
                _LOGGER.debug(
                    "Updated %s program descriptions",
                    len(self._programs_descriptions),
                )
        except Exception as err:  # noqa: BLE001
            # Descriptions are not critical — keep serving cached names rather than
            # propagating an UpdateFailed to the coordinator.
            _LOGGER.warning("Error updating descriptions: %s", err)

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch data from TecnoOut."""
        if self.client is None:
            await self._async_setup()

        try:
            general_status: GeneralStatus = await self.hass.async_add_executor_job(
                self.client.get_general_status
            )
            _LOGGER.debug("General Status: %s", general_status)

            zones: list[ZoneDetailedStatus] = []
            if self._zones_count > 0:
                zones = await self.hass.async_add_executor_job(
                    self.client.get_zones_detail, self._zones_count
                )
                for zone in zones:
                    if 1 <= zone.idx <= len(self._zones_descriptions):
                        zone.description = self._zones_descriptions[zone.idx - 1]
            _LOGGER.debug("Zones: %s", zones)

            programs: list[ProgramStatus] = []
            if self._programs_count > 0:
                programs = await self.hass.async_add_executor_job(
                    self.client.get_programs_status, self._programs_count
                )
                for program in programs:
                    if 1 <= program.idx <= len(self._programs_descriptions):
                        program.name = self._programs_descriptions[program.idx - 1]
            _LOGGER.debug("Programs: %s", programs)

        except Exception as err:
            _LOGGER.error("Error fetching TecnoOut data: %s", err)
            raise UpdateFailed(f"Error communicating with TecnoOut: {err}") from err

        # Fire-and-forget: descriptions are not on the critical path; errors are
        # logged inside _async_update_descriptions.
        if time.time() - self._last_descriptions_update >= DESCRIPTIONS_UPDATE_INTERVAL:
            self.entry.async_create_background_task(
                self.hass,
                self._async_update_descriptions(),
                name="tecnout_update_descriptions",
            )

        return {
            "general_status": general_status,
            "zones": zones,
            "programs": programs,
        }

    async def async_set_program(
        self, program_idx: int, status: SetProgramStatusEnum
    ) -> None:
        """Set program status."""
        if self.client is None:
            raise UpdateFailed("Client not initialized")

        try:
            await self.hass.async_add_executor_job(
                self.client.set_program, program_idx, status
            )
            await self.async_request_refresh()
        except Exception as err:
            _LOGGER.error("Error setting program status: %s", err)
            raise UpdateFailed(f"Error setting program status: {err}") from err

    async def async_set_zone_isolation(self, zone_number: int, isolate: bool) -> None:
        """Set zone isolation status."""
        if self.client is None:
            raise UpdateFailed("Client not initialized")

        try:
            await self.hass.async_add_executor_job(
                self.client.set_zone_isolation, zone_number, isolate
            )
            await self.async_request_refresh()
        except Exception as err:
            _LOGGER.error("Error setting zone isolation: %s", err)
            raise UpdateFailed(f"Error setting zone isolation: {err}") from err

    async def async_shutdown(self) -> None:
        """Shutdown the coordinator."""
        if self.client:
            await self.hass.async_add_executor_job(self.client.close)
            self.client = None
