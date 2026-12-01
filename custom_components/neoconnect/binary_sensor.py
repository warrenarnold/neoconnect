"""Binary sensors for NeoConnect: one per zone (open/closed) plus one 'trouble' sensor per zone.

Zone sensors come from Brian Humlicek's NeoHub HA integration (MIT). NeoConnect adds the panel's
zone type / bypassable / force-armable flags as attributes, and a diagnostic trouble sensor that is
on when the panel reports tamper, fault, low battery or a missed supervision check-in.
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, SIGNAL_CONNECTION_STATE, SIGNAL_EXTRAS_UPDATED, SIGNAL_STATE_UPDATED
from .coordinator import TROUBLE_FLAGS, NeoConnectCoordinator

_LOGGER = logging.getLogger(__name__)

DEVICE_CLASS_MAP: dict[str, BinarySensorDeviceClass] = {
    "door": BinarySensorDeviceClass.DOOR,
    "window": BinarySensorDeviceClass.WINDOW,
    "motion": BinarySensorDeviceClass.MOTION,
    "smoke": BinarySensorDeviceClass.SMOKE,
    "gas": BinarySensorDeviceClass.GAS,
    "moisture": BinarySensorDeviceClass.MOISTURE,
    "vibration": BinarySensorDeviceClass.VIBRATION,
    "safety": BinarySensorDeviceClass.SAFETY,
}


def _device(session_id: str, session_name: str) -> DeviceInfo:
    return DeviceInfo(identifiers={(DOMAIN, session_id)}, name=session_name, manufacturer="DSC", model="PowerSeries Neo")


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator: NeoConnectCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[BinarySensorEntity] = []
    for session_id, session in coordinator.state.items():
        session_name = session.get("name") or session_id
        if session_name == session_id:
            session_name = "DSC Neo Alarm"
        for zone in session.get("zones", []):
            zn = zone["zone_number"]
            name = zone.get("name", f"Zone {zn}")
            entities.append(DscZoneSensor(coordinator, session_id, session_name, zn, name,
                                          zone.get("device_class", ""), zone.get("open", False),
                                          zone.get("bypassed", False), zone.get("partitions", [])))
            entities.append(DscZoneTroubleSensor(coordinator, session_id, session_name, zn, name))
    async_add_entities(entities)


class _ZoneBase(BinarySensorEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, coordinator: NeoConnectCoordinator, session_id: str, session_name: str, zone_number: int) -> None:
        self._coordinator = coordinator
        self._session_id = session_id
        self._zone_number = int(zone_number)
        self._attr_device_info = _device(session_id, session_name)

    @property
    def available(self) -> bool:
        return self._coordinator.connected

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(
            self.hass, f"{SIGNAL_STATE_UPDATED}_zone_{self._session_id}_{self._zone_number}", self._handle_update))
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_CONNECTION_STATE, self._handle_simple))
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_EXTRAS_UPDATED, self._handle_simple))

    @callback
    def _handle_update(self, data: dict[str, Any]) -> None:
        self.async_write_ha_state()

    @callback
    def _handle_simple(self, *_: Any) -> None:
        self.async_write_ha_state()


class DscZoneSensor(_ZoneBase):
    """A DSC Neo zone (open/closed, motion detected, etc.)."""

    def __init__(self, coordinator, session_id, session_name, zone_number, zone_name,
                 device_class_str, initial_open, initial_bypassed, partition_list) -> None:
        super().__init__(coordinator, session_id, session_name, zone_number)
        self._bypassed = initial_bypassed
        self._partition_list = partition_list
        self._attr_unique_id = f"{session_id}_zone_{zone_number}"  # same as the neohub integration
        self._attr_name = zone_name
        self._attr_is_on = initial_open
        self._attr_device_class = DEVICE_CLASS_MAP.get(device_class_str)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attrs: dict[str, Any] = {
            "zone_number": self._zone_number,
            "bypassed": self._bypassed,
            "partitions": self._partition_list,
        }
        attrs.update(self._coordinator.zone_attrs.get(self._zone_number, {}))
        return attrs

    @callback
    def _handle_update(self, data: dict[str, Any]) -> None:
        if "open" in data:
            self._attr_is_on = data["open"]
        if "bypassed" in data:
            self._bypassed = data["bypassed"]
        if "partitions" in data:
            self._partition_list = data["partitions"]
        self.async_write_ha_state()


class DscZoneTroubleSensor(_ZoneBase):
    """On when the panel reports tamper, fault, low battery or missed supervision for the zone."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, session_id, session_name, zone_number, zone_name) -> None:
        super().__init__(coordinator, session_id, session_name, zone_number)
        self._attr_unique_id = f"{session_id}_zone_{zone_number}_trouble"
        self._attr_name = f"{zone_name} trouble"

    @property
    def _flags(self) -> dict[str, bool] | None:
        return self._coordinator.zone_status.get(self._zone_number)

    @property
    def available(self) -> bool:
        return self._coordinator.connected and self._flags is not None

    @property
    def is_on(self) -> bool | None:
        flags = self._flags
        return None if flags is None else any(flags.get(k) for k in TROUBLE_FLAGS)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return dict(self._flags or {})
