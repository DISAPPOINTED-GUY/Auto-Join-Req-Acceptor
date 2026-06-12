import random
import secrets
import time
from datetime import datetime, timezone
from math import ceil

from pyrogram.errors import MessageNotModified
from pyrogram.types import ReplyKeyboardRemove

from armada.__init__ import InlineKeyboardButton, InlineKeyboardMarkup, bot, channels_collection, filters, logger
from armada.database.active_users import add_channel, increment_accept, set_status
from armada.database.channels import ensure_channel_record, get_channel, get_operational_invite_link, increment_channel_accept_count
from armada.database.pending_paused import get_pending_users, remove_pending_user
from armada.database.user_channels import get_user_channels
from armada.database.system import get_stats
from armada.utils.access_gate import enforce_access
from armada.utils.auth import is_emperor
from armada.utils.channel_reconcile import ACTIVE_STATE, GHOSTED_STATE, PHANTOM_STATE, reconcile_channel, reconcile_due_lifecycle_channels, restore_operational_truth
from armada.utils.channel_utils import can_control_channel
from armada.utils.channel_logger import check_and_log_milestone
from armada.database.system import increment_total_accepted
from armada.utils.ui_transition import pulse_ui


_PAGE_SIZE = 5
_VALID_STATES = {ACTIVE_STATE, PHANTOM_STATE, GHOSTED_STATE}
_STATUS_ORDER = {ACTIVE_STATE: 0, "paused": 1, PHANTOM_STATE: 2, GHOSTED_STATE: 3}
_SYNC_PICKER_CONTEXT: dict[int, tuple[int, float]] = {}
_SYNC_PICKER_TTL = 600.0


class _SyncPromptReplyMarkup:
	def __init__(self, request_id: int):
		self.request_id = int(request_id)

	async def write(self, client):
		from pyrogram import raw

		request_peer = raw.types.KeyboardButtonRequestPeer(
			text="⌈ 📢 sᴇʟᴇᴄᴛ ᴄʜᴀɴɴᴇʟ ⌋",
			button_id=self.request_id,
			peer_type=raw.types.RequestPeerTypeBroadcast(
				user_admin_rights=raw.types.ChatAdminRights(invite_users=True),
			),
		)
		return raw.types.ReplyKeyboardMarkup(
			rows=[raw.types.KeyboardButtonRow(buttons=[request_peer])],
			resize=True,
			single_use=True,
		)


def _normalize_state(raw) -> str:
	state = str(raw or ACTIVE_STATE).lower()
	return state if state in _VALID_STATES else ACTIVE_STATE


def _as_int(value, default: int = 0) -> int:
	try:
		return int(value)
	except (TypeError, ValueError):
		return default


def _safe_channel_name(doc: dict) -> str:
	title = str(doc.get("channel_title") or "").strip()
	if title:
		return title

	username = str(doc.get("channel_username") or "").strip()
	if username:
		return f"@{username}" if not username.startswith("@") else username

	link = str(doc.get("link") or "").strip()
	if link:
		clean = link.split("?", 1)[0].split("#", 1)[0].rstrip("/")
		if "/" in clean:
			last = clean.rsplit("/", 1)[-1].strip()
			if last:
				return last
	return "Channel"


def _format_relative_time(value) -> str:
	if not isinstance(value, datetime):
		return "Unknown"
	if value.tzinfo is None:
		value = value.replace(tzinfo=timezone.utc)
	now = datetime.now(timezone.utc)
	diff = now - value.astimezone(timezone.utc)
	seconds = max(0, int(diff.total_seconds()))
	if seconds < 60:
		return "just now"
	minutes = seconds // 60
	if minutes < 60:
		return f"{minutes}m ago"
	hours = minutes // 60
	if hours < 24:
		return f"{hours}h ago"
	days = hours // 24
	return f"{days}d ago"


def _build_main_keyboard() -> InlineKeyboardMarkup:
	return InlineKeyboardMarkup(
		[
			[InlineKeyboardButton("⌈ ᴀᴄᴛɪᴠᴇ ⌋", callback_data="dash:panel:active:1")],
			[InlineKeyboardButton("⌈ ʀᴇᴄᴏᴠᴇʀɪɴɢ / ᴅɪsᴄᴏɴɴᴇᴄᴛᴇᴅ ⌋", callback_data="dash:panel:recovering:1")],
			[InlineKeyboardButton("⌈ sʏɴᴄ ᴄʜᴀɴɴᴇʟ / ᴀᴅᴅ ᴄʜᴀɴɴᴇʟ ⌋", callback_data="dash:sync:add")],
			[InlineKeyboardButton("⌈ ʙᴀᴄᴋ ⌋", callback_data="close")],
		]
	)


def _build_panel_nav_keyboard(panel: str, page: int, total_pages: int, *, include_main: bool = True) -> InlineKeyboardMarkup:
	buttons = []
	nav = []
	if page > 1:
		nav.append(InlineKeyboardButton("⬅️", callback_data=f"dash:panel:{panel}:{page - 1}"))
	if page < total_pages:
		nav.append(InlineKeyboardButton("➡️", callback_data=f"dash:panel:{panel}:{page + 1}"))
	if nav:
		buttons.append(nav)
	if include_main:
		buttons.append([InlineKeyboardButton("⌈ 🔙 ʙᴀᴄᴋ ⌋", callback_data="dash:entry")])
	return InlineKeyboardMarkup(buttons)


def _build_recovering_keyboard(items: list[dict], page: int, total_pages: int) -> InlineKeyboardMarkup:
	return _build_panel_nav_keyboard("recovering", page, total_pages)


def _build_dashboard_entry_keyboard() -> InlineKeyboardMarkup:
	return _build_main_keyboard()


def _build_emperor_dashboard_keyboard() -> InlineKeyboardMarkup:
	return InlineKeyboardMarkup(
		[
			[InlineKeyboardButton("⌈ 🌍 ɢʟᴏʙᴀʟ ᴄʜᴀɴɴᴇʟs ⌋", callback_data="dash:global")],
			[InlineKeyboardButton("⌈ 👤 ᴘᴇʀsᴏɴᴀʟ ᴄʜᴀɴɴᴇʟs ⌋", callback_data="dash:personal:root")],
			[InlineKeyboardButton("⌈ 📊 ʀᴜɴᴛɪᴍᴇ sᴛᴀᴛs ⌋", callback_data="stats:bot_overview")],
			[InlineKeyboardButton("⌈ ⚙️ ᴄʜᴀɴɴᴇʟ ᴛᴏᴏʟs ⌋", callback_data="dash:tools")],
			[InlineKeyboardButton("⌈ ʙᴀᴄᴋ ⌋", callback_data="close")],
		]
	)


def _emperor_dashboard_text() -> str:
	return "⌈ ⚡ ᴅᴀsʜʙᴏᴀʀᴅ ⌋\n\nSelect an operational panel."


def _build_root_keyboard(has_channels: bool, *, emperor: bool = False) -> InlineKeyboardMarkup:
	buttons = []
	if has_channels:
		buttons.append([InlineKeyboardButton("⌈ ᴀᴄᴛɪᴠᴇ ⌋", callback_data="dash:panel:active:1")])
		buttons.append([InlineKeyboardButton("⌈ ʀᴇᴄᴏᴠᴇʀɪɴɢ / ᴅɪsᴄᴏɴɴᴇᴄᴛᴇᴅ ⌋", callback_data="dash:panel:recovering:1")])
	buttons.append([InlineKeyboardButton("⌈ sʏɴᴄ ᴄʜᴀɴɴᴇʟ / ᴀᴅᴅ ᴄʜᴀɴɴᴇʟ ⌋", callback_data="dash:sync:add")])
	buttons.append([InlineKeyboardButton("⌈ ʙᴀᴄᴋ ⌋", callback_data="dash:entry" if emperor else "close")])
	return InlineKeyboardMarkup(buttons)


def _global_channels_text() -> str:
	return "⌈ 🌍 ɢʟᴏʙᴀʟ ᴄʜᴀɴɴᴇʟs ⌋\n\nRanked by accepted requests across every connected channel."


def _build_global_channels_keyboard() -> InlineKeyboardMarkup:
	return InlineKeyboardMarkup(
		[
			[InlineKeyboardButton("⌈ 🟢 ᴀᴄᴛɪᴠᴇ / 🟡 ᴘᴀᴜsᴇᴅ ⌋", callback_data="dash:panel:active:1")],
			[InlineKeyboardButton("⌈ ⚠️ ʀᴇᴄᴏᴠᴇʀɪɴɢ / 🔴 ᴅɪsᴄᴏɴɴᴇᴄᴛᴇᴅ ⌋", callback_data="dash:panel:recovering:1")],
			[InlineKeyboardButton("⌈ ʙᴀᴄᴋ ⌋", callback_data="dash:entry")],
		]
	)


def _build_global_channels_list_keyboard(page: int, total_pages: int) -> InlineKeyboardMarkup:
	buttons = []
	nav = []
	if page > 1:
		nav.append(InlineKeyboardButton("⬅️", callback_data=f"dash:global:{page - 1}"))
	if page < total_pages:
		nav.append(InlineKeyboardButton("➡️", callback_data=f"dash:global:{page + 1}"))
	if nav:
		buttons.append(nav)
	buttons.append([InlineKeyboardButton("⌈ 🔙 ʙᴀᴄᴋ ⌋", callback_data="dash:entry")])
	return InlineKeyboardMarkup(buttons)


def _system_tools_text() -> str:
	return "⌈ ⚙️ ᴄʜᴀɴɴᴇʟ ᴛᴏᴏʟs ⌋\n\nChoose an operational tool."


def _build_system_tools_keyboard() -> InlineKeyboardMarkup:
	return InlineKeyboardMarkup(
		[
			[InlineKeyboardButton("⌈ 🔄 sʏɴᴄ / ➕ ᴀᴅᴅ ᴄʜᴀɴɴᴇʟ ⌋", callback_data="dash:sync:add")],
			[InlineKeyboardButton("⌈ ʙᴀᴄᴋ ⌋", callback_data="dash:entry")],
		]
	)


