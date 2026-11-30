"""NeoHub Tools: zone bypass for DSC Neo panels via the NeoHub server."""
from __future__ import annotations

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
import homeassistant.helpers.config_validation as cv

from .const import (
    ATTR_BYPASS, ATTR_PARTITION, ATTR_SESSION_ID, ATTR_ZONE, CONF_CODE, DOMAIN,
    SERVICE_BYPASS_ZONE,
)
from .hub import NeoHubToolsHub

PLATFORMS = [Platform.SWITCH]

BYPASS_SCHEMA = vol.Schema({
    vol.Required(ATTR_ZONE): vol.All(vol.Coerce(int), vol.Range(min=1, max=256)),
    vol.Optional(ATTR_BYPASS, default=True): cv.boolean,
    vol.Optional(ATTR_SESSION_ID): cv.string,
    vol.Optional(ATTR_PARTITION): vol.All(vol.Coerce(int), vol.Range(min=1, max=8)),
    vol.Optional(CONF_CODE): cv.string,
})


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    code = entry.options.get(CONF_CODE, entry.data.get(CONF_CODE, ""))
    hub = NeoHubToolsHub(hass, entry.data[CONF_HOST], entry.data[CONF_PORT], code)
    await hub.async_start()
    if not await hub.async_wait_first_state():
        await hub.async_stop()
        raise ConfigEntryNotReady("No state received from NeoHub yet")

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = hub
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload))

    if not hass.services.has_service(DOMAIN, SERVICE_BYPASS_ZONE):
        async def _bypass(call: ServiceCall) -> None:
            hubs = list(hass.data.get(DOMAIN, {}).values())
            if not hubs:
                raise HomeAssistantError("NeoHub Tools is not set up")
            await hubs[0].async_bypass(
                call.data[ATTR_ZONE], call.data[ATTR_BYPASS],
                call.data.get(ATTR_SESSION_ID), call.data.get(ATTR_PARTITION),
                call.data.get(CONF_CODE),
            )
        hass.services.async_register(DOMAIN, SERVICE_BYPASS_ZONE, _bypass, schema=BYPASS_SCHEMA)

    def _hub() -> NeoHubToolsHub:
        hubs = list(hass.data.get(DOMAIN, {}).values())
        if not hubs:
            raise HomeAssistantError("NeoHub Tools is not set up")
        return hubs[0]

    if not hass.services.has_service(DOMAIN, "read_panel_config"):
        async def _read(call: ServiceCall) -> ServiceResponse:
            return await _hub().async_read_config(call.data["refresh"], call.data.get(ATTR_SESSION_ID))

        async def _zone_parts(call: ServiceCall) -> ServiceResponse:
            return await _hub().async_set_zone_partitions(
                call.data[ATTR_ZONE], call.data["partitions"], call.data.get(ATTR_SESSION_ID))

        async def _part_enable(call: ServiceCall) -> ServiceResponse:
            return await _hub().async_set_partition_enabled(
                call.data[ATTR_PARTITION], call.data["enabled"], call.data.get(ATTR_SESSION_ID))

        hass.services.async_register(DOMAIN, "read_panel_config", _read, schema=vol.Schema({
            vol.Optional("refresh", default=False): cv.boolean,
            vol.Optional(ATTR_SESSION_ID): cv.string,
        }), supports_response=SupportsResponse.ONLY)
        hass.services.async_register(DOMAIN, "set_zone_partitions", _zone_parts, schema=vol.Schema({
            vol.Required(ATTR_ZONE): vol.All(vol.Coerce(int), vol.Range(min=1, max=128)),
            vol.Required("partitions"): vol.All(cv.ensure_list, [vol.All(vol.Coerce(int), vol.Range(min=1, max=8))]),
            vol.Optional(ATTR_SESSION_ID): cv.string,
        }), supports_response=SupportsResponse.OPTIONAL)
        hass.services.async_register(DOMAIN, "set_partition_enabled", _part_enable, schema=vol.Schema({
            vol.Required(ATTR_PARTITION): vol.All(vol.Coerce(int), vol.Range(min=1, max=8)),
            vol.Optional("enabled", default=True): cv.boolean,
            vol.Optional(ATTR_SESSION_ID): cv.string,
        }), supports_response=SupportsResponse.OPTIONAL)
    return True


async def _async_reload(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    hub: NeoHubToolsHub = hass.data[DOMAIN].pop(entry.entry_id)
    await hub.async_stop()
    if not hass.data[DOMAIN]:
        for svc in (SERVICE_BYPASS_ZONE, "read_panel_config", "set_zone_partitions", "set_partition_enabled"):
            hass.services.async_remove(DOMAIN, svc)
    return ok
