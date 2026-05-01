from datetime import datetime, timedelta, timezone

from pymongo.errors import DuplicateKeyError


_index_ready = False


def _get_collection():
	from armada.__init__ import dm_dedupe_collection

	return dm_dedupe_collection


async def _ensure_indexes() -> None:
	global _index_ready
	if _index_ready:
		return

	dm_dedupe_collection = _get_collection()
	# Automatically clean stale dedupe entries to keep the collection small.
	await dm_dedupe_collection.create_index("last_dm_at", expireAfterSeconds=3600)
	_index_ready = True


async def should_send_dm(user_id: int, channel_id: int, window_seconds: int = 45) -> bool:
	await _ensure_indexes()
	dm_dedupe_collection = _get_collection()
	now = datetime.now(timezone.utc)
	window = max(1, int(window_seconds))
	cutoff = now - timedelta(seconds=window)
	key = f"{int(user_id)}:{int(channel_id)}"

	result = await dm_dedupe_collection.update_one(
		{
			"_id": key,
			"$or": [
				{"last_dm_at": {"$lte": cutoff}},
				{"last_dm_at": {"$exists": False}},
			],
		},
		{
			"$set": {
				"user_id": int(user_id),
				"channel_id": int(channel_id),
				"last_dm_at": now,
			}
		},
		upsert=False,
	)
	if result.modified_count == 1:
		return True

	try:
		await dm_dedupe_collection.insert_one(
			{
				"_id": key,
				"user_id": int(user_id),
				"channel_id": int(channel_id),
				"last_dm_at": now,
			}
		)
		return True
	except DuplicateKeyError:
		return False
	except Exception:
		# Fail-safe against DM spam when dedupe storage is unavailable.
		return False
