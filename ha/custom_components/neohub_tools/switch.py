"""Per-zone bypass switches."""
from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, SIGNAL_STATE, SIGNAL_ZONE
from .hub import NeoHubToolsHub


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry,
                            async_add_entities: AddEntitiesCallback) -> None:
    hub: NeoHubToolsHub = hass.data[DOMAIN][entry.entry_id]
    known: set[tuple[str, int]] = set()

    @callback
    def _add_new() -> None:
        new = []
        for sid, sess in hub.sessions.items():
            for zno in sess["zones"]:
                if (sid, zno) not in known:
                    known.add((sid, zno))
                    new.append(ZoneBypassSwitch(hub, sid, zno))
        if new:
            async_add_entities(new)

    _add_new()
    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_STATE, _add_new))


class ZoneBypassSwitch(SwitchEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_icon = "mdi:shield-off-outline"

    def __init__(self, hub: NeoHubToolsHub, session_id: str, zone: int) -> None:
        self._hub = hub
        self._sid = session_id
        self._zone = zone
        self._attr_unique_id = f"{session_id}_zone_{zone}_bypass"
        self._attr_device_info = DeviceInfo(identifiers={("neohub", session_id)})

    @property
    def _z(self) -> dict[str, Any] | None:
        return self._hub.sessions.get(self._sid, {}).get("zones", {}).get(self._zone)

    @property
    def name(self) -> str:
        z = self._z
        return f"Bypass {z['name'] if z else f'Zone {self._zone}'}"

    @property
    def available(self) -> bool:
        return self._hub.connected and self._z is not None

    @property
    def is_on(self) -> bool | None:
        z = self._z
        return z["bypassed"] if z else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        z = self._z or {}
        attrs = {"zone_number": self._zone, "zone_open": z.get("open"),
                 "partitions": z.get("partitions")}
        # Panel programming flags ([002] zone attributes / [001] zone type), once read from NeoHub.
        attrs.update(self._hub.zone_attrs.get(self._zone, {}))
        return attrs

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._hub.async_bypass(self._zone, True, self._sid)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._hub.async_bypass(self._zone, False, self._sid)

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(
            self.hass, SIGNAL_ZONE.format(self._sid, self._zone), self.async_write_ha_state))
        self.async_on_remove(async_dispatcher_connect(
            self.hass, SIGNAL_STATE, self.async_write_ha_state))