def _build_personal_nav_keyboard(page: int, total_pages: int) -> InlineKeyboardMarkup:
	buttons = []
	nav = []
	if page > 1:
		nav.append(InlineKeyboardButton("⬅️", callback_data=f"dash:personal:{page - 1}"))
	if page < total_pages:
		nav.append(InlineKeyboardButton("➡️", callback_data=f"dash:personal:{page + 1}"))
	if nav:
		buttons.append(nav)
	buttons.append([InlineKeyboardButton("⌈ 🔙 ʙᴀᴄᴋ ⌋", callback_data="dash:entry")])
	return InlineKeyboardMarkup(buttons)


def _personal_state_weight(state: str) -> int:
	return _STATUS_ORDER.get(str(state or ACTIVE_STATE).lower(), 99)


def _status_icon(state: str) -> str:
	state = str(state or ACTIVE_STATE).lower()
	if state == ACTIVE_STATE:
		return "🟢"
	if state == "paused":
		return "🟡"
	if state == PHANTOM_STATE:
		return "🟣"
	if state == GHOSTED_STATE:
		return "💀"
	return "⚪"


def _personal_status_text(state: str, pending_count: int) -> list[str]:
	state = str(state or ACTIVE_STATE).lower()
	if state == ACTIVE_STATE:
		return []
	if state == "paused":
		return ["Join requests are temporarily paused while keeping the pending queue preserved."]
	if state == PHANTOM_STATE:
		return ["Channels that may work again after syncing."]
	if state == GHOSTED_STATE:
		return ["Channels where the bot can no longer access the channel."]
	return []


def _personal_heading(state: str) -> str:
	state = str(state or ACTIVE_STATE).lower()
	if state == ACTIVE_STATE:
		return "ACTIVE"
	if state == "paused":
		return "PAUSED"
	if state == PHANTOM_STATE:
		return "RECOVERING"
	if state == GHOSTED_STATE:
		return "GHOSTED"
	return "ACTIVE"


def _root_dashboard_text(has_channels: bool) -> str:
	if not has_channels:
		return (
			"⌈ ⚡ ɴᴏ ᴄʜᴀɴɴᴇʟs ᴅᴇᴛᴇᴄᴛᴇᴅ ⌋\n\n"
			"Add the bot to a channel first.\n\n"
			"Then use ⌈ 🔄 sʏɴᴄ / ➕ ᴀᴅᴅ ᴄʜᴀɴɴᴇʟ ⌋ to register it."
		)
	return "⌈ ⚡ ᴅᴀsʜʙᴏᴀʀᴅ ⌋\n\nManage channels, recovery, and join-request runtime from here."


def _channel_status_menu_text() -> str:
	return (
		"⌈ ⚡ ᴄʜᴀɴɴᴇʟ sᴛᴀᴛᴜs ⌋\n\n"
		"⌈ 🟢 ᴀᴄᴛɪᴠᴇ ⌋\n"
		"Join-request runtime is stable.\n\n"
		"⌈ 🟡 ᴘᴀᴜsᴇᴅ ⌋\n"
		"Channel runtime is paused; the pending queue is preserved."
	)


def _channel_recovery_menu_text() -> str:
	return (
		"⌈ ⚡ ᴄʜᴀɴɴᴇʟ ʀᴇᴄᴏᴠᴇʀʏ ⌋\n\n"
		"⌈ ⚠️ ʀᴇᴄᴏᴠᴇʀɪɴɢ ⌋\n"
		"Channels that may return to service after sync.\n\n"
		"⌈ 🔴 ᴅᴇᴀᴅ ⌋\n"
		"Channels where the bot no longer has access."
	)


def _build_channel_status_menu_keyboard() -> InlineKeyboardMarkup:
	return InlineKeyboardMarkup(
		[
			[InlineKeyboardButton("⌈ 🟢 ᴀᴄᴛɪᴠᴇ ⌋", callback_data="dash:cat:active:1")],
			[InlineKeyboardButton("⌈ 🟡 ᴘᴀᴜsᴇᴅ ⌋", callback_data="dash:cat:paused:1")],
			[InlineKeyboardButton("⌈ 🔙 ʙᴀᴄᴋ ⌋", callback_data="dash:entry")],
		]
	)


def _build_channel_recovery_menu_keyboard() -> InlineKeyboardMarkup:
	return InlineKeyboardMarkup(
		[
			[InlineKeyboardButton("⌈ ⚠️ ʀᴇᴄᴏᴠᴇʀɪɴɢ ⌋", callback_data="dash:cat:phantom:1")],
			[InlineKeyboardButton("⌈ 🔴 ᴅᴇᴀᴅ ⌋", callback_data="dash:cat:ghosted:1")],
			[InlineKeyboardButton("⌈ 🔙 ʙᴀᴄᴋ ⌋", callback_data="dash:entry")],
		]
	)


def _build_sync_prompt_keyboard(request_id: int):
	try:
		return _SyncPromptReplyMarkup(int(request_id))
	except Exception:
		return None


def _register_sync_picker(user_id: int) -> int:
	request_id = secrets.randbelow(2_147_483_647) + 1
	_SYNC_PICKER_CONTEXT[int(user_id)] = (request_id, time.time() + _SYNC_PICKER_TTL)
	return request_id


def _consume_sync_picker(user_id: int, request_id: int) -> bool:
	record = _SYNC_PICKER_CONTEXT.get(int(user_id))
	if not record:
		return False
	active_request_id, expires_at = record
	if expires_at < time.time():
		_SYNC_PICKER_CONTEXT.pop(int(user_id), None)
		return False
	if int(active_request_id) != int(request_id):
		return False
	_SYNC_PICKER_CONTEXT.pop(int(user_id), None)
	return True


def _clear_sync_picker(user_id: int) -> None:
	_SYNC_PICKER_CONTEXT.pop(int(user_id), None)


async def _build_personal_channels(user_id: int) -> list[dict]:
	raw_channels = await get_user_channels(int(user_id))
	if not raw_channels:
		return []
	channel_ids: list[int] = []
	for item in raw_channels:
		try:
			channel_ids.append(int(item.get("channel_id")))
		except Exception:
			continue

	doc_map: dict[int, dict] = {}
	if channel_ids:
		docs = await channels_collection.find(
			{"channel_id": {"$in": channel_ids}},
			{"_id": 0},
		).to_list(length=len(channel_ids))
		doc_map = {int(doc.get("channel_id")): doc for doc in (docs or []) if doc.get("channel_id") is not None}

	items: list[dict] = []
	for raw in raw_channels:
		try:
			channel_id = int(raw.get("channel_id"))
		except Exception:
			continue
		doc = doc_map.get(channel_id) or {}
		merged = dict(doc)
		merged.update(raw)
		lifecycle = (doc.get("lifecycle") or {})
		status = str(raw.get("status") or lifecycle.get("state") or ACTIVE_STATE).lower()
		if status not in _VALID_STATES and status != "paused":
			status = ACTIVE_STATE
		name = _safe_channel_name(merged)
		accepted_count = _as_int(raw.get("accepted_count") or doc.get("accepted_count"))
		last_active = raw.get("last_accept_time") or ((lifecycle.get("last_successful_access") or lifecycle.get("last_reconcile")))
		pending_count = len(await get_pending_users(channel_id))
		invite_url = await get_operational_invite_link(channel_id)
		items.append(
			{
				"channel_id": channel_id,
				"name": name,
				"status": status,
				"accepted_count": accepted_count,
				"last_active": last_active,
				"pending_count": pending_count,
				"invite_url": invite_url,
			}
		)

	items.sort(key=lambda item: (_personal_state_weight(item.get("status")), -_as_int(item.get("accepted_count"))))
	return items


def _render_personal_dashboard_text(items: list[dict], page: int, total_pages: int, *, emperor: bool = False) -> str:
	if not items:
		return (
			"⚡ **No operational channels detected.**\n\n"
			"If you've already added the bot, synchronization may still be in progress."
			if emperor
			else "⚡ **No operational channels detected.**\n\nIf you've already added the bot, synchronization may still be in progress."
		)

	lines = [f"⚡ **PERSONAL DASHBOARD • Page {page}/{total_pages}**", ""]
	for item in items:
		status = str(item.get("status") or ACTIVE_STATE).lower()
		icon = _status_icon(status)
		name = str(item.get("name") or "Channel").strip() or "Channel"
		pending_count = _as_int(item.get("pending_count"))
		invite_url = str(item.get("invite_url") or "").strip()
		if invite_url:
			lines.append(f"{icon} {name}")
		else:
			lines.append(f"{icon} {name}")
		if status == ACTIVE_STATE:
			lines.append(f"⚡ Accepted: {_as_int(item.get('accepted_count')):,}")
			lines.append(f"🕒 Last Active: {_format_relative_time(item.get('last_active'))}")
		elif status == "paused":
			lines.extend(_personal_status_text(status, pending_count))
		elif status == PHANTOM_STATE:
			lines.extend(_personal_status_text(status, pending_count))
			lines.append(f"🕒 Last Operational: {_format_relative_time(item.get('last_active'))}")
		elif status == GHOSTED_STATE:
			lines.extend(_personal_status_text(status, pending_count))
			lines.append(f"🕒 Last Operational: {_format_relative_time(item.get('last_active'))}")
		lines.append("")
	return "\n".join(lines).rstrip()


def _build_personal_item_keyboard(item: dict, page: int) -> InlineKeyboardMarkup:
	channel_id = int(item.get("channel_id"))
	status = str(item.get("status") or ACTIVE_STATE).lower()
	buttons = []
	invite_url = str(item.get("invite_url") or "").strip()
	name_button_text = f"📢 {item.get('name') or 'Channel'}"
	if status in {PHANTOM_STATE, GHOSTED_STATE}:
		buttons.append([InlineKeyboardButton(name_button_text, callback_data=f"dash:psync:{channel_id}:{page}")])
	else:
		buttons.append([InlineKeyboardButton(name_button_text, callback_data=f"dash:manage:{channel_id}:{page}")])
	if invite_url:
		buttons.append([InlineKeyboardButton("⌈ 🔗 ᴏᴘᴇɴ ᴄʜᴀɴɴᴇʟ ⌋", url=invite_url)])
	return InlineKeyboardMarkup(buttons)


