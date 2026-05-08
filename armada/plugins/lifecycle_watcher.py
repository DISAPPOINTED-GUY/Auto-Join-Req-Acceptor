import asyncio

from armada.__init__ import bot, channels_collection, logger
from armada.utils.channel_reconcile import cleanup_channel_membership


_BOT_USER_ID: int | None = None
_BOT_USER_ID_LOCK = asyncio.Lock()


async def _get_bot_user_id(client) -> int | None:
	global _BOT_USER_ID
	async with _BOT_USER_ID_LOCK:
		if _BOT_USER_ID is not None:
			return _BOT_USER_ID
		try:
			me = await client.get_me()
			_BOT_USER_ID = int(me.id)
		except Exception:
			logger.warning("[LIFECYCLE] action=get_bot_user_id result=failed", exc_info=True)
			return None
		return _BOT_USER_ID


@bot.on_chat_member_updated()
async def lifecycle_watcher(client, update):
	chat = getattr(update, "chat", None)
	if not chat:
		return

	new_member = getattr(update, "new_chat_member", None)
	new_member_user = getattr(new_member, "user", None)
	member_user_id = getattr(new_member_user, "id", None)
	if member_user_id is not None:
		member_user_id = int(member_user_id)
	bot_user_id = await _get_bot_user_id(client)
	if not bot_user_id or member_user_id is None or member_user_id != bot_user_id:
		return

	channel_id = int(getattr(chat, "id", 0) or 0)
	old_member = getattr(update, "old_chat_member", None)
	old_status = str(getattr(old_member, "status", "") or "").lower()
	new_status = str(getattr(new_member, "status", "") or "").lower()

	admin_statuses = {"administrator", "creator", "owner"}

	# Bot added or promoted: do nothing. Registration is handled by the join flow.
	if new_status in admin_statuses:
		return

	# Only react to removals or demotions.
	should_cleanup = new_status in {"kicked", "left"} or (old_status in admin_statuses and new_status not in admin_statuses)
	if not should_cleanup:
		return

	# ⚡ IMMEDIATE LOGGING: Bot status change detected
	action_type = "removal" if new_status in {"kicked", "left"} else "demotion"
	logger.warning(
		"[LIFECYCLE] channel=%s action=%s old_status=%s new_status=%s result=detected_immediately",
		channel_id,
		action_type,
		old_status,
		new_status,
	)

	channel_doc = await channels_collection.find_one(
		{"channel_id": channel_id},
		{"_id": 0},
	)

	owner_id = (channel_doc or {}).get("owner_id")

	try:
		await cleanup_channel_membership(
			client,
			channel_id,
			owner_id=owner_id,
			channel_doc=channel_doc,
			chat=chat,
			notify_owner=True,
			notify_owner_first=True,
			notification_reason="Auto-accept is now disabled. Re-add the bot with admin rights to resume.",
		)
		logger.info(
			"[LIFECYCLE] channel=%s action=%s owner=%s result=success",
			channel_id,
			action_type,
			owner_id,
		)
	except Exception:
		logger.error(
			"[LIFECYCLE] channel=%s action=%s result=failed",
			channel_id,
			action_type,
			exc_info=True,
		)
		return

	# On demotion (admin -> non-admin), bot still remains in chat as member.
	# Explicitly leave so ownership/control lists don't retain a non-admin chat.
	if old_status in admin_statuses and new_status not in {"kicked", "left"}:
		try:
			await client.leave_chat(channel_id)
		except Exception:
			pass
