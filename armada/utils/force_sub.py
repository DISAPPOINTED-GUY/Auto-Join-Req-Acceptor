from datetime import datetime, timedelta, timezone

from armada.__init__ import FORCE_SUB_CHANNELS, InlineKeyboardButton, InlineKeyboardMarkup, async_user_state_collection,logger,bot
from armada.utils.message_safe import safe_send_message
from pymongo.errors import DuplicateKeyError
from pyrogram.errors import MessageNotModified, UserNotParticipant


_FORCE_SUB_PROMPT_WINDOW_SECONDS = 45
_FORCE_SUB_PROMPT_INDEX_READY = False

_PENDING_RESUME_COMMANDS = {"accept", "acceptall", "pause", "resume", "notifications", "start", "stats", "dashboard", "help"}

# Re-notify the owner if pending users grow by this many since the last notice.
_PENDING_JUMP_THRESHOLD = 20


async def _ensure_prompt_index() -> None:
	global _FORCE_SUB_PROMPT_INDEX_READY
	if _FORCE_SUB_PROMPT_INDEX_READY:
		return

	await async_user_state_collection.create_index("user_id", unique=True)
	_FORCE_SUB_PROMPT_INDEX_READY = True


_channel_privacy_cache = {}
_FSUB_INDEXES_READY = False


async def _ensure_fsub_indexes() -> None:
	global _FSUB_INDEXES_READY
	if _FSUB_INDEXES_READY:
		return

	from armada.__init__ import async_db
	await async_db['fsub_pending'].create_index([("user_id", 1), ("channel_id", 1)], unique=True)
	await async_db['fsub_join_req'].create_index([("user_id", 1), ("channel_id", 1)], unique=True)
	await async_db['fsub_links'].create_index("channel_id", unique=True)
	_FSUB_INDEXES_READY = True


async def _is_channel_private(client, channel_id: int) -> bool:
	channel_id = int(channel_id)
	if channel_id in _channel_privacy_cache:
		return _channel_privacy_cache[channel_id]
	try:
		chat = await client.get_chat(channel_id)
		is_priv = (chat.username is None)
		_channel_privacy_cache[channel_id] = is_priv
		return is_priv
	except Exception:
		# Fallback: assume private if starting with -100
		return True


async def get_or_create_fsub_link(client, channel_id: int, user_id: int = None) -> str:
	channel_id = int(channel_id)
	await _ensure_fsub_indexes()
	from armada.__init__ import async_db
	fsub_links_collection = async_db['fsub_links']
	fsub_pending_collection = async_db['fsub_pending']

	now = datetime.now(timezone.utc)
	force_new = False

	if user_id is not None:
		pending_doc = await fsub_pending_collection.find_one({"user_id": int(user_id), "channel_id": channel_id})
		if pending_doc and pending_doc.get("verify_attempts", 0) > 3:
			force_new = True
			# Reset verify attempts after generating new link
			await fsub_pending_collection.update_one(
				{"user_id": int(user_id), "channel_id": channel_id},
				{"$set": {"verify_attempts": 0}}
			)

	doc = await fsub_links_collection.find_one({"channel_id": channel_id})
	if doc and not force_new:
		created_at = doc.get("created_at")
		if created_at:
			if created_at.tzinfo is None:
				created_at = created_at.replace(tzinfo=timezone.utc)
			if (now - created_at).total_seconds() < 7200: # 2 hours
				return doc["invite_link"]

	# Create a new join request invite link
	invite = await client.create_chat_invite_link(channel_id, creates_join_request=True)
	url = getattr(invite, "invite_link", None)
	if not url:
		raise RuntimeError(f"Failed to create chat invite link for {channel_id}")

	await fsub_links_collection.update_one(
		{"channel_id": channel_id},
		{
			"$set": {
				"invite_link": url,
				"created_at": now
			}
		},
		upsert=True
	)
	return url


def _status_text(member) -> str:
	raw = getattr(member, "status", None)
	value = getattr(raw, "value", raw)
	return str(value or "").lower()


