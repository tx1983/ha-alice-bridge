"""Мост из навыка Алисы (Яндекс Диалоги) в Assist.

Навык шлёт webhook на /api/alice_bridge/<секрет>. Фраза сначала идёт в локальный Assist;
если он её не понял и включён переключатель LLM — в LLM-агента. Не успели за ~3 с —
Алиса говорит «думаю», а ответ забирается фразой «ну что».
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import hmac
import logging
import re
import time
from typing import Any

from aiohttp import web

from homeassistant.components import persistent_notification
from homeassistant.components.http import HomeAssistantView
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.http import KEY_HASS
from homeassistant.helpers.network import NoURLAvailableError, get_url
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_AGENT,
    CONF_LLM_AGENT,
    CONF_LLM_ENABLED,
    CONF_SECRET,
    CONF_SKILL_ID,
    CONF_USER_ID,
    DEFAULT_AGENT,
    DEFAULT_LLM_AGENT,
    DOMAIN,
    PENDING_TTL,
    TIMEOUT,
)
from .textprep import is_followup, is_stop, prepare

_LOGGER = logging.getLogger(__name__)
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = [Platform.SWITCH]
MAX_TEXT = 1000


@dataclass
class Pending:
    task: asyncio.Task
    started: float


def webhook_url(hass: HomeAssistant, entry: ConfigEntry) -> str:
    try:
        base = get_url(hass, allow_internal=False, prefer_external=True)
    except NoURLAvailableError:
        base = "https://<внешний-адрес-HA>"
    return f"{base}/api/{DOMAIN}/{entry.data[CONF_SECRET]}"


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    hass.http.register_view(AliceView())
    hass.data[DOMAIN] = {"sessions": {}, "pending": {}}
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if not entry.data.get(CONF_SKILL_ID):
        persistent_notification.async_create(
            hass,
            f"Webhook для навыка в Яндекс Диалогах:\n\n`{webhook_url(hass, entry)}`\n\n"
            "Первый запрос привяжет навык, запросы от других навыков будут отклоняться.",
            title="Алиса → Assist",
            notification_id=f"{DOMAIN}_setup",
        )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


def _plain(text: str) -> str:
    """Ответы LLM приходят в markdown — Алисе нужен простой текст."""
    text = re.sub(r"`{1,3}[^`]*`{1,3}", "", text)
    text = re.sub(r"\*\*|__|\*|^#+\s*", "", text, flags=re.M)
    text = re.sub(r"^\s*[-•]\s+", "", text, flags=re.M)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    return re.sub(r"\n{2,}", "\n", text).strip()


def _reply(text: str, end: bool, version: str = "1.0") -> web.Response:
    text = _plain(text or "Готово.")
    if len(text) > MAX_TEXT:
        text = text[: MAX_TEXT - 1] + "…"
    return web.json_response({"version": version, "response": {"text": text, "end_session": end}})


def _speech(resp: dict[str, Any]) -> str:
    return (((resp.get("response") or {}).get("speech") or {}).get("plain") or {}).get("speech") or "Готово."


def _no_match(resp: dict[str, Any]) -> bool:
    # no_intent_match, no_valid_targets и т.п.: локальный Assist не справился
    return (resp.get("response") or {}).get("response_type") == "error"


class AliceView(HomeAssistantView):
    url = f"/api/{DOMAIN}/{{secret}}"
    name = f"api:{DOMAIN}"
    requires_auth = False

    async def post(self, request: web.Request, secret: str) -> web.Response:
        hass: HomeAssistant = request.app[KEY_HASS]
        entries = hass.config_entries.async_loaded_entries(DOMAIN)
        entry = next((e for e in entries if hmac.compare_digest(e.data[CONF_SECRET], secret)), None)
        if entry is None:
            return web.Response(status=404)
        try:
            body: dict[str, Any] = await request.json()
        except ValueError:
            return web.Response(status=400)

        deadline = time.monotonic() + TIMEOUT
        version = body.get("version", "1.0")
        req = body.get("request") or {}
        session = body.get("session") or {}
        original = (req.get("original_utterance") or "").strip()
        if original.lower() == "ping":
            return _reply("pong", True, version)

        skill_id = session.get("skill_id") or ""
        user_id = ((session.get("user") or {}).get("user_id")) or ((session.get("application") or {}).get("application_id")) or ""
        if not self._authorize(hass, entry, skill_id, user_id):
            _LOGGER.warning("Отклонён запрос от чужого навыка: %s", skill_id)
            return _reply("Этот навык работает только для владельца дома.", True, version)

        command = (req.get("command") or "").strip() or original
        one_shot = bool(session.get("new")) and bool(command)

        if not command:
            return _reply("Слушаю. Что сделать?", False, version)
        if is_stop(command):
            return _reply("Хорошо.", True, version)

        pending: dict[str, Pending] = hass.data[DOMAIN]["pending"]
        if is_followup(command):
            return await self._followup(pending, user_id, deadline, version)

        text = prepare(command)
        if not text:
            return _reply("Слушаю. Что сделать?", False, version)

        sid = session.get("session_id") or ""
        local = entry.options.get(CONF_AGENT, DEFAULT_AGENT)
        task = self._converse(hass, sid, local, text)
        done, _ = await asyncio.wait({task}, timeout=max(0.1, deadline - time.monotonic()))
        if not done:
            return _reply("Делаю.", one_shot, version)
        try:
            resp = task.result()
        except Exception as err:  # noqa: BLE001 — Алисе нужен ответ в любом случае
            _LOGGER.exception("Ошибка Assist для «%s»", text)
            return _reply(f"Не получилось: {err}", one_shot, version)

        llm = entry.options.get(CONF_LLM_AGENT, DEFAULT_LLM_AGENT)
        if not (_no_match(resp) and entry.options.get(CONF_LLM_ENABLED, True) and llm and hass.states.get(llm)):
            return _reply(_speech(resp), one_shot, version)

        # локальный Assist не понял — спрашиваем LLM
        task = self._converse(hass, sid, llm, command)
        done, _ = await asyncio.wait({task}, timeout=max(0.1, deadline - time.monotonic()))
        if done:
            return self._from_task(task, one_shot, version)
        self._gc(pending)
        pending[user_id] = Pending(task, time.monotonic())
        # сессию не закрываем, чтобы можно было сразу сказать «ну что»
        return _reply("Думаю. Скажите «ну что» через пару секунд.", False, version)

    def _converse(self, hass: HomeAssistant, sid: str, agent: str, text: str) -> asyncio.Task:
        sessions: dict[str, str] = hass.data[DOMAIN]["sessions"]
        key = f"{sid}|{agent}"
        data: dict[str, Any] = {"text": text, "language": "ru", "agent_id": agent}
        if key in sessions:
            data["conversation_id"] = sessions[key]

        async def run() -> dict[str, Any]:
            resp = await hass.services.async_call(
                "conversation", "process", data, blocking=True, return_response=True
            ) or {}
            if conv_id := resp.get("conversation_id"):
                if len(sessions) > 200:
                    sessions.clear()
                sessions[key] = conv_id
            return resp

        return hass.async_create_task(run(), f"{DOMAIN} {agent}")

    def _from_task(self, task: asyncio.Task, end: bool, version: str) -> web.Response:
        try:
            return _reply(_speech(task.result()), end, version)
        except Exception as err:  # noqa: BLE001
            _LOGGER.exception("Ошибка LLM-агента")
            return _reply(f"Не получилось: {err}", end, version)

    async def _followup(self, pending: dict[str, Pending], user_id: str, deadline: float, version: str) -> web.Response:
        p = pending.get(user_id)
        if p is None or time.monotonic() - p.started > PENDING_TTL:
            pending.pop(user_id, None)
            return _reply("Мне нечего ответить, я ничего не обдумывал.", True, version)
        done, _ = await asyncio.wait({p.task}, timeout=max(0.1, deadline - time.monotonic()))
        if not done:
            return _reply("Ещё думаю. Спросите ещё раз через пару секунд.", False, version)
        pending.pop(user_id, None)
        return self._from_task(p.task, True, version)

    @staticmethod
    def _gc(pending: dict[str, Pending]) -> None:
        now = time.monotonic()
        for k in [k for k, p in pending.items() if now - p.started > PENDING_TTL]:
            pending.pop(k, None)

    def _authorize(self, hass: HomeAssistant, entry: ConfigEntry, skill_id: str, user_id: str) -> bool:
        # приватный навык и так доступен только владельцу; привязываемся к skill_id
        known_skill = entry.data.get(CONF_SKILL_ID)
        if known_skill:
            return hmac.compare_digest(known_skill, skill_id)
        if not skill_id:
            return False
        hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_SKILL_ID: skill_id, CONF_USER_ID: user_id})
        persistent_notification.async_dismiss(hass, f"{DOMAIN}_setup")
        persistent_notification.async_create(
            hass, "Навык Алисы привязан. Запросы от других навыков будут отклоняться.",
            title="Алиса → Assist", notification_id=f"{DOMAIN}_bound",
        )
        return True
