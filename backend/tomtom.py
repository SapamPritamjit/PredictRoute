"""TomTom Traffic Flow API client.

Provides live traffic flow data for Delhi road segments.
Falls back gracefully on errors, timeouts, or rate limits.

Architecture:
    TomTomClient.get_flow_for_point(lat, lon) -> FlowSegment
    TomTomClient.get_flow_for_segments(segment_ids, midpoints) -> dict
    TomTomClient.get_flow_for_segments_concurrent(...) -> dict

    Flow ratio = freeFlowSpeed / currentSpeed
    Clamped to [R_MIN, R_MAX] to match CatBoost output range.

No API key is ever exposed to the frontend or logged.
"""
from __future__ import annotations

import logging
import math
import os
import random
import threading
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Callable, Optional

import httpx

logger = logging.getLogger(__name__)

# ── Constants ──────────────────────────────────────────────────
R_MIN = 0.5
R_MAX = 3.721
DEFAULT_CONCURRENCY = 8
# Keeps the existing 200ms single-request pacing as a configurable assumption;
# this is not a claim about TomTom's account-specific quota.
DEFAULT_REQUESTS_PER_SECOND = 5.0
DEFAULT_BATCH_TIMEOUT = 8.0
DEFAULT_MAX_RETRIES = 2
DEFAULT_RETRY_BASE_DELAY = 0.25
DEFAULT_RETRY_MAX_DELAY = 2.0
DEFAULT_CIRCUIT_BREAKER_RESET_SECONDS = 30.0
SEGMENT_CACHE_TTL = 60.0


class RequestRateLimiter:
    """Thread-safe fixed-spacing limiter shared by every request on a client."""

    def __init__(
        self,
        requests_per_second: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ):
        if not math.isfinite(requests_per_second) or requests_per_second <= 0:
            raise ValueError("requests_per_second must be a finite positive number")
        self.interval = 1.0 / requests_per_second
        self._clock = clock
        self._sleep = sleeper
        self._next_request_at = 0.0
        self._blocked_until = 0.0
        self._lock = threading.Lock()

    def defer(self, delay: float) -> None:
        """Block all client requests until a shared delay has elapsed."""
        if not math.isfinite(delay) or delay <= 0:
            return
        with self._lock:
            self._blocked_until = max(self._blocked_until, self._clock() + delay)

    def acquire(
        self,
        *,
        deadline: float | None = None,
        cancellation: threading.Event | None = None,
    ) -> bool:
        """Reserve one paced request slot, returning false on deadline/cancel."""
        while True:
            if cancellation is not None and cancellation.is_set():
                return False
            now = self._clock()
            if deadline is not None and now >= deadline:
                return False

            with self._lock:
                now = self._clock()
                available_at = max(self._next_request_at, self._blocked_until)
                if now >= available_at:
                    if deadline is not None and now >= deadline:
                        return False
                    self._next_request_at = now + self.interval
                    return True
                delay = available_at - now

            if deadline is not None:
                delay = min(delay, max(0.0, deadline - self._clock()))
            if delay <= 0:
                return False
            if cancellation is not None and self._sleep is time.sleep:
                if cancellation.wait(delay):
                    return False
            else:
                self._sleep(delay)


class _BatchTelemetry:
    """Thread-safe per-batch transport counters; never contains credentials."""

    def __init__(self):
        self._lock = threading.Lock()
        self._values = {
            "cache_hits": 0,
            "http_requests": 0,
            "retry_count": 0,
            "rate_wait_seconds": 0.0,
            "http_seconds": 0.0,
        }

    def add(self, **values) -> None:
        with self._lock:
            for key, value in values.items():
                self._values[key] += value

    def snapshot(self) -> dict[str, int | float]:
        with self._lock:
            return dict(self._values)


