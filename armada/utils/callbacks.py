from armada.__init__ import *
from armada.utils.auth import is_active_user, is_emperor
from armada.utils.access_gate import enforce_access
from armada.utils.channel_notifications import get_channel_notification, set_channel_notification
from armada.utils.force_sub import check_force_sub, clear_force_sub_prompt, get_unjoined_channels, get_invite_links
from armada.utils.stats_helper import get_global_stats, get_user_stats, get_total_bot_stats, get_channel_lifecycle_stats, get_group_lifecycle_stats
from armada.database.pending_paused import update_last_ping_time, get_pending_users, can_ping_again
from armada.database.channels import get_channel, increment_channel_accept_count
from armada.database.active_users import increment_accept, get_user_notifications_enabled, set_user_notifications_enabled
from armada.database.system import increment_total_accepted
from armada.database.users import add_user
from armada.utils.channel_logger import check_and_log_milestone
from armada.utils.formatters import format_global_stats, format_user_stats, format_single_channel_stats, format_total_bot_stats, format_user_stats_panel, format_channel_lifecycle_stats, format_group_lifecycle_stats, get_last_updated_str
from armada.database.users import update_last_active
from armada.database.user_channels import get_user_channels
from armada.resources.texts.others import *
from armada.utils.channel_utils import resolve_owner_id
from armada.utils.command_cooldown import refresh_cooldown_notice
from armada.utils.ui_labels import (
    BTN_ACCEPT_ALL,
    BTN_ADVANCED_COMMANDS,
    BTN_BACK,
    BTN_BASIC_COMMANDS,
    BTN_BROADCAST,
    BTN_CLOSE,
    BTN_DASHBOARD,
    BTN_MORE,
    BTN_NOTIFICATIONS,
    BTN_PAUSE,
    BTN_REFRESH,
    BTN_REFRESH_LIST,
    BTN_RESUME,
    BTN_SELECT_CHANNEL,
    BTN_STATS,
    BTN_SYNC_ADD,
    BTN_TARGETED_ACCEPT,
)
from armada.utils.ui_builder import build_stats_channel_keyboard
from armada.utils.message_safe import safe_send_message
from armada.utils.ui_transition import pulse_ui
from pyrogram.errors import MessageNotModified
from armada.plugins.start import send_start_ui




def _help_main_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton(BTN_BASIC_COMMANDS, callback_data="help:basic")],
            [InlineKeyboardButton(BTN_ADVANCED_COMMANDS, callback_data="help:advanced")],
            [InlineKeyboardButton(BTN_MORE, callback_data="help:others")],
            [InlineKeyboardButton(BTN_CLOSE, callback_data="close")],
        ]
    )


def _help_back_main_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(BTN_BACK, callback_data="help:main")]])


def _help_others_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("⌈ 👽 ᴄᴏɴᴛʀɪʙᴜᴛᴏʀs ⌋", callback_data="help:contributors")],
            [InlineKeyboardButton("⌈ 🧿 sᴏᴜʀᴄᴇ ᴄᴏᴅᴇ ⌋", callback_data="help:source")],
            [InlineKeyboardButton(BTN_BACK, callback_data="help:main")],
        ]
    )


def _help_others_back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(BTN_BACK, callback_data="help:others")]])


def _help_advanced_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton(BTN_DASHBOARD, callback_data="help:cmd:dashboard"), InlineKeyboardButton(BTN_NOTIFICATIONS, callback_data="help:cmd:notifications")],
            [InlineKeyboardButton(BTN_ACCEPT_ALL, callback_data="help:cmd:acceptall"), InlineKeyboardButton(BTN_TARGETED_ACCEPT, callback_data="help:cmd:accept")],
            [InlineKeyboardButton(BTN_PAUSE, callback_data="help:cmd:pause"), InlineKeyboardButton(BTN_RESUME, callback_data="help:cmd:resume")],
            [InlineKeyboardButton(BTN_BROADCAST, callback_data="help:cmd:broadcast")],
            [InlineKeyboardButton(BTN_STATS, callback_data="help:cmd:stats")],
            [InlineKeyboardButton(BTN_BACK, callback_data="help:main")],
        ]
    )


def _help_broadcast_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton(BTN_BROADCAST, callback_data="help:cmd:broadcast")],
            [InlineKeyboardButton("⌈ ᴀᴄᴛɪᴠᴇ_ʙʀᴏᴀᴅᴄᴀsᴛ ⌋", callback_data="help:cmd:active_broadcast")],
            [InlineKeyboardButton("⌈ sᴛᴏᴘ ⌋", callback_data="help:cmd:stop")],
            [InlineKeyboardButton(BTN_BACK, callback_data="help:advanced")],
        ]
    )


def _help_command_detail_text(command: str) -> str | None:
    command = str(command or "").lower().strip()
    details = {
        "help": (
            "⌈ 📘 /help ⌋\n\n"
            "Open the operational help panel and command reference."
        ),
        "stats": (
            "⌈ 📊 /stats ⌋\n\n"
            "Open the operational stats panels of the bot"
        ),
        "dashboard": (
            "⌈ ⚡ /dashboard ⌋\n\n"
            "**Manage your channels, add new channnels and syncc/recover disconnected ones."
        ),
        "notifications": (
            "⌈ 🔔 /notifications ⌋\n\n"
            "Toggle join-request notifications for your linked channels."
        ),
        "acceptall": (
            "⌈ 📡 /acceptall ⌋\n\n"
            "Accepts all pending join requests for a selected channel.\n"
            "If no channel is supplied, the picker opens first."
        ),
        "accept": (
            "⌈ ⚡ /accept ⌋\n\n"
            "Process a limited batch of pending join requests.\n"
            
        ),
        "pause": (
            "⌈ ⏸ /pause ⌋\n\n"
            "Suspend auto-accept for a selected channel."
        ),
        "resume": (
            "⌈ ▶ /resume ⌋\n\n"
            "Restore auto-accept for a selected channel."
        ),
        "broadcast": (
            "⌈ 📢 ʙʀᴏᴀᴅᴄᴀsᴛ ᴄᴏᴍᴍᴀɴᴅs ⌋\n\n"
            "Use these emperor-only commands to open, manage, and stop broadcast sessions.\n\n"
            "• /broadcast - initialize a broadcast runtime\n"
            "• /active_broadcast - target active users\n"
            "• /stop - stop the active broadcast session"
        ),
    }
    return details.get(command)


