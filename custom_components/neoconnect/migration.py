"""Move entities from the integrations NeoConnect replaces (neohub, neohub_tools).

Entity IDs, names, areas and history are kept: the registry entry is re-pointed to NeoConnect
with the same unique_id, so NeoConnect's entities pick it up instead of creating new ones.

Unique IDs (unchanged from the old integrations):
  alarm panel   {session_id}_partition_{n}       (neohub)
  zone sensor   {session_id}_zone_{n}            (neohub)
  bypass switch {session_id}_zone_{n}_bypass     (neohub_tools)
"""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN, LEGACY_DOMAINS

_LOGGER = logging.getLogger(__name__)


def async_migrate_legacy_entities(hass: HomeAssistant, entry: ConfigEntry) -> tuple[int, list[str]]:
    """Return (moved count, legacy integrations still loaded)."""
    ent_reg = er.async_get(hass)
    still_loaded: list[str] = []
    moved = 0

    for legacy in LEGACY_DOMAINS:
        loaded_ids = {
            e.entry_id for e in hass.config_entries.async_entries(legacy) if e.state is ConfigEntryState.LOADED
        }
        if loaded_ids:
            still_loaded.append(legacy)
        for reg in list(ent_reg.entities.values()):
            if reg.platform != legacy or reg.config_entry_id in loaded_ids:
                continue
            if ent_reg.async_get_entity_id(reg.domain, DOMAIN, reg.unique_id):
                continue  # NeoConnect already has this one
            state = hass.states.get(reg.entity_id)
            if state is not None and state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                hass.states.async_remove(reg.entity_id)
            try:
                ent_reg.async_update_entity_platform(
                    reg.entity_id,
                    DOMAIN,
                    new_config_entry_id=entry.entry_id,
                )
                # Disabling the old entry (needed before migrating) marks its entities disabled_by=config_entry;
                # they belong to an enabled entry now, so turn them back on.
                if reg.disabled_by is er.RegistryEntryDisabler.CONFIG_ENTRY:
                    ent_reg.async_update_entity(reg.entity_id, disabled_by=None)
                moved += 1
            except ValueError as err:
                _LOGGER.warning("Could not move %s to NeoConnect: %s", reg.entity_id, err)

    if moved:
        _LOGGER.info("Moved %d entities from %s to NeoConnect", moved, "/".join(LEGACY_DOMAINS))
    return moved, still_loaded
