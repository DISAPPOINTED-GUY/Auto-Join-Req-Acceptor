from armada.__init__ import bot
from armada.database.active_users import add_channel, get_user_channels, increment_accept
from armada.database.system import increment_total_accepted
from armada.utils.auth import verify_active_user
from armada.utils.channel_logger import check_and_log_milestone


async def _resolve_owner_id(request):
	invite_link = getattr(request, "invite_link", None)
	creator = getattr(invite_link, "creator", None)
	creator_id = getattr(creator, "id", None)
	if creator_id is not None:
		return int(creator_id)

	inviter = getattr(request, "inviter", None)
	inviter_id = getattr(inviter, "id", None)
	if inviter_id is not None:
		return int(inviter_id)

	return None


@bot.on_chat_join_request()
async def join_request_handler(client, request):
	try:
		channel_id = int(request.chat.id)
		user_id = int(request.from_user.id)
		owner_id = await _resolve_owner_id(request)
		invite_link = getattr(request, "invite_link", None)
		link = getattr(invite_link, "invite_link", None)

		if owner_id is None:
			return

		is_active = await verify_active_user(client, owner_id)
		if not is_active:
			return

		channels = await get_user_channels(owner_id)
		channel_entry = next(
			(ch for ch in channels if int(ch.get("channel_id", 0)) == channel_id),
			None,
		)

		# Ensure the channel is mapped before incrementing counters.
		if channel_entry is None and link:
			await add_channel(owner_id, channel_id, link)
			channels = await get_user_channels(owner_id)
			channel_entry = next(
				(ch for ch in channels if int(ch.get("channel_id", 0)) == channel_id),
				None,
			)

		if channel_entry is None:
			return

		if channel_entry and str(channel_entry.get("status", "active")).lower() == "paused":
			return

		await client.approve_chat_join_request(channel_id, user_id)
		await increment_accept(owner_id, channel_id)
		await increment_total_accepted()
		await check_and_log_milestone(client, owner_id, channel_id)
	except Exception:
		return
