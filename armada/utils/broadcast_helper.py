from typing import Any, Iterable

from armada.__init__ import FloodWait, asyncio, active_users_collection, channels_collection, logger
from armada.database.users import users_collection


def _extract_user_id(user: Any) -> int | None:
	if isinstance(user, int):
		return user
	if isinstance(user, dict):
		user_id = user.get("user_id")
		if user_id is None:
			return None
		try:
			return int(user_id)
		except (TypeError, ValueError):
			return None
	return None


async def _send_broadcast_with_sender(client, users: Iterable[Any], sender, state=None) -> dict:
	success = 0
	failed = 0
	progress_callback = None
	stop_checker = None
	if isinstance(state, dict):
		progress_callback = state.get("progress_callback")
		stop_checker = state.get("stop_checker")
	if isinstance(state, dict):
		state["success"] = 0
		state["failed"] = 0
		if callable(progress_callback):
			await progress_callback(success, failed)

	for user in users:
		if state:
			if isinstance(state, dict) and state.get("stop"):
				break
			if hasattr(state, "is_set") and state.is_set():
				break
		if callable(stop_checker):
			if await stop_checker():
				break

		user_id = _extract_user_id(user)
		if user_id is None:
			failed += 1
			if isinstance(state, dict):
				state["failed"] = failed
			if callable(progress_callback):
				await progress_callback(success, failed)
			continue

		try:
			await sender(user_id)
			success += 1
			if isinstance(state, dict):
				state["success"] = success
			if callable(progress_callback):
				await progress_callback(success, failed)
		except FloodWait as e:
			wait_for = max(1, int(getattr(e, "value", 1) or 1))
			# Sleep in 1s increments so stop/paused flags (dict or DB stop_checker)
			# are observed during FloodWait without counting paused time against wait_for.
			slept = 0
			stopped_during_wait = False
			while slept < wait_for:
				if isinstance(state, dict) and state.get("stop"):
					stopped_during_wait = True
					break
				if hasattr(state, "is_set") and state.is_set():
					stopped_during_wait = True
					break
				if callable(stop_checker) and await stop_checker():
					stopped_during_wait = True
					break
				if isinstance(state, dict) and state.get("paused"):
					await asyncio.sleep(1)
					continue
				await asyncio.sleep(1)
				slept += 1
			if stopped_during_wait:
				break
			try:
				await sender(user_id)
				success += 1
				if isinstance(state, dict):
					state["success"] = success
				if callable(progress_callback):
					await progress_callback(success, failed)
			except Exception as retry_error:
				logger.warning("Broadcast retry failed for %s: %s", user_id, retry_error)
				failed += 1
				if isinstance(state, dict):
					state["failed"] = failed
				if callable(progress_callback):
					await progress_callback(success, failed)
		except Exception as send_error:
			logger.warning("Broadcast failed for %s: %s", user_id, send_error)
			failed += 1
			if isinstance(state, dict):
				state["failed"] = failed
			if callable(progress_callback):
				await progress_callback(success, failed)

	return {"success": success, "failed": failed}


async def send_broadcast(client, users: Iterable[Any], message, state=None) -> dict:
	async def _sender(user_id: int):
		await client.send_message(user_id, message)

	return await _send_broadcast_with_sender(client, users, _sender, state=state)


async def send_broadcast_from_message(
	client,
	users: Iterable[Any],
	from_chat_id: int,
	message_id: int,
	hide_forward: bool,
	state=None,
) -> dict:
	from_chat_id = int(from_chat_id)
	message_id = int(message_id)

	async def _sender(user_id: int):
		if hide_forward:
			await client.copy_message(user_id, from_chat_id, message_id)
		else:
			await client.forward_messages(user_id, from_chat_id, [message_id])

	return await _send_broadcast_with_sender(client, users, _sender, state=state)


async def send_active_broadcast(client, message, state=None) -> dict:
	user_docs = await active_users_collection.find(
		{},
		{"_id": 0, "user_id": 1},
	).to_list(length=None)
	return await send_broadcast(client, user_docs, message, state=state)


