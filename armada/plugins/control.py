from armada.__init__ import bot, filters, logger
from armada.database.active_users import set_status as set_channel_status
from armada.database.pending_paused import clear_channel as clear_pending_channel, get_pending_users, remove_pending_user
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
			logger.info("[PAUSE_QUEUE] user=%s channel=%s action=approve result=success", user_id, channel_id)
		except Exception:
			logger.warning("[PAUSE_QUEUE] user=%s channel=%s action=approve result=failed", user_id, channel_id)
			continue

	remaining_users = await get_pending_users(channel_id)
	if not remaining_users:
		await clear_pending_channel(channel_id)

	return accepted
@bot.on_message(filters.command("pause"))
async def pause_command(client, message):
	if not await enforce_access(client, message):
		return

	args = _split_args(message)[1:]
	channel_input = args[0] if args else None
	resolved = await _resolve_target_channel(client, message, channel_input)
	if not resolved:
		return

	channel_id, channel_name = resolved
	user = getattr(message, "from_user", None)
	if not user:
		return

	user_id = int(user.id)
	await set_channel_status(user_id, channel_id, "paused")
	logger.info("[CONTROL] user=%s channel=%s action=pause result=success", user_id, channel_id)
	await message.reply(f"{channel_name}: paused")


@bot.on_message(filters.command("resume"))
async def resume_command(client, message):
	if not await enforce_access(client, message):
		return

	args = _split_args(message)[1:]
	channel_input = args[0] if args else None
	resolved = await _resolve_target_channel(client, message, channel_input)
	if not resolved:
		return

	channel_id, channel_name = resolved
	user = getattr(message, "from_user", None)
	if not user:
		return

	user_id = int(user.id)
	await set_channel_status(user_id, channel_id, "active")
	logger.info("[CONTROL] user=%s channel=%s action=resume result=success", user_id, channel_id)
	await message.reply(f"{channel_name}: resumed")


@bot.on_message(filters.command("acceptall"))
async def acceptall_command(client, message):
	if not await enforce_access(client, message):
		return

	args = _split_args(message)[1:]
	channel_input = args[0] if args else None
	resolved = await _resolve_target_channel(client, message, channel_input)
	if not resolved:
		return

	channel_id, channel_name = resolved
	user = getattr(message, "from_user", None)
	if not user:
		return
	
	user_id = int(user.id)
	pending_users = await get_pending_users(channel_id)
	accepted = await _accept_pending_users(client, channel_id, pending_users, None)
	if accepted <= 0:
		logger.info("[CONTROL] user=%s channel=%s action=acceptall result=no_pending_users", user_id, channel_id)
		await message.reply("No pending users to accept")
		return
	
	logger.info("[CONTROL] user=%s channel=%s action=acceptall result=success count=%s", user_id, channel_id, accepted)
	await message.reply(f"✅ Accepted {accepted} users")


@bot.on_message(filters.command("accept"))
async def accept_command(client, message):
	if not await enforce_access(client, message):
		return

	args = _split_args(message)[1:]
	if not args:
		await message.reply("Invalid format")
		return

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
