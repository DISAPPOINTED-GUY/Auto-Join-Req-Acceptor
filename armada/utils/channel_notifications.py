from datetime import datetime, timezone

from armada.__init__ import channel_notification_settings_collection


_index_ready = False


async def _ensure_indexes() -> None:
	global _index_ready
	if _index_ready:
		return

	await channel_notification_settings_collection.create_index("channel_id", unique=True)
	_index_ready = True


async def get_channel_notification(channel_id: int) -> bool:
	"""Return whether notifications are enabled for a channel.

	Defaults to True when no record exists.
	"""
	await _ensure_indexes()
	doc = await channel_notification_settings_collection.find_one(
		{"channel_id": int(channel_id)},
		{"_id": 0, "notifications_enabled": 1},
	)
	if not doc:
		return True
	return doc.get("notifications_enabled", True)


async def set_channel_notification(channel_id: int, enabled: bool) -> None:
	"""Persist the channel notification preference."""
	await _ensure_indexes()
	await channel_notification_settings_collection.update_one(
		{"channel_id": int(channel_id)},
		{
			"$set": {
				"notifications_enabled": bool(enabled),
				"updated_at": datetime.now(timezone.utc),
			},
			"$setOnInsert": {
				"channel_id": int(channel_id),
			},
		},
		upsert=True,
	)
