import time

from armada.__init__ import pending_paused_collection, logger


_index_ready = False


async def _ensure_indexes() -> None:
	global _index_ready
	if _index_ready:
		return

	await pending_paused_collection.create_index("channel_id", unique=True)
	_index_ready = True


async def add_pending_user(channel_id: int, user_id: int):
	"""Add a user to pending queue with creation timestamp."""
	await _ensure_indexes()
	logger.info(f"[PAUSE_QUEUE] user={user_id} channel={channel_id} action=store")
	now = time.time()
	await pending_paused_collection.update_one(
		{"channel_id": int(channel_id)},
		{
			"$addToSet": {"user_ids": int(user_id)},
			"$set": {
				"updated_at": now,
				"channel_notifications": True,  # default enabled
			},
			"$setOnInsert": {
				"channel_id": int(channel_id),
			},
		},
		upsert=True,
	)
	# Also store per-user metadata (created_at for tracking)
	await pending_paused_collection.update_one(
		{"channel_id": int(channel_id), f"users.{user_id}": {"$exists": False}},
		{
			"$set": {
				f"users.{user_id}": {
					"user_id": int(user_id),
					"created_at": now,
				}
			}
		},
		upsert=False,
	)

async def update_last_ping_time(channel_id: int, user_id: int) -> None:
	"""Update the last ping timestamp for cooldown tracking (one-time per cooldown window)."""
	await _ensure_indexes()
	now = time.time()
	await pending_paused_collection.update_one(
		{"channel_id": int(channel_id)},
		{
			"$set": {
				"updated_at": now,
				f"users.{user_id}.last_ping_at": now,
			},
		},
		upsert=True,
	)


async def get_pending_users(channel_id: int) -> list[int]:
	"""Get all pending user IDs for a channel."""
	await _ensure_indexes()
	doc = await pending_paused_collection.find_one(
		{"channel_id": int(channel_id)},
		{"_id": 0, "user_ids": 1},
	)
	if not doc:
		return []
	return [int(user_id) for user_id in (doc.get("user_ids") or [])]


async def get_user_pending_info(channel_id: int, user_id: int) -> dict | None:
	"""Get per-user metadata (created_at, last_ping_at)."""
	await _ensure_indexes()
	doc = await pending_paused_collection.find_one(
		{"channel_id": int(channel_id)},
		{"_id": 0, f"users.{user_id}": 1},
	)
	if not doc or "users" not in doc:
		return None
	return doc["users"].get(str(user_id))


async def get_last_ping_time(channel_id: int, user_id: int) -> float | None:
	"""Get the timestamp of the user's last ping for this channel, or None if never pinged."""
	await _ensure_indexes()
	info = await get_user_pending_info(channel_id, user_id)
	if not info:
		return None
	return info.get("last_ping_at")


async def can_ping_again(channel_id: int, user_id: int, cooldown_seconds: int = 300) -> bool:
	"""Check if user can ping again (cooldown check). Returns True if allowed."""
	await _ensure_indexes()
	last_ping = await get_last_ping_time(channel_id, user_id)
	if last_ping is None:
		# Never pinged before
		return True
	# Check if cooldown period has elapsed
	elapsed = time.time() - last_ping
	return elapsed >= cooldown_seconds


async def get_channel_notifications(channel_id: int) -> bool:
	"""Check if notifications are enabled for pending requests on this channel."""
	await _ensure_indexes()
	doc = await pending_paused_collection.find_one(
		{"channel_id": int(channel_id)},
		{"_id": 0, "channel_notifications": 1},
	)
	if not doc:
		return True  # default enabled
	return doc.get("channel_notifications", True)


async def set_channel_notifications(channel_id: int, enabled: bool) -> None:
	"""Enable or disable notifications for pending requests on this channel."""
	await _ensure_indexes()
	await pending_paused_collection.update_one(
		{"channel_id": int(channel_id)},
		{
			"$set": {
				"channel_notifications": bool(enabled),
				"updated_at": time.time(),
			}
		},
		upsert=False,
	)


async def remove_pending_user(channel_id: int, user_id: int):
	"""Remove a user from pending queue."""
	await _ensure_indexes()
	await pending_paused_collection.update_one(
		{"channel_id": int(channel_id)},
		{
			"$pull": {"user_ids": int(user_id)},
			"$unset": {f"users.{user_id}": 1},
		},
	)
	doc = await pending_paused_collection.find_one(
		{"channel_id": int(channel_id)},
		{"_id": 0, "user_ids": 1, "users": 1},
	)
	if not doc or (not doc.get("user_ids") and not doc.get("users")):
		await pending_paused_collection.delete_one({"channel_id": int(channel_id)})


async def clear_channel(channel_id: int):
	"""Clear all pending users for a channel."""
	await _ensure_indexes()
	await pending_paused_collection.delete_one({"channel_id": int(channel_id)})
