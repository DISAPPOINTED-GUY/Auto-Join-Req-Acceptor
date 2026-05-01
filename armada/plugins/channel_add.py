from armada.__init__ import InlineKeyboardButton, InlineKeyboardMarkup, bot, filters, logger
from armada.database.active_users import add_channel
from armada.database.pending_channels import (
	delete_pending_channel,
	get_pending_channel,
	upsert_pending_channel,
)
from armada.database.system import increment_total_channels, increment_total_groups
from armada.utils.access_gate import enforce_access
from armada.utils.auth import is_active_user
from armada.utils.channel_logger import log_channel_initial
from armada.utils.channel_utils import cache_channel_title_if_missing
from armada.utils.force_sub import check_force_sub, get_invite_links


def _channel_link_from_chat(chat) -> str:
	username = getattr(chat, "username", None)
	if username:
		return f"https://t.me/{username}"
	return str(getattr(chat, "id", "unknown_channel"))


async def _activation_markup(client, channel_id: int) -> InlineKeyboardMarkup:
	buttons = []
	links = await get_invite_links(client)
	for title, url in links:
		buttons.append([InlineKeyboardButton(f"📢 Join {title}", url=url)])

	buttons.append([InlineKeyboardButton("✅ Verify", callback_data=f"activate:verify:{channel_id}")])
	return InlineKeyboardMarkup(buttons)


@bot.on_chat_member_updated()
async def channel_add_handler(client, update):
	try:
		chat = getattr(update, "chat", None)
		from_user = getattr(update, "from_user", None)
		old_status = str(getattr(getattr(update, "old_chat_member", None), "status", "")).lower()
		new_status = str(getattr(getattr(update, "new_chat_member", None), "status", "")).lower()
		chat_type = str(getattr(chat, "type", "")).lower() or None

		if not chat or not from_user:
			return

		if str(getattr(chat, "type", "")).lower() not in {"channel", "supergroup"}:
			return

		if new_status not in {"administrator", "creator", "owner"}:
			return

		# Ignore no-op updates where bot was already admin.
		if old_status in {"administrator", "creator", "owner"}:
			return

		owner_id = int(from_user.id)
		channel_id = int(chat.id)
		channel_link = _channel_link_from_chat(chat)
		channel_title = getattr(chat, "title", None)
		channel_username = getattr(chat, "username", None)

		# Ignore non-admin actors for safety even though add actions usually require admin rights.
		member = await client.get_chat_member(channel_id, owner_id)
		member_status = str(getattr(member, "status", "")).lower()
		if member_status not in {"administrator", "creator", "owner"}:
			return

		if await is_active_user(owner_id):
			await add_channel(owner_id, channel_id, channel_link, channel_title=channel_title, channel_username=channel_username)
			if not str(channel_title or "").strip():
				channel_title = await cache_channel_title_if_missing(client, owner_id, channel_id, fallback_name=channel_title)
			await log_channel_initial(
				client,
				channel_id,
				owner_id,
				channel_link,
				channel_title=channel_title,
				channel_username=channel_username,
				chat_type=chat_type,
			)
			# Increment channel or group count
			try:
				if chat_type and str(chat_type).lower() in {"group", "supergroup"}:
					await increment_total_groups()
				else:
					await increment_total_channels()
			except Exception as exc:
				logger.warning("Failed to increment channel/group count: %s", exc)
			return

		await upsert_pending_channel(
			owner_id,
			channel_id,
			channel_link=channel_link,
			channel_title=channel_title,
			channel_username=channel_username,
			chat_type=chat_type,
		)
		markup = await _activation_markup(client, channel_id)
		await client.send_message(
			owner_id,
			"⚠️ **Activation Required**\n\n"
			"To activate this bot for your channel:\n\n"
			"👉 Join the required channels below\n"
			"✅ Then click **Verify**",
			reply_markup=markup,
		)
	except Exception as exc:
		logger.warning("channel_add_handler failed: %s", exc)


@bot.on_callback_query(filters.regex(r"^activate:verify:-?\d+$"))
async def verify_activation_callback(client, callback_query):
	if not await enforce_access(client, callback_query):
		return

	user = getattr(callback_query, "from_user", None)
	if not user:
		return

	parts = str(callback_query.data).split(":")
	channel_id = int(parts[-1])
	user_id = int(user.id)
	pending_info = await get_pending_channel(user_id, channel_id)

	if not pending_info:
		await callback_query.answer("No pending activation for this channel.", show_alert=True)
		return

	passed = await check_force_sub(client, user_id)
	if not passed:
		await callback_query.answer("Join required channels first, then verify again.", show_alert=True)
		return

	channel_link = pending_info.get("channel_link") or pending_info.get("link")
	channel_title = pending_info.get("channel_title")
	channel_username = pending_info.get("channel_username")
	chat_type = pending_info.get("chat_type")
	if not channel_link:
		channel_link = str(channel_id)
	await add_channel(
		user_id,
		channel_id,
		channel_link,
		channel_title=pending_info.get("channel_title"),
		channel_username=pending_info.get("channel_username"),
	)
	await log_channel_initial(
		client,
		channel_id,
		user_id,
		channel_link,
		channel_title=channel_title,
		channel_username=channel_username,
		chat_type=chat_type,
	)
	# Increment channel or group count
	try:
		if chat_type and str(chat_type).lower() in {"group", "supergroup"}:
			await increment_total_groups()
		else:
			await increment_total_channels()
	except Exception as exc:
		logger.warning("Failed to increment channel/group count: %s", exc)
	await delete_pending_channel(user_id, channel_id)
	await callback_query.message.reply("✅ System Activated")
	await callback_query.answer("Verified")
