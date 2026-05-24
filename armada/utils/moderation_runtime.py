import asyncio
import os
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone

from pyrogram import Client
from pyrogram.errors import ChatAdminRequired, FloodWait, UserAlreadyParticipant, UserNotParticipant
from pyrogram.types import ChatPrivileges, InlineKeyboardButton, InlineKeyboardMarkup

from armada.__init__ import API_HASH, API_ID, active_users_collection, bot, logger, users_collection
from armada.database.channels import increment_channel_accept_count, increment_channel_accept_count_by, resolve_operational_invite_link
from armada.database.messaged_users import add_messaged_user, is_messaged_user
from armada.database.pending_paused import remove_pending_user
from armada.database.pending_messaged_users import add_pending_messaged_user, is_pending_messaged_user
from armada.database.system import increment_total_accepted, increment_total_accepted_by
from armada.database.active_users import increment_accept, increment_accept_by
from armada.utils.channel_logger import check_and_log_milestone
from armada.plugins.start import send_start_ui
from armada.utils.message_safe import safe_send_message


@dataclass
class WorkerHandle:
	index: int
	client: Client
	user_id: int
	username: str | None = None
	unavailable_until: float = 0.0
	prepared_channels: set[int] = field(default_factory=set)


@dataclass
class ModerationTask:
	task_id: str
	user_id: int
	channel_id: int
	channel_name: str
	mode: str
	requested: int | None
	progress_chat_id: int
	progress_message_id: int
	total: int
	accepted: int = 0
	failed: int = 0
	paused: bool = False
	cancelled: bool = False
	completed: bool = False
	last_update_at: float = field(default_factory=time.time)
	resume_event: asyncio.Event = field(default_factory=asyncio.Event)
	runner: asyncio.Task | None = None
	workers_used: set[int] = field(default_factory=set)
	started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
	error_message: str | None = None


@dataclass
class OnboardingSnapshot:
	user_id: int
	first_name: str | None = None
	username: str | None = None
	full_name: str | None = None
	invite_link: str | None = None
	invite_name: str | None = None


@dataclass
class OnboardingJob:
	user_id: int
	channel_id: int
	channel_name: str
	snapshot: OnboardingSnapshot
	retries: int = 0
	retry_at: float = 0.0


@dataclass
class ReplayThrottleState:
	current_delay: float = 0.10
	min_delay: float = 0.07
	max_delay: float = 0.25
	success_streak: int = 0
	pressure_events: int = 0
	floodwait_events: int = 0
	processed: int = 0
	started_at: float = field(default_factory=time.time)

	def record_success(self) -> None:
		self.processed += 1
		self.success_streak += 1
		if self.success_streak >= 4 and self.current_delay > self.min_delay:
			self.current_delay = max(self.min_delay, self.current_delay - 0.01)
			self.success_streak = 0

	def record_pressure(self, *, floodwait_seconds: int | None = None) -> None:
		self.processed += 1
		self.success_streak = 0
		self.pressure_events += 1
		if floodwait_seconds is not None:
			self.floodwait_events += 1
			backoff = min(self.max_delay, max(self.current_delay * 1.6, float(floodwait_seconds) / 10.0))
		else:
			backoff = min(self.max_delay, max(self.current_delay * 1.25, self.current_delay + 0.03))
		self.current_delay = max(self.current_delay, backoff)

	def log_state(self, *, channel_id: int, total: int) -> None:
		elapsed = max(time.time() - self.started_at, 0.001)
		throughput = self.processed / elapsed
		logger.info(
			"[MTProto] channel=%s action=bulk_onboarding_pace processed=%s total=%s delay=%.3f throughput=%.2f pressure=%s floodwaits=%s",
			channel_id,
			self.processed,
			total,
			self.current_delay,
			throughput,
			self.pressure_events,
			self.floodwait_events,
		)


_WORKER_LOCK = asyncio.Lock()
_WORKER_POOL: list[WorkerHandle] = []
_WORKERS_READY = False
_PROMOTE_PREFLIGHT_CACHE: dict[int, tuple[bool, float]] = {}

_PROMOTE_PREFLIGHT_TTL = 120.0

_TASK_LOCK = asyncio.Lock()
_TASKS: dict[str, ModerationTask] = {}
_ACCEPT_SNAPSHOT_LOCK = asyncio.Lock()
_ACCEPT_SNAPSHOT_CACHE: dict[tuple[int, int], tuple[float, list[OnboardingSnapshot]]] = {}
_ACCEPT_SNAPSHOT_TTL = 180.0

_ONBOARDING_LOCK = asyncio.Lock()
_ONBOARDING_EVENT = asyncio.Event()
_ONBOARDING_QUEUES: dict[int, deque[OnboardingJob]] = {}
_ONBOARDING_ORDER: deque[int] = deque()
_ONBOARDING_WORKERS: list[asyncio.Task] = []
_ONBOARDING_READY = False
_ONBOARDING_CONCURRENCY = 3
_ONBOARDING_SEMAPHORE = asyncio.Semaphore(_ONBOARDING_CONCURRENCY)
_GLOBAL_REPLAY_PACER = ReplayThrottleState(current_delay=0.07, min_delay=0.05, max_delay=0.35)
_GLOBAL_REPLAY_PACE_LOCK = asyncio.Lock()
_GLOBAL_REPLAY_NEXT_ALLOWED_AT = 0.0
_BOT_USERNAME_CACHE: tuple[str | None, float] | None = None
_CHANNEL_INVITE_READY_CACHE: dict[int, tuple[bool, float]] = {}
_ONBOARDING_CONTEXT_TTL = 300.0


def _split_worker_sessions(raw_sessions: str) -> list[str]:
	return [segment.strip() for segment in str(raw_sessions or "").split(",") if segment.strip()]


def _worker_privilege_snapshot(member) -> tuple[str, dict[str, bool]]:
	status_value = getattr(member, "status", None)
	status = str(getattr(status_value, "value", status_value) or "").lower()
	privileges = getattr(member, "privileges", None)
	return status, {
		"can_invite_users": bool(getattr(privileges, "can_invite_users", False)) if privileges else False,
	}


def _worker_has_required_rights(member) -> bool:
	status, privilege_snapshot = _worker_privilege_snapshot(member)
	if status in {"creator", "owner"}:
		return True
	if status != "administrator":
		return False

	return bool(privilege_snapshot.get("can_invite_users", False))