def _build_personal_page_keyboard(items: list[dict], page: int, total_pages: int, *, emperor: bool = False, include_sync_all: bool = False) -> InlineKeyboardMarkup:
	buttons = []
	for item in items:
		item_keyboard = _build_personal_item_keyboard(item, page)
		buttons.extend(item_keyboard.inline_keyboard)

	nav = []
	if page > 1:
		nav.append(InlineKeyboardButton("⬅️", callback_data=f"dash:personal:{page - 1}"))
	if page < total_pages:
		nav.append(InlineKeyboardButton("➡️", callback_data=f"dash:personal:{page + 1}"))
	if nav:
		buttons.append(nav)
	if include_sync_all:
		buttons.append([InlineKeyboardButton("⌈ 🔄 sʏɴᴄ ᴄʜᴀɴɴᴇʟs ⌋", callback_data="dash:psyncall:1")])
	buttons.append([InlineKeyboardButton("⌈ 🔙 ʙᴀᴄᴋ ⌋", callback_data="dash:personal:root" if emperor else "close")])
	return InlineKeyboardMarkup(buttons)


def _build_manage_keyboard(channel_id: int, page: int) -> InlineKeyboardMarkup:
	return InlineKeyboardMarkup(
		[
			[InlineKeyboardButton("⌈ ⚡ ᴀᴄᴄᴇᴘᴛ ⌋", callback_data=f"accept:{channel_id}")],
			[InlineKeyboardButton("⌈ 📡 ᴀᴄᴄᴇᴘᴛ ᴀʟʟ ⌋", callback_data=f"acceptall:{channel_id}")],
			[InlineKeyboardButton("⌈ ⏸ ᴘᴀᴜsᴇ ⌋", callback_data=f"pause:{channel_id}")],
			[InlineKeyboardButton("⌈ ▶ ʀᴇsᴜᴍᴇ ⌋", callback_data=f"resume:{channel_id}")],
			[InlineKeyboardButton("⌈ 🔙 ʙᴀᴄᴋ ⌋", callback_data=f"dash:personal:{page}")],
		]
	)


