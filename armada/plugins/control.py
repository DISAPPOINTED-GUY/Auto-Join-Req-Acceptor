from armada.utils.ui_transition import callback_action
from armada.__init__ import InlineKeyboardButton, InlineKeyboardMarkup, async_user_state_collection, bot, channels_collection, filters, logger
from armada.database.active_users import set_status as set_channel_status, get_user_notifications_enabled, get_channel_status
from armada.database.pending_paused import clear_channel as clear_pending_channel, get_pending_users, remove_pending_user
from armada.utils.channel_notifications import get_channel_notification, set_channel_notification
from armada.database.system import increment_total_accepted_by
from armada.database.user_channels import get_user_channels as get_user_channels_data
from armada.utils.access_gate import enforce_access
from armada.utils.channel_utils import can_control_channel, cache_channel_title_if_missing, get_channel_name, resolve_channel
from armada.utils.channel_reconcile import transition_channel_to_phantom
from armada.utils.force_sub import store_pending_force_sub_command
from armada.utils.moderation_runtime import (
	cancel_moderation_task,
	find_moderation_task,
	get_moderation_task,
	pause_moderation_task,
	prepare_accept_snapshot,
	resume_moderation_task,
	start_moderation_task,
	task_controls,
	task_summary_text,
)
from armada.utils.ui_builder import build_channel_keyboard
from armada.utils.ui_labels import BTN_BACK, BTN_CLOSE, BTN_SELECT_CHANNEL
from armada.utils.ui_transition import pulse_ui


_ACCEPT_STATE_INDEX_READY = False


def _split_args(message) -> list[str]:
	text = (getattr(message, "text", None) or "").strip()
	return text.split()


def _selection_text(action: str) -> str:
	return {
		"accept": "⌈ 📢 sᴇʟᴇᴄᴛ ᴀ ᴄʜᴀɴɴᴇʟ ғᴏʀ ᴛᴀʀɢᴇᴛᴇᴅ ᴀᴄᴄᴇᴘᴛ ⌋",
		"acceptall": "⌈ 📢 sᴇʟᴇᴄᴛ ᴀ ᴄʜᴀɴɴᴇʟ ᴛᴏ ᴀᴄᴄᴇᴘᴛ ᴀʟʟ ᴘᴇɴᴅɪɴɢ ʀᴇǫᴜᴇsᴛs ⌋",
		"pause": "⌈ 📢 sᴇʟᴇᴄᴛ ᴀ ᴄʜᴀɴɴᴇʟ ᴛᴏ ᴘᴀᴜsᴇ ᴊᴏɪɴ ʀᴇǫᴜᴇsᴛs ⌋",
		"resume": "⌈ 📢 sᴇʟᴇᴄᴛ ᴀ ᴄʜᴀɴɴᴇʟ ᴛᴏ ʀᴇsᴜᴍᴇ ᴊᴏɪɴ ʀᴇǫᴜᴇsᴛs ⌋",
	}.get(action, BTN_SELECT_CHANNEL)


def _display_channel_name(channel: dict, channel_id: int) -> str:
	channel_title = str(channel.get("channel_title") or "").strip()
	if channel_title:
		return channel_title

	# Prefer stored channel_username if available (display as @username)
	channel_username = str(channel.get("channel_username") or "").strip()
	if channel_username:
		return f"@{channel_username}" if not channel_username.startswith("@") else channel_username

	# Fallback to parsing channel_link if present
	channel_link = str(channel.get("channel_link") or "").strip()
	if channel_link:
		clean_link = channel_link.split("?", 1)[0].split("#", 1)[0].rstrip("/")
		if "/" in clean_link:
			last_part = clean_link.rsplit("/", 1)[-1].strip()
			if last_part:
				return last_part

	# Never expose raw IDs; use generic label when nothing readable is available
	return "Channel"


async def _safe_update_message(client, message, text: str, reply_markup=None):
	try:
		await message.edit_text(text, reply_markup=reply_markup)
		return message
	except Exception as exc:
		if "message is not modified" in str(exc).lower():
			return message

		chat = getattr(message, "chat", None)
		chat_id = getattr(chat, "id", None)
		if chat_id is None:
			return None

		try:
			return await client.send_message(int(chat_id), text, reply_markup=reply_markup)
		except Exception:
			return None