async def _verify_worker_admin(bot_client, worker: WorkerHandle, channel_id: int) -> bool:
	try:
		member = await bot_client.get_chat_member(int(channel_id), int(worker.user_id))
	except Exception:
		logger.warning(
			"[MTProto] worker=%s action=verify_admin result=failed channel=%s",
			worker.index,
			channel_id,
			exc_info=True,
		)
		return False

	status, privilege_snapshot = _worker_privilege_snapshot(member)
	logger.info(
		"[MTProto] worker=%s action=verify_admin current_privileges=%s required_privileges=%s channel=%s",
		worker.index,
		privilege_snapshot,
		{"can_invite_users": True},
		channel_id,
	)

	if _worker_has_required_rights(member):
		logger.info(
			"[MTProto] worker=%s action=verify_admin result=success channel=%s",
			worker.index,
			channel_id,
		)
		return True

	logger.warning(
		"[MTProto] worker=%s action=verify_admin result=failed channel=%s status=%s current_privileges=%s required_privileges=%s",
		worker.index,
		channel_id,
		status,
		privilege_snapshot,
		{"can_invite_users": True},
	)
	return False


async def _log_bot_admin_state(bot_client, channel_id: int) -> object | None:
	try:
		chat = await bot_client.get_chat(int(channel_id))
		bot_member = await bot_client.get_chat_member(int(channel_id), "self")
	except Exception:
		logger.warning(
			"[MTProto] bot_admin_state result=failed channel=%s",
			channel_id,
			exc_info=True,
		)
		return None

	chat_type = str(getattr(getattr(chat, "type", None), "value", getattr(chat, "type", None)) or "").lower()
	linked_chat = getattr(chat, "linked_chat", None)
	linked_chat_id = getattr(chat, "linked_chat_id", None)
	linked_chat_type = str(getattr(getattr(linked_chat, "type", None), "value", getattr(linked_chat, "type", None)) or "").lower() if linked_chat else None
	status_value = getattr(bot_member, "status", None)
	status = str(getattr(status_value, "value", status_value) or "").lower()
	privileges = getattr(bot_member, "privileges", None)
	privilege_snapshot = {
		"can_invite_users": bool(getattr(privileges, "can_invite_users", False)) if privileges else False,
		"can_promote_members": bool(getattr(privileges, "can_promote_members", False)) if privileges else False,
		"can_manage_chat": bool(getattr(privileges, "can_manage_chat", False)) if privileges else False,
		"can_change_info": bool(getattr(privileges, "can_change_info", False)) if privileges else False,
		"can_delete_messages": bool(getattr(privileges, "can_delete_messages", False)) if privileges else False,
		"can_restrict_members": bool(getattr(privileges, "can_restrict_members", False)) if privileges else False,
		"can_manage_video_chats": bool(getattr(privileges, "can_manage_video_chats", False)) if privileges else False,
		"can_manage_topics": bool(getattr(privileges, "can_manage_topics", False)) if privileges else False,
		"can_manage_direct_messages": bool(getattr(privileges, "can_manage_direct_messages", False)) if privileges else False,
		"can_manage_tags": bool(getattr(privileges, "can_manage_tags", False)) if privileges else False,
		"can_post_messages": bool(getattr(privileges, "can_post_messages", False)) if privileges else False,
		"can_edit_messages": bool(getattr(privileges, "can_edit_messages", False)) if privileges else False,
		"can_pin_messages": bool(getattr(privileges, "can_pin_messages", False)) if privileges else False,
		"can_post_stories": bool(getattr(privileges, "can_post_stories", False)) if privileges else False,
		"can_edit_stories": bool(getattr(privileges, "can_edit_stories", False)) if privileges else False,
		"can_delete_stories": bool(getattr(privileges, "can_delete_stories", False)) if privileges else False,
	}
	logger.info(
		"[MTProto] bot_admin_state channel=%s chat_type=%s linked_chat_id=%s linked_chat_type=%s status=%s privileges=%s",
		channel_id,
		chat_type,
		linked_chat_id,
		linked_chat_type,
		status,
		privilege_snapshot,
	)
	return bot_member


def _is_promote_forbidden_error(exc: Exception) -> bool:
	message = str(exc).upper()
	if "RIGHT_FORBIDDEN" in message:
		return True
	if "NOT_ENOUGH RIGHTS" in message:
		return True
	if isinstance(exc, ChatAdminRequired):
		return True
	return False


async def _wait_for_worker_membership(
	bot_client,
	worker: WorkerHandle,
	channel_id: int,
	*,
	timeout: float = 10.0,
	poll_interval: float = 0.75,
) -> bool:
	start_at = time.time()
	deadline = start_at + max(0.1, float(timeout))
	attempt = 0
	logger.info(
		"[MTProto] worker=%s action=membership_wait started channel=%s timeout=%.2f poll_interval=%.2f",
		worker.index,
		channel_id,
		timeout,
		poll_interval,
	)

	while time.time() <= deadline:
		attempt += 1
		try:
			await bot_client.get_chat_member(int(channel_id), int(worker.user_id))
			elapsed = time.time() - start_at
			logger.info(
				"[MTProto] worker=%s action=membership_wait success channel=%s attempts=%s elapsed=%.2f",
				worker.index,
				channel_id,
				attempt,
				elapsed,
			)
			return True
		except UserNotParticipant:
			elapsed = time.time() - start_at
			logger.info(
				"[MTProto] worker=%s action=membership_wait retry channel=%s attempt=%s elapsed=%.2f",
				worker.index,
				channel_id,
				attempt,
				elapsed,
			)
			remaining = deadline - time.time()
			if remaining <= 0:
				break
			await asyncio.sleep(min(float(poll_interval), max(0.0, remaining)))
		except UserAlreadyParticipant:
			elapsed = time.time() - start_at
			logger.info(
				"[MTProto] worker=%s action=membership_wait success channel=%s attempts=%s elapsed=%.2f",
				worker.index,
				channel_id,
				attempt,
				elapsed,
			)
			return True
		except Exception:
			elapsed = time.time() - start_at
			logger.warning(
				"[MTProto] worker=%s action=membership_wait retry channel=%s attempt=%s elapsed=%.2f",
				worker.index,
				channel_id,
				attempt,
				elapsed,
				exc_info=True,
			)
			remaining = deadline - time.time()
			if remaining <= 0:
				break
			await asyncio.sleep(min(float(poll_interval), max(0.0, remaining)))

	elapsed = time.time() - start_at
	logger.warning(
		"[MTProto] worker=%s action=membership_wait timeout channel=%s attempts=%s elapsed=%.2f",
		worker.index,
		channel_id,
		attempt,
		elapsed,
	)
	return False


