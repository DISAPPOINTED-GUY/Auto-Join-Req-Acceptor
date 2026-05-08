from armada.__init__ import LOG_GRP_ID, bot, logger
from armada.database.channels import get_channel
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
		new_member_user = getattr(new_member, "user", None)
		new_status = str(getattr(new_member, "status", "")).lower()

		me = await client.get_me()
		if not new_member_user or int(getattr(new_member_user, "id", 0)) != int(me.id):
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
