import asyncio

from armada.__init__ import EMPERORS, FORCE_SUB_CHANNELS, InlineKeyboardButton, InlineKeyboardMarkup, active_users_collection, bot, logger, users_collection
from armada.database.active_users import add_channel, increment_accept
from armada.database.dm_dedupe import should_send_dm
from armada.database.messaged_users import add_messaged_user, is_messaged_user
from armada.database.pending_messaged_users import add_pending_messaged_user
from armada.database.channels import increment_channel_accept_count, ensure_channel_record
from armada.database.system import increment_total_accepted, increment_total_channels, increment_total_groups
from armada.database.pending_paused import add_pending_user
from pyrogram import filters
from armada.database.user_channels import get_user_channels
from armada.utils.auth import is_active_user
from armada.utils.channel_logger import check_and_log_milestone
from armada.utils.channel_utils import cache_channel_title_if_missing
from armada.utils.force_sub import check_force_sub, send_force_sub_owner_pause_notice, reset_owner_force_sub_notified
from armada.utils.message_safe import safe_send_message
from armada.plugins.start import send_start_ui
from pyrogram.errors import PeerIdInvalid


_BOT_USERNAME = None
_BOT_USERNAME_LOCK = asyncio.Lock()


async def _get_bot_username(client) -> str | None:
	global _BOT_USERNAME
	if _BOT_USERNAME:
		return _BOT_USERNAME

	async with _BOT_USERNAME_LOCK:
		if _BOT_USERNAME:
			return _BOT_USERNAME
		try:
			me = await client.get_me()
			username = getattr(me, "username", None)
			if username:
				_BOT_USERNAME = str(username)
		except Exception:
			return None

	return _BOT_USERNAME


async def _should_record_messaged_user(user_id: int) -> bool:
	if int(user_id) in {int(emp) for emp in EMPERORS}:
		return False
	if await users_collection.find_one({"user_id": int(user_id)}, {"_id": 1}):
		return False
	if await active_users_collection.find_one({"user_id": int(user_id)}, {"_id": 1}):
		return False
	if await is_messaged_user(int(user_id)):
		return False
	return True


async def _record_messaged_analytics_user(user_id: int) -> None:
	await add_messaged_user(user_id)
	await add_pending_messaged_user(user_id)


async def _build_dm_keyboard(client):
	bot_username = await _get_bot_username(client)
	if not bot_username:
		return None

	bot_cstart_url = f"https://t.me/{bot_username}?startchannel=Cyberlegends_Network&admin=invite_users+manage_chat"
	bot_gstart_url = f"https://t.me/{bot_username}?startgroup=Cyberlegends_Network&admin=invite_users+manage_chat"
	return InlineKeyboardMarkup(
		[
			[InlineKeyboardButton("➕ Add Me To Channel", url=bot_cstart_url)],
			[InlineKeyboardButton("➕ Add Me To Group", url=bot_gstart_url)],
		]
	)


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


def _extract_channel_metadata(chat, request):
	channel_title = (
		getattr(chat, "title", None)
		or getattr(chat, "username", None)
		or "this channel/group"
	)

	chat_username = getattr(chat, "username", None)
	if chat_username:
		return channel_title, f"https://t.me/{chat_username}"

	return channel_title, None


