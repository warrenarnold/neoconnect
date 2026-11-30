# NeoConnect

**DSC PowerSeries Neo alarm panels in Home Assistant, over the TL280/TL280R IP communicator.**

NeoConnect is a Home Assistant add-on plus a matching integration. The add-on talks to the panel
using DSC's ITv2 (TLink) protocol; the integration turns that into alarm panels, zone sensors,
bypass switches and trouble sensors in Home Assistant.

It builds on Brian Humlicek's excellent [NeoHub](https://github.com/BrianHumlicek/NeoHub) and
[NeoHub Home Assistant Integration](https://github.com/BrianHumlicek/NeoHub-Home-Assistant-Integration),
and adds panel programming, confirmed zone bypass, trouble reporting and a few bug fixes.

> **Status:** private, in active use on one HS2128 panel. Not yet packaged for general release.

---

## What you get

| In Home Assistant | Details |
|---|---|
| **Alarm panel per partition** | Arm away / stay / night, disarm, live status (from NeoHub) |
| **Binary sensor per zone** | Open/closed or motion, with zone type, bypassable and force-armable attributes |
| **Trouble sensor per zone** | Diagnostic sensor, on for tamper, fault, low battery or missed supervision |
| **Bypass switch per zone** | Bypass/unbypass, waits for the panel to confirm (retries via state polling) |
| **Services** | `neoconnect.bypass_zone`, `read_panel_config`, `set_zone_partitions`, `set_partition_enabled` |
| **Bypass card** | `cards/alarm-bypass-card.js`: tick zones, enter PIN, sent to the panel, PIN never stored |

The add-on also exposes a small **panel API** (inside Home Assistant only, not on your LAN) used by
the integration: cached panel config, zone status flags, a traffic log, and raw section read/write
for installer programming.

## How it fits together

```
DSC Neo panel ──TL280 (ITv2, port 3072)──▶ NeoConnect add-on ──WebSocket + /api/config──▶ NeoConnect integration ──▶ HA entities
```

## Requirements

- DSC PowerSeries Neo panel (tested: HS2128 v1.3) with a TL280/TL280R/TL280LE communicator
- The panel's **installer code** and **integration access code** (set in the add-on's web UI)
- Home Assistant OS / Supervised (for the add-on)

## Install (current, manual)

1. **Add-on** – build and copy into `/addons/neoconnect` (see [UPSTREAM.md](UPSTREAM.md#build-and-deploy-current-manual)),
   then *Settings → Add-ons → Check for updates* and install **NeoConnect**. Open its web UI and enter
   the panel connection details and codes. Point the TL280's integration server at Home Assistant, port 3072.
2. **Integration** – copy `custom_components/neoconnect` to `/config/custom_components/`, restart,
   then *Settings → Devices & services → Add integration → NeoConnect*. Host `local-neoconnect`, port `8080`.
3. **Bypass card (optional)** – copy `cards/alarm-bypass-card.js` to `/config/www/` and add it as a
   dashboard resource (`/local/alarm-bypass-card.js`).

### Moving from NeoHub + NeoHub Tools

NeoConnect replaces the `neohub` and `neohub_tools` integrations and **keeps your entity IDs and
history**: disable (or delete) those two integrations, then add or reload NeoConnect. Their entities
move across automatically. Until you do, NeoConnect shows a notification and leaves them alone.

The add-on's slug changes from `neohub_custom` to `neoconnect`: copy the settings file from
`/addon_configs/local_neohub_custom/` to `/addon_configs/local_neoconnect/` before starting it so the
panel codes come across.

## Safety

- The panel API can **write installer programming** (zone types, partitions, raw sections). It is only
  reachable from inside Home Assistant. A switch to disable writes is planned before any public release.
- Access codes are never logged: the traffic log masks every `*Code*` field.
- The integration only reads the add-on's cached panel config; it puts the panel into programming mode
  only when you call a programming service. (The add-on itself still reads the panel's user-code list
  every few minutes, inherited from NeoHub, which floods the panel event log. Removing that is planned.)

## Repository layout

| Path | What |
|---|---|
| `NeoHub/` | Add-on source (C#/.NET 8), a fork of NeoHub; branch `neoconnect` carries our changes |
| `custom_components/neoconnect/` | Home Assistant integration |
| `cards/` | Lovelace cards |
| `addon/neoconnect/` | Add-on packaging (`config.yaml`, `Dockerfile`) |
| `tools/` | Helper scripts (secret scan before push) |
| `UPSTREAM.md` | How this fork relates to NeoHub, rebasing, build/deploy |
| `docs/NeoHub-README.md` | The original NeoHub README |

The read-only panel **sweep / dig** tool (maps every installer section) lives on branch
`tool/panel-sweep`; it is not part of NeoConnect.

## Credits and licences

- Add-on: fork of [NeoHub](https://github.com/BrianHumlicek/NeoHub) by Brian Humlicek, **GPL-3.0** (see `LICENSE.txt`).
- Integration: based on [NeoHub Home Assistant Integration](https://github.com/BrianHumlicek/NeoHub-Home-Assistant-Integration)
  by Brian Humlicek, **MIT** (see `custom_components/neoconnect/NOTICE.md`).
- Protocol library: [DSC-TLink](https://github.com/BrianHumlicek/DSC-TLink).

DSC, PowerSeries Neo and TL280 are trademarks of their owners. Not affiliated with or endorsed by DSC / Johnson Controls.
