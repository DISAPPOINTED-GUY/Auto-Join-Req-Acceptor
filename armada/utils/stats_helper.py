from datetime import datetime, timezone

from armada.__init__ import EMPERORS, active_users_collection, bot, channels_collection, users_collection
from armada.database.messaged_users import get_total_messaged_users
from armada.database.pending_messaged_users import get_total_pending_messaged_users
from armada.database.pending_paused import get_pending_users
from armada.database.system import get_stats 
from armada.database.user_channels import get_user_channels

_LIFECYCLE_ACTIVE = "active"
_LIFECYCLE_PHANTOM = "phantom"
_LIFECYCLE_GHOSTED = "ghosted"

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


async def _get_pending_users_count() -> int:
	try:
		channel_docs = await channels_collection.find({}, {"_id": 0, "channel_id": 1}).to_list(length=None)
		channel_ids = [int(doc.get("channel_id")) for doc in channel_docs if doc.get("channel_id") is not None]
		return sum(len(await get_pending_users(channel_id)) for channel_id in channel_ids)
	except Exception:
		return 0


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
	total_messaged_users = await get_total_messaged_users()
	total_pending_messaged_users = await get_total_pending_messaged_users()
	total_pending_users = await _get_pending_users_count()
	total_active_users = await get_active_users_count()
	total_emperors = len({int(user_id) for user_id in EMPERORS})
	normal_users = total_users - total_active_users
	conversion_rate = 0.0
	if total_messaged_users > 0:
		converted_messaged_users = max(total_messaged_users - total_pending_messaged_users, 0)
		conversion_rate = converted_messaged_users / float(total_messaged_users)

	return {
		"total_users": int(total_users),
		"total_messaged_users": int(total_messaged_users),
		"total_pending_messaged_users": int(total_pending_messaged_users),
		"total_pending_users": int(total_pending_users),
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


def _make_lifecycle_stats(state_counts: dict) -> dict:
	"""Derive connected/active/phantoms/ghosted/survival_rate from a state->count mapping."""
	active = int(state_counts.get(_LIFECYCLE_ACTIVE, 0))
	phantoms = int(state_counts.get(_LIFECYCLE_PHANTOM, 0))
	ghosted = int(state_counts.get(_LIFECYCLE_GHOSTED, 0))
	connected = active + phantoms + ghosted
	survival_rate = round((active / connected) * 100, 2) if connected > 0 else 0.0
	return {
		"connected": connected,
		"active": active,
		"phantoms": phantoms,
		"ghosted": ghosted,
		"survival_rate": survival_rate,
	}


async def _get_all_entity_lifecycle_stats() -> dict:
	"""Single aggregation returning lifecycle counts split by channel vs group type."""
	try:
		pipeline = [
			{
				"$group": {
					"_id": {
						"state": {"$ifNull": ["$lifecycle.state", _LIFECYCLE_ACTIVE]},
						"is_group": {
							"$cond": {
								"if": {"$in": ["$chat_type", ["group", "supergroup"]]},
								"then": True,
								"else": False,
							}
						},
					},
					"count": {"$sum": 1},
				}
			}
		]
		results = await channels_collection.aggregate(pipeline).to_list(length=None)

		chan_counts: dict = {_LIFECYCLE_ACTIVE: 0, _LIFECYCLE_PHANTOM: 0, _LIFECYCLE_GHOSTED: 0}
		grp_counts: dict = {_LIFECYCLE_ACTIVE: 0, _LIFECYCLE_PHANTOM: 0, _LIFECYCLE_GHOSTED: 0}

		for item in results:
			_id = item.get("_id") or {}
			state = str(_id.get("state") or _LIFECYCLE_ACTIVE).lower()
			if state not in {_LIFECYCLE_ACTIVE, _LIFECYCLE_PHANTOM, _LIFECYCLE_GHOSTED}:
				state = _LIFECYCLE_ACTIVE
			is_group = bool(_id.get("is_group"))
			count = int(item.get("count", 0))
			if is_group:
				grp_counts[state] = grp_counts.get(state, 0) + count
			else:
				chan_counts[state] = chan_counts.get(state, 0) + count

		channel_stats = _make_lifecycle_stats(chan_counts)
		group_stats = _make_lifecycle_stats(grp_counts)

		combined_counts = {
			_LIFECYCLE_ACTIVE: channel_stats["active"] + group_stats["active"],
			_LIFECYCLE_PHANTOM: channel_stats["phantoms"] + group_stats["phantoms"],
			_LIFECYCLE_GHOSTED: channel_stats["ghosted"] + group_stats["ghosted"],
		}
		combined_stats = _make_lifecycle_stats(combined_counts)

		return {
			"channels": channel_stats,
			"groups": group_stats,
			"combined": combined_stats,
		}
	except Exception:
		empty = {"connected": 0, "active": 0, "phantoms": 0, "ghosted": 0, "survival_rate": 0.0}
		return {"channels": dict(empty), "groups": dict(empty), "combined": dict(empty)}


async def get_channel_lifecycle_stats() -> dict:
	"""Lifecycle-aware counts for channels (non-group types)."""
	all_stats = await _get_all_entity_lifecycle_stats()
	return all_stats["channels"]


async def get_group_lifecycle_stats() -> dict:
	"""Lifecycle-aware counts for groups."""
	all_stats = await _get_all_entity_lifecycle_stats()
	return all_stats["groups"]


async def get_total_bot_stats() -> dict:
	"""Aggregate all data needed for the Total Bot Stats dashboard panel."""
	global_data = await get_global_stats()
	entity_stats = await _get_all_entity_lifecycle_stats()
	combined = entity_stats["combined"]
	chan = entity_stats["channels"]
	grp = entity_stats["groups"]
	return {
		"total_users": global_data["total_users"],
		"active_users": global_data["active_users"],
		"connected": combined["connected"],
		"total_channels": chan["connected"],
		"total_groups": grp["connected"],
		"active": combined["active"],
		"phantoms": combined["phantoms"],
		"ghosted": combined["ghosted"],
		"survival_rate": combined["survival_rate"],
		"total_accepted": global_data["total_accepted"],
		"uptime": global_data["uptime"],
	}
