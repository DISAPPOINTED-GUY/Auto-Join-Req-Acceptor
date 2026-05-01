from armada.__init__ import InlineKeyboardButton, InlineKeyboardMarkup, bot, filters, logger
from armada.utils.callbacks import generate_channel_selection
from armada.database.active_users import set_status as set_channel_status
from armada.database.pending_paused import clear_channel as clear_pending_channel, get_pending_users, remove_pending_user, get_pending_count
from armada.__init__ import async_user_state_collection
import time
from armada.utils.access_gate import enforce_access
from armada.utils.channel_utils import can_control_channel, get_user_channels, resolve_channel


def _split_args(message) -> list[str]:
	text = (getattr(message, "text", None) or "").strip()
	return text.split()


async def _resolve_target_channel(client, message, channel_input: str | None) -> tuple[int, str] | None:
	user = getattr(message, "from_user", None)
	if not user:
		return None

	if not channel_input:
		channels = await get_user_channels(int(user.id))
		if len(channels) == 1:
			channel_input = str(channels[0])
		else:
			await message.reply("Specify channel")
			return None

	try:
		channel_id = await resolve_channel(client, channel_input)
	except ValueError:
		await message.reply("Invalid channel")
		return None

	allowed, reason = await can_control_channel(int(user.id), int(channel_id))
	if not allowed:
		await message.reply(reason)
		return None

	channel_name = str(channel_id)
	try:
		chat = await client.get_chat(channel_id)
		channel_name = (
			getattr(chat, "title", None)
			or getattr(chat, "username", None)
			or str(channel_id)
		)
	except Exception:
		channel_name = str(channel_id)

	return int(channel_id), str(channel_name)


async def _accept_pending_users(client, channel_id: int, pending_users: list[int], limit: int | None = None) -> int:
	accepted = 0
	for user_id in pending_users:
		if limit is not None and accepted >= limit:
			break

		try:
			await client.approve_chat_join_request(channel_id, int(user_id))
			accepted += 1
			await remove_pending_user(channel_id, int(user_id))
			logger.info(f"[PAUSE_QUEUE] user={user_id} channel={channel_id} action=approve result=success")
		except Exception:
			logger.warning(f"[PAUSE_QUEUE] user={user_id} channel={channel_id} action=approve result=failed")
			continue

	remaining_users = await get_pending_users(channel_id)
	if not remaining_users:
		await clear_pending_channel(channel_id)

	return accepted


def _extract_join_request_user_id(join_request) -> int | None:
	user = getattr(join_request, "user", None) or getattr(join_request, "from_user", None)
	if user is None and isinstance(join_request, dict):
		user = join_request.get("user") or join_request.get("from_user")
	user_id = getattr(user, "id", None)
	if user_id is None:
		return None
	try:
		return int(user_id)
	except Exception:
		return None


async def _fetch_live_join_requests(client, channel_id: int) -> list:
	try:
		result = await client.get_chat_join_requests(int(channel_id))
	except Exception:
		return []

	if result is None:
		return []

	requests = getattr(result, "requests", None)
	if requests is not None:
		return list(requests or [])

	if isinstance(result, (list, tuple)):
		return list(result)

	try:
		return list(result)
	except Exception:
		return []


async def _accept_selective_users(client, channel_id: int, requested_count: int) -> tuple[int, int, int]:
	accepted = 0
	failed = 0
	processed_user_ids: set[int] = set()

	# Step 1: paused queue first
	paused_users = await get_pending_users(channel_id)
	for user_id in paused_users:
		if accepted >= requested_count:
			break

		user_id = int(user_id)
		processed_user_ids.add(user_id)
		try:
			await client.approve_chat_join_request(channel_id, user_id)
			accepted += 1
		except Exception:
			failed += 1
		finally:
			try:
				await remove_pending_user(channel_id, user_id)
			except Exception:
				pass

	# Step 2: live pending requests if still needed
	if accepted < requested_count:
		live_requests = await _fetch_live_join_requests(client, channel_id)
		for join_request in live_requests:
			if accepted >= requested_count:
				break

			user_id = _extract_join_request_user_id(join_request)
			if user_id is None or user_id in processed_user_ids:
				continue

			processed_user_ids.add(user_id)
			try:
				await client.approve_chat_join_request(channel_id, user_id)
				accepted += 1
			except Exception:
				failed += 1

	remaining_counts = await get_pending_count(channel_id, client)
	remaining = int(remaining_counts.get("total", 0) or 0)
	return accepted, failed, remaining
