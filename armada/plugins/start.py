from armada.__init__ import InlineKeyboardButton, InlineKeyboardMarkup, bot, filters
from armada.utils.access_gate import enforce_access
from armada.database.users import update_last_active
from armada.resources.others import *
from armada.utils.image_loader import get_random_image_path
from armada.utils.formatters import safe_caption




@bot.on_message(filters.command("start"))
async def start_command(client, message):
	if not await enforce_access(client, message):
		return

	user = getattr(message, "from_user", None)
	if not user:
		return

	await update_last_active(int(user.id))

	markup_keyboard=InlineKeyboardMarkup(
        [   
			[InlineKeyboardButton("➕ Add Me To Channel", url="https://t.me/Auto_Accept_Join_Requestsss_Bot?startchannel=Cyberlegends_Network&admin=invite_users+manage_chat")],
            [InlineKeyboardButton("➕ Add Me To Group", url="https://t.me/Auto_Accept_Join_Requestsss_Bot?startgroup=Cyberlegends_Network&admin=invite_users+manage_chat")],
        ]
            )
	
	try:
		await message.reply_photo(
			photo=get_random_image_path(),
			caption=safe_caption(START_TEXT),
			reply_markup=markup_keyboard,
		)
	except Exception:
		await message.reply(START_TEXT, reply_markup=markup_keyboard)
