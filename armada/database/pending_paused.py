import time

from armada.__init__ import pending_paused_collection,logger


_index_ready = False


async def _ensure_indexes() -> None:
	global _index_ready
	if _index_ready:
		return

	await pending_paused_collection.create_index("channel_id", unique=True)
	_index_ready = True


async def add_pending_user(channel_id: int, user_id: int):
	await _ensure_indexes()
	logger.info(f"[PAUSE_QUEUE] user={user_id} channel={channel_id} action=store")
	await pending_paused_collection.update_one(
		{"channel_id": int(channel_id)},
		{
			"$addToSet": {"user_ids": int(user_id)},
			"$set": {"updated_at": time.time()},
		},
		upsert=True,
	)


async def get_pending_users(channel_id: int) -> list[int]:
	await _ensure_indexes()
	doc = await pending_paused_collection.find_one(
		{"channel_id": int(channel_id)},
		{"_id": 0, "user_ids": 1},
	)
	if not doc:
		return []
	return [int(user_id) for user_id in (doc.get("user_ids") or [])]


async def remove_pending_user(channel_id: int, user_id: int):
	await _ensure_indexes()
	await pending_paused_collection.update_one(
		{"channel_id": int(channel_id)},
		{"$pull": {"user_ids": int(user_id)}},
	)
	doc = await pending_paused_collection.find_one(
		{"channel_id": int(channel_id)},
		{"_id": 0, "user_ids": 1},
	)
	if not doc or not doc.get("user_ids"):
		await pending_paused_collection.delete_one({"channel_id": int(channel_id)})


async def clear_channel(channel_id: int):
	await _ensure_indexes()
	await pending_paused_collection.delete_one({"channel_id": int(channel_id)})
