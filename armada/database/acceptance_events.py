from datetime import datetime, timezone


def _get_collection():
    from armada.__init__ import async_db

    # async_db isn't exported directly; import the collection via armada.__init__ variables
    from armada.__init__ import async_db as _adb  # type: ignore
    # create/access a dedicated collection
    return _adb['acceptance_events']


async def record_accept(channel_id: int, user_id: int, accepted_at: datetime | None = None) -> None:
    col = _get_collection()
    ts = accepted_at or datetime.now(timezone.utc)
    await col.insert_one({
        "channel_id": int(channel_id),
        "user_id": int(user_id),
        "accepted_at": ts,
    })


async def count_accepts_since(channel_id: int, since: datetime) -> int:
    col = _get_collection()
    query = {"channel_id": int(channel_id), "accepted_at": {"$gte": since}}
    return await col.count_documents(query)


async def count_total_accepts(channel_id: int) -> int:
    col = _get_collection()
    return await col.count_documents({"channel_id": int(channel_id)})
