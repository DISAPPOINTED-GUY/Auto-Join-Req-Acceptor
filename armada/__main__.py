import sys

from pyrogram import idle

from armada.__init__ import bot, logger
from armada.__loader__ import load_modules
from armada.utils.moderation_runtime import bootstrap_moderation_runtime, shutdown_moderation_runtime

imported_modules = load_modules()
logger.info(
	"All plugins loaded successfully. Modules: %s",
	imported_modules,
)

async def _main():
	await bootstrap_moderation_runtime()
	try:
		await idle()
	finally:
		await shutdown_moderation_runtime()


logger.info("Starting bot...")
try:
	bot.run(_main())
	logger.warning("bot.run() returned — bot has stopped.")
except Exception as e:
	logger.critical("Bot failed to start or crashed: %s", e, exc_info=True)
	sys.exit(1)
