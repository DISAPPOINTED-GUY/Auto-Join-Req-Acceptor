import asyncio
from datetime import datetime, timedelta, timezone
from html import escape

from pyrogram.enums import ParseMode
from pyrogram.errors import ChannelInvalid, ChannelPrivate, ChatAdminRequired, PeerIdInvalid, UserNotParticipant

from armada.__init__ import active_users_collection, channels_collection, logger
from armada.database.pending_paused import clear_channel as clear_pending_queue
from armada.database.system import decrement_total_channels, decrement_total_groups


ACTIVE_STATE = "active"
PHANTOM_STATE = "phantom"
GHOSTED_STATE = "ghosted"

_RECONCILE_BACKOFF_SECONDS = (600, 3600, 21600, 86400)
_RECONCILE_WORKER_SLEEP_SECONDS = 60
_RECONCILE_BATCH_LIMIT = 25
_GHOST_PHANTOM_MIN_AGE = timedelta(days=7)
_GHOST_FAILURE_MIN = 4
_HARD_CLEANUP_GHOST_MIN_AGE = timedelta(days=14)
_HARD_CLEANUP_FAILURE_MIN = 6
_PHANTOM_IMMEDIATE_CONFIRM_FAILURES = 5

_BOT_USER_ID: int | None = None
_BOT_USER_ID_LOCK = asyncio.Lock()
_RECONCILE_TASK: asyncio.Task | None = None
_RECONCILE_TASK_LOCK = asyncio.Lock()
_STARTUP_RECONCILE_DONE = False
_STARTUP_RECONCILE_LOCK = asyncio.Lock()


async def _ensure_lifecycle_indexes() -> None:
    await channels_collection.create_index([("lifecycle.state", 1), ("lifecycle.next_reconcile_at", 1)])


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _next_reconcile_delay_seconds(reconcile_failures: int) -> int:
    failures = max(0, int(reconcile_failures))
    idx = min(failures, len(_RECONCILE_BACKOFF_SECONDS) - 1)
    return int(_RECONCILE_BACKOFF_SECONDS[idx])


def _phantom_immediate_failures(lifecycle_doc: dict | None) -> int:
    return max(0, int((lifecycle_doc or {}).get("phantom_immediate_failures", 0) or 0))


def _is_phantom_confirmed(lifecycle_doc: dict | None) -> bool:
    lifecycle_doc = lifecycle_doc or {}
    if lifecycle_doc.get("phantom_confirmed_at"):
        return True
    return _phantom_immediate_failures(lifecycle_doc) >= _PHANTOM_IMMEDIATE_CONFIRM_FAILURES


async def _record_immediate_phantom_failure(channel_id: int) -> tuple[int, bool]:
    now = _utc_now()
    await channels_collection.update_one(
        {"channel_id": int(channel_id), "lifecycle.state": PHANTOM_STATE},
        {
            "$inc": {"lifecycle.phantom_immediate_failures": 1},
            "$set": {"updated_at": now},
        },
        upsert=False,
    )
    doc = await channels_collection.find_one(
        {"channel_id": int(channel_id)},
        {"_id": 0, "lifecycle.phantom_immediate_failures": 1, "lifecycle.phantom_confirmed_at": 1},
    )
    lifecycle = (doc or {}).get("lifecycle") or {}
    failures = _phantom_immediate_failures(lifecycle)
    confirmed = _is_phantom_confirmed(lifecycle)
    if not confirmed and failures >= _PHANTOM_IMMEDIATE_CONFIRM_FAILURES:
        await channels_collection.update_one(
            {"channel_id": int(channel_id)},
            {
                "$set": {
                    "updated_at": now,
                    "lifecycle.phantom_confirmed_at": now,
                }
            },
            upsert=False,
        )
        confirmed = True
    return failures, confirmed


def _status_text(value) -> str:
    base = getattr(value, "value", value)
    return str(base or "").lower()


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
            logger.warning("[RECONCILE] action=get_bot_user_id result=failed", exc_info=True)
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
        channels = doc.get("channels") or []
        channel_entry = channels[0] if channels else {}
        entries.append((owner_id, channel_entry))
    return entries


def _channel_display_name(channel_doc: dict | None, channel_entry: dict | None, chat_title: str | None = None, chat_username: str | None = None) -> str:
    title = str((channel_doc or {}).get("channel_title") or "").strip()
    if title:
        return title

    entry_title = str((channel_entry or {}).get("channel_title") or "").strip()
    if entry_title:
        return entry_title

    if chat_title and str(chat_title).strip():
        return str(chat_title).strip()

    username = str((channel_doc or {}).get("channel_username") or "").strip()
    if username:
        return f"@{username}" if not username.startswith("@") else username

    entry_username = str((channel_entry or {}).get("channel_username") or "").strip()
    if entry_username:
        return f"@{entry_username}" if not entry_username.startswith("@") else entry_username

    if chat_username and str(chat_username).strip():
        text = str(chat_username).strip()
        return f"@{text}" if not text.startswith("@") else text

    return "this channel"


