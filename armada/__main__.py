import time

from armada.__init__ import bot, logger
from armada.__loader__ import load_modules

imported_modules = load_modules()
logger.info(f"All plugins, resources, and utils have been imported successfully. Imported plugins: {imported_modules}")


if __name__ == "__main__":
	logger.info("Starting bot.run()")
	bot.run()
	logger.warning("bot.run() returned unexpectedly; entering keep-alive loop")
	while True:
		time.sleep(60)
