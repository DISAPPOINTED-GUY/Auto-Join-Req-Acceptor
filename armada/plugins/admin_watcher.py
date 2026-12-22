import asyncio

from armada.__init__ import LOG_GRP_ID, bot, logger
from armada.database.channels import get_channel


_BOT_USER_ID: int | None = None
_BOT_USER_ID_LOCK = asyncio.Lock()


def _status_text(member) -> str:
	raw = getattr(member, "status", None)
	value = getattr(raw, "value", raw)
	return str(value or "").lower()


def _chat_type_text(chat) -> str:
	raw = getattr(chat, "type", None)
	value = getattr(raw, "value", raw)
	return str(value or "").lower()


async def _get_bot_user_id(client) -> int | None:
	global _BOT_USER_ID
	if _BOT_USER_ID:
		return _BOT_USER_ID
	async with _BOT_USER_ID_LOCK:
		if _BOT_USER_ID:
			return _BOT_USER_ID
		try:
			me = await client.get_me()
			_BOT_USER_ID = int(me.id)
		except Exception:
			return None
	return _BOT_USER_ID


@bot.on_chat_member_updated()
async def admin_loss_watcher(client, update):
	try:
		chat = getattr(update, "chat", None)
		if not chat:
			return

		chat_type = _chat_type_text(chat)
		if chat_type not in {"channel", "supergroup"}:
			return

		new_member = getattr(update, "new_chat_member", None)
		new_member_user = getattr(new_member, "user", None)
		new_status = _status_text(new_member)
		member_user_id = int(getattr(new_member_user, "id", 0)) if new_member_user else 0
		logger.info(
			"[ADMIN_WATCHER_DEBUG] stage=update_received chat=%s status=%s",
			getattr(chat, "id", None),
			new_status,
		)

		bot_user_id = await _get_bot_user_id(client)
		if not bot_user_id or member_user_id != int(bot_user_id):
			return

		if new_status in {"administrator", "creator", "owner"}:
			return

		channel_id = int(chat.id)
		channel_doc = await get_channel(channel_id)
		if not channel_doc:
			return

		owner_id = channel_doc.get("owner_id")
		if owner_id is None:
			return

		try:
			await client.send_message(
				LOG_GRP_ID,
				"⚠️ BOT REMOVED FROM CHANNEL\n\n"
				f"🔗 {channel_doc.get('link') or str(channel_id)}\n"
				f"👤 Owner: {int(owner_id)}",
			)
		except Exception as log_exc:
			logger.warning("admin_loss_watcher log failed for channel %s: %s", channel_id, log_exc)
	except Exception as exc:
		logger.warning("admin_loss_watcher failed: %s", exc)
