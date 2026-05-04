from armada.__init__ import InlineKeyboardButton, InlineKeyboardMarkup, bot, filters, logger
from armada.utils.access_gate import enforce_access
from armada.resources.texts.others import HELP_MAIN_TEXT


def _help_main_keyboard() -> InlineKeyboardMarkup:
	return InlineKeyboardMarkup(
		[
			[InlineKeyboardButton("📖 Basic Usage", callback_data="help:basic")],
			[InlineKeyboardButton("⚙️ Advanced Usage", callback_data="help:advanced")],
			[InlineKeyboardButton("📦 Others", callback_data="help:others")],
		]
	)


logger.warning("FILTER BLOCK: handler=help_command reason=chat_type_mismatch")

@bot.on_message(filters.private & filters.command("help"))
async def help_command(client, message):
	logger.warning(
		"COMMAND HIT: %s user=%s chat=%s",
		getattr(message, "text", None),
		getattr(getattr(message, "from_user", None), "id", None),
		getattr(getattr(message, "chat", None), "id", None),
	)
	logger.warning("PARSED COMMAND: %s", getattr(message, "command", None))
	# Help should always be accessible; do not gate behind enforce_access
	try:
		user = getattr(message, "from_user", None)
		logger.info("[HELP_CMD] invoked by user=%s", getattr(user, "id", None))
	except Exception:
		pass
	await message.reply(HELP_MAIN_TEXT, reply_markup=_help_main_keyboard())
