import sys
import asyncio

from armada.__init__ import bot, logger
from armada.__loader__ import load_modules
from armada.database.broadcast_state import (
	finish_broadcast,
	get_broadcast_state,
	set_broadcast_panel,
	set_broadcast_paused,
	set_broadcast_stop,
)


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


def _run_startup_recovery() -> None:
	"""Run async startup recovery without breaking the main event loop expected by Pyrogram."""
	loop = asyncio.new_event_loop()
	try:
		asyncio.set_event_loop(loop)
		loop.run_until_complete(_recover_stale_broadcast_runtime_state())
	except Exception:
		logger.warning("Startup stale-runtime validation failed.", exc_info=True)
	finally:
		try:
			loop.close()
		except Exception:
			pass
		# Pyrogram's bot.run() uses asyncio.get_event_loop(), so ensure one exists.
		asyncio.set_event_loop(asyncio.new_event_loop())

imported_modules = load_modules()
logger.info(
	"All plugins loaded successfully. Modules: %s",
	imported_modules,
)

_run_startup_recovery()

logger.info("Starting bot...")
try:
	bot.run()
	logger.warning("bot.run() returned — bot has stopped.")
except Exception as e:
	logger.critical("Bot failed to start or crashed: %s", e, exc_info=True)
	sys.exit(1)