async def _ensure_accept_state_index() -> None:
	global _ACCEPT_STATE_INDEX_READY
	if _ACCEPT_STATE_INDEX_READY:
		return

	await async_user_state_collection.create_index("user_id", unique=True)
	_ACCEPT_STATE_INDEX_READY = True


async def _set_accept_state(user_id: int, channel_id: int) -> None:
	await _ensure_accept_state_index()
	await async_user_state_collection.update_one(
		{"user_id": int(user_id)},
		{
			"$set": {
				"user_id": int(user_id),
				"selected_channel_id": int(channel_id),
				"mode": "accept",
			},
		},
		upsert=True,
	)


async def _get_accept_state(user_id: int) -> dict | None:
	await _ensure_accept_state_index()
	doc = await async_user_state_collection.find_one(
		{"user_id": int(user_id)},
		{"_id": 0, "selected_channel_id": 1, "mode": 1},
	)
	return doc or None


async def _clear_accept_state(user_id: int) -> None:
	await _ensure_accept_state_index()
	await async_user_state_collection.update_one(
		{"user_id": int(user_id)},
		{
			"$unset": {
				"selected_channel_id": "",
				"mode": "",
			},
		},
		upsert=False,
	)


async def _get_normalized_user_channels(client, user_id: int) -> list[dict]:
	raw_channels = await get_user_channels_data(int(user_id))
	logger.info(
		"[CONTROL_DEBUG] stage=channel_query user=%s total=%s",
		user_id,
		len(raw_channels or []),
	)

	# Opportunistic lifecycle cleanup for selector flows:
	# validate only channels we may show, once per channel per flow.
	channel_ids: list[int] = []
	seen_ids: set[int] = set()
	for channel in raw_channels or []:
		if not isinstance(channel, dict):
			continue
		try:
			cid = int(channel.get("channel_id"))
		except (TypeError, ValueError):
			continue
		if cid in seen_ids:
			continue
		seen_ids.add(cid)
		channel_ids.append(cid)

	doc_map: dict[int, dict] = {}
	if channel_ids:
		try:
			docs = await channels_collection.find(
				{"channel_id": {"$in": channel_ids}},
				{"_id": 0, "channel_id": 1, "owner_id": 1, "lifecycle": 1, "channel_title": 1, "channel_username": 1},
			).to_list(length=len(channel_ids))
			doc_map = {int(doc.get("channel_id")): doc for doc in (docs or []) if doc.get("channel_id") is not None}
		except Exception:
			doc_map = {}

	bot_id = None
	try:
		me = await client.get_me()
		bot_id = int(me.id)
	except Exception:
		bot_id = None

	channels = []
	excluded = []
	processed_ids: set[int] = set()
	for channel in raw_channels or []:
		if not isinstance(channel, dict):
			continue

		try:
			channel_id = int(channel.get("channel_id"))
		except (TypeError, ValueError):
			continue
		if channel_id in processed_ids:
			continue
		processed_ids.add(channel_id)

		status = str(
			channel.get("lifecycle_state")
			or channel.get("status")
			or "active"
		).lower()
		if status in {"phantom", "ghosted"}:
			excluded.append((channel_id, status))
			continue

		doc = doc_map.get(channel_id) or {}
		doc_state = str(((doc.get("lifecycle") or {}).get("state") or "")).lower()
		if doc_state in {"phantom", "ghosted"}:
			excluded.append((channel_id, doc_state))
			try:
				await set_channel_status(int(user_id), int(channel_id), doc_state)
			except Exception:
				pass
			continue

		# Required operational validation for selectable channels.
		# If admin access is gone or channel is invalid, transition to phantom and exclude.
		if bot_id is not None:
			is_operational = True
			try:
				member = await client.get_chat_member(int(channel_id), int(bot_id))
				raw_member_status = getattr(member, "status", "")
				member_status = str(getattr(raw_member_status, "value", raw_member_status)).lower()
				is_operational = member_status in {"administrator", "owner", "creator"}
			except Exception:
				is_operational = False

			if not is_operational:
				reason = "selector_validation_admin_access_lost"
				try:
					resolved_owner_id = doc.get("owner_id")
					resolved_owner_id = int(resolved_owner_id) if resolved_owner_id is not None else int(user_id)
				except Exception:
					resolved_owner_id = int(user_id)
				try:
					await transition_channel_to_phantom(
						client,
						int(channel_id),
						reason=reason,
						channel_doc=(doc if doc else None),
						owner_id=resolved_owner_id,
						notify_owner=False,
					)
				except Exception:
					pass
				try:
					await set_channel_status(int(user_id), int(channel_id), "phantom")
				except Exception:
					pass
				excluded.append((channel_id, "operational_check_failed"))
				logger.info("[CONTROL] selector_cleanup user=%s channel=%s action=exclude reason=operational_check_failed", user_id, channel_id)
				continue

		channel_name = str(channel.get("channel_title") or "").strip() or None
		if channel_name:
			lowered = channel_name.lower()
			if lowered.startswith("http://") or lowered.startswith("https://") or "t.me/" in lowered or lowered.startswith("@") or lowered.lstrip("-").isdigit():
				channel_name = None

		if not channel_name:
			# Repair bad stored names by refetching via channel_id and update DB.
			channel_name = await cache_channel_title_if_missing(
				client,
				user_id,
				channel_id,
				fallback_name=None,
			)
			if not channel_name or channel_name == "Channel":
				# If Telegram lookup failed, use any stored username or a safe generic label.
				channel_username = channel.get("channel_username")
				if channel_username:
					username_text = str(channel_username).strip()
					channel_name = f"@{username_text}" if not username_text.startswith("@") else username_text
				else:
					channel_name = _display_channel_name(channel, channel_id)

		channels.append({"channel_id": channel_id, "name": channel_name})

	logger.info(
		"[CONTROL_DEBUG] stage=active_filter user=%s included=%s excluded=%s excluded_details=%s",
		user_id,
		len(channels),
		len(excluded),
		excluded,
	)
	return channels


