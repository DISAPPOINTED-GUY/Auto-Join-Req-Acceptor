import importlib
import logging
import os


logger = logging.getLogger(__name__)


def import_modules_from_dir(directory: str, package: str) -> list[str]:
	dir_path = os.path.join(os.path.dirname(__file__), directory)
	if not os.path.isdir(dir_path):
		logger.warning(f"Directory not found: {dir_path}")
		return []

	imported_modules = []
	filenames = sorted(
		f for f in os.listdir(dir_path)
		if f.endswith(".py") and not f.startswith("__")
	)
	for filename in filenames:
		module_name = filename[:-3]
		full_module = f"{package}.{module_name}"
		try:
			logger.info(f"Importing {full_module} ...")
			importlib.import_module(full_module)
			imported_modules.append(full_module)
			logger.info(f"Successfully imported {full_module}")
		except Exception as e:
			logger.error(f"Failed to import {full_module}: {e}", exc_info=True)

	return imported_modules


def load_modules() -> list[str]:
	imported_modules = []
	imported_modules.extend(import_modules_from_dir("resources", "armada.resources"))
	imported_modules.extend(import_modules_from_dir("database", "armada.database"))
	imported_modules.extend(import_modules_from_dir("utils", "armada.utils"))
	imported_modules.extend(import_modules_from_dir("plugins", "armada.plugins"))
	return imported_modules
