from armada.__init__ import bot, filters, InlineKeyboardMarkup, InlineKeyboardButton
from armada.utils.auth import is_emperor, verify_active_user
from armada.utils.stats_helper import get_user_stats, get_global_stats
from armada.utils.formatters import format_user_stats, format_global_stats


# =========================
# /stats command
# =========================
@bot.on_message(filters.command("stats"))
async def stats_command(client, message):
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
        await message.reply(format_user_stats(user_stats))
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


# =========================
# CALLBACK HANDLER
# =========================
@bot.on_callback_query(filters.regex("^stats:"))
async def stats_callback(client, callback_query):
    user = getattr(callback_query, "from_user", None)
    if not user:
        return

    user_id = int(user.id)
    data = callback_query.data

    # SECURITY CHECK (only emperors allowed here)
    if not await is_emperor(user_id):
        await callback_query.answer("Not allowed 💀", show_alert=True)
        return

    # =========================
    # GLOBAL STATS
    # =========================
    if data == "stats:global":
        stats = await get_global_stats()
        text = format_global_stats(stats)

        await callback_query.message.edit_text(text)
        return

    # =========================
    # PERSONAL STATS
    # =========================
    if data == "stats:personal":
        if not await verify_active_user(client, user_id):
            await callback_query.message.edit_text(
                "⚠️ You haven’t added me to any channel/group yet."
            )
            return

        stats = await get_user_stats(user_id)
        text = format_user_stats(stats)

        await callback_query.message.edit_text(text)
        return
