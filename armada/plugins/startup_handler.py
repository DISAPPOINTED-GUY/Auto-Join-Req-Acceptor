"""Startup helpers for lifecycle adapter initialization.

This module intentionally has no Pyrogram decorators or import-time hooks.
It exposes a callable startup coroutine used by the main runtime sequence.
"""

from armada.__init__ import logger
from armada.integrations import (
	initialize_aiogram,
	is_aiogram_running,
	start_aiogram_polling,
)


_aiogram_initialized = False


async def bootstrap_lifecycle_adapter() -> bool:
	"""Initialize and start the Aiogram lifecycle detector once."""
	global _aiogram_initialized

	if is_aiogram_running():
		logger.info("[STARTUP] Aiogram lifecycle adapter already running")
		return True

	if not _aiogram_initialized:
		logger.info("[STARTUP] Initializing Aiogram lifecycle adapter")
		aiogram_ready = await initialize_aiogram()
		if not aiogram_ready:
			logger.error("[STARTUP] Aiogram initialization failed")
			return False
		_aiogram_initialized = True

	await start_aiogram_polling()
	if is_aiogram_running():
		logger.info("[STARTUP] Aiogram lifecycle adapter started")
		return True

	logger.error("[STARTUP] Aiogram polling task did not start")
	return False
