import asyncio

from armada.__init__ import EMPERORS, FORCE_SUB_CHANNELS, InlineKeyboardButton, InlineKeyboardMarkup, active_users_collection, bot, logger, users_collection, channels_collection
from armada.database.active_users import add_channel, increment_accept
from armada.database.dm_dedupe import should_send_dm
from armada.database.messaged_users import add_messaged_user, is_messaged_user
from armada.database.pending_messaged_users import add_pending_messaged_user
from armada.database.channels import increment_channel_accept_count, ensure_channel_record, claim_operational_restore, mark_operational_restore_complete, clear_operational_restore_claim, has_stale_operational_restore_claim, cache_operational_invite_link, get_operational_invite_link
from armada.database.system import increment_total_accepted, increment_total_channels, increment_total_groups
from armada.database.pending_paused import add_pending_user
from pyrogram import filters
from armada.database.user_channels import get_user_channels
from armada.utils.auth import is_active_user
from armada.utils.channel_logger import check_and_log_milestone
from armada.utils.channel_notifications import send_operational_onboarding_notice, send_operational_restoration_notice
from armada.utils.channel_utils import cache_channel_title_if_missing
from armada.utils.force_sub import check_force_sub, send_force_sub_owner_pause_notice, reset_owner_force_sub_notified
from armada.utils.channel_reconcile import ensure_reconcile_worker, restore_operational_truth, PHANTOM_STATE, GHOSTED_STATE
from armada.utils.message_safe import safe_send_message
from armada.plugins.start import send_start_ui
from pyrogram.errors import PeerIdInvalid


_BOT_USERNAME = None
_BOT_USERNAME_LOCK = asyncio.Lock()

# In-process dedupe set to prevent concurrent duplicate handling of the same
# (channel_id, user_id) pair. This prevents retries/races within the same
# process. Protected by `_PROCESSING_LOCK`.
_PROCESSING: set[str] = set()
_PROCESSING_LOCK = asyncio.Lock()

# In-process dedupe for restoration to avoid concurrent duplicate restores
_RESTORING: set[int] = set()
_RESTORE_LOCK = asyncio.Lock()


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

	bot_cstart_url = f"https://t.me/{bot_username}?startchannel=Cyberlegends_Network&admin=invite_users+promote_members+ban_users"
	bot_gstart_url = f"https://t.me/{bot_username}?startgroup=Cyberlegends_Network&admin=invite_users+promote_members+ban_users"
	return InlineKeyboardMarkup(
		[
			[InlineKeyboardButton("➕ Add Me To Channel", url=bot_cstart_url)],
			[InlineKeyboardButton("➕ Add Me To Group", url=bot_gstart_url)],
		]
	)


async def _resolve_canonical_owner_id(channel_id: int, request):
	"""Resolve the canonical owner for an existing channel first.

	Only fall back to invite metadata when the channel is completely unknown.
	"""
	channel_doc = await channels_collection.find_one(
		{"channel_id": int(channel_id)},
		{"_id": 0, "owner_id": 1},
	)
	if channel_doc is not None:
		owner_id = channel_doc.get("owner_id")
		if owner_id is not None:
			return int(owner_id)

		# Existing channel with missing owner_id: try current active-users mapping,
		# but do not mutate ownership truth from runtime traffic.
		active_user_doc = await active_users_collection.find_one(
			{"channels": {"$elemMatch": {"channel_id": int(channel_id)}}},
			{"_id": 0, "user_id": 1},
		)
		if active_user_doc and active_user_doc.get("user_id") is not None:
			return int(active_user_doc["user_id"])
		return None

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


