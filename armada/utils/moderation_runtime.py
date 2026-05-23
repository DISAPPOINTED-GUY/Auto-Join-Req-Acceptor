import asyncio
import os
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

from pyrogram import Client
from pyrogram.errors import FloodWait
from pyrogram.types import ChatPrivileges, InlineKeyboardButton, InlineKeyboardMarkup

from armada.__init__ import API_HASH, API_ID, active_users_collection, bot, logger, users_collection
from armada.database.channels import increment_channel_accept_count, increment_channel_accept_count_by, resolve_operational_invite_link
from armada.database.messaged_users import add_messaged_user, is_messaged_user
from armada.database.pending_paused import get_pending_users, remove_pending_user
from armada.database.pending_messaged_users import add_pending_messaged_user, is_pending_messaged_user
from armada.database.system import increment_total_accepted, increment_total_accepted_by
from armada.database.active_users import increment_accept, increment_accept_by
from armada.utils.channel_logger import check_and_log_milestone
from armada.utils.channel_utils import get_channel_member_count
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


@dataclass
class OnboardingSnapshot:
	user_id: int
	first_name: str | None = None
	username: str | None = None
	full_name: str | None = None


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
_WORKER_ROUND_ROBIN = 0
_WORKERS_READY = False
_PROMOTE_PREFLIGHT_CACHE: dict[int, tuple[bool, float]] = {}

_PROMOTE_PREFLIGHT_TTL = 120.0

_TASK_LOCK = asyncio.Lock()
_TASKS: dict[str, ModerationTask] = {}


def _split_worker_sessions(raw_sessions: str) -> list[str]:
	return [segment.strip() for segment in str(raw_sessions or "").split(",") if segment.strip()]


