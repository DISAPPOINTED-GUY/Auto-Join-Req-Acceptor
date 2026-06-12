import asyncio
from pyrogram.enums import ChatAction


async def pulse_ui(client, chat_id, delay: float = 0.45) -> None:
	try:
		if client is None or chat_id is None:
			return
		await client.send_chat_action(int(chat_id), ChatAction.TYPING)
		await asyncio.sleep(max(0.0, float(delay)))
	except Exception:
		return