def _help_command_back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(BTN_BACK, callback_data="help:advanced")]])


def _stats_back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(BTN_BACK, callback_data="stats")]])


def _stats_emperor_options_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("⌈ ʙᴏᴛ sᴛᴀᴛs ⌋", callback_data="stats:bot_overview")],
            [InlineKeyboardButton("⌈ ᴘᴇʀsᴏɴᴀʟ sᴛᴀᴛs ⌋", callback_data="stats:personal")],
            [InlineKeyboardButton(BTN_CLOSE, callback_data="close")],
        ]
    )


def _stats_bot_overview_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("⌈ ᴛᴏᴛᴀʟ ʙᴏᴛ sᴛᴀᴛs ⌋", callback_data="stats:total")],
            [InlineKeyboardButton("⌈ ᴜsᴇʀ sᴛᴀᴛs ⌋", callback_data="stats:users")],
            [InlineKeyboardButton("⌈ ᴄʜᴀɴɴᴇʟ sᴛᴀᴛs ⌋", callback_data="stats:channels")],
            [InlineKeyboardButton("⌈ ɢʀᴏᴜᴘ sᴛᴀᴛs ⌋", callback_data="stats:groups")],
            [
                InlineKeyboardButton(BTN_BACK, callback_data="stats"),
                InlineKeyboardButton(BTN_CLOSE, callback_data="close"),
            ],
        ]
    )


def _stats_panel_back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(BTN_BACK, callback_data="stats:bot_overview"),
                InlineKeyboardButton(BTN_CLOSE, callback_data="close"),
            ]
        ]
    )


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
    await safe_send_message(client, user_id, text)


class _ReplayableCommandMessage:
    def __init__(self, client, user_id: int, chat_id: int | None, text: str):
        self._client = client
        self.from_user = type("User", (), {"id": int(user_id)})()
        self.chat = type("Chat", (), {"id": int(chat_id) if chat_id is not None else int(user_id)})()
        self.id = int(chat_id) if chat_id is not None else int(user_id)
        self.text = str(text or "")
        self.command = [part for part in self.text.lstrip("/").split() if part]

    async def reply(self, text, reply_markup=None, **kwargs):
        return await self._client.send_message(int(self.chat.id), text, reply_markup=reply_markup, **kwargs)

    async def reply_text(self, text, reply_markup=None, **kwargs):
        return await self.reply(text, reply_markup=reply_markup, **kwargs)

    async def delete(self):
        return None


async def _replay_pending_control_command(client, user_id: int) -> bool:
    try:
        from armada.utils.force_sub import clear_pending_force_sub_command, get_pending_force_sub_command
        from armada.plugins import control as control_plugin
    except Exception:
        logger.warning("failed to load pending control replay helpers for %s", user_id, exc_info=True)
        return False

    state = await get_pending_force_sub_command(int(user_id))
    command_name = str(state.get("force_sub_pending_command") or "").lower()
    pending_text = str(state.get("force_sub_pending_text") or "").strip()
    if command_name not in {"accept", "acceptall", "pause", "resume"} or not pending_text:
        return False

    await clear_pending_force_sub_command(int(user_id))
    replay_message = _ReplayableCommandMessage(
        client,
        int(user_id),
        state.get("force_sub_pending_chat_id"),
        pending_text,
    )

    handlers = {
        "accept": control_plugin.accept_command,
        "acceptall": control_plugin.acceptall_command,
        "pause": control_plugin.pause_command,
        "resume": control_plugin.resume_command,
    }
    handler = handlers.get(command_name)
    if not handler:
        return False

    try:
        await handler(client, replay_message)
        return True
    except Exception:
        logger.warning("failed to replay pending control command for %s (%s)", user_id, command_name, exc_info=True)
        return False

async def _ensure_active_user(client, callback_query) -> bool:
    return await enforce_access(client, callback_query)


