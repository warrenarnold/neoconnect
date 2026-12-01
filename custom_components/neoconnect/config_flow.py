"""Config flow for NeoConnect (based on Brian Humlicek's NeoHub HA integration, MIT)."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import callback
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType

from homeassistant.helpers.service_info.hassio import HassioServiceInfo

from .const import CONF_ACCESS_TOKEN, CONF_BYPASS_CODE, CONF_SSL, DEFAULT_HOST, DEFAULT_PORT, DEFAULT_SSL, DOMAIN
from .pyneohub import NeoHubClient, NeoHubConnectionError

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HOST, default=DEFAULT_HOST): str,
        vol.Required(CONF_PORT, default=DEFAULT_PORT): int,
        vol.Required(CONF_SSL, default=DEFAULT_SSL): bool,
        vol.Optional(CONF_ACCESS_TOKEN): str,
    }
)


class NeoConnectConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for NeoConnect."""

    VERSION = 1

    _hassio_discovery: dict[str, Any] | None = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            await self.async_set_unique_id(f"{user_input[CONF_HOST]}:{user_input[CONF_PORT]}")
            self._abort_if_unique_id_configured()
            if await self._test_connection(user_input):
                return self.async_create_entry(
                    title=f"NeoConnect ({user_input[CONF_HOST]})",
                    data=user_input,
                )
            errors["base"] = "cannot_connect"

        return self.async_show_form(
            step_id="user",
            data_schema=STEP_USER_DATA_SCHEMA,
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the add-on host/port (e.g. after renaming the add-on) without losing entities."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {**entry.data, **user_input}
            if await self._test_connection(data):
                return self.async_update_reload_and_abort(
                    entry,
                    unique_id=f"{data[CONF_HOST]}:{data[CONF_PORT]}",
                    title=f"NeoConnect ({data[CONF_HOST]})",
                    data=data,
                )
            errors["base"] = "cannot_connect"
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema({
                vol.Required(CONF_HOST, default=entry.data.get(CONF_HOST, DEFAULT_HOST)): str,
                vol.Required(CONF_PORT, default=entry.data.get(CONF_PORT, DEFAULT_PORT)): int,
            }),
            errors=errors,
        )
    async def async_step_hassio(
        self, discovery_info: HassioServiceInfo
    ) -> ConfigFlowResult:
        """Handle a discovery initiated by the Hass.io supervisor."""
        if self._async_current_entries():
            return self.async_abort(reason="already_configured")

        config = discovery_info.config
        self._hassio_discovery = {
            CONF_HOST: config.get("host", "localhost"),
            CONF_PORT: config.get("port", DEFAULT_PORT),
            CONF_SSL: config.get("ssl", DEFAULT_SSL),
            CONF_ACCESS_TOKEN: config.get("access_token"),
        }
        return await self.async_step_hassio_confirm()

    async def async_step_hassio_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm a Hass.io discovery."""
        assert self._hassio_discovery is not None
        errors: dict[str, str] = {}

        if user_input is not None:
            if await self._test_connection(self._hassio_discovery):
                return self.async_create_entry(
                    title=f"NeoConnect ({self._hassio_discovery[CONF_HOST]})",
                    data=self._hassio_discovery,
                )
            errors["base"] = "cannot_connect"

        return self.async_show_form(
            step_id="hassio_confirm",
            description_placeholders={
                "host": self._hassio_discovery[CONF_HOST],
                "port": str(self._hassio_discovery[CONF_PORT]),
            },
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return NeoConnectOptionsFlow()

    async def _test_connection(self, data: dict[str, Any]) -> bool:
        """Test whether we can connect to the NeoHub WebSocket."""
        client = NeoHubClient(
            host=data[CONF_HOST],
            port=data[CONF_PORT],
            ssl=data.get(CONF_SSL, DEFAULT_SSL),
            access_token=data.get(CONF_ACCESS_TOKEN),
        )
        try:
            await client.connect()
            await client.disconnect()
            return True
        except NeoHubConnectionError:
            _LOGGER.debug("Connection test failed", exc_info=True)
            return False


class NeoConnectOptionsFlow(OptionsFlow):
    """Optional default access code for zone bypass (otherwise pass one per call)."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)
        current = self.config_entry.options.get(CONF_BYPASS_CODE, "")
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema({
                vol.Optional(CONF_BYPASS_CODE, default=current): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)),
            }),
        )
