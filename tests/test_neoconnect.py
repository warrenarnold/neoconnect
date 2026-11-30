"""Smoke tests: NeoConnect against a fake add-on (WebSocket + /api/config)."""

from __future__ import annotations

import asyncio
import json

import pytest
from aiohttp import WSMsgType, web
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from custom_components.neoconnect.const import DOMAIN

SID = "180000000001"


def _state():
    return {
        "type": "full_state",
        "sessions": [{
            "session_id": SID,
            "name": "DSC Neo Alarm",
            "partitions": [{"partition_number": 1, "name": "House", "status": "disarmed"}],
            "zones": [
                {"zone_number": 9, "name": "Study Sensor", "open": False, "bypassed": False,
                 "partitions": [1], "device_class": "motion"},
                {"zone_number": 10, "name": "Dining Sliding Door", "open": True, "bypassed": False,
                 "partitions": [1], "device_class": "door"},
            ],
        }],
    }


@pytest.fixture
async def fake_addon(socket_enabled, unused_tcp_port):
    port = unused_tcp_port
    state = _state()
    sent_codes: list[str] = []

    async def ws(request):
        sock = web.WebSocketResponse()
        await sock.prepare(request)
        async for msg in sock:
            if msg.type != WSMsgType.TEXT:
                continue
            data = json.loads(msg.data)
            if data["type"] == "get_full_state":
                await sock.send_json(state)
            elif data["type"] == "bypass_zone":
                sent_codes.append(data["code"])
                for z in state["sessions"][0]["zones"]:
                    if z["zone_number"] == data["zone_number"]:
                        z["bypassed"] = data["bypass"]
                await asyncio.sleep(0.05)
                await sock.send_json({"type": "zone_update", "session_id": SID,
                                      "zone_number": data["zone_number"], "bypassed": data["bypass"]})
        return sock

    async def config(request):
        return web.json_response({"zones": [
            {"zone": 9, "definition": "Delay1", "bypassable": True, "force_armable": False},
            {"zone": 10, "definition": "Instant", "bypassable": False, "force_armable": True},
        ]})

    async def zone_status(request):
        return web.json_response([
            {"zone": 9, "low_battery": True, "supervision_missed": False, "tamper": False, "fault": False},
            {"zone": 10, "low_battery": False, "supervision_missed": False, "tamper": False, "fault": False},
        ])

    app = web.Application()
    app.router.add_get("/api/ws", ws)
    app.router.add_get(f"/api/config/{SID}", config)
    app.router.add_get(f"/api/config/{SID}/zone-status", zone_status)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", port)
    await site.start()
    yield {"port": port, "codes": sent_codes}
    await runner.cleanup()


async def test_setup_migrate_bypass_trouble(hass: HomeAssistant, enable_custom_integrations, fake_addon):
    ent_reg = er.async_get(hass)

    # Legacy integrations, present but disabled/not loaded, with their entities.
    old_neohub = MockConfigEntry(domain="neohub", data={})
    old_tools = MockConfigEntry(domain="neohub_tools", data={})
    old_neohub.add_to_hass(hass)
    old_tools.add_to_hass(hass)
    ent_reg.async_get_or_create("binary_sensor", "neohub", f"{SID}_zone_9", config_entry=old_neohub,
                                suggested_object_id="alarm_study_sensor")
    ent_reg.async_get_or_create("alarm_control_panel", "neohub", f"{SID}_partition_1", config_entry=old_neohub,
                                suggested_object_id="house_alarm")
    ent_reg.async_get_or_create("switch", "neohub_tools", f"{SID}_zone_9_bypass", config_entry=old_tools,
                                suggested_object_id="neohub_tools_bypass_study_sensor")
    hass.states.async_set("switch.neohub_tools_bypass_study_sensor", "unavailable")

    entry = MockConfigEntry(domain=DOMAIN, data={"host": "127.0.0.1", "port": fake_addon["port"], "ssl": False},
                            options={})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    # Entity IDs kept, now owned by NeoConnect.
    for eid in ("binary_sensor.alarm_study_sensor", "alarm_control_panel.house_alarm",
                "switch.neohub_tools_bypass_study_sensor"):
        reg = ent_reg.async_get(eid)
        assert reg is not None and reg.platform == DOMAIN, eid
        assert hass.states.get(eid) is not None, eid
    assert hass.states.get("alarm_control_panel.house_alarm").state == "disarmed"
    assert hass.states.get("binary_sensor.alarm_study_sensor").state == "off"

    # New entities for zone 10 (no legacy entry) get normal IDs.
    door = [e for e in ent_reg.entities.values() if e.platform == DOMAIN and e.unique_id == f"{SID}_zone_10"]
    assert door and hass.states.get(door[0].entity_id).state == "on"

    # Extras: zone attributes + trouble flags.
    coord = hass.data[DOMAIN][entry.entry_id]
    await coord._async_load_zone_attrs()
    await coord.async_refresh_zone_status()
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.alarm_study_sensor").attributes["zone_type"] == "Delay1"
    trouble = [e for e in ent_reg.entities.values() if e.unique_id == f"{SID}_zone_9_trouble"][0]
    t = hass.states.get(trouble.entity_id)
    assert t.state == "on" and t.attributes["low_battery"] is True

    # Bypass with a per-call code; switch reflects the confirmed panel state.
    await hass.services.async_call(DOMAIN, "bypass_zone", {"zone": 9, "bypass": True, "code": "1234"}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get("switch.neohub_tools_bypass_study_sensor").state == "on"
    assert fake_addon["codes"] == ["1234"]

    # No code anywhere -> clear error, nothing sent.
    with pytest.raises(Exception, match="access code"):
        await hass.services.async_call(DOMAIN, "bypass_zone", {"zone": 9, "bypass": False}, blocking=True)
    assert fake_addon["codes"] == ["1234"]

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_legacy_still_loaded_is_left_alone(hass: HomeAssistant, enable_custom_integrations, fake_addon):
    ent_reg = er.async_get(hass)
    old = MockConfigEntry(domain="neohub", data={})
    old.add_to_hass(hass)
    ent_reg.async_get_or_create("binary_sensor", "neohub", f"{SID}_zone_9", config_entry=old,
                                suggested_object_id="alarm_study_sensor")
    # Pretend it's running.
    old.mock_state(hass, ConfigEntryState.LOADED)

    entry = MockConfigEntry(domain=DOMAIN, data={"host": "127.0.0.1", "port": fake_addon["port"], "ssl": False})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert ent_reg.async_get("binary_sensor.alarm_study_sensor").platform == "neohub"
    notes = hass.states.async_entity_ids("persistent_notification")
    assert await hass.config_entries.async_unload(entry.entry_id)