async def get_unjoined_channels(client, user_id: int) -> list:
	"""Return list of channel IDs from FORCE_SUB_CHANNELS that the user has NOT joined."""
	if not FORCE_SUB_CHANNELS:
		return []

	await _ensure_fsub_indexes()
	from armada.__init__ import async_db
	fsub_join_req_collection = async_db['fsub_join_req']
	fsub_pending_collection = async_db['fsub_pending']

	valid_statuses = {"member", "administrator", "creator", "owner"}
	unjoined = []
	for channel in FORCE_SUB_CHANNELS:
		try:
			is_priv = await _is_channel_private(client, channel)
			if is_priv:
				# Evidence 1: get_chat_member
				is_member = False
				try:
					member = await client.get_chat_member(channel, int(user_id))
					if _status_text(member) in valid_statuses:
						is_member = True
				except UserNotParticipant:
					pass
				except Exception as exc:
					logger.warning(f"Chat member check failed for private channel {channel}: {exc}")

				# Check Evidence 2: db join req collection
				has_join_req = await fsub_join_req_collection.find_one({"user_id": int(user_id), "channel_id": int(channel)}) is not None

				if is_member or has_join_req:
					# Clean up if approved
					if is_member:
						await fsub_pending_collection.delete_one({"user_id": int(user_id), "channel_id": int(channel)})
						await fsub_join_req_collection.delete_one({"user_id": int(user_id), "channel_id": int(channel)})
					continue
				else:
					unjoined.append(channel)
			else:
				# Public channel check
				try:
					member = await client.get_chat_member(channel, int(user_id))
					if _status_text(member) not in valid_statuses:
						unjoined.append(channel)
				except UserNotParticipant:
					unjoined.append(channel)
				except Exception as exc:
					logger.warning(f"Force-sub check failed for public channel {channel}: {exc}")
					unjoined.append(channel)
		except Exception as exc:
			logger.warning(f"Unjoined check failed for channel {channel}: {exc}")
			unjoined.append(channel)

	return unjoined


async def check_force_sub(client, user_id: int) -> bool:
	if not FORCE_SUB_CHANNELS:
		return True

	return not bool(await get_unjoined_channels(client, user_id))


async def get_invite_links(client, channels: list = None, user_id: int = None) -> list:
	"""Return list of (title, url) tuples for the given channels.

	If *channels* is not provided, all FORCE_SUB_CHANNELS are used.
	"""
	if channels is None:
		channels = FORCE_SUB_CHANNELS
	links = []
	await _ensure_fsub_indexes()
	from armada.__init__ import async_db
	fsub_pending_collection = async_db['fsub_pending']

	for channel in channels:
		try:
			is_priv = await _is_channel_private(client, channel)
			if is_priv:
				url = await get_or_create_fsub_link(client, channel, user_id)
				chat = await client.get_chat(channel)
				title = getattr(chat, "title", None) or "Channel"
				links.append((title, url))

				if user_id is not None:
					await fsub_pending_collection.update_one(
						{"user_id": int(user_id), "channel_id": int(channel)},
						{
							"$setOnInsert": {
								"user_id": int(user_id),
								"channel_id": int(channel),
								"verify_attempts": 0,
								"created_at": datetime.now(timezone.utc)
							}
						},
						upsert=True
					)
			else:
				chat = await client.get_chat(channel)
				title = getattr(chat, "title", None) or "Channel"
				url = getattr(chat, "invite_link", None)
				if not url:
					invite = await client.create_chat_invite_link(channel)
					url = getattr(invite, "invite_link", None)
				if url:
					links.append((title, url))
		except Exception as exc:
			logger.warning(f"Could not fetch invite link for channel {channel}: {exc}")

	return links


async def increment_fsub_verify_attempts(user_id: int, channels: list) -> None:
	await _ensure_fsub_indexes()
	from armada.__init__ import async_db
	fsub_pending_collection = async_db['fsub_pending']
	for channel in channels:
		try:
			is_priv = await _is_channel_private(bot, channel)
			if is_priv:
				await fsub_pending_collection.update_one(
					{"user_id": int(user_id), "channel_id": int(channel)},
					{"$inc": {"verify_attempts": 1}},
					upsert=False
				)
		except Exception:
			pass


