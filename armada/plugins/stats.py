from armada.__init__ import InlineKeyboardButton, InlineKeyboardMarkup, bot, filters
from armada.utils.auth import is_emperor, verify_active_user
from armada.utils.formatters import format_user_stats
from armada.utils.stats_helper import get_user_stats
from armada.resources.others import *
from armada.utils.callbacks import *



@bot.on_message(filters.command("stats"))
async def stats_command(client, message):
    user = getattr(message, "from_user", None)
    if not user:
        return

    user_id = int(user.id)

    if not await is_emperor(user_id):
        if not await verify_active_user(client, user_id):
            await message.reply(ACCESS_LOCKED_TEXT)
            return

        user_stats = await get_user_stats(user_id)
        await message.reply(format_user_stats(user_stats))
        return

    keyboard = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("📊 Bot Stats", callback_data="stats:global")],
            [InlineKeyboardButton("📡 Personal Channel Stats", callback_data="stats:personal")],
        ]
    )
    await message.reply("Choose a stats view:", reply_markup=keyboard)


