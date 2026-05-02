from armada.__init__ import users_collection
from datetime import datetime, timezone

_index_ready = False


async def _ensure_users_index() -> None:
  global _index_ready
  if _index_ready:
    return

  await users_collection.create_index("user_id", unique=True)
  _index_ready = True


async def add_user(user_id: int) -> bool:
  """Upsert user record and return True if this is a brand-new user."""
  await _ensure_users_index()
  now = datetime.now(timezone.utc)
  result = await users_collection.update_one(
    {"user_id": int(user_id)},
    {
      "$setOnInsert": {
        "user_id": int(user_id),
        "first_seen": now,
      },
      "$set": {
        "last_active": now,
      },
    },
    upsert=True,
  )
  return result.upserted_id is not None


async def update_last_active(user_id: int) -> None:
  await _ensure_users_index()
  await users_collection.update_one(
    {"user_id": int(user_id)},
    {"$set": {"last_active": datetime.now(timezone.utc)}},
    upsert=False,
  )


async def get_total_users() -> int:
  await _ensure_users_index()
  return await users_collection.count_documents({})