async def _show_personal_dashboard_message(client, message, user_id: int, page: int = 1, *, emperor: bool = False):
	items = await _build_personal_channels(user_id)
	if not items:
		text = _render_personal_dashboard_text([], page, 1, emperor=emperor)
		await message.reply(text, reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⌈ 🔄 sʏɴᴄ / ➕ ᴀᴅᴅ ᴄʜᴀɴɴᴇʟ ⌋", callback_data="dash:sync:add")], [InlineKeyboardButton("⌈ ʙᴀᴄᴋ ⌋", callback_data="dash:entry" if emperor else "close")], [InlineKeyboardButton("⌈ ᴄʟᴏsᴇ ⌋", callback_data="close")]]))
		return
	page_items, page_num, total_pages = _paginate(items, page)
	text = _render_personal_dashboard_text(page_items, page_num, total_pages, emperor=emperor)
	keyboard = _build_personal_page_keyboard(page_items, page_num, total_pages, emperor=emperor, include_sync_all=False)
	await message.reply(text, reply_markup=keyboard)


async def _show_personal_dashboard_edit(callback_query, user_id: int, page: int = 1, *, emperor: bool = False):
	items = await _build_personal_channels(user_id)
	if not items:
		text = _render_personal_dashboard_text([], page, 1, emperor=emperor)
		keyboard = InlineKeyboardMarkup(
			[
				[InlineKeyboardButton("⌈ 🔄 sʏɴᴄ / ➕ ᴀᴅᴅ ᴄʜᴀɴɴᴇʟ ⌋", callback_data="dash:sync:add")],
				[InlineKeyboardButton("⌈ ʙᴀᴄᴋ ⌋", callback_data="dash:entry" if emperor else "close")],
				[InlineKeyboardButton("⌈ ᴄʟᴏsᴇ ⌋", callback_data="close")],
			]
		)
		await _safe_edit(callback_query, text, reply_markup=keyboard)
		await callback_query.answer()
		return
	page_items, page_num, total_pages = _paginate(items, page)
	text = _render_personal_dashboard_text(page_items, page_num, total_pages, emperor=emperor)
	keyboard = _build_personal_page_keyboard(page_items, page_num, total_pages, emperor=emperor)
	await _safe_edit(callback_query, text, reply_markup=keyboard)
	await callback_query.answer()


async def _sync_personal_channel(client, channel_id: int, user_id: int, page: int) -> tuple[bool, str]:
	channel_doc = await channels_collection.find_one({"channel_id": int(channel_id)}, {"_id": 0})
	if not channel_doc:
		return False, "⚠️ Operational channel not found."
	allowed, reason = await can_control_channel(int(user_id), int(channel_id))
	if not allowed:
		return False, reason

	current_state = _normalize_state(((channel_doc or {}).get("lifecycle") or {}).get("state"))
	current_status = ""
	for channel in await get_user_channels(int(user_id)):
		if int(channel.get("channel_id", 0)) == int(channel_id):
			current_status = str(channel.get("status") or ACTIVE_STATE).lower()
			break

	pending_users = await get_pending_users(channel_id)
	if current_status == "paused" and pending_users:
		pending_user_id = random.choice(list(pending_users))
		try:
			await client.approve_chat_join_request(int(channel_id), int(pending_user_id))
			await remove_pending_user(int(channel_id), int(pending_user_id))
			await increment_accept(int(user_id), int(channel_id))
			channel_total = await increment_channel_accept_count(int(channel_id))
			await increment_total_accepted()
			await check_and_log_milestone(client, int(user_id), int(channel_id), accepted_count=channel_total)
			await set_status(int(user_id), int(channel_id), ACTIVE_STATE)
			if current_state in {PHANTOM_STATE, GHOSTED_STATE}:
				await restore_operational_truth(int(channel_id), reason="dashboard_sync_proof")
			return True, "⚡ Synchronization restored successfully."
		except Exception:
			logger.warning("[DASHBOARD] channel=%s action=sync_pending result=failed", channel_id, exc_info=True)
			return False, "⚠️ Waiting for a new join request to verify operational access."

	if current_state in {PHANTOM_STATE, GHOSTED_STATE}:
		try:
			result_state = await reconcile_channel(client, channel_doc)
			if result_state == ACTIVE_STATE:
				await set_status(int(user_id), int(channel_id), ACTIVE_STATE)
				return True, "⚡ Synchronization restored successfully."
		except Exception:
			logger.warning("[DASHBOARD] channel=%s action=sync_reconcile result=failed", channel_id, exc_info=True)
		return False, "⚠️ Waiting for a new join request to verify operational access."

	# Existing operational retry / reconciliation probe for non-paused active channels.
	try:
		result_state = await reconcile_channel(client, channel_doc)
		if result_state == ACTIVE_STATE:
			return True, "⚡ Synchronization restored successfully."
	except Exception:
		logger.warning("[DASHBOARD] channel=%s action=sync_probe result=failed", channel_id, exc_info=True)
	return False, "⚠️ Waiting for a new join request to verify operational access."


async def _sync_personal_channels(client, user_id: int) -> int:
	items = await _build_personal_channels(user_id)
	if not items:
		await reconcile_due_lifecycle_channels(client, limit=25)
		return 0

	processed = 0
	for item in items:
		status = str(item.get("status") or ACTIVE_STATE).lower()
		if status not in {PHANTOM_STATE, GHOSTED_STATE}:
			continue
		channel_doc = await channels_collection.find_one({"channel_id": int(item.get("channel_id"))}, {"_id": 0})
		if not channel_doc:
			continue
		try:
			result_state = await reconcile_channel(client, channel_doc)
			if result_state == ACTIVE_STATE:
				processed += 1
		except Exception:
			logger.warning("[DASHBOARD] channel=%s action=sync_all_probe result=failed", item.get("channel_id"), exc_info=True)
	return processed


async def _collect_dashboard_counts() -> tuple[dict, int]:
	pipeline = [
		{"$group": {"_id": {"$ifNull": ["$lifecycle.state", ACTIVE_STATE]}, "count": {"$sum": 1}}},
	]
	rows = await channels_collection.aggregate(pipeline).to_list(length=None)
	counts = {"active": 0, "recovering": 0, "ghosted": 0}
	for row in rows or []:
		state = _normalize_state(row.get("_id"))
		count = _as_int(row.get("count"))
		if state == ACTIVE_STATE:
			counts["active"] += count
		elif state == PHANTOM_STATE:
			counts["recovering"] += count
		elif state == GHOSTED_STATE:
			counts["ghosted"] += count

	system_stats = await get_stats()
	total_accepted = _as_int(system_stats.get("total_accepted"))
	return counts, total_accepted


async def _fetch_state_channels(state: str) -> list[dict]:
	db_state = PHANTOM_STATE if state == "recovering" else state
	if db_state not in _VALID_STATES:
		return []
	if db_state == ACTIVE_STATE:
		query = {
			"$or": [
				{"lifecycle.state": ACTIVE_STATE},
				{"lifecycle.state": {"$exists": False}},
				{"lifecycle": {"$exists": False}},
			]
		}
	else:
		query = {"lifecycle.state": db_state}
	docs = await channels_collection.find(
		query,
		{
			"_id": 0,
			"channel_id": 1,
			"channel_title": 1,
			"channel_username": 1,
			"link": 1,
			"accepted_count": 1,
			"lifecycle": 1,
		},
	).to_list(length=None)
	return docs or []


async def _fetch_global_channels() -> list[dict]:
	docs = await channels_collection.find(
		{},
		{
			"_id": 0,
			"channel_id": 1,
			"channel_title": 1,
			"channel_username": 1,
			"link": 1,
			"accepted_count": 1,
			"lifecycle": 1,
		},
	).to_list(length=None)
	rows = docs or []
	rows.sort(key=lambda item: (-_as_int((item or {}).get("accepted_count")), str(_safe_channel_name(item)).lower()))
	return rows


def _paginate(items: list, page: int, per_page: int = _PAGE_SIZE) -> tuple[list, int, int]:
	total = len(items)
	total_pages = ceil(total / per_page) if total else 1
	page = max(1, min(int(page), total_pages))
	start = (page - 1) * per_page
	end = start + per_page
	return items[start:end], page, total_pages


def _render_dashboard_text(counts: dict, total_accepted: int) -> str:
	return (
		"⚡ **ARMADA DASHBOARD**\n\n"
		f"🟢 Active Channels: {_as_int(counts.get('active')):,}\n"
		f"🟣 Recovering Channels: {_as_int(counts.get('recovering')):,}\n"
		f"💀 Ghosted Channels: {_as_int(counts.get('ghosted')):,}\n\n"
		f"🧿 Total Accepted Requests: {int(total_accepted):,}"
	)


def _render_active_text(items: list[dict], page: int, total_pages: int) -> str:
	lines = [f"🟢 **ACTIVE CHANNELS • Page {page}/{total_pages}**", ""]
	if not items:
		lines.append("No active channels found.")
		return "\n".join(lines)
	for item in items:
		lines.extend(
			[
				_safe_channel_name(item),
				f"Accepted: {_as_int(item.get('accepted_count')):,}",
				"",
			]
		)
	return "\n".join(lines).rstrip()


def _render_recovering_text(items: list[dict], page: int, total_pages: int) -> str:
	lines = [f"🟣 **RECOVERING CHANNELS • Page {page}/{total_pages}**", ""]
	if not items:
		lines.append("No recovering channels found.")
		return "\n".join(lines)
	for idx, item in enumerate(items, start=1):
		last_success = ((item or {}).get("lifecycle") or {}).get("last_successful_access")
		lines.extend(
			[
				f"{idx}. {_safe_channel_name(item)}",
				f"Accepted: {_as_int(item.get('accepted_count')):,}",
				f"Last Active: {_format_relative_time(last_success)}",
				"",
			]
		)
	return "\n".join(lines).rstrip()


def _render_ghosted_text(items: list[dict], page: int, total_pages: int) -> str:
	lines = [f"💀 **GHOSTED CHANNELS • Page {page}/{total_pages}**", ""]
	if not items:
		lines.append("No ghosted channels found.")
		return "\n".join(lines)
	for item in items:
		lines.extend(
			[
				_safe_channel_name(item),
				f"Accepted: {_as_int(item.get('accepted_count')):,}",
				"",
			]
		)
	return "\n".join(lines).rstrip()


def _render_global_channels_text(items: list[dict], page: int, total_pages: int) -> str:
	lines = [f"⌈ 🌍 ɢʟᴏʙᴀʟ ᴄʜᴀɴɴᴇʟs ⌋ • Page {page}/{total_pages}", ""]
	if not items:
		lines.append("No channels found.")
		return "\n".join(lines)

	for index, item in enumerate(items, start=((page - 1) * _PAGE_SIZE) + 1):
		state = _display_state_label(_normalize_state(((item or {}).get("lifecycle") or {}).get("state")))
		lines.extend(
			[
				f"{index}. {_safe_channel_name(item)}",
				f"State: {state}",
				f"Accepted: {_as_int(item.get('accepted_count')):,}",
				"",
			]
		)
	return "\n".join(lines).rstrip()


async def _show_dashboard(message) -> None:
	counts, total_accepted = await _collect_dashboard_counts()
	await message.reply(_render_dashboard_text(counts, total_accepted), reply_markup=_build_main_keyboard())


async def _safe_edit(callback_query, text: str, reply_markup=None):
	try:
		await callback_query.message.edit_text(text, reply_markup=reply_markup)
	except MessageNotModified:
		pass


async def _show_panel(callback_query, panel: str, page: int) -> None:
	panel_key = str(panel or "").lower()
	if panel_key not in {"active", "recovering", "ghosted"}:
		await callback_query.answer()
		return

	rows = await _fetch_state_channels(panel_key)
	rows = sorted(rows, key=lambda item: _as_int((item or {}).get("accepted_count")), reverse=True)
	page_items, page_num, total_pages = _paginate(rows, page)

	if panel_key == "active":
		text = _render_active_text(page_items, page_num, total_pages)
		keyboard = _build_panel_nav_keyboard("active", page_num, total_pages)
	elif panel_key == "recovering":
		text = _render_recovering_text(page_items, page_num, total_pages)
		keyboard = _build_recovering_keyboard(page_items, page_num, total_pages)
	else:
		text = _render_ghosted_text(page_items, page_num, total_pages)
		keyboard = _build_panel_nav_keyboard("ghosted", page_num, total_pages)

	await _safe_edit(callback_query, text, reply_markup=keyboard)
	await callback_query.answer()


async def _show_global_channels(callback_query, page: int) -> None:
	rows = await _fetch_global_channels()
	page_items, page_num, total_pages = _paginate(rows, page)
	text = _render_global_channels_text(page_items, page_num, total_pages)
	keyboard = _build_global_channels_list_keyboard(page_num, total_pages)
	await _safe_edit(callback_query, text, reply_markup=keyboard)
	await callback_query.answer()


_PERSONAL_STATE_ORDER = {ACTIVE_STATE: 0, "paused": 1, PHANTOM_STATE: 2, GHOSTED_STATE: 3}


def _personal_state_icon(state: str) -> str:
	state = str(state or ACTIVE_STATE).lower()
	if state == ACTIVE_STATE:
		return "🟢"
	if state == "paused":
		return "🟡"
	if state == PHANTOM_STATE:
		return "🟣"
	if state == GHOSTED_STATE:
		return "💀"
	return "⚪"


def _personal_state_order(state: str) -> int:
	return _PERSONAL_STATE_ORDER.get(str(state or ACTIVE_STATE).lower(), 99)


def _personal_rank_label(position: int) -> str:
	if position == 1:
		return "🥇"
	if position == 2:
		return "🥈"
	if position == 3:
		return "🥉"
	return f"{position}."


def _personal_category_title(category: str) -> str:
	category = str(category or "").lower()
	if category == ACTIVE_STATE:
		return "Active"
	if category == "paused":
		return "Paused"
	if category == PHANTOM_STATE:
		return "Recovering"
	if category == GHOSTED_STATE:
		return "Ghosted"
	return "Active"


def _display_state_label(state: str) -> str:
	state = str(state or ACTIVE_STATE).lower()
	if state == ACTIVE_STATE:
		return "Active"
	if state == "paused":
		return "Paused"
	if state == PHANTOM_STATE:
		return "Recovering"
	if state == GHOSTED_STATE:
		return "Ghosted"
	return "Active"


def _resolve_effective_state(entry_status: str, lifecycle_state: str) -> str:
	status = str(entry_status or ACTIVE_STATE).lower()
	lifecycle_state = str(lifecycle_state or "").lower()
	if status == "paused":
		return "paused"
	if lifecycle_state in {PHANTOM_STATE, GHOSTED_STATE}:
		return lifecycle_state
	if status in {ACTIVE_STATE, PHANTOM_STATE, GHOSTED_STATE}:
		return status
	return ACTIVE_STATE


def _personal_category_icon(category: str) -> str:
	category = str(category or "").lower()
	if category == ACTIVE_STATE:
		return "🟢"
	if category == "paused":
		return "🟡"
	if category == PHANTOM_STATE:
		return "🟣"
	if category == GHOSTED_STATE:
		return "💀"
	return "⚪"


async def _personal_dashboard_items(user_id: int) -> list[dict]:
	raw_channels = await get_user_channels(int(user_id))
	if not raw_channels:
		return []

	channel_ids: list[int] = []
	for channel in raw_channels:
		try:
			channel_ids.append(int(channel.get("channel_id")))
		except Exception:
			continue

	doc_map: dict[int, dict] = {}
	if channel_ids:
		docs = await channels_collection.find(
			{"channel_id": {"$in": channel_ids}},
			{"_id": 0},
		).to_list(length=len(channel_ids))
		doc_map = {int(doc.get("channel_id")): doc for doc in (docs or []) if doc.get("channel_id") is not None}

	items: list[dict] = []
	for channel in raw_channels:
		try:
			channel_id = int(channel.get("channel_id"))
		except Exception:
			continue

		doc = doc_map.get(channel_id) or {}
		lifecycle = (doc.get("lifecycle") or {})
		entry_status = str(channel.get("status") or ACTIVE_STATE).lower()
		lifecycle_state = str(lifecycle.get("state") or "").lower()
		if entry_status == "paused":
			effective_state = "paused"
		elif lifecycle_state in {PHANTOM_STATE, GHOSTED_STATE}:
			effective_state = lifecycle_state
		elif entry_status in {ACTIVE_STATE, PHANTOM_STATE, GHOSTED_STATE}:
			effective_state = entry_status
		else:
			effective_state = ACTIVE_STATE

		merged = dict(doc)
		merged.update(channel)
		name = _safe_channel_name(merged)
		invite_url = await get_operational_invite_link(channel_id)
		items.append(
			{
				"channel_id": channel_id,
				"name": name,
				"state": effective_state,
				"lifecycle_state": lifecycle_state,
				"accepted_count": _as_int(channel.get("accepted_count") or doc.get("accepted_count")),
				"last_active": channel.get("last_accept_time") or lifecycle.get("last_successful_access") or lifecycle.get("last_reconcile"),
				"pending_count": len(await get_pending_users(channel_id)),
				"invite_url": invite_url,
			}
		)

	items.sort(key=lambda item: (_personal_state_order(item.get("state")), -_as_int(item.get("accepted_count")), str(item.get("name") or "").lower()))
	return items


def _personal_items_for_category(items: list[dict], category: str) -> list[dict]:
	category = str(category or "").lower()
	return [item for item in items if str(item.get("state") or ACTIVE_STATE).lower() == category]


def _build_personal_root_keyboard(emperor: bool, has_channels: bool) -> InlineKeyboardMarkup:
	buttons = []
	if has_channels:
		buttons.append([InlineKeyboardButton("⌈ 🟢 ᴀᴄᴛɪᴠᴇ / 🟡 ᴘᴀᴜsᴇᴅ ⌋", callback_data="dash:panel:active:1")],)
		buttons.append([InlineKeyboardButton("⌈ ⚠️ ʀᴇᴄᴏᴠᴇʀɪɴɢ / 🔴 ᴅɪsᴄᴏɴɴᴇᴄᴛᴇᴅ ⌋", callback_data="dash:panel:recovering:1")],)
	buttons.append([InlineKeyboardButton("⌈ 🔄 sʏɴᴄ / ➕ ᴀᴅᴅ ᴄʜᴀɴɴᴇʟ ⌋", callback_data="dash:sync:add")])
	buttons.append([InlineKeyboardButton("⌈ ʙᴀᴄᴋ ⌋", callback_data="dash:entry" if emperor else "close")])
	return InlineKeyboardMarkup(buttons)


def _render_personal_root_text(has_channels: bool) -> str:
	if not has_channels:
		return _root_dashboard_text(False)
	return _root_dashboard_text(True)


def _build_personal_list_keyboard(category: str, page_items: list[dict], page: int, total_pages: int, emperor: bool) -> InlineKeyboardMarkup:
	buttons = []
	for item in page_items:
		buttons.append([
			InlineKeyboardButton(
				f"📢 {item.get('name') or 'Channel'}",
				callback_data=f"dash:item:{category}:{int(item.get('channel_id'))}:{page}",
			)
		])

	nav = []
	if page > 1:
		nav.append(InlineKeyboardButton("⬅️", callback_data=f"dash:cat:{category}:{page - 1}"))
	if page < total_pages:
		nav.append(InlineKeyboardButton("➡️", callback_data=f"dash:cat:{category}:{page + 1}"))
	if nav:
		buttons.append(nav)
	if emperor:
		buttons.append([InlineKeyboardButton("⌈ 🔙 ʙᴀᴄᴋ ⌋", callback_data="dash:personal:root")])
	else:
		buttons.append([InlineKeyboardButton("⌈ 🔙 ʙᴀᴄᴋ ⌋", callback_data="dash:entry")])
	return InlineKeyboardMarkup(buttons)


def _render_personal_list_text(category: str, page_items: list[dict], page: int, total_pages: int, *, start_index: int = 1) -> str:
	category_title = _personal_category_title(category)
	category_icon = _personal_category_icon(category)
	if not page_items:
		if str(category).lower() == ACTIVE_STATE:
			return "⌈ 🟢 ᴀᴄᴛɪᴠᴇ ᴄʜᴀɴɴᴇʟs ⌋\n\nThese channels are currently handling join requests normally."
		if str(category).lower() == "paused":
			return "⌈ 🟡 ᴘᴀᴜsᴇᴅ ᴄʜᴀɴɴᴇʟs ⌋\n\nThese channels are temporarily paused while keeping the pending queue preserved."
		if str(category).lower() == PHANTOM_STATE:
			return "⌈ ⚠️ ʀᴇᴄᴏᴠᴇʀɪɴɢ ᴄʜᴀɴɴᴇʟs ⌋\n\nThese channels need to be checked again before they can return to normal status."
		return "⌈ 🔴 ᴅᴇᴀᴅ ᴄʜᴀɴɴᴇʟs ⌋\n\nThese channels need to be reconnected before they can return to normal status."

	if str(category).lower() == ACTIVE_STATE:
		return "⌈ 🟢 ᴀᴄᴛɪᴠᴇ ᴄʜᴀɴɴᴇʟs ⌋\n\nThese channels are currently handling join requests normally."
	if str(category).lower() == "paused":
		return "⌈ 🟡 ᴘᴀᴜsᴇᴅ ᴄʜᴀɴɴᴇʟs ⌋\n\nThese channels are temporarily paused while keeping the pending queue preserved."
	if str(category).lower() == PHANTOM_STATE:
		return "⌈ ⚠️ ʀᴇᴄᴏᴠᴇʀɪɴɢ ᴄʜᴀɴɴᴇʟs ⌋\n\nThese channels need to be checked again before they can return to normal status."
	return "⌈ 🔴 ᴅᴇᴀᴅ ᴄʜᴀɴɴᴇʟs ⌋\n\nThese channels need to be reconnected before they can return to normal status."


def _build_personal_detail_keyboard(item: dict, page: int, category: str, emperor: bool) -> InlineKeyboardMarkup:
	buttons = []

	state = str(item.get("state") or ACTIVE_STATE).lower()
	channel_id = int(item.get("channel_id"))
	if state in {PHANTOM_STATE, GHOSTED_STATE}:
		buttons.append([InlineKeyboardButton("⌈ 🔄 sʏɴᴄ ᴄʜᴀɴɴᴇʟ ⌋", callback_data=f"dash:syncitem:{channel_id}:{category}:{page}")])
	else:
		buttons.append([InlineKeyboardButton("⌈ ⚙️ ᴍᴀɴᴀɢᴇ ⌋", callback_data=f"dash:manage:{channel_id}:{category}:{page}")])

	buttons.append([InlineKeyboardButton("⌈ 🔙 ʙᴀᴄᴋ ⌋", callback_data=f"dash:cat:{category}:{page}")])
	return InlineKeyboardMarkup(buttons)


def _render_personal_detail_text(item: dict) -> str:
	state = str(item.get("state") or ACTIVE_STATE).lower()
	name = str(item.get("name") or "Channel").strip() or "Channel"
	if state == ACTIVE_STATE:
		return f"📢 {name}\n\nManage your channel settings and join request controls."
	if state == "paused":
		return f"📢 {name}\n\nManage your channel settings and join request controls."
	if state == PHANTOM_STATE:
		return (
			f"⚠️ {name}\n\n"
			"This channel may still be recoverable.\n\n"
			"Try syncing the channel to check if the bot still has access and permissions."
		)
	return (
		f"🔴 {name}\n\n"
		"The bot could not fully access this channel."
	)


def _build_personal_manage_keyboard(item: dict, page: int, category: str, emperor: bool) -> InlineKeyboardMarkup:
	channel_id = int(item.get("channel_id"))
	buttons = [
		[InlineKeyboardButton("⌈ ⚡ ᴀᴄᴄᴇᴘᴛ ⌋", callback_data=f"accept:{channel_id}")],
		[InlineKeyboardButton("⌈ 📡 ᴀᴄᴄᴇᴘᴛ ᴀʟʟ ⌋", callback_data=f"acceptall:{channel_id}")],
		[InlineKeyboardButton("⌈ ⏸ ᴘᴀᴜsᴇ ⌋", callback_data=f"pause:{channel_id}")],
		[InlineKeyboardButton("⌈ ▶ ʀᴇsᴜᴍᴇ ⌋", callback_data=f"resume:{channel_id}")],
		[InlineKeyboardButton("⌈ 🔙 ʙᴀᴄᴋ ⌋", callback_data=f"dash:item:{category}:{channel_id}:{page}")],
	]
	return InlineKeyboardMarkup(buttons)


def _render_personal_manage_text(item: dict) -> str:
	return f"⌈ ⚙️ ᴍᴀɴᴀɢᴇ ᴄʜᴀɴɴᴇʟ ⌋ **{str(item.get('name') or 'Channel').strip() or 'Channel'}**"

async def _sync_personal_channel_v2(client, user_id: int, item: dict) -> tuple[bool, str]:
	channel_id = int(item.get("channel_id"))
	channel_doc = await channels_collection.find_one({"channel_id": channel_id}, {"_id": 0})
	if not channel_doc:
		return False, "❌ Unable to Connect Channel\n\nPlease make sure:\n• the bot is added\n• admin permissions are enabled\n• join request access is allowed"

	allowed, reason = await can_control_channel(int(user_id), channel_id)
	if not allowed:
		return False, reason

	state = str(item.get("state") or ACTIVE_STATE).lower()
	underlying_state = str(item.get("lifecycle_state") or "").lower()
	pending_users = await get_pending_users(channel_id)
	if state == "paused" and pending_users:
		pending_user_id = random.choice(list(pending_users))
		try:
			await client.approve_chat_join_request(channel_id, int(pending_user_id))
			await remove_pending_user(channel_id, int(pending_user_id))
			await increment_accept(int(user_id), channel_id)
			channel_total = await increment_channel_accept_count(channel_id)
			await increment_total_accepted()
			await check_and_log_milestone(client, int(user_id), channel_id, accepted_count=channel_total)
			await set_status(int(user_id), channel_id, ACTIVE_STATE)
			if underlying_state in {PHANTOM_STATE, GHOSTED_STATE}:
				await restore_operational_truth(channel_id, reason="dashboard_sync_proof")
			return True, "✅ Channel Connected\n\nEverything is ready and working normally."
		except Exception:
			logger.warning("[DASHBOARD] channel=%s action=sync_pending result=failed", channel_id, exc_info=True)
			return False, "❌ Sync Failed\n\nThe bot could not fully access this channel.\n\nPlease:\n• check bot permissions\n• make sure the bot is still added\n• re-add the bot if needed"

	lifecycle_state = str(((channel_doc or {}).get("lifecycle") or {}).get("state") or "").lower()
	if lifecycle_state in {PHANTOM_STATE, GHOSTED_STATE}:
		try:
			result_state = await reconcile_channel(client, channel_doc)
			if result_state == ACTIVE_STATE:
				await set_status(int(user_id), channel_id, ACTIVE_STATE)
				if underlying_state in {PHANTOM_STATE, GHOSTED_STATE}:
					await restore_operational_truth(channel_id, reason="dashboard_reconcile_recovery")
				return True, "✅ Channel Connected\n\nEverything is ready and working normally."
		except Exception:
			logger.warning("[DASHBOARD] channel=%s action=sync_reconcile result=failed", channel_id, exc_info=True)
		return False, "❌ Sync Failed\n\nThe bot could not fully access this channel.\n\nPlease:\n• check bot permissions\n• make sure the bot is still added\n• re-add the bot if needed"

	try:
		result_state = await reconcile_channel(client, channel_doc)
		if result_state == ACTIVE_STATE:
			return True, "✅ Channel Connected\n\nEverything is ready and working normally."
	except Exception:
		logger.warning("[DASHBOARD] channel=%s action=sync_probe result=failed", channel_id, exc_info=True)
	return False, "❌ Sync Failed\n\nThe bot could not fully access this channel.\n\nPlease:\n• check bot permissions\n• make sure the bot is still added\n• re-add the bot if needed"


async def _sync_personal_channels_v2(client, user_id: int) -> int:
	items = await _personal_dashboard_items(user_id)
	if not items:
		await reconcile_due_lifecycle_channels(client, limit=25)
		return 0

	processed = 0
	for item in items:
		state = str(item.get("state") or ACTIVE_STATE).lower()
		if state not in {"paused", PHANTOM_STATE, GHOSTED_STATE}:
			continue
		success, _message = await _sync_personal_channel_v2(client, user_id, item)
		if success:
			processed += 1
	return processed


async def _show_personal_root_v2(client, target, user_id: int, *, emperor: bool) -> None:
	items = await _personal_dashboard_items(user_id)
	if not items:
		await target.reply(
			_render_personal_root_text(False),
			reply_markup=InlineKeyboardMarkup(
				[
					[InlineKeyboardButton("⌈ 🔄 sʏɴᴄ / ➕ ᴀᴅᴅ ᴄʜᴀɴɴᴇʟ ⌋", callback_data="dash:sync:add")],
					*([[InlineKeyboardButton("⌈ ʙᴀᴄᴋ ⌋", callback_data="dash:entry")]] if emperor else []),
					[InlineKeyboardButton("⌈ ᴄʟᴏsᴇ ⌋", callback_data="close")],
				]
			),
		)
		return

	await target.reply(_render_personal_root_text(True), reply_markup=_build_personal_root_keyboard(emperor, True))


async def _safe_edit_or_reply(callback_query, text: str, reply_markup=None):
	try:
		await callback_query.message.edit_text(text, reply_markup=reply_markup)
		return
	except MessageNotModified:
		return
	except Exception:
		try:
			await callback_query.message.reply(text, reply_markup=reply_markup)
		except Exception:
			pass


async def _show_personal_category_v2(callback_query, user_id: int, category: str, page: int, *, emperor: bool) -> None:
	items = await _personal_dashboard_items(user_id)
	category_items = _personal_items_for_category(items, category)
	page_items, page_num, total_pages = _paginate(category_items, page)
	text = _render_personal_list_text(category, page_items, page_num, total_pages, start_index=((page_num - 1) * _PAGE_SIZE) + 1)
	keyboard = _build_personal_list_keyboard(category, page_items, page_num, total_pages, emperor)
	await _safe_edit_or_reply(callback_query, text, reply_markup=keyboard)
	await callback_query.answer()


async def _show_personal_detail_v2(callback_query, user_id: int, category: str, channel_id: int, page: int, *, emperor: bool) -> None:
	items = await _personal_dashboard_items(user_id)
	item = next((entry for entry in items if int(entry.get("channel_id", 0)) == int(channel_id)), None)
	if not item:
		await callback_query.answer("⚠️ Operational channel not found.", show_alert=True)
		return
	text = _render_personal_detail_text(item)
	keyboard = _build_personal_detail_keyboard(item, page, category, emperor)
	await _safe_edit_or_reply(callback_query, text, reply_markup=keyboard)
	await callback_query.answer()


async def _show_personal_manage_v2(callback_query, user_id: int, category: str, channel_id: int, page: int, *, emperor: bool) -> None:
	items = await _personal_dashboard_items(user_id)
	item = next((entry for entry in items if int(entry.get("channel_id", 0)) == int(channel_id)), None)
	if not item:
		await callback_query.answer("⚠️ Operational channel not found.", show_alert=True)
		return
	text = _render_personal_manage_text(item)
	keyboard = _build_personal_manage_keyboard(item, page, category, emperor)
	await _safe_edit_or_reply(callback_query, text, reply_markup=keyboard)
	await callback_query.answer()


async def _show_sync_prompt(target, user_id: int) -> None:
	current = _SYNC_PICKER_CONTEXT.get(int(user_id))
	if current and current[1] > time.time():
		return
	request_id = _register_sync_picker(user_id)
	keyboard = _build_sync_prompt_keyboard(request_id)
	text = (
		"⚡ Select a Channel\n\n"
		"Choose a channel where the bot has already been added."
	)
	await target.reply(text, reply_markup=keyboard)


def _channel_link_from_chat(chat) -> str:
	username = getattr(chat, "username", None)
	if username:
		return f"https://t.me/{username}"
	return str(getattr(chat, "id", "unknown_channel"))


async def _prepare_synced_channel_item(client, user_id: int, channel_id: int) -> dict | None:
	chat = await client.get_chat(int(channel_id))
	chat_type = str(getattr(chat, "type", None) or "").lower() or None
	channel_title = getattr(chat, "title", None)
	channel_username = getattr(chat, "username", None)
	channel_link = _channel_link_from_chat(chat)
	try:
		await ensure_channel_record(
			int(channel_id),
			owner_id=int(user_id),
			link=channel_link,
			channel_title=channel_title,
			channel_username=channel_username,
			chat_type=chat_type,
		)
	except Exception:
		logger.warning("[DASHBOARD] channel=%s action=ensure_channel_record result=failed", channel_id, exc_info=True)
	channel_doc = await get_channel(int(channel_id))
	if not channel_doc:
		return None
	lifecycle = channel_doc.get("lifecycle") or {}
	state = str(lifecycle.get("state") or ACTIVE_STATE).lower()
	if state not in _VALID_STATES and state != "paused":
		state = ACTIVE_STATE
	return {
		"channel_id": int(channel_id),
		"name": _safe_channel_name(channel_doc),
		"state": state,
		"lifecycle_state": str(lifecycle.get("state") or "").lower(),
		"accepted_count": _as_int(channel_doc.get("accepted_count")),
		"last_active": lifecycle.get("last_successful_access") or lifecycle.get("last_reconcile"),
		"pending_count": len(await get_pending_users(int(channel_id))),
		"invite_url": await get_operational_invite_link(int(channel_id)),
		"channel_link": channel_link,
		"channel_title": channel_title,
		"channel_username": channel_username,
		"chat_type": chat_type,
	}


async def _sync_selected_channel_v2(client, user_id: int, channel_id: int) -> tuple[bool, str, dict | None]:
	try:
		item = await _prepare_synced_channel_item(client, user_id, channel_id)
	except Exception:
		logger.warning("[DASHBOARD] channel=%s action=prepare_sync_item result=failed", channel_id, exc_info=True)
		return False, "❌ Unable to Connect Channel\n\nPlease make sure:\n• the bot is added\n• admin permissions are enabled\n• join request access is allowed", None

	if not item:
		return False, "❌ Unable to Connect Channel\n\nPlease make sure:\n• the bot is added\n• admin permissions are enabled\n• join request access is allowed", None

	existing_entry = None
	try:
		for entry in await get_user_channels(int(user_id)):
			if int(entry.get("channel_id", 0)) == int(channel_id):
				existing_entry = entry
				break
	except Exception:
		existing_entry = None

	if existing_entry:
		effective_state = _resolve_effective_state(existing_entry.get("status"), item.get("lifecycle_state"))
		item["state"] = effective_state
		name = str(item.get("name") or "").strip()
		if not name or name == "Channel":
			stored_title = str(existing_entry.get("channel_title") or "").strip()
			stored_username = str(existing_entry.get("channel_username") or "").strip()
			if stored_title:
				name = stored_title
			elif stored_username:
				name = f"@{stored_username}" if not stored_username.startswith("@") else stored_username
			else:
				name = "Channel"
		state_label = _display_state_label(effective_state)
		return True, (
			"✅ Channel Already Connected\n\n"
			f"📢 {name}\n"
			f"📌 State: {state_label}\n\n"
			"Everything is already synced correctly."
		), item

	try:
		success, reply_text = await _sync_personal_channel_v2(client, user_id, item)
	except Exception:
		logger.warning("[DASHBOARD] channel=%s action=selected_sync result=failed", channel_id, exc_info=True)
		return False, "❌ Unable to Connect Channel\n\nPlease make sure:\n• the bot is added\n• admin permissions are enabled\n• join request access is allowed", item

	if success:
		try:
			await add_channel(
				int(user_id),
				int(channel_id),
				str(item.get("channel_link") or channel_id),
				channel_title=item.get("channel_title"),
				channel_username=item.get("channel_username"),
			)
		except Exception:
			logger.warning("[DASHBOARD] channel=%s action=sync_add_mapping result=failed", channel_id, exc_info=True)
			return False, "❌ Unable to Save Channel Mapping\n\nPlease try syncing again.", item
		return True, f"✅ Channel Connected\n\n📢 {item.get('name') or 'Channel'}\n\nEverything is ready and working normally.", item

	return False, reply_text or "❌ Unable to Connect Channel\n\nPlease make sure:\n• the bot is added\n• admin permissions are enabled\n• join request access is allowed", item


def _peer_id_from_raw_peer(peer) -> int | None:
	if peer is None:
		return None
	try:
		from pyrogram.utils import get_peer_id

		return int(get_peer_id(peer))
	except Exception:
		return None


@bot.on_message(filters.command("dashboard"))
async def dashboard_command(client, message):
	logger.info(
		"[CMD] /dashboard user=%s chat=%s",
		getattr(getattr(message, "from_user", None), "id", None),
		getattr(getattr(message, "chat", None), "id", None),
	)
	if not await enforce_access(client, message):
		return

	user = getattr(message, "from_user", None)
	if not user:
		return
	user_id = int(user.id)
	await pulse_ui(client, getattr(getattr(message, "chat", None), "id", None), 0.45)
	if await is_emperor(user_id):
		await message.reply(_emperor_dashboard_text(), reply_markup=_build_emperor_dashboard_keyboard())
		return
	await _show_personal_root_v2(client, message, user_id, emperor=False)


@bot.on_callback_query(filters.regex(r"^dash:entry$"))
async def dashboard_entry_callback(client, callback_query):
	if not await enforce_access(client, callback_query):
		return

	user = getattr(callback_query, "from_user", None)
	if not user:
		await callback_query.answer()
		return

	await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.45)

	if await is_emperor(int(user.id)):
		await _safe_edit(callback_query, _emperor_dashboard_text(), reply_markup=_build_emperor_dashboard_keyboard())
	else:
		items = await _personal_dashboard_items(int(user.id))
		await _safe_edit(callback_query, _render_personal_root_text(bool(items)), reply_markup=_build_personal_root_keyboard(False, bool(items)))
	await callback_query.answer()