async def _should_send_force_sub_prompt(user_id: int, window_seconds: int = _FORCE_SUB_PROMPT_WINDOW_SECONDS) -> bool:
	await _ensure_prompt_index()
	now = datetime.now(timezone.utc)
	cutoff = now - timedelta(seconds=max(1, int(window_seconds)))
	try:
		result = await async_user_state_collection.update_one(
			{
				"user_id": int(user_id),
				"$or": [
					{"force_sub_prompt_at": {"$lte": cutoff}},
					{"force_sub_prompt_at": {"$exists": False}},
				],
			},
			{
				"$set": {
					"force_sub_prompt_at": now,
				},
				"$setOnInsert": {
					"user_id": int(user_id),
				},
			},
			upsert=True,
		)
		return bool(result.upserted_id is not None or result.modified_count)
	except DuplicateKeyError:
		# Document already exists and the prompt window has not elapsed yet.
		return False


async def clear_force_sub_prompt(user_id: int) -> None:
	await _ensure_prompt_index()
	await async_user_state_collection.update_one(
		{"user_id": int(user_id)},
		{
			"$unset": {
				"force_sub_prompt_at": "",
				"force_sub_prompt_message_id": "",
				"force_sub_prompt_chat_id": "",
				"force_sub_prompt_text": "",
			}
		},
		upsert=False,
	)


async def store_pending_force_sub_command(user_id: int, command: str, text: str, chat_id: int | None = None, message_id: int | None = None) -> None:
	await _ensure_prompt_index()
	command_name = str(command or "").lstrip("/").split(maxsplit=1)[0].lower()
	if command_name not in _PENDING_RESUME_COMMANDS:
		return
	await async_user_state_collection.update_one(
		{"user_id": int(user_id)},
		{
			"$set": {
				"force_sub_pending_command": command_name,
				"force_sub_pending_text": str(text or ""),
			},
			"$setOnInsert": {"user_id": int(user_id)},
		},
		upsert=True,
	)
	if chat_id is not None:
		await async_user_state_collection.update_one(
			{"user_id": int(user_id)},
			{"$set": {"force_sub_pending_chat_id": int(chat_id)}},
			upsert=False,
		)
	if message_id is not None:
		await async_user_state_collection.update_one(
			{"user_id": int(user_id)},
			{"$set": {"force_sub_pending_message_id": int(message_id)}},
			upsert=False,
		)


async def get_pending_force_sub_command(user_id: int) -> dict:
	await _ensure_prompt_index()
	doc = await async_user_state_collection.find_one(
		{"user_id": int(user_id)},
		{
			"_id": 0,
			"force_sub_pending_command": 1,
			"force_sub_pending_text": 1,
			"force_sub_pending_chat_id": 1,
			"force_sub_pending_message_id": 1,
		},
	)
	return doc or {}


async def clear_pending_force_sub_command(user_id: int) -> None:
	await _ensure_prompt_index()
	await async_user_state_collection.update_one(
		{"user_id": int(user_id)},
		{
			"$unset": {
				"force_sub_pending_command": "",
				"force_sub_pending_text": "",
				"force_sub_pending_chat_id": "",
				"force_sub_pending_message_id": "",
			}
		},
		upsert=False,
	)


async def _get_last_prompt_state(user_id: int) -> dict:
	await _ensure_prompt_index()
	doc = await async_user_state_collection.find_one(
		{"user_id": int(user_id)},
		{
			"_id": 0,
			"force_sub_prompt_message_id": 1,
			"force_sub_prompt_chat_id": 1,
			"force_sub_prompt_text": 1,
		},
	)
	return doc or {}


async def _store_prompt_state(user_id: int, chat_id: int, message_id: int, text: str) -> None:
	await _ensure_prompt_index()
	await async_user_state_collection.update_one(
		{"user_id": int(user_id)},
		{
			"$set": {
				"force_sub_prompt_chat_id": int(chat_id),
				"force_sub_prompt_message_id": int(message_id),
				"force_sub_prompt_text": str(text),
			}
		},
		upsert=True,
	)


