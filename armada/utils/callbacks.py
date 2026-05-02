from armada.__init__ import *
from armada.utils.auth import is_active_user, is_emperor
from armada.utils.access_gate import enforce_access
from armada.utils.force_sub import check_force_sub, clear_force_sub_prompt, get_unjoined_channels, get_invite_links
from armada.utils.stats_helper import get_global_stats, get_user_stats
from armada.database.pending_paused import update_last_ping_time, get_pending_users, remove_pending_user, get_channel_notifications, set_channel_notifications as set_paused_notifications, can_ping_again
from armada.database.channels import get_channel, increment_channel_accept_count
from armada.database.active_users import increment_accept, get_user_notifications_enabled, set_user_notifications_enabled
from armada.database.system import increment_total_accepted, increment_total_users
from armada.database.messaged_users import remove_messaged_user
from armada.database.users import add_user
from armada.utils.channel_logger import check_and_log_milestone
from armada.utils.formatters import format_global_stats, format_user_stats, format_single_channel_stats
from armada.database.users import update_last_active
from armada.database.user_channels import get_user_channels
from armada.resources.texts.others import *
from armada.utils.channel_utils import resolve_owner_id
from armada.utils.ui_builder import build_stats_channel_keyboard
from armada.utils.message_safe import safe_send_message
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
    return InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="stats")]])


def _stats_emperor_options_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("📊 Bot Stats", callback_data="stats:global")],
            [InlineKeyboardButton("📡 Personal Channel Stats", callback_data="stats:personal")],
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

async def _ensure_active_user(client, callback_query) -> bool:
    return await enforce_access(client, callback_query)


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
    logger.info("Force-sub verify triggered by user %d", user_id)

    if user_id in EMPERORS:
        await clear_force_sub_prompt(user_id)
        await _safe_delete_message(callback_query)
        await _safe_send_message(
            client,
            user_id,
            "✅ **You're all set!**\n\n"
            "🎉 You can now use the bot freely.\n\n"
            "⚠️ **Note:** You'll need to re-verify if you leave any of the required channels.\n\n"
            "👉 Press /start to explore",
        )
        await callback_query.answer("Verified ✅")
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
            "✅ **You're all set!**\n\n"
            "🎉 You can now use the bot freely.\n\n"
            "⚠️ **Note:** You'll need to re-verify if you leave any of the required channels.\n\n"
            "👉 Press /start to explore",
        )
        await callback_query.answer("Verified ✅")
        return

    logger.info("Force-sub check failed (channels not joined) for user %d", user_id)
    unjoined = await get_unjoined_channels(client, user_id)
    links = await get_invite_links(client, unjoined)
    count = len(unjoined)
    fail_buttons = [
        [InlineKeyboardButton(f"📢 Join {title}", url=url)]
        for title, url in links
    ]
    fail_buttons.append([InlineKeyboardButton("✅ I've Joined — Verify", callback_data="verify_force_sub")])
    fail_markup = InlineKeyboardMarkup(fail_buttons)
    fail_text = (
        "❌ **Not Verified Yet**\n\n"
        f"📢 You still need to join **{count}** channel{'s' if count != 1 else ''}.\n\n"
        "👇 **Join the remaining channels below, then tap Verify again:**"
    )
    try:
        await callback_query.message.edit_text(fail_text, reply_markup=fail_markup)
    except MessageNotModified:
        pass
    except Exception:
        pass
    await callback_query.answer("⚠️ Please join all required channels first.", show_alert=True)


@bot.on_callback_query(filters.regex("^stats$"))
async def stats_main_callback(client, callback_query):
    if not await enforce_access(client, callback_query):
        return

    user = getattr(callback_query, "from_user", None)
    if not user:
        await callback_query.answer()
        return

    user_id = int(user.id)

    if await is_emperor(user_id):
        await _replace_help_message(
            callback_query,
            "👑 Choose your stats view:",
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
    await _replace_help_message(callback_query, "📡 Your Channel Stats:", reply_markup=keyboard)
    await callback_query.answer()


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
    await _replace_help_message(callback_query, PERSONAL_STATS_HEADER + "Select a channel:", reply_markup=keyboard)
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
        await callback_query.answer("Channel not found.", show_alert=True)
        return

    back_callback = "stats:personal" if await is_emperor(user_id) else "stats"
    text = format_single_channel_stats(channel_data)
    keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data=back_callback)]])
    await _replace_help_message(callback_query, text, reply_markup=keyboard)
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



