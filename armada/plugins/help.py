from armada.__init__ import InlineKeyboardButton, InlineKeyboardMarkup, bot, filters, logger
from armada.resources.texts.others import HELP_MAIN_TEXT
from armada.utils.ui_transition import pulse_ui


def _help_main_keyboard() -> InlineKeyboardMarkup:
	return InlineKeyboardMarkup(
		[
			[InlineKeyboardButton("⌈ ʙᴀsɪᴄ ᴄᴏᴍᴍᴀɴᴅs ⌋", callback_data="help:basic")],
			[InlineKeyboardButton("⌈ ᴀᴅᴠᴀɴᴄᴇᴅ ᴄᴏᴍᴍᴀɴᴅs ⌋", callback_data="help:advanced")],
			[InlineKeyboardButton("⌈ ᴍᴏʀᴇ ⌋", callback_data="help:others")],
			[InlineKeyboardButton("⌈ ᴄʟᴏsᴇ ⌋", callback_data="close")],
		]
	)


@bot.on_message(filters.private & filters.command("help"))
async def help_command(client, message):
	logger.info(
		"[CMD] /help user=%s chat=%s",
		getattr(getattr(message, "from_user", None), "id", None),
		getattr(getattr(message, "chat", None), "id", None),
	)
	await pulse_ui(client, getattr(getattr(message, "chat", None), "id", None), 0.45)
	# Help should always be accessible; do not gate behind enforce_access
	await message.reply(HELP_MAIN_TEXT, reply_markup=_help_main_keyboard())
