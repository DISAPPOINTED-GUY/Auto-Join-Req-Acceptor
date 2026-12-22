from armada.__init__ import InlineKeyboardButton, InlineKeyboardMarkup, bot, filters, logger
from armada.utils.access_gate import enforce_access
from armada.database.users import update_last_active, add_user
from armada.database.pending_messaged_users import promote_pending_messaged_user
from armada.utils.force_sub import clear_force_sub_prompt, _get_last_prompt_state
from armada.utils.message_safe import safe_send_message
from armada.resources.texts.others import START_TEXT
from armada.utils.image_loader import send_image
from armada.utils.formatters import safe_caption
from armada.database.channels import get_channel, resolve_operational_invite_link
from armada.utils.ui_labels import BTN_DASHBOARD



def _build_start_markup(bot_username: str | None = None):
	username = (str(bot_username or "").strip().lstrip("@")) or "JoinRequestAcceptorBot"
	return InlineKeyboardMarkup(
		[
            [InlineKeyboardButton("➕ Add Me To Channel", url=f"https://t.me/{username}?startchannel=Cyberlegends_Network&admin=invite_users+promote_members+ban_users")],
            [InlineKeyboardButton(BTN_DASHBOARD, url=f"https://t.me/{username}?start=dashboard")],
            [InlineKeyboardButton("➕ Add Me To Group", url=f"https://t.me/{username}?startgroup=Cyberlegends_Network&admin=invite_users+promote_members+ban_users")],
		]
	)


async def _send_dashboard_deeplink_ui(client, user_id: int, chat_id: int) -> None:
    from armada.plugins.dashboard import (
        _build_emperor_dashboard_keyboard,
        _build_personal_root_keyboard,
        _emperor_dashboard_text,
        _personal_dashboard_items,
        _render_personal_root_text,
    )
    from armada.utils.auth import is_emperor

    if await is_emperor(user_id):
        await client.send_message(chat_id, _emperor_dashboard_text(), reply_markup=_build_emperor_dashboard_keyboard())
        return

    items = await _personal_dashboard_items(user_id)
    has_channels = bool(items)
    await client.send_message(chat_id, _render_personal_root_text(has_channels), reply_markup=_build_personal_root_keyboard(False, has_channels))


async def _convert_pending_messaged_user(user_id: int) -> None:
    await promote_pending_messaged_user(user_id)


