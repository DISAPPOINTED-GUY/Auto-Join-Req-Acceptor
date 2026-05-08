"""
Centralized lifecycle cleanup service.

Shared execution layer for bot lifecycle events (removal, demotion).
Called exclusively by Aiogram when my_chat_member updates are received.

Responsibilities:
- Delete pending users queue
- Notify owner of removal
- Remove channel from active state
- Delete channel record
- Decrement global counters
"""

import asyncio
from typing import Optional, Dict, Any

from armada.__init__ import channels_collection, logger
from armada.database.active_users import remove_channel
from armada.database.system import decrement_total_channels, decrement_total_groups
from armada.database.pending_paused import clear_channel as delete_all_pending_users
from armada.utils.message_safe import safe_send_message


_LIFECYCLE_LOCK = asyncio.Lock()

async def resolve_channel_owner(channel_id: int) -> Optional[int]:
    """Resolve the primary channel owner/admin ID."""
    try:
        channel_doc = await channels_collection.find_one(
            {"channel_id": int(channel_id)},
            {"_id": 0, "owner_id": 1},
        )
        if channel_doc:
            owner_id = channel_doc.get("owner_id")
            if owner_id:
                return int(owner_id)
    except Exception as exc:
        logger.warning(
            "[LIFECYCLE] channel=%s action=resolve_owner result=failed: %s",
            channel_id,
            exc,
        )
    return None


async def cleanup_channel_state(
    channel_id: int,
    owner_id: Optional[int] = None,
    reason: str = "Bot no longer has administrative access.",
) -> Dict[str, Any]:
    """
    Centralized instant cleanup for a channel when bot is removed/demoted.

    Returns dict with cleanup results:
    {
        "channel_id": int,
        "owner_id": Optional[int],
        "owner_notified": bool,
        "state_cleaned": bool,
        "error": Optional[str]
    }
    """
    async with _LIFECYCLE_LOCK:
        channel_id = int(channel_id)
        result = {
            "channel_id": channel_id,
            "owner_id": owner_id,
            "owner_notified": False,
            "state_cleaned": False,
            "error": None,
        }

        try:
            # Resolve owner if not provided
            if owner_id is None:
                owner_id = await resolve_channel_owner(channel_id)
                result["owner_id"] = owner_id

            # Fetch channel doc for details
            channel_doc = await channels_collection.find_one(
                {"channel_id": channel_id},
                {"_id": 0},
            )

            channel_title = (channel_doc or {}).get("channel_title") or f"Channel {channel_id}"
            chat_type = (channel_doc or {}).get("chat_type", "").lower()

            # Step 1: Delete pending users queue for this channel
            try:
                # clear_channel deletes all pending users for a channel
                await delete_all_pending_users(channel_id)
            except Exception:
                logger.warning(
                    "[LIFECYCLE] channel=%s action=clear_pending_users result=failed",
                    channel_id,
                    exc_info=True,
                )

            # Step 2: Notify owner (primary admin only)
            if owner_id:
                try:
                    await _notify_owner_removal(owner_id, channel_id, channel_title, reason)
                    result["owner_notified"] = True
                except Exception as exc:
                    logger.warning(
                        "[LIFECYCLE] channel=%s owner=%s action=notify result=failed: %s",
                        channel_id,
                        owner_id,
                        exc,
                    )

            # Step 3: Remove channel from owner's active state
            if owner_id:
                try:
                    await remove_channel(int(owner_id), channel_id)
                except Exception:
                    logger.warning(
                        "[LIFECYCLE] channel=%s owner=%s action=remove_channel result=failed",
                        channel_id,
                        owner_id,
                        exc_info=True,
                    )

            # Step 4: Delete global channel record
            try:
                deleted_doc = await channels_collection.delete_one({"channel_id": channel_id})
                if deleted_doc.deleted_count > 0:
                    # Decrement global counters
                    try:
                        if chat_type in {"group", "supergroup"}:
                            await decrement_total_groups()
                        else:
                            await decrement_total_channels()
                    except Exception:
                        logger.warning(
                            "[LIFECYCLE] channel=%s action=decrement_counters result=failed",
                            channel_id,
                            exc_info=True,
                        )
                    result["state_cleaned"] = True
            except Exception:
                logger.warning(
                    "[LIFECYCLE] channel=%s action=delete_channel_doc result=failed",
                    channel_id,
                    exc_info=True,
                )

            logger.info(
                "[LIFECYCLE] channel=%s owner=%s action=cleanup_complete result=success",
                channel_id,
                owner_id,
            )

        except Exception as exc:
            result["error"] = str(exc)
            logger.error(
                "[LIFECYCLE] channel=%s action=cleanup result=error: %s",
                channel_id,
                exc,
                exc_info=True,
            )

        return result


async def _notify_owner_removal(
    owner_id: int,
    channel_id: int,
    channel_title: str,
    reason: str,
) -> None:
    """Notify owner that bot was removed from a channel."""
    try:
        # Fetch owner metadata for mention
        from armada.__init__ import active_users_collection

        owner_doc = await active_users_collection.find_one(
            {"user_id": int(owner_id)},
            {"_id": 0, "first_name": 1},
        )
        first_name = (owner_doc or {}).get("first_name") or f"User {owner_id}"

        # HTML-formatted notification (clean, no markdown escaping issues)
        message = (
            f"⚠️ <a href='tg://user?id={owner_id}'>{first_name}</a>, "
            f"the bot was removed or lost administrator access in <b>{channel_title}</b>.\n\n"
            f"Automatic join request approval is now unavailable for this channel unless the bot is added back as an administrator.\n\n"
            f"<i>Reason: {reason}</i>"
        )

        await safe_send_message(owner_id, message, parse_mode="html")
        logger.info(
            "[LIFECYCLE] owner=%s channel=%s action=notify_removal result=success",
            owner_id,
            channel_id,
        )
    except Exception as exc:
        logger.warning(
            "[LIFECYCLE] owner=%s channel=%s action=notify_removal result=failed: %s",
            owner_id,
            channel_id,
            exc,
        )
        raise