async def _notify_owner_for_paused_ping(client, channel_id: int, target_user_id: int, force: bool = False):
    """Shared admin notification flow for paused ping. Preserves existing checks and behavior."""
    # Check 1: Is user still pending?
    pending = await get_pending_users(channel_id)
    pending_ids = [int(x) for x in (pending or [])]
    pending_has_user = int(target_user_id) in pending_ids
    logger.warning(
        "NOTIFY FLOW: user=%s channel=%s pending=%s force=%s",
        target_user_id,
        channel_id,
        pending_has_user,
        force,
    )
    if not pending_has_user and not force:
        logger.warning("[PAUSE_PING] user=%s channel=%s check=pending result=failed", target_user_id, channel_id)
        return

    # Check 2: Are notifications enabled for this channel?
    if not await get_channel_notification(channel_id):
        logger.warning("[PAUSE_PING] user=%s channel=%s check=notifications result=disabled", target_user_id, channel_id)
        return

    # Check 3: Is user on cooldown (already pinged recently)?
    if not await can_ping_again(channel_id, target_user_id, cooldown_seconds=300):
        logger.warning("[PAUSE_PING] user=%s channel=%s check=cooldown result=active", target_user_id, channel_id)
        return

    # Check 4: Does channel have a valid owner?
    owner_id = await resolve_owner_id(channel_id)
    if owner_id is None:
        logger.error("NOTIFY OWNER RESOLUTION FAILED: user=%s channel=%s", target_user_id, channel_id)
        logger.warning("[PAUSE_PING] user=%s channel=%s check=owner_id result=missing result=missing_owner_blocked", target_user_id, channel_id)
        return

    # Check 5: Does the owner have notifications globally enabled?
    if not await get_user_notifications_enabled(owner_id):
        logger.warning("[PAUSE_PING] user=%s channel=%s check=owner_notifications result=disabled owner=%s", target_user_id, channel_id, owner_id)
        return

    # ==== PRE-FLIGHT CHECK: Re-verify critical state before sending ====

    # Re-check pending status (state might have changed)
    pending_recheck = await get_pending_users(channel_id)
    pending_recheck_ids = [int(x) for x in (pending_recheck or [])]
    if int(target_user_id) not in pending_recheck_ids and not force:
        logger.warning("[PAUSE_PING] user=%s channel=%s stage=pre_flight check=pending result=user_no_longer_pending", target_user_id, channel_id)
        return

    # Re-check owner is still valid
    if not owner_id or owner_id <= 0:
        logger.warning("[PAUSE_PING] user=%s channel=%s stage=pre_flight check=owner_id result=invalid owner=%s", target_user_id, channel_id, owner_id)
        return

    # ==== SEND PHASE: All validations passed, safe to send ====

    # Get channel metadata for display
    channel_doc = await get_channel(channel_id)
    # Default to generic label; never expose raw IDs or links
    channel_name = "Channel"
    if channel_doc:
        # Prefer human title, then username
        ch_title = channel_doc.get("channel_title")
        ch_username = channel_doc.get("channel_username")
        if ch_title:
            channel_name = ch_title
        elif ch_username:
            uname = str(ch_username).strip()
            channel_name = f"@{uname}" if not uname.startswith("@") else uname

    # Attempt to derive a friendly label for the user
    user_label = "User"
    try:
        target_user = await client.get_users(target_user_id)
        user_label = getattr(target_user, "first_name", user_label)
    except Exception:
        pass

    admin_text = (
        f"<b>⌈ ⚔️ ᴊᴏɪɴ ʀᴇǫᴜᴇsᴛ ᴘᴀɴᴇʟ ⌋</b>\n\n"
        f"📡 <b>{channel_name}</b>\n"
        f"👤 <a href=\"tg://user?id={target_user_id}\">{user_label}</a>"
    )

    keyboard = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("⌈ ✅ ᴀᴄᴄᴇᴘᴛ ⌋", callback_data=f"paused_admin_accept:{channel_id}:{target_user_id}")],
            [InlineKeyboardButton("⌈ 🔕 ᴅɪsᴀʙʟᴇ ɴᴏᴛɪғɪᴄᴀᴛɪᴏɴs ⌋", callback_data=f"paused_admin_disable:{channel_id}")],
        ]
    )

    # Final notification flag check just before send
    if not await get_channel_notification(channel_id):
        logger.warning("[PAUSE_PING] user=%s channel=%s stage=pre_send check=notifications result=disabled", target_user_id, channel_id)
        return
    if not await get_user_notifications_enabled(owner_id):
        logger.warning("[PAUSE_PING] user=%s channel=%s stage=pre_send check=owner_notifications result=disabled owner=%s", target_user_id, channel_id, owner_id)
        return

    # Send admin notification
    try:
        logger.warning("NOTIFY SENDING TO ADMIN=%s", owner_id)
        await client.send_message(owner_id, admin_text, reply_markup=keyboard, disable_web_page_preview=True)
        logger.info("NOTIFY SENT TO ADMIN=%s", owner_id)
    except Exception as exc:
        logger.error("[PAUSE_PING] user=%s channel=%s stage=send action=notify_owner owner=%s result=send_failed exception=%s", target_user_id, channel_id, owner_id, exc, exc_info=True)
        return

    # Update ping timestamp for cooldown tracking (one-time per 5-min window)
    await update_last_ping_time(channel_id, target_user_id)
    logger.info("[PAUSE_PING] user=%s channel=%s stage=send action=ping_sent owner=%s validation=passed", target_user_id, channel_id, owner_id)


@bot.on_callback_query(filters.regex("^verify_force_sub$"))
async def verify_force_sub_callback(client, callback_query):
    # NOTE: enforce_access is intentionally NOT called here.
    # This handler IS the force-sub verification endpoint; calling enforce_access
    # would cause it to silently return False (without answering the callback query)
    # whenever the user hasn't joined yet, leaving Telegram's loading spinner stuck
    # forever and giving the user no visual feedback at all.

    user = getattr(callback_query, "from_user", None)
    if not user:
        await callback_query.answer()
        return

    user_id = int(user.id)
    await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.45)
    logger.info("Force-sub verify triggered by user %d", user_id)


    if user_id in EMPERORS:
        await clear_force_sub_prompt(user_id)
        await _safe_delete_message(callback_query)
        await _safe_send_message(
            client,
            user_id,
            "✅ **Access Granted**\n\n"
            "🎉 Auto-accept and its other features are now available.\n\n"
            "⚠️ **Note:** You'll need to re-verify if you leave any of the required channels.\n\n"
            
        )
        await callback_query.answer("✅ Verification accepted.")
        return

    if not await is_active_user(user_id):
        await clear_force_sub_prompt(user_id)
        await _safe_delete_message(callback_query)
        await callback_query.answer()
        return

    if await check_force_sub(client, user_id):
        logger.info("Force-sub verified successfully for user %d", user_id)
        await clear_force_sub_prompt(user_id)
        await _safe_delete_message(callback_query)
        await _safe_send_message(
            client,
            user_id,
            "✅ **Access Granted**\n\n"
            "🎉 Auto-accept its other features are now available.\n\n"
            "⚠️ **Note:** You'll need to re-verify if you leave any of the required channels.\n\n"
        )
        
        await _replay_pending_control_command(client, user_id)
        await callback_query.answer("✅ Verification accepted.")
        return

    logger.info("Force-sub check failed (channels not joined) for user %d", user_id)
    unjoined = await get_unjoined_channels(client, user_id)
    from armada.utils.force_sub import increment_fsub_verify_attempts
    await increment_fsub_verify_attempts(user_id, unjoined)
    links = await get_invite_links(client, unjoined, user_id=user_id)
    count = len(unjoined)
    fail_buttons = [
        [InlineKeyboardButton(f"📢 Join {title}", url=url)]
        for title, url in links
    ]
    fail_buttons.append([InlineKeyboardButton("⌈ ✅ ɪ'ᴠᴇ ᴊᴏɪɴᴇᴅ — ᴠᴇʀɪғʏ ⌋", callback_data="verify_force_sub")])
    fail_markup = InlineKeyboardMarkup(fail_buttons)
    fail_text = (
        f"<b>⌈ ⚔️ ᴊᴏɪɴ ʀᴇǫᴜᴇsᴛ ᴘᴀɴᴇʟ ⌋</b>\n\n"
        f"⚠️ Join **{count}** required channel{'s' if count != 1 else ''} to continue.\n\n"
        "Join the remaining channels below, then tap Verify again."
    )
    try:
        await callback_query.message.edit_text(fail_text, reply_markup=fail_markup)
    except MessageNotModified:
        pass
    await callback_query.answer("⚠️ Join all required channels before verifying.", show_alert=True)