@bot.on_message(filters.command("start"))
async def start_command(client, message):
    logger.info(
        "[CMD] /start user=%s chat=%s",
        getattr(getattr(message, "from_user", None), "id", None),
        getattr(getattr(message, "chat", None), "id", None),
    )
    if not await enforce_access(client, message):
        return

    from armada.utils.ui_transition import pulse_ui
    await pulse_ui(client, getattr(getattr(message, "chat", None), "id", None), 0.15)

    text = str(getattr(message, "text", "") or "").strip()

    # Handle both:
    # /start
    # /start something
    if not text.startswith("/start"):
        return

    user = getattr(message, "from_user", None)
    if not user:
        return

    try:
        await _convert_pending_messaged_user(int(user.id))
    except Exception:
        logger.warning("/start: pending_messaged conversion failed for %s", getattr(user, "id", None), exc_info=True)

    await update_last_active(int(user.id))

    # Prefer Pyrogram-parsed command payload for robust detection
    cmd = getattr(message, "command", None) or []
    if len(cmd) > 1 and isinstance(cmd[1], str) and cmd[1].startswith("ping_"):
        # Deep-link ping flow: do NOT send default UI (no images, no buttons)
        try:
            try:
                channel_part = cmd[1].split("_", 1)[1]
                channel_id = int(channel_part)
            except Exception:
                return

            user = getattr(message, "from_user", None)
            if not user:
                return
            user_id = int(user.id)

            # Step 1: Notify admin first (force override to avoid pending-state race)
            try:
                from armada.utils.callbacks import _notify_owner_for_paused_ping
                await _notify_owner_for_paused_ping(client, channel_id, user_id, force=True)
            except Exception:
                logger.warning("/start ping: notify_owner helper failed for user=%s channel=%s", user_id, channel_id, exc_info=True)

            # IMPORTANT:
            # Do NOT remove user from pending here.
            # Pending users represent join requests.
            # Ping admin should NOT affect pending queue.

            # Step 2: Cleanup / conversion
            try:
                await add_user(user_id)
            except Exception:
                logger.warning("/start ping: add_user failed for %s", user_id, exc_info=True)

            try:
                await clear_force_sub_prompt(user_id)
            except Exception:
                logger.warning("/start ping: clear_force_sub_prompt failed for %s", user_id, exc_info=True)

            # Cleanup UI: delete /start message
            try:
                await message.delete()
            except Exception:
                pass

            # Delete previous paused inline prompt if present
            try:
                state = await _get_last_prompt_state(user_id)
                chat_id = state.get("force_sub_prompt_chat_id")
                message_id = state.get("force_sub_prompt_message_id")
                if chat_id and message_id:
                    try:
                        await client.delete_messages(int(chat_id), int(message_id))
                    except Exception:
                        pass
            except Exception:
                pass

            # Send exact confirmation message to user (preserve formatting)
            try:
                await safe_send_message(client, user_id, "**📨 Admin has been notified✅. Please wait.**")
            except Exception:
                logger.warning("/start ping: safe_send_message failed for %s", user_id, exc_info=True)

        except Exception:
            logger.warning("/start ping: unexpected error", exc_info=True)
        # Important: return immediately to avoid sending default UI
        return

    # Handle channel view deeplink (from approval message "View Channel" button)
    if len(cmd) > 1 and isinstance(cmd[1], str) and cmd[1].startswith("channel_"):
        try:
            logger.info("[START] action=channel_view_deeplink stage=received user=%s payload=%s", getattr(user, "id", None), cmd[1])
            try:
                channel_part = cmd[1].split("_", 1)[1]
                channel_id = int(channel_part)
            except Exception:
                return

            user = getattr(message, "from_user", None)
            if not user:
                return
            user_id = int(user.id)

            # Cleanup / conversion
            try:
                await add_user(user_id)
            except Exception:
                logger.warning("/start channel: add_user failed for %s", user_id, exc_info=True)

            try:
                await clear_force_sub_prompt(user_id)
            except Exception:
                logger.warning("/start channel: clear_force_sub_prompt failed for %s", user_id, exc_info=True)

            # Cleanup UI: delete /start message
            try:
                await message.delete()
            except Exception:
                pass

            # Fetch channel info and a safe operational invite.
            channel_doc = None
            try:
                channel_doc = await get_channel(int(channel_id))
            except Exception:
                logger.warning("/start channel: get_channel failed for %s", channel_id, exc_info=True)

            channel_name = "Channel"
            if channel_doc:
                channel_name = str(channel_doc.get("channel_title") or "").strip()
                if not channel_name:
                    channel_name = str(channel_doc.get("channel_username") or "").strip()
                    if channel_name:
                        channel_name = f"@{channel_name}" if not channel_name.startswith("@") else channel_name
                if not channel_name:
                    channel_name = "Channel"

            invite_url = None
            try:
                invite_url = await resolve_operational_invite_link(client, int(channel_id))
                logger.info(
                    "[START] action=channel_view_invite_resolve channel=%s result=%s",
                    channel_id,
                    "success" if invite_url else "missing",
                )
            except Exception:
                logger.warning("/start channel: resolve_operational_invite_link failed for %s", channel_id, exc_info=True)

            if invite_url:
                try:
                    keyboard = InlineKeyboardMarkup(
                        [[InlineKeyboardButton(f"📢 {channel_name}", url=invite_url)]]
                    )
                    await safe_send_message(
                        client,
                        user_id,
                        "⚡ Here's the channel you joined:",
                        reply_markup=keyboard,
                    )
                    logger.info("[START] action=channel_view_send result=success channel=%s", channel_id)
                except Exception:
                    logger.warning("/start channel: channel view send failed for user=%s", user_id, exc_info=True)
            else:
                try:
                    await safe_send_message(
                        client,
                        user_id,
                        "⚠️ The channel link couldn't be fetched right now.\n\nThis may happen if the invite link was changed or temporarily unavailable.",
                    )
                    logger.info("[START] action=channel_view_fallback_sent result=success channel=%s", channel_id)
                except Exception:
                    logger.warning("/start channel: fallback warning send failed for user=%s", user_id, exc_info=True)

        except Exception:
            logger.warning("/start channel: unexpected error", exc_info=True)
        # Important: return immediately to avoid sending default UI
        return

    # Handle dashboard deeplink from the start screen button.
    if len(cmd) > 1 and isinstance(cmd[1], str) and cmd[1] == "dashboard":
        try:
            chat_id = int(getattr(getattr(message, "chat", None), "id", user.id))
            await _send_dashboard_deeplink_ui(client, int(user.id), chat_id)
        except Exception:
            logger.warning("/start dashboard: unexpected error", exc_info=True)
        try:
            await message.delete()
        except Exception:
            pass
        return

    # NORMAL START FLOW (only runs when NOT deep-link)
    try:
        await add_user(int(user.id))
    except Exception:
        logger.warning("/start: add_user failed for %s", user.id, exc_info=True)

    try:
        await clear_force_sub_prompt(int(user.id))
    except Exception:
        logger.warning("/start: clear_force_sub_prompt failed for %s", user.id, exc_info=True)

    # SEND DEFAULT UI
    try:
        await send_start_ui(client, int(user.id))
    except Exception:
        logger.warning("/start: send_start_ui failed for %s", user.id, exc_info=True)

async def send_start_ui(client, chat_id: int | str, text: str | None = None, reply_markup=None):
    """Send the same UI and content as `/start` to `chat_id`.

    This helper is safe to call from other modules and respects the same
    formatting and keyboard as the `/start` command.  Pass a custom ``text``
    to override the default start message (e.g. for personalised paused flows).
    Optionally pass custom ``reply_markup`` to replace the default keyboard.
    """
    if not bot.is_connected:
        logger.warning("send_start_ui: skipped send to chat=%s — bot is not connected", chat_id)
        return False
    effective_text = text if text is not None else START_TEXT
    if reply_markup is not None:
        effective_markup = reply_markup
    else:
        bot_username = None
        try:
            me = await client.get_me()
            bot_username = getattr(me, "username", None)
        except Exception:
            bot_username = None
        effective_markup = _build_start_markup(bot_username)
    try:
        await send_image(client, chat_id, text=safe_caption(effective_text), reply_markup=effective_markup)
        return True
    except Exception:
        # Fallback to plain text if send_image fails
        try:
            await client.send_message(chat_id, safe_caption(effective_text), reply_markup=effective_markup)
            return True
        except Exception:
            # swallow — caller should handle logging
            pass
    return False
