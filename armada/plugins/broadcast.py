from armada.__init__ import asyncio, bot, filters, InlineKeyboardMarkup, InlineKeyboardButton, async_user_state_collection, logger, users_collection, active_users_collection, channels_collection
from armada.database.broadcast_state import (
	finish_broadcast,
	get_broadcast_state,
	set_broadcast_stop,
	start_broadcast,
	update_broadcast_progress,
)
from armada.utils.formatters import _format_duration
from armada.utils.access_gate import enforce_access
from armada.utils.auth import is_emperor
from armada.utils.broadcast_helper import (
	send_active_broadcast,
	send_all_broadcast,
	send_all_broadcast_from_message,
	send_normal_broadcast,
	send_normal_broadcast_from_message,
	send_channels_active_broadcast,
	send_channels_active_broadcast_from_message,
	send_targeted_broadcast,
	send_targeted_broadcast_from_message,
)
from armada.utils.ui_labels import BTN_CANCEL, BTN_CLOSE, BTN_PAUSE, BTN_RESUME
from armada.utils.ui_transition import pulse_ui


BROADCAST_LOCK = asyncio.Lock()
LOCAL_BROADCAST_RUNNING = False

# ── Audience-selection keyboard ──────────────────────────────────────────────

def _audience_keyboard() -> InlineKeyboardMarkup:
	return InlineKeyboardMarkup(
		[
			[InlineKeyboardButton("⌈ ⚡ ᴀʟʟ ᴜsᴇʀs ⌋", callback_data="broadcast_all")],
			[
				InlineKeyboardButton("⌈ 🪽 ɴᴏʀᴍᴀʟ ᴜsᴇʀs ⌋", callback_data="broadcast_normal"),
				InlineKeyboardButton("⌈ 🧿 ᴀᴄᴛɪᴠᴇ ᴜsᴇʀs ⌋", callback_data="broadcast_active"),
			],
			[InlineKeyboardButton("⌈ 🦚 ᴛᴀʀɢᴇᴛᴇᴅ ᴜsᴇʀ ⌋", callback_data="broadcast_target")],
		]
	)


def _forward_choice_keyboard() -> InlineKeyboardMarkup:
	return InlineKeyboardMarkup(
		[
			[
				InlineKeyboardButton("⌈ ʏᴇs ⌋", callback_data="broadcast_forward_yes"),
				InlineKeyboardButton("⌈ ɴᴏ ⌋", callback_data="broadcast_forward_no"),
			],
		]
	)


def _is_channel_forward(message) -> bool:
	return bool(getattr(message, "forward_from_chat", None))


def _is_user_origin_message(message) -> bool:
	if _is_channel_forward(message):
		return False
	if getattr(message, "forward_from_user", None) is not None:
		return True
	if getattr(message, "forward_from", None) is not None:
		return True
	if getattr(message, "forward_sender_name", None):
		return True
	return getattr(message, "from_user", None) is not None


# ── User-state helpers (stored in async_user_state_collection) ───────────────

async def _save_broadcast_pending(user_id: int, chat_id: int, message_id: int) -> None:
	await async_user_state_collection.update_one(
		{"user_id": int(user_id)},
		{
			"$set": {
				"user_id": int(user_id),
				"mode": "broadcast_pending",
				"broadcast_chat_id": int(chat_id),
				"broadcast_message_id": int(message_id),
			}
		},
		upsert=True,
	)


async def _get_broadcast_pending(user_id: int) -> dict | None:
	doc = await async_user_state_collection.find_one(
		{"user_id": int(user_id), "mode": "broadcast_pending"},
		{"_id": 0, "broadcast_chat_id": 1, "broadcast_message_id": 1},
	)
	return doc or None


async def _save_broadcast_forward_choice(
	user_id: int,
	chat_id: int,
	message_id: int,
	audience_type: str,
) -> None:
	await async_user_state_collection.update_one(
		{"user_id": int(user_id)},
		{
			"$set": {
				"user_id": int(user_id),
				"mode": "broadcast_forward_choice",
				"broadcast_chat_id": int(chat_id),
				"broadcast_message_id": int(message_id),
				"broadcast_audience": str(audience_type),
			}
		},
		upsert=True,
	)