async def _prompt_channel_selection(client, message, user_id: int, action: str, page: int = 1):
	channels = await _get_normalized_user_channels(client, user_id)
	if not channels:
		await message.reply("⚠️ No operational channels detected. Add the bot to a channel first, then retry after join requests begin.")
		return None

	keyboard = build_channel_keyboard(channels, action, page=page)
	await message.reply(_selection_text(action), reply_markup=keyboard)
	return channels


async def _show_channel_selection(client, message, user_id: int, action: str, page: int = 1):
	try:
		await store_pending_force_sub_command(int(user_id), str(action), str(getattr(message, "text", "") or ""), chat_id=getattr(getattr(message, "chat", None), "id", None), message_id=getattr(message, "id", None))
	except Exception:
		logger.warning("failed to store selector resume state for user=%s action=%s", user_id, action, exc_info=True)
	return await _prompt_channel_selection(client, message, user_id, action, page=page)


async def _refresh_channel_selection(client, callback_query, user_id: int, action: str, page: int):
	channels = await _get_normalized_user_channels(client, user_id)
	if not channels:
		await _safe_update_message(client, callback_query.message, "⚠️ No operational channels detected.")
		return None

	keyboard = build_channel_keyboard(channels, action, page=page)
	await _safe_update_message(client, callback_query.message, _selection_text(action), reply_markup=keyboard)
	return channels


async def _resolve_target_channel(client, message, channel_input: str | None) -> tuple[int, str] | None:
	user = getattr(message, "from_user", None)
	if not user:
		return None

	if not channel_input:
		channels = await _get_normalized_user_channels(client, int(user.id))
		if len(channels) == 1:
			channel_input = str(channels[0]["channel_id"])
		else:
			await message.reply("⚠️ Specify a valid operational channel.")
			return None

	try:
		channel_id = await resolve_channel(client, channel_input)
	except ValueError:
		await message.reply("⚠️ Invalid operational channel.")
		return None

	allowed, reason = await can_control_channel(int(user.id), int(channel_id))
	if not allowed:
		await message.reply(reason)
		return None

	channel_name = str(channel_id)
	for channel in await _get_normalized_user_channels(client, int(user.id)):
		if int(channel.get("channel_id", 0)) == int(channel_id):
			channel_name = await get_channel_name(client, channel_id, channel.get("name"))
			break
	else:
		channel_name = await get_channel_name(client, channel_id, None)

	return int(channel_id), str(channel_name)


