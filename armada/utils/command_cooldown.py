from __future__ import annotations

import asyncio
import time
from collections import deque
from math import ceil

from pyrogram.enums import ParseMode

from armada.__init__ import EMPERORS, active_users_collection, logger
from armada.utils.ui_builder import build_cooldown_keyboard

_STATE_LOCK = asyncio.Lock()
_STATE: dict[int, dict[str, object]] = {}

_NOTICE_THROTTLE_SECONDS = 5
_SPAM_WINDOW_SECONDS = 10
_SPAM_THRESHOLD = 3
_ACTIVE_OPERATOR_SPAM_WINDOW_SECONDS = 10
_ACTIVE_OPERATOR_SPAM_THRESHOLD = 4

_STRIKE_DURATIONS = {
	1: 30,
	2: 120,
	3: 300,
	4: 1800,
}
_STRIKE_CAP_SECONDS = 3600

_DECAY_STRIKE_SECONDS = 6 * 3600
_RESET_STRIKE_SECONDS = 24 * 3600

_EXCLUDED_COMMANDS = {
	"broadcast",
	"stop",
}

_MAX_TIMESTAMP_HISTORY = 5


async def _is_active_operator(user_id: int) -> bool:
	try:
		doc = await active_users_collection.find_one(
			{"user_id": int(user_id), "channels.0": {"$exists": True}},
			{"_id": 1},
		)
		return bool(doc)
	except Exception:
		return False


def _normalize_command(command: str | None) -> str:
	text = str(command or "").strip().lower()
	if text.startswith("/"):
		text = text[1:]
	return text.split("@", 1)[0].strip()


def _format_cooldown_duration(seconds: int) -> str:
	value = max(0, int(seconds))
	if value < 60:
		return f"{value}s"

	minutes = ceil(value / 60)
	return f"{minutes}m"


def _strike_duration_seconds(strike_level: int) -> int:
	if strike_level <= 0:
		return 0
	return min(int(_STRIKE_DURATIONS.get(int(strike_level), _STRIKE_CAP_SECONDS)), _STRIKE_CAP_SECONDS)


def _ensure_state(user_id: int) -> dict[str, object]:
	state = _STATE.get(int(user_id))
	if state is None:
		state = {
			"recent_command_timestamps": deque(maxlen=_MAX_TIMESTAMP_HISTORY),
			"strike_level": 0,
			"blocked_until": 0.0,
			"last_violation_at": 0.0,
			"notice": None,
		}
		_STATE[int(user_id)] = state
	return state


async def _get_policy(user_id: int) -> tuple[int, int]:
	if int(user_id) in EMPERORS:
		return 0, 0
	if await _is_active_operator(int(user_id)):
		return _ACTIVE_OPERATOR_SPAM_WINDOW_SECONDS, _ACTIVE_OPERATOR_SPAM_THRESHOLD
	return _SPAM_WINDOW_SECONDS, _SPAM_THRESHOLD


async def get_current_cooldown_remaining(user_id: int) -> int:
	try:
		if int(user_id) in EMPERORS:
			return 0
		now = time.time()
		async with _STATE_LOCK:
			state = _ensure_state(int(user_id))
			blocked_until = float(state.get("blocked_until", 0.0) or 0.0)
			if blocked_until <= now:
				return 0
			return max(1, int(ceil(blocked_until - now)))
	except Exception:
		return 0


async def clear_cooldown_notice(user_id: int) -> None:
	async with _STATE_LOCK:
		state = _ensure_state(int(user_id))
		state["notice"] = None


async def _render_cooldown_notice(client, *, user_id: int, chat_id: int | None, text: str, force: bool = False, message=None) -> bool:
	now = time.time()
	keyboard = build_cooldown_keyboard()
	async with _STATE_LOCK:
		state = _ensure_state(int(user_id))
		notice = state.get("notice") or {}
		last_edit_at = float(notice.get("last_edit_at", 0.0) or 0.0)
		stored_chat_id = notice.get("chat_id")
		stored_message_id = notice.get("message_id")
		should_throttle = (not force) and last_edit_at and now - last_edit_at < _NOTICE_THROTTLE_SECONDS
		use_message = message is not None
		can_edit_stored = stored_chat_id is not None and stored_message_id is not None and int(stored_chat_id) == int(chat_id or stored_chat_id)

	if should_throttle:
		return False

	try:
		if use_message:
			edited = await message.edit_text(text, reply_markup=keyboard, parse_mode=ParseMode.MARKDOWN)
			async with _STATE_LOCK:
				state = _ensure_state(int(user_id))
				state["notice"] = {
					"chat_id": int(getattr(getattr(message, "chat", None), "id", chat_id or 0) or 0),
					"message_id": int(getattr(message, "id", 0) or 0),
					"last_edit_at": now,
				}
			return edited is not None

		if can_edit_stored:
			edited = await client.edit_message_text(
				int(stored_chat_id),
				int(stored_message_id),
				text,
				reply_markup=keyboard,
				parse_mode=ParseMode.MARKDOWN,
			)
			async with _STATE_LOCK:
				state = _ensure_state(int(user_id))
				state["notice"] = {
					"chat_id": int(stored_chat_id),
					"message_id": int(stored_message_id),
					"last_edit_at": now,
				}
			return edited is not None

		if chat_id is None:
			return False
		sent = await client.send_message(int(chat_id), text, reply_markup=keyboard, parse_mode=ParseMode.MARKDOWN)
		if sent:
			async with _STATE_LOCK:
				state = _ensure_state(int(user_id))
				state["notice"] = {
					"chat_id": int(chat_id),
					"message_id": int(getattr(sent, "id", 0) or 0),
					"last_edit_at": now,
				}
			return True
		return False
	except Exception:
		return False


