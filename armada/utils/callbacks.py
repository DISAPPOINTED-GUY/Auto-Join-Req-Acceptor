from armada.__init__ import *
from armada.utils.auth import is_active_user, is_emperor
from armada.utils.access_gate import enforce_access
from armada.utils.force_sub import check_force_sub, clear_force_sub_prompt
from armada.utils.stats_helper import get_global_stats, get_user_stats
from armada.utils.formatters import format_global_stats, format_user_stats
from armada.database.users import update_last_active
from armada.resources.others import *
from pyrogram.errors import MessageNotModified




def _help_main_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("📖 Basic Usage", callback_data="help:basic")],
            [InlineKeyboardButton("⚙️ Advanced Usage", callback_data="help:advanced")],
            [InlineKeyboardButton("📦 Others", callback_data="help:others")],
        ]
    )


def _help_back_main_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="help:main")]])


def _help_others_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("👥 Contributors", callback_data="help:contributors")],
            [InlineKeyboardButton("🌐 Source Code", callback_data="help:source")],
            [InlineKeyboardButton("🔙 Back", callback_data="help:main")],
        ]
    )


def _help_others_back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="help:others")]])


def _stats_back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back to /start", callback_data="start_menu")]])


async def _replace_help_message(callback_query, text: str, reply_markup=None):
    try:
        await callback_query.message.delete()
    except Exception:
        pass

    try:
        await callback_query.message.reply_text(text, reply_markup=reply_markup)
    except Exception:
        pass


async def _safe_delete_message(callback_query):
    try:
        await callback_query.message.delete()
        return True
    except Exception:
        return False


async def _safe_send_message(client, user_id: int, text: str):
    try:
        await client.send_message(user_id, text)
    except Exception:
        pass




async def _ensure_active_user(client, callback_query) -> bool:
    return await enforce_access(client, callback_query)


@bot.on_callback_query(filters.regex("^verify_force_sub$"))
async def verify_force_sub_callback(client, callback_query):
    if not await enforce_access(client, callback_query):
        return

    user = getattr(callback_query, "from_user", None)
    if not user:
        await callback_query.answer()
        return

    user_id = int(user.id)

    if user_id in EMPERORS:
        await clear_force_sub_prompt(user_id)
        await _safe_delete_message(callback_query)
        await _safe_send_message(
            client,
            user_id,
            "Now you can use the bot freely. But you need to be joined again if you leave.",
        )
        await callback_query.answer("Verified")
        return

    if not await is_active_user(user_id):
        await clear_force_sub_prompt(user_id)
        await _safe_delete_message(callback_query)
        await callback_query.answer()
        return

    if await check_force_sub(client, user_id):
        await clear_force_sub_prompt(user_id)
        await _safe_delete_message(callback_query)
        await _safe_send_message(
            client,
            user_id,
            "Now you can use the bot freely. But you need to be joined again if you leave.",
        )
        await callback_query.answer("Verified")
        return

    try:
        await callback_query.message.edit_text(
            "You haven't joined all channels yet.",
            reply_markup=getattr(callback_query.message, "reply_markup", None),
        )
    except MessageNotModified:
        pass
    except Exception:
        pass
    await callback_query.answer("Please join the required channels first.", show_alert=True)
# Source Code Inline
@bot.on_callback_query(filters.regex("^stats:global$"))
async def stats_global_callback(client, callback_query):
    if not await enforce_access(client, callback_query):
        return

    user = getattr(callback_query, "from_user", None)
    if not user or not await is_emperor(int(user.id)):
        await callback_query.answer("Unauthorized", show_alert=True)
        return

    global_stats = await get_global_stats()
    await _replace_help_message(
        callback_query,
        GLOBAL_STATS_HEADER + format_global_stats(global_stats),
        reply_markup=_stats_back_keyboard()
    )
    await callback_query.answer()


@bot.on_callback_query(filters.regex("^stats:personal$"))
async def stats_personal_callback(client, callback_query):
    if not await enforce_access(client, callback_query):
        return

    user = getattr(callback_query, "from_user", None)
    if not user or not await is_emperor(int(user.id)):
        await callback_query.answer("Unauthorized", show_alert=True)
        return

    personal_stats = await get_user_stats(int(user.id))
    await _replace_help_message(
        callback_query,
        PERSONAL_STATS_HEADER + format_user_stats(personal_stats),
        reply_markup=_stats_back_keyboard()
    )
    await callback_query.answer()


@bot.on_callback_query(filters.regex("^help:basic$"))
async def help_basic_callback(client, callback_query):
    if not await enforce_access(client, callback_query):
        return

    await _replace_help_message(callback_query, HELP_BASIC_TEXT, reply_markup=_help_back_main_keyboard())
    await callback_query.answer()


@bot.on_callback_query(filters.regex("^help:advanced$"))
async def help_advanced_callback(client, callback_query):
    if not await enforce_access(client, callback_query):
        return

    await _replace_help_message(callback_query, HELP_ADVANCED_TEXT, reply_markup=_help_back_main_keyboard())
    await callback_query.answer()


@bot.on_callback_query(filters.regex("^help:others$"))
async def help_others_callback(client, callback_query):
    if not await enforce_access(client, callback_query):
        return

    await _replace_help_message(callback_query, HELP_OTHERS_TEXT, reply_markup=_help_others_keyboard())
    await callback_query.answer()


@bot.on_callback_query(filters.regex("^help:main$"))
async def help_back_main_callback(client, callback_query):
    if not await enforce_access(client, callback_query):
        return

    await _replace_help_message(callback_query, HELP_MAIN_TEXT, reply_markup=_help_main_keyboard())
    await callback_query.answer()


@bot.on_callback_query(filters.regex("^help:source$"))
async def source_code_callback(client, callback_query):
    if not await enforce_access(client, callback_query):
        return

    await _replace_help_message(callback_query, HELP_SOURCE_TEXT, reply_markup=_help_others_back_keyboard())
    await callback_query.answer()


@bot.on_callback_query(filters.regex("^help:contributors$"))
async def contributors_callback(client, callback_query):
    if not await enforce_access(client, callback_query):
        return

    keyboard = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("🌐 CyberLegends Network", url="https://t.me/Cyberlegends_Network")],
            [InlineKeyboardButton("🔙 Back", callback_data="help:others")],
        ]
    )
    await _replace_help_message(callback_query, HELP_CONTRIBUTORS_TEXT, reply_markup=keyboard)
    await callback_query.answer()


@bot.on_callback_query(filters.regex("^start_menu$"))
async def start_menu_callback(client, callback_query):
    if not await enforce_access(client, callback_query):
        return

    user = getattr(callback_query, "from_user", None)
    if user:
        await update_last_active(int(user.id))

    markup_keyboard = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("➕ Add Me To Channel", url="https://t.me/Auto_Accept_Join_Requestsss_Bot?startchannel=Cyberlegends_Network&admin=invite_users+manage_chat")],
            [InlineKeyboardButton("➕ Add Me To Group", url="https://t.me/Auto_Accept_Join_Requestsss_Bot?startgroup=Cyberlegends_Network&admin=invite_users+manage_chat")],
        ]
    )
    
    await _replace_help_message(callback_query, START_TEXT, reply_markup=markup_keyboard)
    await callback_query.answer()
