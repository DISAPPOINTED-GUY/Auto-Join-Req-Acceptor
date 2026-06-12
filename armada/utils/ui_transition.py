import asyncio
from pyrogram.enums import ChatAction
import functools


async def pulse_ui(client, chat_id, delay: float = 0.45) -> None:
	try:
		if client is None or chat_id is None:
			return
		await client.send_chat_action(int(chat_id), ChatAction.TYPING)
		await asyncio.sleep(max(0.0, float(delay)))
	except Exception:
		return


def callback_action(delay: float = 0.15):
	def decorator(func):
		@functools.wraps(func)
		async def wrapper(client, callback_query, *args, **kwargs):
			chat_id = None
			message = getattr(callback_query, "message", None)
			if message:
				chat = getattr(message, "chat", None)
				if chat:
					chat_id = getattr(chat, "id", None)
			
			if client and chat_id:
				try:
					await client.send_chat_action(int(chat_id), ChatAction.TYPING)
					await asyncio.sleep(max(0.0, float(delay)))
				except Exception:
					pass
			try:
				return await func(client, callback_query, *args, **kwargs)
			finally:
				if client and chat_id:
					try:
						await client.send_chat_action(int(chat_id), ChatAction.CANCEL)
					except Exception:
						pass
		return wrapper
	return decorator