@bot.on_callback_query(filters.regex(r"^cooldown:refresh$"))
async def cooldown_refresh_callback(client, callback_query):
    user = getattr(callback_query, "from_user", None)
    if not user:
        await callback_query.answer()
        return

    refreshed = await refresh_cooldown_notice(client, callback_query.message, int(user.id))
    try:
        await callback_query.answer("🔄 Timer refreshed." if refreshed else "ℹ️ Cooldown already expired.", show_alert=False)
    except Exception:
        pass


@bot.on_callback_query(filters.regex(r"^close$"))
async def close_callback(client, callback_query):
    # Delete only the bot message containing the Close button. Ignore errors
    # silently if the message is already deleted or not deletable.
    try:
        await callback_query.message.delete()
    except Exception:
        pass
    try:
        await callback_query.answer()
    except Exception:
        pass

@bot.on_callback_query(filters.regex("^stats$"))
async def stats_main_callback(client, callback_query):
    if not await enforce_access(client, callback_query):
        return

    user = getattr(callback_query, "from_user", None)
    if not user:
        await callback_query.answer()
        return

    user_id = int(user.id)
    await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.5)

    if await is_emperor(user_id):
        await _replace_help_message(
            callback_query,
            "⌈ 📊 sᴛᴀᴛs ᴘᴀɴᴇʟ ⌋\n\nChoose an operational stats panel below.",
            reply_markup=_stats_emperor_options_keyboard(),
        )
        await callback_query.answer()
        return

    # Normal user: show their channel selection list
    user_stats = await get_user_stats(user_id)
    channels = user_stats.get("channels") or []
    if not channels:
        await _replace_help_message(callback_query, "⚠️ No channels linked yet.")
        await callback_query.answer()
        return

    keyboard = build_stats_channel_keyboard(channels)
    keyboard.inline_keyboard.insert(0, [InlineKeyboardButton(BTN_REFRESH_LIST, callback_data="stats:refresh:main")])
    await _replace_help_message(
        callback_query,
        f"📡 Your Channel Stats:\n\n{get_last_updated_str()}",
        reply_markup=keyboard,
    )
    await callback_query.answer()


@bot.on_callback_query(filters.regex("^stats:global$"))
async def stats_global_callback(client, callback_query):
    # Legacy entry point — redirects to Total Bot Stats panel for backward compatibility.
    if not await enforce_access(client, callback_query):
        return

    user = getattr(callback_query, "from_user", None)
    if not user or not await is_emperor(int(user.id)):
        await callback_query.answer("Unauthorized", show_alert=True)
        return

    await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.5)
    total_stats = await get_total_bot_stats()
    await _replace_help_message(
        callback_query,
        format_total_bot_stats(total_stats),
        reply_markup=_stats_panel_back_keyboard(),
    )
    await callback_query.answer()


@bot.on_callback_query(filters.regex("^stats:bot_overview$"))
async def stats_bot_overview_callback(client, callback_query):
    if not await enforce_access(client, callback_query):
        return

    user = getattr(callback_query, "from_user", None)
    if not user or not await is_emperor(int(user.id)):
        await callback_query.answer("Unauthorized", show_alert=True)
        return

    await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.5)
    await _replace_help_message(
        callback_query,
        "⚡ **ARMADA OVERVIEW**\n\nChoose a stats section.",
        reply_markup=_stats_bot_overview_keyboard(),
    )
    await callback_query.answer()


@bot.on_callback_query(filters.regex("^stats:total$"))
async def stats_total_callback(client, callback_query):
    if not await enforce_access(client, callback_query):
        return

    user = getattr(callback_query, "from_user", None)
    if not user or not await is_emperor(int(user.id)):
        await callback_query.answer("Unauthorized", show_alert=True)
        return

    await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.5)
    total_stats = await get_total_bot_stats()
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton(BTN_REFRESH, callback_data="stats:refresh:total")],
        [InlineKeyboardButton(BTN_BACK, callback_data="stats:bot_overview"), InlineKeyboardButton(BTN_CLOSE, callback_data="close")]
    ])
    await _replace_help_message(
        callback_query,
        format_total_bot_stats(total_stats),
        reply_markup=keyboard,
    )
    await callback_query.answer()