async def _get_broadcast_forward_choice(user_id: int) -> dict | None:
	doc = await async_user_state_collection.find_one(
		{"user_id": int(user_id), "mode": "broadcast_forward_choice"},
		{
			"_id": 0,
			"broadcast_chat_id": 1,
			"broadcast_message_id": 1,
			"broadcast_audience": 1,
		},
	)
	return doc or None


async def _save_broadcast_awaiting_target(
	user_id: int,
	chat_id: int,
	message_id: int,
	hide_forward: bool,
) -> None:
	await async_user_state_collection.update_one(
		{"user_id": int(user_id)},
		{
			"$set": {
				"user_id": int(user_id),
				"mode": "broadcast_awaiting_target",
				"broadcast_chat_id": int(chat_id),
				"broadcast_message_id": int(message_id),
				"broadcast_hide_forward": bool(hide_forward),
			}
		},
		upsert=True,
	)


async def _get_broadcast_awaiting_target(user_id: int) -> dict | None:
	doc = await async_user_state_collection.find_one(
		{"user_id": int(user_id), "mode": "broadcast_awaiting_target"},
		{
			"_id": 0,
			"broadcast_chat_id": 1,
			"broadcast_message_id": 1,
			"broadcast_hide_forward": 1,
		},
	)
	return doc or None


async def _clear_broadcast_state(user_id: int) -> None:
	await async_user_state_collection.update_one(
		{"user_id": int(user_id)},
		{
			"$unset": {
				"mode": "",
				"broadcast_chat_id": "",
				"broadcast_message_id": "",
				"broadcast_audience": "",
				"broadcast_hide_forward": "",
			}
		},
		upsert=False,
	)


# ── Helpers ───────────────────────────────────────────────────────────────────

async def _is_emperor_user(message) -> bool:
	user = getattr(message, "from_user", None)
	if not user:
		return False
	return await is_emperor(int(user.id))


def _make_state_callbacks(progress_callback, stop_checker):
	return {
		"progress_callback": progress_callback,
		"stop_checker": stop_checker,
	}


def _runtime_keyboard(paused: bool) -> InlineKeyboardMarkup:
	if paused:
		return InlineKeyboardMarkup(
			[[InlineKeyboardButton(BTN_RESUME, callback_data="broadcast_runtime:resume"), InlineKeyboardButton(BTN_CANCEL, callback_data="broadcast_runtime:cancel")]]
		)
	return InlineKeyboardMarkup(
		[[InlineKeyboardButton(BTN_PAUSE, callback_data="broadcast_runtime:pause"), InlineKeyboardButton(BTN_CANCEL, callback_data="broadcast_runtime:cancel")]]
	)


def _runtime_text(label: str, sent: int, failed: int, total: int, paused: bool) -> str:
	status = "⌈ 🟡 ᴘᴀᴜsᴇᴅ ⌋" if paused else "⌈ 🟢 ᴀᴄᴛɪᴠᴇ ⌋"
	return (
		f"📣 Broadcast Runtime\n\n"
		f"🎯 Audience: {label}\n"
		f"⏱ Status: {status}\n"
		f"📦 Total targeted: {total}\n"
		f"✅ Sent: {sent}\n"
		f"❌ Failed: {failed}"
	)