async def _accept_pending_users(client, channel_id: int, pending_users: list[int], limit: int | None = None) -> int:
	accepted = 0
	for user_id in pending_users:
		if limit is not None and accepted >= limit:
			break

		processed = False
		try:
			await client.approve_chat_join_request(channel_id, int(user_id))
			accepted += 1
			logger.info(f"[PAUSE_QUEUE] user={user_id} channel={channel_id} action=approve result=success")
			processed = True
		except Exception:
			logger.warning(f"[PAUSE_QUEUE] user={user_id} channel={channel_id} action=approve result=failed")
		finally:
			if processed:
				logger.warning("PENDING REMOVE CALLED: user=%s channel=%s source=control.py", user_id, channel_id)
				await remove_pending_user(channel_id, int(user_id))
			else:
				logger.warning("PENDING REMOVE CALLED: user=%s channel=%s source=control.py", user_id, channel_id)
				await remove_pending_user(channel_id, int(user_id))

	remaining_users = await get_pending_users(channel_id)
	if not remaining_users:
		await clear_pending_channel(channel_id)
	if accepted > 0:
		await increment_total_accepted_by(accepted)

	return accepted


async def _process_accept_queue(client, channel_id: int, requested: int | None = None) -> tuple[int, int, int]:
	pending_users = await get_pending_users(channel_id)
	accepted = 0
	failed = 0
	for user_id in list(pending_users or []):
		if requested is not None and accepted >= requested:
			break

		try:
			await client.approve_chat_join_request(channel_id, int(user_id))
			accepted += 1
			logger.info("[PAUSE_QUEUE] user=%s channel=%s action=approve result=success", user_id, channel_id)
		except Exception:
			failed += 1
			logger.warning("[PAUSE_QUEUE] user=%s channel=%s action=approve result=failed", user_id, channel_id)
		finally:
			logger.warning("PENDING REMOVE CALLED: user=%s channel=%s source=control.py", user_id, channel_id)
			await remove_pending_user(channel_id, int(user_id))

	updated_queue = await get_pending_users(channel_id)
	remaining = len(updated_queue)
	if remaining == 0:
		await clear_pending_channel(channel_id)
	if accepted > 0:
		await increment_total_accepted_by(accepted)

	return accepted, failed, remaining


async def _notifications_enabled_for_user(client, user_id: int) -> bool:
	# Check global user notification preference first
	if not await get_user_notifications_enabled(user_id):
		return False
	
	# Then check if all channels have notifications enabled
	channels = await _get_normalized_user_channels(client, user_id)
	if not channels:
		return True

	for channel in channels:
		channel_id = int(channel.get("channel_id", 0))
		if not await get_channel_notification(channel_id):
			return False

	return True



async def _launch_moderation_task(client, message, user_id: int, channel_id: int, channel_name: str, mode: str, requested: int | None = None, bulk: bool = False):
	existing = await find_moderation_task(user_id=int(user_id), channel_id=int(channel_id))
	if existing:
		await message.reply("⚠️ A moderation runtime session is already active for this channel.")
		return None

	await pulse_ui(client, getattr(getattr(message, "chat", None), "id", None), 0.45 if not bulk else 0.55)
	if bulk:
		status_message = await message.reply("⚡ Draining the pending request queue...")
	else:
		status_message = await message.reply("⚡ Preparing moderation runtime...")
	task = await start_moderation_task(
		client,
		user_id=int(user_id),
		channel_id=int(channel_id),
		channel_name=str(channel_name),
		mode=str(mode),
		requested=requested,
		bulk=bulk,
		progress_chat_id=int(status_message.chat.id),
		progress_message_id=int(status_message.id),
	)
	await _safe_update_message(client, status_message, task_summary_text(task), reply_markup=task_controls(task.task_id))
	return task


