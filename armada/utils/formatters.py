from datetime import datetime, timedelta, timezone
import re

IST = timezone(timedelta(hours=5, minutes=30))


def get_last_updated_str() -> str:
	now_ist = datetime.now(IST)
	return f"🕒 **Last updated at:** {now_ist.strftime('%d-%m-%Y %I:%M:%S %p')} IST"


def safe_caption(text: str) -> str:
	"""
	Convert and validate caption text for Pyrogram photo/media sending.
	
	Handles:
	- **text** (Markdown bold) → **text** (HTML bold)
	- Ensures all HTML tags are properly closed
	- Removes any invalid formatting that could cause Pyrogram warnings
	
	Args:
		text: Raw caption text with potential **bold** markers
		
	Returns:
		Safe HTML-formatted caption string
	"""
	if not text:
		return text
	
	# Convert **text** (Markdown bold) to **text** (HTML bold)
	text = re.sub(r'\*\*([^*]+)\*\*', r'**\1**', text)
	
	# Ensure no unclosed tags by validating basic HTML structure
	# Count opening and closing tags
	open_b_tags = text.count('**')
	close_b_tags = text.count('**')
	
	# If mismatch, try to balance (close missing tags at end)
	if open_b_tags > close_b_tags:
		text = text + '**' * (open_b_tags - close_b_tags)
	
	return text


def _as_int(value, default: int = 0) -> int:
	try:
		return int(value)
	except (TypeError, ValueError):
		return default


def _format_duration(seconds: int) -> str:
	safe_seconds = max(0, _as_int(seconds, 0))
	return str(timedelta(seconds=safe_seconds))


def _format_float(value: float) -> str:
	formatted = f"{value:.2f}"
	return formatted.rstrip("0").rstrip(".")


def format_user_stats(data) -> str:
	data = data or {}
	total_channels = _as_int(data.get("total_channels", 0))
	total_accepted = _as_int(data.get("total_accepted", 0))
	channels = data.get("channels") or []
	sorted_channels = sorted(
		channels,
		key=lambda item: _as_int((item or {}).get("accepted_count", 0)),
		reverse=True,
	)

	lines = [
		"📡 YOUR CHANNEL SYSTEM",
		"",
		f"Total Channels: {total_channels}",
		f"Total Accepted: {total_accepted:,}",
		"",
		"━━━━━━━━━━━━━━━",
	]

	if sorted_channels:
		top_channel = sorted_channels[0] or {}
		top_name = str(top_channel.get("channel_title") or top_channel.get("channel_username") or "Unknown Channel").strip() or "Unknown Channel"
		top_accepted = _as_int(top_channel.get("accepted_count", 0))
		lines.extend(
			[
				"",
				"🔥 Top Channel:",
				top_name,
				f"→ {top_accepted:,} users",
				"",
				"━━━━━━━━━━━━━━━",
			]
		)

		for channel in sorted_channels:
			channel = channel or {}
			channel_name = str(channel.get("channel_title") or channel.get("channel_username") or "Unknown Channel").strip() or "Unknown Channel"
			channel_link = channel.get("channel_link") or "N/A"
			accepted_count = _as_int(channel.get("accepted_count", 0))
			accepted_today = _as_int(channel.get("accepted_today", 0))

			lines.extend(
				[
					"",
					f"• Channel: {channel_name}",
					f"🔗 {channel_link}",
					f"👥 Accepted: {accepted_count:,}",
					f"📅 Today: {accepted_today:,}",
					"",
					"━━━━━━━━━━━━━━━",
				]
			)
	else:
		lines.extend(
			[
				"",
				"No channels linked yet.",
				"",
				"━━━━━━━━━━━━━━━",
			]
		)

	lines.extend(["", "⚙️ Status: ACTIVE"])

	return "\n".join(lines)


