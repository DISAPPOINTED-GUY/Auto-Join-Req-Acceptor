from datetime import datetime, timezone

from armada.__init__ import messaged_users_collection


_index_ready = False


async def _ensure_messaged_users_index() -> None:
	global _index_ready
	if _index_ready:
		return

	await messaged_users_collection.create_index("user_id", unique=True)
	_index_ready = True


async def add_messaged_user(user_id: int) -> None:
	await _ensure_messaged_users_index()
	now = datetime.now(timezone.utc)
	await messaged_users_collection.update_one(
		{"user_id": int(user_id)},
		{
			"$setOnInsert": {
				"user_id": int(user_id),
				"first_messaged_at": now,
			},
			"$set": {
				"last_messaged_at": now,
			},
		},
		upsert=True,
	)


async def remove_messaged_user(user_id: int) -> None:
	await _ensure_messaged_users_index()
	await messaged_users_collection.delete_one({"user_id": int(user_id)})


async def is_messaged_user(user_id: int) -> bool:
	await _ensure_messaged_users_index()
	doc = await messaged_users_collection.find_one({"user_id": int(user_id)}, {"_id": 1})
	return bool(doc)


async def get_total_messaged_users() -> int:
	await _ensure_messaged_users_index()
	return await messaged_users_collection.count_documents({})