@bot.on_message(filters.command("notifications"))
async def notifications_command(client, message):
	logger.info(
		"[CMD] /notifications user=%s chat=%s",
		getattr(getattr(message, "from_user", None), "id", None),
		getattr(getattr(message, "chat", None), "id", None),
	)
	if not await enforce_access(client, message):
		return

	user = getattr(message, "from_user", None)
	if not user:
		return

	await pulse_ui(client, getattr(getattr(message, "chat", None), "id", None), 0.45)

	enabled = await _notifications_enabled_for_user(client, int(user.id))
	if not enabled:
		keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("⌈ 🔔 ɴᴏᴛɪғɪᴄᴀᴛɪᴏɴs ⌋", callback_data="notif_on")]])
		await message.reply(
			"🔕 Notification runtime is disabled.\n\nEnable it to receive join-request alerts.",
			reply_markup=keyboard,
		)
		return

	# Notifications currently enabled for all channels -> offer to turn them off
	keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("⌈ 🔔 ɴᴏᴛɪғɪᴄᴀᴛɪᴏɴs ⌋", callback_data="notif_off")]])
	await message.reply("🔔 Notification runtime is enabled.", reply_markup=keyboard)


@bot.on_callback_query(filters.regex(r"^(?:nav_)?(accept|acceptall|pause|resume):-?\d+$"))
@callback_action()
async def control_channel_callback(client, callback_query):
	if not await enforce_access(client, callback_query):
		return

	user = getattr(callback_query, "from_user", None)
	if not user:
		await callback_query.answer()
		return


	data = getattr(callback_query, "data", "")
	try:
		action, channel_id = data.split(":")
		is_nav = action.startswith("nav_")
		base_action = action[4:] if is_nav else action
		channel_id = int(channel_id)
	except Exception:
		await callback_query.answer()
		return

	if is_nav:
		channels = await _refresh_channel_selection(client, callback_query, int(user.id), base_action, channel_id)
		if channels is None:
			await callback_query.answer()
			return
		await callback_query.answer()
		return

	allowed, _reason = await can_control_channel(int(user.id), channel_id)
	if not allowed:
		await callback_query.answer("🚫 Unauthorized operation.", show_alert=True)
		return

	channels = await _get_normalized_user_channels(client, int(user.id))
	fallback_name = None
	for channel in channels:
		if int(channel.get("channel_id", 0)) == int(channel_id):
			fallback_name = channel.get("name")
			break

	channel_name = await get_channel_name(client, channel_id, fallback_name)

	if base_action == "accept":
		pending_count, retry_after = await prepare_accept_snapshot(client, user_id=int(user.id), channel_id=int(channel_id))
		if retry_after is not None and retry_after > 0 and pending_count == 0:
			await _safe_update_message(
				client,
				callback_query.message,
				"⚠️ All moderation workers are temporarily rate-limited.\n\n"
				f"⏳ Retry available in {max(1, int(retry_after))} seconds.",
			)
			await callback_query.answer()
			return
		if retry_after == -1 and pending_count == 0:
			await _safe_update_message(
				client,
				callback_query.message,
				"⚠️ Moderation worker is currently unavailable.",
			)
			await callback_query.answer()
			return
		user_id = int(user.id)
		await _set_accept_state(user_id, channel_id)
		updated_message = await _safe_update_message(
			client,
			callback_query.message,
			f"⚡ Specify how many users to accept.\n\n📦 Pending users: {pending_count}",
		)
		if updated_message is None:
			updated_message = callback_query.message
		await callback_query.answer()
		return

	if base_action == "acceptall":
		task = await _launch_moderation_task(client, callback_query.message, int(user.id), channel_id, channel_name, "acceptall", bulk=True)
		if task is None:
			await callback_query.answer()
			return
		await callback_query.answer()
		return

	if base_action == "pause":
		# Idempotent: check current state before writing
		current = await get_channel_status(int(user.id), channel_id)
		close_kb = InlineKeyboardMarkup([[InlineKeyboardButton(BTN_CLOSE, callback_data="close")]])
		if current in {"phantom", "ghosted"}:
			await _safe_update_message(
				client,
				callback_query.message,
				f"⚠️ {channel_name} is lifecycle-degraded ({current}).\nAutomation remains paused until access is restored.",
				reply_markup=close_kb,
			)
			await callback_query.answer()
			return
		if current == "paused":
			await _safe_update_message(
				client,
				callback_query.message,
				f"⏸ Channel already paused\n\n📢 {channel_name}",
				reply_markup=close_kb,
			)
			await callback_query.answer()
			return
		await set_channel_status(int(user.id), channel_id, "paused")
		await _safe_update_message(
			client,
			callback_query.message,
			f"**📢 {channel_name}\n\n``⏸ Channel Paused``\n\n**__New join requests will be queued until resumed. ✅__**",
			reply_markup=close_kb,
		)
		await callback_query.answer()
		return

	if base_action == "resume":
		# Idempotent: check current state before writing
		current = await get_channel_status(int(user.id), channel_id)
		close_kb = InlineKeyboardMarkup([[InlineKeyboardButton(BTN_CLOSE, callback_data="close")]])
		if current in {"phantom", "ghosted"}:
			await _safe_update_message(
				client,
				callback_query.message,
				f"⚠️ {channel_name} is lifecycle-degraded ({current}).\nIt will auto-resume after reconciliation confirms admin access.",
				reply_markup=close_kb,
			)
			await callback_query.answer()
			return
		if current == "active":
			await _safe_update_message(
				client,
				callback_query.message,
				f"**📢 {channel_name}** __is already active.__",
				reply_markup=close_kb,
			)
			await callback_query.answer()
			return
		await set_channel_status(int(user.id), channel_id, "active")
		await _safe_update_message(
			client,
			callback_query.message,
			f" **📢 {channel_name} ** \n\n**▶ Channel Resumed**\n\n ** __Join requests from NOW will be accepted automatically.✅__**",
			reply_markup=close_kb,
		)
		await callback_query.answer()
		return

	await callback_query.answer()


