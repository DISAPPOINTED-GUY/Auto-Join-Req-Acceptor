from armada.__init__ import FloodWait, asyncio, bot, filters, logger
from armada.database.active_users import get_channel_status, set_status as set_channel_status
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


async def _accept_join_requests(client, channel_id: int, limit: int | None) -> int:
	accepted = 0
	try:
		async for request in client.get_chat_join_requests(channel_id):
			if limit is not None and accepted >= limit:
				break

			user = getattr(request, "user", None) or getattr(request, "from_user", None)
			user_id = getattr(user, "id", None)
			if user_id is None:
				continue

			try:
				await client.approve_chat_join_request(channel_id, int(user_id))
				accepted += 1
			except FloodWait as exc:
				wait_for = int(getattr(exc, "value", 1) or 1)
				await asyncio.sleep(wait_for)
				try:
					await client.approve_chat_join_request(channel_id, int(user_id))
					accepted += 1
				except Exception:
					continue
			except Exception:
				continue
	except Exception:
		return accepted

	return accepted


async def _ensure_channel_not_paused(message, user_id: int, channel_id: int, channel_name: str) -> bool:
	status = await get_channel_status(int(user_id), int(channel_id))
	if status == "paused":
		await message.reply(f"{channel_name}: paused")
		return False
	return True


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
	if not await _ensure_channel_not_paused(message, user_id, channel_id, channel_name):
		logger.warning("[CONTROL] user=%s channel=%s action=acceptall result=paused", user_id, channel_id)
		return
	
	accepted = await _accept_join_requests(client, channel_id, None)
	if accepted <= 0:
		logger.info("[CONTROL] user=%s channel=%s action=acceptall result=no_requests", user_id, channel_id)
		await message.reply("No requests")
		return
	
	logger.info("[CONTROL] user=%s channel=%s action=acceptall result=success count=%s", user_id, channel_id, accepted)
	await message.reply(f"{channel_name}: accepted {accepted}")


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
	if not await _ensure_channel_not_paused(message, user_id, channel_id, channel_name):
		logger.warning("[CONTROL] user=%s channel=%s action=accept result=paused limit=%s", user_id, channel_id, limit)
		return
	
	accepted = await _accept_join_requests(client, channel_id, limit)
	if accepted <= 0:
		logger.info("[CONTROL] user=%s channel=%s action=accept result=no_requests limit=%s", user_id, channel_id, limit)
		await message.reply("No requests")
		return
	
	logger.info("[CONTROL] user=%s channel=%s action=accept result=success count=%s limit=%s", user_id, channel_id, accepted, limit)
	await message.reply(f"{channel_name}: accepted {accepted}")
