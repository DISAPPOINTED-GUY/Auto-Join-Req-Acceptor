from armada.__init__ import EMPERORS, logger, users_collection
from armada.database.users import add_user
from armada.utils.auth import is_active_user
from armada.utils.channel_reconcile import reconcile_active_user_channels
from armada.utils.force_sub import check_force_sub, clear_force_sub_prompt, send_force_sub_prompt, store_pending_force_sub_command
from armada.utils.command_cooldown import check_command_cooldown, clear_cooldown_notice, format_cooldown_lifted_message, publish_cooldown_notice


_SKIP_RECONCILE_COMMANDS = {"start", "help"}
_SKIP_RECONCILE_CALLBACK_PREFIXES = ("help:",)
_SKIP_RECONCILE_CALLBACKS = {"start_menu", "verify_force_sub"}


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

		# Apply cooldown only to command messages; keep callbacks/UI flows unthrottled.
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

		if command:
			try:
				allowed, remaining, lifted = await check_command_cooldown(int(user_id), command=command, data=data)
			except Exception:
				logger.exception("command cooldown check failed — failing open")
				allowed, remaining, lifted = True, 0, False

			if not allowed:
				try:
					await publish_cooldown_notice(client, update, int(user_id), remaining_seconds=int(remaining))
				except Exception:
					logger.exception("failed to notify user about cooldown")
				return False

			if lifted:
				try:
					await clear_cooldown_notice(int(user_id))
					await client.send_message(int(user_id), format_cooldown_lifted_message())
				except Exception:
					pass

		user_doc = await users_collection.find_one({"user_id": int(user_id)}, {"_id": 1})
		user_exists = bool(user_doc)
		is_active = await is_active_user(user_id)

		if not user_exists:
			await add_user(user_id)

		if not is_active:
			return True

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

		stored_command = command
		stored_text = str(getattr(update, "text", "") or "")

		if not stored_command and data:
			if data.startswith("dash:"):
				stored_command = "dashboard"
				stored_text = "/dashboard"
			elif data.startswith("stats:"):
				stored_command = "stats"
				stored_text = "/stats"
			elif data.startswith("help"):
				stored_command = "help"
				stored_text = "/help"
			else:
				# Match accept, acceptall, pause, resume buttons
				parts = data.split(":")
				action = parts[0]
				if action.startswith("nav_"):
					action = action[4:]
				if action in {"accept", "acceptall", "pause", "resume"}:
					stored_command = action
					stored_text = f"/{action}"

		if stored_command:
			try:
				message = getattr(update, "message", None)
				chat = getattr(message, "chat", None) if message else None
				await store_pending_force_sub_command(
					int(user_id),
					stored_command,
					stored_text,
					chat_id=getattr(chat, "id", None),
					message_id=getattr(message, "id", None),
				)
			except Exception:
				logger.warning("failed to store pending force-sub command for %s", user_id, exc_info=True)

		await send_force_sub_prompt(client, update)
		return False
	except Exception as exc:
		logger.warning("enforce_access failed: %s", exc)
		return False