@bot.on_callback_query(filters.regex("^stats:users$"))
async def stats_users_callback(client, callback_query):
    if not await enforce_access(client, callback_query):
        return

    user = getattr(callback_query, "from_user", None)
    if not user or not await is_emperor(int(user.id)):
        await callback_query.answer("Unauthorized", show_alert=True)
        return

    await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.5)
    global_stats = await get_global_stats()
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton(BTN_REFRESH, callback_data="stats:refresh:users")],
        [InlineKeyboardButton(BTN_BACK, callback_data="stats:bot_overview"), InlineKeyboardButton(BTN_CLOSE, callback_data="close")]
    ])
    await _replace_help_message(
        callback_query,
        format_user_stats_panel(global_stats),
        reply_markup=keyboard,
    )
    await callback_query.answer()


@bot.on_callback_query(filters.regex("^stats:channels$"))
async def stats_channels_callback(client, callback_query):
    if not await enforce_access(client, callback_query):
        return

    user = getattr(callback_query, "from_user", None)
    if not user or not await is_emperor(int(user.id)):
        await callback_query.answer("Unauthorized", show_alert=True)
        return

    await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.55)
    chan_stats = await get_channel_lifecycle_stats()
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton(BTN_REFRESH, callback_data="stats:refresh:channels")],
        [InlineKeyboardButton(BTN_BACK, callback_data="stats:bot_overview"), InlineKeyboardButton(BTN_CLOSE, callback_data="close")]
    ])
    await _replace_help_message(
        callback_query,
        format_channel_lifecycle_stats(chan_stats),
        reply_markup=keyboard,
    )
    await callback_query.answer()


@bot.on_callback_query(filters.regex("^stats:groups$"))
async def stats_groups_callback(client, callback_query):
    if not await enforce_access(client, callback_query):
        return

    user = getattr(callback_query, "from_user", None)
    if not user or not await is_emperor(int(user.id)):
        await callback_query.answer("Unauthorized", show_alert=True)
        return

    await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.55)
    grp_stats = await get_group_lifecycle_stats()
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton(BTN_REFRESH, callback_data="stats:refresh:groups")],
        [InlineKeyboardButton(BTN_BACK, callback_data="stats:bot_overview"), InlineKeyboardButton(BTN_CLOSE, callback_data="close")]
    ])
    await _replace_help_message(
        callback_query,
        format_group_lifecycle_stats(grp_stats),
        reply_markup=keyboard,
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

    await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.5)
    user_stats = await get_user_stats(int(user.id))
    channels = user_stats.get("channels") or []
    if not channels:
        await _replace_help_message(
            callback_query,
            "📡 No channels linked yet.",
            reply_markup=_stats_back_keyboard(),
        )
        await callback_query.answer()
        return

    keyboard = build_stats_channel_keyboard(channels, back_callback="stats")
    keyboard.inline_keyboard.insert(0, [InlineKeyboardButton(BTN_REFRESH_LIST, callback_data="stats:refresh:personal")])
    await _replace_help_message(
        callback_query,
        f"{PERSONAL_STATS_HEADER}Select a channel:\n\n{get_last_updated_str()}",
        reply_markup=keyboard,
    )
    await callback_query.answer()


@bot.on_callback_query(filters.regex(r"^stats:channel:-?\d+$"))
async def stats_channel_callback(client, callback_query):
    if not await enforce_access(client, callback_query):
        return

    user = getattr(callback_query, "from_user", None)
    if not user:
        await callback_query.answer()
        return

    user_id = int(user.id)
    data = getattr(callback_query, "data", "")
    try:
        channel_id = int(data.split(":")[-1])
    except Exception:
        await callback_query.answer()
        return

    user_stats = await get_user_stats(user_id)
    channels = user_stats.get("channels") or []
    channel_data = next(
        (ch for ch in channels if int(ch.get("channel_id") or 0) == channel_id),
        None,
    )

    if not channel_data:
        await callback_query.answer("⚠️ Operational channel not found.", show_alert=True)
        return

    back_callback = "stats:personal" if await is_emperor(user_id) else "stats"
    text = format_single_channel_stats(channel_data)
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton(BTN_REFRESH, callback_data=f"stats:refresh:channel:{channel_id}")],
        [InlineKeyboardButton("⌈ 🔙 ʙᴀᴄᴋ ⌋", callback_data=back_callback)]
    ])
    await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.5)
    await _replace_help_message(callback_query, text, reply_markup=keyboard)
    await callback_query.answer()


@bot.on_callback_query(filters.regex("^stats:refresh:normal$"))
async def stats_refresh_normal_callback(client, callback_query):
    if not await enforce_access(client, callback_query):
        return

    user = getattr(callback_query, "from_user", None)
    if not user:
        await callback_query.answer()
        return

    await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.5)

    total_stats = await get_total_bot_stats()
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
    try:
        await callback_query.message.edit_text(text, reply_markup=keyboard)
    except Exception:
        pass
    await callback_query.answer("🔄 Stats refreshed.")


@bot.on_callback_query(filters.regex("^stats:refresh:total$"))
async def stats_refresh_total_callback(client, callback_query):
    if not await enforce_access(client, callback_query):
        return
    user = getattr(callback_query, "from_user", None)
    if not user or not await is_emperor(int(user.id)):
        await callback_query.answer("Unauthorized", show_alert=True)
        return

    await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.5)
    total_stats = await get_total_bot_stats()
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton(BTN_REFRESH, callback_data="stats:refresh:total")],
        [InlineKeyboardButton(BTN_BACK, callback_data="stats:bot_overview"), InlineKeyboardButton(BTN_CLOSE, callback_data="close")]
    ])
    try:
        await callback_query.message.edit_text(format_total_bot_stats(total_stats), reply_markup=keyboard)
    except Exception:
        pass
    await callback_query.answer("🔄 Stats refreshed.")


