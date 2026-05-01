from armada.__init__ import *
from armada.utils.auth import is_active_user, is_emperor
from armada.utils.access_gate import enforce_access
from armada.utils.force_sub import check_force_sub, clear_force_sub_prompt
from armada.utils.stats_helper import get_global_stats, get_user_stats
from armada.database.pending_paused import update_last_ping_time, get_pending_users, remove_pending_user, get_channel_notifications, set_channel_notifications as set_paused_notifications, can_ping_again
from armada.database.channels import get_channel, increment_channel_accept_count, resolve_channel_name
from armada.database.active_users import increment_accept
from armada.database.system import increment_total_accepted
from armada.utils.channel_logger import check_and_log_milestone
from armada.utils.formatters import format_global_stats, format_user_stats
from armada.database.users import update_last_active
from armada.resources.texts.others import *
from armada.utils.channel_utils import resolve_owner_id
from pyrogram.errors import MessageNotModified
from armada.database.user_channels import get_user_channels
from armada.database.channels import ensure_channel_record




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


def _looks_like_link(value: str | None) -> bool:
    if not value:
        return False
    text = str(value).strip().lower()
    return text.startswith("http://") or text.startswith("https://") or text.startswith("t.me/") or text.startswith("@")


async def _normalize_channels_for_ui(user_id: int, client=None) -> list[dict]:
    """Return normalized channel data for UI rendering.

    Shape: [{"id": int, "name": str}]
    """
    raw_channels = []
    try:
        # Preferred source abstraction
        raw_channels = await get_user_channels(int(user_id)) or []
    except Exception:
        raw_channels = []

    if not raw_channels:
        # Fallback direct source from active_users document when accessor fails
        try:
            doc = await active_users_collection.find_one(
                {"user_id": int(user_id)},
                {"_id": 0, "channels": 1},
            )
            raw_channels = (doc or {}).get("channels") or []
        except Exception:
            raw_channels = []

    normalized: list[dict] = []
    seen_ids: set[int] = set()

    for ch in raw_channels:
        if not isinstance(ch, dict):
            continue

        ch_id = ch.get("channel_id") or ch.get("id")
        try:
            ch_id = int(ch_id)
        except Exception:
            continue

        if ch_id in seen_ids:
            continue
        seen_ids.add(ch_id)

        # Priority: stored name -> channels collection title -> live chat title -> id fallback
        channel_name = ch.get("channel_name") or ch.get("name")
        if _looks_like_link(channel_name):
            channel_name = None

        if not channel_name:
            try:
                ch_doc = await get_channel(ch_id)
                if ch_doc:
                    channel_name = ch_doc.get("channel_title")
                    if _looks_like_link(channel_name):
                        channel_name = None
            except Exception:
                channel_name = None

        if not channel_name:
            # Use centralized resolver which checks DB then live fetches and caches
            try:
                channel_name = await resolve_channel_name(client, ch_id)
                if _looks_like_link(channel_name):
                    channel_name = None
                # Persist per-user mapping when available
                if channel_name and user_id is not None:
                    try:
                        from armada.database.active_users import set_channel_name

                        await set_channel_name(int(user_id), ch_id, channel_name)
                    except Exception:
                        pass
            except Exception:
                channel_name = None

        if not channel_name:
            # Final fallback — prefer a generic label instead of raw ID
            channel_name = await resolve_channel_name(None, ch_id)

        normalized.append({"id": ch_id, "name": str(channel_name)})

    return normalized


async def resolve_channel_display_name(channel_id: int, user_id: int | None = None, client=None) -> str:
    """Resolve a human-readable channel name for UI.

    Priority:
    1. `channels` collection `channel_title`
    2. user's `active_users.channels[].channel_name`
    3. live `client.get_chat()` title (and persist to `channels` + per-user mapping if possible)
    4. fallback to stringified `channel_id`
    """
    channel_name = None

    try:
        ch_doc = await get_channel(int(channel_id))
        if ch_doc:
            channel_name = ch_doc.get("channel_title")
            if _looks_like_link(channel_name):
                channel_name = None
    except Exception:
        channel_name = None

    # Check per-user stored name if caller provided user_id
    if not channel_name and user_id is not None:
        try:
            doc = await active_users_collection.find_one(
                {"user_id": int(user_id), "channels.channel_id": int(channel_id)},
                {"_id": 0, "channels.$": 1},
            )
            if doc:
                channels = doc.get("channels") or []
                if channels:
                    candidate = channels[0].get("channel_name") or channels[0].get("name")
                    if candidate and not _looks_like_link(candidate):
                        channel_name = str(candidate)
        except Exception:
            channel_name = None

    # Live fetch as last resort
    if not channel_name and client is not None:
        try:
            chat = await client.get_chat(int(channel_id))
            candidate = getattr(chat, "title", None) or getattr(chat, "username", None)
            if candidate and not _looks_like_link(candidate):
                channel_name = str(candidate)
                # Persist to channels collection (single source of truth)
                try:
                    await ensure_channel_record(int(channel_id), channel_title=channel_name)
                except Exception:
                    pass
                # Also persist to per-user mapping if user_id provided
                if user_id is not None:
                    try:
                        from armada.database.active_users import set_channel_name

                        await set_channel_name(int(user_id), int(channel_id), channel_name)
                    except Exception:
                        pass
        except Exception:
            channel_name = None

    if not channel_name:
        channel_name = "Unknown Channel"

    return str(channel_name)