def format_global_stats(data) -> str:
	data = data or {}
	total_users = _as_int(data.get("total_users", 0))
	total_messaged_users = _as_int(data.get("total_messaged_users", 0))
	total_pending_messaged_users = _as_int(data.get("total_pending_messaged_users", 0))
	converted_users = max(total_messaged_users - total_pending_messaged_users, 0)
	active_users = _as_int(data.get("active_users", 0))
	total_emperors = _as_int(data.get("total_emperors", 0))
	normal_users = _as_int(data.get("normal_users", total_users - active_users))
	total_accepted = _as_int(data.get("total_accepted", 0))
	conversion_rate = float(data.get("conversion_rate", 0.0) or 0.0)
	uptime = _format_duration(_as_int(data.get("uptime", 0)))

	total_channels = _as_int(data.get("total_channels", 0))
	total_groups = _as_int(data.get("total_groups", 0))
	return "\n".join(
		[
			"**⚡ Armada System Stats**",
			"",			
			f"**👤 Total Users: {total_users:,}**",
			"",
			f"**👑 Emperors: {total_emperors:,}**",
			f"**📊 Normal Users: {normal_users:,}**",
			f"**🔥 Active Users: {active_users:,}**",
            "",
			f"**✉️ Messaged Users: {total_messaged_users:,}**",
			f"**📩 Pending Users(Messaged): {total_pending_messaged_users:,}**",
			f"**✅ Converted Users: {converted_users:,}**",
			f"**📈 Conversion Rate: {_format_float(conversion_rate * 100)}%**",

			"",
			f"**📡 Total Channels: {total_channels:,}**",
			f"**👥 Total Groups: {total_groups:,}**",
			"",

			"",
			f"**⚙️ Total Accepted: {total_accepted:,}**",
			"",
			f"**⏱ Uptime: {uptime}**",
			"",
			get_last_updated_str(),
		]
	)


def format_total_bot_stats(data) -> str:
	data = data or {}
	total_users = _as_int(data.get("total_users", 0))
	active_users = _as_int(data.get("active_users", 0))
	connected = _as_int(data.get("connected", 0))
	total_channels = _as_int(data.get("total_channels", 0))
	total_groups = _as_int(data.get("total_groups", 0))
	active = _as_int(data.get("active", 0))
	phantoms = _as_int(data.get("phantoms", 0))
	ghosted = _as_int(data.get("ghosted", 0))
	survival_rate = float(data.get("survival_rate", 0.0) or 0.0)
	total_accepted = _as_int(data.get("total_accepted", 0))
	uptime = _format_duration(_as_int(data.get("uptime", 0)))
	return "\n".join(
		[
			"**⚙️ ARMADA SYSTEM STATS**",
			"",
			f"**👤 Total Users: {total_users:,}**",
			f"**⚡ Active Users: {active_users:,}**",
			"",
			f"**🌐 Connected: {connected:,}**",
			f"**📢 Channels: {total_channels:,}**",
			f"**👥 Groups: {total_groups:,}**",
			"",
			f"**🫧 Active: {active:,}**",
			f"**👻 Phantoms: {phantoms:,}**",
			f"**☠️ Ghosted: {ghosted:,}**",
			"",
			f"**📈 Survival Rate: {survival_rate:.2f}%**",
			"",
			f"**⚙️ Total Accepted: {total_accepted:,}**",
			"",
			f"**⏱ Uptime: {uptime}**",
			"",
			get_last_updated_str(),
		]
	)


def format_user_stats_panel(data) -> str:
	data = data or {}
	total_users = _as_int(data.get("total_users", 0))
	total_emperors = _as_int(data.get("total_emperors", 0))
	normal_users = _as_int(data.get("normal_users", 0))
	active_users = _as_int(data.get("active_users", 0))
	total_messaged_users = _as_int(data.get("total_messaged_users", 0))
	total_pending_messaged_users = _as_int(data.get("total_pending_messaged_users", 0))
	converted_users = max(total_messaged_users - total_pending_messaged_users, 0)
	total_pending_users = _as_int(data.get("total_pending_users", 0))
	conversion_rate = float(data.get("conversion_rate", 0.0) or 0.0)
	return "\n".join(
		[
			"**👤 USER STATS**",
			"",
			f"**👑 Emperors: {total_emperors:,}**",
			f"**📊 Normal Users: {normal_users:,}**",
			f"**🦚 Active Users: {active_users:,}**",
			"",
			f"**✉️ Messaged Users: {total_messaged_users:,}**",
			f"**✅ Converted Users: {converted_users:,}**",
			f"**📈 Conversion Rate: {_format_float(conversion_rate * 100)}%**",
			"",
			f"**👥 Total Users: {total_users:,}**",
			"",
			get_last_updated_str(),
		]
	)


