import time

from armada.__init__ import bot, pending_paused_collection, logger


_index_ready = False


async def _ensure_indexes() -> None:
	global _index_ready
	if _index_ready:
		return

	await pending_paused_collection.create_index("channel_id", unique=True)
	_index_ready = True


async def add_pending_user(channel_id: int, user_id: int):
	"""Track pending moderation metadata for a channel."""
	await _ensure_indexes()
	logger.info(f"[PAUSE_QUEUE] user={user_id} channel={channel_id} action=store")
	now = time.time()
	await pending_paused_collection.update_one(
		{"channel_id": int(channel_id)},
		{
			"$set": {
				"updated_at": now,
			},
			"$setOnInsert": {
				"channel_id": int(channel_id),
				"channel_notifications": True,  # default enabled
			},
		},
		upsert=True,
	)
	# Keep per-user metadata for pause/cooldown UX, but do not use it as the
	# moderation queue source.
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
			},
			"$setOnInsert": {
				"channel_id": int(channel_id),
				"channel_notifications": True,
			},
		},
		upsert=True,
	)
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
	await pending_paused_collection.update_one(
		{"channel_id": int(channel_id)},
		{
			"$set": {
				f"users.{user_id}.last_ping_at": now,
			}
		},
		upsert=False,
	)


async def get_pending_users(channel_id: int) -> list[int]:
	"""Get all pending user IDs for a channel from Telegram."""
	await _ensure_indexes()
	try:
		pending_users: list[int] = []
		async for join_request in bot.get_chat_join_requests(int(channel_id), limit=0):
			user = getattr(join_request, "user", None)
			user_id = getattr(user, "id", None)
			if user_id is None:
				continue
			pending_users.append(int(user_id))
		return pending_users
	except Exception:
		return []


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
	"""Remove cached pending metadata for a user."""
	await _ensure_indexes()
	await pending_paused_collection.update_one(
		{"channel_id": int(channel_id)},
		{
			"$unset": {f"users.{user_id}": 1},
		},
	)
	doc = await pending_paused_collection.find_one(
		{"channel_id": int(channel_id)},
		{"_id": 0, "users": 1, "channel_notifications": 1, "updated_at": 1},
	)
	if not doc:
		return
	if not doc.get("users"):
		await pending_paused_collection.update_one(
			{"channel_id": int(channel_id)},
			{"$unset": {"users": ""}},
		)


async def clear_channel(channel_id: int):
	"""Clear cached pending metadata for a channel."""
	await _ensure_indexes()
	await pending_paused_collection.update_one(
		{"channel_id": int(channel_id)},
		{
			"$unset": {
				"users": "",
			},
			"$set": {
				"updated_at": time.time(),
			},
		},
		upsert=False,
	)