async def generate_channel_selection(user_id: int, action: str, page: int = 1, client=None):
    """Generate paginated InlineKeyboardMarkup and message text for user's channels.

    - `action` is the base action name used in callbacks (e.g. 'acceptall', 'pause', 'resume').
    - Navigation callback data will be `nav_{action}:{page_number}`.

    Returns: (text:str, reply_markup:InlineKeyboardMarkup)
    """
    per_page = 5
    channels = await _normalize_channels_for_ui(int(user_id), client=client)

    if not channels:
        text = "⚠️ No channels found.\n➕ Add me to a group/channel to begin."
        keyboard = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("➕ Add Me To Channel", url="https://t.me/Auto_Accept_Join_Requestsss_Bot?startchannel=Cyberlegends_Network&admin=invite_users+manage_chat")],
                [InlineKeyboardButton("➕ Add Me To Group", url="https://t.me/Auto_Accept_Join_Requestsss_Bot?startgroup=Cyberlegends_Network&admin=invite_users+manage_chat")],
            ]
        )
        return text, keyboard

    total = len(channels)
    max_page = (total + per_page - 1) // per_page
    page = max(1, min(page, max_page))
    start = (page - 1) * per_page
    end = start + per_page

    buttons = []
    for ch in channels[start:end]:
        ch_id = int(ch.get("id"))
        channel_name = str(ch.get("name") or str(ch_id))
        label = f"📢 {channel_name}"
        buttons.append([InlineKeyboardButton(label, callback_data=f"{action}:{ch_id}")])

    # Navigation
    nav_row = []
    if page > 1:
        nav_row.append(InlineKeyboardButton("⬅ Prev", callback_data=f"nav_{action}:{page-1}"))
    if end < total:
        nav_row.append(InlineKeyboardButton("Next ➡", callback_data=f"nav_{action}:{page+1}"))
    if nav_row:
        buttons.append(nav_row)

    keyboard = InlineKeyboardMarkup(buttons)
    text = "📡 Select a channel:"
    return text, keyboard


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
    try:
        logger.info("[STATS_GLOBAL_CB] invoked data=%s user=%s", getattr(callback_query, 'data', None), getattr(callback_query, 'from_user', None).id if getattr(callback_query, 'from_user', None) else None)
    except Exception:
        pass
    if not await enforce_access(client, callback_query):
        logger.info("[STATS_GLOBAL_CB] enforce_access denied for %s", getattr(callback_query, 'data', None))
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
    try:
        logger.info("[STATS_PERSONAL_CB] invoked data=%s user=%s", getattr(callback_query, 'data', None), getattr(callback_query, 'from_user', None).id if getattr(callback_query, 'from_user', None) else None)
    except Exception:
        pass
    if not await enforce_access(client, callback_query):
        logger.info("[STATS_PERSONAL_CB] enforce_access denied for %s", getattr(callback_query, 'data', None))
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
            await callback_query.answer("⚠️ Unable to notify admin. Please wait.", show_alert=True)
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
        channel_name = f"channel {channel_id}"
        if channel_doc:
            channel_name = channel_doc.get("channel_title") or channel_doc.get("link") or channel_name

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
        name = channel_doc.get("channel_title") if channel_doc else f"channel {channel_id}"
        await client.send_message(target_user_id, f"**🎉 You've been accepted into {name}**")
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

    # Notify pending users
    try:
        pending = await get_pending_users(channel_id)
        for uid in (pending or []):
            try:
                await client.send_message(int(uid), "⚠️ Admin has disabled notifications. Please wait for manual approval.")
            except Exception:
                pass
    except Exception:
        pass

    await callback_query.answer()
