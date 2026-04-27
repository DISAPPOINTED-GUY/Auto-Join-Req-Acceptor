from armada.__init__ import logger
from armada.database.active_users import remove_channel, remove_user_if_no_channels


async def cleanup_user_if_empty(user_id: int):
	try:
		await remove_user_if_no_channels(int(user_id))
	except Exception as exc:
		logger.warning("cleanup_user_if_empty failed for %s: %s", user_id, exc)


async def cleanup_on_admin_loss(user_id, channel_id):
	try:
		await remove_channel(int(user_id), int(channel_id))
		await cleanup_user_if_empty(int(user_id))
	except Exception as exc:
		logger.warning("cleanup_on_admin_loss failed for user %s channel %s: %s", user_id, channel_id, exc)