@bot.on_callback_query(filters.regex(r"^dash:bot$"))
async def dashboard_bot_callback(client, callback_query):
	if not await enforce_access(client, callback_query):
		return

	user = getattr(callback_query, "from_user", None)
	if not user or not await is_emperor(int(user.id)):
		await callback_query.answer("Unauthorized", show_alert=True)
		return

	await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.45)
	await _safe_edit(callback_query, _emperor_dashboard_text(), reply_markup=_build_emperor_dashboard_keyboard())
	await callback_query.answer()


@bot.on_callback_query(filters.regex(r"^dash:main$"))
async def dashboard_main_callback(client, callback_query):
	await dashboard_bot_callback(client, callback_query)


@bot.on_callback_query(filters.regex(r"^dash:global$"))
async def dashboard_global_callback(client, callback_query):
	if not await enforce_access(client, callback_query):
		return

	user = getattr(callback_query, "from_user", None)
	if not user or not await is_emperor(int(user.id)):
		await callback_query.answer("Unauthorized", show_alert=True)
		return

	await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.5)
	await _show_global_channels(callback_query, 1)


@bot.on_callback_query(filters.regex(r"^dash:global:\d+$"))
async def dashboard_global_page_callback(client, callback_query):
	if not await enforce_access(client, callback_query):
		return

	user = getattr(callback_query, "from_user", None)
	if not user or not await is_emperor(int(user.id)):
		await callback_query.answer("Unauthorized", show_alert=True)
		return

	try:
		_, _, page_part = str(getattr(callback_query, "data", "")).split(":")
		page_num = int(page_part)
	except Exception:
		await callback_query.answer()
		return

	await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.5)
	await _show_global_channels(callback_query, page_num)
	await callback_query.answer()