async def _set_active_users_channel_state(channel_id: int, state: str) -> None:
    # Only update lifecycle fields here. Do NOT overwrite moderation `status`.
    # Moderation mode (accepting/paused) is stored independently in channels_collection
    # and is restored explicitly during ACTIVE transitions.
    result = await active_users_collection.update_many(
        {"channels.channel_id": int(channel_id)},
        {
            "$set": {
                "channels.$[channel].lifecycle_state": str(state),
                "channels.$[channel].lifecycle_updated_at": _utc_now(),
            }
        },
        array_filters=[{"channel.channel_id": int(channel_id)}],
    )
    logger.info(
        "[LIFECYCLE_DEBUG] stage=active_users_state_update channel=%s state=%s matched=%s modified=%s",
        channel_id,
        state,
        getattr(result, "matched_count", 0),
        getattr(result, "modified_count", 0),
    )


async def _notify_owner_phantom(client, owner_id: int, channel_name: str) -> None:
    owner_doc = await active_users_collection.find_one(
        {"user_id": int(owner_id)},
        {"_id": 0, "first_name": 1, "username": 1},
    )
    first_name = str(
        (owner_doc or {}).get("first_name")
        or (owner_doc or {}).get("username")
        or f"User {owner_id}"
    ).strip()
    message = (
        f"⚠️ <a href=\"tg://user?id={int(owner_id)}\">{escape(first_name)}</a>,\n"
        f"the bot no longer has operational access in <b>{escape(channel_name)}</b>.\n\n"
        "The channel has entered phantom state.\n"
        "Automation is temporarily paused until administrative access is restored."
    )
    await client.send_message(int(owner_id), message, parse_mode=ParseMode.HTML)


