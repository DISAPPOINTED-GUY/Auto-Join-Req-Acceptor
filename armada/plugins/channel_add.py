from armada.__init__ import InlineKeyboardButton, InlineKeyboardMarkup, bot, filters, logger
from armada.database.active_users import add_channel, is_active_user
from armada.utils.channel_logger import log_channel_initial
from armada.utils.force_sub import check_force_sub, get_invite_links


PENDING_CHANNEL_ACTIVATION = {}


def _channel_link_from_chat(chat) -> str:
	username = getattr(chat, "username", None)
	if username:
		return f"https://t.me/{username}"
	return str(getattr(chat, "id", "unknown_channel"))


async def _activation_markup(client, channel_id: int) -> InlineKeyboardMarkup:
	buttons = []
	links = await get_invite_links(client)
	for link in links:
		buttons.append([InlineKeyboardButton("Join Required Channel", url=link)])

	buttons.append([InlineKeyboardButton("Verify ✓", callback_data=f"activate:verify:{channel_id}")])
	return InlineKeyboardMarkup(buttons)


@bot.on_my_chat_member()
async def channel_add_handler(client, chat_member_updated):
	try:
		chat = getattr(chat_member_updated, "chat", None)
		from_user = getattr(chat_member_updated, "from_user", None)
		old_status = str(getattr(getattr(chat_member_updated, "old_chat_member", None), "status", "")).lower()
		new_status = str(getattr(getattr(chat_member_updated, "new_chat_member", None), "status", "")).lower()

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

		# Ignore non-admin actors for safety even though add actions usually require admin rights.
		member = await client.get_chat_member(channel_id, owner_id)
		member_status = str(getattr(member, "status", "")).lower()
		if member_status not in {"administrator", "creator", "owner"}:
			return

		if await is_active_user(owner_id):
			await add_channel(owner_id, channel_id, channel_link)
			await log_channel_initial(client, channel_id, owner_id, channel_link)
			return

		PENDING_CHANNEL_ACTIVATION[(owner_id, channel_id)] = channel_link
		markup = await _activation_markup(client, channel_id)
		await client.send_message(
			owner_id,
			"⚠️ Activation Required\n\nTo use this bot:\n→ Join required channels\n→ Click verify",
			reply_markup=markup,
		)
	except Exception as exc:
		logger.warning("channel_add_handler failed: %s", exc)


@bot.on_callback_query(filters.regex(r"^activate:verify:-?\d+$"))
async def verify_activation_callback(client, callback_query):
	user = getattr(callback_query, "from_user", None)
	if not user:
		return

	parts = str(callback_query.data).split(":")
	channel_id = int(parts[-1])
	user_id = int(user.id)
	pending_key = (user_id, channel_id)

	if pending_key not in PENDING_CHANNEL_ACTIVATION:
		await callback_query.answer("No pending activation for this channel.", show_alert=True)
		return

	passed = await check_force_sub(client, user_id)
	if not passed:
		await callback_query.answer("Join required channels first, then verify again.", show_alert=True)
		return

	channel_link = PENDING_CHANNEL_ACTIVATION.pop(pending_key)
	await add_channel(user_id, channel_id, channel_link)
	await log_channel_initial(client, channel_id, user_id, channel_link)
	await callback_query.message.reply("✅ System Activated")
	await callback_query.answer("Verified")
