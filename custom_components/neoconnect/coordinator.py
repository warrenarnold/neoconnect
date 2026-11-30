"""Coordinator for NeoConnect.

Live state (partitions, zones, bypass) comes over the add-on's WebSocket (pyneohub client, from
Brian Humlicek's NeoHub HA integration). NeoConnect adds: confirmed zone bypass, periodic resync,
panel programming via the add-on's /api/config REST API, cached zone attributes (zone type,
bypassable, force-armable) and per-zone trouble flags (low battery, missed supervision, tamper, fault).
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from typing import Any

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import (
    COMMAND_TIMEOUT,
    RESYNC_INTERVAL,
    SIGNAL_CONNECTION_STATE,
    SIGNAL_EXTRAS_UPDATED,
    SIGNAL_STATE_UPDATED,
    ZONE_ATTRS_RETRY,
    ZONE_STATUS_INTERVAL,
)
from .pyneohub import NeoHubClient, NeoHubConnectionError

_LOGGER = logging.getLogger(__name__)

TROUBLE_FLAGS = ("tamper", "fault", "low_battery", "supervision_missed")


class NeoConnectCoordinator:
    """Owns the add-on connection and everything NeoConnect knows about the panel."""

    def __init__(
        self,
        hass: HomeAssistant,
        host: str,
        port: int,
        ssl: bool,
        access_token: str | None = None,
        bypass_code: str | None = None,
    ) -> None:
        self.hass = hass
        self.host = host
        self.port = port
        self.ssl = ssl
        self.access_token = access_token
        self.bypass_code = bypass_code or None
        self._client = NeoHubClient(host=host, port=port, ssl=ssl, access_token=access_token)

        self._unregister_callbacks: list[Callable[[], None]] = []
        self._state_event = asyncio.Event()
        self._tasks: list[asyncio.Task] = []

        # Bypass confirmation: (session_id, zone) -> (future, wanted bypass state)
        self._pending: dict[tuple[str, int], tuple[asyncio.Future, bool]] = {}
        self._error_waiters: list[asyncio.Future] = []
        self._prog_lock = asyncio.Lock()

        # Extras from the add-on REST API (None = not checked yet, False = add-on has no API)
        self.api_supported: bool | None = None
        self.zone_attrs: dict[int, dict[str, Any]] = {}
        self.zone_status: dict[int, dict[str, bool]] = {}
        self._attrs_tried = -1e9

    # ── Basic properties ─────────────────────────────────────────────────

    @property
    def client(self) -> NeoHubClient:
        return self._client

    @property
    def connected(self) -> bool:
        return self._client.connected

    @property
    def state(self) -> dict[str, Any]:
        """Full state keyed by session_id (as sent by the add-on)."""
        return self._client.state

    def default_session(self) -> str | None:
        return next(iter(self.state), None)

    def zone(self, session_id: str, zone_number: int) -> dict[str, Any] | None:
        for z in self.state.get(session_id, {}).get("zones", []):
            if int(z.get("zone_number", -1)) == int(zone_number):
                return z
        return None

    # ── Lifecycle ────────────────────────────────────────────────────────

    def async_setup(self) -> None:
        if not self._unregister_callbacks:
            self._register_callbacks()

    async def async_connect(self) -> bool:
        try:
            await self._client.connect()
        except NeoHubConnectionError as err:
            _LOGGER.warning("Failed to connect to NeoConnect add-on (%s:%s): %s", self.host, self.port, err)
            return False
        return True

    def async_start_background(self) -> None:
        """Start resync and extras polling (after the first state has arrived)."""
        self._tasks.append(self.hass.async_create_background_task(self._resync_loop(), "neoconnect_resync"))
        self._tasks.append(self.hass.async_create_background_task(self._extras_loop(), "neoconnect_extras"))

    async def async_wait_for_state_update(self, timeout: float) -> bool:
        self._state_event.clear()
        try:
            await asyncio.wait_for(self._state_event.wait(), timeout)
            return True
        except asyncio.TimeoutError:
            return False

    async def async_shutdown(self) -> None:
        for task in self._tasks:
            task.cancel()
        self._tasks.clear()
        for unregister in self._unregister_callbacks:
            unregister()
        self._unregister_callbacks.clear()
        await self._client.disconnect()

    def _register_callbacks(self) -> None:
        c = self._client
        self._unregister_callbacks += [
            c.register_connection_callback(self._handle_connection),
            c.register_disconnection_callback(self._handle_disconnection),
            c.register_full_state_callback(self._handle_full_state),
            c.register_partition_update_callback(self._handle_partition_update),
            c.register_zone_update_callback(self._handle_zone_update),
            c.register_error_callback(self._handle_error),
        ]

    # ── WebSocket events ─────────────────────────────────────────────────

    def _handle_connection(self) -> None:
        async_dispatcher_send(self.hass, SIGNAL_CONNECTION_STATE, True)

    def _handle_disconnection(self) -> None:
        _LOGGER.warning("NeoConnect add-on disconnected")
        async_dispatcher_send(self.hass, SIGNAL_CONNECTION_STATE, False)

    def _handle_full_state(self, data: dict[str, Any]) -> None:
        for session in data.get("sessions", []):
            sid = session.get("session_id")
            if sid is None:
                continue
            for partition in session.get("partitions", []):
                pn = partition.get("partition_number")
                if pn is not None:
                    async_dispatcher_send(self.hass, f"{SIGNAL_STATE_UPDATED}_partition_{sid}_{pn}", partition)
            for zone in session.get("zones", []):
                zn = zone.get("zone_number")
                if zn is not None:
                    async_dispatcher_send(self.hass, f"{SIGNAL_STATE_UPDATED}_zone_{sid}_{zn}", zone)
        self._state_event.set()
        self._resolve_pending()

    def _handle_partition_update(self, data: dict[str, Any]) -> None:
        sid, pn = data.get("session_id"), data.get("partition_number")
        if sid is not None and pn is not None:
            async_dispatcher_send(self.hass, f"{SIGNAL_STATE_UPDATED}_partition_{sid}_{pn}", data)

    def _handle_zone_update(self, data: dict[str, Any]) -> None:
        sid, zn = data.get("session_id"), data.get("zone_number")
        if sid is None or zn is None:
            return
        async_dispatcher_send(self.hass, f"{SIGNAL_STATE_UPDATED}_zone_{sid}_{zn}", data)
        pending = self._pending.get((sid, int(zn)))
        if pending and "bypassed" in data:
            fut, target = pending
            if not fut.done() and bool(data["bypassed"]) == target:
                fut.set_result(True)

    def _handle_error(self, message: str) -> None:
        for fut in self._error_waiters:
            if not fut.done():
                fut.set_exception(HomeAssistantError(f"Panel: {message}"))

    def _resolve_pending(self) -> None:
        for (sid, zn), (fut, target) in list(self._pending.items()):
            z = self.zone(sid, zn)
            if z is not None and bool(z.get("bypassed")) == target and not fut.done():
                fut.set_result(True)

    # ── Background loops ─────────────────────────────────────────────────

    async def _resync_loop(self) -> None:
        """Keep HA from drifting from the panel if a push message is ever missed."""
        while True:
            await asyncio.sleep(RESYNC_INTERVAL)
            if self.connected:
                try:
                    await self._client.request_full_state()
                except Exception:  # noqa: BLE001
                    _LOGGER.debug("Resync request failed", exc_info=True)

    async def _extras_loop(self) -> None:
        """Zone attributes (once) and trouble flags (every few minutes) from the add-on REST API."""
        while True:
            if self.connected and self.api_supported is not False:
                if not self.zone_attrs:
                    await self._async_load_zone_attrs()
                await self.async_refresh_zone_status()
            await asyncio.sleep(ZONE_STATUS_INTERVAL if self.zone_attrs else ZONE_ATTRS_RETRY)

    # ── REST API (NeoConnect add-on) ─────────────────────────────────────

    async def async_api(self, method: str, path: str, body: Any = None, timeout: float = 240) -> Any:
        session = async_get_clientsession(self.hass)
        scheme = "https" if self.ssl else "http"
        headers = {"Authorization": f"Bearer {self.access_token}"} if self.access_token else None
        try:
            async with session.request(method, f"{scheme}://{self.host}:{self.port}{path}", json=body,
                                       headers=headers, timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
                text = await resp.text()
                try:
                    data = json.loads(text) if text else None
                except ValueError:
                    data = text
                if resp.status == 404 and "/api/config/" in path and data is None:
                    self.api_supported = False
                if resp.status >= 400:
                    msg = (data.get("detail") or data.get("error")) if isinstance(data, dict) else data
                    raise HomeAssistantError(f"NeoConnect {resp.status}: {msg}")
                return data
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise HomeAssistantError(f"NeoConnect API unreachable: {err}") from err

    def _sid(self, session_id: str | None) -> str:
        sid = session_id or self.default_session()
        if not sid:
            raise HomeAssistantError("No panel connected to the NeoConnect add-on")
        return sid

    async def async_refresh_zone_status(self) -> None:
        """Read per-zone trouble flags. Cheap status request, no programming mode."""
        sid = self.default_session()
        if not sid:
            return
        count = max((int(z.get("zone_number", 0)) for z in self.state.get(sid, {}).get("zones", [])), default=0)
        if count <= 0:
            return
        try:
            rows = await self.async_api("GET", f"/api/config/{sid}/zone-status?count={count}", timeout=30)
        except HomeAssistantError as err:
            _LOGGER.debug("Zone status not available: %s", err)
            return
        self.api_supported = True
        self.zone_status = {
            int(r["zone"]): {k: bool(r.get(k)) for k in TROUBLE_FLAGS} for r in (rows or []) if "zone" in r
        }
        async_dispatcher_send(self.hass, SIGNAL_EXTRAS_UPDATED)

    async def _async_load_zone_attrs(self) -> None:
        """Zone type / bypassable / force-armable from the add-on's cached panel config.

        Only ever reads the cache (409 if not read yet) so NeoConnect never puts the panel into
        programming mode on its own.
        """
        now = self.hass.loop.time()
        if now - self._attrs_tried < ZONE_ATTRS_RETRY:
            return
        self._attrs_tried = now
        sid = self.default_session()
        if not sid:
            return
        try:
            cfg = await self.async_api("GET", f"/api/config/{sid}", timeout=60)
        except HomeAssistantError as err:
            _LOGGER.debug("Zone attributes not available yet: %s", err)
            return
        self.api_supported = True
        attrs: dict[int, dict[str, Any]] = {}
        for z in (cfg or {}).get("zones", []):
            attrs[int(z["zone"])] = {
                "zone_type": z.get("definition"),
                "bypassable": bool(z.get("bypassable")),
                "force_armable": bool(z.get("force_armable")),
            }
        if any(a["bypassable"] or a["force_armable"] for a in attrs.values()):
            self.zone_attrs = attrs
            async_dispatcher_send(self.hass, SIGNAL_EXTRAS_UPDATED)

    # ── Bypass ───────────────────────────────────────────────────────────

    async def async_refresh(self, timeout: float = 5) -> bool:
        if not self.connected:
            return False
        self._state_event.clear()
        await self._client.request_full_state()
        try:
            await asyncio.wait_for(self._state_event.wait(), timeout)
            return True
        except asyncio.TimeoutError:
            return False

    async def async_bypass(
        self,
        zone: int,
        bypass: bool,
        session_id: str | None = None,
        partition: int | None = None,
        code: str | None = None,
    ) -> None:
        """Bypass/unbypass a zone and wait until the panel confirms it."""
        if not self.connected:
            raise HomeAssistantError("Not connected to the NeoConnect add-on")
        sid = self._sid(session_id)
        await self.async_refresh()
        zinfo = self.zone(sid, zone)
        if zinfo is None:
            raise HomeAssistantError(f"Zone {zone} not found")
        if bool(zinfo.get("bypassed")) == bypass:
            return
        parts = zinfo.get("partitions") or [1]
        part = partition or int(parts[0])
        use_code = code or self.bypass_code
        if not use_code:
            raise HomeAssistantError("An access code is needed to bypass zones")

        loop = asyncio.get_running_loop()
        done: asyncio.Future = loop.create_future()
        err: asyncio.Future = loop.create_future()
        self._pending[(sid, int(zone))] = (done, bypass)
        self._error_waiters.append(err)
        try:
            await self._client.bypass_zone(sid, part, int(zone), bypass, use_code)
            finished: set = set()
            end = loop.time() + COMMAND_TIMEOUT
            while not finished and loop.time() < end:
                finished, _ = await asyncio.wait({done, err}, timeout=3, return_when=asyncio.FIRST_COMPLETED)
                if not finished:
                    # Push message missed? Poll state to confirm instead.
                    await self.async_refresh(timeout=3)
                    if done.done():
                        finished = {done}
            if not finished:
                raise HomeAssistantError(f"No confirmation from panel for zone {zone} within {COMMAND_TIMEOUT}s")
            for f in finished:
                f.result()
        finally:
            self._pending.pop((sid, int(zone)), None)
            if err in self._error_waiters:
                self._error_waiters.remove(err)
            for f in (done, err):
                if not f.done():
                    f.cancel()

    # ── Panel programming ────────────────────────────────────────────────

    async def _raw_read(self, sid: str, address: list[int]) -> int:
        data = await self.async_api("POST", f"/api/config/{sid}/raw", {"address": address, "count": 1})
        if not isinstance(data, dict) or not data.get("data"):
            raise HomeAssistantError(f"Panel returned no data for section {address}")
        return int(data["data"][:2], 16)

    async def _raw_write(self, sid: str, address: list[int], value: int) -> None:
        await self.async_api("POST", f"/api/config/{sid}/raw", {"address": address, "write": f"{value:02X}"})
        if await self._raw_read(sid, address) != value:
            raise HomeAssistantError(f"Panel did not accept write to section {address}")

    async def async_read_config(self, refresh: bool = False, session_id: str | None = None) -> dict:
        sid = self._sid(session_id)
        async with self._prog_lock:
            return await self.async_api("GET", f"/api/config/{sid}" + ("?refresh=true" if refresh else ""))

    async def async_enabled_partitions(self, sid: str) -> list[int]:
        mask = await self._raw_read(sid, [200, 1])
        return [p for p in range(1, 9) if mask & (1 << (p - 1))]

    async def async_set_partition_enabled(self, partition: int, enabled: bool, session_id: str | None = None) -> dict:
        if partition == 1 and not enabled:
            raise HomeAssistantError("Partition 1 can't be disabled")
        sid = self._sid(session_id)
        async with self._prog_lock:
            mask = await self._raw_read(sid, [200, 1])
            bit = 1 << (partition - 1)
            new = mask | bit if enabled else mask & ~bit
            if new != mask:
                await self._raw_write(sid, [200, 1], new)
            return {
                "partition": partition,
                "enabled": enabled,
                "changed": new != mask,
                "enabled_partitions": [p for p in range(1, 9) if new & (1 << (p - 1))],
            }

    async def async_set_zone_partitions(self, zone: int, partitions: list[int], session_id: str | None = None) -> dict:
        partitions = sorted({int(p) for p in partitions})
        if not partitions:
            raise HomeAssistantError("A zone must stay in at least one partition")
        sid = self._sid(session_id)
        async with self._prog_lock:
            enabled = await self.async_enabled_partitions(sid)
            missing = [p for p in partitions if p not in enabled]
            if missing:
                raise HomeAssistantError(f"Partition(s) {missing} not enabled - enable them first")
            byte_idx = (zone - 1) // 8 + 1
            bit = 1 << ((zone - 1) % 8)  # LSB-first
            changes = []
            # Add to the new partitions first so the zone is never unassigned, then remove.
            for p in partitions + [p for p in enabled if p not in partitions]:
                addr = [200 + p, byte_idx]
                cur = await self._raw_read(sid, addr)
                new = cur | bit if p in partitions else cur & ~bit
                if new != cur:
                    await self._raw_write(sid, addr, new)
                    changes.append({"partition": p, "added" if p in partitions else "removed": zone})
            return {"zone": zone, "partitions": partitions, "changes": changes}
