from armada.__init__ import asyncio, bot, filters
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
)


BROADCAST_LOCK = asyncio.Lock()
LOCAL_BROADCAST_RUNNING = False


async def _is_emperor_user(message) -> bool:
	user = getattr(message, "from_user", None)
	if not user:
		return False
	return await is_emperor(int(user.id))


@bot.on_message(filters.private & filters.command("broadcast"))
async def broadcast_command(client, message):
	global LOCAL_BROADCAST_RUNNING
	if not await enforce_access(client, message):
		return

	if not await _is_emperor_user(message):
		await message.reply("🚫 Emperor access required.")
		return

	reply = getattr(message, "reply_to_message", None)
	if not reply:
		await message.reply("Reply to a message with /broadcast.")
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
		result = await send_all_broadcast(
			client,
			reply.text or reply.caption or "",
			state={
				"progress_callback": progress_callback,
				"stop_checker": stop_checker,
			},
		)
		await message.reply(
			f"📣 Broadcast completed.\n\n✅ Success: {result.get('success', 0)}\n❌ Failed: {result.get('failed', 0)}"
		)
	finally:
		await finish_broadcast(int(result.get("success", 0)) if "result" in locals() else 0, int(result.get("failed", 0)) if "result" in locals() else 0)
		LOCAL_BROADCAST_RUNNING = False


@bot.on_message(filters.private & filters.command("active_broadcast"))
async def active_broadcast_command(client, message):
	global LOCAL_BROADCAST_RUNNING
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


@bot.on_message(filters.private & filters.command("stop"))
async def stop_broadcast_command(client, message):
	global LOCAL_BROADCAST_RUNNING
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
