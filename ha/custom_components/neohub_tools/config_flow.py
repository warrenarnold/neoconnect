"""Config flow for NeoHub Tools."""
from __future__ import annotations

from typing import Any

import aiohttp
import voluptuous as vol

from homeassistant import config_entries
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType

from .const import CONF_CODE, DEFAULT_HOST, DEFAULT_PORT, DOMAIN

CODE_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


class NeoHubToolsConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        if user_input is not None:
            await self.async_set_unique_id(f"{user_input[CONF_HOST]}:{user_input[CONF_PORT]}")
            self._abort_if_unique_id_configured()
            try:
                session = async_get_clientsession(self.hass)
                url = f"ws://{user_input[CONF_HOST]}:{user_input[CONF_PORT]}/api/ws"
                async with session.ws_connect(url, timeout=aiohttp.ClientWSTimeout(ws_close=5)):
                    pass
            except Exception:  # noqa: BLE001
                errors["base"] = "cannot_connect"
            else:
                return self.async_create_entry(title="NeoHub Tools", data=user_input)

        schema = vol.Schema({
            vol.Required(CONF_HOST, default=DEFAULT_HOST): str,
            vol.Required(CONF_PORT, default=DEFAULT_PORT): int,
            vol.Optional(CONF_CODE, default=""): CODE_SELECTOR,
        })
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return NeoHubToolsOptionsFlow()


class NeoHubToolsOptionsFlow(config_entries.OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None):
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema({vol.Optional(CONF_CODE, default=""): CODE_SELECTOR}),
        )