class FlowBatchResult(dict[int, "FlowSegment"]):
    """Dict-compatible results with explicit batch completeness metadata."""

    def __init__(
        self,
        values: dict[int, "FlowSegment"] | None = None,
        *,
        requested_count: int = 0,
        failed_count: int = 0,
        timed_out_count: int = 0,
        not_started_count: int = 0,
        cancelled_count: int = 0,
        sampled: bool = False,
        attempted: bool = True,
        cancelled: bool = False,
        deadline_expired: bool = False,
        metrics: dict[str, int | float] | None = None,
    ):
        super().__init__(values or {})
        self.metrics = dict(metrics or {})
        self.requested_count = requested_count
        self.succeeded_count = len(self)
        self.failed_count = failed_count
        self.timed_out_count = timed_out_count
        self.not_started_count = not_started_count
        self.cancelled_count = cancelled_count
        self.sampled = sampled
        self.attempted = attempted
        self.cancelled = cancelled
        self.deadline_expired = deadline_expired
        self.timed_out = deadline_expired or timed_out_count > 0
        self.complete = (
            attempted
            and not cancelled
            and failed_count == 0
            and timed_out_count == 0
            and not_started_count == 0
            and cancelled_count == 0
            and self.succeeded_count == requested_count
        )
        if cancelled:
            self.status = "cancelled"
        elif self.timed_out:
            self.status = "timed_out"
        elif self.complete:
            self.status = "complete"
        elif not attempted:
            self.status = "not_attempted"
        else:
            self.status = "partial"


@dataclass
class FlowSegment:
    """Traffic flow data for a single road segment."""

    segment_id: int
    current_speed: float
    free_flow_speed: float
    ratio: float  # freeFlowSpeed / currentSpeed, clamped
    confidence: float
    road_closure: bool


