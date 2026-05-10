from armada.__init__ import EMPERORS, logger, users_collection
from armada.database.users import add_user
from armada.utils.auth import is_active_user
from armada.utils.channel_reconcile import reconcile_active_user_channels
from armada.utils.force_sub import check_force_sub, clear_force_sub_prompt, send_force_sub_prompt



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

		user_doc = await users_collection.find_one({"user_id": int(user_id)}, {"_id": 1})
		user_exists = bool(user_doc)
		is_active = await is_active_user(user_id)

		if not user_exists:
			await add_user(user_id)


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
