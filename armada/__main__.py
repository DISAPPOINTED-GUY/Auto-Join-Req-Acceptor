import asyncio

from pyrogram import idle

from armada.__init__ import bot, logger
from armada.__loader__ import load_modules

imported_modules = load_modules()
logger.info(f"All plugins, resources, and utils have been imported successfully. Imported plugins: {imported_modules}")

async def main():
	await bot.start()
	logger.info("BOT STARTED")
	await idle()


if __name__ == "__main__":
	asyncio.run(main())
