from math import ceil

from armada.__init__ import InlineKeyboardButton, InlineKeyboardMarkup
from armada.utils.ui_labels import BTN_BACK, BTN_CLOSE, BTN_NEXT, BTN_PREV, BTN_REFRESH


def build_channel_keyboard(channels: list, action: str, page: int = 1, per_page: int = 5):
	total = len(channels)
	total_pages = ceil(total / per_page) if total else 1
	page = max(1, min(int(page), total_pages))

	start = (page - 1) * per_page
	end = start + per_page
	current = channels[start:end]

	buttons = []
	for channel in current:
		channel_id = channel.get("channel_id")
		if channel_id is None:
			continue
		name = str(channel.get("channel_title") or channel.get("name") or "").strip() or "Channel"
		text = f"📢 {name}"
		buttons.append([InlineKeyboardButton(text, callback_data=f"{action}:{channel_id}")])

	if total_pages > 1:
		nav_buttons = []
		if page > 1:
			nav_buttons.append(InlineKeyboardButton(BTN_PREV, callback_data=f"nav_{action}:{page - 1}"))
		if page < total_pages:
			nav_buttons.append(InlineKeyboardButton(BTN_NEXT, callback_data=f"nav_{action}:{page + 1}"))
		if nav_buttons:
			buttons.append(nav_buttons)

	# Always include a Close button row so command responses can be dismissed.
	buttons.append([InlineKeyboardButton(BTN_CLOSE, callback_data="close")])

	return InlineKeyboardMarkup(buttons)


def build_stats_channel_keyboard(channels: list, back_callback: str = None) -> InlineKeyboardMarkup:
	"""Build an inline keyboard for selecting a channel to view its stats."""
	buttons = []
	for ch in (channels or []):
		channel_id = ch.get("channel_id")
		if channel_id is None:
			continue

		title = str(ch.get("channel_title") or ch.get("channel_username") or "").strip()
		if not title:
			link = str(ch.get("channel_link") or "").strip()
			if link:
				clean = link.split("?")[0].rstrip("/")
				if "/" in clean:
					last = clean.rsplit("/", 1)[-1].strip()
					if last:
						title = last
		if not title:
			title = "Channel"

		buttons.append([InlineKeyboardButton(f"📢 {title}", callback_data=f"stats:channel:{channel_id}")])

	if back_callback:
		buttons.append([InlineKeyboardButton(BTN_BACK, callback_data=back_callback)])

	return InlineKeyboardMarkup(buttons)


def build_cooldown_keyboard() -> InlineKeyboardMarkup:
	return InlineKeyboardMarkup([[InlineKeyboardButton(BTN_REFRESH, callback_data="cooldown:refresh")]])