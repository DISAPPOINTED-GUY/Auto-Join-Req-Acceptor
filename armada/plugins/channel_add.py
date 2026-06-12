import asyncio

from armada.__init__ import InlineKeyboardButton, InlineKeyboardMarkup, bot, filters, logger
from armada.database.active_users import add_channel
from armada.database.channels import ensure_channel_record, get_channel
from armada.database.pending_channels import (
	delete_pending_channel,
	get_pending_channel,
	upsert_pending_channel,
)
from armada.database.system import (
	increment_total_channels,
	increment_total_groups,
)
from armada.utils.access_gate import enforce_access
from armada.utils.auth import is_active_user
from armada.utils.channel_logger import log_channel_initial
from armada.utils.channel_reconcile import ensure_reconcile_worker, transition_channel_to_active
from armada.utils.channel_utils import cache_channel_title_if_missing, resolve_owner_id
from armada.utils.channel_notifications import send_operational_onboarding_notice, send_operational_restoration_notice
from armada.utils.message_safe import safe_send_message
from armada.utils.force_sub import check_force_sub, get_invite_links
from armada.utils.ui_transition import pulse_ui


_BOT_USER_ID: int | None = None
_BOT_USER_ID_LOCK = asyncio.Lock()


def _status_text(member) -> str:
	raw = getattr(member, "status", None)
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
		await ensure_reconcile_worker(client)
		chat = getattr(update, "chat", None)
		from_user = getattr(update, "from_user", None)
		old_chat_member = getattr(update, "old_chat_member", None)
		new_chat_member = getattr(update, "new_chat_member", None)
		old_status = _status_text(old_chat_member)
		new_status = _status_text(new_chat_member)
		chat_type = str(getattr(chat, "type", "")).lower() or None
		logger.info(
			"[CHANNEL_ADD_DEBUG] stage=update_received chat=%s old_status=%s new_status=%s",
			getattr(chat, "id", None),
			old_status,
			new_status,
		)

		if not chat or not from_user:
			return

		if str(getattr(chat, "type", "")).lower() not in {"channel", "supergroup"}:
			return

		channel_id = int(chat.id)

		# Ignore bot removal/demotion here.
		# Dedicated cleanup (remove channel, decrement counters, owner notify) is
		# handled centrally by lifecycle_watcher via my_chat_member updates.
		new_member_user = getattr(new_chat_member, "user", None)
		bot_user_id = await _get_bot_user_id(client)
		if (
			bot_user_id
			and new_member_user
			and int(new_member_user.id) == bot_user_id
			and old_status in {"administrator", "creator", "owner"}
			and new_status not in {"administrator", "creator", "owner"}
		):
			return

		if new_status not in {"administrator", "creator", "owner"}:
			return

		# Ignore no-op updates where bot was already admin.
		if old_status in {"administrator", "creator", "owner"}:
			return

		channel_link = _channel_link_from_chat(chat)
		channel_title = getattr(chat, "title", None)
		channel_username = getattr(chat, "username", None)
		channel_doc = await get_channel(channel_id)
		canonical_owner_id = await resolve_owner_id(channel_id)
		if canonical_owner_id is None:
			if channel_doc is None:
				canonical_owner_id = int(from_user.id)
			else:
				logger.warning("[CHANNEL_ADD] channel=%s action=resolve_owner result=failed", channel_id)
				return
		owner_id = int(canonical_owner_id)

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
			channel_doc = await get_channel(channel_id)
			lifecycle_state = str(((channel_doc or {}).get("lifecycle") or {}).get("state") or "").lower()
			channel_display_name = channel_title or (f"@{channel_username}" if channel_username else None) or getattr(chat, "title", None) or "this channel/group"
			try:
				await transition_channel_to_active(channel_id, reason="bot_admin_access_restored")
			except Exception:
				logger.warning("[CHANNEL_STATE] channel=%s action=restore_active result=failed", channel_id, exc_info=True)
			# Send onboarding/restoration notification only once using DB-claimed notice state.
			try:
				if lifecycle_state in {"phantom", "ghosted"}:
					await send_operational_restoration_notice(client, channel_id, owner_id, channel_display_name)
				else:
					await send_operational_onboarding_notice(client, channel_id, owner_id, channel_display_name)
			except Exception:
				# Non-fatal: log at debug/info elsewhere if needed
				pass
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

	await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.45)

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
	channel_doc = await get_channel(channel_id)
	lifecycle_state = str(((channel_doc or {}).get("lifecycle") or {}).get("state") or "").lower()
	channel_display_name = channel_title or (f"@{channel_username}" if channel_username else None) or f"Channel {channel_id}"
	try:
		if lifecycle_state in {"phantom", "ghosted"}:
			await send_operational_restoration_notice(client, channel_id, user_id, channel_display_name)
		else:
			await send_operational_onboarding_notice(client, channel_id, user_id, channel_display_name)
	except Exception:
		pass
	await delete_pending_channel(user_id, channel_id)
	await callback_query.message.reply("✅ System Activated")
	await callback_query.answer("Verified")