@bot.on_callback_query(filters.regex(r"^ping_paused:-?\d+:\d+$"))
async def paused_ping_user_callback(client, callback_query):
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

    # only original requester may press their ping
    if int(user.id) != target_user_id:
        await callback_query.answer("⚠️ Unauthorized", show_alert=True)
        return

    try:
        # ==== VALIDATION PHASE: Check all conditions before sending ====
        
        # Check 1: Is user still pending?
        pending = await get_pending_users(channel_id)
        if int(target_user_id) not in [int(x) for x in (pending or [])]:
            logger.warning("[PAUSE_PING] user=%s channel=%s check=pending result=failed", target_user_id, channel_id)
            await callback_query.answer("⚠️ Unable to notify admin. Please wait.", show_alert=True)
            return

        # Check 2: Are notifications enabled for this channel?
        if not await get_channel_notifications(channel_id):
            logger.warning("[PAUSE_PING] user=%s channel=%s check=notifications result=disabled", target_user_id, channel_id)
            # Register the user in the DB as a normal user even though we won't notify the admin.
            try:
                is_new_user = await add_user(int(target_user_id))
                if is_new_user:
                    await increment_total_users()
            except Exception:
                logger.warning("[PAUSE_PING] user=%s channel=%s action=add_user failed", target_user_id, channel_id, exc_info=True)
            try:
                await remove_messaged_user(int(target_user_id))
            except Exception:
                logger.warning("[PAUSE_PING] user=%s channel=%s action=remove_messaged_user failed", target_user_id, channel_id, exc_info=True)
            await callback_query.answer("🔕 Admin has disabled notifications for this channel.", show_alert=True)
            return

        # Check 3: Is user on cooldown (already pinged recently)?
        if not await can_ping_again(channel_id, target_user_id, cooldown_seconds=300):
            logger.warning("[PAUSE_PING] user=%s channel=%s check=cooldown result=active", target_user_id, channel_id)
            await callback_query.answer("⏱️ Please wait before pinging again (5 min cooldown).", show_alert=True)
            return

        # Check 4: Does channel have a valid owner?
        owner_id = await resolve_owner_id(channel_id)
        if owner_id is None:
            logger.warning("[PAUSE_PING] user=%s channel=%s check=owner_id result=missing result=missing_owner_blocked", target_user_id, channel_id)
            await callback_query.answer("⚠️ Unable to notify admin. Please wait.", show_alert=True)
            return

        # Check 5: Does the owner have notifications globally enabled?
        if not await get_user_notifications_enabled(owner_id):
            logger.warning("[PAUSE_PING] user=%s channel=%s check=owner_notifications result=disabled owner=%s", target_user_id, channel_id, owner_id)
            # Register the user in the DB as a normal user even though we won't notify the admin.
            try:
                is_new_user = await add_user(int(target_user_id))
                if is_new_user:
                    await increment_total_users()
            except Exception:
                logger.warning("[PAUSE_PING] user=%s channel=%s action=add_user failed", target_user_id, channel_id, exc_info=True)
            try:
                await remove_messaged_user(int(target_user_id))
            except Exception:
                logger.warning("[PAUSE_PING] user=%s channel=%s action=remove_messaged_user failed", target_user_id, channel_id, exc_info=True)
            await callback_query.answer("🔕 Admin has disabled notifications for this channel.", show_alert=True)
            return

        # ==== PRE-FLIGHT CHECK: Re-verify critical state before sending ====
        
        # Re-check pending status (state might have changed)
        pending_recheck = await get_pending_users(channel_id)
        if int(target_user_id) not in [int(x) for x in (pending_recheck or [])]:
            logger.warning("[PAUSE_PING] user=%s channel=%s stage=pre_flight check=pending result=user_no_longer_pending", target_user_id, channel_id)
            await callback_query.answer("⚠️ Unable to notify admin. Please wait.", show_alert=True)
            return
        
        # Re-check owner is still valid
        if not owner_id or owner_id <= 0:
            logger.warning("[PAUSE_PING] user=%s channel=%s stage=pre_flight check=owner_id result=invalid owner=%s", target_user_id, channel_id, owner_id)
            await callback_query.answer("⚠️ Unable to notify admin. Please wait.", show_alert=True)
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

        user_label = getattr(user, "first_name", "User")
        admin_text = (
            f"<b>⚔️ Join Request Panel</b>\n\n"
            f"📡 <b>{channel_name}</b>\n"
            f"👤 <a href=\"tg://user?id={target_user_id}\">{user_label}</a>"
        )

        keyboard = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("✅ Accept", callback_data=f"paused_admin_accept:{channel_id}:{target_user_id}")],
                [InlineKeyboardButton("🔕 Disable Notifications", callback_data=f"paused_admin_disable:{channel_id}")],
            ]
        )

        # Edit user's message FIRST to remove button and show confirmation (immediate UI feedback)
        try:
            await callback_query.message.edit_text("📨 Admin has been notified. Please wait.")
        except Exception:
            # If message edit fails, log but don't block sending admin notification
            logger.warning("[PAUSE_PING] user=%s channel=%s stage=send action=edit_user_message result=failed", target_user_id, channel_id, exc_info=True)

        # Send admin notification (after user message is updated)
        try:
            await client.send_message(owner_id, admin_text, reply_markup=keyboard, disable_web_page_preview=True)
        except Exception as exc:
            logger.error("[PAUSE_PING] user=%s channel=%s stage=send action=notify_owner owner=%s result=send_failed exception=%s", target_user_id, channel_id, owner_id, exc, exc_info=True)
            # Note: We don't reverse the user message edit, as the notification failure is rare and UI already shows success
            return

        # Update ping timestamp for cooldown tracking (one-time per 5-min window)
        await update_last_ping_time(channel_id, target_user_id)
        logger.info("[PAUSE_PING] user=%s channel=%s stage=send action=ping_sent owner=%s validation=passed", target_user_id, channel_id, owner_id)
        # Convert requester from pending-messaged into normal users for stats.
        # Upsert user record first; increment global counter if genuinely new.
        # remove_messaged_user is best-effort and must not block the counter update.
        try:
            is_new_user = await add_user(int(target_user_id))
            if is_new_user:
                await increment_total_users()
        except Exception:
            logger.warning("[PAUSE_PING] user=%s channel=%s action=add_user failed", target_user_id, channel_id, exc_info=True)
        try:
            await remove_messaged_user(int(target_user_id))
        except Exception:
            logger.warning("[PAUSE_PING] user=%s channel=%s action=remove_messaged_user failed", target_user_id, channel_id, exc_info=True)
    except Exception:
        logger.warning("[PAUSE_PING] action=failed", exc_info=True)
        await callback_query.answer()


@bot.on_callback_query(filters.regex(r"^paused_admin_accept:-?\d+:\d+$"))
async def paused_admin_accept_callback(client, callback_query):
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
        await remove_pending_user(channel_id, target_user_id)
        await check_and_log_milestone(client, owner_id, channel_id, accepted_count=channel_total)
    except Exception:
        logger.warning("[PAUSE_ADMIN_ACCEPT] db_update_failed", exc_info=True)

    await callback_query.answer()


@bot.on_callback_query(filters.regex(r"^paused_admin_disable:-?\d+$"))
async def paused_admin_disable_callback(client, callback_query):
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
        await set_paused_notifications(channel_id, False)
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
            await set_paused_notifications(int(channel_id), True)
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
            await set_paused_notifications(int(channel_id), False)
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