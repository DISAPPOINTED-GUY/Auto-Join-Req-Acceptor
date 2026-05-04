from armada.__init__ import asyncio, bot, filters, InlineKeyboardMarkup, InlineKeyboardButton, async_user_state_collection, logger
from armada.database.broadcast_state import (
	finish_broadcast,
	get_broadcast_state,
	set_broadcast_stop,
	start_broadcast,
	update_broadcast_progress,
)
from armada.utils.access_gate import enforce_access
from armada.utils.auth import is_emperor
from armada.utils.broadcast_helper import (
	send_active_broadcast,
	send_all_broadcast,
	send_normal_broadcast,
	send_channels_active_broadcast,
	send_targeted_broadcast,
)


BROADCAST_LOCK = asyncio.Lock()
LOCAL_BROADCAST_RUNNING = False

# ── Audience-selection keyboard ──────────────────────────────────────────────

def _audience_keyboard() -> InlineKeyboardMarkup:
	return InlineKeyboardMarkup(
		[
			[InlineKeyboardButton("📢 All Users", callback_data="broadcast_all")],
			[
				InlineKeyboardButton("👤 Normal Users", callback_data="broadcast_normal"),
				InlineKeyboardButton("⚡ Active Users", callback_data="broadcast_active"),
			],
			[InlineKeyboardButton("🎯 Targeted User", callback_data="broadcast_target")],
		]
	)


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


async def _save_broadcast_awaiting_target(user_id: int, chat_id: int, message_id: int) -> None:
	await async_user_state_collection.update_one(
		{"user_id": int(user_id)},
		{
			"$set": {
				"user_id": int(user_id),
				"mode": "broadcast_awaiting_target",
				"broadcast_chat_id": int(chat_id),
				"broadcast_message_id": int(message_id),
			}
		},
		upsert=True,
	)


