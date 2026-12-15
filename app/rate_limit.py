"""Lightweight in-memory sliding-window rate limiter keyed by hashed client IP."""

from __future__ import annotations

import hashlib
import secrets
import time
from collections import deque
from threading import Lock

from fastapi import HTTPException, Request


class SlidingWindowRateLimiter:
    """In-memory per-IP sliding window limiter."""

    def __init__(self, *, max_requests: int, window_seconds: int) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._salt = secrets.token_hex(8)
        self._buckets: dict[str, deque[float]] = {}
        self._lock = Lock()

    def _client_key(self, request: Request) -> str:
        forwarded = request.headers.get("x-forwarded-for", "")
        parts = [p.strip() for p in forwarded.split(",") if p.strip()]
        if parts:
            raw_ip = parts[-1]
        elif request.client is not None:
            raw_ip = request.client.host or "unknown"
        else:
            raw_ip = "unknown"
        return hashlib.sha256(f"{self._salt}:{raw_ip}".encode("utf-8")).hexdigest()[:24]

    def check(self, request: Request) -> None:
        """Raise HTTP 429 if the caller exceeded max_requests within window_seconds."""
        key = self._client_key(request)
        now = time.monotonic()
        cutoff = now - self.window_seconds

        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                bucket = deque()
                self._buckets[key] = bucket

            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= self.max_requests:
                raise HTTPException(
                    status_code=429,
                    detail="Demasiadas solicitudes seguidas; intenta de nuevo en unos momentos.",
                )

            bucket.append(now)

            # Prune stale keys periodically to bound memory usage
            if len(self._buckets) > 2048:
                stale = [k for k, dq in self._buckets.items() if not dq or dq[-1] <= cutoff]
                for k in stale:
                    del self._buckets[k]
