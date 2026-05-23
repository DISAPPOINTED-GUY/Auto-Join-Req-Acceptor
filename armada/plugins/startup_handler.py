import asyncio

from armada.__init__ import bot, filters, logger
from armada.database.broadcast_state import (
	finish_broadcast,
	get_broadcast_state,
	set_broadcast_panel,
	set_broadcast_paused,
	set_broadcast_stop,
)
from armada.database.pending_messaged_users import promote_pending_messaged_user
from armada.utils.channel_reconcile import ensure_reconcile_worker, run_startup_reconcile_once
from armada.utils.moderation_runtime import bootstrap_moderation_runtime


_STARTUP_RECOVERY_DONE = False
_STARTUP_RECOVERY_LOCK = asyncio.Lock()


async def _recover_stale_broadcast_runtime_state() -> None:
	"""Clear stale persisted broadcast runtime state after process restart."""
	try:
		state = await get_broadcast_state()
		if not bool(state.get("running", False)):
			return

		sent = int(state.get("sent", 0) or 0)
		failed = int(state.get("failed", 0) or 0)
		await finish_broadcast(sent, failed)
		await set_broadcast_paused(False)
		await set_broadcast_stop(False)
		await set_broadcast_panel(None, None)
		logger.warning("Recovered stale broadcast runtime state after restart.")
	except Exception:
		logger.warning("Stale broadcast runtime recovery failed at startup.", exc_info=True)


async def _run_startup_recovery_once(client) -> None:
	global _STARTUP_RECOVERY_DONE
	if _STARTUP_RECOVERY_DONE:
		return

	async with _STARTUP_RECOVERY_LOCK:
		if _STARTUP_RECOVERY_DONE:
			return
		await _recover_stale_broadcast_runtime_state()
		await ensure_reconcile_worker(client)
		await bootstrap_moderation_runtime()
		await run_startup_reconcile_once(client)
		_STARTUP_RECOVERY_DONE = True


async def _promote_interacting_pending_user(update) -> None:
	user = getattr(update, "from_user", None)
	user_id = getattr(user, "id", None)
	if user_id is None:
		return

	try:
		await promote_pending_messaged_user(int(user_id))
	except Exception:
		logger.warning("Pending user promotion failed for %s", user_id, exc_info=True)


@bot.on_message(filters.all, group=-1000)
async def startup_recovery_message(client, message):
	await _run_startup_recovery_once(client)
	await _promote_interacting_pending_user(message)


@bot.on_callback_query(group=-1000)
async def startup_recovery_callback(client, callback_query):
	await _run_startup_recovery_once(client)
	await _promote_interacting_pending_user(callback_query)
