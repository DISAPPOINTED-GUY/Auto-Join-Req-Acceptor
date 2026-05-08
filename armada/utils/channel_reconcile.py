import asyncio
from datetime import datetime, timezone
from html import escape

from pymongo import ReturnDocument
from pyrogram.enums import ParseMode

from armada.__init__ import (
    active_users_collection,
    bot,
    channels_collection,
    logger,
    users_collection,
)
from armada.database.active_users import remove_channel, set_status
from armada.database.pending_paused import clear_channel as clear_pending_channel
from armada.database.pending_paused import get_pending_users
from armada.database.system import decrement_total_channels, decrement_total_groups


STATE_ACTIVE = "active"
STATE_PHANTOM = "phantom"
STATE_GHOSTED = "ghosted"
ADMIN_STATUSES = {"administrator", "creator", "owner"}

RECONCILE_LOOP_INTERVAL_SECONDS = 300
PHANTOM_GHOST_DAYS_THRESHOLD = 7
PHANTOM_FAILURE_THRESHOLD = 12

_BOT_USER_ID: int | None = None
_BOT_USER_ID_LOCK = asyncio.Lock()
_RECONCILE_TASK = None
_RECONCILE_TASK_LOCK = asyncio.Lock()


async def _get_bot_user_id(client) -> int | None:
    global _BOT_USER_ID
    if _BOT_USER_ID is not None:
        return _BOT_USER_ID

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


async def _owner_entries_for_channel(channel_id: int) -> list[tuple[int, dict]]:
    docs = await active_users_collection.find(
        {"channels": {"$elemMatch": {"channel_id": int(channel_id)}}},
        {"_id": 0, "user_id": 1, "channels.$": 1},
    ).to_list(length=None)

    entries: list[tuple[int, dict]] = []
    for doc in docs or []:
        user_id = doc.get("user_id")
        if user_id is None:
            continue
        try:
            owner_id = int(user_id)
        except (TypeError, ValueError):
            continue
        channel_entries = doc.get("channels") or []
        channel_entry = channel_entries[0] if channel_entries else {}
        entries.append((owner_id, channel_entry))
    return entries


def _channel_display_name(chat, channel_doc: dict | None, channel_entry: dict | None) -> str:
    channel_title = str((channel_doc or {}).get("channel_title") or "").strip()
    if channel_title:
        return channel_title

    entry_title = str((channel_entry or {}).get("channel_title") or "").strip()
    if entry_title:
        return entry_title

    chat_title = str(getattr(chat, "title", "") or "").strip()
    if chat_title:
        return chat_title

    channel_username = str((channel_doc or {}).get("channel_username") or "").strip()
    if channel_username:
        return f"@{channel_username}" if not channel_username.startswith("@") else channel_username

    entry_username = str((channel_entry or {}).get("channel_username") or "").strip()
    if entry_username:
        return f"@{entry_username}" if not entry_username.startswith("@") else entry_username

    chat_username = str(getattr(chat, "username", "") or "").strip()
    if chat_username:
        return f"@{chat_username}" if not chat_username.startswith("@") else chat_username

    return "this channel"


def _to_utc(value) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    return None


def _phantom_days(channel_doc: dict) -> float:
    phantom_since = _to_utc((channel_doc or {}).get("phantom_since"))
    if not phantom_since:
        return 0.0
    return max(0.0, (datetime.now(timezone.utc) - phantom_since).total_seconds() / 86400.0)


async def _notify_owner_phantom(client, owner_id: int, channel_name: str) -> None:
    owner_doc = await users_collection.find_one(
        {"user_id": int(owner_id)},
        {"_id": 0, "first_name": 1, "username": 1},
    )
    first_name = (
        str((owner_doc or {}).get("first_name") or "").strip()
        or str((owner_doc or {}).get("username") or "").strip()
        or "there"
    )
    text = (
        f"⚠️ <a>{escape(first_name)}</a>,\n"
        f"the bot no longer has operational access in <b>{escape(channel_name)}</b>.\n\n"
        "The channel has entered phantom state.\n"
        "Automation is temporarily paused until administrative access is restored."
    )
    await client.send_message(int(owner_id), text, parse_mode=ParseMode.HTML)