async def transition_channel_to_phantom(
    client,
    channel_id: int,
    *,
    reason: str,
    channel_doc: dict | None = None,
    owner_id: int | None = None,
    chat=None,
    notify_owner: bool = True,
) -> dict:
    await _ensure_lifecycle_indexes()

    channel_id = int(channel_id)
    now = _utc_now()
    channel_doc = channel_doc or await channels_collection.find_one({"channel_id": channel_id}, {"_id": 0})
    owner_entries = await _owner_entries_for_channel(channel_id)

    if owner_id is not None:
        owner_entries_ids = {owner for owner, _entry in owner_entries}
        if int(owner_id) not in owner_entries_ids:
            owner_entries.insert(0, (int(owner_id), {}))

    if channel_doc and channel_doc.get("owner_id") is not None:
        try:
            doc_owner = int(channel_doc.get("owner_id"))
            if doc_owner not in {owner for owner, _entry in owner_entries}:
                owner_entries.insert(0, (doc_owner, {}))
        except (TypeError, ValueError):
            pass

    lifecycle_doc = (channel_doc or {}).get("lifecycle") or {}
    previous_state = str(lifecycle_doc.get("state") or ACTIVE_STATE).lower()
    phantom_since = lifecycle_doc.get("phantom_since") or now
    last_successful_access = lifecycle_doc.get("last_successful_access") or now
    immediate_failures = _phantom_immediate_failures(lifecycle_doc)
    phantom_confirmed = _is_phantom_confirmed(lifecycle_doc)
    if previous_state != PHANTOM_STATE:
        immediate_failures = 0
        phantom_confirmed = False

    channel_entry = owner_entries[0][1] if owner_entries else {}
    channel_name = _channel_display_name(
        channel_doc,
        channel_entry,
        chat_title=getattr(chat, "title", None) if chat is not None else None,
        chat_username=getattr(chat, "username", None) if chat is not None else None,
    )

    next_reconcile_at = now + timedelta(seconds=_next_reconcile_delay_seconds(int(lifecycle_doc.get("reconcile_failures", 0))))
    update_fields = {
        "updated_at": now,
        "lifecycle.state": PHANTOM_STATE,
        "lifecycle.phantom_since": phantom_since,
        "lifecycle.last_reconcile": now,
        "lifecycle.reconcile_failures": int(lifecycle_doc.get("reconcile_failures", 0)),
        "lifecycle.last_successful_access": last_successful_access,
        "lifecycle.next_reconcile_at": next_reconcile_at,
        "lifecycle.last_failure_reason": str(reason),
        "lifecycle.phantom_immediate_failures": int(immediate_failures),
    }
    unset_fields = {}
    if not phantom_confirmed:
        unset_fields["lifecycle.phantom_confirmed_at"] = ""
    if previous_state != PHANTOM_STATE:
        unset_fields["operational_restore_completed_at"] = ""
        unset_fields["operational_restore_claim_at"] = ""
    # Persist moderation mode separately so it can be restored later. Prefer
    # an existing stored value (do not overwrite) otherwise derive from the
    # first owner entry's channel status if available.
    existing_moderation = (channel_doc or {}).get("moderation_mode")
    if not existing_moderation:
        derived_mode = None
        if owner_entries:
            try:
                derived_mode = str((owner_entries[0][1] or {}).get("status") or "").lower()
            except Exception:
                derived_mode = None
        if not derived_mode:
            derived_mode = "active"
        update_fields["moderation_mode"] = derived_mode

    raw_chat_type = getattr(chat, "type", "")
    chat_type = str((channel_doc or {}).get("chat_type") or getattr(raw_chat_type, "value", raw_chat_type) or "").strip().lower()
    if chat_type:
        update_fields["chat_type"] = chat_type

    channel_title = str((channel_doc or {}).get("channel_title") or getattr(chat, "title", "") or "").strip()
    if channel_title:
        update_fields["channel_title"] = channel_title

    channel_username = str((channel_doc or {}).get("channel_username") or getattr(chat, "username", "") or "").strip()
    if channel_username:
        update_fields["channel_username"] = channel_username

    channel_link = str((channel_doc or {}).get("link") or "").strip()
    if channel_link:
        update_fields["link"] = channel_link

    update_result = await channels_collection.update_one(
        {"channel_id": channel_id},
        (
            {
                "$set": update_fields,
                "$setOnInsert": {
                    "channel_id": channel_id,
                    "accepted_count": int((channel_doc or {}).get("accepted_count", 0)),
                    "milestones_hit": list((channel_doc or {}).get("milestones_hit") or []),
                    "last_logged_milestone": int((channel_doc or {}).get("last_logged_milestone", 0)),
                },
                "$unset": unset_fields,
            }
            if unset_fields
            else {
                "$set": update_fields,
                "$setOnInsert": {
                    "channel_id": channel_id,
                    "accepted_count": int((channel_doc or {}).get("accepted_count", 0)),
                    "milestones_hit": list((channel_doc or {}).get("milestones_hit") or []),
                    "last_logged_milestone": int((channel_doc or {}).get("last_logged_milestone", 0)),
                },
            }
        ),
        upsert=True,
    )
    logger.info(
        "[LIFECYCLE_DEBUG] stage=channels_state_update channel=%s state=%s matched=%s modified=%s upserted=%s",
        channel_id,
        PHANTOM_STATE,
        getattr(update_result, "matched_count", 0),
        getattr(update_result, "modified_count", 0),
        bool(getattr(update_result, "upserted_id", None)),
    )

    await _set_active_users_channel_state(channel_id, PHANTOM_STATE)

    reconciled_state = PHANTOM_STATE
    should_run_immediate = previous_state != PHANTOM_STATE and not phantom_confirmed
    if should_run_immediate:
        try:
            post_transition_doc = await channels_collection.find_one({"channel_id": channel_id}, {"_id": 0})
            if post_transition_doc:
                reconciled_state = await reconcile_channel(client, post_transition_doc)
                if reconciled_state != ACTIVE_STATE:
                    aggressive_failures, aggressive_confirmed = await _record_immediate_phantom_failure(channel_id)
                    logger.info(
                        "[RECONCILE] channel=%s action=immediate_phantom_retry failures=%s confirmed=%s",
                        channel_id,
                        aggressive_failures,
                        aggressive_confirmed,
                    )
                logger.info(
                    "[LIFECYCLE_DEBUG] stage=post_phantom_reconcile channel=%s result=%s",
                    channel_id,
                    reconciled_state,
                )
        except Exception:
            try:
                aggressive_failures, aggressive_confirmed = await _record_immediate_phantom_failure(channel_id)
                logger.info(
                    "[RECONCILE] channel=%s action=immediate_phantom_retry failures=%s confirmed=%s",
                    channel_id,
                    aggressive_failures,
                    aggressive_confirmed,
                )
            except Exception:
                logger.warning("[RECONCILE] channel=%s action=immediate_failure_record result=failed", channel_id, exc_info=True)
            logger.warning(
                "[RECONCILE] channel=%s action=post_phantom_immediate result=failed",
                channel_id,
                exc_info=True,
            )

    if notify_owner and previous_state != PHANTOM_STATE and owner_entries and reconciled_state == PHANTOM_STATE:
        try:
            await _notify_owner_phantom(client, int(owner_entries[0][0]), channel_name)
            logger.info(
                "[LIFECYCLE_DEBUG] stage=notify_owner channel=%s owner=%s result=sent",
                channel_id,
                int(owner_entries[0][0]),
            )
        except Exception:
            logger.warning("[PHANTOM] channel=%s action=notify_owner result=failed", channel_id, exc_info=True)

    # Semantic lifecycle log: concise transition message for operators
    try:
        logger.info("[LIFECYCLE] %s transitioned %s → %s", channel_name, previous_state.upper(), PHANTOM_STATE.upper())
    except Exception:
        logger.warning(
            "[PHANTOM] channel=%s action=transition previous_state=%s next_state=%s reason=%s",
            channel_id,
            previous_state,
            PHANTOM_STATE,
            reason,
        )
    return {
        "channel_id": channel_id,
        "state": PHANTOM_STATE,
        "previous_state": previous_state,
        "owners": [owner for owner, _entry in owner_entries],
    }


