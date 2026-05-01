from armada.__init__ import InlineKeyboardButton, InlineKeyboardMarkup, bot, filters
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


@bot.on_message(filters.private & filters.command("help"))
async def help_command(client, message):
	# Help should always be accessible; do not gate behind enforce_access
	await message.reply(HELP_MAIN_TEXT, reply_markup=_help_main_keyboard())