async def send_active_broadcast_from_message(
	client,
	from_chat_id: int,
	message_id: int,
	hide_forward: bool,
	state=None,
) -> dict:
	user_docs = await active_users_collection.find(
		{},
		{"_id": 0, "user_id": 1},
	).to_list(length=None)
	return await send_broadcast_from_message(client, user_docs, from_chat_id, message_id, hide_forward, state=state)


async def send_all_broadcast(client, message, state=None) -> dict:
	user_docs = await users_collection.find(
		{},
		{"_id": 0, "user_id": 1},
	).to_list(length=None)
	return await send_broadcast(client, user_docs, message, state=state)


async def send_all_broadcast_from_message(
	client,
	from_chat_id: int,
	message_id: int,
	hide_forward: bool,
	state=None,
) -> dict:
	user_docs = await users_collection.find(
		{},
		{"_id": 0, "user_id": 1},
	).to_list(length=None)
	return await send_broadcast_from_message(client, user_docs, from_chat_id, message_id, hide_forward, state=state)


async def send_normal_broadcast(client, message, state=None) -> dict:
	"""Broadcast to all registered users (alias for send_all_broadcast)."""
	user_docs = await users_collection.find(
		{},
		{"_id": 0, "user_id": 1},
	).to_list(length=None)
	return await send_broadcast(client, user_docs, message, state=state)


async def send_normal_broadcast_from_message(
	client,
	from_chat_id: int,
	message_id: int,
	hide_forward: bool,
	state=None,
) -> dict:
	user_docs = await users_collection.find(
		{},
		{"_id": 0, "user_id": 1},
	).to_list(length=None)
	return await send_broadcast_from_message(client, user_docs, from_chat_id, message_id, hide_forward, state=state)


async def send_channels_active_broadcast(client, message, state=None) -> dict:
	"""Broadcast to users who own at least one channel/group in the channels collection."""
	active_ids = await channels_collection.distinct("owner_id")
	user_docs = await users_collection.find(
		{"user_id": {"$in": active_ids}},
		{"_id": 0, "user_id": 1},
	).to_list(length=None)
	return await send_broadcast(client, user_docs, message, state=state)


async def send_channels_active_broadcast_from_message(
	client,
	from_chat_id: int,
	message_id: int,
	hide_forward: bool,
	state=None,
) -> dict:
	"""Broadcast to users who own at least one channel/group in the channels collection."""
	active_ids = await channels_collection.distinct("owner_id")
	user_docs = await users_collection.find(
		{"user_id": {"$in": active_ids}},
		{"_id": 0, "user_id": 1},
	).to_list(length=None)
	return await send_broadcast_from_message(client, user_docs, from_chat_id, message_id, hide_forward, state=state)


async def send_targeted_broadcast(client, target_user_id: int, message, state=None) -> dict:
	"""Broadcast to a single targeted user by user_id."""
	return await send_broadcast(client, [{"user_id": target_user_id}], message, state=state)


async def send_targeted_broadcast_from_message(
	client,
	target_user_id: int,
	from_chat_id: int,
	message_id: int,
	hide_forward: bool,
	state=None,
) -> dict:
	"""Broadcast to a single targeted user by user_id."""
	return await send_broadcast_from_message(
		client,
		[{"user_id": target_user_id}],
		from_chat_id,
		message_id,
		hide_forward,
		state=state,
	)


async def stop_broadcast(state: Any) -> bool:
	if state is None:
		return False

	if isinstance(state, asyncio.Event):
		state.set()
		return True

	if hasattr(state, "set") and callable(getattr(state, "set")):
		state.set()
		return True

	if isinstance(state, dict):
		lock = state.get("lock")
		if isinstance(lock, asyncio.Lock):
			async with lock:
				state["stop"] = True
				return True

		state["stop"] = True
		return True

	if hasattr(state, "stop"):
		setattr(state, "stop", True)
		return True

	return False