@bot.on_callback_query(filters.regex(r"^dash:tools$"))
async def dashboard_tools_callback(client, callback_query):
	if not await enforce_access(client, callback_query):
		return

	user = getattr(callback_query, "from_user", None)
	if not user or not await is_emperor(int(user.id)):
		await callback_query.answer("Unauthorized", show_alert=True)
		return

	await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.45)
	await _safe_edit(callback_query, _system_tools_text(), reply_markup=_build_system_tools_keyboard())
	await callback_query.answer()


@bot.on_callback_query(filters.regex(r"^dash:panel:(active|recovering|ghosted):\d+$"))
async def dashboard_panel_callback(client, callback_query):
	if not await enforce_access(client, callback_query):
		return

	user = getattr(callback_query, "from_user", None)
	if not user:
		await callback_query.answer()
		return

	data = str(getattr(callback_query, "data", ""))
	try:
		_, _, panel, page = data.split(":")
		page_num = int(page)
	except Exception:
		await callback_query.answer()
		return

	await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.5)
	if panel == "active":
		await _safe_edit(callback_query, _channel_status_menu_text(), reply_markup=_build_channel_status_menu_keyboard())
	elif panel == "recovering":
		await _safe_edit(callback_query, _channel_recovery_menu_text(), reply_markup=_build_channel_recovery_menu_keyboard())
	else:
		await _safe_edit(callback_query, _channel_recovery_menu_text(), reply_markup=_build_channel_recovery_menu_keyboard())
	await callback_query.answer()


