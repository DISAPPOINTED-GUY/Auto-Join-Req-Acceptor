import sys

from pyrogram import idle

from armada.__init__ import bot, logger
from armada.__loader__ import load_modules
from armada.utils.moderation_runtime import (
    bootstrap_moderation_runtime,
    shutdown_moderation_runtime,
)

imported_modules = load_modules()

logger.info(
    "All plugins loaded successfully. Modules: %s",
    imported_modules,
)


async def _main():
    logger.info("Starting main bot client...")
    await bot.start()

    logger.info("Bootstrapping moderation runtime...")
    await bootstrap_moderation_runtime()

    logger.info("Dispatcher active. Entering idle...")
    try:
        await idle()
    finally:
        logger.info("Shutting down moderation runtime...")
        await shutdown_moderation_runtime()

        logger.info("Stopping main bot client...")
        await bot.stop()


logger.info("Starting bot...")

try:
    bot.run(_main())
    logger.warning("bot.run() returned — bot has stopped.")
except Exception as e:
    logger.critical(
        "Bot failed to start or crashed: %s",
        e,
        exc_info=True,
    )
    sys.exit(1)