async def transition_channel_to_active(channel_id: int, *, reason: str = "admin_restored") -> None:
    await _ensure_lifecycle_indexes()

    channel_id = int(channel_id)
    # fetch existing doc to derive previous state and friendly name for logging
    channel_doc = await channels_collection.find_one({"channel_id": channel_id}, {"_id": 0})
    lifecycle_doc = (channel_doc or {}).get("lifecycle") or {}
    previous_state = str(lifecycle_doc.get("state") or PHANTOM_STATE).lower()
    channel_name = _channel_display_name(channel_doc, None)
    now = _utc_now()
    await channels_collection.update_one(
        {"channel_id": channel_id},
        {
            "$set": {
                "updated_at": now,
                "lifecycle.state": ACTIVE_STATE,
                "lifecycle.last_reconcile": now,
                "lifecycle.reconcile_failures": 0,
                "lifecycle.last_successful_access": now,
                "lifecycle.next_reconcile_at": None,
                "lifecycle.last_failure_reason": "",
                "lifecycle.phantom_immediate_failures": 0,
            },
            "$unset": {
                "lifecycle.phantom_since": "",
                "lifecycle.ghosted_at": "",
                "lifecycle.cleanup_eligible_at": "",
                "lifecycle.phantom_confirmed_at": "",
            },
        },
        upsert=False,
    )

    await _set_active_users_channel_state(channel_id, ACTIVE_STATE)
    # Restore moderation mode into active_users `channels.$.status` if we
    # previously persisted it. This keeps moderation intent independent of
    # lifecycle transitions.
    try:
        moderation_mode = str((channel_doc or {}).get("moderation_mode") or "").lower()
        if moderation_mode:
            result = await active_users_collection.update_many(
                {"channels.channel_id": int(channel_id)},
                {"$set": {"channels.$[channel].status": moderation_mode}},
                array_filters=[{"channel.channel_id": int(channel_id)}],
            )
            logger.info(
                "[LIFECYCLE_DEBUG] stage=restore_moderation channel=%s moderation_mode=%s matched=%s modified=%s",
                channel_id,
                moderation_mode,
                getattr(result, "matched_count", 0),
                getattr(result, "modified_count", 0),
            )
    except Exception:
        logger.warning("[LIFECYCLE] channel=%s action=restore_moderation result=failed", channel_id, exc_info=True)
    # Semantic lifecycle log: concise transition message for operators
    try:
        logger.info("[LIFECYCLE] %s transitioned %s → %s", channel_name, previous_state.upper(), ACTIVE_STATE.upper())
    except Exception:
        logger.info("[CHANNEL_STATE] channel=%s action=transition next_state=%s reason=%s", channel_id, ACTIVE_STATE, reason)


async def restore_operational_truth(channel_id: int, *, reason: str = "operational_restore") -> None:
    """Restore only lifecycle connectivity truth and active-user mapping.

    This intentionally does not touch pending queues, paused storage, request
    history, or dedupe/runtime tracking.
    """
    await transition_channel_to_active(channel_id, reason=reason)


