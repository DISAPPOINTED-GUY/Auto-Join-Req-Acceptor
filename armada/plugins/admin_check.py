from armada.utils.channel_utils import is_bot_admin
from armada.resources.texts.others import  *


async def ensure_bot_admin(client, channel_id, message=None, notify_user: bool = True) -> bool:
	"""Return True when bot is admin in the channel; otherwise notify and return False."""
	is_admin = await is_bot_admin(client, channel_id)
	if is_admin:
		return True

	if notify_user and message is not None:
		reply_fn = getattr(message, "reply", None)
		if callable(reply_fn):
			await reply_fn(BOT_ADMIN_REQUIRED_TEXT)

	return False
