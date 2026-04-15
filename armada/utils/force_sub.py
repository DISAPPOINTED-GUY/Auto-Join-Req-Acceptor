from armada.__init__ import FORCE_SUB_CHANNELS, logger


async def check_force_sub(client, user_id: int) -> bool:
	if not FORCE_SUB_CHANNELS:
		return True

	for channel in FORCE_SUB_CHANNELS:
		try:
			member = await client.get_chat_member(channel, int(user_id))
			status = str(member.status).lower()
			if status in {"left", "kicked", "banned"}:
				return False
		except Exception as exc:
			logger.warning(f"Force-sub check failed for channel {channel}: {exc}")
			continue

	return True


async def get_invite_links(client) -> list:
	links = []
	for channel in FORCE_SUB_CHANNELS:
		try:
			chat = await client.get_chat(channel)
			if getattr(chat, "invite_link", None):
				links.append(chat.invite_link)
				continue

			invite = await client.create_chat_invite_link(channel)
			if getattr(invite, "invite_link", None):
				links.append(invite.invite_link)
		except Exception as exc:
			logger.warning(f"Could not fetch invite link for channel {channel}: {exc}")

	return links