@bot.on_message(filters.regex(r"^/"), group=-1)
async def command_interceptor(client, message):
	user = getattr(message, "from_user", None)
	if user:
		state = await _get_accept_state(int(user.id))
		if state and str(state.get("mode", "")).lower() == "accept":
			await _clear_accept_state(int(user.id))
			logger.info("[CONTROL] Aborted accept state for user %d due to command: %s", user.id, message.text)
	message.continue_propagation()


@bot.on_message(filters.text & ~filters.regex(r"^/"), group=1)
async def accept_count_message(client, message):
	user = getattr(message, "from_user", None)
	if not user:
		return

	state = await _get_accept_state(int(user.id))
	if not state or str(state.get("mode", "")).lower() != "accept":
		return

	if not await enforce_access(client, message):
		return

	text = str(getattr(message, "text", "") or "").strip()
	try:
		requested = int(text)
		if requested <= 0:
			raise ValueError
	except Exception:
		await message.reply("⚠️ Invalid quantity detected. Please try again with a valid number:")
		return

	channel_id = state.get("selected_channel_id")
	if channel_id is None:
		await _clear_accept_state(int(user.id))
		return

	allowed, reason = await can_control_channel(int(user.id), int(channel_id))
	if not allowed:
		await _clear_accept_state(int(user.id))
		await message.reply(reason)
		return

	channel_name = await get_channel_name(client, int(channel_id), None)

	task = await _launch_moderation_task(client, message, int(user.id), int(channel_id), channel_name, "accept", requested=requested)
	await _clear_accept_state(int(user.id))
	if not task:
		return
	logger.info("[CONTROL] user=%s channel=%s action=accept result=queued limit=%s", user.id, channel_id, requested)