async def _edit_existing_prompt_if_possible(client, user_id: int, text: str, markup) -> bool:
	state = await _get_last_prompt_state(user_id)
	chat_id = state.get("force_sub_prompt_chat_id")
	message_id = state.get("force_sub_prompt_message_id")
	last_text = state.get("force_sub_prompt_text")
	if chat_id is None or message_id is None:
		return False

	if str(last_text or "") == str(text):
		return True

	try:
		await client.edit_message_text(int(chat_id), int(message_id), text, reply_markup=markup)
		await _store_prompt_state(user_id, int(chat_id), int(message_id), text)
		return True
	except MessageNotModified:
		return True
	except Exception:
		return False


async def _get_owner_pause_state(owner_id: int) -> dict:
	"""Return the stored pause-notification state for the owner.

	Fields returned: force_sub_notified (bool), last_pending_count (int).
	"""
	await _ensure_prompt_index()
	doc = await async_user_state_collection.find_one(
		{"user_id": int(owner_id)},
		{"_id": 0, "force_sub_notified": 1, "last_pending_count": 1},
	)
	return doc or {}


async def _set_owner_pause_state(owner_id: int, notified: bool, last_pending_count: int | None = None) -> None:
	"""Persist force_sub_notified (and optionally last_pending_count) for the owner."""
	await _ensure_prompt_index()
	update_fields: dict = {"force_sub_notified": bool(notified)}
	if last_pending_count is not None:
		update_fields["last_pending_count"] = int(last_pending_count)
	await async_user_state_collection.update_one(
		{"user_id": int(owner_id)},
		{
			"$set": update_fields,
			"$setOnInsert": {"user_id": int(owner_id)},
		},
		upsert=True,
	)


async def reset_owner_force_sub_notified(owner_id: int) -> None:
	"""Clear the notified flag when the owner passes the force-sub check.

	Call this whenever check_force_sub returns True for an owner so that
	the next failure triggers a fresh notification.
	"""
	await _ensure_prompt_index()
	doc = await async_user_state_collection.find_one(
		{"user_id": int(owner_id)},
		{"_id": 0, "force_sub_notified": 1},
	)
	if doc and doc.get("force_sub_notified"):
		await _set_owner_pause_state(owner_id, notified=False, last_pending_count=0)


async def send_force_sub_owner_pause_notice(client, owner_id: int) -> None:
	"""DM the channel owner a notice when the force-sub check fails.

	Sends once per failure state (state-based, not time-based).
	Re-notifies only if the total pending user count across the owner's
	channels has grown by at least _PENDING_JUMP_THRESHOLD since the
	last notice.
	"""
	try:
		from armada.database.user_channels import get_user_channels
		from armada.database.pending_paused import get_pending_users

		channels_raw = await get_user_channels(owner_id)
		total_pending = 0
		channel_lines = []
		for ch in channels_raw or []:
			ch_id = int(ch.get("channel_id", 0))
			if not ch_id:
				continue
			pending_count = len(await get_pending_users(ch_id))
			total_pending += pending_count
			ch_name = str(ch.get("channel_title") or "").strip()
			if not ch_name:
				uname = str(ch.get("channel_username") or "").strip()
				ch_name = f"@{uname}" if uname and not uname.startswith("@") else uname
			if not ch_name:
				ch_name = "Channel"
			channel_lines.append(f"📢 **{ch_name}**: `{pending_count}` users pending")

		# State-based gate: notify once per failure, re-notify on large pending jump.
		# A negative pending_jump (users cleared) is intentionally < threshold,
		# so it correctly suppresses re-notification when the queue shrinks.
		state = await _get_owner_pause_state(owner_id)
		notified = state.get("force_sub_notified", False)
		last_count = int(state.get("last_pending_count", 0))
		pending_jump = total_pending - last_count

		if notified and pending_jump < _PENDING_JUMP_THRESHOLD:
			return

		channel_block = "\n".join(channel_lines) if channel_lines else "⚠️ No operational channels detected yet. Add the bot to a channel first, then wait for a join request to register the channel."

		links = await get_invite_links(client, user_id=int(owner_id))
		buttons = [
			[InlineKeyboardButton(f"📢 Join {title}", url=url)]
			for title, url in links
		]
		buttons.append([InlineKeyboardButton("⌈ ✅ ɪ'ᴠᴇ ᴊᴏɪɴᴇᴅ — ᴠᴇʀɪғʏ ⌋", callback_data="verify_force_sub")])
		markup = InlineKeyboardMarkup(buttons)

		text = (
			"⌈ 🔒 ᴀᴄᴄᴇss ᴘᴀᴜsᴇᴅ ⌋\n\n"
			"Join the required channels to restore auto-accept access.\n\n"
			f"📋 Your channels:\n{channel_block}\n\n"
			"Pending users remain queued. Use /accept or /acceptall after access is restored.\n\n"
			"Join the channels below to continue."
		)

		await safe_send_message(client, int(owner_id), text, reply_markup=markup)
		await _set_owner_pause_state(owner_id, notified=True, last_pending_count=total_pending)
	except Exception as exc:
		logger.warning("send_force_sub_owner_pause_notice failed for owner %s: %s", owner_id, exc)


