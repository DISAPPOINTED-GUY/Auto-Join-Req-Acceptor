from armada.__init__ import asyncio, bot, filters
from armada.utils.auth import is_emperor
from armada.utils.broadcast_helper import (
	send_active_broadcast,
	send_all_broadcast,
	stop_broadcast,
)


BROADCAST_STATE = {
	"running": False,
	"stop": False,
	"success": 0,
	"failed": 0,
	"lock": asyncio.Lock(),
}


async def _is_emperor_user(message) -> bool:
	user = getattr(message, "from_user", None)
	if not user:
		return False
	return await is_emperor(int(user.id))


@bot.on_message(filters.command("broadcast"))
async def broadcast_command(client, message):
	if not await _is_emperor_user(message):
		await message.reply("🚫 Emperor access required.")
		return

	reply = getattr(message, "reply_to_message", None)
	if not reply:
		await message.reply("Reply to a message with /broadcast.")
		return

	async with BROADCAST_STATE["lock"]:
		if BROADCAST_STATE["running"]:
			await message.reply("⚠️ A broadcast is already running.")
			return
		BROADCAST_STATE["running"] = True
		BROADCAST_STATE["stop"] = False
		BROADCAST_STATE["success"] = 0
		BROADCAST_STATE["failed"] = 0

	try:
		result = await send_all_broadcast(client, reply.text or reply.caption or "", state=BROADCAST_STATE)
		await message.reply(
			f"📣 Broadcast completed.\n\n✅ Success: {result.get('success', 0)}\n❌ Failed: {result.get('failed', 0)}"
		)
	finally:
		async with BROADCAST_STATE["lock"]:
			BROADCAST_STATE["running"] = False


@bot.on_message(filters.command("active_broadcast"))
async def active_broadcast_command(client, message):
	if not await _is_emperor_user(message):
		await message.reply("🚫 Emperor access required.")
		return

	reply = getattr(message, "reply_to_message", None)
	if not reply:
		await message.reply("Reply to a message with /active_broadcast.")
		return

	async with BROADCAST_STATE["lock"]:
		if BROADCAST_STATE["running"]:
			await message.reply("⚠️ A broadcast is already running.")
			return
		BROADCAST_STATE["running"] = True
		BROADCAST_STATE["stop"] = False
		BROADCAST_STATE["success"] = 0
		BROADCAST_STATE["failed"] = 0

	try:
		result = await send_active_broadcast(client, reply.text or reply.caption or "", state=BROADCAST_STATE)
		await message.reply(
			f"📡 Active broadcast completed.\n\n✅ Success: {result.get('success', 0)}\n❌ Failed: {result.get('failed', 0)}"
		)
	finally:
		async with BROADCAST_STATE["lock"]:
			BROADCAST_STATE["running"] = False


@bot.on_message(filters.command("stop"))
async def stop_broadcast_command(client, message):
	if not await _is_emperor_user(message):
		await message.reply("🚫 Emperor access required.")
		return

	if not BROADCAST_STATE["running"]:
		await message.reply("No active broadcast is running.")
		return

	stopped = await stop_broadcast(BROADCAST_STATE)
	if stopped:
		async with BROADCAST_STATE["lock"]:
			success = int(BROADCAST_STATE.get("success", 0))
			failed = int(BROADCAST_STATE.get("failed", 0))
		await message.reply(f"🛑 Broadcast stopped.\n\n✅ Success: {success}\n❌ Failed: {failed}")
	else:
		await message.reply("⚠️ Could not stop the broadcast.")
