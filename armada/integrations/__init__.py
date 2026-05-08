"""
Framework integrations for bot infrastructure.

This module exports integration handlers for supplemental frameworks (Aiogram, etc.)
that run alongside the primary Pyrogram infrastructure.
"""

from armada.integrations.aiogram_handler import (
	initialize_aiogram,
	start_aiogram_polling,
	stop_aiogram_polling,
	is_aiogram_running,
)

__all__ = [
	"initialize_aiogram",
	"start_aiogram_polling",
	"stop_aiogram_polling",
	"is_aiogram_running",
]
