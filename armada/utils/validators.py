def validate_channel_id(channel_id) -> bool:
	try:
		int(channel_id)
		return True
	except (TypeError, ValueError):
		return False


def validate_number_input(value) -> bool:
	try:
		int(value)
		return True
	except (TypeError, ValueError):
		return False


async def ensure_user_exists(user_id) -> bool:
	if not validate_number_input(user_id):
		return False

	from armada.database.users import add_user

	await add_user(int(user_id))
	return True