async def _run_broadcast(
	client,
	audience_type: str,
	from_chat_id: int,
	message_id: int,
	status_message,
	user_id: int,
	hide_forward: bool,
) -> None:
	"""Execute the broadcast for the given audience type and report results."""
	global LOCAL_BROADCAST_RUNNING

	async with BROADCAST_LOCK:
		state = await get_broadcast_state()
		if state.get("running"):
			try:
				await status_message.edit_text("⚠️ A broadcast is already running.")
			except Exception:
				pass
			return
		await start_broadcast()
		LOCAL_BROADCAST_RUNNING = True

	# prepare runtime panel and enhanced state callbacks
	import time
	from armada.database.broadcast_state import set_broadcast_paused, set_broadcast_panel, set_broadcast_total

	# compute approximate total target count for this audience
	total_targets = 0
	try:
		if audience_type in ("broadcast_all", "broadcast_normal"):
			total_targets = await users_collection.count_documents({})
		elif audience_type == "broadcast_active":
			active_ids = await channels_collection.distinct("owner_id")
			if active_ids:
				total_targets = await users_collection.count_documents({"user_id": {"$in": active_ids}})
			else:
				total_targets = 0
	except Exception:
		total_targets = 0

	try:
		await set_broadcast_total(int(total_targets))
	except Exception:
		pass

	# Try to create/edit a runtime panel message (throttled updates will edit this)
	panel_msg = None
	try:
		paused_state = bool((await get_broadcast_state()).get("paused", False))
		label = {
			"broadcast_all": "⌈ ⚡ ᴀʟʟ ᴜsᴇʀs ⌋",
			"broadcast_normal": "⌈ 👤 ɴᴏʀᴍᴀʟ ᴜsᴇʀs ⌋",
			"broadcast_active": "⌈ 🧿 ᴀᴄᴛɪᴠᴇ ᴜsᴇʀs ⌋",
		}.get(audience_type, audience_type)
		text = _runtime_text(label, 0, 0, int(total_targets or 0), paused_state)
		try:
			await pulse_ui(client, getattr(getattr(status_message, "chat", None), "id", None), 0.35)
			await status_message.edit_text(text, reply_markup=_runtime_keyboard(paused_state))
			panel_msg = status_message
		except Exception:
			try:
				panel_msg = await client.send_message(getattr(status_message.chat, 'id', None), text, reply_markup=_runtime_keyboard(paused_state))
			except Exception:
				panel_msg = None
		if panel_msg:
			try:
				await set_broadcast_panel(int(panel_msg.chat.id), int(panel_msg.id))
			except Exception:
				pass
	except Exception:
		panel_msg = None

	last_panel_update = time.time() - 10

	async def progress_callback(sent: int, failed: int):
		# persist counts
		try:
			await update_broadcast_progress(sent, failed)
		except Exception:
			pass

		# throttled panel edit (max once per 5s)
		nonlocal last_panel_update
		now = time.time()
		if panel_msg and now - last_panel_update >= 5:
			last_panel_update = now
			try:
				s = await get_broadcast_state()
				paused = bool(s.get("paused", False))
				total = int(s.get("total", 0) or 0)
				label = {
					"broadcast_all": "⌈ ⚡ ᴀʟʟ ᴜsᴇʀs ⌋",
					"broadcast_normal": "⌈ 👤 ɴᴏʀᴍᴀʟ ᴜsᴇʀs ⌋",
					"broadcast_active": "⌈ 🧿 ᴀᴄᴛɪᴠᴇ ᴜsᴇʀs ⌋",
				}.get(audience_type, audience_type)
				await client.edit_message_text(int(panel_msg.chat.id), int(panel_msg.id), _runtime_text(label, int(sent), int(failed), total, paused), reply_markup=_runtime_keyboard(paused))
			except Exception:
				pass

	async def stop_checker() -> bool:
		# returns True to stop; if paused -> wait until unpaused or stopped
		while True:
			s = await get_broadcast_state()
			if bool(s.get("stop", False)):
				return True
			if bool(s.get("paused", False)):
				await asyncio.sleep(1)
				continue
			return False

	broadcast_state = _make_state_callbacks(progress_callback, stop_checker)
	result = {"success": 0, "failed": 0}

	logger.info("Broadcast started — audience: %s", audience_type)

	try:
		if audience_type == "broadcast_all":
			result = await send_all_broadcast_from_message(
				client,
				from_chat_id,
				message_id,
				hide_forward,
				state=broadcast_state,
			)
		elif audience_type == "broadcast_normal":
			result = await send_normal_broadcast_from_message(
				client,
				from_chat_id,
				message_id,
				hide_forward,
				state=broadcast_state,
			)
		elif audience_type == "broadcast_active":
			result = await send_channels_active_broadcast_from_message(
				client,
				from_chat_id,
				message_id,
				hide_forward,
				state=broadcast_state,
			)

		logger.info(
			"Broadcast completed — audience: %s | total targeted: %d | success: %d | failed: %d",
			audience_type,
			result.get("success", 0) + result.get("failed", 0),
			result.get("success", 0),
			result.get("failed", 0),
		)

		label = {
			"broadcast_all": "⌈ ⚡ ᴀʟʟ ᴜsᴇʀs ⌋",
			"broadcast_normal": "⌈ 👤 ɴᴏʀᴍᴀʟ ᴜsᴇʀs ⌋",
			"broadcast_active": "⌈ 🧿 ᴀᴄᴛɪᴠᴇ ᴜsᴇʀs ⌋",
		}.get(audience_type, audience_type)

		try:
			await pulse_ui(client, getattr(getattr(status_message, "chat", None), "id", None), 0.35)
			await status_message.edit_text(
				f"⌈ 📣 ʙʀᴏᴀᴅᴄᴀsᴛ ᴄᴏᴍᴘʟᴇᴛᴇᴅ ⌋\n\n"
				f"🎯 Audience: {label}\n"
				f"👥 Total targeted: {result.get('success', 0) + result.get('failed', 0)}\n"
				f"✅ Success: {result.get('success', 0)}\n"
				f"❌ Failed: {result.get('failed', 0)}"
			)
		except Exception:
			pass
	finally:
		# Determine final state and update runtime panel if present
		try:
			from datetime import datetime, timezone
			from armada.database.broadcast_state import set_broadcast_panel
			s = await get_broadcast_state()
			panel_chat = s.get("panel_chat_id")
			panel_msg = s.get("panel_message_id")
			total = int(s.get("total", 0) or 0)
			sent = int(result.get("success", 0))
			failed = int(result.get("failed", 0))
			# Determine whether this run was cancelled via stop flag
			was_cancelled = bool(s.get("stop", False))
			# Compute runtime duration using stored started_at (if present)
			started_at = s.get("started_at")
			if started_at:
				try:
					secs = int((datetime.now(timezone.utc) - started_at).total_seconds())
				except Exception:
					secs = 0
			else:
				secs = 0
			runtime_str = _format_duration(secs)
			# Finalized panel text
			if was_cancelled:
				final_title = "⌈ ❌ ʙʀᴏᴀᴅᴄᴀsᴛ ᴄᴀɴᴄᴇʟʟᴇᴅ ⌋"
			else:
				final_title = "⌈ ✅ ʙʀᴏᴀᴅᴄᴀsᴛ ᴄᴏᴍᴘʟᴇᴛᴇᴅ ⌋"
			final_text = (
				f"{final_title}\n\n"
				f"📬 Delivered: {sent}\n"
				f"🪫 Failed: {failed}\n\n"
				f"📈 Total Processed: {sent + failed} / {total}\n\n"
				f"⏱ Runtime: {runtime_str}"
			)
			final_keyboard = _runtime_keyboard(False)
			# Replace runtime keyboard with a Close-only keyboard
			from armada.__init__ import InlineKeyboardMarkup, InlineKeyboardButton
			final_keyboard = InlineKeyboardMarkup([[InlineKeyboardButton(BTN_CLOSE, callback_data="broadcast_runtime:close")]])
			if panel_chat and panel_msg:
				try:
					await client.edit_message_text(int(panel_chat), int(panel_msg), final_text, reply_markup=final_keyboard)
				except Exception:
					pass
		except Exception:
			pass
		# Persist final counts and clear running flag
		await finish_broadcast(int(result.get("success", 0)), int(result.get("failed", 0)))
		LOCAL_BROADCAST_RUNNING = False