@bot.on_callback_query(filters.regex("^stats:refresh:users$"))
async def stats_refresh_users_callback(client, callback_query):
    if not await enforce_access(client, callback_query):
        return
    user = getattr(callback_query, "from_user", None)
    if not user or not await is_emperor(int(user.id)):
        await callback_query.answer("Unauthorized", show_alert=True)
        return

    await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.5)
    global_stats = await get_global_stats()
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton(BTN_REFRESH, callback_data="stats:refresh:users")],
        [InlineKeyboardButton(BTN_BACK, callback_data="stats:bot_overview"), InlineKeyboardButton(BTN_CLOSE, callback_data="close")]
    ])
    try:
        await callback_query.message.edit_text(format_user_stats_panel(global_stats), reply_markup=keyboard)
    except Exception:
        pass
    await callback_query.answer("🔄 Stats refreshed.")


@bot.on_callback_query(filters.regex("^stats:refresh:channels$"))
async def stats_refresh_channels_callback(client, callback_query):
    if not await enforce_access(client, callback_query):
        return
    user = getattr(callback_query, "from_user", None)
    if not user or not await is_emperor(int(user.id)):
        await callback_query.answer("Unauthorized", show_alert=True)
        return

    await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.55)
    chan_stats = await get_channel_lifecycle_stats()
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton(BTN_REFRESH, callback_data="stats:refresh:channels")],
        [InlineKeyboardButton(BTN_BACK, callback_data="stats:bot_overview"), InlineKeyboardButton(BTN_CLOSE, callback_data="close")]
    ])
    try:
        await callback_query.message.edit_text(format_channel_lifecycle_stats(chan_stats), reply_markup=keyboard)
    except Exception:
        pass
    await callback_query.answer("🔄 Stats refreshed.")


@bot.on_callback_query(filters.regex("^stats:refresh:groups$"))
async def stats_refresh_groups_callback(client, callback_query):
    if not await enforce_access(client, callback_query):
        return
    user = getattr(callback_query, "from_user", None)
    if not user or not await is_emperor(int(user.id)):
        await callback_query.answer("Unauthorized", show_alert=True)
        return

    await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.55)
    grp_stats = await get_group_lifecycle_stats()
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton(BTN_REFRESH, callback_data="stats:refresh:groups")],
        [InlineKeyboardButton(BTN_BACK, callback_data="stats:bot_overview"), InlineKeyboardButton(BTN_CLOSE, callback_data="close")]
    ])
    try:
        await callback_query.message.edit_text(format_group_lifecycle_stats(grp_stats), reply_markup=keyboard)
    except Exception:
        pass
    await callback_query.answer("🔄 Stats refreshed.")


@bot.on_callback_query(filters.regex("^stats:refresh:personal$"))
async def stats_refresh_personal_callback(client, callback_query):
    if not await enforce_access(client, callback_query):
        return

    user = getattr(callback_query, "from_user", None)
    if not user or not await is_emperor(int(user.id)):
        await callback_query.answer("Unauthorized", show_alert=True)
        return

    await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.5)
    user_stats = await get_user_stats(int(user.id))
    channels = user_stats.get("channels") or []
    if not channels:
        await callback_query.message.edit_text(
            "📡 No channels linked yet.",
            reply_markup=_stats_back_keyboard(),
        )
        await callback_query.answer()
        return

    keyboard = build_stats_channel_keyboard(channels, back_callback="stats")
    keyboard.inline_keyboard.insert(0, [InlineKeyboardButton(BTN_REFRESH_LIST, callback_data="stats:refresh:personal")])
    text = f"{PERSONAL_STATS_HEADER}Select a channel:\n\n{get_last_updated_str()}"
    try:
        await callback_query.message.edit_text(text, reply_markup=keyboard)
    except Exception:
        pass
    await callback_query.answer("🔄 Stats list refreshed.")


@bot.on_callback_query(filters.regex("^stats:refresh:main$"))
async def stats_refresh_main_callback(client, callback_query):
    if not await enforce_access(client, callback_query):
        return

    user = getattr(callback_query, "from_user", None)
    if not user:
        await callback_query.answer()
        return

    user_id = int(user.id)
    await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.5)

    user_stats = await get_user_stats(user_id)
    channels = user_stats.get("channels") or []
    if not channels:
        await callback_query.message.edit_text("⚠️ No channels linked yet.")
        await callback_query.answer()
        return

    keyboard = build_stats_channel_keyboard(channels)
    keyboard.inline_keyboard.insert(0, [InlineKeyboardButton(BTN_REFRESH_LIST, callback_data="stats:refresh:main")])
    text = f"📡 Your Channel Stats:\n\n{get_last_updated_str()}"
    try:
        await callback_query.message.edit_text(text, reply_markup=keyboard)
    except Exception:
        pass
    await callback_query.answer("🔄 Stats list refreshed.")


@bot.on_callback_query(filters.regex(r"^stats:refresh:channel:-?\d+$"))
async def stats_refresh_channel_callback(client, callback_query):
    if not await enforce_access(client, callback_query):
        return
    user = getattr(callback_query, "from_user", None)
    if not user:
        await callback_query.answer()
        return

    user_id = int(user.id)
    data = getattr(callback_query, "data", "")
    try:
        channel_id = int(data.split(":")[-1])
    except Exception:
        await callback_query.answer()
        return

    await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.5)

    user_stats = await get_user_stats(user_id)
    channels = user_stats.get("channels") or []
    channel_data = next(
        (ch for ch in channels if int(ch.get("channel_id") or 0) == channel_id),
        None,
    )

    if not channel_data:
        await callback_query.answer("⚠️ Operational channel not found.", show_alert=True)
        return

    back_callback = "stats:personal" if await is_emperor(user_id) else "stats"
    text = format_single_channel_stats(channel_data)
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton(BTN_REFRESH, callback_data=f"stats:refresh:channel:{channel_id}")],
        [InlineKeyboardButton("⌈ 🔙 ʙᴀᴄᴋ ⌋", callback_data=back_callback)]
    ])
    try:
        await callback_query.message.edit_text(text, reply_markup=keyboard)
    except Exception:
        pass
    await callback_query.answer("🔄 Channel stats refreshed.")



