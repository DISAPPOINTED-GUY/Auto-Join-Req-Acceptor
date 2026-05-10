import time
import asyncio
from collections import deque
from typing import Tuple

from armada.__init__ import EMPERORS, logger

# In-memory per-user cooldown state
_state_lock = asyncio.Lock()
_state: dict[int, dict] = {}

# Configuration
SPAM_WINDOW_SECONDS = 10
SPAM_THRESHOLD = 3

STRIKE_DURATIONS = {1: 30, 2: 120, 3: 300, 4: 1800}
MAX_STRIKE_DURATION = 3600

# Decay windows
DECAY_ONE_STEP_SECONDS = 6 * 3600  # 6 hours
DECAY_FULL_RESET_SECONDS = 24 * 3600  # 24 hours

# Exclusions (callback prefixes or commands that should not be rate-limited)
EXCLUDED_CALLBACK_PREFIXES = ("broadcast_runtime",)
EXCLUDED_COMMANDS = ("broadcast", "stop")


async def _now() -> float:
    return time.time()


async def check_command_cooldown(user_id: int, command: str | None = None, data: str | None = None) -> Tuple[bool, int, bool]:
    """Check if a command from `user_id` should be allowed.

    Returns (allowed: bool, remaining_seconds: int, lifted: bool)
    - remaining_seconds > 0 when blocked
    - lifted True when a previously-active cooldown just expired and user is allowed now

    This function is intentionally lightweight and in-memory. It MUST not raise
    in normal operation; callers should fail-open if an exception bubbles up.
    """
    # Quick exclusions
    try:
        if user_id in EMPERORS:
            return True, 0, False

        cmd = (str(command or "") or "").lower()
        dt = str(data or "")

        if cmd in EXCLUDED_COMMANDS:
            return True, 0, False
        if dt:
            for p in EXCLUDED_CALLBACK_PREFIXES:
                if dt.startswith(p):
                    return True, 0, False

        now = await _now()

        async with _state_lock:
            info = _state.get(user_id)
            if not info:
                info = {
                    "timestamps": deque(),
                    "strike": 0,
                    "blocked_until": 0.0,
                    "last_violation": 0.0,
                }
                _state[user_id] = info

            # Decay / forgiveness
            last_violation = float(info.get("last_violation") or 0.0)
            prev_blocked = float(info.get("blocked_until") or 0.0) > now
            lifted = False
            if last_violation and last_violation > 0:
                elapsed = now - last_violation
                if elapsed >= DECAY_FULL_RESET_SECONDS:
                    info["strike"] = 0
                    info["last_violation"] = 0.0
                    info["blocked_until"] = 0.0
                    if prev_blocked:
                        lifted = True
                elif elapsed >= DECAY_ONE_STEP_SECONDS:
                    # decrement one strike level (minimum 0)
                    if info["strike"] > 0:
                        info["strike"] = max(0, info["strike"] - 1)
                        # update last_violation to now to avoid repeated decrements
                        info["last_violation"] = now

            # If currently blocked
            blocked_until = float(info.get("blocked_until") or 0.0)
            if blocked_until > now:
                return False, int(blocked_until - now), False

            # Record this command timestamp and trim old ones
            timestamps: deque = info["timestamps"]
            timestamps.append(now)
            # purge older than window
            while timestamps and (now - timestamps[0]) > SPAM_WINDOW_SECONDS:
                timestamps.popleft()

            if len(timestamps) >= SPAM_THRESHOLD:
                # Violation: escalate strike and set blocked_until
                info["strike"] = int(info.get("strike", 0)) + 1
                info["last_violation"] = now
                strike = info["strike"]
                duration = STRIKE_DURATIONS.get(strike, MAX_STRIKE_DURATION)
                # Cap duration
                duration = min(duration, MAX_STRIKE_DURATION)
                info["blocked_until"] = now + duration
                # clear recent timestamps to avoid repeated triggers
                info["timestamps"] = deque()
                logger.info("[COOLDOWN] user=%s action=throttle strike=%s duration=%ss", user_id, strike, duration)
                return False, int(duration), False

            # Not blocked
            # If user was previously blocked but block expired earlier in this call
            if prev_blocked and not (info.get("blocked_until", 0.0) > now):
                lifted = True
            return True, 0, bool(lifted)
    except Exception as exc:
        # Important: Do NOT block commands if cooldown subsystem errors
        logger.exception("command_cooldown check failed: %s", exc)
        return True, 0, False
*** End Patch