@bot.on_message(filters.command("pause"))
async def pause_command(client, message):
	if not await enforce_access(client, message):
		return

	# Present paginated channel selection UI for pausing
	user = getattr(message, "from_user", None)
	if not user:
		return
	user_id = int(user.id)

	text, markup = await generate_channel_selection(user_id, "pause", page=1)
	try:
		await message.reply(text, reply_markup=markup)
	except Exception:
		await message.reply(text)


@bot.on_message(filters.command("resume"))
async def resume_command(client, message):
	if not await enforce_access(client, message):
		return

	# Present paginated channel selection UI for resuming
	user = getattr(message, "from_user", None)
	if not user:
		return
	user_id = int(user.id)

	text, markup = await generate_channel_selection(user_id, "resume", page=1)
	try:
		await message.reply(text, reply_markup=markup)
	except Exception:
		await message.reply(text)


@bot.on_message(filters.command("acceptall"))
async def acceptall_command(client, message):
	if not await enforce_access(client, message):
		return
	# Present paginated channel selection UI for the user to pick a channel
	user = getattr(message, "from_user", None)
	if not user:
		return
	user_id = int(user.id)

	text, markup = await generate_channel_selection(user_id, "acceptall", page=1)
	# Send as a reply so the user sees the selection UI
	try:
		await message.reply(text, reply_markup=markup)
	except Exception:
		await message.reply(text)


@bot.on_message(filters.command("accept"))
async def accept_command(client, message):
	if not await enforce_access(client, message):
		return
	# New interactive flow: present channel selection UI when no inline args provided
	args = _split_args(message)[1:]
	if not args:
		user = getattr(message, "from_user", None)
		if not user:
			return
		user_id = int(user.id)
		text, markup = await generate_channel_selection(user_id, "accept", page=1)
		try:
			await message.reply(text, reply_markup=markup)
		except Exception:
			await message.reply(text)
		return

	# Legacy: /accept <channel> <num> or /accept <num>
	channel_input = None
	num_str = None
	if len(args) == 1:
		if args[0].lstrip("-").isdigit():
			num_str = args[0]
		else:
			await message.reply("Invalid format")
			return
	elif len(args) == 2:
		channel_input = args[0]
		num_str = args[1]
	else:
		await message.reply("Invalid format")
		return

	if not num_str or not num_str.lstrip("-").isdigit():
		await message.reply("Invalid format")
		return
	limit = int(num_str)
	if limit <= 0:
		await message.reply("Invalid format")
		return

	resolved = await _resolve_target_channel(client, message, channel_input)
	if not resolved:
		return

	channel_id, channel_name = resolved
	user = getattr(message, "from_user", None)
	if not user:
		return
    
	user_id = int(user.id)
	pending_users = await get_pending_users(channel_id)
	accepted = await _accept_pending_users(client, channel_id, pending_users, limit)
	if accepted <= 0:
		logger.info("[CONTROL] user=%s channel=%s action=accept result=no_pending_users limit=%s", user_id, channel_id, limit)
		await message.reply("No pending users to accept")
		return
    
	logger.info("[CONTROL] user=%s channel=%s action=accept result=success count=%s limit=%s", user_id, channel_id, accepted, limit)
	await message.reply(f"✅ Accepted {accepted} users (requested {limit})")


