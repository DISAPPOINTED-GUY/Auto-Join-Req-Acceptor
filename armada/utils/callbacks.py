from armada.__init__ import *
from armada.utils.auth import is_emperor, verify_active_user
from armada.utils.stats_helper import get_global_stats, get_user_stats
from armada.utils.formatters import format_global_stats, format_user_stats
from armada.resources.others import *
from pyrogram.errors import MessageNotModified




def _help_main_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("📘 Basic Usage", callback_data="help_basic")],
            [InlineKeyboardButton("⚙️ Advanced Options", callback_data="help_advanced")],
            [InlineKeyboardButton("🧩 Others", callback_data="help_others")],
        ]
    )


def _help_back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="help_back_main")]])


def _help_others_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("💻 Source Code", callback_data="source_code")],
            [InlineKeyboardButton("👑 Contributors", callback_data="contributors")],
            [InlineKeyboardButton("🔙 Back", callback_data="help_back_main")],
        ]
    )


async def _safe_edit_text(callback_query, text: str, reply_markup=None):
    try:
        await callback_query.message.edit_text(text, reply_markup=reply_markup)
    except MessageNotModified:
        pass




async def _ensure_active_user(client, callback_query) -> bool:
    user = getattr(callback_query, "from_user", None)
    if not user or not await verify_active_user(client, int(user.id)):
        await callback_query.message.reply(ACCESS_DENIED_TEXT)
        await callback_query.answer()
        return False

    return True
# Source Code Inline
@bot.on_callback_query(filters.regex("^stats:global$"))
async def stats_global_callback(client, callback_query):
    user = getattr(callback_query, "from_user", None)
    if not user or not await is_emperor(int(user.id)):
        await callback_query.answer("Unauthorized", show_alert=True)
        return

    global_stats = await get_global_stats()
    await callback_query.message.reply(GLOBAL_STATS_HEADER + format_global_stats(global_stats))
    await callback_query.answer()


@bot.on_callback_query(filters.regex("^stats:personal$"))
async def stats_personal_callback(client, callback_query):
    user = getattr(callback_query, "from_user", None)
    if not user or not await is_emperor(int(user.id)):
        await callback_query.answer("Unauthorized", show_alert=True)
        return

    personal_stats = await get_user_stats(int(user.id))
    await callback_query.message.reply(PERSONAL_STATS_HEADER + format_user_stats(personal_stats))
    await callback_query.answer()


@bot.on_callback_query(filters.regex("^help_basic$"))
async def help_basic_callback(client, callback_query):
    await _safe_edit_text(callback_query, HELP_BASIC_TEXT, reply_markup=_help_back_keyboard())
    await callback_query.answer()


@bot.on_callback_query(filters.regex("^help_advanced$"))
async def help_advanced_callback(client, callback_query):
    await _safe_edit_text(callback_query, HELP_ADVANCED_TEXT, reply_markup=_help_back_keyboard())
    await callback_query.answer()


@bot.on_callback_query(filters.regex("^help_others$"))
async def help_others_callback(client, callback_query):
    await _safe_edit_text(callback_query, HELP_OTHERS_TEXT, reply_markup=_help_others_keyboard())
    await callback_query.answer()


@bot.on_callback_query(filters.regex("^help_back_main$"))
async def help_back_main_callback(client, callback_query):
    await _safe_edit_text(callback_query, HELP_MAIN_TEXT, reply_markup=_help_main_keyboard())
    await callback_query.answer()


@bot.on_callback_query(filters.regex("^source_code$"))
async def source_code_callback(client, callback_query):
    text = "💻 SOURCE CODE\n\nSource details are available from the project maintainers."
    await _safe_edit_text(callback_query, text, reply_markup=_help_back_keyboard())
    await callback_query.answer()


@bot.on_callback_query(filters.regex("^contributors$"))
async def contributors_callback(client, callback_query):
    text = "👑 CONTRIBUTORS\n\nContributors list is maintained by the project team."
    await _safe_edit_text(callback_query, text, reply_markup=_help_back_keyboard())
    await callback_query.answer()