async def transition_channel_to_ghosted(channel_id: int, *, reason: str) -> None:
    await _ensure_lifecycle_indexes()

    channel_id = int(channel_id)
    # derive previous state / friendly name for concise logging
    channel_doc = await channels_collection.find_one({"channel_id": channel_id}, {"_id": 0})
    lifecycle_doc = (channel_doc or {}).get("lifecycle") or {}
    previous_state = str(lifecycle_doc.get("state") or PHANTOM_STATE).lower()
    channel_name = _channel_display_name(channel_doc, None)
    now = _utc_now()
    # Persist moderation_mode separately when escalating to ghosted if missing
    existing_moderation = (channel_doc or {}).get("moderation_mode")
    update_fields_extra = {}
    if not existing_moderation:
        # derive from channel entry if possible
        derived_mode = "active"
        try:
            owner_entries = await _owner_entries_for_channel(channel_id)
            if owner_entries:
                derived_mode = str((owner_entries[0][1] or {}).get("status") or "active").lower()
        except Exception:
            pass
        update_fields_extra["moderation_mode"] = derived_mode

    await channels_collection.update_one(
        {"channel_id": channel_id},
        {
            "$set": {
                "updated_at": now,
                "lifecycle.state": GHOSTED_STATE,
                "lifecycle.ghosted_at": now,
                "lifecycle.last_reconcile": now,
                "lifecycle.last_failure_reason": str(reason),
                "lifecycle.next_reconcile_at": now + timedelta(seconds=_RECONCILE_BACKOFF_SECONDS[-1]),
                "lifecycle.cleanup_eligible_at": now + _HARD_CLEANUP_GHOST_MIN_AGE,
                **update_fields_extra,
            },
        },
        upsert=False,
    )
    await _set_active_users_channel_state(channel_id, GHOSTED_STATE)
    try:
        logger.warning("[LIFECYCLE] %s escalated %s → %s", channel_name, previous_state.upper(), GHOSTED_STATE.upper())
    except Exception:
        logger.warning("[GHOST] channel=%s action=transition reason=%s", channel_id, reason)


async def _hard_cleanup_ghost_channel(channel_id: int, *, reason: str) -> None:
    channel_id = int(channel_id)
    channel_doc = await channels_collection.find_one_and_delete(
        {"channel_id": channel_id, "lifecycle.state": GHOSTED_STATE},
        {"_id": 0},
    )
    if not channel_doc:
        return

    owner_entries = await _owner_entries_for_channel(channel_id)
    for owner_id, _entry in owner_entries:
        await active_users_collection.update_one(
            {"user_id": int(owner_id)},
            {"$pull": {"channels": {"channel_id": channel_id}}},
            upsert=False,
        )
        try:
            from armada.database.active_users import remove_user_if_no_channels
            await remove_user_if_no_channels(int(owner_id))
        except Exception:
            logger.warning("[GHOST] owner=%s action=remove_user_if_no_channels result=failed", owner_id, exc_info=True)

    try:
        await clear_pending_queue(channel_id)
    except Exception:
        logger.warning("[GHOST] channel=%s action=clear_pending_queue result=failed", channel_id, exc_info=True)

    chat_type = str(channel_doc.get("chat_type") or "").lower()
    try:
        if chat_type in {"group", "supergroup"}:
            await decrement_total_groups()
        else:
            await decrement_total_channels()
    except Exception:
        logger.warning("[GHOST] channel=%s action=decrement_stats result=failed", channel_id, exc_info=True)

    logger.warning("[GHOST] channel=%s action=hard_cleanup result=success reason=%s", channel_id, reason)