async def _maybe_operational_restore(client, channel_id: int) -> bool:
	"""Idempotent, in-process guarded attempt to restore ACTIVE lifecycle
	when the channel is currently PHANTOM or GHOSTED and we have operational
	proof (called only after a successful join-request processing).
	
	Implements stale-claim recovery: if a prior claim attempt crashed before
	completion, the 5-minute timeout allows automatic reclaim without requiring
	admin intervention.
	"""
	try:
		async with _RESTORE_LOCK:
			if int(channel_id) in _RESTORING:
				return False
			_RESTORING.add(int(channel_id))

		# Detect stale claim for optional monitoring
		had_stale_claim = await has_stale_operational_restore_claim(int(channel_id))

		claimed = await claim_operational_restore(channel_id)
		if not claimed:
			return False

		try:
			await restore_operational_truth(channel_id, reason="joinreq_operational_restore")
			await mark_operational_restore_complete(channel_id)
			
			# Log stale claim recovery for operational visibility
			if had_stale_claim:
				logger.info("[LIFECYCLE] channel=%s action=recover_stale_restore_claim result=success", channel_id)
			
			logger.info("[JOIN_REQ_RESTORE] channel=%s action=restored result=success", channel_id)
			return True
		except Exception:
			await clear_operational_restore_claim(channel_id)
			logger.warning("[JOIN_REQ_RESTORE] channel=%s action=restored result=failed", channel_id, exc_info=True)
			return False
	finally:
		try:
			async with _RESTORE_LOCK:
				_RESTORING.discard(int(channel_id))
		except Exception:
			pass


