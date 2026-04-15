from armada.__init__ import bot, filters
from armada.database.active_users import set_status
from armada.utils.auth import verify_active_user
from armada.resources.others import *


async def _parse_channel_id(message) -> int | None:
	parts = (message.text or "").split(maxsplit=1)
	if len(parts) < 2:
		return None

	value = parts[1].strip()
	if value.startswith("@"):
		return None

	try:
		return int(value)
	except (TypeError, ValueError):
		return None


async def _handle_status_change(client, message, status: str, reply_text: str):
	user = getattr(message, "from_user", None)
	if not user:
		return

	if not await verify_active_user(client, int(user.id)):
		await message.reply(ACCESS_DENIED_TEXT)
		return

	channel_id = await _parse_channel_id(message)
	if channel_id is None:
		await message.reply("Usage: /pause [channel_id]" if status == "paused" else "Usage: /resume [channel_id]")
		return

	await set_status(int(user.id), channel_id, status)
	await message.reply(reply_text)


@bot.on_message(filters.command("pause"))
async def pause_command(client, message):
	await _handle_status_change(client, message, "paused", "⏸ Auto-accept paused")


@bot.on_message(filters.command("resume"))
async def resume_command(client, message):
	await _handle_status_change(client, message, "active", "▶️ Auto-accept resumed")