# ── /broadcast command ────────────────────────────────────────────────────────

@bot.on_message(filters.command("broadcast"))
async def broadcast_command(client, message):
	logger.info(
		"[CMD] /broadcast user=%s chat=%s",
		getattr(getattr(message, "from_user", None), "id", None),
		getattr(getattr(message, "chat", None), "id", None),
	)
	if not await enforce_access(client, message):
		return

	if not await _is_emperor_user(message):
		await message.reply("🚫 Emperor access required.")
		return

	await pulse_ui(client, getattr(getattr(message, "chat", None), "id", None), 0.45)

	reply = getattr(message, "reply_to_message", None)
	if not reply:
		await message.reply("⚠️ Reply to a target message to initialize broadcast runtime.")
		return

	user_id = int(message.from_user.id)
	await _save_broadcast_pending(user_id, reply.chat.id, reply.id)
	await message.reply(
		"⌈ 📣 sᴇʟᴇᴄᴛ ʙʀᴏᴀᴅᴄᴀsᴛ ᴀᴜᴅɪᴇɴᴄᴇ ⌋",
		reply_markup=_audience_keyboard(),
	)


# ── Audience callbacks ────────────────────────────────────────────────────────

@bot.on_callback_query(filters.regex("^broadcast_(all|normal|active)$"))
async def broadcast_audience_callback(client, callback_query):
	if not await enforce_access(client, callback_query):
		return

	user = getattr(callback_query, "from_user", None)
	if not user:
		await callback_query.answer()
		return

	user_id = int(user.id)

	if not await is_emperor(user_id):
		await callback_query.answer("🚫 Emperor access required.", show_alert=True)
		return

	audience_type = callback_query.data  # broadcast_all / broadcast_normal / broadcast_active

	pending = await _get_broadcast_pending(user_id)
	if not pending:
		await callback_query.answer("⚠️ Broadcast session expired. Run /broadcast again.", show_alert=True)
		return

	# Retrieve the stored reply message
	chat_id = pending["broadcast_chat_id"]
	message_id = pending["broadcast_message_id"]
	try:
		reply_message = await client.get_messages(chat_id, message_id)
	except Exception as e:
		logger.warning("Could not retrieve broadcast message: %s", e)
		try:
			await callback_query.message.edit_text("⚠️ Unable to resolve the source message. Run /broadcast again.")
		except Exception:
			pass
		return

	is_channel_forward = _is_channel_forward(reply_message)
	is_user_origin = _is_user_origin_message(reply_message)

	if is_channel_forward or not is_user_origin:
		await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.4)
		await _clear_broadcast_state(user_id)
		await callback_query.answer()
		try:
			await callback_query.message.edit_text("⏳ Broadcast runtime initializing…")
		except Exception:
			pass

		await _run_broadcast(
			client,
			audience_type,
			chat_id,
			message_id,
			callback_query.message,
			user_id,
			False,
		)
		return

	await _save_broadcast_forward_choice(user_id, chat_id, message_id, audience_type)
	await callback_query.answer()
	try:
		await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.4)
		await callback_query.message.edit_text("Hide forward message?", reply_markup=_forward_choice_keyboard())
	except Exception:
		pass


