import asyncio
asyncio.set_event_loop(asyncio.new_event_loop())
from armada.__init__ import bot, logger
from armada.__loader__ import load_modules

imported_modules = load_modules()
logger.info(f"All plugins, resources, and utils have been imported successfully. Imported plugins: {imported_modules}")

try:
    bot.run()
except Exception as e:
    logger.critical(f"Bot failed to start or crashed: {e}", exc_info=True)
    import sys
    sys.exit(1)
