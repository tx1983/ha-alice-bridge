"""Настройка моста: секрет для URL генерируется сам, выбирается агент Assist."""
from __future__ import annotations

import secrets
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import CONF_AGENT, CONF_LLM_AGENT, CONF_LLM_ENABLED, CONF_SECRET, DEFAULT_AGENT, DEFAULT_LLM_AGENT, DOMAIN


def _schema() -> vol.Schema:
    return vol.Schema({
        vol.Required(CONF_AGENT, default=DEFAULT_AGENT): selector.EntitySelector(
            selector.EntitySelectorConfig(domain="conversation")
        ),
        vol.Optional(CONF_LLM_AGENT, default=DEFAULT_LLM_AGENT): selector.EntitySelector(
            selector.EntitySelectorConfig(domain="conversation")
        ),
        vol.Required(CONF_LLM_ENABLED, default=True): selector.BooleanSelector(),
    })


class AliceBridgeConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(
                title="Алиса → Assist",
                data={CONF_SECRET: secrets.token_urlsafe(24)},
                options=user_input,
            )
        return self.async_show_form(step_id="user", data_schema=_schema())

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return AliceBridgeOptionsFlow()


class AliceBridgeOptionsFlow(OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        return self.async_show_form(
            step_id="init", data_schema=self.add_suggested_values_to_schema(_schema(), self.config_entry.options)
        )
