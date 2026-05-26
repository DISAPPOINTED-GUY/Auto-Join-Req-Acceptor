from armada.__init__ import LOG_GRP_ID, logger
from armada.database.channels import (
	claim_channel_milestone,
	get_channel,
	upsert_channel,
	update_channel_milestone_snapshot,
)
from armada.database.user_channels import get_user_channels
from armada.utils.channel_utils import classify_channel, get_channel_member_count
from armada.resources.texts.others import MILESTONES



def _next_milestone(accepted_count: int, milestones_hit: list[int] | None, last_logged_milestone: int) -> int | None:
	hit_set = {int(m) for m in (milestones_hit or [])}
	reached = [m for m in MILESTONES if accepted_count >= m and last_logged_milestone < m and m not in hit_set]
	if not reached:
		return None
	return reached[-1]


def _resolve_log_group_id() -> int | None:
	try:
		return int(LOG_GRP_ID)
	except (TypeError, ValueError):
		logger.warning("LOG_GRP_ID is invalid; milestone logging is disabled.")
		return None


async def _send_log_message(client, text: str) -> None:
	log_group_id = _resolve_log_group_id()
	if log_group_id is None:
		return
	try:
		await client.send_message(log_group_id, text)
	except Exception as exc:
		logger.warning("Failed to send milestone log: %s", exc)


async def log_channel_initial(
	client,
	channel_id,
	owner_id,
	channel_link,
	channel_title=None,
	channel_username=None,
	chat_type=None,
):
	try:
		member_count = await get_channel_member_count(client, int(channel_id))
		category = classify_channel(member_count)

		await _send_log_message(
			client,
			"⌈ 📡 ɴᴇᴡ ᴄʜᴀɴɴᴇʟ ᴅᴇᴛᴇᴄᴛᴇᴅ ⌋\n\n"
			f"👤 Owner: {int(owner_id)}\n"
			f"🔗 {channel_link}\n"
			f"👥 Members: {int(member_count):,}\n"
			f"🏷 Category: {category}",
		)

		await upsert_channel(
			int(channel_id),
			int(owner_id),
			str(channel_link),
			int(member_count),
			chat_type=chat_type,
			channel_title=channel_title,
			channel_username=channel_username,
		)
	except Exception as exc:
		logger.warning("log_channel_initial failed for channel %s: %s", channel_id, exc)


async def check_and_log_milestone(client, user_id, channel_id, accepted_count: int | None = None):
	try:
		channel_doc = await get_channel(int(channel_id))
		if not channel_doc:
			return

		channels = await get_user_channels(int(user_id))
		channel_entry = next((c for c in channels if int(c.get("channel_id", 0)) == int(channel_id)), None)
		if not channel_entry:
			return

		if accepted_count is None:
			accepted_count = int(channel_doc.get("accepted_count", channel_entry.get("accepted_count", 0)))
		else:
			accepted_count = int(accepted_count)

		milestones_hit = channel_doc.get("milestones_hit") or []
		last_logged_milestone = int(channel_doc.get("last_logged_milestone", 0))
		milestone = _next_milestone(accepted_count, milestones_hit, last_logged_milestone)
		if milestone is None:
			return

		claimed = await claim_channel_milestone(int(channel_id), int(milestone))
		if not claimed:
			return

		member_count = await get_channel_member_count(client, int(channel_id))
		category = classify_channel(member_count)
		# Prefer stored title, then stored username, then other fallbacks
		if channel_doc.get("channel_title"):
			channel_title = channel_doc.get("channel_title")
		elif channel_doc.get("channel_username"):
			uname = str(channel_doc.get("channel_username")).strip()
			channel_title = f"@{uname}" if not uname.startswith("@") else uname
		else:
			channel_title = (
				channel_entry.get("channel_name")
				or channel_entry.get("channel_link")
				or channel_doc.get("link")
				or f"Channel {channel_id}"
			)
		accepted_today = int(channel_entry.get("accepted_today", 0))

		await _send_log_message(
			client,
			"⌈ 🚀 ᴍɪʟᴇsᴛᴏɴᴇ ʀᴇᴀᴄʜᴇᴅ ⌋\n\n"
			f"📡 Channel: {channel_title}\n"
			f"🆔 ID: {int(channel_id)}\n"
			f"👥 Total Accepted: {int(accepted_count):,}\n"
			f"📅 Today: {accepted_today:,}\n"
			f"🔥 Milestone: {int(milestone):,}",
		)

		await update_channel_milestone_snapshot(
			int(channel_id),
			int(milestone),
			int(member_count),
			str(category),
		)
	except Exception as exc:
		logger.warning("check_and_log_milestone failed for channel %s: %s", channel_id, exc)