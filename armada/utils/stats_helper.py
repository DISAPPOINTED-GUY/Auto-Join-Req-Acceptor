from armada.__init__ import active_users_collection
from armada.database.users import *
from armada.database.active_users import *
from armada.database.system import *
from datetime import datetime,timezone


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


async def get_global_stats() -> dict:
	system_stats = await get_stats()
	uptime_start = system_stats.get("uptime_start")
	uptime_seconds = 0
	if uptime_start:
		if getattr(uptime_start, "tzinfo", None) is None:
			uptime_start = uptime_start.replace(tzinfo=timezone.utc)
		uptime_seconds = int((datetime.now(timezone.utc) - uptime_start).total_seconds())
		uptime_seconds = max(0, uptime_seconds)

	return {
		"total_users": int(await get_total_users()),
		"active_users": int(await get_active_users_count()),
		"total_accepted": int(system_stats.get("total_accepted", 0)),
		"uptime": int(uptime_seconds),
	}
