from armada.__init__ import active_users_collection


_index_ready = False


async def _ensure_indexes() -> None:
	global _index_ready
	if _index_ready:
		return

	await active_users_collection.create_index("user_id", unique=True)
	_index_ready = True


async def _ensure_user_doc(user_id: int) -> None:
	await _ensure_indexes()
	await active_users_collection.update_one(
		{"user_id": int(user_id)},
		{"$setOnInsert": {"user_id": int(user_id), "channels": []}},
		upsert=True,
	)


async def get_user_channels(user_id: int):
	await _ensure_user_doc(user_id)
	doc = await active_users_collection.find_one(
		{"user_id": int(user_id)},
		{"_id": 0, "channels": 1},
	)
	if not doc:
		return []
	return doc.get("channels", [])