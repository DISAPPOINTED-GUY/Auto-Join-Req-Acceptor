from datetime import datetime, timezone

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


async def add_channel(user_id: int, channel_id: int, link: str, channel_title: str | None = None, channel_username: str | None = None) -> None:
	await _ensure_user_doc(user_id)
	now = datetime.now(timezone.utc)
	channel = {
		"channel_id": int(channel_id),
		"channel_link": str(link),
		"channel_name": str(channel_title) if channel_title else None,
		"accepted_count": 0,
		"accepted_today": 0,
		"status": "active",
		"last_accept_time": now,
		"logged": False,
		"last_logged_milestone": 0,
	}
	await active_users_collection.update_one(
		{
			"user_id": int(user_id),
			"channels": {"$not": {"$elemMatch": {"channel_id": int(channel_id)}}},
		},
		{"$push": {"channels": channel}},
		upsert=False,
	)
	


async def remove_channel(user_id: int, channel_id: int) -> None:
	await _ensure_user_doc(user_id)
	await active_users_collection.update_one(
		{"user_id": int(user_id)},
		{"$pull": {"channels": {"channel_id": int(channel_id)}}},
		upsert=False,
	)
	await cleanup_user_if_empty(user_id)


async def increment_accept(user_id: int, channel_id: int) -> None:
	await _ensure_user_doc(user_id)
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
	# Record detailed accept event for accurate "accepted today" computations
	try:
		from armada.database.acceptance_events import record_accept

		await record_accept(channel_id, user_id)
	except Exception:
		# don't block main flow on logging failures
		pass


async def set_status(user_id: int, channel_id: int, status: str) -> None:
	await _ensure_user_doc(user_id)
	if status not in {"active", "paused"}:
		raise ValueError("status must be 'active' or 'paused'")

	await active_users_collection.update_one(
		{"user_id": int(user_id), "channels.channel_id": int(channel_id)},
		{"$set": {"channels.$.status": status}},
		upsert=False,
	)


async def cleanup_user_if_empty(user_id: int):
	doc = await active_users_collection.find_one({"user_id": int(user_id)})

	if doc and len(doc.get("channels", [])) == 0:
		await active_users_collection.delete_one({"user_id": int(user_id)})


async def get_total_active_users() -> int:
	await _ensure_indexes()
	return await active_users_collection.count_documents({})


async def get_channel_status(user_id: int, channel_id: int) -> str | None:
	await _ensure_indexes()
	try:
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
	doc = await active_users_collection.find_one(
		{"user_id": int(user_id)},
		{"channels": 1},
	)

	if not doc:
		return

	if not doc.get("channels"):
		await active_users_collection.delete_one({"user_id": int(user_id)})


async def set_channel_name(user_id: int, channel_id: int, channel_name: str) -> None:
	"""Update stored channel_name for a user's channel mapping."""
	await _ensure_user_doc(user_id)
	try:
		await active_users_collection.update_one(
			{"user_id": int(user_id), "channels.channel_id": int(channel_id)},
			{"$set": {"channels.$.channel_name": str(channel_name)}},
			upsert=False,
		)
	except Exception:
		pass

