import asyncio

from armada.__init__ import InlineKeyboardButton, InlineKeyboardMarkup, bot, filters, logger
from armada.database.active_users import add_channel
from armada.database.channels import get_channel, ensure_channel_record
from armada.database.pending_channels import (
	delete_pending_channel,
	get_pending_channel,
	upsert_pending_channel,
)
from armada.database.system import (
	increment_total_channels,
	increment_total_groups,
	decrement_total_channels,
	decrement_total_groups,
)
from armada.utils.access_gate import enforce_access
from armada.utils.auth import is_active_user
from armada.utils.channel_logger import log_channel_initial
from armada.utils.channel_utils import cache_channel_title_if_missing
from armada.utils.force_sub import check_force_sub, get_invite_links


_BOT_USER_ID: int | None = None
_BOT_USER_ID_LOCK = asyncio.Lock()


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
		old_chat_member = getattr(update, "old_chat_member", None)
		new_chat_member = getattr(update, "new_chat_member", None)
		old_status = str(getattr(old_chat_member, "status", "")).lower()
		new_status = str(getattr(new_chat_member, "status", "")).lower()
		chat_type = str(getattr(chat, "type", "")).lower() or None

		if not chat or not from_user:
			return

		if str(getattr(chat, "type", "")).lower() not in {"channel", "supergroup"}:
			return

		channel_id = int(chat.id)

		# ── Bot removal / demotion ──────────────────────────────────────────────
		# Detect when the bot itself is removed or demoted and decrement the
		# global channel/group count so stats stay accurate.
		new_member_user = getattr(new_chat_member, "user", None)
		bot_user_id = await _get_bot_user_id(client)
		if (
			bot_user_id
			and new_member_user
			and int(new_member_user.id) == bot_user_id
			and old_status in {"administrator", "creator", "owner"}
			and new_status not in {"administrator", "creator", "owner"}
		):
			ch_doc = await get_channel(channel_id)
			if ch_doc:
				stored_type = str(ch_doc.get("chat_type", "channel")).lower()
				try:
					if stored_type in {"group", "supergroup"}:
						await decrement_total_groups()
					else:
						await decrement_total_channels()
					logger.info("[CHANNEL_REMOVE] channel=%s type=%s action=decrement_count", channel_id, stored_type)
				except Exception as exc:
					logger.warning("Failed to decrement channel/group count on bot removal: %s", exc)
			return
		# ───────────────────────────────────────────────────────────────────────

		if new_status not in {"administrator", "creator", "owner"}:
			return

		# Ignore no-op updates where bot was already admin.
		if old_status in {"administrator", "creator", "owner"}:
			return

		owner_id = int(from_user.id)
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
			# Increment global count only for channels that are new to the DB.
			# ensure_channel_record returns True when the document was just created,
			# preventing double-counting on bot re-adds.
			try:
				is_new = await ensure_channel_record(
					channel_id,
					owner_id=owner_id,
					link=channel_link,
					channel_title=channel_title,
					channel_username=channel_username,
					chat_type=chat_type,
				)
				if is_new:
					if chat_type and str(chat_type).lower() in {"group", "supergroup"}:
						await increment_total_groups()
					else:
						await increment_total_channels()
			except Exception as exc:
				logger.warning("Failed to update channel record / increment count: %s", exc)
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
	# Increment global count only if this channel is brand-new to the DB.
	try:
		is_new = await ensure_channel_record(
			channel_id,
			owner_id=user_id,
			link=channel_link,
			channel_title=channel_title,
			channel_username=channel_username,
			chat_type=chat_type,
		)
		if is_new:
			if chat_type and str(chat_type).lower() in {"group", "supergroup"}:
				await increment_total_groups()
			else:
				await increment_total_channels()
	except Exception as exc:
		logger.warning("Failed to update channel record / increment count: %s", exc)
	await delete_pending_channel(user_id, channel_id)
	await callback_query.message.reply("✅ System Activated")
	await callback_query.answer("Verified")