@bot.on_callback_query(filters.regex("^help:basic$"))
async def help_basic_callback(client, callback_query):
    await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.4)
    await _replace_help_message(callback_query, HELP_BASIC_TEXT, reply_markup=_help_back_main_keyboard())
    await callback_query.answer()


@bot.on_callback_query(filters.regex("^help:advanced$"))
async def help_advanced_callback(client, callback_query):
    await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.45)
    text = (
        "⚙️ **Advanced Commands**\n\n"
        "Choose a command below to see what it does and how to use it."
    )
    await _replace_help_message(callback_query, text, reply_markup=_help_advanced_keyboard())
    await callback_query.answer()


@bot.on_callback_query(filters.regex("^help:others$"))
async def help_others_callback(client, callback_query):
    await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.4)
    await _replace_help_message(callback_query, HELP_OTHERS_TEXT, reply_markup=_help_others_keyboard())
    await callback_query.answer()


@bot.on_callback_query(filters.regex("^help:main$"))
async def help_back_main_callback(client, callback_query):
    await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.4)
    await _replace_help_message(callback_query, HELP_MAIN_TEXT, reply_markup=_help_main_keyboard())
    await callback_query.answer()


@bot.on_callback_query(filters.regex("^help:source$"))
async def source_code_callback(client, callback_query):
    await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.4)
    await _replace_help_message(callback_query, HELP_SOURCE_TEXT, reply_markup=_help_others_back_keyboard())
    await callback_query.answer()


@bot.on_callback_query(filters.regex("^help:contributors$"))
async def contributors_callback(client, callback_query):
    keyboard = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("🌐 CyberLegends Network", url="https://t.me/Cyberlegends_Network")],
            [InlineKeyboardButton(BTN_BACK, callback_data="help:others")],
        ]
    )
    await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.4)
    await _replace_help_message(callback_query, HELP_CONTRIBUTORS_TEXT, reply_markup=keyboard)
    await callback_query.answer()


@bot.on_callback_query(filters.regex(r"^help:cmd:[a-z_]+$"))
async def help_command_detail_callback(client, callback_query):
    data = str(getattr(callback_query, "data", ""))
    try:
        command = data.split(":", 2)[2]
    except Exception:
        await callback_query.answer()
        return

    text = _help_command_detail_text(command)
    if not text:
        await callback_query.answer("Command not found", show_alert=True)
        return

    await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.45)
    if command == "broadcast":
        await _replace_help_message(callback_query, text, reply_markup=_help_broadcast_keyboard())
        await callback_query.answer()
        return

    await _replace_help_message(callback_query, text, reply_markup=_help_command_back_keyboard())
    await callback_query.answer()


@bot.on_callback_query(filters.regex("^start_menu$"))
async def start_menu_callback(client, callback_query):
    await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.15)
    if not await enforce_access(client, callback_query):
        return

    user = getattr(callback_query, "from_user", None)
    if user:
        await update_last_active(int(user.id))

    markup_keyboard = InlineKeyboardMarkup(
        [
			[InlineKeyboardButton("➕ Add Me To Channel", url="https://t.me/Auto_Accept_Join_Requestsss_Bot?startchannel=Cyberlegends_Network&admin=invite_users+promote_members+ban_users")],
			[InlineKeyboardButton("➕ Add Me To Group", url="https://t.me/Auto_Accept_Join_Requestsss_Bot?startgroup=Cyberlegends_Network&admin=invite_users+promote_members+ban_users")],
        ]
    )
    
    await _replace_help_message(callback_query, START_TEXT, reply_markup=markup_keyboard)
    await callback_query.answer()



@bot.on_callback_query(filters.regex(r"^ping_paused:-?\d+:\d+$"))
async def paused_ping_user_callback(client, callback_query):
    await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.15)
    user = getattr(callback_query, "from_user", None)
    if not user:
        await callback_query.answer()
        return

    data = getattr(callback_query, "data", "")
    try:
        _, ch_str, _ = data.split(":")
        channel_id = int(ch_str)
    except Exception:
        await callback_query.answer()
        return

    target_user_id = int(getattr(callback_query.from_user, "id", 0))

    # only original requester may press their ping
    if int(user.id) != target_user_id:
        await callback_query.answer("⚠️ Unauthorized", show_alert=True)
        return

    user_id = int(user.id)
    print("RAW CALLBACK:", callback_query.data)
    print("FINAL USER ID:", user_id)

    # PART 1: Toast — always, immediately, no show_alert
    await callback_query.answer("📨 Admin messaged")

    # PART 2: Delete the inline message
    try:
        await callback_query.message.delete()
    except Exception:
        pass

    try:
        # PART 3: User conversion — always, before any condition
        try:
            await add_user(user_id)
        except Exception:
            logger.warning("[PAUSE_PING] user=%s channel=%s action=convert_normal_user failed", user_id, channel_id, exc_info=True)

        # PART 4: Send DM to user — always, regardless of notification state
        try:
            await send_start_ui(client, user_id, text="📨 Admin has been notified. Please wait.")
        except Exception:
            logger.warning("[PAUSE_PING] user=%s channel=%s action=send_dm result=failed", user_id, channel_id, exc_info=True)

        # Delegate admin notification flow to shared helper
        try:
            await _notify_owner_for_paused_ping(client, channel_id, target_user_id)
        except Exception:
            logger.warning("[PAUSE_PING] notify_helper_failed", exc_info=True)
    except Exception:
        logger.warning("[PAUSE_PING] action=failed", exc_info=True)


