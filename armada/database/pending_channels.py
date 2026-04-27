from datetime import datetime, timezone

from armada.__init__ import pending_channels_collection


_index_ready = False


async def _ensure_indexes() -> None:
	global _index_ready
	if _index_ready:
		return

	await pending_channels_collection.create_index(
		[("user_id", 1), ("channel_id", 1)],
		unique=True,
	)
	await pending_channels_collection.create_index("created_at")
	_index_ready = True


async def upsert_pending_channel(
	user_id: int,
	channel_id: int,
	channel_link: str | None = None,
	channel_title: str | None = None,
	channel_username: str | None = None,
	chat_type: str | None = None,
) -> None:
	await _ensure_indexes()
	await pending_channels_collection.update_one(
		{"user_id": int(user_id), "channel_id": int(channel_id)},
		{
			"$set": {
				"channel_link": str(channel_link) if channel_link else None,
				"channel_title": str(channel_title) if channel_title else None,
				"channel_username": str(channel_username) if channel_username else None,
				"chat_type": str(chat_type) if chat_type else None,
				"created_at": datetime.now(timezone.utc),
			}
		},
		upsert=True,
	)


async def get_pending_channel(user_id: int, channel_id: int) -> dict | None:
	await _ensure_indexes()
	return await pending_channels_collection.find_one(
		{"user_id": int(user_id), "channel_id": int(channel_id)},
		{"_id": 0},
	)


async def delete_pending_channel(user_id: int, channel_id: int) -> None:
	await _ensure_indexes()
	await pending_channels_collection.delete_one(
		{"user_id": int(user_id), "channel_id": int(channel_id)}
	)
