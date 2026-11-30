"""Hand-made device states for the unit tests, with values chosen so that each conversion is easy to check."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from ion_lan import (
    ChannelReading,
    HANblueInfo,
    MeterReading,
    PhaseReading,
    RelayGroup,
    RelayInfo,
    RelayMode,
    RelayReading,
    TariffReading,
)

from ion_snmp.objects import AGENT, SCALARS, TABLES, Oid, column_oid
from ion_snmp.state import MeterState, RelayState, Snapshot

NOW = datetime(2026, 10, 31, 16, 0, tzinfo=timezone.utc)


def oid(name: str, *index: int) -> Oid:
    """The OID of the object `name`, with an instance's index after it."""
    for table in TABLES:
        for column in table.columns:
            if column.name == name:
                return column_oid(table, column) + index
    for column in SCALARS:
        if column.name == name:
            return AGENT + (column.number, 0)
    raise KeyError(name)


def channel(number: int, group: int, **values: Any) -> ChannelReading:
    fields: dict[str, Any] = {
        "channel": number, "group": group, "relay_on": True, "voltage": 230.5, "current": 4.25,
        "active_power": 950.0, "apparent_power": 980.0, "power_factor": 0.97, "frequency": 50.012,
        "energy_imported": 125000.4, "energy_exported": 0.0, "voltage_thd": 0.031, "current_thd": 0.12,
    }
    fields.update(values)
    return ChannelReading(**fields)


def group(number: int, channels: tuple[int, ...], on: bool = True, mode: RelayMode = RelayMode.SCHEDULE,
          cause: str | None = None) -> RelayGroup:
    return RelayGroup(group=number, channels=channels, on=on, pending=None, mode=mode, mode_cause=cause,
                      mode_pending=None)


def relay_info(serial: str = "SIM00001") -> RelayInfo:
    return RelayInfo(serial_number=serial, firmware_version="2.3.0", controller_version="1.4.2",
                     interfaces=("ethernet",), passcode_required=False, clock=NOW)


def relay_reading(channels: tuple[ChannelReading, ...], groups: tuple[RelayGroup, ...]) -> RelayReading:
    return RelayReading(
        time=NOW, stale=False, channels=channels, groups=groups,
        active_power=sum(c.active_power for c in channels), energy_imported=sum(c.energy_imported for c in channels),
        energy_exported=sum(c.energy_exported for c in channels),
    )


def grouped_relay() -> RelayState:
    """Channels 1 and 2 are group 1, on its schedule; channel 2 exports. Channel 3 is group 3, which a protection
    tripped and opened. Channel 4 is group 4, under demand management."""
    channels = (
        channel(1, 1),
        channel(2, 1, active_power=-812.0, power_factor=-0.97, energy_exported=64000.0),
        channel(3, 3, relay_on=False, current=0.0, active_power=0.0, power_factor=0.0),
        channel(4, 4),
    )
    groups = (
        group(1, (1, 2)),
        group(3, (3,), on=False, mode=RelayMode.FAULT, cause="overvoltage"),
        group(4, (4,), mode=RelayMode.MANAGED, cause="demandcontrol"),
    )
    reading = relay_reading(channels, groups)
    return RelayState(index=1, name="Workshop", address="192.168.1.50", reachable=True, info=relay_info(),
                      reading=reading, groups=groups)


def one_group_relay() -> RelayState:
    """Every channel in group 2, switched by hand on the panel."""
    channels = tuple(channel(n, 2) for n in (1, 2, 3, 4))
    groups = (group(2, (1, 2, 3, 4), mode=RelayMode.LOCAL_CONTROL),)
    return RelayState(index=2, name="Plant room", address="192.168.1.51", reachable=True,
                      info=relay_info("SIM00002"), reading=relay_reading(channels, groups), groups=groups)


def meter() -> MeterState:
    """A three-phase meter that reports no frequency and no neutral current, with three tariffs."""
    reading = MeterReading(
        time=NOW, supply_on=True, active_power=3010.0, reactive_power=-120.0, apparent_power=3240.0, current=14.1,
        power_factor=0.93, frequency=None, neutral_current=None, energy_imported=4339000.0, energy_exported=15000.0,
        reactive_energy_imported=405000.0, reactive_energy_exported=95000.0,
        phases=(PhaseReading(1, 231.0, 5.0, 1000.0, 0.95), PhaseReading(2, 229.5, 4.6, 980.0, 0.92),
                PhaseReading(3, 232.1, 4.5, 1030.0, None)),
        active_tariff=2,
        tariffs=(TariffReading(1, 2481000.0, 12000.0), TariffReading(2, 1203000.0, 3000.0),
                 TariffReading(3, 655000.0, 0.0)),
    )
    return MeterState(index=1, name="Main meter", address="192.168.1.60", reachable=True,
                      info=HANblueInfo(device_id="sim-hanblue-0001", cloud_connected=True, read_interval=60.0),
                      reading=reading, phases=(1, 2, 3), tariffs=(1, 2, 3))


def snapshot() -> Snapshot:
    """Both relays, a relay the agent has never reached, and the meter."""
    never = RelayState(index=3, name="Garage", address="192.168.1.52", reachable=False)
    return Snapshot(relays=[grouped_relay(), one_group_relay(), never], meters=[meter()])
