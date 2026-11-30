"""NeoConnect: DSC PowerSeries Neo alarm panels in Home Assistant via the NeoConnect add-on.

Based on Brian Humlicek's NeoHub Home Assistant integration (MIT), merged with NeoHub Tools.
"""

from __future__ import annotations

import asyncio
import logging
import time

import voluptuous as vol

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
import homeassistant.helpers.config_validation as cv

from .const import (
    ATTR_BYPASS,
    ATTR_CODE,
    ATTR_PARTITION,
    ATTR_SESSION_ID,
    ATTR_ZONE,
    CONF_ACCESS_TOKEN,
    CONF_BYPASS_CODE,
    CONF_SSL,
    DEFAULT_SSL,
    DOMAIN,
    SERVICE_BYPASS_ZONE,
    SERVICE_READ_PANEL_CONFIG,
    SERVICE_SET_PARTITION_ENABLED,
    SERVICE_SET_ZONE_PARTITIONS,
)
from .coordinator import NeoConnectCoordinator
from .migration import async_migrate_legacy_entities

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.ALARM_CONTROL_PANEL, Platform.BINARY_SENSOR, Platform.SWITCH]

CONNECT_RETRY_ATTEMPTS = 3
CONNECT_RETRY_DELAY = 5
INITIAL_STATE_TIMEOUT = 30
STATE_STABLE_SECONDS = 10

ZONE = vol.All(vol.Coerce(int), vol.Range(min=1, max=256))
PARTITION = vol.All(vol.Coerce(int), vol.Range(min=1, max=8))


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up NeoConnect from a config entry."""
    host = entry.data[CONF_HOST]
    port = entry.data[CONF_PORT]
    coordinator = NeoConnectCoordinator(
        hass=hass,
        host=host,
        port=port,
        ssl=entry.data.get(CONF_SSL, DEFAULT_SSL),
        access_token=entry.data.get(CONF_ACCESS_TOKEN),
        bypass_code=entry.options.get(CONF_BYPASS_CODE),
    )
    coordinator.async_setup()

    connected = False
    for attempt in range(1, CONNECT_RETRY_ATTEMPTS + 1):
        if await coordinator.async_connect():
            connected = True
            break
        if attempt < CONNECT_RETRY_ATTEMPTS:
            await asyncio.sleep(CONNECT_RETRY_DELAY)
    if not connected:
        await coordinator.async_shutdown()
        raise ConfigEntryNotReady(f"Can't reach the NeoConnect add-on at {host}:{port}")

    deadline = time.monotonic() + INITIAL_STATE_TIMEOUT
    while not coordinator.state:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        await asyncio.sleep(min(1.0, remaining))
    if not coordinator.state:
        await coordinator.async_shutdown()
        raise ConfigEntryNotReady(f"Connected to {host}:{port} but no panel state within {INITIAL_STATE_TIMEOUT}s")

    while await coordinator.async_wait_for_state_update(STATE_STABLE_SECONDS):
        pass  # wait until the add-on stops sending fresh full_state messages

    # Take over entities from the old neohub / neohub_tools integrations (same entity IDs).
    moved, still_loaded = async_migrate_legacy_entities(hass, entry)
    if still_loaded:
        persistent_notification.async_create(
            hass,
            "NeoConnect replaces these integrations: "
            + ", ".join(still_loaded)
            + ". Disable or delete them, then reload NeoConnect, and their entities (same entity IDs, "
            "history kept) will move across automatically.",
            title="NeoConnect: old integrations still active",
            notification_id=f"{DOMAIN}_legacy_loaded",
        )

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.async_start_background()
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    _async_register_services(hass)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        coordinator: NeoConnectCoordinator = hass.data[DOMAIN].pop(entry.entry_id)
        await coordinator.async_shutdown()
        if not hass.data[DOMAIN]:
            for svc in (SERVICE_BYPASS_ZONE, SERVICE_READ_PANEL_CONFIG,
                        SERVICE_SET_ZONE_PARTITIONS, SERVICE_SET_PARTITION_ENABLED):
                hass.services.async_remove(DOMAIN, svc)
    return unload_ok


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


def _coordinator(hass: HomeAssistant) -> NeoConnectCoordinator:
    coordinators = list(hass.data.get(DOMAIN, {}).values())
    if not coordinators:
        raise HomeAssistantError("NeoConnect is not set up")
    return coordinators[0]


def _async_register_services(hass: HomeAssistant) -> None:
    if hass.services.has_service(DOMAIN, SERVICE_BYPASS_ZONE):
        return

    async def _bypass(call: ServiceCall) -> None:
        await _coordinator(hass).async_bypass(
            call.data[ATTR_ZONE], call.data[ATTR_BYPASS], call.data.get(ATTR_SESSION_ID),
            call.data.get(ATTR_PARTITION), call.data.get(ATTR_CODE),
        )

    async def _read(call: ServiceCall) -> ServiceResponse:
        return await _coordinator(hass).async_read_config(call.data["refresh"], call.data.get(ATTR_SESSION_ID))

    async def _zone_parts(call: ServiceCall) -> ServiceResponse:
        return await _coordinator(hass).async_set_zone_partitions(
            call.data[ATTR_ZONE], call.data["partitions"], call.data.get(ATTR_SESSION_ID))

    async def _part_enable(call: ServiceCall) -> ServiceResponse:
        return await _coordinator(hass).async_set_partition_enabled(
            call.data[ATTR_PARTITION], call.data["enabled"], call.data.get(ATTR_SESSION_ID))

    hass.services.async_register(DOMAIN, SERVICE_BYPASS_ZONE, _bypass, schema=vol.Schema({
        vol.Required(ATTR_ZONE): ZONE,
        vol.Optional(ATTR_BYPASS, default=True): cv.boolean,
        vol.Optional(ATTR_SESSION_ID): cv.string,
        vol.Optional(ATTR_PARTITION): PARTITION,
        vol.Optional(ATTR_CODE): cv.string,
    }))
    hass.services.async_register(DOMAIN, SERVICE_READ_PANEL_CONFIG, _read, schema=vol.Schema({
        vol.Optional("refresh", default=False): cv.boolean,
        vol.Optional(ATTR_SESSION_ID): cv.string,
    }), supports_response=SupportsResponse.ONLY)
    hass.services.async_register(DOMAIN, SERVICE_SET_ZONE_PARTITIONS, _zone_parts, schema=vol.Schema({
        vol.Required(ATTR_ZONE): ZONE,
        vol.Required("partitions"): vol.All(cv.ensure_list, [PARTITION]),
        vol.Optional(ATTR_SESSION_ID): cv.string,
    }), supports_response=SupportsResponse.OPTIONAL)
    hass.services.async_register(DOMAIN, SERVICE_SET_PARTITION_ENABLED, _part_enable, schema=vol.Schema({
        vol.Required(ATTR_PARTITION): PARTITION,
        vol.Optional("enabled", default=True): cv.boolean,
        vol.Optional(ATTR_SESSION_ID): cv.string,
    }), supports_response=SupportsResponse.OPTIONAL)