@bot.on_callback_query(filters.regex(r"^paused_admin_accept:-?\d+:\d+$"))
async def paused_admin_accept_callback(client, callback_query):
    await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.45)
    user = getattr(callback_query, "from_user", None)
    if not user:
        await callback_query.answer()
        return

    data = getattr(callback_query, "data", "")
    try:
        _, ch_str, u_str = data.split(":")
        channel_id = int(ch_str)
        target_user_id = int(u_str)
    except Exception:
        await callback_query.answer()
        return

    # Validate owner or emperor
    channel_doc = await get_channel(channel_id)
    owner_id = channel_doc.get("owner_id") if channel_doc else None
    if not (await is_emperor(int(user.id)) or (owner_id is not None and int(user.id) == int(owner_id))):
        await callback_query.answer("Unauthorized", show_alert=True)
        return

    # Attempt to approve the join request; ignore failures
    try:
        await client.approve_chat_join_request(channel_id, target_user_id)
    except Exception:
        pass

    # Notify user
    try:
        if channel_doc:
            ch_title = channel_doc.get("channel_title")
            ch_username = channel_doc.get("channel_username")
            if ch_title:
                name = ch_title
            elif ch_username:
                uname = str(ch_username).strip()
                name = f"@{uname}" if not uname.startswith("@") else uname
            else:
                name = "Channel"
        else:
            name = "Channel"

        await safe_send_message(client, target_user_id, f"**🎉 You've been accepted into {name}**")
    except Exception:
        pass

    # Update admin message to show result and remove buttons
    try:
        target_user = await client.get_users(target_user_id)
        tname = getattr(target_user, "first_name", str(target_user_id))
        await callback_query.message.edit_text(f"<b>✅ Accepted</b> {tname}")
    except Exception:
        pass

    # Update DB counters and pending list
    try:
        if owner_id:
            await increment_accept(owner_id, channel_id)
        channel_total = await increment_channel_accept_count(channel_id)
        await increment_total_accepted()
        await check_and_log_milestone(client, owner_id, channel_id, accepted_count=channel_total)
    except Exception:
        logger.warning("[PAUSE_ADMIN_ACCEPT] db_update_failed", exc_info=True)

    await callback_query.answer()


@bot.on_callback_query(filters.regex(r"^paused_admin_disable:-?\d+$"))
async def paused_admin_disable_callback(client, callback_query):
    await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.45)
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

    # Validate owner or emperor
    channel_doc = await get_channel(channel_id)
    owner_id = channel_doc.get("owner_id") if channel_doc else None
    if not (await is_emperor(int(user.id)) or (owner_id is not None and int(user.id) == int(owner_id))):
        await callback_query.answer("Unauthorized", show_alert=True)
        return

    # Update DB: disable notifications
    try:
        await set_channel_notification(channel_id, False)
    except Exception:
        logger.warning("[PAUSE_ADMIN_DISABLE] db_update_failed", exc_info=True)

    # Update admin message to show result and remove buttons
    try:
        await callback_query.message.edit_text("<b>🚫 Notifications disabled</b>")
    except Exception:
        pass

    try:
        chat = getattr(callback_query.message, "chat", None)
        chat_id = getattr(chat, "id", None)
        if chat_id is not None:
            await client.send_message(
                int(chat_id),
                "🔕 Notifications disabled.\n\nYou can re-enable them anytime using /notifications",
            )
    except Exception:
        pass

    # Do not notify pending users here — disabling notifications must be silent.
    # Pending users should not receive any message after notifications are turned off.

    await callback_query.answer()


@bot.on_callback_query(filters.regex(r"^notif_on$"))
async def notif_on_callback(client, callback_query):
    await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.45)
    if not await enforce_access(client, callback_query):
        return

    user = getattr(callback_query, "from_user", None)
    if not user:
        await callback_query.answer()
        return

    try:
        user_id = int(user.id)
        # Set global notification preference
        await set_user_notifications_enabled(user_id, True)
        
        # Also enable notifications for all channels
        channels = await get_user_channels(user_id)
        for channel in channels or []:
            channel_id = channel.get("channel_id")
            if channel_id is None:
                continue
            await set_channel_notification(int(channel_id), True)
    except Exception:
        logger.warning("[NOTIF_ON] failed for user=%s", int(user.id), exc_info=True)

    try:
        await callback_query.message.edit_text("🔔 Notifications enabled successfully.\n\nYou will now receive join request alerts.")
    except Exception:
        try:
            chat = getattr(callback_query.message, "chat", None)
            chat_id = getattr(chat, "id", None)
            if chat_id is not None:
                await client.send_message(int(chat_id), "🔔 Notifications enabled successfully.\n\nYou will now receive join request alerts.")
        except Exception:
            pass

    await callback_query.answer()


@bot.on_callback_query(filters.regex(r"^notif_off$"))
async def notif_off_callback(client, callback_query):
    await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.45)
    if not await enforce_access(client, callback_query):
        return

    user = getattr(callback_query, "from_user", None)
    if not user:
        await callback_query.answer()
        return

    try:
        user_id = int(user.id)
        # Set global notification preference
        await set_user_notifications_enabled(user_id, False)
        
        # Also disable notifications for all channels
        channels = await get_user_channels(user_id)
        for channel in channels or []:
            channel_id = channel.get("channel_id")
            if channel_id is None:
                continue
            await set_channel_notification(int(channel_id), False)
    except Exception:
        logger.warning("[NOTIF_OFF] failed for user=%s", int(user.id), exc_info=True)

    try:
        await callback_query.message.edit_text("🔕 Notifications disabled successfully.\n\nYou can re-enable them anytime using /notifications")
    except Exception:
        try:
            chat = getattr(callback_query.message, "chat", None)
            chat_id = getattr(chat, "id", None)
            if chat_id is not None:
                await client.send_message(int(chat_id), "🔕 Notifications disabled successfully.\n\nYou can re-enable them anytime using /notifications")
        except Exception:
            pass

    await callback_query.answer()
