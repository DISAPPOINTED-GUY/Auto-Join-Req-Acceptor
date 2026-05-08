import sys
import asyncio

from armada.__init__ import bot, logger
from armada.__loader__ import load_modules
from armada.integrations import stop_aiogram_polling

imported_modules = load_modules()
logger.info(
	"All plugins loaded successfully. Modules: %s",
	imported_modules,
)

logger.info("Starting Pyrogram bot...")
try:
	# Start primary Pyrogram client (blocking call)
	# Aiogram will be initialized and started by startup_handler.py
	# when Pyrogram connects, before any updates are processed
	bot.run()
	logger.warning("bot.run() returned — bot has stopped.")
except KeyboardInterrupt:
	logger.info("Bot interrupted by user")
except Exception as e:
	logger.critical("Bot failed to start or crashed: %s", e, exc_info=True)
	sys.exit(1)
finally:
	# Graceful shutdown: stop Aiogram polling
	try:
		asyncio.run(stop_aiogram_polling())
		logger.info("Aiogram polling stopped")
	except Exception as exc:
		logger.warning("Aiogram shutdown error: %s", exc)


