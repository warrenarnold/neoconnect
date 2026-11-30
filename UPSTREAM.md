# NeoConnect ↔ upstream NeoHub

NeoConnect is Warren's private fork of **BrianHumlicek/NeoHub** (GPLv3), plus a Home Assistant
integration (`custom_components/neoconnect`, based on Brian's MIT-licensed NeoHub HA integration and
merged with the old NeoHub Tools), a bypass card (`cards/`) and add-on packaging (`addon/neoconnect`).

Two upstreams:
- **Add-on (C#)**: https://github.com/BrianHumlicek/NeoHub, rebased (see below).
- **Integration (Python)**: https://github.com/BrianHumlicek/NeoHub-Home-Assistant-Integration, vendored
  into `custom_components/neoconnect` at commit `6ebc3e0`. Not rebased: when Brian changes it, diff his
  `custom_components/neohub` against that commit and port the relevant changes by hand (mostly
  `pyneohub/client.py`, `alarm_control_panel.py`, `binary_sensor.py`).

- Upstream repo: https://github.com/BrianHumlicek/NeoHub
- Base commit: `61a1a0e` ("Final audit review. add load/save, change page to load on opening…")
- Our branch: `neoconnect`
- Remotes: `upstream` = Brian's repo, `origin` = Warren's private repo

## Our commits on top of upstream

| Commit | Type | Notes |
|---|---|---|
| fix: partition enable uses [200][001] bitmask | **bug fix** | candidate upstream PR |
| fix: zone-to-partition assignment bits are LSB-first | **bug fix** | candidate upstream PR |
| fix: read zone attributes in batches of 32 | **bug fix** | candidate upstream PR |
| change: keep Null zones visible | NeoConnect only | one constant in PanelConfigurationHandler |
| feat(tlink): panel traffic log + raw ITv2 messages | NeoConnect | touches SessionMediator + MessageFactory (likely rebase conflict points) |
| feat(api): panel programming REST API | NeoConnect | new file ConfigApi.cs + 1 line in Program.cs |
| addon/, custom_components/, cards/, tests/, tools/ | NeoConnect | not in upstream at all, never conflicts |
| README.md replaced; upstream README moved to docs/NeoHub-README.md | NeoConnect | on rebase, keep ours |

## Separate tool: panel sweep / dig (not part of NeoConnect)

Branch `tool/panel-sweep` = `neoconnect` + one commit adding `SweepApi.cs` (read-only sweep of every
installer section and ITv2 request probing). Build from that branch only when you want to run a sweep;
normal NeoConnect builds come from `neoconnect`. Results live on HA under
`addon_configs/local_neohub_custom/sweep/` and are never committed. Longer term it can become an
external script that calls NeoConnect's `/api/config/{sid}/raw` and `/cmd` endpoints, so the add-on
needs nothing extra. After rebasing `neoconnect`, rebase the tool too:
`git rebase --onto neoconnect <old-neoconnect-sha> tool/panel-sweep`.

Keep it this way: new features in **new files**, upstream files touched as little as possible.

## Rebasing onto a newer upstream

```powershell
cd C:\Users\warren\source\neohub-custom
git fetch upstream
git switch neoconnect
git rebase upstream/master          # resolve conflicts, then: git rebase --continue
dotnet publish NeoHub\NeoHub\NeoHub.csproj -c Release -r linux-arm64 --self-contained false -o NeoHub\NeoHub\publish
git push --force-with-lease origin neoconnect
```

Likely conflict spots: `SessionMediator.cs` (traffic-log hooks), `MessageFactory.cs` (raw message
special-case), `Program.cs` (two `Map*Api` lines), and the three Sections/*.cs fixes if Brian fixes
them differently — if he has fixed them, drop our commit (`git rebase -i` → drop) rather than merge.

Asking Claude: "rebase NeoConnect onto upstream" — this file has everything needed.

## Build and deploy (current, manual)

1. `dotnet publish NeoHub\NeoHub\NeoHub.csproj -c Release -r linux-arm64 --self-contained false -o NeoHub\NeoHub\publish`
2. robocopy `NeoHub\NeoHub\publish` → `\\<ha>\addons\neohub_custom\app` (/MIR)
3. Copy `addon\neohub_custom\config.yaml` + `Dockerfile` to `\\<ha>\addons\neohub_custom\`, bump `version`
4. HA: Settings → Add-ons → Check for updates → update "NeoHub (Warren build)". Panel reconnects in ~3–5 min.
5. HA integration: copy `custom_components\neoconnect` → `\\<ha>\config\custom_components\`, and
   `cards\alarm-bypass-card.js` → `\\<ha>\config\www\`; restart HA / bump the card resource `?v=`.

Integration tests (fake add-on, no panel needed):
`python -m venv .venv; .venv\Scripts\pip install pytest-homeassistant-custom-component; .venv\Scripts\pytest`

## Never commit

Panel/installer/user/DLS codes, the panel session id, IPs, DLS account files, sweep results
(`/config/sweep/*` on HA), or anything from `addon_configs`. `.gitignore` covers the usual paths;
`tools/check-secrets.ps1` scans staged files before a push.

## Planned (NeoConnect roadmap)

- ~~Rename to NeoConnect; merge neohub_tools + Brian's integration, keeping entity IDs~~ (done, not yet installed).
- ~~Per-zone trouble sensors (low battery, supervision, tamper, fault)~~ (done). Still to do: "not reported in 24h" alert.
- Switch in the add-on to disable panel writes (needed before any public release).
- Add-on built from source in CI (GitHub Actions to ghcr) so it installs straight from this repo.
- Stop the periodic user-code reads that flood the event log.