async def _wait_for_worker_admin_rights(
	bot_client,
	worker: WorkerHandle,
	channel_id: int,
	*,
	timeout: float = 12.0,
	poll_interval: float = 0.75,
) -> bool:
	start_at = time.time()
	deadline = start_at + max(0.1, float(timeout))
	attempt = 0
	logger.info(
		"[MTProto] worker=%s action=admin_rights_wait started channel=%s timeout=%.2f poll_interval=%.2f",
		worker.index,
		channel_id,
		timeout,
		poll_interval,
	)

	while time.time() <= deadline:
		attempt += 1
		try:
			member = await bot_client.get_chat_member(int(channel_id), int(worker.user_id))
			status_value = getattr(member, "status", None)
			status = str(getattr(status_value, "value", status_value) or "").lower()
			_, privilege_snapshot = _worker_privilege_snapshot(member)
			if status == "administrator" and bool(privilege_snapshot.get("can_invite_users", False)):
				elapsed = time.time() - start_at
				logger.info(
					"[MTProto] worker=%s action=admin_rights_wait success channel=%s attempts=%s elapsed=%.2f privileges=%s",
					worker.index,
					channel_id,
					attempt,
					elapsed,
					privilege_snapshot,
				)
				return True
			elapsed = time.time() - start_at
			logger.info(
				"[MTProto] worker=%s action=admin_rights_wait retry channel=%s attempt=%s elapsed=%.2f status=%s privileges=%s",
				worker.index,
				channel_id,
				attempt,
				elapsed,
				status,
				privilege_snapshot,
			)
		except Exception:
			elapsed = time.time() - start_at
			logger.warning(
				"[MTProto] worker=%s action=admin_rights_wait retry channel=%s attempt=%s elapsed=%.2f",
				worker.index,
				channel_id,
				attempt,
				elapsed,
				exc_info=True,
			)
		remaining = deadline - time.time()
		if remaining <= 0:
			break
		await asyncio.sleep(min(float(poll_interval), max(0.0, remaining)))

	elapsed = time.time() - start_at
	logger.warning(
		"[MTProto] worker=%s action=admin_rights_wait timeout channel=%s attempts=%s elapsed=%.2f",
		worker.index,
		channel_id,
		attempt,
		elapsed,
	)
	return False


def _task_text(task: ModerationTask) -> str:
	status = "⏸ Paused" if task.paused else "▶ Running"
	if task.cancelled:
		status = "❌ Cancelled"
	elif task.completed:
		status = "✅ Completed"
	if task.error_message:
		return (
			f"{task.error_message}\n\n"
			f"📢 Channel: {task.channel_name}\n"
			f"⏱ Status: {status}"
		)
	if task.mode == "acceptall":
		if task.cancelled:
			return (
				f"⚡ Processing all pending requests\n\n"
				f"📢 Channel: {task.channel_name}\n"
				f"📦 Pending Users: {task.total}\n"
				f"⏱ Status: {status}"
			)
		if task.failed and not task.accepted and not task.completed:
			return (
				f"⚠️ Bulk approval failed.\n\n"
				f"📢 Channel: {task.channel_name}\n"
				f"📦 Pending Users: {task.total}\n"
				f"⏱ Status: {status}"
			)
		if task.completed:
			approved_text = f"\n✅ Approved: {task.accepted}" if task.accepted else ""
			return (
				f"✅ Successfully approved all pending requests.\n\n"
				f"📢 Channel: {task.channel_name}\n"
				f"📦 Pending Users: {task.total}{approved_text}\n"
				f"⏱ Status: {status}"
			)
		return (
			f"⚡ Processing all pending requests...\n\n"
			f"📢 Channel: {task.channel_name}\n"
			f"📦 Pending Users: {task.total}\n"
			f"⏱ Status: {status}"
		)

	requested = task.requested if task.requested is not None else task.total
	remaining = max(task.total - task.accepted - task.failed, 0)
	return (
		f"⚡ Moderation Runtime\n\n"
		f"📢 Channel: {task.channel_name}\n"
		f"📦 Requested: {requested}\n"
		f"🕒 Pending Snapshot: {task.total}\n"
		f"✅ Accepted: {task.accepted}\n"
		f"⚠️ Skipped: {task.failed}\n"
		f"📉 Remaining: {remaining}\n"
		f"⏱ Status: {status}"
	)


async def _capture_onboarding_snapshot(bot_client, channel_id: int) -> list[OnboardingSnapshot]:
	snapshot: list[OnboardingSnapshot] = []
	seen_user_ids: set[int] = set()
	async for join_request in bot_client.get_chat_join_requests(int(channel_id), limit=0):
		user = getattr(join_request, "user", None)
		user_id = getattr(user, "id", None)
		if user_id is None:
			continue
		user_id = int(user_id)
		if user_id in seen_user_ids:
			continue
		seen_user_ids.add(user_id)
		invite_link = getattr(join_request, "invite_link", None)
		snapshot.append(
			OnboardingSnapshot(
				user_id=user_id,
				first_name=str(getattr(user, "first_name", None)).strip() if getattr(user, "first_name", None) else None,
				username=str(getattr(user, "username", None)).strip() if getattr(user, "username", None) else None,
				full_name=str(getattr(user, "full_name", None)).strip() if getattr(user, "full_name", None) else None,
				invite_link=str(getattr(invite_link, "invite_link", None)).strip() if getattr(invite_link, "invite_link", None) else None,
				invite_name=str(getattr(invite_link, "name", None)).strip() if getattr(invite_link, "name", None) else None,
			)
		)
	return snapshot


async def _get_bot_username(bot_client) -> str | None:
	try:
		me = await bot_client.get_me()
		username = getattr(me, "username", None)
		return str(username).strip() if username else None
	except Exception:
		return None


def _escape_markdown(text: str | None) -> str:
	value = str(text or "").strip()
	return (
		value.replace("\\", "\\\\")
		.replace("*", "\\*")
		.replace("_", "\\_")
		.replace("`", "\\`")
		.replace("[", "\\[")
	)


async def _should_send_bulk_start_message(user_id: int) -> bool:
	if await is_messaged_user(int(user_id)):
		return False
	if await is_pending_messaged_user(int(user_id)):
		return False
	if await users_collection.find_one({"user_id": int(user_id)}, {"_id": 1}):
		return False
	if await active_users_collection.find_one({"user_id": int(user_id)}, {"_id": 1}):
		return False
	return True


async def _should_send_bulk_approval_message(user_id: int) -> bool:
	if await is_messaged_user(int(user_id)):
		return False
	if await users_collection.find_one({"user_id": int(user_id)}, {"_id": 1}):
		return False
	if await active_users_collection.find_one({"user_id": int(user_id)}, {"_id": 1}):
		return False
	return True


