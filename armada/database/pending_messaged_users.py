from datetime import datetime, timezone

from armada.__init__ import pending_messaged_users_collection
from armada.database.users import add_user


_index_ready = False


async def _ensure_pending_messaged_users_index() -> None:
	global _index_ready
	if _index_ready:
		return

	await pending_messaged_users_collection.create_index("user_id", unique=True)
	_index_ready = True


async def add_pending_messaged_user(user_id: int) -> None:
	await _ensure_pending_messaged_users_index()
	now = datetime.now(timezone.utc)
	await pending_messaged_users_collection.update_one(
		{"user_id": int(user_id)},
		{
			"$setOnInsert": {
				"user_id": int(user_id),
				"first_pending_at": now,
			},
			"$set": {
				"last_pending_at": now,
			},
		},
		upsert=True,
	)


async def remove_pending_messaged_user(user_id: int) -> None:
	await _ensure_pending_messaged_users_index()
	await pending_messaged_users_collection.delete_one({"user_id": int(user_id)})


async def is_pending_messaged_user(user_id: int) -> bool:
	await _ensure_pending_messaged_users_index()
	doc = await pending_messaged_users_collection.find_one({"user_id": int(user_id)}, {"_id": 1})
	return bool(doc)


async def promote_pending_messaged_user(user_id: int) -> bool:
	await _ensure_pending_messaged_users_index()
	if not await is_pending_messaged_user(user_id):
		return False

	await add_user(int(user_id))
	await remove_pending_messaged_user(int(user_id))
	return True


async def get_total_pending_messaged_users() -> int:
	await _ensure_pending_messaged_users_index()
	return await pending_messaged_users_collection.count_documents({})
