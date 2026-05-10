from __future__ import annotations

import asyncio
import time
from collections import deque
from math import ceil

from armada.__init__ import EMPERORS, logger

_STATE_LOCK = asyncio.Lock()
_STATE: dict[int, dict[str, object]] = {}

_SPAM_WINDOW_SECONDS = 10
_SPAM_THRESHOLD = 3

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


def _normalize_command(command: str | None) -> str:
	text = str(command or "").strip().lower()
	if text.startswith("/"):
		text = text[1:]
	return text.split("@", 1)[0].strip()


def _format_cooldown_duration(seconds: int) -> str:
	value = max(0, int(seconds))
	if value < 60:
		return f"{value} seconds"

	minutes = ceil(value / 60)
	return f"{minutes} minute{'s' if minutes != 1 else ''}"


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
		}
		_STATE[int(user_id)] = state
	return state


async def check_command_cooldown(user_id: int, command: str | None = None, data: str | None = None) -> tuple[bool, int, bool]:
	"""Return (allowed, remaining_seconds, lifted)."""
	try:
		if int(user_id) in EMPERORS:
			return True, 0, False

		cmd = _normalize_command(command)
		if not cmd or cmd in _EXCLUDED_COMMANDS:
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
				return True, 0, False

			# Strike decay after 6h of normal behavior.
			if last_violation_at and now - last_violation_at >= _DECAY_STRIKE_SECONDS and strike_level > 0:
				strike_level -= 1
				state["strike_level"] = strike_level
				state["last_violation_at"] = now

			# Active cooldown.
			if blocked_until > now:
				remaining = max(1, int(ceil(blocked_until - now)))
				return False, remaining, False

			lifted = False
			if blocked_until and blocked_until <= now:
				state["blocked_until"] = 0.0
				lifted = True

			# Rolling timestamp window.
			timestamps.append(now)
			while timestamps and now - timestamps[0] > _SPAM_WINDOW_SECONDS:
				timestamps.popleft()

			if len(timestamps) >= _SPAM_THRESHOLD:
				strike_level = int(state.get("strike_level", 0) or 0) + 1
				duration = _strike_duration_seconds(strike_level)
				state["strike_level"] = strike_level
				state["blocked_until"] = now + duration
				state["last_violation_at"] = now
				timestamps.clear()
				logger.info(
					"[COOLDOWN] user=%s action=triggered strike=%s duration=%ss",
					int(user_id),
					strike_level,
					duration,
				)
				return False, duration, False

			return True, 0, lifted
	except Exception as exc:
		logger.exception("command cooldown check failed: %s", exc)
		return True, 0, False


def format_cooldown_message(remaining_seconds: int) -> str:
	duration = _format_cooldown_duration(remaining_seconds)
	return (
		"🧿 Slow down lil bro\n\n"
		"You overloaded the command lane 💀\n\n"
		f"Cooldown:\n{duration}\n\n"
		"Spam again and the timeout gets uglier 😭⚡"
	)


def format_cooldown_lifted_message() -> str:
	return (
		"⚡ Cooldown lifted\n\n"
		"You can use the bot again.\n\n"
		"Try not to fight the command buttons this time 😭"
	)
