from armada.__init__ import EMPERORS, logger, users_collection
from armada.database.messaged_users import is_messaged_user, remove_messaged_user
from armada.database.users import add_user
from armada.utils.auth import is_active_user
from armada.utils.force_sub import check_force_sub, clear_force_sub_prompt, send_force_sub_prompt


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

		if user_exists and await is_messaged_user(user_id):
			await remove_messaged_user(user_id)

		if not user_exists:
			if await is_messaged_user(user_id):
				await remove_messaged_user(user_id)
			await add_user(user_id)

		if not is_active:
			return True

		if await check_force_sub(client, user_id):
			await clear_force_sub_prompt(user_id)
			return True

		logger.warning(
			"ACCESS BLOCKED: user=%s active=%s force_sub_required=True",
			user_id,
			is_active,
		)
		prompt_sent = await send_force_sub_prompt(client, update)
		if not prompt_sent:
			await send_force_sub_prompt(client, update)
		return False
	except Exception as exc:
		logger.warning("enforce_access failed: %s", exc)
		return False
