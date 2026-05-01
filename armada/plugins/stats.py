from armada.__init__ import bot, filters, InlineKeyboardMarkup, InlineKeyboardButton
from armada.utils.auth import is_emperor, verify_active_user
from armada.utils.access_gate import enforce_access
from armada.utils.stats_helper import get_user_stats
from armada.utils.formatters import format_user_stats
from armada.utils.callbacks import generate_channel_selection
from armada.database.user_channels import get_user_channels


# =========================
# /stats command
# =========================
@bot.on_message(filters.private & filters.command("stats"))
async def stats_command(client, message):
    if not await enforce_access(client, message):
        return

    user = getattr(message, "from_user", None)
    if not user:
        return

    user_id = int(user.id)

    # NORMAL USER FLOW → show channel selector for per-channel stats
    if not await is_emperor(user_id):
        if not await verify_active_user(client, user_id):
            await message.reply("⚠️ Add me to a channel/group first to track stats.")
            return

        # Use paginated channel selector
        text, markup = await generate_channel_selection(user_id, "stats", page=1, client=client)
        try:
            await message.reply(text, reply_markup=markup)
        except Exception:
            await message.reply(text)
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


# Callback: user selected a channel to view stats
@bot.on_callback_query(filters.regex(r"^stats:-?\d+$"))
async def stats_channel_callback(client, callback_query):
    if not await enforce_access(client, callback_query):
        return

    user = getattr(callback_query, "from_user", None)
    if not user:
        await callback_query.answer()
        return

    data = getattr(callback_query, "data", "")
    try:
        _, ch_str = data.split(":")
        channel_id = int(ch_str)
    except Exception:
        await callback_query.answer()
        return

    user_id = int(user.id)
    try:
        channels = await get_user_channels(user_id)
    except Exception:
        channels = []

    channel_entry = next((c for c in (channels or []) if int(c.get("channel_id", 0)) == channel_id), None)
    if not channel_entry:
        # Gracefully handle missing channel
        try:
            await callback_query.message.edit_text("⚠️ Channel not found.")
        except Exception:
            try:
                await callback_query.message.reply("⚠️ Channel not found.")
            except Exception:
                pass
        await callback_query.answer()
        return

    total = int(channel_entry.get("accepted_count", 0) or 0)
    # Compute today's count from acceptance_events for accuracy
    try:
        from armada.database.acceptance_events import count_accepts_since
        from datetime import datetime, timezone
        today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        today = await count_accepts_since(channel_id, today_start)
    except Exception:
        today = int(channel_entry.get("accepted_today", 0) or 0)

    # Logging for debugging
    try:
        logger = __import__('logging').getLogger('armada.stats')
        logger.info("[STATS] channel=%s total=%s today=%s", channel_id, total, today)
    except Exception:
        pass
    status = str(channel_entry.get("status", "active") or "active").capitalize()

    # Resolve channel display name
    channel_name = str(channel_id)
    try:
        chat = await client.get_chat(channel_id)
        channel_name = getattr(chat, "title", None) or getattr(chat, "username", None) or channel_name
        # If the active_users mapping lacks a stored name, persist this resolved name for consistency
        try:
            from armada.database.active_users import set_channel_name

            await set_channel_name(user_id, channel_id, channel_name)
        except Exception:
            pass
    except Exception:
        channel_name = str(channel_id)

    text = (
        "📊 <b>Channel Stats</b>\n\n"
        f"📢 <b>{channel_name}</b>\n\n"
        f"👥 Total Accepted: {total}\n"
        f"📅 Accepted Today: {today}\n"
        f"⚙ Status: {status}"
    )

    try:
        await callback_query.message.edit_text(text)
    except Exception:
        try:
            await callback_query.message.reply(text)
        except Exception:
            pass

    await callback_query.answer()


# Pagination navigation for stats
@bot.on_callback_query(filters.regex(r"^nav_stats:\d+$"))
async def nav_stats_callback(client, callback_query):
    if not await enforce_access(client, callback_query):
        return

    user = getattr(callback_query, "from_user", None)
    if not user:
        await callback_query.answer()
        return

    data = getattr(callback_query, "data", "")
    try:
        _, page_str = data.split(":")
        page = int(page_str)
    except Exception:
        await callback_query.answer()
        return

    text, markup = await generate_channel_selection(int(user.id), "stats", page=page, client=client)
    try:
        await callback_query.message.edit_text(text, reply_markup=markup)
    except Exception:
        try:
            await callback_query.message.reply(text, reply_markup=markup)
        except Exception:
            pass
    await callback_query.answer()