# Message handler: capture numeric reply for interactive /accept flow
@bot.on_message(filters.text)
async def accept_number_reply_handler(client, message):
	user = getattr(message, "from_user", None)
	if not user:
		return
	user_id = int(user.id)

	# Fetch pending accept state
	try:
		state = await async_user_state_collection.find_one({"user_id": user_id}, {"_id": 0, "accept_pending_channel": 1, "accept_pending_total": 1})
	except Exception:
		state = None

	if not state or "accept_pending_channel" not in state:
		return

	# Validate numeric input
	text = (getattr(message, "text", None) or "").strip()
	if not text.lstrip("-").isdigit():
		try:
			await message.reply("Please send a positive integer for how many users to accept.")
		except Exception:
			pass
		return

	num = int(text)
	if num <= 0:
		try:
			await message.reply("Please send a number greater than zero.")
		except Exception:
			pass
		return

	channel_id = int(state.get("accept_pending_channel"))
	total_pending = int(state.get("accept_pending_total", 0) or 0)

	# Clamp to pending total
	if num > total_pending:
		num = total_pending

	# Store the selected channel and requested count in user_state_collection
	try:
		await async_user_state_collection.update_one(
			{"user_id": user_id},
			{
				"$set": {
					"accept_pending_channel": int(channel_id),
					"accept_pending_requested_count": int(num),
					"accept_pending_total": int(total_pending),
					"accept_pending_confirmed_at": int(time.time()),
				}
			},
			upsert=True,
		)
	except Exception:
		pass

	# Selective accept: paused queue first, then live join requests
	accepted, failed, remaining = await _accept_selective_users(client, channel_id, num)

	# Clear state
	try:
		await async_user_state_collection.update_one(
			{"user_id": user_id},
			{
				"$unset": {
					"accept_pending_channel": "",
					"accept_pending_total": "",
					"accept_pending_prompted_at": "",
					"accept_pending_requested_count": "",
					"accept_pending_confirmed_at": "",
				}
			},
			upsert=False,
		)
	except Exception:
		pass

	response_text = (
		f"✅ Accepted: {accepted}\n"
		f"❌ Failed: {failed}\n"
		f"📦 Remaining pending: {remaining}"
	)
	try:
		await message.reply(response_text)
	except Exception:
		pass

	logger.info("[ACCEPT] channel=%s accepted=%s failed=%s remaining=%s", channel_id, accepted, failed, remaining)


# Callback: user selected a channel to accept all
@bot.on_callback_query(filters.regex(r"^acceptall:-?\d+$"))
async def acceptall_selection_callback(client, callback_query):
	if not await enforce_access(client, callback_query):
		return

	user = getattr(callback_query, "from_user", None)
	if not user:
		await callback_query.answer()
		return

	data = getattr(callback_query, "data", "")
	try:
		_, ch_str = data.split(":")
		channel_id = int(ch_str)
	except Exception:
		await callback_query.answer()
		return

	# Permission check
	allowed, reason = await can_control_channel(int(user.id), int(channel_id))
	if not allowed:
		await callback_query.answer(reason, show_alert=True)
		return

	# Immediate UI feedback
	try:
		await callback_query.message.edit_text("⚡ Accepting all pending requests...")
	except Exception:
		pass

	pending_users = await get_pending_users(channel_id)
	accepted = await _accept_pending_users(client, channel_id, pending_users, None)

	# Resolve channel name for response
	channel_name = str(channel_id)
	try:
		chat = await client.get_chat(channel_id)
		channel_name = getattr(chat, "title", None) or getattr(chat, "username", None) or channel_name
	except Exception:
		channel_name = str(channel_id)

	if accepted <= 0:
		logger.info("[CONTROL] user=%s channel=%s action=acceptall result=no_pending_users", int(user.id), channel_id)
		try:
			await callback_query.message.edit_text("No pending users to accept")
		except Exception:
			await callback_query.message.reply("No pending users to accept")
		await callback_query.answer()
		return

	logger.info("[CONTROL] user=%s channel=%s action=acceptall result=success count=%s", int(user.id), channel_id, accepted)
	try:
		await callback_query.message.edit_text(f"✅ Accepted {accepted} users from:\n📢 {channel_name}")
	except Exception:
		await callback_query.message.reply(f"✅ Accepted {accepted} users from:\n📢 {channel_name}")

	await callback_query.answer()