@bot.on_message(filters.command("pause"))
async def pause_command(client, message):
	logger.info(
		"[CMD] /pause user=%s chat=%s",
		getattr(getattr(message, "from_user", None), "id", None),
		getattr(getattr(message, "chat", None), "id", None),
	)
	if not await enforce_access(client, message):
		return

	user = getattr(message, "from_user", None)
	if not user:
		return

	await pulse_ui(client, getattr(getattr(message, "chat", None), "id", None), 0.45)

	args = _split_args(message)[1:]
	if not args:
		user = getattr(message, "from_user", None)
		if not user:
			return
		await _show_channel_selection(client, message, int(user.id), "pause", page=1)
		return

	channel_input = args[0]
	resolved = await _resolve_target_channel(client, message, channel_input)
	if not resolved:
		return

	channel_id, channel_name = resolved
	user = getattr(message, "from_user", None)
	if not user:
		return

	user_id = int(user.id)
	# Idempotent update: check current state first
	current = await get_channel_status(user_id, channel_id)
	close_kb = InlineKeyboardMarkup([[InlineKeyboardButton(BTN_CLOSE, callback_data="close")]])
	if current in {"phantom", "ghosted"}:
		await message.reply(
			f"⚠️ {channel_name} is lifecycle-degraded ({current}).\nAutomation remains paused until access is restored.",
			reply_markup=close_kb,
		)
		return
	if current == "paused":
		await message.reply(f"⌈ 🟡 ᴘᴀᴜsᴇᴅ ⌋ {channel_name} is already paused.", reply_markup=close_kb)
		return

	await set_channel_status(user_id, channel_id, "paused")
	logger.info("[CONTROL] user=%s channel=%s action=pause result=success", user_id, channel_id)
	await message.reply(f"⌈ 🟡 ᴘᴀᴜsᴇᴅ ⌋ {channel_name} is now paused.", reply_markup=close_kb)


@bot.on_message(filters.command("resume"))
async def resume_command(client, message):
	logger.info(
		"[CMD] /resume user=%s chat=%s",
		getattr(getattr(message, "from_user", None), "id", None),
		getattr(getattr(message, "chat", None), "id", None),
	)
	if not await enforce_access(client, message):
		return

	user = getattr(message, "from_user", None)
	if not user:
		return

	await pulse_ui(client, getattr(getattr(message, "chat", None), "id", None), 0.45)

	args = _split_args(message)[1:]
	if not args:
		user = getattr(message, "from_user", None)
		if not user:
			return
		await _show_channel_selection(client, message, int(user.id), "resume", page=1)
		return

	channel_input = args[0]
	resolved = await _resolve_target_channel(client, message, channel_input)
	if not resolved:
		return

	channel_id, channel_name = resolved
	user = getattr(message, "from_user", None)
	if not user:
		return

	user_id = int(user.id)
	# Idempotent update: check current state first
	current = await get_channel_status(user_id, channel_id)
	close_kb = InlineKeyboardMarkup([[InlineKeyboardButton(BTN_CLOSE, callback_data="close")]])
	if current in {"phantom", "ghosted"}:
		await message.reply(
			f"⚠️ {channel_name} is lifecycle-degraded ({current}).\nIt will auto-resume after reconciliation confirms admin access.",
			reply_markup=close_kb,
		)
		return
	if current == "active":
		await message.reply(f"⌈ 🟢 ᴀᴄᴛɪᴠᴇ ⌋ {channel_name} is already active.", reply_markup=close_kb)
		return

	await set_channel_status(user_id, channel_id, "active")
	logger.info("[CONTROL] user=%s channel=%s action=resume result=success", user_id, channel_id)
	await message.reply(f"⌈ 🟢 ᴀᴄᴛɪᴠᴇ ⌋ {channel_name} is now resumed.\n\nJoin requests from this point forward will be accepted automatically.", reply_markup=close_kb)


@bot.on_message(filters.command("acceptall"))
async def acceptall_command(client, message):
	logger.info(
		"[CMD] /acceptall user=%s chat=%s",
		getattr(getattr(message, "from_user", None), "id", None),
		getattr(getattr(message, "chat", None), "id", None),
	)
	if not await enforce_access(client, message):
		return

	user = getattr(message, "from_user", None)
	if not user:
		return

	await pulse_ui(client, getattr(getattr(message, "chat", None), "id", None), 0.45)

	args = _split_args(message)[1:]
	if not args:
		user = getattr(message, "from_user", None)
		if not user:
			return
		await _show_channel_selection(client, message, int(user.id), "acceptall", page=1)
		return

	channel_input = args[0]
	resolved = await _resolve_target_channel(client, message, channel_input)
	if not resolved:
		return

	channel_id, channel_name = resolved
	user = getattr(message, "from_user", None)
	if not user:
		return
	
	user_id = int(user.id)
	task = await _launch_moderation_task(client, message, user_id, int(channel_id), channel_name, "acceptall", bulk=True)
	if task is None:
		return
	logger.info("[CONTROL] user=%s channel=%s action=acceptall result=queued", user_id, channel_id)


