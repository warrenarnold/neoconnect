"""WebSocket client for the NeoHub server (bypass commands + zone bypass state)."""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import SIGNAL_STATE, SIGNAL_ZONE

_LOGGER = logging.getLogger(__name__)

COMMAND_TIMEOUT = 20
RESYNC_INTERVAL = 60


class NeoHubToolsHub:
    """Keeps a WebSocket open to NeoHub and tracks zones + bypass state."""

    def __init__(self, hass: HomeAssistant, host: str, port: int, code: str) -> None:
        self.hass = hass
        self.host = host
        self.port = port
        self.code = code
        # sessions[session_id] = {"name": str, "zones": {zone_no: {...}}}
        self.sessions: dict[str, dict[str, Any]] = {}
        self.connected = False
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._task: asyncio.Task | None = None
        self._closing = False
        self._first_state = asyncio.Event()
        self._pending: dict[tuple[str, int], tuple[asyncio.Future, bool]] = {}
        self._error_waiters: list[asyncio.Future] = []
        self._prog_lock = asyncio.Lock()
        self._state_waiter: asyncio.Future | None = None
        self.zone_attrs: dict[int, dict[str, Any]] = {}
        self._attrs_task: asyncio.Task | None = None
        self._attrs_tried = -1e9

    @property
    def url(self) -> str:
        return f"ws://{self.host}:{self.port}/api/ws"

    async def async_start(self) -> None:
        self._closing = False
        self._task = self.hass.async_create_background_task(
            self._run(), "neohub_tools_ws"
        )

    async def async_wait_first_state(self, timeout: float = 20) -> bool:
        try:
            await asyncio.wait_for(self._first_state.wait(), timeout)
            return True
        except asyncio.TimeoutError:
            return False

    async def async_stop(self) -> None:
        self._closing = True
        if self._ws is not None and not self._ws.closed:
            await self._ws.close()
        if self._task:
            self._task.cancel()

    async def _run(self) -> None:
        session = async_get_clientsession(self.hass)
        delay = 2
        while not self._closing:
            try:
                async with session.ws_connect(self.url, heartbeat=30) as ws:
                    self._ws = ws
                    self.connected = True
                    delay = 2
                    _LOGGER.debug("Connected to NeoHub at %s", self.url)
                    await ws.send_str(json.dumps({"type": "get_full_state"}))
                    while True:
                        try:
                            msg = await ws.receive(timeout=RESYNC_INTERVAL)
                        except asyncio.TimeoutError:
                            # Quiet for a while: resync so switches never drift from the panel.
                            await ws.send_str(json.dumps({"type": "get_full_state"}))
                            continue
                        if msg.type == aiohttp.WSMsgType.TEXT:
                            self._handle(msg.data)
                        elif msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING,
                                          aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                            break
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("NeoHub WebSocket error: %s", err)
            self.connected = False
            self._ws = None
            async_dispatcher_send(self.hass, SIGNAL_STATE)
            if self._closing:
                break
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)

    def _handle(self, raw: str) -> None:
        try:
            data = json.loads(raw)
        except ValueError:
            return
        mtype = data.get("type")
        if mtype == "full_state":
            sessions = {}
            for s in data.get("sessions", []):
                zones = {}
                for z in s.get("zones", []):
                    zones[int(z["zone_number"])] = {
                        "name": z.get("name") or f"Zone {z['zone_number']}",
                        "open": bool(z.get("open")),
                        "bypassed": bool(z.get("bypassed")),
                        "partitions": [int(p) for p in z.get("partitions", [])],
                    }
                sessions[s["session_id"]] = {"name": s.get("name", s["session_id"]), "zones": zones}
            self.sessions = sessions
            self._first_state.set()
            if self._state_waiter is not None and not self._state_waiter.done():
                self._state_waiter.set_result(True)
            self._resolve_pending()
            now = self.hass.loop.time()
            if (not self.zone_attrs and sessions and any(s["zones"] for s in sessions.values())
                    and now - self._attrs_tried >= 120
                    and (self._attrs_task is None or self._attrs_task.done())):
                # Only ever read NeoHub's cached copy, at most every 2 min, so we never
                # trigger panel programming-mode reads ourselves.
                self._attrs_tried = now
                self._attrs_task = self.hass.async_create_background_task(
                    self._async_load_zone_attrs(), "neohub_tools_zone_attrs")
            async_dispatcher_send(self.hass, SIGNAL_STATE)
        elif mtype == "zone_update":
            sid = data.get("session_id")
            zno = int(data.get("zone_number", 0))
            sess = self.sessions.setdefault(sid, {"name": sid, "zones": {}})
            zone = sess["zones"].get(zno)
            if zone is None:
                zone = sess["zones"][zno] = {"name": f"Zone {zno}", "open": False,
                                             "bypassed": False, "partitions": []}
            zone["open"] = bool(data.get("open"))
            zone["bypassed"] = bool(data.get("bypassed"))
            pending = self._pending.get((sid, zno))
            if pending:
                fut, target = pending
                if not fut.done() and target == zone["bypassed"]:
                    fut.set_result(True)
            async_dispatcher_send(self.hass, SIGNAL_ZONE.format(sid, zno))
        elif mtype == "error":
            message = data.get("message", "Unknown NeoHub error")
            _LOGGER.warning("NeoHub error: %s", message)
            for fut in self._error_waiters:
                if not fut.done():
                    fut.set_exception(HomeAssistantError(f"NeoHub: {message}"))

    def default_session(self) -> str | None:
        return next(iter(self.sessions), None)

    async def _async_load_zone_attrs(self) -> None:
        """Read zone type / bypassable / force-armable from NeoHub's cached panel config."""
        sid = self.default_session()
        if not sid:
            return
        try:
            cfg = await self.async_api("GET", f"/api/config/{sid}", timeout=240)
        except HomeAssistantError as err:
            _LOGGER.debug("Zone attributes not available yet: %s", err)
            return
        attrs = {}
        for z in (cfg or {}).get("zones", []):
            if z.get("attributes_raw", "0000") == "0000" and z.get("definition") == "NullZone":
                continue
            attrs[int(z["zone"])] = {"zone_type": z.get("definition"),
                                     "bypassable": bool(z.get("bypassable")),
                                     "force_armable": bool(z.get("force_armable"))}
        if any(a["bypassable"] or a["force_armable"] for a in attrs.values()):
            self.zone_attrs = attrs
            async_dispatcher_send(self.hass, SIGNAL_STATE)

    def _resolve_pending(self) -> None:
        for (sid, zno), (fut, target) in list(self._pending.items()):
            zone = self.sessions.get(sid, {}).get("zones", {}).get(zno)
            if zone is not None and zone["bypassed"] == target and not fut.done():
                fut.set_result(True)
        async_dispatcher_send(self.hass, SIGNAL_STATE)

    async def async_refresh(self, timeout: float = 5) -> bool:
        """Ask NeoHub for a fresh full_state and wait for it."""
        if self._ws is None or self._ws.closed:
            return False
        self._state_waiter = asyncio.get_running_loop().create_future()
        try:
            await self._ws.send_str(json.dumps({"type": "get_full_state"}))
            await asyncio.wait_for(self._state_waiter, timeout)
            return True
        except (asyncio.TimeoutError, aiohttp.ClientError):
            return False
        finally:
            self._state_waiter = None

    async def async_bypass(
        self,
        zone: int,
        bypass: bool,
        session_id: str | None = None,
        partition: int | None = None,
        code: str | None = None,
    ) -> None:
        if self._ws is None or self._ws.closed:
            raise HomeAssistantError("Not connected to NeoHub")
        sid = session_id or self.default_session()
        if sid is None or sid not in self.sessions:
            raise HomeAssistantError("No panel session available in NeoHub")
        await self.async_refresh()
        zinfo = self.sessions.get(sid, {}).get("zones", {}).get(int(zone))
        if zinfo is None:
            raise HomeAssistantError(f"Zone {zone} not found")
        if zinfo["bypassed"] == bypass:
            return
        part = partition or (zinfo["partitions"][0] if zinfo["partitions"] else 1)
        use_code = code or self.code
        if not use_code:
            raise HomeAssistantError("No access code configured for bypass")

        loop = asyncio.get_running_loop()
        done: asyncio.Future = loop.create_future()
        err: asyncio.Future = loop.create_future()
        self._pending[(sid, int(zone))] = (done, bypass)
        self._error_waiters.append(err)
        try:
            # "type" must be first for NeoHub's polymorphic JSON deserialiser
            await self._ws.send_str(json.dumps({
                "type": "bypass_zone",
                "session_id": sid,
                "partition_number": int(part),
                "zone_number": int(zone),
                "bypass": bool(bypass),
                "code": str(use_code),
            }))
            # The panel normally reports the change straight away (zone_update), but if that
            # message is missed, polling NeoHub's state still confirms it.
            finished: set = set()
            loop_end = loop.time() + COMMAND_TIMEOUT
            while not finished and loop.time() < loop_end:
                finished, _ = await asyncio.wait({done, err}, timeout=3,
                                                 return_when=asyncio.FIRST_COMPLETED)
                if not finished:
                    await self.async_refresh(timeout=3)
                    if done.done():
                        finished = {done}
            if not finished:
                raise HomeAssistantError(
                    f"No confirmation from panel for zone {zone} bypass within {COMMAND_TIMEOUT}s"
                )
            for f in finished:
                f.result()  # raises if error
        finally:
            self._pending.pop((sid, int(zone)), None)
            if err in self._error_waiters:
                self._error_waiters.remove(err)
            for f in (done, err):
                if not f.done():
                    f.cancel()

    # ---------- Panel programming (Warren's NeoHub build: /api/config) ----------

    async def async_api(self, method: str, path: str, body: Any = None, timeout: float = 240) -> Any:
        session = async_get_clientsession(self.hass)
        url = f"http://{self.host}:{self.port}{path}"
        try:
            async with session.request(method, url, json=body,
                                       timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
                text = await resp.text()
                try:
                    data = json.loads(text) if text else None
                except ValueError:
                    data = text
                if resp.status >= 400:
                    msg = data.get("detail") or data.get("error") if isinstance(data, dict) else data
                    raise HomeAssistantError(f"NeoHub {resp.status}: {msg}")
                return data
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise HomeAssistantError(f"NeoHub programming API unreachable: {err}") from err

    def _sid(self, session_id: str | None) -> str:
        sid = session_id or self.default_session()
        if not sid:
            raise HomeAssistantError("No panel session connected to NeoHub")
        return sid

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

    async def async_set_partition_enabled(self, partition: int, enabled: bool,
                                          session_id: str | None = None) -> dict:
        if partition == 1 and not enabled:
            raise HomeAssistantError("Partition 1 can't be disabled")
        sid = self._sid(session_id)
        async with self._prog_lock:
            mask = await self._raw_read(sid, [200, 1])
            new = mask | (1 << (partition - 1)) if enabled else mask & ~(1 << (partition - 1))
            if new != mask:
                await self._raw_write(sid, [200, 1], new)
            return {"partition": partition, "enabled": enabled, "changed": new != mask,
                    "enabled_partitions": [p for p in range(1, 9) if new & (1 << (p - 1))]}

    async def async_set_zone_partitions(self, zone: int, partitions: list[int],
                                        session_id: str | None = None) -> dict:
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
            bit = 1 << ((zone - 1) % 8)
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