async def send_force_sub_prompt(client, update) -> bool:
	try:
		user = getattr(update, "from_user", None)
		if not user:
			return False

		user_id = int(user.id)
		should_send = await _should_send_force_sub_prompt(user_id)

		unjoined = await get_unjoined_channels(client, user_id)
		links = await get_invite_links(client, unjoined, user_id=user_id)
		count = len(unjoined)
		buttons = [
			[InlineKeyboardButton(f"📢 Join {title}", url=url)]
			for title, url in links
		]
		buttons.append([InlineKeyboardButton("⌈ ✅ ɪ'ᴠᴇ ᴊᴏɪɴᴇᴅ — ᴠᴇʀɪғʏ ⌋", callback_data="verify_force_sub")])
		markup = InlineKeyboardMarkup(buttons)
		text = (
			"⌈ 🔒 ᴀᴄᴄᴇss ʀᴇsᴛʀɪᴄᴛᴇᴅ ⌋\n\n"
			f"Join **{count}** required channel{'s' if count != 1 else ''} to restore access.\n\n"
			"Join the channels below, then tap Verify."
		)

		if not should_send:
			edited = await _edit_existing_prompt_if_possible(client, user_id, text, markup)
			if edited:
				return True

		message = getattr(update, "message", None)
		if message is not None:
			try:
				sent = await message.edit_text(text, reply_markup=markup)
				target_message = sent or message
				chat = getattr(target_message, "chat", None)
				chat_id = getattr(chat, "id", None)
				message_id = getattr(target_message, "id", None)
				if chat_id is not None and message_id is not None:
					await _store_prompt_state(user_id, int(chat_id), int(message_id), text)
				return True
			except MessageNotModified:
				target_message = message
				chat = getattr(target_message, "chat", None)
				chat_id = getattr(chat, "id", None)
				message_id = getattr(target_message, "id", None)
				if chat_id is not None and message_id is not None:
					await _store_prompt_state(user_id, int(chat_id), int(message_id), text)
				return True
			except Exception as edit_exc:
				logger.debug("Force-sub prompt edit_text failed for %s, falling back to send: %s", user_id, edit_exc)

		if hasattr(update, "reply"):
			sent = await update.reply(text, reply_markup=markup)
			chat = getattr(sent, "chat", None)
			chat_id = getattr(chat, "id", None)
			message_id = getattr(sent, "id", None)
			if chat_id is not None and message_id is not None:
				await _store_prompt_state(user_id, int(chat_id), int(message_id), text)
			return True

		sent = await safe_send_message(client, user_id, text, reply_markup=markup)
		chat = getattr(sent, "chat", None)
		chat_id = getattr(chat, "id", None)
		message_id = getattr(sent, "id", None)
		if chat_id is not None and message_id is not None:
			await _store_prompt_state(user_id, int(chat_id), int(message_id), text)

		return True
	except Exception as exc:
		logger.warning("Force-sub prompt failed for %s: %s", getattr(getattr(update, 'from_user', None), 'id', 'unknown'), exc)
		try:
			user = getattr(update, "from_user", None)
			if user:
				await clear_force_sub_prompt(int(user.id))
		except Exception:
			pass
		return False