@bot.on_chat_join_request()
async def join_request_handler(client, request):
	try:
		primary_message_sent = False

		async def _send_primary_message(send_action):
			nonlocal primary_message_sent
			if primary_message_sent:
				return False
			await send_action()
			primary_message_sent = True
			return True

		channel_id = int(request.chat.id)
		from_user = getattr(request, "from_user", None)
		if not from_user:
			return

		user_id = int(from_user.id)
		chat = getattr(request, "chat", None)
		channel_name, channel_link = _extract_channel_metadata(chat, request)

		owner_id = await _resolve_owner_id(request)
		invite_link = getattr(request, "invite_link", None)
		link = getattr(invite_link, "invite_link", None)

		if owner_id is None:
			logger.warning("[JOIN_REQ] user=%s channel=%s action=resolve_owner result=failed", user_id, channel_id)
			return

		is_active = await is_active_user(owner_id)
		if not is_active:
			logger.warning("[JOIN_REQ] user=%s channel=%s owner=%s action=check_active result=inactive", user_id, channel_id, owner_id)
			return

		# Force-sub gate: if the channel owner hasn't joined the required channels,
		# treat this channel as paused (queue the request) and notify the owner.
		if FORCE_SUB_CHANNELS and not await check_force_sub(client, owner_id):
			logger.warning("JOIN_REQUEST: user=%s channel=%s paused=%s", user_id, channel_id, True)
			await add_pending_user(channel_id, user_id)
			logger.warning("PENDING ADD: user=%s channel=%s", user_id, channel_id)
			logger.info("[FORCE_SUB_PAUSE] user=%s channel=%s owner=%s action=queue", user_id, channel_id, owner_id)
			if await should_send_dm(user_id, channel_id, window_seconds=45):
				try:
					_pause_first_name = (getattr(from_user, "first_name", None) or "there").strip() or "there"
					_pause_first_name = (
						_pause_first_name.replace("\\", "\\\\")
						.replace("*", "\\*")
						.replace("_", "\\_")
						.replace("`", "\\`")
						.replace("[", "\\[")
					)
					_pause_start_text = (
						f"**Hello🎈 {_pause_first_name}!,\n\nI am Auto Join Request Acceptor Bot**\n"
						"I will accept Join Requests for your group/channel automatically ✅"
					)
					await _send_primary_message(lambda: send_start_ui(client, user_id, _pause_start_text))
				except Exception:
					logger.warning("[FORCE_SUB_PAUSE] user=%s channel=%s action=send_start_ui result=failed", user_id, channel_id, exc_info=True)
				try:
					_pause_channel_text = (
						str(channel_name)
						.replace("\\", "\\\\")
						.replace("*", "\\*")
						.replace("_", "\\_")
						.replace("`", "\\`")
						.replace("[", "\\[")
					)
					wait_text = f"⏳ Your request to **{_pause_channel_text}** is being processed.\nPlease wait for admin approval. ✅"
					# Use deep-link to open bot /start with ping payload. Fall back to callback_data if username unknown.
					bot_username = await _get_bot_username(client)
					if bot_username:
						keyboard = InlineKeyboardMarkup(
							[[InlineKeyboardButton("⚡ Ping Admin", url=f"https://t.me/{bot_username}?start=ping_{channel_id}")]]
						)
					else:
						keyboard = InlineKeyboardMarkup(
							[[InlineKeyboardButton("⚡ Ping Admin", callback_data=f"ping_paused:{channel_id}:{user_id}")]]
						)
						sent = await safe_send_message(client, user_id, wait_text, reply_markup=keyboard)
						if sent and await _should_record_messaged_user(user_id):
							try:
								await _record_messaged_analytics_user(user_id)
							except Exception:
								logger.warning("Failed to record messaged user %s", user_id, exc_info=True)
				except Exception:
					logger.warning("[FORCE_SUB_PAUSE] user=%s channel=%s action=notify_wait result=failed", user_id, channel_id, exc_info=True)
			try:
				await send_force_sub_owner_pause_notice(client, owner_id)
			except Exception:
				logger.warning("[FORCE_SUB_PAUSE] owner=%s action=notice result=failed", owner_id, exc_info=True)
			return

		channels = await get_user_channels(owner_id)
		# Force-sub gate passed: reset owner notification state so the next
		# failure (after recovery) triggers a fresh notice.
		try:
			await reset_owner_force_sub_notified(owner_id)
		except Exception:
			logger.warning("[JOIN_REQ] owner=%s action=reset_force_sub_notified result=failed", owner_id, exc_info=True)
		channel_entry = next(
			(ch for ch in channels if int(ch.get("channel_id", 0)) == channel_id),
			None,
		)

		# Ensure the channel is mapped before incrementing counters.
		if channel_entry is None and link:
			await add_channel(
				owner_id,
				channel_id,
				link,
				channel_title=channel_name if channel_name != "this channel/group" else None,
				channel_username=getattr(chat, "username", None),
			)
			channel_entry = {"status": "active"}

		if channel_entry is None:
			logger.warning("[JOIN_REQ] user=%s channel=%s owner=%s action=find_channel result=not_found", user_id, channel_id, owner_id)
			return

		stored_title = str((channel_entry or {}).get("channel_title") or "").strip()
		if not stored_title:
			channel_name = await cache_channel_title_if_missing(
				client,
				owner_id,
				channel_id,
				fallback_name=channel_name if channel_name != "this channel/group" else None,
			)

		status = str(channel_entry.get("status", "active")).lower()
		paused = status == "paused"
		logger.warning("JOIN_REQUEST: user=%s channel=%s paused=%s", user_id, channel_id, paused)
		if status == "paused":
			await add_pending_user(channel_id, user_id)
			logger.warning("PENDING ADD: user=%s channel=%s", user_id, channel_id)
			logger.info("[PAUSE_QUEUE] user=%s channel=%s action=store", user_id, channel_id)
			if await should_send_dm(user_id, channel_id, window_seconds=45):
				try:
					_pause_first_name = (getattr(from_user, "first_name", None) or "there").strip() or "there"
					_pause_first_name = (
						_pause_first_name.replace("\\", "\\\\")
						.replace("*", "\\*")
						.replace("_", "\\_")
						.replace("`", "\\`")
						.replace("[", "\\[")
					)
					_pause_start_text = (
						f"**Hello 🎈 {_pause_first_name},\n\nI am Auto Join Request Acceptor Bot**\n"
						"I will accept Join Requests for your group/channel automatically ✅"
					)
					await _send_primary_message(lambda: send_start_ui(client, user_id, _pause_start_text))
				except Exception:
					logger.warning("[PAUSE_QUEUE] user=%s channel=%s action=send_start_ui result=failed", user_id, channel_id, exc_info=True)

				try:
					_pause_channel_text = (
						str(channel_name)
						.replace("\\", "\\\\")
						.replace("*", "\\*")
						.replace("_", "\\_")
						.replace("`", "\\`")
						.replace("[", "\\[")
					)
					wait_text = f"⏳ Your request to **{_pause_channel_text}** is being processed.\nPlease wait for admin approval. ✅"
					# Use deep-link to open bot /start with ping payload. Fall back to callback_data if username unknown.
					bot_username = await _get_bot_username(client)
					if bot_username:
						keyboard = InlineKeyboardMarkup(
							[[InlineKeyboardButton("⚡ Ping Admin", url=f"https://t.me/{bot_username}?start=ping_{channel_id}")]]
						)
					else:
						keyboard = InlineKeyboardMarkup(
							[[InlineKeyboardButton("⚡ Ping Admin", callback_data=f"ping_paused:{channel_id}:{user_id}")]]
						)
						sent = await safe_send_message(client, user_id, wait_text, reply_markup=keyboard)
						if sent and await _should_record_messaged_user(user_id):
							try:
								await _record_messaged_analytics_user(user_id)
							except Exception:
								logger.warning("Failed to record messaged user %s", user_id, exc_info=True)
				except Exception:
					logger.warning("[PAUSE_QUEUE] user=%s channel=%s action=notify_wait result=failed", user_id, channel_id, exc_info=True)
			return

		# Active flow: send start message first, then the acceptance DM.
		if await should_send_dm(user_id, channel_id, window_seconds=45):
			try:
				await _send_primary_message(lambda: send_start_ui(client, user_id))
			except Exception:
				logger.warning("[JOIN_REQ] user=%s channel=%s action=send_start_ui result=failed", user_id, channel_id, exc_info=True)
			try:
				first_name = (getattr(from_user, "first_name", None) or "there").strip() or "there"
				first_name = (
					first_name.replace("\\", "\\\\")
					.replace("*", "\\*")
					.replace("_", "\\_")
					.replace("`", "\\`")
					.replace("[", "\\[")
				)
				channel_text = (
					str(channel_name)
					.replace("\\", "\\\\")
					.replace("*", "\\*")
					.replace("_", "\\_")
					.replace("`", "\\`")
					.replace("[", "\\[")
				)
				text = (
					f"**Hello🎈, {first_name}!**\n\n"
					f"✅ You were accepted into **{channel_text}**"
				)
				sent = await safe_send_message(client, user_id, text)
				if sent and await _should_record_messaged_user(user_id):
					try:
						await _record_messaged_analytics_user(user_id)
					except Exception:
						logger.warning("Failed to record messaged user %s", user_id, exc_info=True)
				logger.info("[JOIN_REQ] user=%s channel=%s action=send_dm result=success", user_id, channel_id)
			except PeerIdInvalid:
				logger.warning("Failed to DM join requester %s for channel %s: PeerIdInvalid", user_id, channel_id)
			except Exception:
				logger.warning("Failed to DM join requester %s for channel %s", user_id, channel_id, exc_info=True)

		await client.approve_chat_join_request(channel_id, user_id)
		await increment_accept(owner_id, channel_id)
		# Ensure channel exists in the global channels collection.
		# Returns True when the channel is new → increment global stats.
		chat_type_str = str(getattr(chat, "type", "")).lower()
		channel_is_new = await ensure_channel_record(
			channel_id,
			owner_id=owner_id,
			link=link,
			channel_title=channel_name if channel_name != "this channel/group" else None,
			channel_username=getattr(chat, "username", None),
			chat_type=chat_type_str or None,
		)
		if channel_is_new:
			try:
				if chat_type_str in {"group", "supergroup"}:
					await increment_total_groups()
				else:
					await increment_total_channels()
			except Exception as exc:
				logger.warning("[JOIN_REQ] channel=%s action=increment_global result=failed: %s", channel_id, exc)
		channel_total = await increment_channel_accept_count(channel_id)
		await increment_total_accepted()
		await check_and_log_milestone(client, owner_id, channel_id, accepted_count=channel_total)
		logger.info("[JOIN_REQ] user=%s channel=%s owner=%s action=approve result=success", user_id, channel_id, owner_id)
	except Exception as exc:
		logger.warning("[JOIN_REQ] action=handler result=error: %s", exc, exc_info=True)
		return