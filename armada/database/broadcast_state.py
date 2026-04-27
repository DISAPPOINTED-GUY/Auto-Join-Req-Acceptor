from datetime import datetime, timezone

from armada.__init__ import broadcast_state_collection


BROADCAST_DOC_ID = "global_broadcast_state"


async def _ensure_doc() -> None:
	await broadcast_state_collection.update_one(
		{"_id": BROADCAST_DOC_ID},
		{
			"$setOnInsert": {
				"running": False,
				"stop": False,
				"sent": 0,
				"failed": 0,
				"updated_at": datetime.now(timezone.utc),
			}
		},
		upsert=True,
	)


async def get_broadcast_state() -> dict:
	await _ensure_doc()
	doc = await broadcast_state_collection.find_one({"_id": BROADCAST_DOC_ID}, {"_id": 0})
	if not doc:
		return {"running": False, "stop": False, "sent": 0, "failed": 0}
	return {
		"running": bool(doc.get("running", False)),
		"stop": bool(doc.get("stop", False)),
		"sent": int(doc.get("sent", 0)),
		"failed": int(doc.get("failed", 0)),
	}


async def start_broadcast() -> None:
	await _ensure_doc()
	await broadcast_state_collection.update_one(
		{"_id": BROADCAST_DOC_ID},
		{
			"$set": {
				"running": True,
				"stop": False,
				"sent": 0,
				"failed": 0,
				"updated_at": datetime.now(timezone.utc),
			}
		},
		upsert=False,
	)


async def update_broadcast_progress(sent: int, failed: int) -> None:
	await _ensure_doc()
	await broadcast_state_collection.update_one(
		{"_id": BROADCAST_DOC_ID},
		{
			"$set": {
				"sent": int(sent),
				"failed": int(failed),
				"updated_at": datetime.now(timezone.utc),
			}
		},
		upsert=False,
	)


async def set_broadcast_stop(stop: bool = True) -> None:
	await _ensure_doc()
	await broadcast_state_collection.update_one(
		{"_id": BROADCAST_DOC_ID},
		{
			"$set": {
				"stop": bool(stop),
				"updated_at": datetime.now(timezone.utc),
			}
		},
		upsert=False,
	)


async def finish_broadcast(sent: int, failed: int) -> None:
	await _ensure_doc()
	await broadcast_state_collection.update_one(
		{"_id": BROADCAST_DOC_ID},
		{
			"$set": {
				"running": False,
				"stop": False,
				"sent": int(sent),
				"failed": int(failed),
				"updated_at": datetime.now(timezone.utc),
			}
		},
		upsert=False,
	)