def format_cooldown_message(remaining_seconds: int) -> str:
	duration = _format_cooldown_duration(remaining_seconds)
	return (
		"⚠️ COMMAND COOLDOWN ACTIVE\n\n"
		"**Spam detected.**\n"
		"You're temporarily rate limited.\n\n"
		f"⏳ Time Left: {duration}\n"
		"📈 Next violation escalates punishment.\n\n"
		"Try touching grass for a moment 💀"
	)


def format_cooldown_lifted_message() -> str:
	return (
		"⚡ Cooldown lifted\n\n"
		"You can use the bot again.\n\n"
		"Try not to fight the command buttons this time 😭"
	)


async def publish_cooldown_notice(client, update, user_id: int, remaining_seconds: int | None = None, *, force: bool = False) -> bool:
	chat = getattr(update, "chat", None)
	chat_id = getattr(chat, "id", None)
	if remaining_seconds is None:
		remaining_seconds = await get_current_cooldown_remaining(int(user_id))
	text = format_cooldown_message(int(remaining_seconds))
	return await _render_cooldown_notice(client, user_id=int(user_id), chat_id=int(chat_id) if chat_id is not None else None, text=text, force=force, message=None)


async def refresh_cooldown_notice(client, message, user_id: int) -> bool:
	remaining_seconds = await get_current_cooldown_remaining(int(user_id))
	if remaining_seconds <= 0:
		await clear_cooldown_notice(int(user_id))
		return False
	text = format_cooldown_message(int(remaining_seconds))
	return await _render_cooldown_notice(client, user_id=int(user_id), chat_id=int(getattr(getattr(message, "chat", None), "id", 0) or 0), text=text, force=True, message=message)


async def check_command_cooldown(user_id: int, command: str | None = None, data: str | None = None) -> tuple[bool, int, bool]:
	"""Return (allowed, remaining_seconds, lifted)."""
	try:
		if int(user_id) in EMPERORS:
			return True, 0, False

		cmd = _normalize_command(command)
		if not cmd or cmd in _EXCLUDED_COMMANDS:
			return True, 0, False

		window_seconds, threshold = await _get_policy(int(user_id))
		if threshold <= 0:
			return True, 0, False

		now = time.time()
		async with _STATE_LOCK:
			state = _ensure_state(int(user_id))
			timestamps: deque[float] = state["recent_command_timestamps"]  # type: ignore[assignment]
			strike_level = int(state.get("strike_level", 0) or 0)
			blocked_until = float(state.get("blocked_until", 0.0) or 0.0)
			last_violation_at = float(state.get("last_violation_at", 0.0) or 0.0)

			# Full reset after 24h of normal behavior.
			if last_violation_at and now - last_violation_at >= _RESET_STRIKE_SECONDS:
				state["recent_command_timestamps"] = deque(maxlen=_MAX_TIMESTAMP_HISTORY)
				state["strike_level"] = 0
				state["blocked_until"] = 0.0
				state["last_violation_at"] = 0.0
				state["last_decay_at"] = 0.0
				return True, 0, False

			# Strike decay after 6h of normal behavior without pushing back the 24h reset.
			last_decay_at = float(state.get("last_decay_at", 0.0) or last_violation_at)
			if last_violation_at and now - last_decay_at >= _DECAY_STRIKE_SECONDS and strike_level > 0:
				strike_level -= 1
				state["strike_level"] = strike_level
				state["last_decay_at"] = now

			# Active cooldown: suppress repeated escalation and repeated penalties.
			if blocked_until > now:
				remaining = max(1, int(ceil(blocked_until - now)))
				return False, remaining, False

			lifted = False
			if blocked_until and blocked_until <= now:
				state["blocked_until"] = 0.0
				lifted = True

			# Rolling timestamp window.
			timestamps.append(now)
			while timestamps and now - timestamps[0] > window_seconds:
				timestamps.popleft()

			if len(timestamps) >= threshold:
				strike_level = int(state.get("strike_level", 0) or 0) + 1
				duration = _strike_duration_seconds(strike_level)
				state["strike_level"] = strike_level
				state["blocked_until"] = now + duration
				state["last_violation_at"] = now
				state["last_decay_at"] = now
				timestamps.clear()
				logger.info(
					"[COOLDOWN] user=%s action=triggered strike=%s duration=%ss threshold=%s window=%ss",
					int(user_id),
					strike_level,
					duration,
					threshold,
					window_seconds,
				)
				return False, duration, False

			return True, 0, lifted
	except Exception as exc:
		logger.exception("command cooldown check failed: %s", exc)
		return True, 0, False
