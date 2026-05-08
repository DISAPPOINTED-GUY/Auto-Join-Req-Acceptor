import asyncio

from armada.__init__ import bot, channels_collection, logger
from armada.database.active_users import remove_channel
from armada.database.system import decrement_total_channels, decrement_total_groups
from armada.utils.message_safe import safe_send_message


_BOT_USER_ID: int | None = None
_BOT_USER_ID_LOCK = asyncio.Lock()


async def _get_bot_user_id(client) -> int | None:
	global _BOT_USER_ID
	async with _BOT_USER_ID_LOCK:
		if _BOT_USER_ID is not None:
			return _BOT_USER_ID
		try:
			me = await client.get_me()
			_BOT_USER_ID = int(me.id)
		except Exception:
			logger.warning("[LIFECYCLE] action=get_bot_user_id result=failed", exc_info=True)
			return None
		return _BOT_USER_ID


async def _channel_display_name(chat, channel_doc: dict) -> str:
	channel_title = str(channel_doc.get("channel_title") or "").strip()
	if channel_title:
		return channel_title

	chat_title = str(getattr(chat, "title", "") or "").strip()
	if chat_title:
		return chat_title

	chat_username = str(getattr(chat, "username", "") or "").strip()
	if chat_username:
		return f"@{chat_username}" if not chat_username.startswith("@") else chat_username

	return "this channel"


async def _cleanup_channel_state(client, chat, channel_doc: dict) -> None:
	channel_id = int(getattr(chat, "id", 0) or 0)
	owner_id = channel_doc.get("owner_id")
	chat_type = str(channel_doc.get("chat_type") or getattr(chat, "type", "") or "").lower()
	channel_name = await _channel_display_name(chat, channel_doc)

	if owner_id is not None:
		try:
			await remove_channel(int(owner_id), channel_id)
		except Exception:
			logger.warning("[LIFECYCLE] channel=%s action=remove_active_state result=failed", channel_id, exc_info=True)

	try:
		if chat_type in {"group", "supergroup"}:
			await decrement_total_groups()
		else:
			await decrement_total_channels()
	except Exception:
		logger.warning("[LIFECYCLE] channel=%s action=decrement_stats result=failed", channel_id, exc_info=True)

	if owner_id is not None:
		try:
			await safe_send_message(
				client,
				int(owner_id),
				f"⚠️ Bot was removed from {channel_name}. Auto-accept is now disabled. Re-add the bot to resume.",
			)
		except Exception:
			pass


@bot.on_chat_member_updated()
async def lifecycle_watcher(client, update):
	chat = getattr(update, "chat", None)
	if not chat:
		return

	new_member = getattr(update, "new_chat_member", None)
	new_member_user = getattr(new_member, "user", None)
	member_user_id = getattr(new_member_user, "id", None)
	if member_user_id is not None:
		member_user_id = int(member_user_id)
	bot_user_id = await _get_bot_user_id(client)
	if not bot_user_id or member_user_id is None or member_user_id != bot_user_id:
		return

	channel_id = int(getattr(chat, "id", 0) or 0)
	old_member = getattr(update, "old_chat_member", None)
	old_status = str(getattr(old_member, "status", "") or "").lower()
	new_status = str(getattr(new_member, "status", "") or "").lower()

	admin_statuses = {"administrator", "creator", "owner"}

	# Bot added or promoted: do nothing. Registration is handled by the join flow.
	if new_status in admin_statuses:
		return

	# Only react to removals or demotions.
	should_cleanup = new_status in {"kicked", "left"} or (old_status in admin_statuses and new_status not in admin_statuses)
	if not should_cleanup:
		return

	channel_doc = await channels_collection.find_one_and_delete(
		{"channel_id": channel_id},
		{"_id": 0},
	)
	if not channel_doc:
		return

	try:
		await _cleanup_channel_state(client, chat, channel_doc)
	except Exception:
		logger.warning("[LIFECYCLE] channel=%s action=cleanup result=failed", channel_id, exc_info=True)
		return

	# On demotion (admin -> non-admin), bot still remains in chat as member.
	# Explicitly leave so ownership/control lists don't retain a non-admin chat.
	if old_status in admin_statuses and new_status not in {"kicked", "left"}:
		try:
			await client.leave_chat(channel_id)
		except Exception:
			pass