async def _check_channel_operational_truth(client, channel_id: int, bot_user_id: int | None) -> tuple[bool, bool, str]:
    if not bot_user_id:
        return False, True, "bot_identity_unavailable"

    member_reason = ""
    member_unreachable = False
    try:
        member = await client.get_chat_member(int(channel_id), int(bot_user_id))
        status = _status_text(getattr(member, "status", ""))
        if status in {"administrator", "creator", "owner"}:
            return True, True, "admin_access_restored"
        if status in {"left", "kicked"}:
            member_reason = f"member_status_{status}"
        else:
            member_reason = f"member_status_{status or 'unknown'}"
    except UserNotParticipant:
        member_reason = "bot_not_participant"
    except ChatAdminRequired:
        member_reason = "chat_admin_required"
    except (ChannelPrivate, ChannelInvalid, PeerIdInvalid):
        member_unreachable = True
        member_reason = "channel_unreachable"
    except Exception:
        member_reason = "member_probe_failed"

    probe_failures: list[str] = [member_reason] if member_reason else []
    total_unreachable_failures = 1 if member_unreachable else 0
    total_probes = 1

    try:
        await client.export_chat_invite_link(int(channel_id))
        return True, True, "invite_export_probe_success"
    except ChatAdminRequired:
        probe_failures.append("invite_export_admin_required")
    except (ChannelPrivate, ChannelInvalid, PeerIdInvalid):
        total_unreachable_failures += 1
        probe_failures.append("invite_export_unreachable")
    except Exception:
        probe_failures.append("invite_export_probe_failed")
    total_probes += 1

    # History and get_chat probes only confirm channel reachability/existence —
    # never admin rights (public channels succeed even after bot demotion).
    channel_reachable = False
    try:
        history_cursor = client.get_chat_history(int(channel_id), limit=1)
        async for _ in history_cursor:
            break
        channel_reachable = True
        probe_failures.append("history_reachable_without_admin")
    except (ChannelPrivate, ChannelInvalid, PeerIdInvalid):
        total_unreachable_failures += 1
        probe_failures.append("history_probe_unreachable")
    except Exception:
        probe_failures.append("history_probe_failed")
    total_probes += 1

    try:
        await client.get_chat(int(channel_id))
        channel_reachable = True
        probe_failures.append("chat_reachable_without_admin")
    except (ChannelPrivate, ChannelInvalid, PeerIdInvalid):
        total_unreachable_failures += 1
        probe_failures.append("chat_probe_unreachable")
    except Exception:
        probe_failures.append("chat_probe_failed")
    total_probes += 1

    channel_exists = channel_reachable or (total_unreachable_failures < total_probes)
    reason = member_reason or (probe_failures[-1] if probe_failures else "operational_check_failed")
    return False, channel_exists, reason


def _to_datetime(value) -> datetime | None:
    # Normalize DB-returned datetimes for safe arithmetic with aware UTC now().
    # If the stored value is a naive datetime (no tzinfo), assume UTC and
    # attach timezone.utc so subsequent subtraction with `_utc_now()` (which
    # returns an aware UTC datetime) does not raise TypeError.
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        try:
            normalized = value.replace(tzinfo=timezone.utc)
            try:
                logger.info("[LIFECYCLE] Normalized naive UTC datetime for reconciliation: %s", normalized)
            except Exception:
                pass
            return normalized
        except Exception:
            return value
    return value


def _should_mark_ghosted(phantom_since: datetime | None, reconcile_failures: int, bot_still_not_admin: bool, channel_non_operational: bool) -> bool:
    if not phantom_since:
        return False
    phantom_age = _utc_now() - phantom_since
    return (
        phantom_age >= _GHOST_PHANTOM_MIN_AGE
        and int(reconcile_failures) >= _GHOST_FAILURE_MIN
        and bool(bot_still_not_admin)
        and bool(channel_non_operational)
    )


def _should_hard_cleanup_ghost(ghosted_at: datetime | None, reconcile_failures: int, bot_still_not_admin: bool, channel_non_operational: bool) -> bool:
    if not ghosted_at:
        return False
    ghost_age = _utc_now() - ghosted_at
    return (
        ghost_age >= _HARD_CLEANUP_GHOST_MIN_AGE
        and int(reconcile_failures) >= _HARD_CLEANUP_FAILURE_MIN
        and bool(bot_still_not_admin)
        and bool(channel_non_operational)
    )


async def _update_reconcile_failure(channel_id: int, reconcile_failures: int, reason: str) -> None:
    now = _utc_now()
    delay = _next_reconcile_delay_seconds(reconcile_failures)
    await channels_collection.update_one(
        {"channel_id": int(channel_id)},
        {
            "$set": {
                "updated_at": now,
                "lifecycle.last_reconcile": now,
                "lifecycle.reconcile_failures": int(reconcile_failures),
                "lifecycle.next_reconcile_at": now + timedelta(seconds=delay),
                "lifecycle.last_failure_reason": str(reason),
            }
        },
        upsert=False,
    )
    # Semantic reconcile log: schedule for next retry
    try:
        logger.info(
            "[RECONCILE] channel=%s action=retry scheduled_in=%ss failures=%s reason=%s",
            channel_id,
            delay,
            reconcile_failures,
            reason,
        )
    except Exception:
        pass


