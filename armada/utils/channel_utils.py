from armada.__init__ import logger
from armada.database.channels import channels_collection


def _parse_channel_ref(input_str) -> int | str:
	if isinstance(input_str, int):
		return int(input_str)

	text = str(input_str or "").strip()
	if not text:
		raise ValueError("⚠️ Invalid operational channel.")

	text_no_space = text.strip()
	if text_no_space.lstrip("-").isdigit():
		try:
			return int(text_no_space)
		except (TypeError, ValueError):
			raise ValueError("⚠️ Invalid operational channel.")

	if text_no_space.startswith("@"):
		username = text_no_space[1:].strip()
		if not username:
			raise ValueError("⚠️ Invalid operational channel.")
		return username

	lowered = text_no_space.lower()
	if "t.me/" in lowered:
		idx = lowered.find("t.me/")
		after = text_no_space[idx + len("t.me/"):]
		after = after.split("?", 1)[0].split("#", 1)[0].strip("/")
		if not after:
			raise ValueError("⚠️ Invalid operational channel.")
		if after.startswith("+"):
			invite = after[1:].strip("/")
			if not invite:
				raise ValueError("⚠️ Invalid operational channel.")
			return f"+{invite}"
		if after.startswith("joinchat/"):
			invite = after[len("joinchat/"):].strip("/")
			if not invite:
				raise ValueError("⚠️ Invalid operational channel.")
			return f"+{invite}"
		username = after.split("/", 1)[0].strip()
		if not username:
			raise ValueError("⚠️ Invalid operational channel.")
		return username

	raise ValueError("⚠️ Invalid operational channel.")


def classify_channel(member_count) -> str:
	try:
		count = int(member_count)
	except (TypeError, ValueError):
		count = 0

	if count >= 100000:
		return "elite"
	if count >= 30000:
		return "huge"
	if count >= 5000:
		return "big"
	if count >= 1000:
		return "mid"
	return "mini"


def _is_link_like_name(value) -> bool:
	text = str(value or "").strip()
	if not text:
		return False

	lowered = text.lower()
	if lowered.startswith("http://") or lowered.startswith("https://"):
		return True
	if lowered.startswith("t.me/") or "t.me/" in lowered:
		return True
	if lowered.startswith("@"): 
		return True
	if lowered.lstrip("-").isdigit():
		return True
	return False


def _status_text(member) -> str:
	raw = getattr(member, "status", None)
	value = getattr(raw, "value", raw)
	return str(value or "").lower()


async def is_bot_admin(client, channel_id) -> bool:
	try:
		me = await client.get_me()
		member = await client.get_chat_member(channel_id, me.id)
		status = _status_text(member)
		return status in {"administrator", "owner", "creator"}
	except Exception as exc:
		logger.warning("Failed to verify bot admin status in %s: %s", channel_id, exc)
		return False


async def get_channel_member_count(client, channel_id) -> int:
	try:
		chat = await client.get_chat(channel_id)
		member_count = getattr(chat, "members_count", None)
		if member_count is None:
			return 0
		return int(member_count)
	except Exception as exc:
		logger.warning("Failed to fetch member count for %s: %s", channel_id, exc)
		return 0


async def get_channel_name(client, channel_id: int, fallback_name: str | None = None) -> str:
	# Step 1: return fallback if valid
	if fallback_name and str(fallback_name).strip() and not _is_link_like_name(fallback_name):
		return str(fallback_name).strip()

	# Step 2: fetch from Telegram
	try:
		chat = await client.get_chat(channel_id)
		name = chat.title or chat.username

		if name:
			return name

	except Exception:
		pass

	# Step 3: final fallback — do not return raw IDs or links, use a generic label
	return "Channel"


async def cache_channel_title_if_missing(client, owner_id: int, channel_id: int, fallback_name: str | None = None) -> str:
	if fallback_name and str(fallback_name).strip() and not _is_link_like_name(fallback_name):
		name = str(fallback_name).strip()
		try:
			from armada.__init__ import active_users_collection

			await active_users_collection.update_one(
				{"user_id": int(owner_id), "channels.channel_id": int(channel_id)},
				{"$set": {"channels.$.channel_title": name}},
				upsert=False,
			)
			await channels_collection.update_one(
				{"channel_id": int(channel_id)},
				{"$set": {"channel_title": name}},
				upsert=False,
			)
		except Exception:
			pass
		return name

	try:
		chat = await client.get_chat(channel_id)
		title = getattr(chat, "title", None)
		username = getattr(chat, "username", None)

		# Prefer human-readable title; fallback to username (@username) if title missing
		if title and str(title).strip():
			name = str(title).strip()
			username_val = username or None
		elif username and str(username).strip():
			# Use @username as a readable fallback
			name = f"@{str(username).strip()}"
			username_val = str(username).strip()
		else:
			return "Channel"

		from armada.__init__ import active_users_collection

		# Update active_users collection channel title if missing
		try:
			await active_users_collection.update_one(
				{"user_id": int(owner_id), "channels.channel_id": int(channel_id)},
				{
					"$set": {
						"channels.$.channel_title": name,
					}
				},
				upsert=False,
			)
		except Exception:
			pass

		# Update channels collection: set both title and username fields when available
		update_fields = {"channel_title": name}
		if username and str(username).strip():
			update_fields["channel_username"] = str(username).strip()

		try:
			await channels_collection.update_one(
				{"channel_id": int(channel_id)},
				{"$set": update_fields},
				upsert=False,
			)
		except Exception:
			pass

		return name
	except Exception:
		return "Channel"