async def _send_bulk_onboarding_message(
	bot_client,
	*,
	channel_id: int,
	channel_name: str,
	snapshot: OnboardingSnapshot,
	bot_username: str | None,
	channel_invite_ready: bool,
) -> tuple[bool, bool, int | None]:
	user_id = int(snapshot.user_id)
	first_name = _escape_markdown(snapshot.first_name or snapshot.full_name or snapshot.username or "there")
	channel_text = _escape_markdown(channel_name)
	should_record = await _should_send_bulk_approval_message(user_id)
	message_sent = False
	approval_text = (
		f"**Hello🎈, {first_name}!**\n\n"
		f"✅ You were accepted into **{channel_text}**"
	)

	try:
		if await _should_send_bulk_start_message(user_id):
			message_sent = bool(await send_start_ui(bot_client, user_id)) or message_sent
	except FloodWait as flood_wait:
		return message_sent, True, int(flood_wait.value)
	except Exception:
		logger.warning("[MTProto] channel=%s user=%s action=bulk_start_ui result=failed", channel_id, user_id, exc_info=True)
		return message_sent, True, None

	approval_kwargs = {}
	if channel_invite_ready and bot_username:
		try:
			view_channel_url = f"https://t.me/{bot_username}?start=channel_{channel_id}"
			approval_kwargs["reply_markup"] = InlineKeyboardMarkup(
				[[InlineKeyboardButton("🚀 View Channel", url=view_channel_url)]]
			)
		except Exception:
			approval_kwargs = {}

	try:
		if await _should_send_bulk_approval_message(user_id):
			sent = await safe_send_message(bot_client, user_id, approval_text, **approval_kwargs)
			message_sent = message_sent or bool(sent)
	except FloodWait as flood_wait:
		return message_sent, True, int(flood_wait.value)
	except Exception:
		logger.warning("[MTProto] channel=%s user=%s action=bulk_approval_dm result=failed", channel_id, user_id, exc_info=True)
		return message_sent, True, None

	if message_sent and should_record:
		try:
			await add_messaged_user(user_id)
			await add_pending_messaged_user(user_id)
		except Exception:
			logger.warning("[MTProto] channel=%s user=%s action=bulk_onboarding_analytics result=failed", channel_id, user_id, exc_info=True)
			return message_sent, True, None

	return message_sent, False, None


def _worker_retry_seconds() -> int | None:
	if not _WORKER_POOL:
		return None
	now = time.time()
	available = [worker for worker in _WORKER_POOL if worker.unavailable_until <= now]
	if available:
		return 0
	delays = [max(0, int(worker.unavailable_until - now)) for worker in _WORKER_POOL]
	return max(min(delays), 0) if delays else None


def _rate_limit_error_text(retry_after_seconds: int | None) -> str:
	wait_seconds = max(1, int(retry_after_seconds or 1))
	return (
		"⚠ All moderation workers are temporarily rate-limited.\n\n"
		f"⏳ Retry available in: {wait_seconds} seconds"
	)


async def _cache_accept_snapshot(user_id: int, channel_id: int, snapshot: list[OnboardingSnapshot]) -> None:
	async with _ACCEPT_SNAPSHOT_LOCK:
		_ACCEPT_SNAPSHOT_CACHE[(int(user_id), int(channel_id))] = (time.time() + _ACCEPT_SNAPSHOT_TTL, list(snapshot))


async def _consume_accept_snapshot(user_id: int, channel_id: int) -> list[OnboardingSnapshot] | None:
	key = (int(user_id), int(channel_id))
	async with _ACCEPT_SNAPSHOT_LOCK:
		record = _ACCEPT_SNAPSHOT_CACHE.pop(key, None)
	if not record:
		return None
	expires_at, snapshot = record
	if expires_at < time.time():
		return None
	return list(snapshot)


def _task_keyboard(task: ModerationTask) -> InlineKeyboardMarkup:
	if task.completed or task.cancelled:
		return InlineKeyboardMarkup([[InlineKeyboardButton("❌ Close", callback_data="close")]])

	if task.paused:
		return InlineKeyboardMarkup(
			[[InlineKeyboardButton("▶ Resume", callback_data=f"modrt:resume:{task.task_id}"), InlineKeyboardButton("❌ Cancel", callback_data=f"modrt:cancel:{task.task_id}")]]
		)

	return InlineKeyboardMarkup(
		[[InlineKeyboardButton("⏸ Pause", callback_data=f"modrt:pause:{task.task_id}"), InlineKeyboardButton("❌ Cancel", callback_data=f"modrt:cancel:{task.task_id}")]]
	)


async def _edit_task_message(task: ModerationTask, *, final: bool = False) -> None:
	try:
		if final:
			task.completed = True
		await bot.edit_message_text(
			task.progress_chat_id,
			task.progress_message_id,
			_task_text(task),
			reply_markup=_task_keyboard(task),
		)
	except Exception:
		pass


async def _ensure_worker_pool_started() -> None:
	global _WORKERS_READY
	if _WORKERS_READY:
		return

	async with _WORKER_LOCK:
		if _WORKERS_READY:
			return

		raw_sessions = os.getenv("CLN", "")
		sessions = _split_worker_sessions(raw_sessions)
		for index, session_string in enumerate(sessions, start=1):
			try:
				worker = Client(
					f"armada_worker_{index}",
					api_id=API_ID,
					api_hash=API_HASH,
					session_string=session_string,
					in_memory=True,
					no_updates=True,
				)
				await worker.start()
				me = await worker.get_me()
				_WORKER_POOL.append(
					WorkerHandle(
						index=index,
						client=worker,
						user_id=int(me.id),
						username=getattr(me, "username", None),
					)
				)
				logger.info("[MTProto] Loaded worker #%s", index)
			except Exception:
				logger.warning("[MTProto] Invalid worker skipped", exc_info=True)
		_WORKERS_READY = True


async def bootstrap_moderation_runtime() -> None:
	await _ensure_worker_pool_started()
	await _ensure_onboarding_runtime_started()


async def shutdown_moderation_runtime() -> None:
	global _WORKERS_READY, _ONBOARDING_READY
	for runner in _ONBOARDING_WORKERS:
		runner.cancel()
	_ONBOARDING_WORKERS.clear()
	_ONBOARDING_READY = False
	async with _WORKER_LOCK:
		for worker in _WORKER_POOL:
			try:
				await worker.client.stop()
			except Exception:
				pass
		_WORKER_POOL.clear()
		_WORKERS_READY = False


async def _get_next_worker() -> WorkerHandle | None:
	if not _WORKER_POOL:
		return None
	now = time.time()
	for worker in sorted(_WORKER_POOL, key=lambda item: item.index):
		if worker.unavailable_until <= now:
			return worker
	return None


