from armada.__init__ import EMPERORS, active_users_collection
from armada.database.channels import get_channel
from armada.utils.force_sub import check_force_sub


_ACTIVE_INDEX_READY = False


async def _ensure_active_user_index() -> None:
	global _ACTIVE_INDEX_READY
	if _ACTIVE_INDEX_READY:
		return

	await active_users_collection.create_index("user_id", unique=True)
	_ACTIVE_INDEX_READY = True


async def is_emperor(user_id: int) -> bool:
	return int(user_id) in EMPERORS


async def require_emperor(user_id: int) -> bool:
	return await is_emperor(user_id)


async def is_active_user(user_id: int) -> bool:
	await _ensure_active_user_index()
	doc = await active_users_collection.find_one(
		{"user_id": int(user_id)},
		{"_id": 1},
	)
	return bool(doc)


async def verify_active_user(client, user_id: int) -> bool:
	is_active = await is_active_user(user_id)

	if not is_active:
		return False

	return await check_force_sub(client, user_id)


async def can_control_channel(user_id: int, channel_id: int) -> bool:
	try:
		channel_id_int = int(channel_id)
		user_id_int = int(user_id)
	except (TypeError, ValueError):
		return False

	channel_doc = await get_channel(channel_id_int)
	if not channel_doc:
		return False

	if user_id_int in EMPERORS:
		return True

	owner_id = channel_doc.get("owner_id")
	if owner_id is None:
		return False
	return int(owner_id) == user_id_int
