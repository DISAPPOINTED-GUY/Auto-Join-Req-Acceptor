from armada.__init__ import InlineKeyboardButton, InlineKeyboardMarkup, bot, filters, logger
from armada.utils.access_gate import enforce_access
from armada.database.users import update_last_active, add_user
from armada.database.messaged_users import add_messaged_user, remove_messaged_user
from armada.database.pending_paused import remove_pending_user
from armada.utils.force_sub import clear_force_sub_prompt, _get_last_prompt_state
from armada.utils.message_safe import safe_send_message
from armada.resources.texts.others import START_TEXT
from armada.utils.image_loader import send_image
from armada.utils.formatters import safe_caption



def _build_start_markup():
	return InlineKeyboardMarkup(
		[
			[InlineKeyboardButton("➕ Add Me To Channel", url="https://t.me/JoinRequestAcceptorBot?startchannel=Cyberlegends_Network&admin=invite_users+manage_chat")],
			[InlineKeyboardButton("➕ Add Me To Group", url="https://t.me/JoinRequestAcceptorBot?startgroup=Cyberlegends_Network&admin=invite_users+manage_chat")],
		]
	)


@bot.on_message(filters.command("start"))
async def start_command(client, message):
    logger.info(
        "[CMD] /start user=%s chat=%s",
        getattr(getattr(message, "from_user", None), "id", None),
        getattr(getattr(message, "chat", None), "id", None),
    )
    if not await enforce_access(client, message):
        return

    text = str(getattr(message, "text", "") or "").strip()

    # Handle both:
    # /start
    # /start something
    if not text.startswith("/start"):
        return

    user = getattr(message, "from_user", None)
    if not user:
        return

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
                await remove_messaged_user(user_id)
            except Exception:
                logger.warning("/start ping: remove_messaged_user failed for %s", user_id, exc_info=True)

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
                sent = await safe_send_message(client, user_id, "**📨 Admin has been notified✅. Please wait.**")
                if sent:
                    try:
                        await add_messaged_user(user_id)
                    except Exception:
                        logger.warning("/start ping: add_messaged_user failed for %s", user_id, exc_info=True)
            except Exception:
                logger.warning("/start ping: safe_send_message failed for %s", user_id, exc_info=True)

        except Exception:
            logger.warning("/start ping: unexpected error", exc_info=True)
        # Important: return immediately to avoid sending default UI
        return

    # NORMAL START FLOW (only runs when NOT deep-link)
    try:
        await add_user(int(user.id))
    except Exception:
        logger.warning("/start: add_user failed for %s", user.id, exc_info=True)

    try:
        await remove_messaged_user(int(user.id))
    except Exception:
        logger.warning("/start: remove_messaged_user failed for %s", user.id, exc_info=True)

    try:
        await clear_force_sub_prompt(int(user.id))
    except Exception:
        logger.warning("/start: clear_force_sub_prompt failed for %s", user.id, exc_info=True)

    # SEND DEFAULT UI
    try:
        await send_start_ui(client, int(user.id))
    except Exception:
        logger.warning("/start: send_start_ui failed for %s", user.id, exc_info=True)

async def send_start_ui(client, chat_id: int | str, text: str | None = None):
    """Send the same UI and content as `/start` to `chat_id`.

    This helper is safe to call from other modules and respects the same
    formatting and keyboard as the `/start` command.  Pass a custom ``text``
    to override the default start message (e.g. for personalised paused flows).
    """
    if not bot.is_connected:
        logger.warning("send_start_ui: skipped send to chat=%s — bot is not connected", chat_id)
        return False
    effective_text = text if text is not None else START_TEXT
    try:
        await send_image(client, chat_id, text=safe_caption(effective_text), reply_markup=_build_start_markup())
        try:
            await add_messaged_user(int(chat_id))
        except Exception:
            logger.warning("send_start_ui: add_messaged_user failed for chat=%s", chat_id, exc_info=True)
        return True
    except Exception:
        # Fallback to plain text if send_image fails
        try:
            await client.send_message(chat_id, safe_caption(effective_text), reply_markup=_build_start_markup())
            try:
                await add_messaged_user(int(chat_id))
            except Exception:
                logger.warning("send_start_ui: add_messaged_user failed for chat=%s", chat_id, exc_info=True)
            return True
        except Exception:
            # swallow — caller should handle logging
            pass
    return False