@bot.on_callback_query(filters.regex("^broadcast_forward_(yes|no)$"))
async def broadcast_forward_choice_callback(client, callback_query):
	if not await enforce_access(client, callback_query):
		return

	user = getattr(callback_query, "from_user", None)
	if not user:
		await callback_query.answer()
		return

	user_id = int(user.id)

	if not await is_emperor(user_id):
		await callback_query.answer("🚫 Emperor access required.", show_alert=True)
		return

	pending = await _get_broadcast_forward_choice(user_id)
	if not pending:
		await callback_query.answer("⚠️ Session expired. Please run /broadcast again.", show_alert=True)
		return

	audience_type = str(pending.get("broadcast_audience") or "")
	chat_id = pending.get("broadcast_chat_id")
	message_id = pending.get("broadcast_message_id")
	if chat_id is None or message_id is None or not audience_type:
		await _clear_broadcast_state(user_id)
		await callback_query.answer("⚠️ Session expired. Please run /broadcast again.", show_alert=True)
		return

	hide_forward = callback_query.data.endswith("yes")

	if audience_type == "broadcast_target":
		await _save_broadcast_awaiting_target(user_id, int(chat_id), int(message_id), hide_forward)
		await callback_query.answer()
		try:
			await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.45)
			await callback_query.message.edit_text("🎯 Send the target user_id or @username to initialize the broadcast runtime:")
		except Exception:
			pass
		return

	await _clear_broadcast_state(user_id)
	await callback_query.answer()
	try:
		await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.45)
		await callback_query.message.edit_text("⏳ Broadcast runtime initializing…")
	except Exception:
		pass

	await _run_broadcast(
		client,
		audience_type,
		int(chat_id),
		int(message_id),
		callback_query.message,
		user_id,
		hide_forward,
	)


