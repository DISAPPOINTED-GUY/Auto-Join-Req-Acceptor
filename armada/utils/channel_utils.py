from armada.__init__ import logger


def classify_channel(member_count) -> str:
	try:
		count = int(member_count)
	except (TypeError, ValueError):
		count = 0

	if count >= 100000:
		return "elite"
	if count >= 30000:
		return "huge"
	if count >= 5000:
		return "big"
	if count >= 1000:
		return "mid"
	return "mini"


async def is_bot_admin(client, channel_id) -> bool:
	try:
		me = await client.get_me()
		member = await client.get_chat_member(channel_id, me.id)
		status = str(getattr(member, "status", "")).lower()
		return status in {"administrator", "owner", "creator"}
	except Exception as exc:
		logger.warning("Failed to verify bot admin status in %s: %s", channel_id, exc)
		return False


async def get_channel_member_count(client, channel_id) -> int:
	try:
		chat = await client.get_chat(channel_id)
		member_count = getattr(chat, "members_count", None)
		if member_count is None:
			return 0
		return int(member_count)
	except Exception as exc:
		logger.warning("Failed to fetch member count for %s: %s", channel_id, exc)
		return 0
