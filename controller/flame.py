"""Independent, read-only ESPHome flame subscription."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import uuid4

import anyio
from aioesphomeapi.client import APIClient
from aioesphomeapi.model import BinarySensorInfo, BinarySensorState, EntityState

if TYPE_CHECKING:
    from collections.abc import Callable

    from .config import Settings

LOGGER = logging.getLogger(__name__)
MAX_BACKOFF_SECONDS = 60.0
EVENT_RETENTION_SECONDS = 30.0


class FlameSnapshot:
    """Protect feedback shared between the asyncio subscriber and HTTP threads."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._lock: threading.Lock = threading.Lock()
        self._clock: Callable[[], float] = clock
        self._state: bool | None = None
        self._event_id: str | None = None
        self._event_at: str | None = None
        self._expires: float | None = None

    def observe(self, state: bool | None) -> None:  # noqa: FBT001
        """Record a measurement; unknown resets the edge baseline."""
        with self._lock:
            if self._state is False and state is True:
                self._event_id = str(uuid4())
                self._event_at = datetime.now(UTC).isoformat()
                self._expires = self._clock() + EVENT_RETENTION_SECONDS
            self._state = state

    def snapshot(self) -> dict[str, str | None]:
        """Return one atomic copy for the HTTP server."""
        with self._lock:
            if self._expires is not None and self._clock() >= self._expires:
                self._event_id = self._event_at = self._expires = None
            state = "unknown" if self._state is None else "on" if self._state else "off"
            return {
                "state": state,
                "event_id": self._event_id,
                "event_at": self._event_at,
            }


async def _session(api: APIClient, settings: Settings, flame: FlameSnapshot) -> None:
    stopped = asyncio.Event()
    ready = asyncio.Event()

    async def on_stop(_expected: bool) -> None:  # noqa: FBT001
        if not stopped.is_set():
            flame.observe(None)
            stopped.set()

    try:
        with anyio.fail_after(settings.io_timeout_seconds):
            await api.connect(on_stop=on_stop, login=True)
            entities, _ = await api.list_entities_services()
            sensors = [
                e
                for e in entities
                if isinstance(e, BinarySensorInfo)
                and (
                    e.object_id == settings.flame_object_id
                    if settings.flame_object_id is not None
                    else e.name == "Flame State"
                )
            ]
            if len(sensors) != 1:
                reason = "Flame State missing or ambiguous"
                raise ValueError(reason)
            sensor = sensors[0]

            def receive(state: EntityState) -> None:
                if (
                    not stopped.is_set()
                    and isinstance(state, BinarySensorState)
                    and state.key == sensor.key
                    and state.device_id == sensor.device_id
                ):
                    flame.observe(None if state.missing_state else state.state)
                    ready.set()

            api.subscribe_states(receive)
            _ = await ready.wait()
        _ = await stopped.wait()
    finally:
        stopped.set()
        flame.observe(None)
        try:
            with anyio.move_on_after(settings.io_timeout_seconds, shield=True):
                await api.disconnect()
        except Exception:  # noqa: BLE001 -- cleanup must not kill the controller
            LOGGER.warning("flame.disconnect_failed")


async def observe_forever(
    settings: Settings,
    flame: FlameSnapshot,
    *,
    api_factory: Callable[..., APIClient] = APIClient,
    backoff_initial: float = 1.0,
) -> None:
    """Subscribe without using the toggle session; reconnect with bounded backoff."""
    delay = backoff_initial
    while True:
        started = anyio.current_time()
        try:
            api = api_factory(
                settings.host, 6053, noise_psk=settings.api_key.get_secret_value()
            )
            await _session(api, settings, flame)
        except Exception as exc:  # noqa: BLE001 -- observer must not kill control
            LOGGER.warning("flame.observer_failed reason=%s", type(exc).__name__)
        if anyio.current_time() - started >= MAX_BACKOFF_SECONDS:
            delay = backoff_initial
        await anyio.sleep(delay)
        delay = min(delay * 2, MAX_BACKOFF_SECONDS)
