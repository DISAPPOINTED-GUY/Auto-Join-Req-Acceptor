import asyncio

from armada.__init__ import active_users_collection, channels_collection, logger
from armada.database.active_users import remove_channel
from armada.database.system import decrement_total_channels, decrement_total_groups
from armada.utils.message_safe import safe_send_message


_BOT_USER_ID: int | None = None
_BOT_USER_ID_LOCK = asyncio.Lock()
_MARKDOWN_SPECIAL_CHARS = ("\\", "_", "*", "[", "]", "(", ")", "~", "`", ">", "#", "+", "-", "=", "|", "{", "}", ".", "!")
_OWNER_REMOVAL_MESSAGE = (
	"**⚠️ Dear {owner_name}, bot was removed/demoted from **{channel_name}**.\n"
	"**The bot can no longer approve join requests for this channel unless it's re-added as an admin.**\n"
)



def _escape_md(text: str) -> str:
	escaped = str(text or "")
	for char in _MARKDOWN_SPECIAL_CHARS:
		escaped = escaped.replace(char, f"\\{char}")
	return escaped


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


async def is_bot_admin_in_channel(client, channel_id: int) -> bool:
	bot_user_id = await _get_bot_user_id(client)
	if not bot_user_id:
		return False

	try:
		member = await client.get_chat_member(int(channel_id), int(bot_user_id))
		status = str(getattr(member, "status", "") or "").lower()
		return status in {"administrator", "creator", "owner"}
	except Exception:
		return False


async def cleanup_channel_membership(
	client,
	channel_id: int,
	owner_id: int | None = None,
	channel_doc: dict | None = None,
	chat=None,
	notify_owner: bool = True,
	notify_owner_first: bool = False,
	notification_reason: str | None = None,
) -> dict:
	channel_id = int(channel_id)
	if channel_doc is None:
		channel_doc = await channels_collection.find_one(
			{"channel_id": channel_id},
			{"_id": 0},
		)

	owner_entries = await _owner_entries_for_channel(channel_id)
	if owner_id is not None and int(owner_id) not in {oid for oid, _ in owner_entries}:
		owner_entries.insert(0, (int(owner_id), {}))

	channel_owner_from_doc = (channel_doc or {}).get("owner_id")
	if channel_owner_from_doc is not None:
		try:
			doc_owner_id = int(channel_owner_from_doc)
		except (TypeError, ValueError):
			doc_owner_id = None
		if doc_owner_id is not None and doc_owner_id not in {oid for oid, _ in owner_entries}:
			owner_entries.insert(0, (doc_owner_id, {}))

	channel_entry = owner_entries[0][1] if owner_entries else {}
	channel_name = _channel_display_name(chat, channel_doc, channel_entry)
	reason_text = _escape_md(str(notification_reason or "Bot is no longer admin in this chat."))
	channel_name_md = _escape_md(channel_name)
	channel_id_md = _escape_md(str(channel_id))
	primary_owner_id = owner_entries[0][0] if owner_entries else None

	async def _notify_owner(owner_user_id: int) -> None:
		try:
			owner_doc = await active_users_collection.find_one(
				{"user_id": int(owner_user_id)},
				{"_id": 0, "first_name": 1, "username": 1},
			)
			owner_name = str(
				(owner_doc or {}).get("first_name")
				or (owner_doc or {}).get("username")
				or f"User {owner_user_id}"
			).strip()
			await safe_send_message(
				client,
				int(owner_user_id),
				_OWNER_REMOVAL_MESSAGE.format(
					owner_name=_escape_md(owner_name),
					channel_name=channel_name_md,
					channel_id=channel_id_md,
					reason=reason_text,
				),
			)
		except Exception:
			pass

	if notify_owner and notify_owner_first and primary_owner_id is not None:
		await _notify_owner(int(primary_owner_id))

	for owner_user_id, _entry in owner_entries:
		try:
			await remove_channel(int(owner_user_id), channel_id)
		except Exception:
			logger.warning(
				"[RECONCILE] owner=%s channel=%s action=remove_active_state result=failed",
				owner_user_id,
				channel_id,
				exc_info=True,
			)

	deleted_channel_doc = None
	if channel_doc is not None:
		try:
			await channels_collection.delete_one({"channel_id": channel_id})
			deleted_channel_doc = channel_doc
		except Exception:
			logger.warning("[RECONCILE] channel=%s action=delete_channel_doc result=failed", channel_id, exc_info=True)
	else:
		try:
			deleted_channel_doc = await channels_collection.find_one_and_delete(
				{"channel_id": channel_id},
				{"_id": 0},
			)
		except Exception:
			logger.warning("[RECONCILE] channel=%s action=find_delete_channel_doc result=failed", channel_id, exc_info=True)

	if deleted_channel_doc:
		chat_type = str(deleted_channel_doc.get("chat_type") or getattr(chat, "type", "") or "").lower()
		try:
			if chat_type in {"group", "supergroup"}:
				await decrement_total_groups()
			else:
				await decrement_total_channels()
		except Exception:
			logger.warning("[RECONCILE] channel=%s action=decrement_stats result=failed", channel_id, exc_info=True)

	if notify_owner and not notify_owner_first and primary_owner_id is not None:
		await _notify_owner(int(primary_owner_id))

	return {
		"channel_id": channel_id,
		"owners": [owner_user_id for owner_user_id, _entry in owner_entries],
		"deleted_channel_doc": bool(deleted_channel_doc),
	}


async def reconcile_active_user_channels(client, user_id: int) -> list[int]:
	doc = await active_users_collection.find_one(
		{"user_id": int(user_id)},
		{"_id": 0, "channels": 1},
	)
	channels = (doc or {}).get("channels") or []
	removed_channel_ids: list[int] = []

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
			continue

		try:
			await cleanup_channel_membership(
				client,
				channel_id_int,
				owner_id=int(user_id),
				channel_doc=None,
				chat=None,
				notify_owner=True,
				notify_owner_first=False,
				notification_reason="Bot no longer has admin access in this chat.",
			)
			removed_channel_ids.append(channel_id_int)
		except Exception:
			logger.warning(
				"[RECONCILE] owner=%s channel=%s action=cleanup_stale result=failed",
				user_id,
				channel_id_int,
				exc_info=True,
			)

	return removed_channel_ids
