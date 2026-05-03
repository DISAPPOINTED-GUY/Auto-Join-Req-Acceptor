from armada.__init__ import InlineKeyboardButton, InlineKeyboardMarkup, bot, filters, logger
from armada.utils.access_gate import enforce_access
from armada.database.users import update_last_active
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

    user_id = int(user.id)
    await update_last_active(user_id)

    # extract payload if needed later
    parts = text.split(maxsplit=1)
    payload = parts[1] if len(parts) > 1 else None

    # Handle deep-link ping flow
    if payload and payload.startswith("ping_"):
        try:
            channel_id = int(payload[5:])  # Extract channel_id from "ping_{channel_id}"
            
            # Import dependencies for ping flow
            from armada.database.active_users import get_user_notifications_enabled
            from armada.database.pending_paused import get_pending_users, remove_pending_user, get_channel_notifications, can_ping_again, update_last_ping_time
            from armada.database.channels import get_channel
            from armada.utils.channel_utils import resolve_owner_id
            from armada.database.messaged_users import remove_messaged_user
            from armada.utils.message_safe import safe_send_message
            from armada.plugins.joinreqaccept import _get_bot_username
            from pyrogram import InlineKeyboardMarkup, InlineKeyboardButton
            
            # User conversion: pending → normal
            try:
                from armada.database.users import add_user
                await add_user(user_id)
                await remove_messaged_user(user_id)
                await remove_pending_user(channel_id, user_id)
            except Exception as e:
                logger.warning("[PING_DEEPLINK] user=%s channel=%s action=convert_user failed: %s", user_id, channel_id, e, exc_info=True)
            
            # Send confirmation to user
            try:
                await send_image(
                    bot,
                    message.chat.id,
                    text=safe_caption("**📨 Admin has been notified✅. Please wait.**"),
                    reply_markup=None
                )
            except Exception:
                try:
                    await bot.send_message(
                        message.chat.id,
                        "**📨 Admin has been notified✅. Please wait.**"
                    )
                except Exception as e:
                    logger.warning("[PING_DEEPLINK] user=%s channel=%s action=send_confirmation failed: %s", user_id, channel_id, e, exc_info=True)
            
            # Notify admin (reuse existing ping logic)
            try:
                pending = await get_pending_users(channel_id)
                if int(user_id) in [int(x) for x in (pending or [])]:
                    # User is still pending — this shouldn't happen after removal, but check anyway
                    logger.warning("[PING_DEEPLINK] user=%s still pending after conversion", user_id)
                    return
                
                if not await get_channel_notifications(channel_id):
                    return
                
                if not await can_ping_again(channel_id, user_id, cooldown_seconds=300):
                    return
                
                owner_id = await resolve_owner_id(channel_id)
                if owner_id is None:
                    return
                
                if not await get_user_notifications_enabled(owner_id):
                    return
                
                channel_doc = await get_channel(channel_id)
                channel_name = "Channel"
                if channel_doc:
                    ch_title = channel_doc.get("channel_title") or ""
                    ch_username = channel_doc.get("channel_username") or ""
                    if ch_title:
                        channel_name = str(ch_title).strip()
                    elif ch_username:
                        uname = str(ch_username).strip()
                        channel_name = f"@{uname}" if not uname.startswith("@") else uname
                
                user_label = getattr(user, "first_name", "User")
                admin_text = (
                    f"<b>⚔️ Join Request Panel</b>\n\n"
                    f"📡 <b>{channel_name}</b>\n"
                    f"👤 <a href=\"tg://user?id={user_id}\">{user_label}</a>"
                )
                
                keyboard = InlineKeyboardMarkup(
                    [
                        [InlineKeyboardButton("✅ Accept", callback_data=f"paused_admin_accept:{channel_id}:{user_id}")],
                        [InlineKeyboardButton("🔕 Disable Notifications", callback_data=f"paused_admin_disable:{channel_id}")],
                    ]
                )
                
                await bot.send_message(owner_id, admin_text, reply_markup=keyboard, disable_web_page_preview=True)
                await update_last_ping_time(channel_id, user_id)
                logger.info("[PING_DEEPLINK] user=%s channel=%s action=ping_sent owner=%s", user_id, channel_id, owner_id)
            except Exception as e:
                logger.warning("[PING_DEEPLINK] user=%s channel=%s action=notify_admin failed: %s", user_id, channel_id, e, exc_info=True)
            
            return
        except (ValueError, IndexError) as e:
            logger.warning("[PING_DEEPLINK] invalid_payload: %s", payload, exc_info=True)

    # Use robust helper to ensure photo is sent first
    try:
        await send_image(
            client,
            message.chat.id,
            text=safe_caption(START_TEXT),
            reply_markup=_build_start_markup()
        )
    except Exception:
        await message.reply(
            START_TEXT,
            reply_markup=_build_start_markup()
        )

async def send_start_ui(client, chat_id: int | str, text: str | None = None):
	"""Send the same UI and content as `/start` to `chat_id`.

	This helper is safe to call from other modules and respects the same
	formatting and keyboard as the `/start` command.  Pass a custom ``text``
	to override the default start message (e.g. for personalised paused flows).
	"""
	if not bot.is_connected:
		logger.warning("send_start_ui: skipped send to chat=%s — bot is not connected", chat_id)
		return
	effective_text = text if text is not None else START_TEXT
	try:
		await send_image(client, chat_id, text=safe_caption(effective_text), reply_markup=_build_start_markup())
	except Exception:
		# Fallback to plain text if send_image fails
		try:
			await client.send_message(chat_id, safe_caption(effective_text), reply_markup=_build_start_markup())
		except Exception:
			# swallow — caller should handle logging
			pass
