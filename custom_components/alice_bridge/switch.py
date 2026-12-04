"""Переключатель: отдавать ли непонятые фразы LLM-агенту."""
from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_LLM_AGENT, CONF_LLM_ENABLED, DEFAULT_LLM_AGENT, DOMAIN


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([LlmSwitch(entry)])


class LlmSwitch(SwitchEntity):
    _attr_has_entity_name = True
    _attr_name = "LLM для непонятых фраз"
    _attr_icon = "mdi:robot-outline"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry) -> None:
        self.entry = entry
        self._attr_unique_id = f"{entry.entry_id}_llm"
        self.entity_id = "switch.alice_bridge_llm"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)}, name="Алиса → Assist", entry_type=DeviceEntryType.SERVICE
        )

    @property
    def is_on(self) -> bool:
        return bool(self.entry.options.get(CONF_LLM_ENABLED, True))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"agent": self.entry.options.get(CONF_LLM_AGENT, DEFAULT_LLM_AGENT)}

    async def async_turn_on(self, **kwargs: Any) -> None:
        self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        self._set(False)

    def _set(self, value: bool) -> None:
        self.hass.config_entries.async_update_entry(self.entry, options={**self.entry.options, CONF_LLM_ENABLED: value})
        self.async_write_ha_state()