def _task_text(task: ModerationTask) -> str:
	status = "⏸ Paused" if task.paused else "▶ Running"
	if task.cancelled:
		status = "❌ Cancelled"
	elif task.completed:
		status = "✅ Completed"
	if task.mode == "acceptall":
		if task.cancelled:
			return (
				f"⚡ Processing all pending requests\n\n"
				f"📢 Channel: {task.channel_name}\n"
				f"⏱ Status: {status}"
			)
		if task.failed and not task.accepted and not task.completed:
			return (
				f"⚠️ Bulk approval failed.\n\n"
				f"📢 Channel: {task.channel_name}\n"
				f"⏱ Status: {status}"
			)
		if task.completed:
			approved_text = f"\n✅ Approved: {task.accepted}" if task.accepted else ""
			return (
				f"✅ Successfully approved all pending requests.\n\n"
				f"📢 Channel: {task.channel_name}{approved_text}\n"
				f"⏱ Status: {status}"
			)
		return (
			f"⚡ Processing all pending requests...\n\n"
			f"📢 Channel: {task.channel_name}\n"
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
		snapshot.append(
			OnboardingSnapshot(
				user_id=user_id,
				first_name=str(getattr(user, "first_name", None)).strip() if getattr(user, "first_name", None) else None,
				username=str(getattr(user, "username", None)).strip() if getattr(user, "username", None) else None,
				full_name=str(getattr(user, "full_name", None)).strip() if getattr(user, "full_name", None) else None,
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


async def _send_bulk_onboarding_message(bot_client, task: ModerationTask, snapshot: OnboardingSnapshot, bot_username: str | None, channel_invite_ready: bool) -> tuple[bool, bool]:
	if task.cancelled:
		return False, False

	user_id = int(snapshot.user_id)
	first_name = _escape_markdown(snapshot.first_name or snapshot.full_name or "there")
	channel_text = _escape_markdown(task.channel_name)
	should_record = await _should_send_bulk_approval_message(user_id)
	message_sent = False
	approval_text = (
		f"**Hello🎈, {first_name}!**\n\n"
		f"✅ You were accepted into **{channel_text}**"
	)

	try:
		if await _should_send_bulk_start_message(user_id):
			message_sent = bool(await send_start_ui(bot_client, user_id)) or message_sent
	except FloodWait:
		return message_sent, True
	except Exception:
		logger.warning("[MTProto] channel=%s user=%s action=bulk_start_ui result=failed", task.channel_id, user_id, exc_info=True)
		return message_sent, True

	approval_kwargs = {}
	if channel_invite_ready and bot_username:
		try:
			view_channel_url = f"https://t.me/{bot_username}?start=channel_{task.channel_id}"
			approval_kwargs["reply_markup"] = InlineKeyboardMarkup(
				[[InlineKeyboardButton("🚀 View Channel", url=view_channel_url)]]
			)
		except Exception:
			approval_kwargs = {}

	try:
		if await _should_send_bulk_approval_message(user_id):
			sent = await safe_send_message(bot_client, user_id, approval_text, **approval_kwargs)
			message_sent = message_sent or bool(sent)
	except FloodWait:
		return message_sent, True
	except Exception:
		logger.warning("[MTProto] channel=%s user=%s action=bulk_approval_dm result=failed", task.channel_id, user_id, exc_info=True)
		return message_sent, True

	if message_sent and should_record:
		try:
			await add_messaged_user(user_id)
			await add_pending_messaged_user(user_id)
		except Exception:
			logger.warning("[MTProto] channel=%s user=%s action=bulk_onboarding_analytics result=failed", task.channel_id, user_id, exc_info=True)
			return message_sent, True

	return message_sent, False


async def _run_bulk_onboarding_pipeline(bot_client, task: ModerationTask, snapshot: list[OnboardingSnapshot]) -> str:
	if task.cancelled or not snapshot:
		return "cancelled" if task.cancelled else "completed"

	bot_username = await _get_bot_username(bot_client)
	pacer = ReplayThrottleState()
	had_failure = False
	channel_invite_ready = False
	try:
		channel_invite_ready = bool(await resolve_operational_invite_link(bot_client, task.channel_id))
	except Exception:
		logger.warning("[MTProto] channel=%s action=bulk_invite_resolve result=failed", task.channel_id, exc_info=True)

	for index, user_snapshot in enumerate(snapshot):
		if task.cancelled:
			return "cancelled"
		hard_failure = False
		floodwait_seconds: int | None = None
		message_sent, hard_failure = await _send_bulk_onboarding_message(bot_client, task, user_snapshot, bot_username, channel_invite_ready)
		pressure = hard_failure
		had_failure = had_failure or hard_failure

		if pressure:
			pacer.record_pressure(floodwait_seconds=floodwait_seconds)
		else:
			pacer.record_success()

		if index < len(snapshot) - 1:
			await asyncio.sleep(pacer.current_delay)
		if (pacer.processed % 10) == 0 or pacer.pressure_events:
			pacer.log_state(channel_id=task.channel_id, total=len(snapshot))

	return "failed" if had_failure else "completed"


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


async def shutdown_moderation_runtime() -> None:
	global _WORKERS_READY, _WORKER_ROUND_ROBIN
	async with _WORKER_LOCK:
		for worker in _WORKER_POOL:
			try:
				await worker.client.stop()
			except Exception:
				pass
		_WORKER_POOL.clear()
		_WORKER_ROUND_ROBIN = 0
		_WORKERS_READY = False


async def _get_next_worker() -> WorkerHandle | None:
	global _WORKER_ROUND_ROBIN
	if not _WORKER_POOL:
		return None

	now = time.time()
	for _ in range(len(_WORKER_POOL)):
		worker = _WORKER_POOL[_WORKER_ROUND_ROBIN % len(_WORKER_POOL)]
		_WORKER_ROUND_ROBIN = (_WORKER_ROUND_ROBIN + 1) % len(_WORKER_POOL)
		if worker.unavailable_until <= now:
			return worker
	return None


async def _mark_worker_unavailable(worker: WorkerHandle, seconds: int, reason: str) -> None:
	worker.unavailable_until = time.time() + max(1, int(seconds))
	logger.warning("[MTProto] worker=%s unavailable_until=%s reason=%s", worker.index, int(worker.unavailable_until), reason)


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
		can_add_admins = bool(getattr(privileges, "can_add_admins", False))
		if not (can_promote_members or can_add_admins):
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
	if channel_id in worker.prepared_channels:
		return True

	invite_url = await resolve_operational_invite_link(bot_client, channel_id)
	if not invite_url:
		return False

	try:
		await worker.client.join_chat(invite_url)
	except Exception:
		await _mark_worker_unavailable(worker, 30, "join_failed")
		return False

	worker.prepared_channels.add(channel_id)

	try:
		pending_ids = await get_pending_users(channel_id)
		if worker.user_id in pending_ids:
			try:
				await bot_client.approve_chat_join_request(channel_id, worker.user_id)
			except Exception:
				pass
	except Exception:
		pass

	if not await _bot_has_promote_members(bot_client, channel_id):
		return False

	try:
		await bot_client.promote_chat_member(
			channel_id,
			worker.user_id,
			privileges=ChatPrivileges(can_invite_users=True),
		)
		logger.info("[MTProto] worker=%s action=promote result=success channel=%s", worker.index, channel_id)
		return True
	except FloodWait as flood_wait:
		await _mark_worker_unavailable(worker, int(flood_wait.value), "promote_floodwait")
		return False
	except Exception:
		await _mark_worker_unavailable(worker, 60, "promote_failed")
		logger.warning("[MTProto] worker=%s action=promote result=failed channel=%s", worker.index, channel_id, exc_info=True)
		return False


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
	for candidate in _WORKER_POOL:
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

	try:
		await bot_client.approve_chat_join_request(channel_id, user_id)
		return True, None, None
	except FloodWait as flood_wait:
		return False, None, int(flood_wait.value)
	except Exception:
		return False, None, None


async def _refresh_progress(task: ModerationTask) -> None:
	now = time.time()
	if now - task.last_update_at < 5 and not (task.completed or task.cancelled):
		return
	task.last_update_at = now
	await _edit_task_message(task)


async def _run_moderation_task(bot_client, task: ModerationTask) -> None:
	try:
		if task.mode == "acceptall":
			onboarding_snapshot = await _capture_onboarding_snapshot(bot_client, task.channel_id)
			task.total = len(onboarding_snapshot)
			await _edit_task_message(task)
			while task.paused and not task.cancelled:
				await task.resume_event.wait()
			if task.cancelled:
				await _edit_task_message(task)
				return

			pre_member_count = await get_channel_member_count(bot_client, task.channel_id)
			try:
				await bot_client.approve_all_chat_join_requests(task.channel_id)
			except FloodWait as flood_wait:
				await asyncio.sleep(int(flood_wait.value))
				await bot_client.approve_all_chat_join_requests(task.channel_id)
			except Exception:
				task.failed = 1
				task.completed = True
				await _edit_task_message(task, final=True)
				return

			if task.cancelled:
				await _edit_task_message(task)
				return

			post_member_count = await get_channel_member_count(bot_client, task.channel_id)
			approved_count = max(int(post_member_count) - int(pre_member_count), 0)
			task.accepted = approved_count
			try:
				if approved_count > 0:
					await increment_accept_by(task.user_id, task.channel_id, approved_count)
					channel_total = await increment_channel_accept_count_by(task.channel_id, approved_count)
					await increment_total_accepted_by(approved_count)
					await check_and_log_milestone(bot_client, task.user_id, task.channel_id, accepted_count=channel_total)
			except Exception:
				logger.warning("[MTProto] channel=%s action=acceptall_post_process result=failed", task.channel_id, exc_info=True)

			try:
				replay_result = await _run_bulk_onboarding_pipeline(bot_client, task, onboarding_snapshot)
			except Exception:
				logger.warning("[MTProto] channel=%s action=acceptall_onboarding_pipeline result=failed", task.channel_id, exc_info=True)
				replay_result = "failed"

			if replay_result == "cancelled" or task.cancelled:
				task.completed = False
				task.cancelled = True
				await _edit_task_message(task)
				return

			if replay_result == "failed":
				task.failed = max(int(task.failed), 1)
				task.completed = False
				await _edit_task_message(task)
				return

			task.completed = True
			await _edit_task_message(task, final=True)
			return

		await _ensure_worker_pool_started()
		pending_users = await get_pending_users(task.channel_id)
		if task.requested is not None:
			pending_users = pending_users[: task.requested]
		task.total = len(pending_users)
		await _edit_task_message(task)
		deferred_users: list[tuple[int, int]] = []

		for user_id in pending_users:
			if task.cancelled:
				break

			while task.paused and not task.cancelled:
				await task.resume_event.wait()

			if task.cancelled:
				break

			chosen_worker = await _get_next_worker()
			success, used_worker, retry_after = await _approve_request_with_failover(bot_client, chosen_worker, task.channel_id, int(user_id))
			if success:
				task.accepted += 1
				if used_worker:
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
				deferred_users.append((int(user_id), int(retry_after)))
			else:
				task.failed += 1

			await _refresh_progress(task)

		if deferred_users and not task.cancelled:
			retry_after = max(delay for _, delay in deferred_users)
			if retry_after > 0:
				await asyncio.sleep(retry_after)
			for user_id, _delay in deferred_users:
				if task.cancelled:
					break
				while task.paused and not task.cancelled:
					await task.resume_event.wait()
				if task.cancelled:
					break
				chosen_worker = await _get_next_worker()
				success, used_worker, retry_after = await _approve_request_with_failover(bot_client, chosen_worker, task.channel_id, int(user_id))
				if success:
					task.accepted += 1
					if used_worker:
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
	if str(mode) != "acceptall" and not bulk:
		await _ensure_worker_pool_started()
	pending_users = []
	if str(mode) != "acceptall":
		pending_users = await get_pending_users(channel_id)
		if requested is not None:
			pending_users = pending_users[: requested]
	task = ModerationTask(
		task_id=uuid.uuid4().hex[:12],
		user_id=int(user_id),
		channel_id=int(channel_id),
		channel_name=str(channel_name),
		mode=str(mode),
		requested=requested,
		progress_chat_id=int(progress_chat_id),
		progress_message_id=int(progress_message_id),
		total=(0 if str(mode) == "acceptall" else len(pending_users)),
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