@bot.on_chat_join_request()
async def join_request_handler(client, request):
	try:
		await ensure_reconcile_worker(client)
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

		# Intercept join requests for force sub channels
		if channel_id in FORCE_SUB_CHANNELS:
			from datetime import datetime, timezone
			from armada.__init__ import async_db
			fsub_join_req_collection = async_db['fsub_join_req']
			await fsub_join_req_collection.update_one(
				{"user_id": int(user_id), "channel_id": int(channel_id)},
				{
					"$set": {
						"requested_at": datetime.now(timezone.utc)
					}
				},
				upsert=True
			)
			logger.info("[FSUB_JOIN_REQ] Saved join request for user %s to force sub channel %s", user_id, channel_id)
			return
		# Prevent duplicate concurrent processing in this process.
		processing_key = f"{channel_id}:{user_id}"
		async with _PROCESSING_LOCK:
			if processing_key in _PROCESSING:
				return
			_PROCESSING.add(processing_key)
		chat = getattr(request, "chat", None)
		channel_name, channel_link = _extract_channel_metadata(chat, request)

		owner_id = await _resolve_canonical_owner_id(channel_id, request)
		link = channel_link

		# Quick membership check: if the requester is already a member of the
		# channel, skip further processing. This guards against Telegram retry
		# delivering the same join request after approval.
		try:
			member = await client.get_chat_member(channel_id, user_id)
			raw_member_status = getattr(member, "status", None)
			member_status_value = getattr(raw_member_status, "value", raw_member_status)
			member_status = str(member_status_value or "").lower()
			if member_status in {"member", "administrator", "creator"}:
				async with _PROCESSING_LOCK:
					_PROCESSING.discard(processing_key)
				return
		except Exception:
			# If we can't determine membership, continue handling normally.
			pass

		# Track whether this channel record was newly created. We'll call
		# `ensure_channel_record` early so stats are consistent and then reuse
		# the result later to avoid double increments.
		channel_is_new: bool | None = None

		if owner_id is None:
			logger.warning("[JOIN_REQ] user=%s channel=%s action=resolve_owner result=failed", user_id, channel_id)
			return

		channels = await get_user_channels(owner_id)
		channel_entry = next(
			(ch for ch in channels if int(ch.get("channel_id", 0)) == channel_id),
			None,
		)

		# Register unknown channels immediately so state routing can continue.
		if channel_entry is None:
			await add_channel(
				owner_id,
				channel_id,
				link or str(channel_id),
				channel_title=channel_name if channel_name != "this channel/group" else None,
				channel_username=getattr(chat, "username", None),
			)
			channel_entry = {"status": "active"}

		# Ensure the global channel record exists (self-healing). Call this
		# before any branching so stats/metrics are consistent. `ensure_channel_record`
		# is idempotent and returns True only when the document was inserted.
		try:
			channel_is_new = await ensure_channel_record(
				channel_id,
				owner_id=owner_id,
				link=link,
				channel_title=channel_name if channel_name != "this channel/group" else None,
				channel_username=getattr(chat, "username", None),
				chat_type=(str(getattr(chat, "type", "")).lower() or None),
			)
			if channel_is_new:
				try:
					chat_type_str_tmp = str(getattr(chat, "type", "")).lower()
					if chat_type_str_tmp in {"group", "supergroup"}:
						await increment_total_groups()
					else:
						await increment_total_channels()
				except Exception:
					logger.warning("[JOIN_REQ] channel=%s action=increment_global result=failed", channel_id, exc_info=True)
		except Exception:
			# If channel upsert fails, log minimally and continue — do not abort join flow.
			logger.warning("[JOIN_REQ] channel=%s action=ensure_channel_record result=failed", channel_id, exc_info=True)

		is_active = await is_active_user(owner_id)
		if not is_active:
			logger.warning("[JOIN_REQ] user=%s channel=%s owner=%s action=check_active result=inactive", user_id, channel_id, owner_id)
			return

		# Force-sub gate: if the channel owner hasn't joined the required channels,
		# treat this channel as paused (queue the request) and notify the owner.
		if (
			FORCE_SUB_CHANNELS
			and owner_id not in EMPERORS
			and not await check_force_sub(client, owner_id)
		):
			logger.warning("JOIN_REQUEST: user=%s channel=%s paused=%s", user_id, channel_id, True)
			await add_pending_user(channel_id, user_id)
			logger.warning("PENDING ADD: user=%s channel=%s", user_id, channel_id)
			logger.info("[FORCE_SUB_PAUSE] user=%s channel=%s owner=%s action=queue", user_id, channel_id, owner_id)
			send_start = await should_send_dm(user_id, channel_id, window_seconds=45)
			if send_start:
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
						f"**Hey!\n\nI am Auto Join Request Acceptor Bot**\n"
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
				wait_text = f"Hello🎈 {_pause_first_name}!\n⏳ Your request to **{_pause_channel_text}** is being processed.\nPlease wait for admin approval. ✅"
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
			async with _PROCESSING_LOCK:
				_PROCESSING.discard(processing_key)
			return

		# Force-sub gate passed: reset owner notification state so the next
		# failure (after recovery) triggers a fresh notice.
		try:
			await reset_owner_force_sub_notified(owner_id)
		except Exception:
			logger.warning("[JOIN_REQ] owner=%s action=reset_force_sub_notified result=failed", owner_id, exc_info=True)

		stored_title = str((channel_entry or {}).get("channel_title") or "").strip()
		if not stored_title:
			channel_name = await cache_channel_title_if_missing(
				client,
				owner_id,
				channel_id,
				fallback_name=channel_name if channel_name != "this channel/group" else None,
			)

		status = str(channel_entry.get("status", "active")).lower()
		pre_approval_restore_done = False
		try:
			channel_doc = await channels_collection.find_one({"channel_id": channel_id}, {"_id": 0})
			lifecycle_state = str(((channel_doc or {}).get("lifecycle") or {}).get("state") or "").lower()
			if status == "active" and lifecycle_state in {PHANTOM_STATE, GHOSTED_STATE}:
				pre_approval_restore_done = await _maybe_operational_restore(client, channel_id)
				logger.info(
					"[JOIN_REQ] channel=%s action=pre_approval_operational_restore result=%s state=%s",
					channel_id,
					"success" if pre_approval_restore_done else "skipped",
					lifecycle_state,
				)
		except Exception:
			logger.warning("[JOIN_REQ] channel=%s action=pre_approval_operational_restore result=failed", channel_id, exc_info=True)
		paused = status != "active"
		logger.warning("JOIN_REQUEST: user=%s channel=%s paused=%s", user_id, channel_id, paused)
		if status != "active":
			await add_pending_user(channel_id, user_id)
			logger.warning("PENDING ADD: user=%s channel=%s", user_id, channel_id)
			logger.info("[PAUSE_QUEUE] user=%s channel=%s action=store", user_id, channel_id)
			send_start = await should_send_dm(user_id, channel_id, window_seconds=45)
			if send_start:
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
						f"**Hey,I am Auto Join Request Acceptor Bot**\n"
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
				wait_text = f"Hello🎈 {_pause_first_name}!\n⏳ Your request to **{_pause_channel_text}** is being processed.\nPlease wait for admin approval. ✅"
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
			async with _PROCESSING_LOCK:
				_PROCESSING.discard(processing_key)
			return

		# Active flow: send start message first, then the acceptance DM.
		# Track DM/approval success flags so we only restore after operational proof.
		if await should_send_dm(user_id, channel_id, window_seconds=45):
			sent = False
			try:
				await _send_primary_message(lambda: send_start_ui(client, user_id))
			except Exception:
				logger.warning("[JOIN_REQ] user=%s channel=%s action=send_start_ui result=failed", user_id, channel_id, exc_info=True)
			try:
				logger.info("[JOIN_REQ] channel=%s action=approval_message_build stage=start", channel_id)
				cached_invite = None
				try:
					cached_invite = await get_operational_invite_link(channel_id)
					logger.info(
						"[JOIN_REQ] channel=%s action=get_operational_invite_link result=%s",
						channel_id,
						"hit" if cached_invite else "miss",
					)
				except Exception:
					logger.warning("[JOIN_REQ] channel=%s action=get_operational_invite_link result=failed", channel_id, exc_info=True)

				if not cached_invite:
					try:
						logger.info("[JOIN_REQ] channel=%s action=approval_message_build stage=invite_refresh", channel_id)
						invite = await client.create_chat_invite_link(channel_id, creates_join_request=True)
						if invite and getattr(invite, "creates_join_request", False):
							invite_url = getattr(invite, "invite_link", None)
							if invite_url:
								cached_invite = str(invite_url)
								await cache_operational_invite_link(channel_id, cached_invite)
								logger.info("[JOIN_REQ] channel=%s action=cache_operational_invite_link result=success", channel_id)
						else:
							logger.warning("[JOIN_REQ] channel=%s action=approval_message_build result=unsafe_invite_ignored", channel_id)
					except Exception:
						logger.warning("[JOIN_REQ] channel=%s action=create_chat_invite_link result=failed", channel_id, exc_info=True)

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
				
				approval_text = (
					f"**Hello🎈, {first_name}!**\n\n"
					f"✅ You were accepted into **{channel_text}**"
				)

				approval_kwargs = {}
				view_button_enabled = False
				if cached_invite:
					try:
						bot_username = await _get_bot_username(client)
						if bot_username:
							view_channel_url = f"https://t.me/{bot_username}?start=channel_{channel_id}"
							approval_kwargs["reply_markup"] = InlineKeyboardMarkup(
								[[InlineKeyboardButton("🚀 View Channel", url=view_channel_url)]]
							)
							view_button_enabled = True
							logger.info("[JOIN_REQ] channel=%s action=approval_button_build result=success", channel_id)
						else:
							logger.warning("[JOIN_REQ] channel=%s action=approval_button_build result=bot_username_missing", channel_id)
					except Exception:
						logger.warning("[JOIN_REQ] channel=%s action=approval_button_build result=failed", channel_id, exc_info=True)

				logger.info(
					"[JOIN_REQ] channel=%s action=approval_message_send stage=attempt button=%s",
					channel_id,
					view_button_enabled,
				)
				try:
					sent = bool(await safe_send_message(client, user_id, approval_text, **approval_kwargs))
					logger.info(
						"[JOIN_REQ] channel=%s action=approval_message_send result=success button=%s",
						channel_id,
						view_button_enabled,
					)
				except Exception:
					logger.warning(
						"[JOIN_REQ] channel=%s action=approval_message_send result=failed button=%s",
						channel_id,
						view_button_enabled,
						exc_info=True,
					)
					# Fallback to the original approval DM without any inline keyboard.
					sent = bool(await safe_send_message(client, user_id, approval_text))
					logger.info("[JOIN_REQ] channel=%s action=approval_message_send result=fallback_success", channel_id)
				
				if await _should_record_messaged_user(user_id):
					try:
						await _record_messaged_analytics_user(user_id)
					except Exception:
						logger.warning("Failed to record messaged user %s", user_id, exc_info=True)
				logger.info("[JOIN_REQ] user=%s channel=%s action=send_dm result=success", user_id, channel_id)
			except PeerIdInvalid:
				logger.warning("Failed to DM join requester %s for channel %s: PeerIdInvalid", user_id, channel_id)
			except Exception:
				logger.warning("Failed to DM join requester %s for channel %s", user_id, channel_id, exc_info=True)

		approved = False
		try:
			await client.approve_chat_join_request(channel_id, user_id)
			approved = True
		except Exception:
			# Approval failures are possible; log and continue to update stats
			logger.warning("[JOIN_REQ] user=%s channel=%s action=approve result=failed", user_id, channel_id, exc_info=True)

		try:
			await increment_accept(owner_id, channel_id)
		except Exception:
			logger.warning("[JOIN_REQ] owner=%s channel=%s action=increment_accept result=failed", owner_id, channel_id, exc_info=True)

		# `ensure_channel_record` was called earlier for self-healing. If for
		# any reason it wasn't, call it now and honor the return value for
		# single-time stats increments.
		if channel_is_new is None:
			try:
				chat_type_str = str(getattr(chat, "type", "")).lower()
				channel_is_new = await ensure_channel_record(
					channel_id,
					owner_id=owner_id,
					link=link,
					channel_title=channel_name if channel_name != "this channel/group" else None,
					channel_username=getattr(chat, "username", None),
					chat_type=chat_type_str or None,
				)
			except Exception:
				channel_is_new = False

		if channel_is_new:
			try:
				# Use the chat type we computed earlier when available.
				chat_type_str = str(getattr(chat, "type", "")).lower()
				if chat_type_str in {"group", "supergroup"}:
					await increment_total_groups()
				else:
					await increment_total_channels()
			except Exception as exc:
				logger.warning("[JOIN_REQ] channel=%s action=increment_global result=failed: %s", channel_id, exc)
			# Onboarding is intentionally re-used here as a once-per-channel
			# operational notice, so existing active channels also get the same
			# recovery/activation message after a successful approval.
		channel_total = await increment_channel_accept_count(channel_id)
		await increment_total_accepted()
		await check_and_log_milestone(client, owner_id, channel_id, accepted_count=channel_total)

		# Operational-proof restoration: only attempt after a successful proof
		# (approved OR DM dispatched). This avoids auto-resuming paused channels
		# and ensures we only restore when we actually have operational access.
		try:
			if (approved or primary_message_sent or (sent if 'sent' in locals() else False)) and not pre_approval_restore_done:
				restored = await _maybe_operational_restore(client, channel_id)
				if restored:
					channel_display_name = channel_name or (f"@{getattr(chat, 'username', None)}" if getattr(chat, 'username', None) else None) or "this channel/group"
					await send_operational_restoration_notice(client, channel_id, owner_id, channel_display_name)
				else:
					channel_display_name = channel_name or (f"@{getattr(chat, 'username', None)}" if getattr(chat, 'username', None) else None) or "this channel/group"
					await send_operational_onboarding_notice(client, channel_id, owner_id, channel_display_name)
		except Exception:
			logger.warning("[JOIN_REQ] channel=%s action=maybe_operational_restore result=failed", channel_id, exc_info=True)

		logger.info("[JOIN_REQ] user=%s channel=%s owner=%s action=approve result=success", user_id, channel_id, owner_id)
	except Exception as exc:
		logger.warning("[JOIN_REQ] action=handler result=error: %s", exc, exc_info=True)
		return
