from armada.__init__ import channels_collection
from datetime import datetime,timezone


_index_ready = False


def _category_from_member_count(member_count: int) -> str:
	count = int(member_count)
	if count >= 100000:
		return "elite"
	if count >= 30000:
		return "huge"
	if count >= 5000:
		return "big"
	if count >= 1000:
		return "mid"
	return "mini"


async def _ensure_indexes() -> None:
	global _index_ready
	if _index_ready:
		return

	await channels_collection.create_index("channel_id", unique=True)
	_index_ready = True


async def upsert_channel(channel_id: int, owner_id: int, link: str, member_count: int, chat_type: str | None = None) -> None:
	await _ensure_indexes()
	now = datetime.now(timezone.utc)
	await channels_collection.update_one(
		{"channel_id": int(channel_id)},
		{
			"$set": {
				"owner_id": int(owner_id),
				"member_count": int(member_count),
				"category": _category_from_member_count(member_count),
				"link": str(link),
				"chat_type": str(chat_type) if chat_type else "channel",
				"last_updated": now,
			},
			"$setOnInsert": {
				"channel_id": int(channel_id),
				"last_logged_milestone": 0,
			},
		},
		upsert=True,
	)


async def update_category(channel_id: int, category: str) -> None:
	await _ensure_indexes()
	await channels_collection.update_one(
		{"channel_id": int(channel_id)},
		{
			"$set": {
				"category": str(category),
				"last_updated": datetime.now(timezone.utc),
			}
		},
		upsert=False,
	)


async def update_member_count(channel_id: int, count: int) -> None:
	await _ensure_indexes()
	member_count = int(count)
	await channels_collection.update_one(
		{"channel_id": int(channel_id)},
		{
			"$set": {
				"member_count": member_count,
				"category": _category_from_member_count(member_count),
				"last_updated": datetime.now(timezone.utc),
			}
		},
		upsert=False,
	)


async def get_channel(channel_id: int):
	await _ensure_indexes()
	return await channels_collection.find_one(
		{"channel_id": int(channel_id)},
		{"_id": 0},
	)


async def update_channel_milestone_snapshot(
	channel_id: int,
	milestone: int,
	member_count: int,
	category: str,
) -> None:
	await _ensure_indexes()
	await channels_collection.update_one(
		{"channel_id": int(channel_id)},
		{
			"$set": {
				"member_count": int(member_count),
				"category": str(category),
				"last_logged_milestone": int(milestone),
				"last_updated": datetime.now(timezone.utc),
			}
		},
		upsert=False,
	)
