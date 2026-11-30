"""Reading the devices in the background, so that snmpd's requests never wait for a device.

A thread runs one asyncio loop. For each relay it reads the measurements every relay_interval seconds and follows
the relay's event logs; for each HANblue it reads the meter every hanblue_interval seconds. After each reading it
publishes a new View, and the pass_persist loop answers from the latest one.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Awaitable, Iterable
from typing import Any, Union

from ion_lan import (
    AsyncHANblue,
    AsyncSmartRelay,
    DeviceEvent,
    DeviceEventKind,
    EventCursor,
    IonLanError,
    PowerQualityEvent,
    RelayGroup,
)

from .config import Config
from .objects import View
from .state import MeterState, RelayState, Snapshot

_LOGGER = logging.getLogger(__name__)

# Seconds before following a relay's events again after an error that the package doesn't retry, such as a refused
# passcode. The package itself retries while the relay can't be reached or is busy.
EVENTS_RETRY = 60.0

_CLOCK_EVENTS = (DeviceEventKind.CLOCK_CHANGED, DeviceEventKind.CLOCK_SYNCHRONIZED)

Client = Union[AsyncSmartRelay, AsyncHANblue]


class Reader:
    """Follows the configured devices on a thread of its own, and keeps a view of what it last read."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.snapshot = Snapshot(
            relays=[RelayState(r.index, r.name, r.address) for r in config.relays],
            meters=[MeterState(h.index, h.name, h.address) for h in config.hanblues],
        )
        self._view = View(self.snapshot)
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stopping: asyncio.Event | None = None
        self._started = threading.Event()
        self._problems: dict[str, str] = {}  # the error last logged for each device, to log each error once
        self._stale_info: set[int] = set()  # relays to ask for their info again, after they powered up

    def view(self) -> View:
        """What the reader last read. Safe from any thread: the reader replaces the view whole."""
        return self._view

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="ion-snmp reader", daemon=True)
        self._thread.start()
        self._started.wait()

    def stop(self, timeout: float = 10) -> None:
        """Stop reading, and close the connections to the devices."""
        loop, stopping = self._loop, self._stopping
        if loop is not None and stopping is not None:
            try:
                loop.call_soon_threadsafe(stopping.set)
            except RuntimeError:
                pass  # the loop has ended already
        if self._thread is not None:
            self._thread.join(timeout)

    def _run(self) -> None:
        try:
            asyncio.run(self._main())
        except Exception:
            _LOGGER.exception("The reader stopped")
        finally:
            self._started.set()

    async def _main(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._stopping = asyncio.Event()
        self._started.set()
        clients: list[Client] = []
        tasks: list[asyncio.Task[None]] = []
        try:
            for state, settings in zip(self.snapshot.relays, self.config.relays):
                try:
                    relay = AsyncSmartRelay(
                        settings.address, port=settings.port, https=settings.https, passcode=settings.passcode,
                        ca_cert=settings.ca_cert, verify=settings.verify, client_cert=settings.client_cert,
                        client_key=settings.client_key,
                    )
                except (IonLanError, ValueError, TypeError) as exc:  # settings it can never work with
                    self._failed(state, "Relay", exc)
                    continue
                clients.append(relay)
                tasks.append(self._spawn(f"relay {state.index}", self._follow_relay(state, relay)))
                tasks.append(self._spawn(f"relay {state.index} events", self._follow_events(state, relay)))
            for meter, hanblue_settings in zip(self.snapshot.meters, self.config.hanblues):
                try:
                    hanblue = AsyncHANblue(hanblue_settings.address, port=hanblue_settings.port)
                except (IonLanError, ValueError, TypeError) as exc:
                    self._failed(meter, "HANblue", exc)
                    continue
                clients.append(hanblue)
                tasks.append(self._spawn(f"HANblue {meter.index}", self._follow_meter(meter, hanblue)))
            self._publish()
            await self._stopping.wait()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            for client in clients:
                await client.aclose()

    def _spawn(self, what: str, follow: Awaitable[None]) -> asyncio.Task[None]:
        async def guarded() -> None:
            try:
                await follow
            except Exception:  # a bug: say so, rather than leave the device's values frozen without a word
                _LOGGER.exception("Stopped following %s", what)

        return asyncio.ensure_future(guarded())

    def _publish(self) -> None:
        self._view = View(self.snapshot)

    async def _follow_relay(self, state: RelayState, relay: AsyncSmartRelay) -> None:
        refresh_info = True
        while True:
            try:
                if refresh_info or state.index in self._stale_info:
                    self._stale_info.discard(state.index)
                    state.info = await relay.info()
                    refresh_info = False
                reading = await relay.read()
            except IonLanError as exc:
                self._failed(state, "Relay", exc)
                state.reading = None
                refresh_info = True  # it may come back with other firmware
            else:
                if state.groups and _layout(state.groups) != _layout(reading.groups):
                    _LOGGER.info("%s: its relay groups changed: %s", _label(state, "Relay"), _layout(reading.groups))
                state.reading = reading
                state.groups = reading.groups
                self._answered(state, "Relay")
            self._publish()
            await asyncio.sleep(self.config.relay_interval)

    async def _follow_events(self, state: RelayState, relay: AsyncSmartRelay) -> None:
        """Count the relay's events from the moment the agent starts. After an error, carry on after the last
        event counted, so that none is counted twice or missed."""
        cursor: EventCursor | None = None
        key = f"relay {state.index} events"
        while True:
            try:
                async for event in relay.events(cursor, interval=self.config.events_interval):
                    cursor = event.cursor
                    self._report(key, _label(state, "Relay"), None)
                    if self._count(state, event):
                        self._publish()
            except IonLanError as exc:
                self._report(key, _label(state, "Relay"), exc, "can't follow its events")
            await asyncio.sleep(EVENTS_RETRY)

    def _count(self, state: RelayState, event: Any) -> bool:
        if isinstance(event, PowerQualityEvent):
            counts = state.voltage_events.get(event.channel)
            if counts is None:
                return False
            kind = event.kind.value  # VoltageEventCounts has a field for each kind
            setattr(counts, kind, getattr(counts, kind) + 1)
            return True
        if isinstance(event, DeviceEvent):
            if event.kind is DeviceEventKind.POWER_UP:
                state.power_ups += 1
                self._stale_info.add(state.index)  # new firmware, perhaps
                return True
            if event.kind in _CLOCK_EVENTS:
                state.clock_changes += 1
                return True
        return False  # relay changes, which the readings show

    async def _follow_meter(self, state: MeterState, hanblue: AsyncHANblue) -> None:
        while True:
            try:
                reading = await hanblue.read()
            except IonLanError as exc:
                self._failed(state, "HANblue", exc)
                state.reading = None
            else:
                state.reading = reading
                state.phases = _merged(state.phases, (phase.phase for phase in reading.phases))
                state.tariffs = _merged(state.tariffs, (tariff.tariff for tariff in reading.tariffs))
                self._answered(state, "HANblue")
                try:  # every time: it says whether the HANblue is connected to the cloud
                    state.info = await hanblue.info()
                except IonLanError as exc:
                    self._report(f"HANblue {state.index} status", _label(state, "HANblue"), exc,
                                 "can't read its status")
                else:
                    self._report(f"HANblue {state.index} status", _label(state, "HANblue"), None)
            self._publish()
            await asyncio.sleep(self.config.hanblue_interval)

    def _failed(self, state: RelayState | MeterState, kind: str, error: Exception) -> None:
        state.reachable = False
        self._report(f"{kind} {state.index}", _label(state, kind), error)

    def _answered(self, state: RelayState | MeterState, kind: str) -> None:
        state.reachable = True
        self._report(f"{kind} {state.index}", _label(state, kind), None)

    def _report(self, key: str, label: str, error: Exception | None, doing: str = "") -> None:
        """Log an error once, until it changes; and log when it clears."""
        last = self._problems.get(key)
        if error is None:
            if last is not None:
                del self._problems[key]
                _LOGGER.info("%s: answers again", label)
            return
        message = f"{doing}: {error}" if doing else str(error)
        if message != last:
            self._problems[key] = message
            _LOGGER.warning("%s: %s", label, message)


def _label(state: RelayState | MeterState, kind: str) -> str:
    return f"{kind} {state.index} ({state.name} at {state.address})"


def _layout(groups: Iterable[RelayGroup]) -> str:
    """Which channels are in which group, such as 'group 1: channels 1, 2, 3; group 2: channel 4'."""
    return "; ".join(
        f"group {g.group}: channel{'s' if len(g.channels) > 1 else ''} {', '.join(map(str, g.channels))}"
        for g in groups
    )


def _merged(known: tuple[int, ...], reported: Iterable[int]) -> tuple[int, ...]:
    return tuple(sorted(set(known).union(reported)))