async def _mark_worker_unavailable(worker: WorkerHandle, seconds: int, reason: str) -> None:
	worker.unavailable_until = time.time() + max(1, int(seconds))
	logger.warning("[MTProto] worker=%s unavailable_until=%s reason=%s", worker.index, int(worker.unavailable_until), reason)


async def _ensure_onboarding_runtime_started() -> None:
	global _ONBOARDING_READY
	if _ONBOARDING_READY:
		return
	async with _ONBOARDING_LOCK:
		if _ONBOARDING_READY:
			return
		for index in range(_ONBOARDING_CONCURRENCY):
			_ONBOARDING_WORKERS.append(asyncio.create_task(_onboarding_worker_loop(index + 1)))
		_ONBOARDING_READY = True


async def _enqueue_onboarding_jobs(channel_id: int, channel_name: str, snapshots: list[OnboardingSnapshot]) -> int:
	if not snapshots:
		return 0
	async with _ONBOARDING_LOCK:
		queue = _ONBOARDING_QUEUES.setdefault(int(channel_id), deque())
		if int(channel_id) not in _ONBOARDING_ORDER:
			_ONBOARDING_ORDER.append(int(channel_id))
		added = 0
		seen: set[int] = set()
		for snapshot in snapshots:
			user_id = int(snapshot.user_id)
			if user_id in seen:
				continue
			seen.add(user_id)
			queue.append(
				OnboardingJob(
					user_id=user_id,
					channel_id=int(channel_id),
					channel_name=str(channel_name),
					snapshot=snapshot,
				)
			)
			added += 1
		if added:
			_ONBOARDING_EVENT.set()
		return added


async def _requeue_onboarding_job(job: OnboardingJob) -> None:
	async with _ONBOARDING_LOCK:
		queue = _ONBOARDING_QUEUES.setdefault(int(job.channel_id), deque())
		queue.append(job)
		if int(job.channel_id) not in _ONBOARDING_ORDER:
			_ONBOARDING_ORDER.append(int(job.channel_id))
		_ONBOARDING_EVENT.set()


async def _dequeue_onboarding_job() -> tuple[OnboardingJob | None, float | None]:
	async with _ONBOARDING_LOCK:
		if not _ONBOARDING_ORDER:
			return None, None
		now = time.time()
		min_wait: float | None = None
		checked = 0
		total = len(_ONBOARDING_ORDER)
		while checked < total and _ONBOARDING_ORDER:
			channel_id = _ONBOARDING_ORDER[0]
			_ONBOARDING_ORDER.rotate(-1)
			checked += 1
			queue = _ONBOARDING_QUEUES.get(channel_id)
			if not queue:
				_ONBOARDING_QUEUES.pop(channel_id, None)
				try:
					_ONBOARDING_ORDER.remove(channel_id)
				except ValueError:
					pass
				continue
			job = queue.popleft()
			if not queue:
				_ONBOARDING_QUEUES.pop(channel_id, None)
				try:
					_ONBOARDING_ORDER.remove(channel_id)
				except ValueError:
					pass
			if job.retry_at > now:
				wait_for = max(0.05, float(job.retry_at - now))
				min_wait = wait_for if min_wait is None else min(min_wait, wait_for)
				queue = _ONBOARDING_QUEUES.setdefault(channel_id, deque())
				queue.append(job)
				if channel_id not in _ONBOARDING_ORDER:
					_ONBOARDING_ORDER.append(channel_id)
				continue
			return job, None
		return None, min_wait


async def _await_global_replay_slot() -> None:
	global _GLOBAL_REPLAY_NEXT_ALLOWED_AT
	async with _GLOBAL_REPLAY_PACE_LOCK:
		now = time.time()
		if _GLOBAL_REPLAY_NEXT_ALLOWED_AT > now:
			await asyncio.sleep(_GLOBAL_REPLAY_NEXT_ALLOWED_AT - now)
		_GLOBAL_REPLAY_NEXT_ALLOWED_AT = time.time() + max(0.01, float(_GLOBAL_REPLAY_PACER.current_delay))


async def _get_onboarding_send_context(channel_id: int) -> tuple[str | None, bool]:
	global _BOT_USERNAME_CACHE
	now = time.time()
	bot_username: str | None = None
	if _BOT_USERNAME_CACHE and _BOT_USERNAME_CACHE[1] > now:
		bot_username = _BOT_USERNAME_CACHE[0]
	else:
		bot_username = await _get_bot_username(bot)
		_BOT_USERNAME_CACHE = (bot_username, now + _ONBOARDING_CONTEXT_TTL)

	invite_cached = _CHANNEL_INVITE_READY_CACHE.get(int(channel_id))
	if invite_cached and invite_cached[1] > now:
		return bot_username, bool(invite_cached[0])

	ready = False
	try:
		ready = bool(await resolve_operational_invite_link(bot, int(channel_id)))
	except Exception:
		ready = False
	_CHANNEL_INVITE_READY_CACHE[int(channel_id)] = (ready, now + _ONBOARDING_CONTEXT_TTL)
	return bot_username, ready


async def _onboarding_worker_loop(worker_id: int) -> None:
	while True:
		try:
			job, wait_for = await _dequeue_onboarding_job()
			if job is None:
				if wait_for is None:
					await _ONBOARDING_EVENT.wait()
					_ONBOARDING_EVENT.clear()
					continue
				await asyncio.sleep(min(wait_for, 2.0))
				continue

			async with _ONBOARDING_SEMAPHORE:
				await _await_global_replay_slot()
				bot_username, channel_invite_ready = await _get_onboarding_send_context(job.channel_id)
				_message_sent, hard_failure, floodwait_seconds = await _send_bulk_onboarding_message(
					bot,
					channel_id=job.channel_id,
					channel_name=job.channel_name,
					snapshot=job.snapshot,
					bot_username=bot_username,
					channel_invite_ready=channel_invite_ready,
				)

			if hard_failure:
				_GLOBAL_REPLAY_PACER.record_pressure(floodwait_seconds=floodwait_seconds)
				if job.retries < 5:
					job.retries += 1
					backoff = max(float(floodwait_seconds or 2), _GLOBAL_REPLAY_PACER.current_delay * 10.0)
					job.retry_at = time.time() + backoff
					await _requeue_onboarding_job(job)
			else:
				_GLOBAL_REPLAY_PACER.record_success()
			if (_GLOBAL_REPLAY_PACER.processed % 20) == 0 or _GLOBAL_REPLAY_PACER.pressure_events:
				_GLOBAL_REPLAY_PACER.log_state(channel_id=job.channel_id, total=max(_GLOBAL_REPLAY_PACER.processed, 1))
		except asyncio.CancelledError:
			raise
		except Exception:
			logger.warning("[MTProto] onboarding_worker=%s action=loop result=failed", worker_id, exc_info=True)