async def _set_automation_status_for_owners(channel_id: int, status: str) -> None:
    owner_entries = await _owner_entries_for_channel(channel_id)
    for owner_id, _ in owner_entries:
        try:
            await set_status(int(owner_id), int(channel_id), status)
        except Exception:
            logger.warning(
                "[CHANNEL_STATE] owner=%s channel=%s action=set_status status=%s result=failed",
                owner_id,
                channel_id,
                status,
                exc_info=True,
            )


async def is_bot_admin_in_channel(client, channel_id: int) -> bool:
    bot_user_id = await _get_bot_user_id(client)
    if not bot_user_id:
        return False

    try:
        member = await client.get_chat_member(int(channel_id), int(bot_user_id))
        status = str(getattr(member, "status", "") or "").lower()
        return status in ADMIN_STATUSES
    except Exception:
        return False


async def _probe_channel_operational_state(client, channel_id: int) -> dict:
    bot_admin = await is_bot_admin_in_channel(client, channel_id)
    if bot_admin:
        return {
            "is_operational": True,
            "bot_admin": True,
            "channel_exists": True,
            "recoverable": True,
        }

    channel_exists = False
    try:
        await client.get_chat(int(channel_id))
        channel_exists = True
    except Exception:
        channel_exists = False

    return {
        "is_operational": False,
        "bot_admin": False,
        "channel_exists": bool(channel_exists),
        "recoverable": bool(channel_exists),
    }


async def enter_phantom_state(
    client,
    channel_id: int,
    owner_id: int | None = None,
    channel_doc: dict | None = None,
    chat=None,
    reason: str = "admin_access_lost",
    notify_owner: bool = True,
) -> dict:
    channel_id = int(channel_id)
    now = datetime.now(timezone.utc)
    if channel_doc is None:
        channel_doc = await channels_collection.find_one({"channel_id": channel_id}, {"_id": 0})

    owner_entries = await _owner_entries_for_channel(channel_id)
    owner_ids = {oid for oid, _ in owner_entries}
    if owner_id is not None:
        owner_ids.add(int(owner_id))
    channel_owner_from_doc = (channel_doc or {}).get("owner_id")
    if channel_owner_from_doc is not None:
        try:
            owner_ids.add(int(channel_owner_from_doc))
        except (TypeError, ValueError):
            pass

    primary_owner_id = None
    if owner_entries:
        primary_owner_id = owner_entries[0][0]
    elif owner_ids:
        primary_owner_id = sorted(owner_ids)[0]

    channel_entry = owner_entries[0][1] if owner_entries else {}
    channel_name = _channel_display_name(chat, channel_doc, channel_entry)
    previous_state = str((channel_doc or {}).get("state") or STATE_ACTIVE).lower()

    set_fields = {
        "state": STATE_PHANTOM,
        "automation_paused": True,
        "last_reconcile": now,
        "lifecycle_reason": str(reason),
        "lifecycle_updated_at": now,
        "updated_at": now,
    }
    if not (channel_doc or {}).get("phantom_since"):
        set_fields["phantom_since"] = now
    if (channel_doc or {}).get("last_successful_access") is None:
        set_fields["last_successful_access"] = now
    if primary_owner_id is not None:
        set_fields["owner_id"] = int(primary_owner_id)

    await channels_collection.update_one(
        {"channel_id": channel_id},
        {
            "$set": set_fields,
            "$setOnInsert": {
                "channel_id": channel_id,
                "accepted_count": 0,
                "milestones_hit": [],
                "last_logged_milestone": 0,
                "reconcile_failures": 0,
            },
        },
        upsert=True,
    )

    await _set_automation_status_for_owners(channel_id, "paused")

    should_notify = notify_owner and primary_owner_id is not None and previous_state != STATE_PHANTOM
    if should_notify:
        try:
            await _notify_owner_phantom(client, int(primary_owner_id), channel_name)
        except Exception:
            logger.warning(
                "[PHANTOM] owner=%s channel=%s action=notify result=failed",
                primary_owner_id,
                channel_id,
                exc_info=True,
            )

    logger.warning(
        "[PHANTOM] channel=%s state_from=%s state_to=%s owner=%s reason=%s",
        channel_id,
        previous_state,
        STATE_PHANTOM,
        primary_owner_id,
        reason,
    )
    return {
        "channel_id": channel_id,
        "state": STATE_PHANTOM,
        "owner_id": primary_owner_id,
        "channel_name": channel_name,
    }