@bot.on_callback_query(filters.regex(r"^dash:personal:root$"))
async def dashboard_personal_root_callback(client, callback_query):
	if not await enforce_access(client, callback_query):
		return

	user = getattr(callback_query, "from_user", None)
	if not user:
		await callback_query.answer()
		return

	await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.45)
	if await is_emperor(int(user.id)):
		items = await _personal_dashboard_items(int(user.id))
		await _safe_edit(callback_query, _render_personal_root_text(bool(items)), reply_markup=_build_personal_root_keyboard(True, bool(items)))
	else:
		items = await _personal_dashboard_items(int(user.id))
		await _safe_edit(callback_query, _render_personal_root_text(bool(items)), reply_markup=_build_personal_root_keyboard(False, bool(items)))
	await callback_query.answer()


@bot.on_callback_query(filters.regex(r"^dash:cat:(active|paused|phantom|ghosted):\d+$"))
async def dashboard_personal_category_callback(client, callback_query):
	if not await enforce_access(client, callback_query):
		return

	user = getattr(callback_query, "from_user", None)
	if not user:
		await callback_query.answer()
		return

	try:
		_, _, category, page = str(getattr(callback_query, "data", "")).split(":")
		page_num = int(page)
	except Exception:
		await callback_query.answer()
		return

	await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.5)
	await _show_personal_category_v2(callback_query, int(user.id), category, page_num, emperor=await is_emperor(int(user.id)))


@bot.on_callback_query(filters.regex(r"^dash:item:(active|paused|phantom|ghosted):-?\d+:\d+$"))
async def dashboard_personal_item_callback(client, callback_query):
	if not await enforce_access(client, callback_query):
		return

	user = getattr(callback_query, "from_user", None)
	if not user:
		await callback_query.answer()
		return

	try:
		_, _, category, channel_part, page_part = str(getattr(callback_query, "data", "")).split(":")
		channel_id = int(channel_part)
		page_num = int(page_part)
	except Exception:
		await callback_query.answer()
		return

	await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.5)
	await _show_personal_detail_v2(callback_query, int(user.id), category, channel_id, page_num, emperor=await is_emperor(int(user.id)))


@bot.on_callback_query(filters.regex(r"^dash:manage:-?\d+:(active|paused|phantom|ghosted):\d+$"))
async def dashboard_personal_manage_callback(client, callback_query):
	if not await enforce_access(client, callback_query):
		return

	user = getattr(callback_query, "from_user", None)
	if not user:
		await callback_query.answer()
		return

	try:
		_, _, channel_part, category, page_part = str(getattr(callback_query, "data", "")).split(":")
		channel_id = int(channel_part)
		page_num = int(page_part)
	except Exception:
		await callback_query.answer()
		return

	allowed, reason = await can_control_channel(int(user.id), channel_id)
	if not allowed:
		await callback_query.answer(reason, show_alert=True)
		return

	await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.55)
	await _show_personal_manage_v2(callback_query, int(user.id), category, channel_id, page_num, emperor=await is_emperor(int(user.id)))


@bot.on_callback_query(filters.regex(r"^dash:manage:-?\d+:\d+$"))
async def dashboard_personal_root_manage_callback(client, callback_query):
	if not await enforce_access(client, callback_query):
		return

	user = getattr(callback_query, "from_user", None)
	if not user:
		await callback_query.answer()
		return

	try:
		_, _, channel_part, page_part = str(getattr(callback_query, "data", "")).split(":")
		channel_id = int(channel_part)
		page_num = int(page_part)
	except Exception:
		await callback_query.answer()
		return

	items = await _personal_dashboard_items(int(user.id))
	item = next((entry for entry in items if int(entry.get("channel_id", 0)) == channel_id), None)
	if not item:
		await callback_query.answer("⚠️ Operational channel not found.", show_alert=True)
		return

	category = str(item.get("state") or ACTIVE_STATE).lower()
	allowed, reason = await can_control_channel(int(user.id), channel_id)
	if not allowed:
		await callback_query.answer(reason, show_alert=True)
		return

	await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.55)
	await _show_personal_manage_v2(callback_query, int(user.id), category, channel_id, page_num, emperor=await is_emperor(int(user.id)))


@bot.on_callback_query(filters.regex(r"^dash:syncitem:-?\d+:(active|paused|phantom|ghosted):\d+$"))
async def dashboard_personal_sync_item_callback(client, callback_query):
	if not await enforce_access(client, callback_query):
		return

	user = getattr(callback_query, "from_user", None)
	if not user:
		await callback_query.answer()
		return

	try:
		_, _, channel_part, category, page_part = str(getattr(callback_query, "data", "")).split(":")
		channel_id = int(channel_part)
		page_num = int(page_part)
	except Exception:
		await callback_query.answer()
		return

	items = await _personal_dashboard_items(int(user.id))
	item = next((entry for entry in items if int(entry.get("channel_id", 0)) == channel_id), None)
	if not item:
		await callback_query.answer("⚠️ Operational channel not found.", show_alert=True)
		return

	await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.5)
	await _safe_edit(
		callback_query,
		"⚡ Syncing Channel...\n\nChecking:\n• bot access\n• admin permissions\n• join request access",
	)
	try:
		success, reply_text = await _sync_personal_channel_v2(client, int(user.id), item)
	except Exception:
		logger.warning("[DASHBOARD] channel=%s action=personal_sync result=failed", channel_id, exc_info=True)
		success, reply_text = False, "❌ Unable to Sync Channel\n\nThe bot is either:\n• missing permissions\n• not added correctly\n• unable to access join requests"

	if success:
		await _safe_edit(
			callback_query,
			f"✅ Channel Recovered\n\n📢 {item.get('name') or 'Channel'}\n\nThe channel is working normally again and has been restored automatically.",
			reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⌈ ⚙️ ᴍᴀɴᴀɢᴇ ⌋", callback_data=f"dash:manage:{channel_id}:{category}:{page_num}")], [InlineKeyboardButton("⌈ 🔙 ʙᴀᴄᴋ ⌋", callback_data=f"dash:cat:{category}:{page_num}")]]),
		)
		await callback_query.answer("⚡ Synchronization restored successfully.")
		return

	await _safe_edit(
		callback_query,
		reply_text or "❌ Sync Failed\n\nThe bot could not fully access this channel.\n\nPlease:\n• check bot permissions\n• make sure the bot is still added\n• re-add the bot if needed",
		reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⌈ 🔄 ᴛʀʏ ᴀɢᴀɪɴ ⌋", callback_data=f"dash:syncitem:{channel_id}:{category}:{page_num}")], [InlineKeyboardButton("⌈ 🔙 ʙᴀᴄᴋ ⌋", callback_data=f"dash:item:{category}:{channel_id}:{page_num}")]]),
	)
	await callback_query.answer()