async def _fetch_pending_snapshot_with_failover(
	bot_client,
	channel_id: int,
	*,
	limit: int | None = None,
) -> tuple[list[OnboardingSnapshot], WorkerHandle | None, int | None]:
	await _ensure_worker_pool_started()
	if not _WORKER_POOL:
		return [], None, None

	worker_candidates = sorted(_WORKER_POOL, key=lambda item: item.index)
	for worker in worker_candidates:
		if worker.unavailable_until > time.time():
			continue
		if not await _ensure_worker_access(bot_client, worker, channel_id):
			continue
		try:
			snapshot = await _capture_onboarding_snapshot(worker.client, channel_id)
			if limit is not None and limit >= 0:
				snapshot = snapshot[: int(limit)]
			return snapshot, worker, None
		except FloodWait as flood_wait:
			worker.prepared_channels.discard(channel_id)
			await _mark_worker_unavailable(worker, int(flood_wait.value), "snapshot_floodwait")
		except Exception:
			worker.prepared_channels.discard(channel_id)
			await _mark_worker_unavailable(worker, 45, "snapshot_failed")

	return [], None, _worker_retry_seconds()


async def prepare_accept_snapshot(bot_client, *, user_id: int, channel_id: int) -> tuple[int, int | None]:
	snapshot, worker, retry_after = await _fetch_pending_snapshot_with_failover(bot_client, int(channel_id))
	if worker is None:
		if retry_after is not None and retry_after > 0:
			return 0, retry_after
		return 0, -1
	if not snapshot:
		return 0, retry_after
	await _cache_accept_snapshot(int(user_id), int(channel_id), snapshot)
	return len(snapshot), retry_after


async def _bot_has_promote_members(bot_client, channel_id: int) -> bool:
	now = time.time()
	cached = _PROMOTE_PREFLIGHT_CACHE.get(int(channel_id))
	if cached and cached[1] > now:
		return cached[0]

	try:
		me = await bot_client.get_me()
		member = await bot_client.get_chat_member(int(channel_id), int(me.id))
		status_value = getattr(member, "status", None)
		status = str(getattr(status_value, "value", status_value) or "").lower()
		if status not in {"administrator", "creator", "owner"}:
			logger.warning("[MTProto] channel=%s action=promote_preflight result=missing_admin_status status=%s", channel_id, status)
			_PROMOTE_PREFLIGHT_CACHE[int(channel_id)] = (False, now + _PROMOTE_PREFLIGHT_TTL)
			return False

		if status in {"creator", "owner"}:
			_PROMOTE_PREFLIGHT_CACHE[int(channel_id)] = (True, now + _PROMOTE_PREFLIGHT_TTL)
			return True

		privileges = getattr(member, "privileges", None)
		can_promote_members = bool(getattr(privileges, "can_promote_members", False))
		if not can_promote_members:
			logger.warning("[MTProto] channel=%s action=promote_preflight result=missing_promote_members", channel_id)
			_PROMOTE_PREFLIGHT_CACHE[int(channel_id)] = (False, now + _PROMOTE_PREFLIGHT_TTL)
			return False

		_PROMOTE_PREFLIGHT_CACHE[int(channel_id)] = (True, now + _PROMOTE_PREFLIGHT_TTL)
		return True
	except Exception:
		logger.warning("[MTProto] channel=%s action=promote_preflight result=failed", channel_id, exc_info=True)
		_PROMOTE_PREFLIGHT_CACHE[int(channel_id)] = (False, now + 30.0)
		return False


async def _ensure_worker_access(bot_client, worker: WorkerHandle, channel_id: int) -> bool:
	logger.info(
		"[MTProto] worker=%s action=prepare target=channel_id channel=%s",
		worker.index,
		channel_id,
	)
	if await _verify_worker_admin(bot_client, worker, channel_id):
		if channel_id not in worker.prepared_channels:
			worker.prepared_channels.add(channel_id)
			logger.info(
				"[MTProto] worker=%s action=prepare stage=prepared channel=%s",
				worker.index,
				channel_id,
			)
		return True

	if channel_id in worker.prepared_channels:
		worker.prepared_channels.discard(channel_id)
		logger.warning(
			"[MTProto] worker=%s action=prepare stage=cache_invalidated channel=%s",
			worker.index,
			channel_id,
		)

	invite_url = await resolve_operational_invite_link(bot_client, channel_id)
	if not invite_url:
		worker.prepared_channels.discard(channel_id)
		logger.warning(
			"[MTProto] worker=%s action=prepare stage=invite_lookup result=failed channel=%s",
			worker.index,
			channel_id,
		)
		return False

	try:
		await worker.client.join_chat(invite_url)
		logger.info(
			"[MTProto] worker=%s action=prepare stage=joined channel=%s",
			worker.index,
			channel_id,
		)
	except UserAlreadyParticipant:
		logger.info(
			"[MTProto] worker=%s action=prepare stage=joined result=already_participant channel=%s",
			worker.index,
			channel_id,
		)
	except FloodWait as flood_wait:
		worker.prepared_channels.discard(channel_id)
		await _mark_worker_unavailable(worker, int(flood_wait.value), "join_chat_floodwait")
		return False
	except Exception:
		worker.prepared_channels.discard(channel_id)
		await _mark_worker_unavailable(worker, 30, "join_failed")
		logger.warning(
			"[MTProto] worker=%s action=prepare stage=joined result=failed channel=%s",
			worker.index,
			channel_id,
			exc_info=True,
		)
		return False

	if not await _wait_for_worker_membership(bot_client, worker, channel_id):
		worker.prepared_channels.discard(channel_id)
		return False

	logger.info(
		"[MTProto] worker=%s action=prepare stage=preflight channel=%s",
		worker.index,
		channel_id,
	)
	if not await _bot_has_promote_members(bot_client, channel_id):
		worker.prepared_channels.discard(channel_id)
		logger.warning(
			"[MTProto] worker=%s action=prepare stage=preflight result=failed channel=%s",
			worker.index,
			channel_id,
		)
		return False
	logger.info(
		"[MTProto] worker=%s action=prepare stage=preflight result=passed channel=%s",
		worker.index,
		channel_id,
	)
	# Log bot admin state and chat metadata
	await _log_bot_admin_state(bot_client, channel_id)

	try:
		logger.info(
			"[MTProto] worker=%s action=prepare stage=promoting worker_id=%s payload=%s target=channel_id channel=%s",
			worker.index,
			worker.user_id,
			{"can_invite_users": True},
			channel_id,
		)
		await bot_client.promote_chat_member(
			channel_id,
			worker.user_id,
			privileges=ChatPrivileges(can_invite_users=True),
		)
		logger.info("[MTProto] worker=%s action=promote result=success target=channel_id channel=%s", worker.index, channel_id)
	except FloodWait as flood_wait:
		worker.prepared_channels.discard(channel_id)
		await _mark_worker_unavailable(worker, int(flood_wait.value), "promote_floodwait")
		return False
	except Exception as exc:
		worker.prepared_channels.discard(channel_id)
		if _is_promote_forbidden_error(exc):
			logger.warning(
				"[MTProto] worker=%s action=promote result=failed channel=%s reason=bot_promote_forbidden worker_id=%s",
				worker.index,
				channel_id,
				worker.user_id,
				exc_info=True,
			)
			return False
		await _mark_worker_unavailable(worker, 60, "promote_failed")
		logger.warning(
			"[MTProto] worker=%s action=promote result=failed channel=%s worker_id=%s",
			worker.index,
			channel_id,
			worker.user_id,
			exc_info=True,
		)
		return False

	if not await _wait_for_worker_admin_rights(bot_client, worker, channel_id):
		worker.prepared_channels.discard(channel_id)
		return False

	if not await _verify_worker_admin(bot_client, worker, channel_id):
		worker.prepared_channels.discard(channel_id)
		logger.warning(
			"[MTProto] worker=%s action=prepare stage=verified result=failed channel=%s",
			worker.index,
			channel_id,
		)
		return False

	worker.prepared_channels.add(channel_id)
	logger.info(
		"[MTProto] worker=%s action=prepare stage=prepared channel=%s",
		worker.index,
		channel_id,
	)
	return True