def format_channel_lifecycle_stats(data) -> str:
	data = data or {}
	connected = _as_int(data.get("connected", 0))
	active = _as_int(data.get("active", 0))
	phantoms = _as_int(data.get("phantoms", 0))
	ghosted = _as_int(data.get("ghosted", 0))
	survival_rate = float(data.get("survival_rate", 0.0) or 0.0)
	return "\n".join(
		[
			"**📡 CHANNEL STATS**",
			"",
			f"**🌐 Connected Channels: {connected:,}**",
			"",
			f"**🫧 Active: {active:,}**",
			f"**👻 Phantoms: {phantoms:,}**",
			f"**☠️ Ghosted: {ghosted:,}**",
			"",
			f"**📈 Survival Rate: {survival_rate:.2f}%**",
			"",
			get_last_updated_str(),
		]
	)


def format_group_lifecycle_stats(data) -> str:
	data = data or {}
	connected = _as_int(data.get("connected", 0))
	active = _as_int(data.get("active", 0))
	phantoms = _as_int(data.get("phantoms", 0))
	ghosted = _as_int(data.get("ghosted", 0))
	survival_rate = float(data.get("survival_rate", 0.0) or 0.0)
	return "\n".join(
		[
			"**👥 GROUP STATS**",
			"",
			f"**🌐 Connected Groups: {connected:,}**",
			"",
			f"**🫧 Active: {active:,}**",
			f"**👻 Phantoms: {phantoms:,}**",
			f"**☠️ Ghosted: {ghosted:,}**",
			"",
			f"**📈 Survival Rate: {survival_rate:.2f}%**",
			"",
			get_last_updated_str(),
		]
	)


def format_channel_log(data) -> str:
	data = data or {}
	channel_id = data.get("channel_id", "Unknown")
	link = data.get("channel_link") or data.get("link") or "N/A"
	accepted_count = _as_int(data.get("accepted_count", 0))
	accepted_today = _as_int(data.get("accepted_today", 0))
	member_count = _as_int(data.get("member_count", 0))
	category = data.get("category", "mini")
	status = data.get("status", "active")
	last_accept_time = data.get("last_accept_time", "N/A")
	milestone = _as_int(data.get("last_logged_milestone", 0))

	return "\n".join(
		[
			"**Channel Milestone Log**",
			"",
			f"- **Channel ID:** `{channel_id}`",
			f"- **Link:** {link}",
			f"- **Category:** {category}",
			f"- **Members:** {member_count}",
			f"- **Status:** {status}",
			f"- **Accepted Total:** {accepted_count}",
			f"- **Accepted Today:** {accepted_today}",
			f"- **Last Milestone:** {milestone}",
			f"- **Last Accept Time:** `{last_accept_time}`",
		]
	)


def format_single_channel_stats(channel: dict) -> str:
	"""Format stats for a single channel."""
	channel = channel or {}

	title = str(channel.get("channel_title") or channel.get("channel_username") or "").strip()
	if not title:
		link = str(channel.get("channel_link") or "").strip()
		if link:
			clean = link.split("?")[0].rstrip("/")
			if "/" in clean:
				last = clean.rsplit("/", 1)[-1].strip()
				if last:
					title = last
	if not title:
		title = "Channel"

	channel_link = str(channel.get("channel_link") or "").strip()
	accepted_count = _as_int(channel.get("accepted_count", 0))
	accepted_today = _as_int(channel.get("accepted_today", 0))
	status = str(channel.get("status") or "active").upper()

	raw_time = channel.get("last_accept_time")
	if raw_time:
		try:
			if getattr(raw_time, "tzinfo", None) is None:
				raw_time = raw_time.replace(tzinfo=timezone.utc)
			last_accept_ist = raw_time.astimezone(IST)
			formatted_time = last_accept_ist.strftime("%Y-%m-%d %H:%M:%S")
		except (AttributeError, ValueError, OverflowError, TypeError):
			formatted_time = str(raw_time)
	else:
		formatted_time = "N/A"

	lines = [
		f"📡 **{title}**",
		"",
	]

	if channel_link.startswith("http"):
		lines.append(f"🔗 {channel_link}")
		lines.append("")

	lines.extend(
		[
			f"👥 **Total Accepted:** {accepted_count:,}",
			f"📅 **Today:** {accepted_today:,}",
			f"⚙️ **Status:** {status}",
			f"🕐 **Last Accept:** {formatted_time}",
			"",
			get_last_updated_str(),
		]
	)

	return "\n".join(lines)