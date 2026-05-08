"""
Startup handler for dual framework initialization.

Initializes Aiogram as soon as Pyrogram connects, not waiting for user messages.

This ensures:
- Aiogram polling is active before bot becomes operational
- No event-loss window during startup
- my_chat_member events are captured immediately
"""

from armada.__init__ import bot, logger
from armada.integrations import initialize_aiogram, start_aiogram_polling


# Flag to ensure Aiogram only initializes once
_aiogram_initialized = False


@bot.on_connect()
async def on_pyrogram_connect():
	"""
	Initialize Aiogram polling immediately when Pyrogram connects.
	
	This handler fires during bot startup, before any updates are processed.
	Guarantees Aiogram polling is active before the system becomes operational.
	"""
	global _aiogram_initialized
	
	if _aiogram_initialized:
		# Already initialized, ignore reconnects
		return
	
	_aiogram_initialized = True
	
	try:
		logger.info("[STARTUP] Pyrogram connected - initializing Aiogram lifecycle handler")
		
		# Initialize Aiogram framework
		aiogram_ready = await initialize_aiogram()
		if not aiogram_ready:
			logger.error("[STARTUP] Aiogram initialization failed - lifecycle events will not be detected")
			return
		
		logger.info("[STARTUP] Aiogram initialized successfully")
		
		# Start Aiogram polling in background
		await start_aiogram_polling()
		logger.info("[STARTUP] Aiogram polling started - lifecycle handler active")
		
	except Exception as exc:
		logger.error(
			"[STARTUP] Failed to initialize Aiogram during connection: %s",
			exc,
			exc_info=True,
		)
