import os
import random


_IMAGE_PATHS: list[str] | None = None
_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png"}


def _load_image_paths() -> list[str]:
	global _IMAGE_PATHS
	if _IMAGE_PATHS is not None:
		return _IMAGE_PATHS

	images_dir = os.path.join(os.path.dirname(__file__), "images")
	paths: list[str] = []
	try:
		for name in os.listdir(images_dir):
			root, ext = os.path.splitext(name)
			if not root:
				continue
			if ext.lower() not in _IMAGE_EXTENSIONS:
				continue
			full_path = os.path.join(images_dir, name)
			if os.path.isfile(full_path):
				paths.append(full_path)
	except Exception:
		paths = []

	_IMAGE_PATHS = paths
	return paths


def get_random_image_path() -> str:
	paths = _load_image_paths()
	if not paths:
		raise FileNotFoundError("No images available")
	return random.choice(paths)