@bot.on_callback_query(filters.regex("^broadcast_target$"))
async def broadcast_target_callback(client, callback_query):
	if not await enforce_access(client, callback_query):
		return

	user = getattr(callback_query, "from_user", None)
	if not user:
		await callback_query.answer()
		return

	user_id = int(user.id)

	if not await is_emperor(user_id):
		await callback_query.answer("🚫 Emperor access required.", show_alert=True)
		return

	pending = await _get_broadcast_pending(user_id)
	if not pending:
		await callback_query.answer("⚠️ Session expired. Please run /broadcast again.", show_alert=True)
		return

	chat_id = pending["broadcast_chat_id"]
	message_id = pending["broadcast_message_id"]
	try:
		reply_message = await client.get_messages(chat_id, message_id)
	except Exception as e:
		logger.warning("Could not retrieve broadcast message: %s", e)
		try:
			await callback_query.message.edit_text("⚠️ Could not retrieve the original message. Please run /broadcast again.")
		except Exception:
			pass
		return

	is_channel_forward = _is_channel_forward(reply_message)
	is_user_origin = _is_user_origin_message(reply_message)

	if is_channel_forward or not is_user_origin:
		await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.4)
		await _save_broadcast_awaiting_target(user_id, chat_id, message_id, False)
		await callback_query.answer()
		try:
			await callback_query.message.edit_text("🎯 Send the **user_id** or **@username** of the target user:")
		except Exception:
			pass
		return

	await _save_broadcast_forward_choice(user_id, chat_id, message_id, "broadcast_target")
	await callback_query.answer()
	try:
		await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.4)
		await callback_query.message.edit_text("Hide forward message?", reply_markup=_forward_choice_keyboard())
	except Exception:
		pass



# Runtime control callbacks: pause / resume / cancel
@bot.on_callback_query(filters.regex(r"^broadcast_runtime:(pause|resume|cancel)$"))
async def broadcast_runtime_control(client, callback_query):
	if not await enforce_access(client, callback_query):
		return

	user = getattr(callback_query, "from_user", None)
	if not user:
		await callback_query.answer()
		return

	user_id = int(user.id)
	if not await is_emperor(user_id):
		await callback_query.answer("🚫 Emperor access required.", show_alert=True)
		return

	await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.45)

	action = callback_query.data.split(":", 1)[1]
	try:
		if action == "pause":
			from armada.database.broadcast_state import set_broadcast_paused

			await set_broadcast_paused(True)
			logger.info("[BROADCAST] action=pause requested by user=%s", user_id)
			await callback_query.answer("⏸ Broadcast paused.")
		elif action == "resume":
			from armada.database.broadcast_state import set_broadcast_paused

			await set_broadcast_paused(False)
			logger.info("[BROADCAST] action=resume requested by user=%s", user_id)
			await callback_query.answer("▶ Broadcast resumed.")
		elif action == "cancel":
			await set_broadcast_stop(True)
			logger.info("[BROADCAST] action=cancel requested by user=%s", user_id)
			await callback_query.answer("❌ Broadcast cancel requested.")
	except Exception:
		await callback_query.answer()

	# update the runtime panel display if present
	try:
		s = await get_broadcast_state()
		panel_chat = s.get("panel_chat_id")
		panel_msg = s.get("panel_message_id")
		paused = bool(s.get("paused", False))
		total = int(s.get("total", 0) or 0)
		label = "Broadcast"
		try:
			# attempt to derive label from existing message text if possible
			await client.edit_message_text(int(panel_chat), int(panel_msg), _runtime_text(label, int(s.get("sent", 0)), int(s.get("failed", 0)), total, paused), reply_markup=_runtime_keyboard(paused))
		except Exception:
			pass
	except Exception:
		pass


