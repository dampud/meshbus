"""Setup from discovery or by address, and adding meters."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_TOKEN
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .api import AuthError, Client, MeshBusError, RejectedError
from .const import DOMAIN

PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


class MeshBusConfigFlow(ConfigFlow, domain=DOMAIN):
    """Pair with a device."""

    VERSION = 1

    def __init__(self) -> None:
        """Start without an address."""
        self._host = ""

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> MeshBusOptionsFlow:
        """Offer adding and removing meters."""
        return MeshBusOptionsFlow()

    def _client(self) -> Client:
        return Client(async_get_clientsession(self.hass), self._host)

    async def async_step_zeroconf(self, discovery_info: ZeroconfServiceInfo) -> ConfigFlowResult:
        """Handle a device found on the network."""
        self._host = discovery_info.host
        try:
            info = await self._client().info()
        except MeshBusError:
            return self.async_abort(reason="cannot_connect")
        await self.async_set_unique_id(info["serial"])
        self._abort_if_unique_id_configured(updates={CONF_HOST: self._host})
        self.context["title_placeholders"] = {"name": f"MeshBus {info['serial']}"}
        return await self.async_step_pair()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for an address."""
        errors = {}
        if user_input is not None:
            self._host = user_input[CONF_HOST].strip().removeprefix("http://").rstrip("/")
            try:
                info = await self._client().info()
            except MeshBusError:
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(info["serial"], raise_on_progress=False)
                self._abort_if_unique_id_configured(updates={CONF_HOST: self._host})
                return await self.async_step_pair()
        return self.async_show_form(
            step_id="user", data_schema=vol.Schema({vol.Required(CONF_HOST): str}), errors=errors
        )

    async def _pair(self, password: str) -> tuple[str, dict[str, str]]:
        try:
            return await self._client().pair(password), {}
        except AuthError:
            return "", {"base": "invalid_auth"}
        except RejectedError:
            return "", {"base": "too_many_attempts"}
        except MeshBusError:
            return "", {"base": "cannot_connect"}

    async def async_step_pair(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the password on the label."""
        errors: dict[str, str] = {}
        if user_input is not None:
            token, errors = await self._pair(user_input[CONF_PASSWORD])
            if token:
                return self.async_create_entry(
                    title=f"MeshBus {self.unique_id}", data={CONF_HOST: self._host, CONF_TOKEN: token}
                )
        return self.async_show_form(
            step_id="pair", data_schema=vol.Schema({vol.Required(CONF_PASSWORD): PASSWORD}), errors=errors,
            description_placeholders={"serial": str(self.unique_id)},
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Pair again after the token was lost."""
        self._host = entry_data[CONF_HOST]
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the password again."""
        errors: dict[str, str] = {}
        if user_input is not None:
            token, errors = await self._pair(user_input[CONF_PASSWORD])
            if token:
                return self.async_update_reload_and_abort(self._get_reauth_entry(), data_updates={CONF_TOKEN: token})
        return self.async_show_form(
            step_id="reauth_confirm", data_schema=vol.Schema({vol.Required(CONF_PASSWORD): PASSWORD}), errors=errors
        )


class MeshBusOptionsFlow(OptionsFlow):
    """Add and remove meters on the device."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose what to do."""
        return self.async_show_menu(step_id="init", menu_options=["add_meter", "remove_meter"])

    async def _done(self) -> ConfigFlowResult:
        await self.config_entry.runtime_data.async_request_refresh()
        return self.async_create_entry(data=dict(self.config_entry.options))

    async def async_step_add_meter(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Pick a meter in range or type its number."""
        client = self.config_entry.runtime_data.client
        errors = {}
        if user_input is not None:
            try:
                await client.add_meter(user_input)
            except RejectedError as error:
                known = {"err_id", "err_key", "err_name", "err_name_used"}
                errors["base"] = str(error) if str(error) in known else "unknown"
            except MeshBusError:
                errors["base"] = "cannot_connect"
            else:
                return await self._done()
        try:
            heard = [m for m in await client.heard() if not m["added"]]
        except MeshBusError:
            return self.async_abort(reason="cannot_connect")
        options = [
            SelectOptionDict(value=m["id"], label=f"{m['id']} · {m['media']} · {m['manufacturer']} · {m['rssi']} dBm")
            for m in heard
        ]
        schema = vol.Schema({
            vol.Required("id"): SelectSelector(
                SelectSelectorConfig(options=options, custom_value=True, mode=SelectSelectorMode.DROPDOWN)
            ),
            vol.Required("name"): str,
            vol.Optional("key"): PASSWORD,
        })
        return self.async_show_form(
            step_id="add_meter", data_schema=self.add_suggested_values_to_schema(schema, user_input), errors=errors
        )

    async def async_step_remove_meter(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Remove a meter from the device."""
        coordinator = self.config_entry.runtime_data
        errors = {}
        if user_input is not None:
            try:
                await coordinator.client.remove_meter(user_input["id"])
            except MeshBusError:
                errors["base"] = "cannot_connect"
            else:
                return await self._done()
        meters = coordinator.data["meters"]
        if not meters:
            return self.async_abort(reason="no_meters")
        options = [SelectOptionDict(value=m["id"], label=f"{m['name']} ({m['id']})") for m in meters]
        return self.async_show_form(
            step_id="remove_meter", errors=errors,
            data_schema=vol.Schema({vol.Required("id"): SelectSelector(SelectSelectorConfig(options=options))}),
        )