async def _cleanup_worker_channel(bot_client, worker: WorkerHandle, channel_id: int) -> None:
	if channel_id not in worker.prepared_channels:
		return

	try:
		await worker.client.leave_chat(channel_id)
	except Exception:
		pass

	worker.prepared_channels.discard(channel_id)


async def _approve_request_with_failover(bot_client, worker: WorkerHandle | None, channel_id: int, user_id: int) -> tuple[bool, WorkerHandle | None, int | None]:
	worker_candidates: list[WorkerHandle] = []
	if worker is not None:
		worker_candidates.append(worker)
	for candidate in sorted(_WORKER_POOL, key=lambda item: item.index):
		if candidate not in worker_candidates:
			worker_candidates.append(candidate)

	for candidate in worker_candidates:
		if candidate.unavailable_until > time.time():
			continue
		if not await _ensure_worker_access(bot_client, candidate, channel_id):
			continue
		try:
			await candidate.client.approve_chat_join_request(channel_id, user_id)
			return True, candidate, None
		except FloodWait as flood_wait:
			await _mark_worker_unavailable(candidate, int(flood_wait.value), "approve_floodwait")
			continue
		except Exception:
			await _mark_worker_unavailable(candidate, 60, "approve_failed")
			continue

	return False, None, _worker_retry_seconds()


async def _approve_all_with_failover(
	bot_client,
	channel_id: int,
	*,
	preferred_worker: WorkerHandle | None = None,
) -> tuple[bool, WorkerHandle | None, int | None]:
	worker_candidates: list[WorkerHandle] = []
	if preferred_worker is not None:
		worker_candidates.append(preferred_worker)
	for candidate in sorted(_WORKER_POOL, key=lambda item: item.index):
		if candidate not in worker_candidates:
			worker_candidates.append(candidate)
	for candidate in worker_candidates:
		if candidate.unavailable_until > time.time():
			continue
		if not await _ensure_worker_access(bot_client, candidate, channel_id):
			continue
		try:
			await candidate.client.approve_all_chat_join_requests(channel_id)
			return True, candidate, None
		except FloodWait as flood_wait:
			await _mark_worker_unavailable(candidate, int(flood_wait.value), "approve_all_floodwait")
		except Exception:
			await _mark_worker_unavailable(candidate, 60, "approve_all_failed")
	return False, None, _worker_retry_seconds()


async def _refresh_progress(task: ModerationTask) -> None:
	now = time.time()
	if now - task.last_update_at < 5 and not (task.completed or task.cancelled):
		return
	task.last_update_at = now
	await _edit_task_message(task)