async def reconcile_channel(client, channel_doc: dict) -> str:
    channel_id = int(channel_doc.get("channel_id"))
    # Refresh the document so we act on current truth instead of a stale queued
    # snapshot from the worker batch.
    fresh_doc = await channels_collection.find_one({"channel_id": channel_id}, {"_id": 0})
    if fresh_doc is not None:
        channel_doc = fresh_doc
    lifecycle = channel_doc.get("lifecycle") or {}
    state = str(lifecycle.get("state") or ACTIVE_STATE).lower()
    if state == ACTIVE_STATE:
        logger.info("[RECONCILE] channel=%s state=%s action=skip reason=current_truth_active", channel_id, state)
        return ACTIVE_STATE

    bot_user_id = await _get_bot_user_id(client)
    is_admin, channel_exists, reason = await _check_channel_operational_truth(client, channel_id, bot_user_id)

    if is_admin:
        await transition_channel_to_active(channel_id, reason="reconcile_admin_restored")
        logger.info("[RECONCILE] channel=%s state=%s action=restore_active", channel_id, state)
        return ACTIVE_STATE

    reconcile_failures = int(lifecycle.get("reconcile_failures", 0)) + 1
    await _update_reconcile_failure(channel_id, reconcile_failures, reason)

    phantom_since = _to_datetime(lifecycle.get("phantom_since"))
    ghosted_at = _to_datetime(lifecycle.get("ghosted_at"))
    bot_still_not_admin = not is_admin
    channel_non_operational = (not channel_exists) or bot_still_not_admin

    if state == PHANTOM_STATE and _should_mark_ghosted(
        phantom_since,
        reconcile_failures,
        bot_still_not_admin,
        channel_non_operational,
    ):
        await transition_channel_to_ghosted(channel_id, reason="phantom_reconcile_threshold_reached")
        logger.warning("[RECONCILE] channel=%s state=%s action=ghosted", channel_id, state)
        return GHOSTED_STATE

    if state == GHOSTED_STATE and _should_hard_cleanup_ghost(
        ghosted_at,
        reconcile_failures,
        bot_still_not_admin,
        channel_non_operational,
    ):
        await _hard_cleanup_ghost_channel(channel_id, reason="ghost_unrecoverable")
        logger.warning("[RECONCILE] channel=%s state=%s action=hard_cleanup", channel_id, state)
        return "cleaned"

    logger.info(
        "[RECONCILE] channel=%s state=%s action=retry reason=%s failures=%s exists=%s",
        channel_id,
        state,
        reason,
        reconcile_failures,
        channel_exists,
    )
    return state


async def reconcile_due_lifecycle_channels(client, *, limit: int = _RECONCILE_BATCH_LIMIT) -> dict:
    await _ensure_lifecycle_indexes()

    now = _utc_now()
    cursor = channels_collection.find(
        {
            "lifecycle.state": {"$in": [PHANTOM_STATE, GHOSTED_STATE]},
            "$or": [
                {"lifecycle.next_reconcile_at": {"$lte": now}},
                {"lifecycle.next_reconcile_at": {"$exists": False}},
                {"lifecycle.next_reconcile_at": None},
            ],
        },
        {"_id": 0},
    ).sort("lifecycle.next_reconcile_at", 1).limit(max(1, int(limit)))

    docs = await cursor.to_list(length=max(1, int(limit)))
    if not docs:
        return {"processed": 0, "healed": 0, "ghosted": 0, "cleaned": 0}

    stats = {"processed": 0, "healed": 0, "ghosted": 0, "cleaned": 0}
    for doc in docs:
        try:
            result_state = await reconcile_channel(client, doc)
            stats["processed"] += 1
            if result_state == ACTIVE_STATE:
                stats["healed"] += 1
            elif result_state == GHOSTED_STATE:
                stats["ghosted"] += 1
            elif result_state == "cleaned":
                stats["cleaned"] += 1
        except Exception:
            logger.warning("[RECONCILE] channel=%s action=process result=failed", doc.get("channel_id"), exc_info=True)

    if stats["processed"] > 0:
        logger.info(
            "[RECONCILE] action=batch processed=%s healed=%s ghosted=%s cleaned=%s",
            stats["processed"],
            stats["healed"],
            stats["ghosted"],
            stats["cleaned"],
        )
    return stats


