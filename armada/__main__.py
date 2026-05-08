import sys
import asyncio
from pyrogram import idle

from armada.__init__ import bot, logger
from armada.__loader__ import load_modules
from armada.integrations import stop_aiogram_polling
from armada.plugins.startup_handler import bootstrap_lifecycle_adapter

imported_modules = load_modules()
logger.info(
	"All plugins loaded successfully. Modules: %s",
	imported_modules,
)

async def main() -> None:
	"""Run Pyrogram core and lifecycle adapter in one valid async runtime."""
	logger.info("Starting Pyrogram bot...")

	pyrogram_started = False
	try:
		# 1) Start primary framework first.
		await bot.start()
		pyrogram_started = True
		logger.info("Pyrogram started")

		# 2) Start Aiogram lifecycle adapter immediately after Pyrogram is up.
		adapter_started = await bootstrap_lifecycle_adapter()
		if not adapter_started:
			logger.error("Lifecycle adapter failed to start; continuing with Pyrogram core")

		# 3) Keep process alive while both frameworks run.
		await idle()
		logger.warning("Idle loop ended — bot is stopping.")

	except KeyboardInterrupt:
		logger.info("Bot interrupted by user")
	except Exception as e:
		logger.critical("Bot failed to start or crashed: %s", e, exc_info=True)
		raise
	finally:
		# Stop lifecycle adapter first, then stop Pyrogram.
		try:
			await stop_aiogram_polling()
			logger.info("Aiogram polling stopped")
		except Exception as exc:
			logger.warning("Aiogram shutdown error: %s", exc)

		if pyrogram_started:
			try:
				await bot.stop()
				logger.info("Pyrogram stopped")
			except Exception as exc:
				logger.warning("Pyrogram shutdown error: %s", exc)


try:
	asyncio.run(main())
except Exception:
	sys.exit(1)