@bot.on_callback_query(filters.regex(r"^broadcast_runtime:close$"))
async def broadcast_runtime_close(client, callback_query):
	if not await enforce_access(client, callback_query):
		return

	user = getattr(callback_query, "from_user", None)
	if not user:
		await callback_query.answer()
		return

	user_id = int(user.id)
	if not await is_emperor(user_id):
		await callback_query.answer("🚫 Emperor access required.", show_alert=True)
		return

	await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.45)

	# Delete the runtime panel message and clear panel pointer in DB
	try:
		from armada.database.broadcast_state import set_broadcast_panel

		try:
			await callback_query.message.delete()
		except Exception:
			pass

		try:
			await set_broadcast_panel(None, None)
		except Exception:
			pass
	except Exception:
		pass

	try:
		await callback_query.answer()
	except Exception:
		pass


# ── Targeted-user reply handler ───────────────────────────────────────────────

@bot.on_message(filters.private & filters.text & ~filters.regex(r"^/"))
async def broadcast_target_reply(client, message):
	if not await enforce_access(client, message):
		return

	user = getattr(message, "from_user", None)
	if not user:
		return

	user_id = int(user.id)

	if not await is_emperor(user_id):
		return

	pending = await _get_broadcast_awaiting_target(user_id)
	if not pending:
		return  # Not in broadcast target flow — ignore

	hide_forward = bool(pending.get("broadcast_hide_forward", False))
	await _clear_broadcast_state(user_id)

	raw_input = message.text.strip()
	target_id: int | None = None

	# Resolve user_id or @username
	if raw_input.lstrip("-").isdigit():
		target_id = int(raw_input)
	else:
		username = raw_input.lstrip("@")
		try:
			target_chat = await client.get_users(username)
			target_id = int(target_chat.id)
		except Exception as e:
			logger.warning("Could not resolve username %s: %s", username, e)
			await message.reply(f"⚠️ Could not resolve user '{raw_input}'. Please check and try again.")
			return

	# Retrieve broadcast content
	chat_id = pending["broadcast_chat_id"]
	message_id = pending["broadcast_message_id"]
	try:
		reply_message = await client.get_messages(chat_id, message_id)
	except Exception as e:
		logger.warning("Could not retrieve broadcast message: %s", e)
		await message.reply("⚠️ Could not retrieve the original message. Please run /broadcast again.")
		return

	async with BROADCAST_LOCK:
		state = await get_broadcast_state()
		if state.get("running"):
			await message.reply("⚠️ A broadcast is already running.")
			return
		await start_broadcast()

	async def progress_callback(sent: int, failed: int):
		await update_broadcast_progress(sent, failed)

	async def stop_checker() -> bool:
		s = await get_broadcast_state()
		return bool(s.get("stop", False))

	broadcast_state = _make_state_callbacks(progress_callback, stop_checker)

	logger.info("Broadcast started — audience: targeted | target_user_id: %d", target_id)

	result = {"success": 0, "failed": 0}
	await pulse_ui(client, getattr(getattr(message, "chat", None), "id", None), 0.45)
	status_msg = await message.reply("⏳ Sending to targeted user…")
	try:
		result = await send_targeted_broadcast_from_message(
			client,
			target_id,
			chat_id,
			message_id,
			hide_forward,
			state=broadcast_state,
		)

		logger.info(
			"Broadcast completed — audience: targeted | target_user_id: %d | success: %d | failed: %d",
			target_id,
			result.get("success", 0),
			result.get("failed", 0),
		)

		try:
			await pulse_ui(client, getattr(getattr(status_msg, "chat", None), "id", None), 0.35)
			await status_msg.edit_text(
				f"📣 Targeted broadcast completed.\n\n"
				f"🎯 Audience: Targeted User\n"
				f"👤 Target ID: `{target_id}`\n"
				f"✅ Success: {result.get('success', 0)}\n"
				f"❌ Failed: {result.get('failed', 0)}"
			)
		except Exception:
			pass
	finally:
		await finish_broadcast(int(result.get("success", 0)), int(result.get("failed", 0)))


