from datetime import datetime, timezone
from math import ceil

from pyrogram.errors import MessageNotModified

from armada.__init__ import InlineKeyboardButton, InlineKeyboardMarkup, bot, channels_collection, filters, logger
from armada.database.system import get_stats
from armada.utils.access_gate import enforce_access
from armada.utils.auth import is_emperor
from armada.utils.channel_reconcile import ACTIVE_STATE, GHOSTED_STATE, PHANTOM_STATE, reconcile_channel


_PAGE_SIZE = 5
_VALID_STATES = {ACTIVE_STATE, PHANTOM_STATE, GHOSTED_STATE}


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
			[InlineKeyboardButton("🟢 Active", callback_data="dash:panel:active:1")],
			[InlineKeyboardButton("🟣 Recovering", callback_data="dash:panel:recovering:1")],
			[InlineKeyboardButton("💀 Ghosted", callback_data="dash:panel:ghosted:1")],
			[InlineKeyboardButton("❌ Close", callback_data="close")],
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
		buttons.append([InlineKeyboardButton("🔙 Back", callback_data="dash:main")])
	return InlineKeyboardMarkup(buttons)


def _build_recovering_keyboard(items: list[dict], page: int, total_pages: int) -> InlineKeyboardMarkup:
	buttons = []
	for idx, item in enumerate(items, start=1):
		channel_id = item.get("channel_id")
		if channel_id is None:
			continue
		buttons.append([InlineKeyboardButton(f"🔄 Sync #{idx}", callback_data=f"dash:sync:{int(channel_id)}:{int(page)}")])

	nav = []
	if page > 1:
		nav.append(InlineKeyboardButton("⬅️", callback_data=f"dash:panel:recovering:{page - 1}"))
	if page < total_pages:
		nav.append(InlineKeyboardButton("➡️", callback_data=f"dash:panel:recovering:{page + 1}"))
	if nav:
		buttons.append(nav)
	buttons.append([InlineKeyboardButton("🔙 Back", callback_data="dash:main")])
	return InlineKeyboardMarkup(buttons)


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
	if not await is_emperor(int(user.id)):
		await message.reply("Unauthorized")
		return
	await _show_dashboard(message)


@bot.on_callback_query(filters.regex(r"^dash:main$"))
async def dashboard_main_callback(client, callback_query):
	if not await enforce_access(client, callback_query):
		return

	user = getattr(callback_query, "from_user", None)
	if not user or not await is_emperor(int(user.id)):
		await callback_query.answer("Unauthorized", show_alert=True)
		return

	counts, total_accepted = await _collect_dashboard_counts()
	await _safe_edit(callback_query, _render_dashboard_text(counts, total_accepted), reply_markup=_build_main_keyboard())
	await callback_query.answer()


@bot.on_callback_query(filters.regex(r"^dash:panel:(active|recovering|ghosted):\d+$"))
async def dashboard_panel_callback(client, callback_query):
	if not await enforce_access(client, callback_query):
		return

	user = getattr(callback_query, "from_user", None)
	if not user or not await is_emperor(int(user.id)):
		await callback_query.answer("Unauthorized", show_alert=True)
		return

	data = str(getattr(callback_query, "data", ""))
	try:
		_, _, panel, page = data.split(":")
		page_num = int(page)
	except Exception:
		await callback_query.answer()
		return

	await _show_panel(callback_query, panel, page_num)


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
		await callback_query.answer("Channel not found", show_alert=True)
		return

	current_state = _normalize_state(((channel_doc or {}).get("lifecycle") or {}).get("state"))
	if current_state != PHANTOM_STATE:
		await callback_query.answer("Channel is not recovering", show_alert=True)
		return

	status_text = (
		"⚡ Synchronizing operational access...\n\n"
		"• Verifying channel permissions\n"
		"• Checking operational access\n"
		"• Restoring synchronization"
	)
	await _safe_edit(callback_query, status_text)

	try:
		result_state = await reconcile_channel(client, channel_doc)
	except Exception:
		logger.warning("[DASHBOARD] channel=%s action=sync result=failed", channel_id, exc_info=True)
		result_state = PHANTOM_STATE

	if result_state == ACTIVE_STATE:
		success_text = "⚡ Synchronization restored successfully."
		keyboard = InlineKeyboardMarkup(
			[
				[InlineKeyboardButton("🔙 Back", callback_data=f"dash:panel:recovering:{page}")],
				[InlineKeyboardButton("❌ Close", callback_data="close")],
			]
		)
		await _safe_edit(callback_query, success_text, reply_markup=keyboard)
		await callback_query.answer("Synchronized")
		return

	await _show_panel(callback_query, "recovering", page)
