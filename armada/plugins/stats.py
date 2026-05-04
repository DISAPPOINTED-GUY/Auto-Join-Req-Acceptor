from armada.__init__ import bot, filters, InlineKeyboardMarkup, InlineKeyboardButton, logger
from armada.utils.auth import is_emperor, verify_active_user
from armada.utils.access_gate import enforce_access
from armada.utils.stats_helper import get_user_stats
from armada.utils.formatters import format_single_channel_stats
from armada.utils.ui_builder import build_stats_channel_keyboard


# =========================
# /stats command
# =========================
@bot.on_message(filters.command("stats"))
async def stats_command(client, message):
    logger.warning(
        "COMMAND HIT: %s user=%s chat=%s",
        getattr(message, "text", None),
        getattr(getattr(message, "from_user", None), "id", None),
        getattr(getattr(message, "chat", None), "id", None),
    )
    logger.warning("PARSED COMMAND: %s", getattr(message, "command", None))
    if not await enforce_access(client, message):
        return

    user = getattr(message, "from_user", None)
    if not user:
        return

    user_id = int(user.id)

    # NORMAL USER FLOW
    if not await is_emperor(user_id):
        if not await verify_active_user(client, user_id):
            await message.reply("⚠️ Add me to a channel/group first to track stats.")
            return

        user_stats = await get_user_stats(user_id)
        channels = user_stats.get("channels") or []

        if not channels:
            await message.reply("⚠️ No channels linked yet.")
            return

        if len(channels) == 1:
            await message.reply(format_single_channel_stats(channels[0]))
            return

        keyboard = build_stats_channel_keyboard(channels)
        await message.reply("📡 Your Channel Stats:", reply_markup=keyboard)
        return

    # EMPEROR FLOW → SHOW OPTIONS
    keyboard = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("📊 Bot Stats", callback_data="stats:global")],
            [InlineKeyboardButton("📡 Personal Channel Stats", callback_data="stats:personal")],
        ]
    )

    await message.reply(
        "👑 Choose your stats view:",
        reply_markup=keyboard
    )
