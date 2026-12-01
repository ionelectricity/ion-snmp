"""What the agent knows about each device: what it last read, and the events counted since the agent started."""

from __future__ import annotations

from dataclasses import dataclass, field

from ion_lan import HANblueInfo, MeterReading, RelayGroup, RelayInfo, RelayReading

CHANNELS = (1, 2, 3, 4)


@dataclass
class VoltageEventCounts:
    """One channel's voltage events since the agent started, by kind."""

    interruption: int = 0
    dip: int = 0
    swell: int = 0
    rapid_voltage_change: int = 0
    other: int = 0


@dataclass
class RelayState:
    """An iON Smart Relay. `info` stays once the agent has reached the relay; `reading` is None while it doesn't
    answer, so that a monitoring system never graphs an old reading as a new one. `reachable` is None until the
    agent's first attempt to read it ends. `groups` are the relay groups of the last reading, kept while the relay
    doesn't answer, so that their rows stay in the table; a reading with other groups replaces them."""

    index: int
    name: str
    address: str
    reachable: bool | None = None
    info: RelayInfo | None = None
    reading: RelayReading | None = None
    groups: tuple[RelayGroup, ...] = ()
    voltage_events: dict[int, VoltageEventCounts] = field(
        default_factory=lambda: {channel: VoltageEventCounts() for channel in CHANNELS}
    )
    power_ups: int = 0
    clock_changes: int = 0


@dataclass
class MeterState:
    """A HANblue and the meter it reads. `reading` is None while the HANblue doesn't answer or has no reading yet.
    `phases` and `tariffs` are the numbers the meter has reported, kept while it doesn't answer, so that their rows
    stay in the tables."""

    index: int
    name: str
    address: str
    reachable: bool | None = None
    info: HANblueInfo | None = None
    reading: MeterReading | None = None
    phases: tuple[int, ...] = ()
    tariffs: tuple[int, ...] = ()


@dataclass
class Snapshot:
    """Every device the agent follows, in the order of their indexes."""

    relays: list[RelayState] = field(default_factory=list)
    meters: list[MeterState] = field(default_factory=list)
