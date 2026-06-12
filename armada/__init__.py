import os
import logging
import asyncio
from pathlib import Path
from dotenv import load_dotenv
from pyrogram import Client, filters
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from pymongo import MongoClient
from motor.motor_asyncio import AsyncIOMotorClient
import time
import datetime
from datetime import timezone
from typing import Any, Iterable
from pyrogram.enums import ChatType
from pyrogram.errors import (
 FloodWait,
 PeerIdInvalid
)

# Setup logging
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)

logger = logging.getLogger(__name__)

def _load_project_env_files() -> None:
    project_root = Path(__file__).resolve().parent.parent
    env_files = sorted(
        path for path in project_root.rglob("*.env")
        if path.is_file()
    )
    for env_file in env_files:
        load_dotenv(dotenv_path=env_file, override=True)


# Load every project .env file and allow it to override existing environment variables.
_load_project_env_files()
try:
    # Environment variables (fail fast if missing)
    required_envs = [
        "EMPERORS", "BOTTOKEN", "MONGO_URI", "API_ID", "API_HASH",
        "LOG_GRP_ID"   ]
    missing_envs = [env for env in required_envs if not os.getenv(env)]
    if missing_envs:
        logger.error(f"Missing required environment variables: {', '.join(missing_envs)}")
        raise RuntimeError(f"Missing required environment variables: {', '.join(missing_envs)}")

    EMPERORS = list(map(int, os.getenv("EMPERORS", "").split(",")))
    FORCE_SUB_CHANNELS = [
    int(value.strip()) for value in os.getenv("FORCE_SUB_CHANNELS", "").split(",") if value.strip()
]
    CLN = os.getenv("CLN", "")
    BOTTOKEN = os.getenv("BOTTOKEN")
    MONGO_URI = os.getenv("MONGO_URI")
    API_ID = int(os.getenv("API_ID"))
    API_HASH = os.getenv("API_HASH")
    LOG_GRP_ID = os.getenv("LOG_GRP_ID")
    
    # Convert LOG_GRP_ID to int if possible
    try:
        LOG_GRP_ID = int(LOG_GRP_ID)
        if not isinstance(LOG_GRP_ID, int):
            raise ValueError("LOG_GRP_ID must be int")
    except Exception as e:
        logger.warning(f"LOG_GRP_ID could not be converted to int: {e}")

    # MongoDB setup (single instance)
    try:
        mongo_client = MongoClient(MONGO_URI)
        db = mongo_client['bot_database']
        async_mongo_client = AsyncIOMotorClient(MONGO_URI)
        async_db = async_mongo_client['bot_database']
        stats_collection = db['stats']
        access_keys_collection = db['access_keys']
        user_state_collection = db['user_states']
        async_user_state_collection = async_db['user_states']
        users_collection = async_db['users']
        messaged_users_collection = async_db['messaged_users']
        pending_messaged_users_collection = async_db['pending_messaged_users']
        channel_notification_settings_collection = async_db['channel_notification_settings']
        active_users_collection = async_db['active_users']
        channels_collection = async_db['channels']
        system_collection = async_db['system']
        pending_channels_collection = async_db['pending_channels']
        pending_paused_collection = async_db['pending_paused']
        broadcast_state_collection = async_db['broadcast_state']
        dm_dedupe_collection = async_db['dm_dedupe']
        logger.info("Connected to MongoDB successfully.")
    except Exception as e:
        logger.error(f"Failed to connect to MongoDB: {e}", exc_info=True)
        raise

    # Pyrogram Client
    bot = Client("armada", bot_token=BOTTOKEN, api_id=API_ID, api_hash=API_HASH)

except Exception as e:
    logger.critical(f"Fatal error during bot initialization: {e}", exc_info=True)
    import sys
    sys.exit(1)