# ── Legacy /active_broadcast command (preserved) ─────────────────────────────

@bot.on_message(filters.command("active_broadcast"))
async def active_broadcast_command(client, message):
	global LOCAL_BROADCAST_RUNNING
	logger.info(
		"[CMD] /active_broadcast user=%s chat=%s",
		getattr(getattr(message, "from_user", None), "id", None),
		getattr(getattr(message, "chat", None), "id", None),
	)
	if not await enforce_access(client, message):
		return

	if not await _is_emperor_user(message):
		await message.reply("🚫 Emperor access required.")
		return

	reply = getattr(message, "reply_to_message", None)
	if not reply:
		await message.reply("⚠️ Reply to a target message to initialize active broadcast runtime.")
		return

	await pulse_ui(client, getattr(getattr(message, "chat", None), "id", None), 0.45)

	async with BROADCAST_LOCK:
		state = await get_broadcast_state()
		if state.get("running"):
			await message.reply("⚠️ A broadcast session is already active.")
			return
		await start_broadcast()
		LOCAL_BROADCAST_RUNNING = True

	async def progress_callback(sent: int, failed: int):
		await update_broadcast_progress(sent, failed)

	async def stop_checker() -> bool:
		state = await get_broadcast_state()
		return bool(state.get("stop", False))

	try:
		result = await send_active_broadcast(
			client,
			reply.text or reply.caption or "",
			state={
				"progress_callback": progress_callback,
				"stop_checker": stop_checker,
			},
		)
		await pulse_ui(client, getattr(getattr(message, "chat", None), "id", None), 0.35)
		await message.reply(
			f"⌈ 📡 ᴀᴄᴛɪᴠᴇ ʙʀᴏᴀᴅᴄᴀsᴛ ᴄᴏᴍᴘʟᴇᴛᴇᴅ ⌋\n\n✅ Success: {result.get('success', 0)}\n❌ Failed: {result.get('failed', 0)}"
		)
	finally:
		await finish_broadcast(int(result.get("success", 0)) if "result" in locals() else 0, int(result.get("failed", 0)) if "result" in locals() else 0)
		LOCAL_BROADCAST_RUNNING = False


# ── /stop command ─────────────────────────────────────────────────────────────

@bot.on_message(filters.command("stop"))
async def stop_broadcast_command(client, message):
	global LOCAL_BROADCAST_RUNNING
	logger.info(
		"[CMD] /stop user=%s chat=%s",
		getattr(getattr(message, "from_user", None), "id", None),
		getattr(getattr(message, "chat", None), "id", None),
	)
	if not await enforce_access(client, message):
		return

	if not await _is_emperor_user(message):
		await message.reply("🚫 Emperor access required.")
		return

	await pulse_ui(client, getattr(getattr(message, "chat", None), "id", None), 0.45)

	state = await get_broadcast_state()
	if not state.get("running"):
		await message.reply("No active broadcast is running.")
		return

	await set_broadcast_stop(True)
	logger.info("[BROADCAST] action=cancel requested via /stop by user=%s", getattr(getattr(message, 'from_user', None), 'id', None))
	if not LOCAL_BROADCAST_RUNNING:
		# If process restarted, mark stale run as stopped immediately.
		await finish_broadcast(int(state.get("sent", 0)), int(state.get("failed", 0)))

	latest = await get_broadcast_state()
	await message.reply(
		f"🛑 Broadcast stopped.\n\n✅ Success: {int(latest.get('sent', 0))}\n❌ Failed: {int(latest.get('failed', 0))}"
	)
