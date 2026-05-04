from armada.__init__ import system_collection
from datetime import datetime,timezone



SYSTEM_DOC_ID = "global_system"


async def init_system() -> None:
	await system_collection.update_one(
		{"_id": SYSTEM_DOC_ID},
		{
			"$setOnInsert": {
				"total_accepted": 0,
				"total_users": 0,
				"total_channels": 0,
				"total_groups": 0,
				"uptime_start": datetime.now(timezone.utc),
			}
		},
		upsert=True,
	)


async def increment_total_accepted() -> None:
	await init_system()
	await system_collection.update_one(
		{"_id": SYSTEM_DOC_ID},
		{"$inc": {"total_accepted": 1}},
		upsert=False,
	)


async def increment_total_accepted_by(count: int) -> None:
	await init_system()
	await system_collection.update_one(
		{"_id": SYSTEM_DOC_ID},
		{"$inc": {"total_accepted": int(count)}},
		upsert=False,
	)


async def increment_total_users() -> None:
	await init_system()
	await system_collection.update_one(
		{"_id": SYSTEM_DOC_ID},
		{"$inc": {"total_users": 1}},
		upsert=False,
	)


async def increment_total_channels() -> None:
	await init_system()
	await system_collection.update_one(
		{"_id": SYSTEM_DOC_ID},
		{"$inc": {"total_channels": 1}},
		upsert=False,
	)


async def decrement_total_channels() -> None:
	await init_system()
	await system_collection.update_one(
		{"_id": SYSTEM_DOC_ID},
		{"$inc": {"total_channels": -1}},
		upsert=False,
	)


async def increment_total_groups() -> None:
	await init_system()
	await system_collection.update_one(
		{"_id": SYSTEM_DOC_ID},
		{"$inc": {"total_groups": 1}},
		upsert=False,
	)


async def decrement_total_groups() -> None:
	await init_system()
	await system_collection.update_one(
		{"_id": SYSTEM_DOC_ID},
		{"$inc": {"total_groups": -1}},
		upsert=False,
	)


async def get_stats():
	await init_system()
	doc = await system_collection.find_one({"_id": SYSTEM_DOC_ID}, {"_id": 0})
	if not doc:
		return {
			"total_accepted": 0,
			"total_users": 0,
			"total_channels": 0,
			"total_groups": 0,
			"uptime_start": None,
		}
	return doc
