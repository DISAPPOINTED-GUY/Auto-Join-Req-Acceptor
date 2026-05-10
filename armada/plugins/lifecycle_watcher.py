import asyncio

from armada.__init__ import bot, channels_collection, logger
from armada.utils.channel_reconcile import ensure_reconcile_worker, transition_channel_to_phantom


_BOT_USER_ID: int | None = None
_BOT_USER_ID_LOCK = asyncio.Lock()


def _status_text(member) -> str:
    raw = getattr(member, "status", None)
    value = getattr(raw, "value", raw)
    return str(value or "").lower()


async def _get_bot_user_id(client) -> int | None:
    global _BOT_USER_ID
    async with _BOT_USER_ID_LOCK:
        if _BOT_USER_ID is not None:
            return _BOT_USER_ID
        try:
            me = await client.get_me()
            _BOT_USER_ID = int(me.id)
        except Exception:
            logger.warning("[LIFECYCLE] action=get_bot_user_id result=failed", exc_info=True)
            return None
        return _BOT_USER_ID


@bot.on_chat_member_updated()
async def lifecycle_watcher(client, update):
    chat = getattr(update, "chat", None)
    if not chat:
        return

    logger.info(
        "[LIFECYCLE_DEBUG] stage=update_received chat=%s",
        getattr(chat, "id", None),
    )

    await ensure_reconcile_worker(client)

    new_member = getattr(update, "new_chat_member", None)
    new_member_user = getattr(new_member, "user", None)
    member_user_id = getattr(new_member_user, "id", None)
    if member_user_id is not None:
        member_user_id = int(member_user_id)
    bot_user_id = await _get_bot_user_id(client)
    if not bot_user_id or member_user_id is None or member_user_id != bot_user_id:
        return

    channel_id = int(getattr(chat, "id", 0) or 0)
    old_member = getattr(update, "old_chat_member", None)
    old_status = _status_text(old_member)
    new_status = _status_text(new_member)
    logger.info(
        "[LIFECYCLE_DEBUG] stage=parsed_status channel=%s old_status=%s new_status=%s",
        channel_id,
        old_status,
        new_status,
    )

    admin_statuses = {"administrator", "creator", "owner"}
    if new_status in admin_statuses:
        return

    should_mark_phantom = new_status in {"kicked", "left"} or (old_status in admin_statuses and new_status not in admin_statuses)
    if not should_mark_phantom:
        return

    action_type = "removal" if new_status in {"kicked", "left"} else "demotion"
    logger.warning(
        "[LIFECYCLE] channel=%s action=%s old_status=%s new_status=%s result=detected",
        channel_id,
        action_type,
        old_status,
        new_status,
    )

    channel_doc = await channels_collection.find_one({"channel_id": channel_id}, {"_id": 0})
    owner_id = (channel_doc or {}).get("owner_id")

    try:
        logger.info(
            "[LIFECYCLE_DEBUG] stage=transition_invoke channel=%s owner=%s reason=%s",
            channel_id,
            owner_id,
            f"status_changed_{old_status}_to_{new_status}",
        )
        await transition_channel_to_phantom(
            client,
            channel_id,
            reason=f"status_changed_{old_status}_to_{new_status}",
            channel_doc=channel_doc,
            owner_id=int(owner_id) if owner_id is not None else None,
            chat=chat,
            notify_owner=True,
        )
        logger.warning(
            "[LIFECYCLE] channel=%s action=%s owner=%s next_state=phantom result=success",
            channel_id,
            action_type,
            owner_id,
        )
    except Exception:
        logger.error(
            "[LIFECYCLE] channel=%s action=%s next_state=phantom result=failed",
            channel_id,
            action_type,
            exc_info=True,
        )
