from math import ceil

from armada.__init__ import InlineKeyboardButton, InlineKeyboardMarkup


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
			nav_buttons.append(InlineKeyboardButton("⬅ Prev", callback_data=f"nav_{action}:{page - 1}"))
		if page < total_pages:
			nav_buttons.append(InlineKeyboardButton("Next ➡", callback_data=f"nav_{action}:{page + 1}"))
		if nav_buttons:
			buttons.append(nav_buttons)

	return InlineKeyboardMarkup(buttons)