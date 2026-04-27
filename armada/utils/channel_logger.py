from armada.__init__ import LOG_GRP_ID, logger
from armada.database.active_users import get_user_channels
from armada.database.channels import (
	get_channel,
	upsert_channel,
	update_channel_milestone_snapshot,
)
from armada.utils.channel_utils import classify_channel, get_channel_member_count
from armada.resources.others import MILESTONES



def _next_milestone(accepted_count: int, last_logged_milestone: int) -> int | None:
	reached = [m for m in MILESTONES if accepted_count >= m and last_logged_milestone < m]
	if not reached:
		return None
	return reached[-1]


async def log_channel_initial(client, channel_id, owner_id, channel_link, chat_type=None):
	try:
		member_count = await get_channel_member_count(client, int(channel_id))
		category = classify_channel(member_count)

		await client.send_message(
			LOG_GRP_ID,
			"📡 NEW CHANNEL DETECTED\n\n"
			f"👤 Owner: {int(owner_id)}\n"
			f"🔗 {channel_link}\n"
			f"👥 Members: {int(member_count):,}\n"
			f"🏷 Category: {category}",
		)

		await upsert_channel(int(channel_id), int(owner_id), str(channel_link), int(member_count), chat_type=chat_type)
	except Exception as exc:
		logger.warning("log_channel_initial failed for channel %s: %s", channel_id, exc)


async def check_and_log_milestone(client, user_id, channel_id):
	try:
		channel_doc = await get_channel(int(channel_id))
		if not channel_doc:
			return

		channels = await get_user_channels(int(user_id))
		channel_entry = next((c for c in channels if int(c.get("channel_id", 0)) == int(channel_id)), None)
		if not channel_entry:
			return

		accepted_count = int(channel_entry.get("accepted_count", 0))
		last_logged_milestone = int(channel_doc.get("last_logged_milestone", 0))
		milestone = _next_milestone(accepted_count, last_logged_milestone)
		if milestone is None:
			return

		member_count = await get_channel_member_count(client, int(channel_id))
		category = classify_channel(member_count)
		channel_link = channel_entry.get("channel_link") or channel_doc.get("link") or str(channel_id)

		await client.send_message(
			LOG_GRP_ID,
			"🚀 CHANNEL MILESTONE\n\n"
			f"🔗 {channel_link}\n"
			f"👤 Owner: {int(user_id)}\n\n"
			f"👥 Members: {int(member_count):,}\n"
			f"🏷 Category: {category}\n\n"
			f"⚡ Accepted Users: {int(accepted_count):,}\n"
			f"🎯 Milestone Hit: {int(milestone):,}",
		)

		await update_channel_milestone_snapshot(
			int(channel_id),
			int(milestone),
			int(member_count),
			str(category),
		)
	except Exception as exc:
		logger.warning("check_and_log_milestone failed for channel %s: %s", channel_id, exc)
