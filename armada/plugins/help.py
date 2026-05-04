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
	logger.info(
		"[CMD] /help user=%s chat=%s",
		getattr(getattr(message, "from_user", None), "id", None),
		getattr(getattr(message, "chat", None), "id", None),
	)
	# Help should always be accessible; do not gate behind enforce_access
	await message.reply(HELP_MAIN_TEXT, reply_markup=_help_main_keyboard())