async def can_control_channel(user_id: int, channel_id: int) -> tuple[bool, str]:
	"""
	Check if user can control a channel.
	
	Returns:
		(allowed: bool, reason: str) where reason explains denial or "OK"
	"""
	try:
		channel_id_int = int(channel_id)
		user_id_int = int(user_id)
	except (TypeError, ValueError):
		logger.warning("Type conversion failed: user_id=%s, channel_id=%s", user_id, channel_id)
		return False, "Invalid user or channel ID"

	try:
		from armada.__init__ import EMPERORS
		
		# Check if user is emperor - emperors can control any channel
		if user_id_int in EMPERORS:
			logger.info("Emperor %s controls channel %s", user_id_int, channel_id_int)
			return True, "OK"

		# Non-emperor: check if they own the channel
		channel_doc = await channels_collection.find_one(
			{"channel_id": channel_id_int},
			{"_id": 0, "owner_id": 1, "channel_title": 1},
		)
		
		if not channel_doc:
			logger.warning("Channel not found: user_id=%s, channel_id=%s", user_id_int, channel_id_int)
			return False, "Channel not registered"

		owner_id = channel_doc.get("owner_id")
		if owner_id is None:
			logger.warning("Channel has no owner: user_id=%s, channel_id=%s", user_id_int, channel_id_int)
			return False, "Channel has no owner"
		
		owner_id_int = int(owner_id)
		channel_title = channel_doc.get("channel_title", str(channel_id_int))
		
		if owner_id_int == user_id_int:
			logger.info("Owner %s controls channel %s (%s)", user_id_int, channel_id_int, channel_title)
			return True, "OK"
		
		logger.warning(
			"Permission denied: user_id=%s (owner_id=%s), channel_id=%s (%s)",
			user_id_int, owner_id_int, channel_id_int, channel_title
		)
		return False, "You don't own this channel"
		
	except Exception as exc:
		logger.error("Failed to check channel control for user_id=%s, channel_id=%s: %s", user_id, channel_id, exc, exc_info=True)
		return False, "Permission check failed"


async def resolve_channel(client, input_str: str) -> int:
	try:
		ref = _parse_channel_ref(input_str)
	except ValueError:
		raise

	try:
		chat = await client.get_chat(ref)
		chat_id = int(getattr(chat, "id", 0))
		if not chat_id:
			raise ValueError("Channel not found")
		me = await client.get_me()
		member = await client.get_chat_member(chat_id, int(me.id))
		status = _status_text(member)
		if status in {"left", "kicked"}:
			raise ValueError("Bot not in channel")
		return chat_id
	except ValueError:
		raise
	except Exception as exc:
		raise ValueError("Channel not found") from exc


async def get_user_channels(user_id: int) -> list[int]:
	try:
		cursor = channels_collection.find({"owner_id": int(user_id)}, {"_id": 0, "channel_id": 1})
		docs = await cursor.to_list(length=None)
		channel_ids = []
		for doc in docs or []:
			value = doc.get("channel_id")
			if value is None:
				continue
			try:
				channel_ids.append(int(value))
			except (TypeError, ValueError):
				continue
		return channel_ids
	except Exception as exc:
		logger.warning("Failed to load channels for %s: %s", user_id, exc)
		return []


async def resolve_owner_id(channel_id: int) -> int | None:
	"""
	Resolve the owner_id for a channel using database lookup.
	
	Strategy:
	1. Query channels collection for owner_id (primary source)
	2. Fallback: Search active_users collection for user with this channel_id
	3. Return owner_id or None if not found
	
	Args:
		channel_id: The channel ID to resolve owner for
		
	Returns:
		owner_id (int) if found, None otherwise
	"""
	try:
		channel_id_int = int(channel_id)
	except (TypeError, ValueError):
		logger.warning("[PAUSE_PING] resolve_owner action=failed reason=invalid_channel_id channel=%s", channel_id)
		return None

	try:
		# Step A: Query channels collection
		channel_doc = await channels_collection.find_one(
			{"channel_id": channel_id_int},
			{"_id": 0, "owner_id": 1},
		)
		
		# Step B: If found, return owner_id
		if channel_doc and channel_doc.get("owner_id") is not None:
			owner_id = int(channel_doc["owner_id"])
			logger.info("[PAUSE_PING] resolve_owner channel=%s source=channels owner=%s", channel_id_int, owner_id)
			return owner_id
		
		# Step C: Fallback - search active_users collection
		from armada.__init__ import active_users_collection
		user_doc = await active_users_collection.find_one(
			{"channels": {"$elemMatch": {"channel_id": channel_id_int}}},
			{"_id": 0, "user_id": 1},
		)
		
		if user_doc and user_doc.get("user_id") is not None:
			owner_id = int(user_doc["user_id"])
			logger.info("[PAUSE_PING] resolve_owner channel=%s source=active_users owner=%s", channel_id_int, owner_id)
			return owner_id
		
		# Not found in either collection
		logger.warning("[PAUSE_PING] resolve_owner channel=%s action=failed reason=missing_owner_blocked", channel_id_int)
		return None
		
	except Exception as exc:
		logger.error("[PAUSE_PING] resolve_owner channel=%s action=failed exception=%s", channel_id_int, exc, exc_info=True)
		return None