from pyrogram.enums import ParseMode


async def safe_send_message(client, chat_id, text, **kwargs):
	try:
		return await client.send_message(
			chat_id=chat_id,
			text=text,
			parse_mode=ParseMode.MARKDOWN,
			**kwargs
		)
	except Exception:
		# fallback without parse_mode to avoid crash
		return await client.send_message(
			chat_id=chat_id,
			text=text,
			**kwargs
		)
