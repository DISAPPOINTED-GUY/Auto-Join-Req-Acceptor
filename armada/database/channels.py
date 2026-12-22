from datetime import datetime, timezone, timedelta

from armada.__init__ import channels_collection
from pymongo import ReturnDocument


_index_ready = False

# Operational restore claim timeout: claims older than this are considered stale/orphaned
# and can be reclaimed by new restoration attempts (crash-consistency hardening)
_OPERATIONAL_RESTORE_CLAIM_TIMEOUT = timedelta(minutes=5)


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
	existing_doc = await channels_collection.find_one({"channel_id": int(channel_id)}, {"_id": 0, "owner_id": 1})
	set_fields = {
		"member_count": int(member_count),
		"category": _category_from_member_count(member_count),
		"link": str(link),
		"chat_type": str(chat_type) if chat_type else "channel",
		"updated_at": now,
	}
	if existing_doc is None and owner_id is not None:
		set_fields["owner_id"] = int(owner_id)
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
	existing_doc = await channels_collection.find_one({"channel_id": int(channel_id)}, {"_id": 0, "owner_id": 1})
	update_set = {
		"updated_at": now,
	}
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
	if result.upserted_id is not None and owner_id is not None:
		await channels_collection.update_one(
			{"channel_id": int(channel_id)},
			{"$set": {"owner_id": int(owner_id), "updated_at": now}},
			upsert=False,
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


async def claim_operational_restore(channel_id: int) -> bool:
	"""Atomically claim a lifecycle restoration so only one request performs it.

	Stale claims older than _OPERATIONAL_RESTORE_CLAIM_TIMEOUT are considered
	abandoned (from process crashes) and can be reclaimed, providing crash-consistency
	recovery without requiring admin intervention.
	"""
	await _ensure_indexes()
	now = datetime.now(timezone.utc)
	stale_before = now - _OPERATIONAL_RESTORE_CLAIM_TIMEOUT

	result = await channels_collection.find_one_and_update(
		{
			"channel_id": int(channel_id),
			"lifecycle.state": {"$in": ["phantom", "ghosted"]},
			"operational_restore_completed_at": {"$exists": False},
			"$or": [
				{"operational_restore_claim_at": {"$exists": False}},
				{"operational_restore_claim_at": None},
				{"operational_restore_claim_at": {"$lt": stale_before}},
			],
		},
		{
			"$set": {
				"operational_restore_claim_at": now,
				"updated_at": now,
			},
		},
		return_document=ReturnDocument.AFTER,
		upsert=False,
	)
	return result is not None


async def mark_operational_restore_complete(channel_id: int) -> None:
	await _ensure_indexes()
	now = datetime.now(timezone.utc)
	await channels_collection.update_one(
		{"channel_id": int(channel_id)},
		{
			"$set": {
				"operational_restore_completed_at": now,
				"updated_at": now,
			},
			"$unset": {
				"operational_restore_claim_at": "",
			},
		},
		upsert=False,
	)


async def clear_operational_restore_claim(channel_id: int) -> None:
	await _ensure_indexes()
	now = datetime.now(timezone.utc)
	await channels_collection.update_one(
		{"channel_id": int(channel_id)},
		{
			"$unset": {
				"operational_restore_claim_at": "",
			},
			"$set": {
				"updated_at": now,
			},
		},
		upsert=False,
	)


async def has_stale_operational_restore_claim(channel_id: int) -> bool:
	"""Check if channel has a stale/orphaned operational restore claim.
	
	Used for monitoring/logging to detect crash recovery scenarios.
	Returns True if claim exists and is older than the stale timeout.
	"""
	await _ensure_indexes()
	now = datetime.now(timezone.utc)
	stale_before = now - _OPERATIONAL_RESTORE_CLAIM_TIMEOUT
	
	doc = await channels_collection.find_one(
		{
			"channel_id": int(channel_id),
			"operational_restore_completed_at": {"$exists": False},
			"operational_restore_claim_at": {"$exists": True, "$lt": stale_before},
		},
		{"_id": 0, "operational_restore_claim_at": 1},
	)
	return doc is not None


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


async def increment_channel_accept_count_by(channel_id: int, count: int) -> int:
	await _ensure_indexes()
	result = await channels_collection.find_one_and_update(
		{"channel_id": int(channel_id)},
		{
			"$inc": {"accepted_count": int(count)},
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


async def cache_operational_invite_link(channel_id: int, invite_link: str) -> None:
	"""Cache a reusable operational invite link for a channel.
	
	Only called after operational proof (join request approval).
	Link is validated before use via get_operational_invite_link().
	"""
	await _ensure_indexes()
	now = datetime.now(timezone.utc)
	await channels_collection.update_one(
		{"channel_id": int(channel_id)},
		{
			"$set": {
				"operational_invite_link": str(invite_link),
				"operational_invite_link_cached_at": now,
				"updated_at": now,
			},
		},
		upsert=False,
	)


async def get_operational_invite_link(channel_id: int) -> str | None:
	"""Retrieve cached operational invite link if available.
	
	Returns None if not cached or link is stale (>1 hour).
	"""
	await _ensure_indexes()
	now = datetime.now(timezone.utc)
	stale_before = now - timedelta(hours=1)
	
	doc = await channels_collection.find_one(
		{
			"channel_id": int(channel_id),
			"operational_invite_link": {"$exists": True},
			"operational_invite_link_cached_at": {"$gte": stale_before},
		},
		{"_id": 0, "operational_invite_link": 1},
	)
	
	if not doc:
		return None
	
	return str(doc.get("operational_invite_link") or "")


async def resolve_operational_invite_link(client, channel_id: int, *, force_refresh: bool = False) -> str | None:
	"""Return a safe reusable operational invite link.

	Uses the cached operational invite when it is still fresh. If no valid cached
	invite exists, attempts to create a fresh reusable invite and caches it.
	"""
	await _ensure_indexes()
	if not force_refresh:
		cached_invite = await get_operational_invite_link(channel_id)
		if cached_invite:
			return cached_invite
	else:
		await channels_collection.update_one(
			{"channel_id": int(channel_id)},
			{
				"$unset": {
					"operational_invite_link": "",
					"operational_invite_link_cached_at": "",
				},
				"$set": {
					"updated_at": datetime.now(timezone.utc),
				},
			},
			upsert=False,
		)

	try:
		invite = await client.create_chat_invite_link(int(channel_id), creates_join_request=False)
		if invite and not getattr(invite, "creates_join_request", False):
			invite_url = getattr(invite, "invite_link", None)
			if invite_url:
				await cache_operational_invite_link(int(channel_id), str(invite_url))
				return str(invite_url)
	except Exception:
		return None

	return None