async def restore_active_state(
    client,
    channel_id: int,
    owner_id: int | None = None,
    reason: str = "admin_access_restored",
) -> bool:
    channel_id = int(channel_id)
    now = datetime.now(timezone.utc)

    set_fields = {
        "state": STATE_ACTIVE,
        "automation_paused": False,
        "last_successful_access": now,
        "last_reconcile": now,
        "lifecycle_reason": str(reason),
        "lifecycle_updated_at": now,
        "updated_at": now,
        "reconcile_failures": 0,
    }
    if owner_id is not None:
        set_fields["owner_id"] = int(owner_id)

    result = await channels_collection.update_one(
        {"channel_id": channel_id},
        {
            "$set": set_fields,
            "$unset": {
                "phantom_since": "",
                "ghosted_at": "",
                "ghost_cleanup_at": "",
                "ghost_cleanup_done": "",
                "ghost_cleanup_reason": "",
                "ghost_queue_archive": "",
            },
        },
        upsert=False,
    )

    await _set_automation_status_for_owners(channel_id, "active")
    logger.info("[CHANNEL_STATE] channel=%s state=%s reason=%s", channel_id, STATE_ACTIVE, reason)
    return bool(result.modified_count)


async def _hard_cleanup_ghost_channel(channel_doc: dict, reason: str) -> None:
    channel_id = int(channel_doc.get("channel_id"))
    if channel_doc.get("ghost_cleanup_done"):
        return

    queue_users = await get_pending_users(channel_id)
    queue_archive = {
        "count": len(queue_users),
        "sample_user_ids": [int(user_id) for user_id in queue_users[:20]],
    }
    try:
        await clear_pending_channel(channel_id)
    except Exception:
        logger.warning("[GHOST] channel=%s action=clear_pending result=failed", channel_id, exc_info=True)

    owner_entries = await _owner_entries_for_channel(channel_id)
    for owner_id, _ in owner_entries:
        try:
            await remove_channel(int(owner_id), channel_id)
        except Exception:
            logger.warning(
                "[GHOST] owner=%s channel=%s action=remove_channel result=failed",
                owner_id,
                channel_id,
                exc_info=True,
            )

    chat_type = str(channel_doc.get("chat_type") or "").lower()
    try:
        if chat_type in {"group", "supergroup"}:
            await decrement_total_groups()
        else:
            await decrement_total_channels()
    except Exception:
        logger.warning("[GHOST] channel=%s action=decrement_stats result=failed", channel_id, exc_info=True)

    now = datetime.now(timezone.utc)
    await channels_collection.update_one(
        {"channel_id": channel_id},
        {
            "$set": {
                "ghost_cleanup_done": True,
                "ghost_cleanup_at": now,
                "ghost_cleanup_reason": str(reason),
                "ghost_queue_archive": queue_archive,
                "updated_at": now,
            }
        },
        upsert=False,
    )
    logger.warning(
        "[GHOST] channel=%s action=hard_cleanup result=success archived_queue=%s",
        channel_id,
        len(queue_users),
    )


async def _transition_to_ghosted(channel_doc: dict, reason: str) -> None:
    channel_id = int(channel_doc.get("channel_id"))
    now = datetime.now(timezone.utc)
    await channels_collection.update_one(
        {"channel_id": channel_id},
        {
            "$set": {
                "state": STATE_GHOSTED,
                "automation_paused": True,
                "ghosted_at": now,
                "lifecycle_reason": str(reason),
                "lifecycle_updated_at": now,
                "updated_at": now,
            }
        },
        upsert=False,
    )
    logger.warning("[CHANNEL_STATE] channel=%s state=%s reason=%s", channel_id, STATE_GHOSTED, reason)
    await _hard_cleanup_ghost_channel(channel_doc, reason)


async def _evaluate_ghost_state(channel_doc: dict, probe: dict) -> bool:
    phantom_days = _phantom_days(channel_doc)
    reconcile_failures = int((channel_doc or {}).get("reconcile_failures", 0) or 0)
    bot_still_not_admin = not bool(probe.get("bot_admin"))
    channel_non_operational = not bool(probe.get("is_operational"))
    recoverable = bool(probe.get("recoverable"))

    should_ghost = (
        phantom_days >= PHANTOM_GHOST_DAYS_THRESHOLD
        and reconcile_failures >= PHANTOM_FAILURE_THRESHOLD
        and bot_still_not_admin
        and channel_non_operational
        and not recoverable
    )
    if not should_ghost:
        return False

    await _transition_to_ghosted(
        channel_doc,
        reason=(
            f"phantom_days={phantom_days:.2f};"
            f"reconcile_failures={reconcile_failures};"
            f"bot_still_not_admin={bot_still_not_admin};"
            f"channel_non_operational={channel_non_operational};"
            f"recoverable={recoverable}"
        ),
    )
    return True


