from armada.__init__ import InlineKeyboardButton, InlineKeyboardMarkup, bot, filters
from armada.utils.access_gate import enforce_access


HELP_MAIN_TEXT = "🧠 ARMADA HELP PANEL\n\nChoose a section:"


def _help_main_keyboard() -> InlineKeyboardMarkup:
	return InlineKeyboardMarkup(
		[
			[InlineKeyboardButton("📘 Basic Usage", callback_data="help_basic")],
			[InlineKeyboardButton("⚙️ Advanced Options", callback_data="help_advanced")],
			[InlineKeyboardButton("🧩 Others", callback_data="help_others")],
		]
	)


@bot.on_message(filters.command("help"))
async def help_command(client, message):
	if not await enforce_access(client, message):
		return

	await message.reply(HELP_MAIN_TEXT, reply_markup=_help_main_keyboard())
