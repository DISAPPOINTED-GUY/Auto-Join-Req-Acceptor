from armada.__init__ import EMPERORS
from armada.database.active_users import is_active_user
from armada.utils.force_sub import check_force_sub


async def is_emperor(user_id: int) -> bool:
	return int(user_id) in EMPERORS


async def require_emperor(user_id: int) -> bool:
	return await is_emperor(user_id)


async def verify_active_user(client, user_id: int) -> bool:
	is_active = await is_active_user(user_id)

	if not is_active:
		return False

	return await check_force_sub(client, user_id)
