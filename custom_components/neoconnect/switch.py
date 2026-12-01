"""Per-zone bypass switches (from NeoHub Tools). Turning one on bypasses the zone and waits for the
panel to confirm. Unique IDs match NeoHub Tools so existing switch entity IDs carry over."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, SIGNAL_CONNECTION_STATE, SIGNAL_EXTRAS_UPDATED, SIGNAL_STATE_UPDATED
from .coordinator import NeoConnectCoordinator


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator: NeoConnectCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        ZoneBypassSwitch(coordinator, sid, (session.get("name") if session.get("name") not in (None, "", sid) else "DSC Neo Alarm"), int(z["zone_number"]))
        for sid, session in coordinator.state.items()
        for z in session.get("zones", [])
    )


class ZoneBypassSwitch(SwitchEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_icon = "mdi:shield-off-outline"

    def __init__(self, coordinator: NeoConnectCoordinator, session_id: str, session_name: str, zone: int) -> None:
        self._coordinator = coordinator
        self._sid = session_id
        self._zone = zone
        self._attr_unique_id = f"{session_id}_zone_{zone}_bypass"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, session_id)}, name=session_name,
                                            manufacturer="DSC", model="PowerSeries Neo")

    @property
    def _z(self) -> dict[str, Any] | None:
        return self._coordinator.zone(self._sid, self._zone)

    @property
    def name(self) -> str:
        z = self._z
        return f"Bypass {z.get('name') if z else f'Zone {self._zone}'}"

    @property
    def available(self) -> bool:
        return self._coordinator.connected and self._z is not None

    @property
    def is_on(self) -> bool | None:
        z = self._z
        return bool(z.get("bypassed")) if z else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        z = self._z or {}
        attrs = {"zone_number": self._zone, "zone_open": z.get("open"), "partitions": z.get("partitions")}
        attrs.update(self._coordinator.zone_attrs.get(self._zone, {}))
        return attrs

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._coordinator.async_bypass(self._zone, True, self._sid)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._coordinator.async_bypass(self._zone, False, self._sid)

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(
            self.hass, f"{SIGNAL_STATE_UPDATED}_zone_{self._sid}_{self._zone}", self._refresh))
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_CONNECTION_STATE, self._refresh))
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_EXTRAS_UPDATED, self._refresh))

    @callback
    def _refresh(self, *_: Any) -> None:
        self.async_write_ha_state()
