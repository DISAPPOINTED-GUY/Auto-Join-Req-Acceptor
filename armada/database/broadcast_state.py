from datetime import datetime, timezone


BROADCAST_DOC_ID = "global_broadcast_state"


def _get_collection():
	from armada.__init__ import broadcast_state_collection

	return broadcast_state_collection


async def _ensure_doc() -> None:
	broadcast_state_collection = _get_collection()
	await broadcast_state_collection.update_one(
		{"_id": BROADCAST_DOC_ID},
		{
			"$setOnInsert": {
				"running": False,
				"stop": False,
				"paused": False,
				"sent": 0,
				"failed": 0,
				"total": 0,
				"panel_chat_id": None,
				"panel_message_id": None,
				"started_at": None,
				"updated_at": datetime.now(timezone.utc),
			}
		},
		upsert=True,
	)


async def get_broadcast_state() -> dict:
	await _ensure_doc()
	broadcast_state_collection = _get_collection()
	doc = await broadcast_state_collection.find_one({"_id": BROADCAST_DOC_ID}, {"_id": 0})
	if not doc:
		return {"running": False, "stop": False, "paused": False, "sent": 0, "failed": 0, "total": 0}
	return {
		"running": bool(doc.get("running", False)),
		"stop": bool(doc.get("stop", False)),
		"paused": bool(doc.get("paused", False)),
		"sent": int(doc.get("sent", 0)),
		"failed": int(doc.get("failed", 0)),
		"total": int(doc.get("total", 0)),
		"panel_chat_id": doc.get("panel_chat_id"),
		"panel_message_id": doc.get("panel_message_id"),
		"started_at": doc.get("started_at"),
		"updated_at": doc.get("updated_at"),
	}


async def start_broadcast() -> None:
	await _ensure_doc()
	broadcast_state_collection = _get_collection()
	await broadcast_state_collection.update_one(
		{"_id": BROADCAST_DOC_ID},
		{
			"$set": {
				"running": True,
				"stop": False,
				"paused": False,
				"sent": 0,
				"failed": 0,
				"total": 0,
				"panel_chat_id": None,
				"panel_message_id": None,
				"started_at": datetime.now(timezone.utc),
				"updated_at": datetime.now(timezone.utc),
			}
		},
		upsert=False,
	)


async def update_broadcast_progress(sent: int, failed: int) -> None:
	await _ensure_doc()
	broadcast_state_collection = _get_collection()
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


async def set_broadcast_paused(paused: bool) -> None:
	await _ensure_doc()
	broadcast_state_collection = _get_collection()
	await broadcast_state_collection.update_one(
		{"_id": BROADCAST_DOC_ID},
		{"$set": {"paused": bool(paused), "updated_at": datetime.now(timezone.utc)}},
		upsert=False,
	)


async def set_broadcast_panel(chat_id: int | None, message_id: int | None) -> None:
	await _ensure_doc()
	broadcast_state_collection = _get_collection()
	await broadcast_state_collection.update_one(
		{"_id": BROADCAST_DOC_ID},
		{"$set": {"panel_chat_id": chat_id, "panel_message_id": message_id, "updated_at": datetime.now(timezone.utc)}},
		upsert=False,
	)


async def set_broadcast_total(total: int) -> None:
	await _ensure_doc()
	broadcast_state_collection = _get_collection()
	await broadcast_state_collection.update_one(
		{"_id": BROADCAST_DOC_ID},
		{"$set": {"total": int(total), "updated_at": datetime.now(timezone.utc)}},
		upsert=False,
	)


async def set_broadcast_stop(stop: bool = True) -> None:
	await _ensure_doc()
	broadcast_state_collection = _get_collection()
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
	broadcast_state_collection = _get_collection()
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