async def _startup_reconcile_phantom_channels(client, *, limit: int = 100) -> dict:
    await _ensure_lifecycle_indexes()

    docs = await channels_collection.find(
        {"lifecycle.state": PHANTOM_STATE},
        {"_id": 0},
    ).sort("lifecycle.phantom_since", 1).limit(max(1, int(limit))).to_list(length=max(1, int(limit)))

    if not docs:
        return {"processed": 0, "healed": 0, "ghosted": 0, "cleaned": 0}

    stats = {"processed": 0, "healed": 0, "ghosted": 0, "cleaned": 0}
    for doc in docs:
        channel_id = int(doc.get("channel_id"))
        lifecycle = doc.get("lifecycle") or {}
        if _is_phantom_confirmed(lifecycle):
            logger.info("[RECONCILE] channel=%s action=startup_skip reason=phantom_confirmed", channel_id)
            continue
        try:
            result_state = await reconcile_channel(client, doc)
            stats["processed"] += 1
            if result_state == ACTIVE_STATE:
                stats["healed"] += 1
            elif result_state == GHOSTED_STATE:
                stats["ghosted"] += 1
            elif result_state == "cleaned":
                stats["cleaned"] += 1
            else:
                aggressive_failures, aggressive_confirmed = await _record_immediate_phantom_failure(channel_id)
                logger.info(
                    "[RECONCILE] channel=%s action=startup_immediate_retry failures=%s confirmed=%s",
                    channel_id,
                    aggressive_failures,
                    aggressive_confirmed,
                )
        except Exception:
            try:
                aggressive_failures, aggressive_confirmed = await _record_immediate_phantom_failure(channel_id)
                logger.info(
                    "[RECONCILE] channel=%s action=startup_immediate_retry failures=%s confirmed=%s",
                    channel_id,
                    aggressive_failures,
                    aggressive_confirmed,
                )
            except Exception:
                logger.warning("[RECONCILE] channel=%s action=startup_failure_record result=failed", channel_id, exc_info=True)
            logger.warning("[RECONCILE] channel=%s action=startup_process result=failed", channel_id, exc_info=True)

    return stats


async def run_startup_reconcile_once(client) -> dict | None:
    global _STARTUP_RECONCILE_DONE
    if _STARTUP_RECONCILE_DONE:
        return None

    async with _STARTUP_RECONCILE_LOCK:
        if _STARTUP_RECONCILE_DONE:
            return None
        stats = await _startup_reconcile_phantom_channels(client)
        _STARTUP_RECONCILE_DONE = True
        logger.info(
            "[RECONCILE] action=startup_phantom_reconcile processed=%s healed=%s ghosted=%s cleaned=%s",
            stats["processed"],
            stats["healed"],
            stats["ghosted"],
            stats["cleaned"],
        )
        return stats


async def _reconcile_worker_loop(client) -> None:
    logger.info("[RECONCILE] worker=start")
    while True:
        try:
            await reconcile_due_lifecycle_channels(client)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("[RECONCILE] worker_tick result=failed", exc_info=True)

        await asyncio.sleep(_RECONCILE_WORKER_SLEEP_SECONDS)


async def ensure_reconcile_worker(client) -> None:
    global _RECONCILE_TASK
    worker_started = False
    async with _RECONCILE_TASK_LOCK:
        if _RECONCILE_TASK and not _RECONCILE_TASK.done():
            worker_started = False
        else:
            _RECONCILE_TASK = asyncio.create_task(_reconcile_worker_loop(client))
            worker_started = True
    if worker_started:
        logger.info("[RECONCILE] worker=started")
    try:
        await run_startup_reconcile_once(client)
    except Exception:
        logger.warning("[RECONCILE] action=startup_phantom_reconcile result=failed", exc_info=True)


async def reconcile_active_user_channels(client, user_id: int) -> list[int]:
    await ensure_reconcile_worker(client)

    user_doc = await active_users_collection.find_one(
        {"user_id": int(user_id)},
        {"_id": 0, "channels.channel_id": 1},
    )
    channel_ids: list[int] = []
    for entry in (user_doc or {}).get("channels") or []:
        try:
            channel_ids.append(int(entry.get("channel_id")))
        except (TypeError, ValueError):
            continue

    if not channel_ids:
        try:
            from armada.database.active_users import remove_user_if_no_channels

            await remove_user_if_no_channels(int(user_id))
        except Exception:
            logger.warning("[RECONCILE] owner=%s action=active_cleanup result=failed", user_id, exc_info=True)
        return []

    now = _utc_now()
    docs = await channels_collection.find(
        {
            "channel_id": {"$in": channel_ids},
            "lifecycle.state": {"$in": [PHANTOM_STATE, GHOSTED_STATE]},
            "$or": [
                {"lifecycle.next_reconcile_at": {"$lte": now}},
                {"lifecycle.next_reconcile_at": {"$exists": False}},
                {"lifecycle.next_reconcile_at": None},
            ],
        },
        {"_id": 0},
    ).limit(_RECONCILE_BATCH_LIMIT).to_list(length=_RECONCILE_BATCH_LIMIT)

    processed: list[int] = []
    for doc in docs:
        channel_id = int(doc.get("channel_id"))
        try:
            await reconcile_channel(client, doc)
            processed.append(channel_id)
        except Exception:
            logger.warning("[RECONCILE] owner=%s channel=%s action=owner_targeted result=failed", user_id, channel_id, exc_info=True)

    return processed
