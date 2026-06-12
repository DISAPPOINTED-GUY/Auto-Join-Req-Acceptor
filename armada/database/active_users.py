import logging
from datetime import datetime, timezone

from armada.database.users import add_user


logger = logging.getLogger(__name__)

def _get_collection():
	from armada.__init__ import active_users_collection

	return active_users_collection



_index_ready = False


async def _ensure_indexes() -> None:
	global _index_ready
	if _index_ready:
		return

	active_users_collection = _get_collection()
	await active_users_collection.create_index("user_id", unique=True)
	_index_ready = True


async def _ensure_user_doc(user_id: int) -> None:
	await _ensure_indexes()
	active_users_collection = _get_collection()
	await active_users_collection.update_one(
		{"user_id": int(user_id)},
		{"$setOnInsert": {"user_id": int(user_id), "channels": []}},
		upsert=True,
	)


async def _convert_to_normal_user(user_id: int) -> None:
	try:
		await add_user(int(user_id))
	except Exception as exc:
		logger.warning(
			"Failed to convert active user %s to normal user before active cleanup; active record will still be removed: %s",
			user_id,
			exc,
		)


async def add_channel(
	user_id: int,
	channel_id: int,
	link: str,
	channel_title: str | None = None,
	channel_username: str | None = None,
) -> None:
	await _ensure_user_doc(user_id)
	active_users_collection = _get_collection()
	now = datetime.now(timezone.utc)
	channel = {
		"channel_id": int(channel_id),
		"channel_link": str(link),
		"accepted_count": 0,
		"accepted_today": 0,
		"status": "active",
		"last_accept_time": now,
		"logged": False,
		"last_logged_milestone": 0,
	}
	if channel_title is not None:
		channel["channel_title"] = str(channel_title)
	if channel_username is not None:
		channel["channel_username"] = str(channel_username)
	await active_users_collection.update_one(
		{
			"user_id": int(user_id),
			"channels": {"$not": {"$elemMatch": {"channel_id": int(channel_id)}}},
		},
		{"$push": {"channels": channel}},
		upsert=False,
	)



async def remove_channel(user_id: int, channel_id: int) -> None:
	await _ensure_indexes()
	active_users_collection = _get_collection()
	await active_users_collection.update_one(
		{"user_id": int(user_id)},
		{"$pull": {"channels": {"channel_id": int(channel_id)}}},
		upsert=False,
	)
	await cleanup_user_if_empty(user_id)



async def increment_accept(user_id: int, channel_id: int) -> None:
	await _ensure_indexes()
	active_users_collection = _get_collection()
	await active_users_collection.update_one(
		{"user_id": int(user_id), "channels.channel_id": int(channel_id)},
		{
			"$inc": {
				"channels.$.accepted_count": 1,
				"channels.$.accepted_today": 1,
			},
			"$set": {"channels.$.last_accept_time": datetime.now(timezone.utc)},
		},
		upsert=False,
	)


async def increment_accept_by(user_id: int, channel_id: int, count: int) -> None:
	await _ensure_indexes()
	active_users_collection = _get_collection()
	await active_users_collection.update_one(
		{"user_id": int(user_id), "channels.channel_id": int(channel_id)},
		{
			"$inc": {
				"channels.$.accepted_count": int(count),
				"channels.$.accepted_today": int(count),
			},
			"$set": {"channels.$.last_accept_time": datetime.now(timezone.utc)},
		},
		upsert=False,
	)


async def set_status(user_id: int, channel_id: int, status: str) -> None:
	await _ensure_indexes()
	if status not in {"active", "paused", "phantom", "ghosted"}:
		raise ValueError("status must be one of: active, paused, phantom, ghosted")

	active_users_collection = _get_collection()
	await active_users_collection.update_one(
		{"user_id": int(user_id), "channels.channel_id": int(channel_id)},
		{"$set": {"channels.$.status": status}},
		upsert=False,
	)


async def cleanup_user_if_empty(user_id: int):
	active_users_collection = _get_collection()
	doc = await active_users_collection.find_one({"user_id": int(user_id)})

	if doc and len(doc.get("channels", [])) == 0:
		await _convert_to_normal_user(int(user_id))
		await active_users_collection.delete_one({"user_id": int(user_id)})


async def get_total_active_users() -> int:
	await _ensure_indexes()
	active_users_collection = _get_collection()
	return await active_users_collection.count_documents({})


async def get_channel_status(user_id: int, channel_id: int) -> str | None:
	await _ensure_indexes()
	try:
		active_users_collection = _get_collection()
		doc = await active_users_collection.find_one(
			{"user_id": int(user_id), "channels.channel_id": int(channel_id)},
			{"_id": 0, "channels.$": 1},
		)
		if not doc:
			return None
		channels = doc.get("channels") or []
		if not channels:
			return None
		status = channels[0].get("status", "active")
		return str(status).lower()
	except Exception:
		return None


async def remove_user_if_no_channels(user_id: int) -> None:
	active_users_collection = _get_collection()
	doc = await active_users_collection.find_one(
		{"user_id": int(user_id)},
		{"channels": 1},
	)

	if not doc:
		return

	if not doc.get("channels"):
		await _convert_to_normal_user(int(user_id))
		await active_users_collection.delete_one({"user_id": int(user_id)})


async def get_user_notifications_enabled(user_id: int) -> bool:
	"""Check if user has globally enabled notifications. Defaults to True if not set."""
	await _ensure_indexes()
	active_users_collection = _get_collection()
	doc = await active_users_collection.find_one(
		{"user_id": int(user_id)},
	)
	if not doc:
		return True  # default enabled
	if not doc.get("channels"):
		await remove_user_if_no_channels(user_id)
		return True
	return doc.get("notifications_enabled", True)


async def set_user_notifications_enabled(user_id: int, enabled: bool) -> None:
	"""Set global notification preference for user."""
	await _ensure_indexes()
	active_users_collection = _get_collection()
	doc = await active_users_collection.find_one(
		{"user_id": int(user_id)},
	)
	if doc:
		if not doc.get("channels"):
			await remove_user_if_no_channels(user_id)
			return
		await active_users_collection.update_one(
			{"user_id": int(user_id)},
			{"$set": {"notifications_enabled": bool(enabled)}},
			upsert=False,
		)
