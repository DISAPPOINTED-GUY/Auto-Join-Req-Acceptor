from armada.__init__ import EMPERORS, logger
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