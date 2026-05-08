"""
Aiogram lifecycle event detector.

SOLE PURPOSE: Detect bot removal/demotion via my_chat_member updates.
Routes to centralized cleanup_channel_state() for execution.

Aiogram is chosen for this role because:
- Faster my_chat_member detection than Pyrogram polling
- Isolated event handler (no interference with Pyrogram's command processing)
- Instant notification via dedicated update type
"""

import asyncio
from typing import Optional

from aiogram import Bot, Dispatcher, types
from aiogram.fsm.storage.memory import MemoryStorage

from armada.__init__ import logger, BOTTOKEN
from armada.services import cleanup_channel_state


_aiogram_bot: Optional[Bot] = None
_aiogram_dispatcher: Optional[Dispatcher] = None
_aiogram_task: Optional[asyncio.Task] = None
_aiogram_started_event: Optional[asyncio.Event] = None


async def initialize_aiogram() -> bool:
	"""Initialize Aiogram for lifecycle event detection only."""
	global _aiogram_bot, _aiogram_dispatcher
	
	try:
		_aiogram_bot = Bot(token=BOTTOKEN)
		_aiogram_dispatcher = Dispatcher(storage=MemoryStorage())
		
		# Register ONLY my_chat_member handler
		_aiogram_dispatcher.my_chat_member.register(handle_my_chat_member)
		
		logger.info("[AIOGRAM] initialization=success")
		return True
	except Exception as exc:
		logger.error("[AIOGRAM] initialization=failed: %s", exc, exc_info=True)
		return False


async def handle_my_chat_member(update: types.Update) -> None:
	"""
	Detect and handle bot removal/demotion.
	
	Routes to cleanup_channel_state() for execution.
	"""
	try:
		my_chat_member = update.my_chat_member
		if not my_chat_member:
			return
		
		old_status = my_chat_member.old_chat_member.status
		new_status = my_chat_member.new_chat_member.status
		channel_id = my_chat_member.chat.id
		
		# Detect removal or demotion
		was_admin = old_status in {"administrator", "creator"}
		is_admin = new_status in {"administrator", "creator"}
		is_kicked = new_status == "kicked"
		is_left = new_status == "left"
		
		if not was_admin:
			# Bot wasn't admin before, no cleanup needed
			return
		
		if not (is_kicked or is_left or (was_admin and not is_admin)):
			# No removal/demotion detected
			return
		
		# Bot was removed or demoted - trigger cleanup
		logger.info(
			"[AIOGRAM] lifecycle_event detected channel=%s old_status=%s new_status=%s",
			channel_id,
			old_status,
			new_status,
		)
		
		# Execute cleanup via shared service
		reason = "Bot no longer has administrative access."
		if is_kicked:
			reason = "Bot was removed from the channel."
		elif is_left:
			reason = "Bot left the channel."
		
		result = await cleanup_channel_state(channel_id, reason=reason)
		
		logger.info(
			"[AIOGRAM] cleanup_executed channel=%s result=%s",
			channel_id,
			result.get("state_cleaned"),
		)
		
	except Exception as exc:
		logger.error(
			"[AIOGRAM] handle_my_chat_member error: %s",
			exc,
			exc_info=True,
		)


async def start_aiogram_polling() -> None:
	"""Start Aiogram polling in background."""
	global _aiogram_task, _aiogram_started_event
	
	if not _aiogram_dispatcher or not _aiogram_bot:
		logger.error("[AIOGRAM] polling=failed reason=not_initialized")
		return

	if _aiogram_task and not _aiogram_task.done():
		logger.info("[AIOGRAM] polling=already_running")
		return
	
	try:
		logger.info("[AIOGRAM] polling=starting")
		_aiogram_started_event = asyncio.Event()

		async def _run_polling() -> None:
			if _aiogram_started_event:
				_aiogram_started_event.set()
			await _aiogram_dispatcher.start_polling(
				_aiogram_bot,
				allowed_updates=["my_chat_member"],
				skip_updates=False,
			)

		_aiogram_task = asyncio.create_task(_run_polling())
		await _aiogram_started_event.wait()
		logger.info("[AIOGRAM] polling=started")
	except Exception as exc:
		logger.error("[AIOGRAM] polling_failed: %s", exc, exc_info=True)


async def stop_aiogram_polling() -> None:
	"""Stop Aiogram polling gracefully."""
	global _aiogram_task, _aiogram_started_event
	
	try:
		if _aiogram_task:
			_aiogram_task.cancel()
			try:
				await _aiogram_task
			except asyncio.CancelledError:
				pass
		_aiogram_task = None
		_aiogram_started_event = None
		logger.info("[AIOGRAM] polling=stopped")
	except Exception as exc:
		logger.error("[AIOGRAM] stop_failed: %s", exc, exc_info=True)


def is_aiogram_running() -> bool:
	"""Check if Aiogram polling is active."""
	return _aiogram_task is not None and not _aiogram_task.done()

