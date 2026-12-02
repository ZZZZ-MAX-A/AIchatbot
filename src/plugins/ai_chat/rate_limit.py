import time


_last_seen: dict[str, float] = {}
_pending: dict[str, float] = {}


def check_rate_limit(key: str, interval_seconds: int) -> tuple[bool, int]:
    if interval_seconds <= 0:
        return True, 0

    now = time.monotonic()
    last = _last_seen.get(key)
    if last is not None:
        elapsed = now - last
        if elapsed < interval_seconds:
            return False, max(1, int(interval_seconds - elapsed))

    _last_seen[key] = now
    return True, 0


def rate_limit_remaining(key: str, interval_seconds: int) -> int:
    """Read a cooldown without starting it."""
    if interval_seconds <= 0:
        return 0
    last = _last_seen.get(key)
    if last is None:
        return 0
    remaining = interval_seconds - (time.monotonic() - last)
    return max(1, int(remaining)) if remaining > 0 else 0


def reserve_rate_limit(key: str, interval_seconds: int) -> tuple[bool, int, tuple[str, float] | None]:
    """Atomically reserve a rate-limit slot; callers can release it on failure."""
    if key in _pending:
        return False, 0, None
    remaining = rate_limit_remaining(key, interval_seconds)
    if remaining:
        return False, remaining, None
    token = time.monotonic()
    _pending[key] = token
    return True, 0, (key, token)


def release_rate_limit(reservation: tuple[str, float] | None) -> None:
    """Remove only the caller's own reservation, never a later request's."""
    if reservation is None:
        return
    key, token = reservation
    if _pending.get(key) == token:
        _pending.pop(key, None)


def commit_rate_limit(reservation: tuple[str, float] | None) -> None:
    """Start the cooldown at completion while protecting newer reservations."""
    if reservation is None:
        return
    key, token = reservation
    if _pending.get(key) == token:
        _pending.pop(key, None)
        _last_seen[key] = time.monotonic()


def check_rate_limits(limits: list[tuple[str, int]]) -> tuple[bool, int]:
    now = time.monotonic()
    max_wait = 0
    effective_limits = [(key, interval) for key, interval in limits if interval > 0]

    for key, interval_seconds in effective_limits:
        last = _last_seen.get(key)
        if last is None:
            continue
        elapsed = now - last
        if elapsed < interval_seconds:
            max_wait = max(max_wait, int(interval_seconds - elapsed), 1)

    if max_wait:
        return False, max_wait

    for key, _ in effective_limits:
        _last_seen[key] = now
    return True, 0
