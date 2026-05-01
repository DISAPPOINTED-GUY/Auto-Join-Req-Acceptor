from armada.__init__ import LOG_GRP_ID, bot, logger
from armada.database.channels import get_channel
from armada.database.system import decrement_total_channels, decrement_total_groups
from armada.utils.cleanup import cleanup_on_admin_loss


def _channel_link(chat, fallback: str) -> str:
	username = getattr(chat, "username", None)
	if username:
		return f"https://t.me/{username}"
	return fallback


@bot.on_chat_member_updated()
async def admin_loss_watcher(client, update):
	try:
		chat = getattr(update, "chat", None)
		if not chat:
			return

		chat_type = str(getattr(chat, "type", "")).lower()
		if chat_type not in {"channel", "supergroup"}:
			return

		new_member = getattr(update, "new_chat_member", None)
		new_status = str(getattr(new_member, "status", "")).lower()

		if new_status in {"administrator", "creator", "owner"}:
			return

		channel_id = int(chat.id)
		channel_doc = await get_channel(channel_id)
		if not channel_doc:
			return

		owner_id = channel_doc.get("owner_id")
		if owner_id is None:
			return

		await cleanup_on_admin_loss(int(owner_id), channel_id)

		# Decrement channel or group count
		try:
			if chat_type and str(chat_type).lower() in {"group", "supergroup"}:
				await decrement_total_groups()
			else:
				await decrement_total_channels()
		except Exception as exc:
			logger.warning("Failed to decrement channel/group count: %s", exc)

		channel_link = channel_doc.get("link") or _channel_link(chat, str(channel_id))
		try:
			await client.send_message(
				LOG_GRP_ID,
				"⚠️ BOT REMOVED FROM CHANNEL\n\n"
				f"🔗 {channel_link}\n"
				f"👤 Owner: {int(owner_id)}",
			)
		except Exception as log_exc:
			logger.warning("admin_loss_watcher log failed for channel %s: %s", channel_id, log_exc)
	except Exception as exc:
		logger.warning("admin_loss_watcher failed: %s", exc)