async def reconcile_phantom_channels(client, limit: int = 200) -> dict:
    now = datetime.now(timezone.utc)
    phantom_channels = await channels_collection.find(
        {"state": STATE_PHANTOM},
        {"_id": 0},
    ).to_list(length=int(limit))

    restored = 0
    still_phantom = 0
    ghosted = 0
    for channel_doc in phantom_channels:
        channel_id = int(channel_doc.get("channel_id"))
        probe = await _probe_channel_operational_state(client, channel_id)
        if probe.get("is_operational"):
            await restore_active_state(
                client,
                channel_id,
                owner_id=channel_doc.get("owner_id"),
                reason="reconcile_admin_access_restored",
            )
            restored += 1
            continue

        result = await channels_collection.find_one_and_update(
            {"channel_id": channel_id, "state": STATE_PHANTOM},
            {
                "$set": {
                    "last_reconcile": now,
                    "lifecycle_updated_at": now,
                    "updated_at": now,
                    "reconcile_probe": {
                        "bot_admin": bool(probe.get("bot_admin")),
                        "channel_exists": bool(probe.get("channel_exists")),
                        "recoverable": bool(probe.get("recoverable")),
                    },
                },
                "$inc": {"reconcile_failures": 1},
            },
            projection={"_id": 0},
            return_document=ReturnDocument.AFTER,
        )
        if not result:
            continue

        if await _evaluate_ghost_state(result, probe):
            ghosted += 1
            continue

        still_phantom += 1
        logger.info(
            "[RECONCILE] channel=%s result=still_phantom failures=%s recoverable=%s",
            channel_id,
            int(result.get("reconcile_failures", 0)),
            probe.get("recoverable"),
        )

    if phantom_channels:
        logger.info(
            "[RECONCILE] scanned=%s restored=%s phantom=%s ghosted=%s",
            len(phantom_channels),
            restored,
            still_phantom,
            ghosted,
        )

    return {
        "scanned": len(phantom_channels),
        "restored": restored,
        "phantom": still_phantom,
        "ghosted": ghosted,
    }


async def _reconcile_loop(client) -> None:
    logger.info("[RECONCILE] background_loop=started interval_seconds=%s", RECONCILE_LOOP_INTERVAL_SECONDS)
    while True:
        try:
            if bot.is_connected:
                await reconcile_phantom_channels(client)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("[RECONCILE] background_loop result=failed", exc_info=True)
        await asyncio.sleep(RECONCILE_LOOP_INTERVAL_SECONDS)


async def ensure_reconcile_task(client) -> None:
    global _RECONCILE_TASK
    async with _RECONCILE_TASK_LOCK:
        if _RECONCILE_TASK is None or _RECONCILE_TASK.done():
            _RECONCILE_TASK = asyncio.create_task(_reconcile_loop(client))


async def reconcile_active_user_channels(client, user_id: int) -> list[int]:
    await ensure_reconcile_task(client)
    doc = await active_users_collection.find_one(
        {"user_id": int(user_id)},
        {"_id": 0, "channels": 1},
    )
    channels = (doc or {}).get("channels") or []
    phantom_channel_ids: list[int] = []

    for channel in channels:
        if not isinstance(channel, dict):
            continue
        channel_id = channel.get("channel_id")
        try:
            channel_id_int = int(channel_id)
        except (TypeError, ValueError):
            continue

        is_admin = await is_bot_admin_in_channel(client, channel_id_int)
        if is_admin:
            await restore_active_state(
                client,
                channel_id_int,
                owner_id=int(user_id),
                reason="owner_reconcile_admin_access_restored",
            )
            continue

        try:
            await enter_phantom_state(
                client,
                channel_id_int,
                owner_id=int(user_id),
                reason="owner_reconcile_admin_access_missing",
                notify_owner=False,
            )
            phantom_channel_ids.append(channel_id_int)
        except Exception:
            logger.warning(
                "[RECONCILE] owner=%s channel=%s action=enter_phantom result=failed",
                user_id,
                channel_id_int,
                exc_info=True,
            )

    return phantom_channel_ids
