from datetime import datetime, timezone

from armada.__init__ import channel_notification_settings_collection
from armada.__init__ import channels_collection
from armada.utils.message_safe import safe_send_message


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


async def _claim_operational_notice(channel_id: int, notice_field: str) -> bool:
	await _ensure_indexes()
	now = datetime.now(timezone.utc)
	result = await channels_collection.find_one_and_update(
		{
			"channel_id": int(channel_id),
			"$or": [
				{notice_field: {"$exists": False}},
				{notice_field: None},
			],
		},
		{
			"$set": {
				notice_field: now,
				"updated_at": now,
			},
		},
		upsert=False,
	)
	return result is not None


async def _release_operational_notice(channel_id: int, notice_field: str) -> None:
	await channels_collection.update_one(
		{"channel_id": int(channel_id)},
		{"$unset": {notice_field: ""}},
		upsert=False,
	)


def _build_operational_notice_text(channel_name: str, *, restoration: bool) -> str:
	channel_display_name = str(channel_name or "this channel/group").strip() or "this channel/group"
	if restoration:
		return (
			f"⌈ ⚡ ʙᴏᴛ ʀᴇsᴛᴏʀᴇᴅ ⌋\n\n"
			f"The bot was added back to **{channel_display_name}**.\n\n"
			"Join requests will now be processed automatically."
		)
	return (
		"⌈ ⚡ ᴀᴄᴛɪᴠᴀᴛɪᴏɴ ᴄᴏᴍᴘʟᴇᴛᴇ ⌋\n\n"
		"Join requests will now be processed automatically."
	)


async def send_operational_onboarding_notice(client, channel_id: int, owner_id: int, channel_name: str) -> bool:
	"""Send the onboarding notice once for a brand-new channel."""
	claimed = await _claim_operational_notice(int(channel_id), "onboarding_notice_sent_at")
	if not claimed:
		return False
	text = _build_operational_notice_text(channel_name, restoration=False)
	try:
		sent = await safe_send_message(client, int(owner_id), text)
		if not sent:
			await _release_operational_notice(int(channel_id), "onboarding_notice_sent_at")
			return False
		return True
	except Exception:
		await _release_operational_notice(int(channel_id), "onboarding_notice_sent_at")
		return False


async def send_operational_restoration_notice(client, channel_id: int, owner_id: int, channel_name: str) -> bool:
	"""Send the restoration notice once after operational recovery."""
	claimed = await _claim_operational_notice(int(channel_id), "restoration_notice_sent_at")
	if not claimed:
		return False
	text = _build_operational_notice_text(channel_name, restoration=True)
	try:
		sent = await safe_send_message(client, int(owner_id), text)
		if not sent:
			await _release_operational_notice(int(channel_id), "restoration_notice_sent_at")
			return False
		return True
	except Exception:
		await _release_operational_notice(int(channel_id), "restoration_notice_sent_at")
		return False