async def _run_moderation_task(bot_client, task: ModerationTask) -> None:
	try:
		await _ensure_worker_pool_started()
		await _ensure_onboarding_runtime_started()
		if task.mode == "acceptall":
			snapshot, selected_worker, retry_after = await _fetch_pending_snapshot_with_failover(bot_client, task.channel_id)
			if selected_worker is None:
				if retry_after is not None and retry_after > 0:
					task.error_message = _rate_limit_error_text(retry_after)
				else:
					task.error_message = "⚠ Moderation worker is currently unavailable."
				task.failed = 1
				await _edit_task_message(task)
				return
			task.total = len(snapshot)
			await _edit_task_message(task)
			while task.paused and not task.cancelled:
				await task.resume_event.wait()
			if task.cancelled:
				await _edit_task_message(task)
				return

			if task.total > 0:
				ok, used_worker, retry_after = await _approve_all_with_failover(
					bot_client,
					task.channel_id,
					preferred_worker=selected_worker,
				)
				if not ok:
					if retry_after is not None:
						task.error_message = _rate_limit_error_text(retry_after)
					else:
						task.failed = 1
					await _edit_task_message(task)
					return
				if used_worker:
					task.workers_used.add(int(used_worker.index))

			if task.cancelled:
				await _edit_task_message(task)
				return

			approved_count = len(snapshot)
			task.accepted = int(approved_count)
			try:
				if approved_count > 0:
					await increment_accept_by(task.user_id, task.channel_id, approved_count)
					channel_total = await increment_channel_accept_count_by(task.channel_id, approved_count)
					await increment_total_accepted_by(approved_count)
					await check_and_log_milestone(bot_client, task.user_id, task.channel_id, accepted_count=channel_total)
			except Exception:
				logger.warning("[MTProto] channel=%s action=acceptall_post_process result=failed", task.channel_id, exc_info=True)

			try:
				for item in snapshot:
					await remove_pending_user(task.channel_id, int(item.user_id))
			except Exception:
				pass

			try:
				await _enqueue_onboarding_jobs(task.channel_id, task.channel_name, snapshot)
			except Exception:
				logger.warning("[MTProto] channel=%s action=acceptall_onboarding_enqueue result=failed", task.channel_id, exc_info=True)

			task.completed = True
			await _edit_task_message(task, final=True)
			return

		accept_snapshot = await _consume_accept_snapshot(task.user_id, task.channel_id)
		if accept_snapshot is None:
			accept_snapshot, selected_worker, retry_after = await _fetch_pending_snapshot_with_failover(bot_client, task.channel_id)
			if selected_worker is None:
				if retry_after is not None and retry_after > 0:
					task.error_message = _rate_limit_error_text(retry_after)
				else:
					task.error_message = "⚠ Moderation worker is currently unavailable."
				task.failed = 1
				await _edit_task_message(task)
				return
		else:
			selected_worker = await _get_next_worker()

		pending_users = list(accept_snapshot or [])
		task.total = len(pending_users)
		if task.requested is not None:
			pending_users = pending_users[: int(task.requested)]
		await _edit_task_message(task)
		deferred_users: list[tuple[OnboardingSnapshot, int]] = []
		accepted_snapshots: list[OnboardingSnapshot] = []

		for user_snapshot in pending_users:
			user_id = int(user_snapshot.user_id)
			if task.cancelled:
				break

			while task.paused and not task.cancelled:
				await task.resume_event.wait()

			if task.cancelled:
				break

			success, used_worker, retry_after = await _approve_request_with_failover(bot_client, selected_worker, task.channel_id, int(user_id))
			if success:
				task.accepted += 1
				accepted_snapshots.append(user_snapshot)
				if used_worker:
					selected_worker = used_worker
					task.workers_used.add(used_worker.index)
				try:
					await remove_pending_user(task.channel_id, int(user_id))
					await increment_accept(task.user_id, task.channel_id)
					channel_total = await increment_channel_accept_count(task.channel_id)
					await increment_total_accepted()
					await check_and_log_milestone(bot_client, task.user_id, task.channel_id, accepted_count=channel_total)
				except Exception:
					logger.warning("[MTProto] channel=%s user=%s action=post_approval_side_effects result=failed", task.channel_id, user_id, exc_info=True)
			elif retry_after is not None:
				deferred_users.append((user_snapshot, int(retry_after)))
			else:
				task.failed += 1

			await _refresh_progress(task)

		if deferred_users and not task.cancelled:
			retry_after = max(delay for _, delay in deferred_users)
			if retry_after > 0:
				await asyncio.sleep(retry_after)
			for user_snapshot, _delay in deferred_users:
				user_id = int(user_snapshot.user_id)
				if task.cancelled:
					break
				while task.paused and not task.cancelled:
					await task.resume_event.wait()
				if task.cancelled:
					break
				success, used_worker, retry_after = await _approve_request_with_failover(bot_client, selected_worker, task.channel_id, int(user_id))
				if success:
					task.accepted += 1
					accepted_snapshots.append(user_snapshot)
					if used_worker:
						selected_worker = used_worker
						task.workers_used.add(used_worker.index)
					try:
						await remove_pending_user(task.channel_id, int(user_id))
						await increment_accept(task.user_id, task.channel_id)
						channel_total = await increment_channel_accept_count(task.channel_id)
						await increment_total_accepted()
						await check_and_log_milestone(bot_client, task.user_id, task.channel_id, accepted_count=channel_total)
					except Exception:
						logger.warning("[MTProto] channel=%s user=%s action=post_approval_side_effects result=failed", task.channel_id, user_id, exc_info=True)
				else:
					task.failed += 1
				await _refresh_progress(task)

		if accepted_snapshots:
			try:
				await _enqueue_onboarding_jobs(task.channel_id, task.channel_name, accepted_snapshots)
			except Exception:
				logger.warning("[MTProto] channel=%s action=accept_onboarding_enqueue result=failed", task.channel_id, exc_info=True)

		if task.cancelled:
			await _edit_task_message(task)
		else:
			task.completed = True
			await _edit_task_message(task, final=True)
	finally:
		for worker in _WORKER_POOL:
			try:
				await _cleanup_worker_channel(bot_client, worker, task.channel_id)
			except Exception:
				pass
		async with _TASK_LOCK:
			_TASKS.pop(task.task_id, None)


async def start_moderation_task(
	bot_client,
	*,
	user_id: int,
	channel_id: int,
	channel_name: str,
	mode: str,
	requested: int | None,
	bulk: bool = False,
	progress_chat_id: int,
	progress_message_id: int,
) -> ModerationTask:
	await _ensure_worker_pool_started()
	await _ensure_onboarding_runtime_started()
	task = ModerationTask(
		task_id=uuid.uuid4().hex[:12],
		user_id=int(user_id),
		channel_id=int(channel_id),
		channel_name=str(channel_name),
		mode=str(mode),
		requested=requested,
		progress_chat_id=int(progress_chat_id),
		progress_message_id=int(progress_message_id),
		total=0,
	)
	task.resume_event.set()
	async with _TASK_LOCK:
		_TASKS[task.task_id] = task
	task.runner = asyncio.create_task(_run_moderation_task(bot_client, task))
	return task


async def get_moderation_task(task_id: str) -> ModerationTask | None:
	async with _TASK_LOCK:
		return _TASKS.get(str(task_id))


async def find_moderation_task(user_id: int | None = None, channel_id: int | None = None) -> ModerationTask | None:
	async with _TASK_LOCK:
		for task in _TASKS.values():
			if user_id is not None and int(task.user_id) != int(user_id):
				continue
			if channel_id is not None and int(task.channel_id) != int(channel_id):
				continue
			if task.completed or task.cancelled:
				continue
			return task
		return None


async def pause_moderation_task(task_id: str) -> ModerationTask | None:
	task = await get_moderation_task(task_id)
	if not task or task.completed or task.cancelled:
		return None
	task.paused = True
	task.resume_event.clear()
	await _edit_task_message(task)
	return task


async def resume_moderation_task(task_id: str) -> ModerationTask | None:
	task = await get_moderation_task(task_id)
	if not task or task.completed or task.cancelled:
		return None
	task.paused = False
	task.resume_event.set()
	await _edit_task_message(task)
	return task


async def cancel_moderation_task(task_id: str) -> ModerationTask | None:
	task = await get_moderation_task(task_id)
	if not task or task.completed:
		return None
	task.cancelled = True
	task.paused = False
	task.resume_event.set()
	await _edit_task_message(task)
	return task


def task_controls(task_id: str, paused: bool = False) -> InlineKeyboardMarkup:
	if paused:
		return InlineKeyboardMarkup(
			[[InlineKeyboardButton("▶ Resume", callback_data=f"modrt:resume:{task_id}"), InlineKeyboardButton("❌ Cancel", callback_data=f"modrt:cancel:{task_id}")]]
		)
	return InlineKeyboardMarkup(
		[[InlineKeyboardButton("⏸ Pause", callback_data=f"modrt:pause:{task_id}"), InlineKeyboardButton("❌ Cancel", callback_data=f"modrt:cancel:{task_id}")]]
	)


def task_summary_text(task: ModerationTask) -> str:
	return _task_text(task)