async def _get_broadcast_awaiting_target(user_id: int) -> dict | None:
	doc = await async_user_state_collection.find_one(
		{"user_id": int(user_id), "mode": "broadcast_awaiting_target"},
		{"_id": 0, "broadcast_chat_id": 1, "broadcast_message_id": 1},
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


async def _run_broadcast(client, audience_type: str, reply_message, status_message, user_id: int) -> None:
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

	async def progress_callback(sent: int, failed: int):
		await update_broadcast_progress(sent, failed)

	async def stop_checker() -> bool:
		s = await get_broadcast_state()
		return bool(s.get("stop", False))

	broadcast_state = _make_state_callbacks(progress_callback, stop_checker)
	text = reply_message.text or reply_message.caption or ""
	result = {"success": 0, "failed": 0}

	logger.info("Broadcast started — audience: %s", audience_type)

	try:
		if audience_type == "broadcast_all":
			result = await send_all_broadcast(client, text, state=broadcast_state)
		elif audience_type == "broadcast_normal":
			result = await send_normal_broadcast(client, text, state=broadcast_state)
		elif audience_type == "broadcast_active":
			result = await send_channels_active_broadcast(client, text, state=broadcast_state)

		logger.info(
			"Broadcast completed — audience: %s | total targeted: %d | success: %d | failed: %d",
			audience_type,
			result.get("success", 0) + result.get("failed", 0),
			result.get("success", 0),
			result.get("failed", 0),
		)

		label = {
			"broadcast_all": "📢 All Users",
			"broadcast_normal": "👤 Normal Users",
			"broadcast_active": "⚡ Active Users",
		}.get(audience_type, audience_type)

		try:
			await status_message.edit_text(
				f"📣 Broadcast completed.\n\n"
				f"🎯 Audience: {label}\n"
				f"👥 Total targeted: {result.get('success', 0) + result.get('failed', 0)}\n"
				f"✅ Success: {result.get('success', 0)}\n"
				f"❌ Failed: {result.get('failed', 0)}"
			)
		except Exception:
			pass
	finally:
		await finish_broadcast(int(result.get("success", 0)), int(result.get("failed", 0)))
		LOCAL_BROADCAST_RUNNING = False


# ── /broadcast command ────────────────────────────────────────────────────────

@bot.on_message(filters.command("broadcast"))
async def broadcast_command(client, message):
	logger.warning(
		"COMMAND HIT: %s user=%s chat=%s",
		getattr(message, "text", None),
		getattr(getattr(message, "from_user", None), "id", None),
		getattr(getattr(message, "chat", None), "id", None),
	)
	logger.warning("PARSED COMMAND: %s", getattr(message, "command", None))
	if not await enforce_access(client, message):
		return

	if not await _is_emperor_user(message):
		await message.reply("🚫 Emperor access required.")
		return

	reply = getattr(message, "reply_to_message", None)
	if not reply:
		await message.reply("Reply to a message with /broadcast.")
		return

	user_id = int(message.from_user.id)
	await _save_broadcast_pending(user_id, reply.chat.id, reply.id)
	await message.reply(
		"📣 **Select Broadcast Audience:**",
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
		await callback_query.answer("⚠️ Session expired. Please run /broadcast again.", show_alert=True)
		return

	await _clear_broadcast_state(user_id)
	await callback_query.answer()

	# Retrieve the stored reply message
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

	try:
		await callback_query.message.edit_text("⏳ Broadcast in progress…")
	except Exception:
		pass

	await _run_broadcast(client, audience_type, reply_message, callback_query.message, user_id)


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

	# Transition state: now awaiting target user input
	await _save_broadcast_awaiting_target(user_id, pending["broadcast_chat_id"], pending["broadcast_message_id"])
	await callback_query.answer()

	try:
		await callback_query.message.edit_text("🎯 Send the **user_id** or **@username** of the target user:")
	except Exception:
		pass


# ── Targeted-user reply handler ───────────────────────────────────────────────

@bot.on_message(filters.private & filters.text & ~filters.command(["broadcast", "active_broadcast", "stop"]))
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

	text = reply_message.text or reply_message.caption or ""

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
	status_msg = await message.reply("⏳ Sending to targeted user…")
	try:
		result = await send_targeted_broadcast(client, target_id, text, state=broadcast_state)

		logger.info(
			"Broadcast completed — audience: targeted | target_user_id: %d | success: %d | failed: %d",
			target_id,
			result.get("success", 0),
			result.get("failed", 0),
		)

		try:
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
	logger.warning(
		"COMMAND HIT: %s user=%s chat=%s",
		getattr(message, "text", None),
		getattr(getattr(message, "from_user", None), "id", None),
		getattr(getattr(message, "chat", None), "id", None),
	)
	logger.warning("PARSED COMMAND: %s", getattr(message, "command", None))
	if not await enforce_access(client, message):
		return

	if not await _is_emperor_user(message):
		await message.reply("🚫 Emperor access required.")
		return

	reply = getattr(message, "reply_to_message", None)
	if not reply:
		await message.reply("Reply to a message with /active_broadcast.")
		return

	async with BROADCAST_LOCK:
		state = await get_broadcast_state()
		if state.get("running"):
			await message.reply("⚠️ A broadcast is already running.")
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
		await message.reply(
			f"📡 Active broadcast completed.\n\n✅ Success: {result.get('success', 0)}\n❌ Failed: {result.get('failed', 0)}"
		)
	finally:
		await finish_broadcast(int(result.get("success", 0)) if "result" in locals() else 0, int(result.get("failed", 0)) if "result" in locals() else 0)
		LOCAL_BROADCAST_RUNNING = False


# ── /stop command ─────────────────────────────────────────────────────────────

@bot.on_message(filters.command("stop"))
async def stop_broadcast_command(client, message):
	global LOCAL_BROADCAST_RUNNING
	logger.warning(
		"COMMAND HIT: %s user=%s chat=%s",
		getattr(message, "text", None),
		getattr(getattr(message, "from_user", None), "id", None),
		getattr(getattr(message, "chat", None), "id", None),
	)
	logger.warning("PARSED COMMAND: %s", getattr(message, "command", None))
	if not await enforce_access(client, message):
		return

	if not await _is_emperor_user(message):
		await message.reply("🚫 Emperor access required.")
		return

	state = await get_broadcast_state()
	if not state.get("running"):
		await message.reply("No active broadcast is running.")
		return

	await set_broadcast_stop(True)
	if not LOCAL_BROADCAST_RUNNING:
		# If process restarted, mark stale run as stopped immediately.
		await finish_broadcast(int(state.get("sent", 0)), int(state.get("failed", 0)))

	latest = await get_broadcast_state()
	await message.reply(
		f"🛑 Broadcast stopped.\n\n✅ Success: {int(latest.get('sent', 0))}\n❌ Failed: {int(latest.get('failed', 0))}"
	)