# Pagination navigation for acceptall
@bot.on_callback_query(filters.regex(r"^nav_acceptall:\d+$"))
async def nav_acceptall_callback(client, callback_query):
	if not await enforce_access(client, callback_query):
		return

	user = getattr(callback_query, "from_user", None)
	if not user:
		await callback_query.answer()


	# Callback: user selected a channel to accept limited users (interactive /accept)
	@bot.on_callback_query(filters.regex(r"^accept:-?\d+$"))
	async def accept_selection_callback(client, callback_query):
		if not await enforce_access(client, callback_query):
			return

		user = getattr(callback_query, "from_user", None)
		if not user:
			await callback_query.answer()
			return

		data = getattr(callback_query, "data", "")
		try:
			_, ch_str = data.split(":")
			channel_id = int(ch_str)
		except Exception:
			await callback_query.answer()
			return

		# Permission check
		allowed, reason = await can_control_channel(int(user.id), int(channel_id))
		if not allowed:
			await callback_query.answer(reason, show_alert=True)
			return

		# Get pending totals (paused + live)
		pending_counts = await get_pending_count(channel_id, client)
		total_pending = int(pending_counts.get("total", 0))

		# Ask user how many to accept
		prompt_text = f"⚡ How many users do you want to accept?\n\nPending users: {total_pending}"
		try:
			sent = await callback_query.message.reply_text(prompt_text)
		except Exception:
			try:
				sent = await callback_query.message.edit_text(prompt_text)
			except Exception:
				sent = None

		# Store user state in async_user_state_collection
		try:
			await async_user_state_collection.update_one(
				{"user_id": int(user.id)},
				{
					"$set": {
						"accept_pending_channel": int(channel_id),
						"accept_pending_total": int(total_pending),
						"accept_pending_prompted_at": int(time.time()),
					}
				},
				upsert=True,
			)
		except Exception:
			pass

		await callback_query.answer()


	# Callback: user selected a channel to pause
	@bot.on_callback_query(filters.regex(r"^pause:-?\d+$"))
	async def pause_selection_callback(client, callback_query):
		if not await enforce_access(client, callback_query):
			return

		user = getattr(callback_query, "from_user", None)
		if not user:
			await callback_query.answer()
			return

		data = getattr(callback_query, "data", "")
		try:
			_, ch_str = data.split(":")
			channel_id = int(ch_str)
		except Exception:
			await callback_query.answer()
			return

		# Permission check
		allowed, reason = await can_control_channel(int(user.id), int(channel_id))
		if not allowed:
			await callback_query.answer(reason, show_alert=True)
			return

		# Set paused status (single DB write)
		user_id = int(user.id)
		await set_channel_status(user_id, channel_id, "paused")
		logger.info("[CONTROL] user=%s channel=%s action=pause result=success", user_id, channel_id)

		# Resolve channel name for response
		channel_name = str(channel_id)
		try:
			chat = await client.get_chat(channel_id)
			channel_name = getattr(chat, "title", None) or getattr(chat, "username", None) or channel_name
		except Exception:
			channel_name = str(channel_id)

		# Edit message to confirmation and show Resume button
		resume_kb = InlineKeyboardMarkup([[InlineKeyboardButton("▶ Resume Channel", callback_data=f"resume:{channel_id}")]])
		text = (
			"⏸ Channel Paused\n\n"
			f"📢 {channel_name}\n\n"
			"New join requests will NOT be auto-accepted."
		)
		try:
			await callback_query.message.edit_text(text, reply_markup=resume_kb)
		except Exception:
			try:
				await callback_query.message.reply(text, reply_markup=resume_kb)
			except Exception:
				pass

		await callback_query.answer()


	# Pagination navigation for pause
	@bot.on_callback_query(filters.regex(r"^nav_pause:\d+$"))
	async def nav_pause_callback(client, callback_query):
		if not await enforce_access(client, callback_query):
			return

		user = getattr(callback_query, "from_user", None)
		if not user:
			await callback_query.answer()
			return

		data = getattr(callback_query, "data", "")
		try:
			_, page_str = data.split(":")
			page = int(page_str)
		except Exception:
			await callback_query.answer()


		# Pagination navigation for resume
		@bot.on_callback_query(filters.regex(r"^nav_resume:\d+$"))
		async def nav_resume_callback(client, callback_query):
			if not await enforce_access(client, callback_query):
				return

			user = getattr(callback_query, "from_user", None)
			if not user:
				await callback_query.answer()
				return

			data = getattr(callback_query, "data", "")
			try:
				_, page_str = data.split(":")
				page = int(page_str)
			except Exception:
				await callback_query.answer()
				return

			text, markup = await generate_channel_selection(int(user.id), "resume", page=page)
			try:
				await callback_query.message.edit_text(text, reply_markup=markup)
			except Exception:
				try:
					await callback_query.message.reply(text, reply_markup=markup)
				except Exception:
					pass
			await callback_query.answer()
			return

		text, markup = await generate_channel_selection(int(user.id), "pause", page=page)
		try:
			await callback_query.message.edit_text(text, reply_markup=markup)
		except Exception:
			try:
				await callback_query.message.reply(text, reply_markup=markup)
			except Exception:
				pass
		await callback_query.answer()


	# Resume handler: toggles channel back to active and replaces button with Pause
	@bot.on_callback_query(filters.regex(r"^resume:-?\d+$"))
	async def resume_selection_callback(client, callback_query):
		if not await enforce_access(client, callback_query):
			return

		user = getattr(callback_query, "from_user", None)
		if not user:
			await callback_query.answer()
			return

		data = getattr(callback_query, "data", "")
		try:
			_, ch_str = data.split(":")
			channel_id = int(ch_str)
		except Exception:
			await callback_query.answer()
			return

		# Permission check
		allowed, reason = await can_control_channel(int(user.id), int(channel_id))
		if not allowed:
			await callback_query.answer(reason, show_alert=True)
			return

		user_id = int(user.id)
		await set_channel_status(user_id, channel_id, "active")
		logger.info("[CONTROL] user=%s channel=%s action=resume result=success", user_id, channel_id)

		# Resolve channel name for response
		channel_name = str(channel_id)
		try:
			chat = await client.get_chat(channel_id)
			channel_name = getattr(chat, "title", None) or getattr(chat, "username", None) or channel_name
		except Exception:
			channel_name = str(channel_id)

		pause_kb = InlineKeyboardMarkup([[InlineKeyboardButton("⏸ Pause Channel", callback_data=f"pause:{channel_id}")]])
		text = (
			"▶ Channel Resumed\n\n"
			f"📢 {channel_name}\n\n"
			"Join requests will now be accepted automatically."
		)
		try:
			await callback_query.message.edit_text(text, reply_markup=pause_kb)
		except Exception:
			try:
				await callback_query.message.reply(text, reply_markup=pause_kb)
			except Exception:
				pass

		await callback_query.answer()
		return

	data = getattr(callback_query, "data", "")
	try:
		_, page_str = data.split(":")
		page = int(page_str)
	except Exception:
		await callback_query.answer()
		return

	text, markup = await generate_channel_selection(int(user.id), "acceptall", page=page)
	try:
		await callback_query.message.edit_text(text, reply_markup=markup)
	except Exception:
		try:
			await callback_query.message.reply(text, reply_markup=markup)
		except Exception:
			pass
	await callback_query.answer()
