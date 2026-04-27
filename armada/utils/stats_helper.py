from datetime import datetime, timezone

from armada.__init__ import EMPERORS
from armada.database.active_users import active_users_collection, get_user_channels
from armada.database.channels import channels_collection
from armada.database.messaged_users import get_total_messaged_users
from armada.database.system import get_stats
from armada.database.users import users_collection


async def get_user_stats(user_id: int) -> dict:
	channels = await get_user_channels(user_id)
	total_channels = len(channels)
	total_accepted = sum(int(channel.get("accepted_count", 0)) for channel in channels)
	accepted_today = {
		channel.get("channel_link"): int(channel.get("accepted_today", 0))
		for channel in channels
	}
	return {
		"total_channels": total_channels,
		"total_accepted": total_accepted,
		"accepted_today": accepted_today,
		"channels": channels,
	}


async def get_active_users_count() -> int:
	return await active_users_collection.count_documents({})


async def _get_channel_type_counts() -> tuple[int, int]:
	try:
		channels = await channels_collection.find(
			{},
			{"_id": 0, "chat_type": 1, "type": 1},
		).to_list(length=None)

		total_channels = 0
		total_groups = 0
		for doc in channels:
			chat_type = str(doc.get("chat_type") or doc.get("type") or "channel").lower()
			if chat_type in {"group", "supergroup"}:
				total_groups += 1
			else:
				total_channels += 1

		return total_channels, total_groups
	except Exception:
		return 0, 0


async def get_global_stats() -> dict:
	system_stats = await get_stats()
	channel_counts = await _get_channel_type_counts()
	uptime_start = system_stats.get("uptime_start")
	uptime_seconds = 0
	if uptime_start:
		if getattr(uptime_start, "tzinfo", None) is None:
			uptime_start = uptime_start.replace(tzinfo=timezone.utc)
		uptime_seconds = int((datetime.now(timezone.utc) - uptime_start).total_seconds())
		uptime_seconds = max(0, uptime_seconds)

	total_users = await users_collection.count_documents({})
	total_pending_messaged = await get_total_messaged_users()
	total_active_users = await get_active_users_count()
	total_emperors = len({int(user_id) for user_id in EMPERORS})
	normal_users = total_users - total_active_users
	conversion_rate = 0.0
	if total_users + total_pending_messaged > 0:
		conversion_rate = total_users / float(total_users + total_pending_messaged)

	return {
		"total_users": int(total_users),
		"total_pending_messaged": int(total_pending_messaged),
		"total_active_users": int(total_active_users),
		"total_emperors": int(total_emperors),
		"normal_users": int(normal_users),
		"conversion_rate": float(conversion_rate),
		"active_users": int(total_active_users),
		"total_channels": int(channel_counts[0]),
		"total_groups": int(channel_counts[1]),
		"total_accepted": int(system_stats.get("total_accepted", 0)),
		"uptime": int(uptime_seconds),
	}
