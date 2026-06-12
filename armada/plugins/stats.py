from armada.__init__ import bot, filters, InlineKeyboardMarkup, InlineKeyboardButton, logger
from armada.utils.auth import is_emperor
from armada.utils.access_gate import enforce_access
from armada.utils.stats_helper import get_total_bot_stats
from armada.utils.ui_labels import BTN_CLOSE, BTN_REFRESH
from armada.utils.ui_transition import pulse_ui


# =========================
# /stats command
# =========================
@bot.on_message(filters.command("stats"))
async def stats_command(client, message):
    logger.info(
        "[CMD] /stats user=%s chat=%s",
        getattr(getattr(message, "from_user", None), "id", None),
        getattr(getattr(message, "chat", None), "id", None),
    )
    if not await enforce_access(client, message):
        return

    user = getattr(message, "from_user", None)
    if not user:
        return

    user_id = int(user.id)
    await pulse_ui(client, getattr(getattr(message, "chat", None), "id", None), 0.5)

    # NORMAL USER FLOW
    if not await is_emperor(user_id):
        total_stats = await get_total_bot_stats()
        from armada.utils.formatters import get_last_updated_str
        text = "\n".join(
            [
                "⌈ 📊 ᴏᴘᴇʀᴀᴛɪᴏɴᴀʟ sᴛᴀᴛs ⌋",
                "",
                f"**👤 Total users:** {int(total_stats.get('total_users', 0)):,}",
                f"**🌐 Connected chats:** {int(total_stats.get('connected', 0)):,}",
                f"**📡 Channels:** {int(total_stats.get('total_channels', 0)):,}",
                f"**👥 Groups:** {int(total_stats.get('total_groups', 0)):,}",
                f"**⚙️ Total accepted requests:** {int(total_stats.get('total_accepted', 0)):,}",
                "",
                get_last_updated_str(),
            ]
        )
        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(BTN_REFRESH, callback_data="stats:refresh:normal"),
                    InlineKeyboardButton(BTN_CLOSE, callback_data="close"),
                ]
            ]
        )
        await message.reply(text, reply_markup=keyboard)
        return

    # EMPEROR FLOW → SHOW OPTIONS
    keyboard = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("⌈ 📊 ʙᴏᴛ sᴛᴀᴛs ⌋", callback_data="stats:bot_overview")],
            [InlineKeyboardButton("⌈ 📡 ᴘᴇʀsᴏɴᴀʟ sᴛᴀᴛs ⌋", callback_data="stats:personal")],
            [InlineKeyboardButton(BTN_CLOSE, callback_data="close")],
        ]
    )

    await message.reply(
        "⌈ 📊 sᴛᴀᴛs ᴘᴀɴᴇʟ ⌋\n\nChoose an operational stats panel below.",
        reply_markup=keyboard
    )
