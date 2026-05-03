import logging

from pyrogram.enums import ParseMode

from armada.__init__ import bot

logger = logging.getLogger(__name__)


async def safe_send_message(client, chat_id, text, **kwargs):
	if not bot.is_connected:
		logger.warning("safe_send_message: skipped send to chat=%s — bot is not connected", chat_id)
		return
	try:
		return await client.send_message(
			chat_id=chat_id,
			text=text,
			parse_mode=ParseMode.MARKDOWN,
			**kwargs
		)
	except Exception as exc:
		logger.debug("safe_send_message: markdown send failed for chat=%s, retrying without parse_mode: %s", chat_id, exc)
		# fallback without parse_mode to avoid crash
		return await client.send_message(
			chat_id=chat_id,
			text=text,
			**kwargs
		)