@bot.on_message(filters.command("accept"))
async def accept_command(client, message):
	logger.info(
		"[CMD] /accept user=%s chat=%s",
		getattr(getattr(message, "from_user", None), "id", None),
		getattr(getattr(message, "chat", None), "id", None),
	)
	if not await enforce_access(client, message):
		return

	user = getattr(message, "from_user", None)
	if not user:
		return

	await pulse_ui(client, getattr(getattr(message, "chat", None), "id", None), 0.45)

	args = _split_args(message)[1:]
	if not args:
		user = getattr(message, "from_user", None)
		if not user:
			return
		await _show_channel_selection(client, message, int(user.id), "accept", page=1)
		return

	channel_input = None
	num_str = None
	if len(args) == 1:
		if args[0].lstrip("-").isdigit():
			num_str = args[0]
		else:
			await message.reply("⚠️ Invalid command format detected.")
			return
	elif len(args) == 2:
		channel_input = args[0]
		num_str = args[1]
	else:
		await message.reply("⚠️ Invalid command format detected.")
		return

	if not num_str or not num_str.lstrip("-").isdigit():
		await message.reply("⚠️ Invalid command format detected.")
		return
	limit = int(num_str)
	if limit <= 0:
		await message.reply("⚠️ Invalid command format detected.")
		return

	resolved = await _resolve_target_channel(client, message, channel_input)
	if not resolved:
		return

	channel_id, channel_name = resolved
	user = getattr(message, "from_user", None)
	if not user:
		return
	
	user_id = int(user.id)
	task = await _launch_moderation_task(client, message, user_id, int(channel_id), channel_name, "accept", requested=limit)
	if task is None:
		return
	logger.info("[CONTROL] user=%s channel=%s action=accept result=queued limit=%s", user_id, channel_id, limit)


@bot.on_callback_query(filters.regex(r"^modrt:(pause|resume|cancel):[0-9a-f]+$"))
@callback_action()
async def moderation_runtime_callback(client, callback_query):
	if not await enforce_access(client, callback_query):
		return

	user = getattr(callback_query, "from_user", None)
	if not user:
		await callback_query.answer()
		return


	try:
		_, action, task_id = str(getattr(callback_query, "data", "")).split(":")
	except Exception:
		await callback_query.answer()
		return

	task = await get_moderation_task(task_id)
	if not task or task.task_id != task_id:
		await callback_query.answer("⚠️ Moderation runtime is no longer active.", show_alert=True)
		return

	if int(task.user_id) != int(user.id) and int(user.id) not in {int(task.user_id)}:
		allowed, reason = await can_control_channel(int(user.id), int(task.channel_id))
		if not allowed:
			await callback_query.answer(reason, show_alert=True)
			return

	if action == "pause":
		updated = await pause_moderation_task(task_id)
		if updated:
			await _safe_update_message(client, callback_query.message, task_summary_text(updated), reply_markup=task_controls(task_id, paused=True))
			await callback_query.answer("⌈ 🟡 ᴘᴀᴜsᴇᴅ ⌋ Moderation runtime paused.")
			return
	elif action == "resume":
		updated = await resume_moderation_task(task_id)
		if updated:
			await _safe_update_message(client, callback_query.message, task_summary_text(updated), reply_markup=task_controls(task_id, paused=False))
			await callback_query.answer("⌈ 🟢 ᴀᴄᴛɪᴠᴇ ⌋ Moderation runtime resumed.")
			return
	elif action == "cancel":
		updated = await cancel_moderation_task(task_id)
		if updated:
			await _safe_update_message(client, callback_query.message, task_summary_text(updated), reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(BTN_CLOSE, callback_data="close")]]))
			await callback_query.answer("⌈ ❌ ᴄᴀɴᴄᴇʟʟᴇᴅ ⌋ Moderation runtime cancelled.")
			return

	await callback_query.answer()