class TomTomClient:
    """TomTom Traffic Flow API client with rate limiting and caching."""

    FLOW_URL = "https://api.tomtom.com/traffic/services/4/flowSegmentData/absolute/10/json"
    CIRCUIT_BREAKER_THRESHOLD = 3  # consecutive failures before disabling

    def __init__(
        self,
        api_key: str | None = None,
        timeout: float = 10.0,
        cache_ttl: float = 300.0,  # 5 minutes for point cache
        concurrency: int = DEFAULT_CONCURRENCY,
        batch_timeout: float = DEFAULT_BATCH_TIMEOUT,
        requests_per_second: float | None = None,
        max_retries: int = DEFAULT_MAX_RETRIES,
        retry_base_delay: float = DEFAULT_RETRY_BASE_DELAY,
        retry_max_delay: float = DEFAULT_RETRY_MAX_DELAY,
        circuit_breaker_reset_seconds: float = DEFAULT_CIRCUIT_BREAKER_RESET_SECONDS,
        connect_timeout: float | None = None,
        read_timeout: float | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ):
        self.api_key = api_key or os.environ.get("TOMTOM_API_KEY", "")
        if requests_per_second is None:
            requests_per_second = float(
                os.environ.get(
                    "TOMTOM_REQUESTS_PER_SECOND",
                    str(DEFAULT_REQUESTS_PER_SECOND),
                )
            )
        if not math.isfinite(requests_per_second) or requests_per_second <= 0:
            raise ValueError("requests_per_second must be a finite positive number")
        if isinstance(concurrency, bool) or not isinstance(concurrency, int) or concurrency < 1:
            raise ValueError("concurrency must be a positive integer")
        if (
            not math.isfinite(batch_timeout)
            or not math.isfinite(timeout)
            or batch_timeout <= 0
            or timeout <= 0
        ):
            raise ValueError("timeout and batch_timeout must be finite and positive")
        if isinstance(max_retries, bool) or not isinstance(max_retries, int) or max_retries < 0:
            raise ValueError("max_retries must be a non-negative integer")
        if (
            not math.isfinite(retry_base_delay)
            or not math.isfinite(retry_max_delay)
            or retry_base_delay < 0
            or retry_max_delay < 0
        ):
            raise ValueError("retry delays must be finite and non-negative")
        if not math.isfinite(circuit_breaker_reset_seconds) or circuit_breaker_reset_seconds <= 0:
            raise ValueError("circuit_breaker_reset_seconds must be finite and positive")

        self.timeout = timeout
        self.connect_timeout = timeout if connect_timeout is None else connect_timeout
        self.read_timeout = timeout if read_timeout is None else read_timeout
        if (
            not math.isfinite(self.connect_timeout)
            or not math.isfinite(self.read_timeout)
            or self.connect_timeout <= 0
            or self.read_timeout <= 0
        ):
            raise ValueError("connect_timeout and read_timeout must be finite and positive")
        self.cache_ttl = cache_ttl
        self.requests_per_second = requests_per_second
        self.concurrency = concurrency
        # Keep in-flight work proportionate to the configured pacing while the
        # rate limiter independently enforces the exact request-start rate.
        self.worker_count = min(concurrency, max(1, math.ceil(requests_per_second)))
        self.batch_timeout = batch_timeout
        self.max_retries = max_retries
        self.retry_base_delay = retry_base_delay
        self.retry_max_delay = retry_max_delay
        self.circuit_breaker_reset_seconds = circuit_breaker_reset_seconds
        self._clock = clock
        self._sleeper = sleeper
        self._rate_limiter = RequestRateLimiter(
            requests_per_second, clock=clock, sleeper=sleeper
        )
        self._http_timeout = httpx.Timeout(
            timeout=timeout,
            connect=self.connect_timeout,
            read=self.read_timeout,
        )
        self._client: httpx.Client | None = None
        self._executor: ThreadPoolExecutor | None = None
        self._cache: dict[str, tuple[float, FlowSegment]] = {}
        self._segment_cache: dict[int, tuple[float, FlowSegment]] = {}
        self._last_query_time: float = 0.0
        self._consecutive_failures: int = 0
        self._circuit_open: bool = False
        self._circuit_open_until: float | None = None
        self._lock = threading.RLock()
        self._capacity = threading.Condition()
        self._inflight_tasks = 0
        self._active_http_requests = 0
        self._batch_cancellations: dict[threading.Event, Future] = {}
        self._closing = False
        self._closed = False

    @property
    def available(self) -> bool:
        """Check if TomTom API key is configured."""
        return bool(self.api_key)

    def _get_client(self) -> httpx.Client:
        with self._lock:
            if self._closing:
                raise RuntimeError("TomTom client is shutting down")
            if self._closed:
                # Keep the historical ability to explicitly reuse a closed client.
                self._closed = False
            if self._client is None or self._client.is_closed:
                self._client = httpx.Client(timeout=self._http_timeout)
            return self._client

    def _get_executor(self) -> ThreadPoolExecutor:
        with self._lock:
            if self._closing:
                raise RuntimeError("TomTom client is shutting down")
            if self._closed:
                self._closed = False
            if self._executor is None:
                self._executor = ThreadPoolExecutor(
                    max_workers=self.worker_count,
                    thread_name_prefix="tomtom-flow",
                )
            return self._executor

    def _finish_close_locked(self) -> None:
        if self._active_http_requests == 0:
            if self._client is not None and not self._client.is_closed:
                self._client.close()
            self._closed = True
            self._closing = False

    def close(self):
        """Cancel queued work and close the transport after active calls finish.

        This method never waits for worker threads. In-flight HTTP calls retain
        their client until their response or configured HTTPX timeout completes.
        """
        executor = None
        with self._lock:
            if self._closed or self._closing:
                return
            self._closing = True
            for cancellation, signal in self._batch_cancellations.items():
                cancellation.set()
                if not signal.done():
                    signal.set_result(None)
            executor = self._executor
            self._executor = None
            if self._active_http_requests == 0:
                self._finish_close_locked()

        with self._capacity:
            self._capacity.notify_all()
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)

    def _begin_http_request(self) -> bool:
        with self._lock:
            if self._closing or self._closed:
                return False
            self._active_http_requests += 1
            return True

    def _end_http_request(self) -> None:
        with self._lock:
            self._active_http_requests -= 1
            if self._closing and self._active_http_requests == 0:
                self._finish_close_locked()

    def _cache_key(self, lat: float, lon: float) -> str:
        """Generate cache key for a point."""
        return f"{lat:.5f}:{lon:.5f}"

    def _get_cached(self, key: str) -> Optional[FlowSegment]:
        """Get cached result if still valid."""
        with self._lock:
            if key in self._cache:
                ts, result = self._cache[key]
                if time.time() - ts < self.cache_ttl:
                    return result
                del self._cache[key]
        return None

    def _set_cached(self, key: str, result: FlowSegment):
        """Cache a result."""
        with self._lock:
            self._cache[key] = (time.time(), result)

    def _get_segment_cached(self, seg_id: int) -> Optional[FlowSegment]:
        """Get cached segment result with short TTL."""
        with self._lock:
            if seg_id in self._segment_cache:
                ts, result = self._segment_cache[seg_id]
                if time.time() - ts < SEGMENT_CACHE_TTL:
                    return result
                del self._segment_cache[seg_id]
        return None

    def _set_segment_cached(self, seg_id: int, result: FlowSegment):
        """Cache a segment result with short TTL."""
        with self._lock:
            self._segment_cache[seg_id] = (time.time(), result)

    def _parse_flow_response(self, data: dict) -> Optional[FlowSegment]:
        """Parse a finite, positive TomTom speed response into FlowSegment."""
        if not isinstance(data, dict):
            return None
        flow = data.get("flowSegmentData", {})
        if not isinstance(flow, dict):
            return None

        current_speed = flow.get("currentSpeed")
        free_flow_speed = flow.get("freeFlowSpeed")
        if (
            isinstance(current_speed, bool)
            or isinstance(free_flow_speed, bool)
            or not isinstance(current_speed, (int, float))
            or not isinstance(free_flow_speed, (int, float))
        ):
            return None

        try:
            current_speed = float(current_speed)
            free_flow_speed = float(free_flow_speed)
            confidence = float(flow.get("confidence", 0.0))
        except (TypeError, ValueError, OverflowError):
            return None

        if (
            not math.isfinite(current_speed)
            or not math.isfinite(free_flow_speed)
            or not math.isfinite(confidence)
            or current_speed <= 0
            or free_flow_speed <= 0
        ):
            return None

        try:
            raw_ratio = free_flow_speed / current_speed
        except OverflowError:
            return None
        if not math.isfinite(raw_ratio):
            return None
        ratio = max(R_MIN, min(R_MAX, raw_ratio))

        return FlowSegment(
            segment_id=0,
            current_speed=current_speed,
            free_flow_speed=free_flow_speed,
            ratio=float(ratio),
            confidence=confidence,
            road_closure=bool(flow.get("roadClosure", False)),
        )

    def _record_failure(self):
        """Record a failure and open the breaker for a bounded cooldown."""
        with self._lock:
            self._consecutive_failures += 1
            if self._consecutive_failures >= self.CIRCUIT_BREAKER_THRESHOLD:
                was_open = self._circuit_open
                self._circuit_open = True
                self._circuit_open_until = self._clock() + self.circuit_breaker_reset_seconds
                if not was_open:
                    logger.warning(
                        "TomTom circuit breaker opened after %d consecutive failures",
                        self._consecutive_failures,
                    )

    def _record_success(self):
        """Reset the failure counter and close any open circuit."""
        with self._lock:
            self._consecutive_failures = 0
            self._circuit_open = False
            self._circuit_open_until = None

    @staticmethod
    def _retry_after_seconds(value: object) -> float | None:
        """Parse Retry-After as delta seconds or an HTTP date."""
        if value is None:
            return None
        try:
            delay = float(str(value).strip())
            if math.isfinite(delay) and delay >= 0:
                return delay
        except (TypeError, ValueError, OverflowError):
            pass
        try:
            retry_at = parsedate_to_datetime(str(value))
            if retry_at.tzinfo is None:
                return None
            delay = retry_at.timestamp() - time.time()
            return max(0.0, delay) if math.isfinite(delay) else None
        except (TypeError, ValueError, OverflowError):
            return None

    def _retry_backoff(self, retry_number: int) -> float:
        """Return full-jitter exponential backoff, capped at retry_max_delay."""
        ceiling = min(
            self.retry_max_delay,
            self.retry_base_delay * (2 ** max(0, retry_number - 1)),
        )
        return random.uniform(0.0, ceiling)

    def _wait_retry_delay(
        self,
        delay: float,
        *,
        deadline: float | None,
        cancellation: threading.Event | None,
    ) -> bool:
        if delay <= 0:
            return not (cancellation is not None and cancellation.is_set())
        if deadline is not None:
            delay = min(delay, max(0.0, deadline - self._clock()))
        if delay <= 0:
            return False
        if cancellation is not None and self._sleeper is time.sleep:
            return not cancellation.wait(delay)
        self._sleeper(delay)
        return not (cancellation is not None and cancellation.is_set())

    def _query_flow_with_retries(
        self,
        lat: float,
        lon: float,
        *,
        deadline: float | None,
        cancellation: threading.Event | None = None,
        telemetry: _BatchTelemetry | None = None,
    ) -> Optional[FlowSegment]:
        """Perform paced HTTP requests, retrying only bounded 429 responses."""
        retries_used = 0
        while True:
            if cancellation is not None and cancellation.is_set():
                return None
            with self._lock:
                if (
                    self._circuit_open
                    and self._circuit_open_until is not None
                    and self._clock() >= self._circuit_open_until
                ):
                    self._circuit_open = False
                    self._circuit_open_until = None
                    self._consecutive_failures = 0
                    logger.info("TomTom circuit breaker cooldown elapsed; allowing a probe")
                if self._circuit_open or self._closing or self._closed:
                    return None

            rate_wait_started = self._clock()
            acquired = self._rate_limiter.acquire(
                deadline=deadline, cancellation=cancellation
            )
            if telemetry is not None:
                telemetry.add(
                    rate_wait_seconds=max(0.0, self._clock() - rate_wait_started)
                )
            if not acquired:
                return None

            if not self._begin_http_request():
                return None
            http_started = self._clock()
            if telemetry is not None:
                telemetry.add(http_requests=1)
            try:
                client = self._get_client()
                response = client.get(
                    self.FLOW_URL,
                    params={"key": self.api_key, "point": f"{lat},{lon}"},
                )
                self._last_query_time = time.time()
            except httpx.ConnectTimeout:
                logger.warning("TomTom connection timeout for (%.4f, %.4f)", lat, lon)
                self._record_failure()
                return None
            except httpx.ReadTimeout:
                logger.warning("TomTom read timeout for (%.4f, %.4f)", lat, lon)
                self._record_failure()
                return None
            except httpx.TimeoutException:
                logger.warning("TomTom request timeout for (%.4f, %.4f)", lat, lon)
                self._record_failure()
                return None
            except Exception as error:
                logger.warning(
                    "TomTom API error for (%.4f, %.4f): %s",
                    lat,
                    lon,
                    type(error).__name__,
                )
                self._record_failure()
                return None
            finally:
                if telemetry is not None:
                    telemetry.add(http_seconds=max(0.0, self._clock() - http_started))
                self._end_http_request()

            if response.status_code == 429:
                if retries_used >= self.max_retries:
                    logger.warning("TomTom rate limit retries exhausted (429)")
                    self._record_failure()
                    return None

                retries_used += 1
                if telemetry is not None:
                    telemetry.add(retry_count=1)
                headers = getattr(response, "headers", {})
                retry_after = self._retry_after_seconds(
                    headers.get("Retry-After") if hasattr(headers, "get") else None
                )
                if retry_after is not None:
                    # A server-provided limit applies to every worker on this client.
                    self._rate_limiter.defer(retry_after)
                elif not self._wait_retry_delay(
                    self._retry_backoff(retries_used),
                    deadline=deadline,
                    cancellation=cancellation,
                ):
                    return None
                continue

            if response.status_code != 200:
                logger.warning("TomTom API error: HTTP %d", response.status_code)
                self._record_failure()
                return None

            self._record_success()
            try:
                return self._parse_flow_response(response.json())
            except Exception as error:
                logger.warning("TomTom response parsing error: %s", type(error).__name__)
                self._record_failure()
                return None

    def get_flow_for_point(self, lat: float, lon: float) -> Optional[FlowSegment]:
        """Query TomTom Traffic Flow API for a single point.

        Returns FlowSegment or None on error. The client-wide rate limiter and
        bounded 429 retry policy also apply to direct and sequential requests.
        """
        if not self.available:
            return None

        cache_key = self._cache_key(lat, lon)
        cached = self._get_cached(cache_key)
        if cached is not None:
            return cached

        result = self._query_flow_with_retries(
            lat,
            lon,
            deadline=self._clock() + self.batch_timeout,
        )
        if result is not None:
            self._set_cached(cache_key, result)
        return result

    def _query_single_segment(
        self,
        seg_id: int,
        lat: float,
        lon: float,
        *,
        deadline: float | None = None,
        cancellation: threading.Event | None = None,
        telemetry: _BatchTelemetry | None = None,
    ) -> Optional[FlowSegment]:
        """Query one segment, using the segment and point caches first."""
        cached = self._get_segment_cached(seg_id)
        if cached is not None:
            if telemetry is not None:
                telemetry.add(cache_hits=1)
            return cached

        cache_key = self._cache_key(lat, lon)
        cached = self._get_cached(cache_key)
        if cached is not None:
            if telemetry is not None:
                telemetry.add(cache_hits=1)
            cached.segment_id = seg_id
            self._set_segment_cached(seg_id, cached)
            return cached

        if not self.available:
            return None
        if deadline is None:
            deadline = self._clock() + self.batch_timeout

        result = self._query_flow_with_retries(
            lat,
            lon,
            deadline=deadline,
            cancellation=cancellation,
            telemetry=telemetry,
        )
        if result is not None:
            result.segment_id = seg_id
            self._set_cached(cache_key, result)
            self._set_segment_cached(seg_id, result)
        return result

    def _reserve_worker_slot(
        self,
        *,
        deadline: float,
        cancellation: threading.Event,
        blocking: bool,
    ) -> bool:
        """Reserve bounded executor capacity without queueing excess tasks."""
        with self._capacity:
            while self._inflight_tasks >= self.worker_count:
                if cancellation.is_set():
                    return False
                with self._lock:
                    if self._closing:
                        return False
                if not blocking:
                    return False
                remaining = deadline - self._clock()
                if remaining <= 0:
                    return False
                self._capacity.wait(timeout=remaining)

            if cancellation.is_set() or self._clock() >= deadline:
                return False
            with self._lock:
                if self._closing:
                    return False
            self._inflight_tasks += 1
            return True

    def _release_worker_slot(self) -> None:
        with self._capacity:
            self._inflight_tasks = max(0, self._inflight_tasks - 1)
            self._capacity.notify_all()

    def _execute_segment_query(
        self,
        seg_id: int,
        midpoint: tuple[float, float],
        deadline: float,
        cancellation: threading.Event,
        telemetry: _BatchTelemetry,
    ) -> tuple[Optional[FlowSegment], float]:
        flow = self._query_single_segment(
            seg_id,
            midpoint[0],
            midpoint[1],
            deadline=deadline,
            cancellation=cancellation,
            telemetry=telemetry,
        )
        return flow, self._clock()

    def _submit_segment(
        self,
        seg_id: int,
        midpoint: tuple[float, float],
        deadline: float,
        cancellation: threading.Event,
        telemetry: _BatchTelemetry,
    ) -> Future | None:
        try:
            executor = self._get_executor()
            future = executor.submit(
                self._execute_segment_query,
                seg_id,
                midpoint,
                deadline,
                cancellation,
                telemetry,
            )
        except RuntimeError:
            self._release_worker_slot()
            return None
        except Exception:
            self._release_worker_slot()
            logger.exception("Unable to submit TomTom segment query")
            return None
        future.add_done_callback(lambda _: self._release_worker_slot())
        return future

    def get_flow_for_segments_concurrent(
        self,
        segment_ids: list[int],
        midpoints: dict[int, tuple[float, float]],
        max_queries: int = 100,
    ) -> FlowBatchResult:
        """Query a sampled segment batch with shared, bounded concurrency.

        A batch returns results completed by its deadline, plus status metadata.
        Requests still running after the deadline are cancelled if not started;
        in-flight HTTP calls continue safely in the background until their
        connect/read timeout or response, and are never waited on by this batch.
        """
        started_at = self._clock()
        deadline = started_at + self.batch_timeout
        telemetry = _BatchTelemetry()
        query_ids = [sid for sid in segment_ids if sid in midpoints]
        sampled = len(query_ids) > max_queries
        if max_queries <= 0:
            query_ids = []
        elif sampled:
            step = max(1, len(query_ids) // max_queries)
            query_ids = query_ids[::step][:max_queries]

        with self._lock:
            unavailable = not self.available or self._circuit_open or self._closing
            if self._closed and not self._closing:
                self._closed = False

        if unavailable:
            result = FlowBatchResult(
                requested_count=len(query_ids),
                not_started_count=len(query_ids),
                sampled=sampled,
                attempted=False,
                metrics=telemetry.snapshot(),
            )
            result.status = "not_attempted"
            return result

        results: dict[int, FlowSegment] = {}
        uncached_ids = []
        for seg_id in query_ids:
            cached = self._get_segment_cached(seg_id)
            if cached is not None:
                results[seg_id] = cached
                telemetry.add(cache_hits=1)
            else:
                uncached_ids.append(seg_id)

        if not uncached_ids:
            return FlowBatchResult(
                results,
                requested_count=len(query_ids),
                sampled=sampled,
                attempted=bool(query_ids),
                metrics=telemetry.snapshot() | {"uncached_count": 0},
            )

        cancellation = threading.Event()
        cancellation_signal: Future = Future()
        with self._lock:
            if self._closing:
                cancellation.set()
                cancellation_signal.set_result(None)
            else:
                self._batch_cancellations[cancellation] = cancellation_signal

        pending: dict[Future, int] = {}
        next_index = 0
        failed_count = 0
        timed_out_count = 0
        not_started_count = 0
        cancelled_count = 0
        was_cancelled = cancellation.is_set()

        def collect_completed(completed: list[Future]) -> None:
            nonlocal failed_count, not_started_count, timed_out_count
            for future in completed:
                seg_id = pending.pop(future)
                if future.cancelled():
                    not_started_count += 1
                    continue
                try:
                    flow, completed_at = future.result()
                except Exception:
                    flow, completed_at = None, self._clock()
                if completed_at > deadline:
                    timed_out_count += 1
                elif flow is None:
                    failed_count += 1
                else:
                    results[seg_id] = flow

        try:
            while next_index < len(uncached_ids) or pending:
                if cancellation.is_set():
                    was_cancelled = True
                    break

                while (
                    next_index < len(uncached_ids)
                    and len(pending) < self.worker_count
                ):
                    if not self._reserve_worker_slot(
                        deadline=deadline,
                        cancellation=cancellation,
                        blocking=False,
                    ):
                        break
                    seg_id = uncached_ids[next_index]
                    future = self._submit_segment(
                        seg_id, midpoints[seg_id], deadline, cancellation, telemetry
                    )
                    if future is None:
                        break
                    pending[future] = seg_id
                    next_index += 1

                if not pending and next_index < len(uncached_ids):
                    if self._reserve_worker_slot(
                        deadline=deadline,
                        cancellation=cancellation,
                        blocking=True,
                    ):
                        seg_id = uncached_ids[next_index]
                        future = self._submit_segment(
                            seg_id, midpoints[seg_id], deadline, cancellation, telemetry
                        )
                        if future is not None:
                            pending[future] = seg_id
                            next_index += 1
                            continue
                    break

                if not pending:
                    break

                remaining = deadline - self._clock()
                if remaining <= 0:
                    break
                watched = [*pending, cancellation_signal]
                done, _ = wait(
                    watched,
                    timeout=remaining,
                    return_when=FIRST_COMPLETED,
                )
                if cancellation_signal in done:
                    was_cancelled = True
                    break
                completed = [future for future in done if future in pending]
                if not completed:
                    break
                collect_completed(completed)

            deadline_reached = self._clock() >= deadline
            if deadline_reached and not cancellation.is_set():
                # Stop queued/rate-delayed work, while letting in-flight HTTPX
                # calls finish independently under their transport timeouts.
                cancellation.set()

            # Include any work that completed at the deadline boundary.
            collect_completed([future for future in pending if future.done()])
            if pending:
                was_cancelled = was_cancelled or cancellation_signal.done()
                for future in list(pending):
                    if future.cancel():
                        not_started_count += 1
                    elif was_cancelled:
                        cancelled_count += 1
                    else:
                        timed_out_count += 1
                    pending.pop(future, None)

            not_started_count += len(uncached_ids) - next_index
        finally:
            with self._lock:
                self._batch_cancellations.pop(cancellation, None)

        elapsed = self._clock() - started_at
        batch_result = FlowBatchResult(
            results,
            requested_count=len(query_ids),
            failed_count=failed_count,
            timed_out_count=timed_out_count,
            not_started_count=not_started_count,
            cancelled_count=cancelled_count,
            sampled=sampled,
            attempted=bool(uncached_ids) or bool(results),
            cancelled=was_cancelled,
            deadline_expired=(not was_cancelled and deadline_reached),
            metrics=telemetry.snapshot() | {"uncached_count": len(uncached_ids)},
        )
        logger.debug(
            "TomTom concurrent: %d/%d completed, status=%s in %.2fs",
            len(batch_result), len(query_ids), batch_result.status, elapsed,
        )
        return batch_result

    def get_flow_for_segments(
        self,
        segment_ids: list[int],
        midpoints: dict[int, tuple[float, float]],
        max_queries: int = 100,
    ) -> dict[int, FlowSegment]:
        """Query TomTom for multiple segments (sequential, backward-compatible).

        Args:
            segment_ids: List of segment IDs to query
            midpoints: Dict mapping segment_id -> (lat, lon) midpoint
            max_queries: Maximum number of API queries (rate limit protection)

        Returns:
            Dict mapping segment_id -> FlowSegment for successful queries
        """
        results: dict[int, FlowSegment] = {}

        if not self.available:
            return results

        # Sample if too many segments
        query_ids = segment_ids
        if len(query_ids) > max_queries:
            step = max(1, len(query_ids) // max_queries)
            query_ids = query_ids[::step][:max_queries]

        for seg_id in query_ids:
            if seg_id not in midpoints:
                continue

            lat, lon = midpoints[seg_id]
            flow = self.get_flow_for_point(lat, lon)

            if flow is not None:
                flow.segment_id = seg_id
                results[seg_id] = flow

        return results

    def get_flow_for_route_segments(
        self,
        route_segment_ids: list[int],
        all_segment_midpoints: dict[int, tuple[float, float]],
        max_queries: int = 50,
    ) -> dict[int, FlowSegment]:
        """Query TomTom specifically for route-relevant segments.

        Prioritizes segments along the route, then samples remaining segments
        for area-wide traffic context.
        """
        results: dict[int, FlowSegment] = {}

        if not self.available:
            return results

        # Query route segments first (up to max_queries)
        route_results = self.get_flow_for_segments(
            route_segment_ids, all_segment_midpoints, max_queries=max_queries
        )
        results.update(route_results)

        return results
