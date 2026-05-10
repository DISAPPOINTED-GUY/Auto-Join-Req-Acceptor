from armada.__init__ import EMPERORS, logger, users_collection
from armada.database.users import add_user
from armada.utils.auth import is_active_user
from armada.utils.channel_reconcile import reconcile_active_user_channels
from armada.utils.force_sub import check_force_sub, clear_force_sub_prompt, send_force_sub_prompt
from datetime import datetime, timedelta, timezone


_SKIP_RECONCILE_COMMANDS = {"start", "help"}
_SKIP_RECONCILE_CALLBACK_PREFIXES = ("help:",)
_SKIP_RECONCILE_CALLBACKS = {"start_menu", "verify_force_sub"}

_SPAM_WINDOW_SECONDS = 10
_SPAM_TRIGGER_COUNT = 3
_STRIKE_DECAY_HOURS = 6
_STRIKE_RESET_HOURS = 24


def _utc_now() -> datetime:
	return datetime.now(timezone.utc)


def _command_name(update) -> str:
	try:
		command_list = getattr(update, "command", None) or []
		if command_list:
			return str(command_list[0]).lower()
	except Exception:
		pass
	return ""


def _format_cooldown_text(seconds: int) -> str:
	remaining = max(0, int(seconds))
	if remaining < 60:
		return f"{remaining} seconds"
	mins = remaining // 60
	if remaining % 60 == 0:
		return f"{mins} minute{'s' if mins != 1 else ''}"
	return f"{mins}m {remaining % 60}s"


def _strike_duration_seconds(strike_level: int) -> int:
	level = max(1, int(strike_level))
	if level == 1:
		return 30
	if level == 2:
		return 120
	if level == 3:
		return 300
	if level == 4:
		return 1800
	return 3600


async def _send_cooldown_block_message(update, seconds_remaining: int) -> None:
	text = (
		"🧿 Slow down lil bro\n\n"
		"You overloaded the command lane 💀\n\n"
		f"Cooldown:\n{_format_cooldown_text(seconds_remaining)}\n\n"
		"Spam again and the timeout gets uglier 😭⚡"
	)
	try:
		message = getattr(update, "message", None) or update
		await message.reply(text)
	except Exception:
		try:
			await update.answer("Cooldown active. Try again later.", show_alert=True)
		except Exception:
			pass


async def _send_cooldown_lifted_message(update) -> None:
	text = (
		"⚡ Cooldown lifted\n\n"
		"You can use the bot again.\n\n"
		"Try not to fight the command buttons this time 😭"
	)
	try:
		message = getattr(update, "message", None) or update
		await message.reply(text)
	except Exception:
		pass