@bot.on_callback_query(filters.regex(r"^dash:psync:-?\d+:\d+$"))
async def dashboard_personal_root_sync_callback(client, callback_query):
	if not await enforce_access(client, callback_query):
		return

	user = getattr(callback_query, "from_user", None)
	if not user:
		await callback_query.answer()
		return

	try:
		_, _, channel_part, page_part = str(getattr(callback_query, "data", "")).split(":")
		channel_id = int(channel_part)
		page_num = int(page_part)
	except Exception:
		await callback_query.answer()
		return

	items = await _personal_dashboard_items(int(user.id))
	item = next((entry for entry in items if int(entry.get("channel_id", 0)) == channel_id), None)
	if not item:
		await callback_query.answer("⚠️ Operational channel not found.", show_alert=True)
		return

	await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.5)
	await _safe_edit(callback_query, "⚡ Syncing Channel...\n\nChecking:\n• bot access\n• admin permissions\n• join request access")
	try:
		success, reply_text = await _sync_personal_channel_v2(client, int(user.id), item)
	except Exception:
		logger.warning("[DASHBOARD] channel=%s action=root_sync result=failed", channel_id, exc_info=True)
		success, reply_text = False, "❌ Unable to Sync Channel\n\nThe bot could not fully access this channel.\n\nPlease:\n• check bot permissions\n• make sure the bot is still added\n• re-add the bot if needed"

	if success:
		await _safe_edit(callback_query, f"✅ Channel Recovered\n\n📢 {item.get('name') or 'Channel'}\n\nThe channel is working normally again and has been restored automatically.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⌈ ⚙️ ᴍᴀɴᴀɢᴇ ⌋", callback_data=f"dash:manage:{channel_id}:{page_num}")], [InlineKeyboardButton("⌈ 🔙 ʙᴀᴄᴋ ⌋", callback_data="dash:personal:root")]]))
		await callback_query.answer("⚡ Synchronization restored successfully.")
		return

	await _safe_edit(callback_query, reply_text or "❌ Sync Failed\n\nThe bot could not fully access this channel.\n\nPlease:\n• check bot permissions\n• make sure the bot is still added\n• re-add the bot if needed", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⌈ 🔄 ᴛʀʏ ᴀɢᴀɪɴ ⌋", callback_data=f"dash:psync:{channel_id}:{page_num}")], [InlineKeyboardButton("⌈ 🔙 ʙᴀᴄᴋ ⌋", callback_data="dash:personal:root")]]))
	await callback_query.answer()


@bot.on_callback_query(filters.regex(r"^dash:syncall:\d+$"))
async def dashboard_personal_sync_all_callback(client, callback_query):
	if not await enforce_access(client, callback_query):
		return

	user = getattr(callback_query, "from_user", None)
	if not user:
		await callback_query.answer()
		return

	await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.45)
	await _show_sync_prompt(callback_query.message, int(user.id))
	await callback_query.answer()


@bot.on_callback_query(filters.regex(r"^dash:sync:add$"))
async def dashboard_sync_add_callback(client, callback_query):
	if not await enforce_access(client, callback_query):
		return

	user = getattr(callback_query, "from_user", None)
	if not user:
		await callback_query.answer()
		return

	await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.45)
	await _show_sync_prompt(callback_query.message, int(user.id))
	await callback_query.answer()


@bot.on_raw_update(group=999)
async def dashboard_sync_requested_peer_update(client, update, users, chats):
	from pyrogram import raw

	if not isinstance(update, (raw.types.UpdateNewMessage, raw.types.UpdateNewChannelMessage)):
		return
	message = getattr(update, "message", None)
	if not isinstance(message, raw.types.MessageService):
		return
	action = getattr(message, "action", None)
	if not isinstance(action, raw.types.MessageActionRequestedPeer):
		return

	user_id = _peer_id_from_raw_peer(getattr(message, "peer_id", None))
	if not user_id:
		return
	if not _consume_sync_picker(int(user_id), int(getattr(action, "button_id", 0))):
		return

	channel_id = _peer_id_from_raw_peer(getattr(action, "peer", None))
	if not channel_id:
		return

	await pulse_ui(client, int(user_id), 0.45)
	status_message = await client.send_message(
		int(user_id),
		"⚡ Syncing Channel...\n\nChecking:\n• bot access\n• admin permissions\n• join request access",
		reply_markup=ReplyKeyboardRemove(),
	)
	try:
		success, reply_text, item = await _sync_selected_channel_v2(client, int(user_id), int(channel_id))
	except Exception:
		logger.warning("[DASHBOARD] channel=%s action=picker_sync result=failed", channel_id, exc_info=True)
		success, reply_text, item = False, "❌ Unable to Connect Channel\n\nPlease make sure:\n• the bot is added\n• admin permissions are enabled\n• join request access is allowed", None

	if success and item:
		try:
			await status_message.delete()
		except Exception:
			pass
		category = str(item.get("state") or ACTIVE_STATE).lower()
		if category not in {ACTIVE_STATE, "paused", PHANTOM_STATE, GHOSTED_STATE}:
			category = ACTIVE_STATE
		await client.send_message(
			int(user_id),
			reply_text,
			reply_markup=InlineKeyboardMarkup(
				[
					[InlineKeyboardButton("⌈ ⚙️ ᴍᴀɴᴀɢᴇ ᴄʜᴀɴɴᴇʟ ⌋", callback_data=f"dash:manage:{int(channel_id)}:{category}:1")],
					[InlineKeyboardButton("⌈ 🔙 ʙᴀᴄᴋ ⌋", callback_data="dash:entry")],
				]
			),
		)
		return

	try:
		await status_message.delete()
	except Exception:
		pass
	await client.send_message(
		int(user_id),
		reply_text or "❌ Unable to Connect Channel\n\nPlease make sure:\n• the bot is added\n• admin permissions are enabled\n• join request access is allowed",
		reply_markup=InlineKeyboardMarkup(
			[
				[InlineKeyboardButton("⌈ 🔄 ᴛʀʏ ᴀɢᴀɪɴ ⌋", callback_data="dash:sync:add")],
				[InlineKeyboardButton("⌈ 🔙 ʙᴀᴄᴋ ⌋", callback_data="dash:entry")],
			]
		),
	)


@bot.on_message(filters.private & filters.text & filters.create(lambda _, __, message: str(getattr(message, "text", "")).strip() == "⌈ 🔙 ʙᴀᴄᴋ ⌋"))
async def dashboard_sync_back_message(client, message):
	user = getattr(message, "from_user", None)
	if not user or int(user.id) not in _SYNC_PICKER_CONTEXT:
		return

	await pulse_ui(client, getattr(getattr(message, "chat", None), "id", None), 0.45)
	_clear_sync_picker(int(user.id))
	await message.reply("⚡ Returning to the operational dashboard...", reply_markup=ReplyKeyboardRemove())
	items = await _personal_dashboard_items(int(user.id))
	await message.reply(_render_personal_root_text(bool(items)), reply_markup=_build_personal_root_keyboard(False, bool(items)))


@bot.on_callback_query(filters.regex(r"^dash:sync:-?\d+:\d+$"))
async def dashboard_sync_callback(client, callback_query):
	if not await enforce_access(client, callback_query):
		return

	user = getattr(callback_query, "from_user", None)
	if not user or not await is_emperor(int(user.id)):
		await callback_query.answer("Unauthorized", show_alert=True)
		return

	data = str(getattr(callback_query, "data", ""))
	try:
		_, _, channel_part, page_part = data.split(":")
		channel_id = int(channel_part)
		page = int(page_part)
	except Exception:
		await callback_query.answer()
		return

	channel_doc = await channels_collection.find_one({"channel_id": int(channel_id)}, {"_id": 0})
	if not channel_doc:
		await callback_query.answer("⚠️ Operational channel not found.", show_alert=True)
		return

	current_state = _normalize_state(((channel_doc or {}).get("lifecycle") or {}).get("state"))
	if current_state != PHANTOM_STATE:
		await callback_query.answer("⚠️ Channel is not in recovering state.", show_alert=True)
		return

	status_text = (
		"⚡ Synchronizing operational access...\n\n"
		"• Verifying channel permissions\n"
		"• Checking operational access\n"
		"• Restoring synchronization"
	)
	await pulse_ui(client, getattr(getattr(callback_query, "message", None), "chat", None).id if getattr(getattr(callback_query, "message", None), "chat", None) else None, 0.55)
	await _safe_edit(callback_query, status_text)

	try:
		result_state = await reconcile_channel(client, channel_doc)
		if result_state == ACTIVE_STATE:
			await restore_operational_truth(channel_id, reason="dashboard_reconcile_recovery")
			success_text = "⚡ Synchronization restored successfully."
			keyboard = InlineKeyboardMarkup(
				[
					[InlineKeyboardButton("⌈ 🔙 ʙᴀᴄᴋ ⌋", callback_data=f"dash:panel:recovering:{page}")],
					[InlineKeyboardButton("⌈ ❌ ᴄʟᴏsᴇ ⌋", callback_data="close")],
				]
			)
			await _safe_edit(callback_query, success_text, reply_markup=keyboard)
			await callback_query.answer("⚡ Synchronization restored successfully.")
			return
	except Exception:
		logger.warning("[DASHBOARD] channel=%s action=sync_reconcile result=failed", channel_id, exc_info=True)

	await _show_panel(callback_query, "recovering", page)
