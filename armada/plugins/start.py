from armada.__init__ import InlineKeyboardButton, InlineKeyboardMarkup, bot, filters, logger
from armada.utils.access_gate import enforce_access
from armada.database.users import update_last_active
from armada.resources.texts.others import START_TEXT
from armada.utils.image_loader import send_image
from armada.utils.formatters import safe_caption



def _build_start_markup():
	return InlineKeyboardMarkup(
		[
			[InlineKeyboardButton("➕ Add Me To Channel", url="https://t.me/JoinRequestAcceptorBot?startchannel=Cyberlegends_Network&admin=invite_users+manage_chat")],
			[InlineKeyboardButton("➕ Add Me To Group", url="https://t.me/JoinRequestAcceptorBot?startgroup=Cyberlegends_Network&admin=invite_users+manage_chat")],
		]
	)


@bot.on_message(filters.command("start"))
async def start_command(client, message):
    if not await enforce_access(client, message):
        return

    text = str(getattr(message, "text", "") or "").strip()

    # Handle both:
    # /start
    # /start something
    if not text.startswith("/start"):
        return

    user = getattr(message, "from_user", None)
    if not user:
        return

    await update_last_active(int(user.id))

    # (optional) extract payload if needed later
    parts = text.split(maxsplit=1)
    payload = parts[1] if len(parts) > 1 else None

    # Use robust helper to ensure photo is sent first
    try:
        await send_image(
            client,
            message.chat.id,
            text=safe_caption(START_TEXT),
            reply_markup=_build_start_markup()
        )
    except Exception:
        await message.reply(
            START_TEXT,
            reply_markup=_build_start_markup()
        )

async def send_start_ui(client, chat_id: int | str, text: str | None = None):
	"""Send the same UI and content as `/start` to `chat_id`.

	This helper is safe to call from other modules and respects the same
	formatting and keyboard as the `/start` command.  Pass a custom ``text``
	to override the default start message (e.g. for personalised paused flows).
	"""
	if not bot.is_connected:
		logger.warning("send_start_ui: skipped send to chat=%s — bot is not connected", chat_id)
		return
	effective_text = text if text is not None else START_TEXT
	try:
		await send_image(client, chat_id, text=safe_caption(effective_text), reply_markup=_build_start_markup())
	except Exception:
		# Fallback to plain text if send_image fails
		try:
			await client.send_message(chat_id, safe_caption(effective_text), reply_markup=_build_start_markup())
		except Exception:
			# swallow — caller should handle logging
			pass
