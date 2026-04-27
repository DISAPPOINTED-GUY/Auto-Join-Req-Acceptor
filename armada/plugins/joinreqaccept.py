import asyncio
import time

from armada.__init__ import bot, logger
from armada.database.active_users import add_channel, get_user_channels, increment_accept
from armada.database.system import increment_total_accepted
from armada.utils.auth import verify_active_user
from armada.utils.channel_logger import check_and_log_milestone
from pyrogram.errors import PeerIdInvalid


_DM_RECENT = {}
_DM_RECENT_LOCK = asyncio.Lock()
_DM_RECENT_TTL = 300


async def _should_send_dm(user_id: int, channel_id: int) -> bool:
	key = (int(user_id), int(channel_id))
	now = time.monotonic()

	async with _DM_RECENT_LOCK:
		stale_keys = [dm_key for dm_key, ts in _DM_RECENT.items() if now - ts > _DM_RECENT_TTL]
		for stale_key in stale_keys:
			_DM_RECENT.pop(stale_key, None)

		if key in _DM_RECENT:
			return False

		_DM_RECENT[key] = now
		return True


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
		from_user = getattr(request, "from_user", None)
		if not from_user:
			return

		user_id = int(from_user.id)

		if await _should_send_dm(user_id, channel_id):
			try:
				await client.send_message(user_id, "⚙️ Join request received. Processing your request now.")
			except PeerIdInvalid:
				logger.warning("Failed to DM join requester %s for channel %s: PeerIdInvalid", user_id, channel_id)
			except Exception:
				logger.warning("Failed to DM join requester %s for channel %s", user_id, channel_id, exc_info=True)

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
