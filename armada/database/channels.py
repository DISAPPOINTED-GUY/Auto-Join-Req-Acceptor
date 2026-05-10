from datetime import datetime, timezone

from armada.__init__ import channels_collection
from pymongo import ReturnDocument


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
	await channels_collection.create_index([("lifecycle.state", 1), ("lifecycle.next_reconcile_at", 1)])
	_index_ready = True


async def upsert_channel(
	channel_id: int,
	owner_id: int,
	link: str,
	member_count: int,
	chat_type: str | None = None,
	channel_title: str | None = None,
	channel_username: str | None = None,
) -> None:
	await _ensure_indexes()
	now = datetime.now(timezone.utc)
	set_fields = {
		"owner_id": int(owner_id),
		"member_count": int(member_count),
		"category": _category_from_member_count(member_count),
		"link": str(link),
		"chat_type": str(chat_type) if chat_type else "channel",
		"updated_at": now,
	}
	if channel_title is not None:
		set_fields["channel_title"] = str(channel_title)
	if channel_username is not None:
		set_fields["channel_username"] = str(channel_username)
	await channels_collection.update_one(
		{"channel_id": int(channel_id)},
		{
			"$set": set_fields,
			"$setOnInsert": {
				"channel_id": int(channel_id),
				"accepted_count": 0,
				"milestones_hit": [],
				"last_logged_milestone": 0,
			},
		},
		upsert=True,
	)


async def ensure_channel_record(
	channel_id: int,
	owner_id: int | None = None,
	link: str | None = None,
	channel_title: str | None = None,
	channel_username: str | None = None,
	chat_type: str | None = None,
) -> bool:
	"""Upsert a channel record.  Returns True if the document was newly created."""
	await _ensure_indexes()
	now = datetime.now(timezone.utc)
	update_set = {
		"updated_at": now,
	}
	if owner_id is not None:
		update_set["owner_id"] = int(owner_id)
	if link is not None:
		update_set["link"] = str(link)
	if channel_title is not None:
		update_set["channel_title"] = str(channel_title)
	if channel_username is not None:
		update_set["channel_username"] = str(channel_username)
	if chat_type is not None:
		update_set["chat_type"] = str(chat_type)

	result = await channels_collection.update_one(
		{"channel_id": int(channel_id)},
		{
			"$set": update_set,
			"$setOnInsert": {
				"last_updated": now,
				"channel_id": int(channel_id),
				"accepted_count": 0,
				"milestones_hit": [],
				"last_logged_milestone": 0,
			},
		},
		upsert=True,
	)
	return result.upserted_id is not None


async def ensure_channel_registered(
	channel_id: int,
	owner_id: int | None = None,
	link: str | None = None,
	channel_title: str | None = None,
	channel_username: str | None = None,
	chat_type: str | None = None,
) -> bool:
	"""Compatibility wrapper: ensure channel exists and return True when newly created.

	This function exists to be a clear lifecycle/bootstrap entry used by
	plugins that want to register channels without reaching into lower-level
	DB details.
	"""
	return await ensure_channel_record(
		channel_id,
		owner_id=owner_id,
		link=link,
		channel_title=channel_title,
		channel_username=channel_username,
		chat_type=chat_type,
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
				"updated_at": datetime.now(timezone.utc),
			}
		},
		upsert=False,
	)


async def set_channel_notifications(channel_id: int, enabled: bool) -> None:
    """Enable or disable admin notifications for a channel."""
    await _ensure_indexes()
    await channels_collection.update_one(
        {"channel_id": int(channel_id)},
        {"$set": {"channel_notifications": bool(enabled), "updated_at": datetime.now(timezone.utc)}},
        upsert=False,
    )


async def increment_channel_accept_count(channel_id: int) -> int:
	await _ensure_indexes()
	result = await channels_collection.find_one_and_update(
		{"channel_id": int(channel_id)},
		{
			"$inc": {"accepted_count": 1},
			"$set": {"updated_at": datetime.now(timezone.utc)},
		},
		upsert=False,
		return_document=ReturnDocument.AFTER,
	)
	if not result:
		return 0
	return int(result.get("accepted_count", 0))


async def claim_channel_milestone(channel_id: int, milestone: int) -> bool:
	await _ensure_indexes()
	result = await channels_collection.update_one(
		{
			"channel_id": int(channel_id),
			"accepted_count": {"$gte": int(milestone)},
			"milestones_hit": {"$ne": int(milestone)},
		},
		{
			"$addToSet": {"milestones_hit": int(milestone)},
			"$set": {
				"last_logged_milestone": int(milestone),
				"updated_at": datetime.now(timezone.utc),
			},
		},
		upsert=False,
	)
	return result.modified_count == 1