async def _enforce_command_cooldown(update, user_id: int) -> bool:
	"""Return False when command should be blocked by temporary anti-spam cooldown."""
	command = _command_name(update)
	if not command:
		return True

	now = _utc_now()
	user_doc = await users_collection.find_one(
		{"user_id": int(user_id)},
		{"_id": 0, "anti_spam": 1},
	)
	anti_spam = (user_doc or {}).get("anti_spam") or {}

	# Pull current state with sane defaults.
	recent_ts = anti_spam.get("recent_command_ts") or []
	strike_level = int(anti_spam.get("strike_level", 0) or 0)
	blocked_until = anti_spam.get("blocked_until")
	last_violation_at = anti_spam.get("last_violation_at")

	# Decay / forgiveness.
	if isinstance(last_violation_at, datetime):
		delta = now - last_violation_at
		if delta >= timedelta(hours=_STRIKE_RESET_HOURS):
			strike_level = 0
		elif delta >= timedelta(hours=_STRIKE_DECAY_HOURS):
			strike_level = max(0, strike_level - 1)

	# If cooldown expired, clear block and send one lifted message on next command.
	if isinstance(blocked_until, datetime) and now >= blocked_until:
		blocked_until = None
		try:
			await users_collection.update_one(
				{"user_id": int(user_id)},
				{
					"$set": {
						"anti_spam.blocked_until": None,
						"anti_spam.strike_level": int(strike_level),
					},
				},
				upsert=False,
			)
		except Exception:
			pass
		await _send_cooldown_lifted_message(update)

	# Still blocked.
	if isinstance(blocked_until, datetime) and now < blocked_until:
		remaining = int((blocked_until - now).total_seconds())
		await _send_cooldown_block_message(update, remaining)
		return False

	# Rolling 10-second command window, keeping only small recent state.
	now_ts = int(now.timestamp())
	window_start = now_ts - _SPAM_WINDOW_SECONDS
	window = []
	for value in recent_ts:
		try:
			ivalue = int(value)
		except (TypeError, ValueError):
			continue
		if ivalue >= window_start:
			window.append(ivalue)
	window.append(now_ts)

	# Violation: 3+ commands in rolling 10-second window.
	if len(window) >= _SPAM_TRIGGER_COUNT:
		strike_level = int(strike_level) + 1
		duration = _strike_duration_seconds(strike_level)
		blocked_until = now + timedelta(seconds=duration)
		await users_collection.update_one(
			{"user_id": int(user_id)},
			{
				"$set": {
					"anti_spam.recent_command_ts": [],
					"anti_spam.strike_level": int(strike_level),
					"anti_spam.blocked_until": blocked_until,
					"anti_spam.last_violation_at": now,
				},
			},
			upsert=False,
		)
		logger.info(
			"[ANTISPAM] user=%s action=cooldown_trigger strike=%s duration=%ss window_count=%s",
			user_id,
			strike_level,
			duration,
			len(window),
		)
		await _send_cooldown_block_message(update, duration)
		return False

	# Normal path: persist compact rolling window and any decayed strike level.
	await users_collection.update_one(
		{"user_id": int(user_id)},
		{
			"$set": {
				"anti_spam.recent_command_ts": window[-5:],
				"anti_spam.strike_level": int(strike_level),
				"anti_spam.blocked_until": None,
				"anti_spam.last_violation_at": last_violation_at,
			},
		},
		upsert=False,
	)
	return True


def _extract_user_id(update) -> int | None:
	user = getattr(update, "from_user", None)
	if not user:
		return None

	try:
		return int(user.id)
	except (TypeError, ValueError):
		return None


async def enforce_access(client, update) -> bool:
	try:
		user_id = _extract_user_id(update)
		if user_id is None:
			return False

		if user_id in EMPERORS:
			return True

		user_doc = await users_collection.find_one({"user_id": int(user_id)}, {"_id": 1})
		user_exists = bool(user_doc)
		is_active = await is_active_user(user_id)

		if not user_exists:
			await add_user(user_id)

		# Lightweight anti-spam guard for command flooding (emperor-exempt).
		if not await _enforce_command_cooldown(update, user_id):
			return False

		if not is_active:
			return True

		command = ""
		data = ""
		try:
			command_list = getattr(update, "command", None) or []
			if command_list:
				command = str(command_list[0]).lower()
		except Exception:
			command = ""
		try:
			data = str(getattr(update, "data", "") or "")
		except Exception:
			data = ""

		should_reconcile = True
		if command in _SKIP_RECONCILE_COMMANDS:
			should_reconcile = False
		if data and (data.startswith(_SKIP_RECONCILE_CALLBACK_PREFIXES) or data in _SKIP_RECONCILE_CALLBACKS):
			should_reconcile = False

		if should_reconcile:
			await reconcile_active_user_channels(client, user_id)
			if not await is_active_user(user_id):
				return True

		if await check_force_sub(client, user_id):
			await clear_force_sub_prompt(user_id)
			return True

		await send_force_sub_prompt(client, update)
		return False
	except Exception as exc:
		logger.warning("enforce_access failed: %s", exc)
		return False
