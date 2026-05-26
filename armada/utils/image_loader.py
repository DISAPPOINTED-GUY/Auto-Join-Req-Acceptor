import os
import random
import logging
from typing import Optional

from armada.__init__ import bot

logger = logging.getLogger("armada.image_loader")

_IMAGE_PATHS: list[str] | None = None
_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png"}


def _load_image_paths() -> list[str]:
	global _IMAGE_PATHS
	if _IMAGE_PATHS is not None:
		return _IMAGE_PATHS

	# Prefer images from armada/resources/images relative to project root
	# Current file is armada/utils/image_loader.py, so resources is ../resources/images
	base = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
	images_dir = os.path.join(base, "resources", "images")

	paths: list[str] = []
	try:
		logger.info("[IMAGE] scanning_images dir=%s", images_dir)
		for name in os.listdir(images_dir):
			root, ext = os.path.splitext(name)
			if not root:
				continue
			if ext.lower() not in _IMAGE_EXTENSIONS:
				continue
			full_path = os.path.abspath(os.path.join(images_dir, name))
			if os.path.isfile(full_path):
				paths.append(full_path)
	except Exception:
		logger.info("[IMAGE] failed_scan dir=%s", images_dir, exc_info=True)
		paths = []

	_IMAGE_PATHS = paths
	return paths


def get_random_image_path() -> str:
	paths = _load_image_paths()
	if not paths:
		raise FileNotFoundError("No images available")
	choice = random.choice(paths)
	logger.info("[IMAGE] selected=%s path=%s", os.path.basename(choice), choice)
	return choice


async def send_image(client, chat_id: int | str, text: Optional[str] = None, reply_markup=None, parse_mode=None, caption_entities=None, entities=None):
	"""Attempt to send a photo from resources/images first, fall back to sending text.

	Keeps the same UI: sends photo with caption=text and reply_markup when possible.
	Logs selection and errors for debugging.
	"""
	if not bot.is_connected:
		logger.warning("[IMAGE] skipped send to chat=%s — bot is not connected", chat_id)
		return
	try:
		image_path = get_random_image_path()
	except FileNotFoundError:
		# No images available — just send text
		try:
			await client.send_message(chat_id, text or "", reply_markup=reply_markup, parse_mode=parse_mode, entities=entities)
		except Exception:
			logger.warning("[IMAGE_ERROR] chat=%s error=send_message_failed", chat_id, exc_info=True)
		return

	# Ensure string path
	if not isinstance(image_path, str):
		image_path = str(image_path)

	# Final existence check
	if not os.path.exists(image_path):
		logger.warning("[IMAGE_ERROR] chat=%s selected_missing path=%s", chat_id, image_path)
		try:
			await client.send_message(chat_id, text or "", reply_markup=reply_markup, parse_mode=parse_mode, entities=entities)
		except Exception:
			logger.warning("[IMAGE_ERROR] chat=%s error=send_message_failed", chat_id, exc_info=True)
		return

	try:
		await client.send_photo(chat_id=chat_id, photo=image_path, caption=text or "", reply_markup=reply_markup, parse_mode=parse_mode, caption_entities=caption_entities)
	except Exception:
		logger.warning("[IMAGE_ERROR] chat=%s error=send_photo_failed path=%s", chat_id, image_path, exc_info=True)
		try:
			await client.send_message(chat_id, text or "", reply_markup=reply_markup, parse_mode=parse_mode, entities=entities)
		except Exception:
			logger.warning("[IMAGE_ERROR] chat=%s error=send_message_failed_after_photo", chat_id, exc_info=True)