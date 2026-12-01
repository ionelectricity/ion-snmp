"""The SNMP objects: where each value lives in the OID tree, its SNMP type, and how it is read from the agent's state.

The MIB and the Zabbix template are generated from these tables, so they always describe what the agent serves.
SNMP has no floating-point type, so measurements are integers in fixed units: millivolts, milliamperes, watts,
thousandths for the power factor. A value the device doesn't report has no instance, so a walk skips it.
"""

from __future__ import annotations

import bisect
import math
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any, Callable, NamedTuple

from ion_lan import ChannelReading, PhaseReading, RelayGroup, RelayMode, TariffReading

from . import __version__
from .state import CHANNELS, MeterState, RelayState, Snapshot, VoltageEventCounts

# Semitrónica's Private Enterprise Number, registered with IANA (https://www.iana.org/assignments/enterprise-numbers/).
# The MIB and the Zabbix template are written from it: write them again after a change here.
ENTERPRISE_NUMBER = 67518
ENTERPRISES = (1, 3, 6, 1, 4, 1)
MIB_ROOT = ENTERPRISES + (ENTERPRISE_NUMBER, 1)  # semitronicaIonMIB: register this subtree with snmpd
OBJECTS = MIB_ROOT + (1,)  # ionObjects

Oid = tuple[int, ...]

# The words pass_persist uses for each SNMP type.
_WIRE_TYPES = {
    "DisplayString": "string",
    "Integer32": "integer",
    "TruthValue": "integer",
    "Unsigned32": "gauge",
    "Gauge32": "gauge",
    "Counter32": "counter",
    "Counter64": "counter64",
}


@dataclass(frozen=True)
class Column:
    """One object: a column of a table, or a scalar.

    `get` returns the value as it goes on the wire (an int or a str), or None when the device doesn't report it.
    `syntax` is as the MIB writes it; an enumeration is "INTEGER" with `enum` naming its values. `display` is the
    unit a person reads and the factor from the wire value to it, such as ("V", 0.001) for millivolts.
    """

    number: int
    name: str
    syntax: str
    description: str
    get: Callable[[Any], Any] = lambda row: None
    units: str | None = None
    enum: tuple[tuple[str, int], ...] = ()
    display: tuple[str, float | None] = ("", None)
    range: str | None = None  # a range for the MIB, such as "-1000..1000"

    @property
    def wire_type(self) -> str:
        return "integer" if self.enum else _WIRE_TYPES[self.syntax]


@dataclass(frozen=True)
class Table:
    """A conceptual table under ionObjects: rows indexed by `indexes`, which are part of each instance's OID."""

    number: int
    name: str
    entry: str
    description: str
    indexes: tuple[Column, ...]  # the index columns this entry defines
    columns: tuple[Column, ...]
    rows: Callable[[Snapshot], Iterable[tuple[Oid, Any]]]
    parent_index: Column | None = None  # an index defined by another table, which comes first, such as the relay's

    @property
    def entry_type(self) -> str:
        return self.entry[0].upper() + self.entry[1:]

    @property
    def all_indexes(self) -> tuple[Column, ...]:
        """The INDEX clause, in order."""
        return ((self.parent_index,) if self.parent_index else ()) + self.indexes


def _round(value: float | None, factor: float, low: int, high: int) -> int | None:
    """None for a value the device didn't report, or one that isn't a number (NaN or infinite)."""
    if value is None or not math.isfinite(value * factor):
        return None
    return max(low, min(high, round(value * factor)))


def integer32(value: float | None, factor: float = 1) -> int | None:
    return _round(value, factor, -(2**31), 2**31 - 1)


def gauge32(value: float | None, factor: float = 1) -> int | None:
    """Gauges can't be negative: a current of -0.001 A, measurement noise, reads 0."""
    return _round(value, factor, 0, 2**32 - 1)


def counter64(value: float | None) -> int | None:
    return _round(value, 1, 0, 2**64 - 1)


def truth(value: bool | None) -> int | None:
    """TruthValue: true(1), false(2)."""
    return None if value is None else (1 if value else 2)


def _from_reading(attribute: str) -> Callable[[Any], Any]:
    """An attribute of a row's reading, or None while the row has no reading. Every row has a `reading`."""

    def value(row: Any) -> Any:
        return None if row.reading is None else getattr(row.reading, attribute)

    return value


def _text(number: int, name: str, description: str, value: Callable[[Any], str | None]) -> Column:
    return Column(number, name, "DisplayString", description, value)


def _truth(number: int, name: str, description: str, value: Callable[[Any], bool | None]) -> Column:
    return Column(number, name, "TruthValue", description, lambda row: truth(value(row)))


def _count(number: int, name: str, description: str, value: Callable[[Any], int]) -> Column:
    return Column(number, name, "Counter32", description, lambda row: value(row) % 2**32)


def _millivolts(number: int, name: str, what: str, value: Callable[[Any], float | None]) -> Column:
    return Column(number, name, "Gauge32", f"{what}, in millivolts.", lambda row: gauge32(value(row), 1000),
                  units="mV", display=("V", 0.001))


def _milliamperes(number: int, name: str, what: str, value: Callable[[Any], float | None]) -> Column:
    return Column(number, name, "Gauge32", f"{what}, in milliamperes.", lambda row: gauge32(value(row), 1000),
                  units="mA", display=("A", 0.001))


def _watts(number: int, name: str, what: str, value: Callable[[Any], float | None]) -> Column:
    return Column(number, name, "Integer32", f"{what}, in watts: negative while exporting, from a solar inverter "
                  "for example.", lambda row: integer32(value(row)), units="W", display=("W", None))


def _volt_amperes(number: int, name: str, what: str, value: Callable[[Any], float | None]) -> Column:
    return Column(number, name, "Gauge32", f"{what}, in volt-amperes.", lambda row: gauge32(value(row)),
                  units="VA", display=("VA", None))


def _vars(number: int, name: str, what: str, value: Callable[[Any], float | None]) -> Column:
    return Column(number, name, "Integer32", f"{what}, in volt-amperes reactive.", lambda row: integer32(value(row)),
                  units="var", display=("var", None))


def _power_factor(number: int, name: str, what: str, value: Callable[[Any], float | None]) -> Column:
    return Column(number, name, "Integer32", f"{what}, in thousandths: 1000 is a power factor of 1.",
                  lambda row: integer32(value(row), 1000), units="thousandths", display=("", 0.001),
                  range="-1000..1000")


def _millihertz(number: int, name: str, what: str, value: Callable[[Any], float | None]) -> Column:
    return Column(number, name, "Gauge32", f"{what}, in millihertz.", lambda row: gauge32(value(row), 1000),
                  units="mHz", display=("Hz", 0.001))


def _hundredths_of_a_percent(number: int, name: str, what: str, value: Callable[[Any], float | None]) -> Column:
    # ion-lan gives distortion as a ratio: 0.03 is 3 %, which goes on the wire as 300.
    return Column(number, name, "Gauge32", f"{what}, in hundredths of a percent: 300 is 3 %.",
                  lambda row: gauge32(value(row), 10000), units="0.01 %", display=("%", 0.01))


def _watt_hours(number: int, name: str, what: str, value: Callable[[Any], float | None]) -> Column:
    return Column(number, name, "Counter64", f"{what}, in watt-hours: the device's own counter.",
                  lambda row: counter64(value(row)), units="Wh", display=("Wh", None))


def _var_hours(number: int, name: str, what: str, value: Callable[[Any], float | None]) -> Column:
    return Column(number, name, "Counter64", f"{what}, in volt-ampere reactive hours: the meter's own counter.",
                  lambda row: counter64(value(row)), units="varh", display=("varh", None))


# Relays, their channels and their relay groups.

# The MIB's numbers for each mode, fixed here rather than taken from the order of RelayMode, so that a new mode in
# ion-lan can't renumber them. A mode missing here reads as unknown.
_GROUP_MODES = (
    ("schedule", 1, RelayMode.SCHEDULE),
    ("manualOverride", 2, RelayMode.MANUAL_OVERRIDE),
    ("managed", 3, RelayMode.MANAGED),
    ("scheduleOverride", 4, RelayMode.SCHEDULE_OVERRIDE),
    ("localControl", 5, RelayMode.LOCAL_CONTROL),
    ("timetable", 6, RelayMode.TIMETABLE),
    ("fault", 7, RelayMode.FAULT),
    ("unknown", 8, RelayMode.UNKNOWN),
)
_MODE_NUMBERS = {mode: number for _, number, mode in _GROUP_MODES}


class _ChannelRow(NamedTuple):
    relay: RelayState
    number: int
    group: int | None
    reading: ChannelReading | None
    events: VoltageEventCounts


class _GroupRow(NamedTuple):
    relay: RelayState
    group: RelayGroup  # its number and channels, which stay while the relay doesn't answer
    reading: RelayGroup | None  # its state, from the current reading


def _relay_rows(snapshot: Snapshot) -> Iterator[tuple[Oid, RelayState]]:
    for relay in snapshot.relays:
        yield (relay.index,), relay


def _groups(relay: RelayState) -> tuple[RelayGroup, ...]:
    """The relay's groups: those of its reading, or those it last reported while it doesn't answer."""
    return relay.reading.groups if relay.reading is not None else relay.groups


def _channel_rows(snapshot: Snapshot) -> Iterator[tuple[Oid, _ChannelRow]]:
    """Four rows per relay, once the agent knows the relay; their measurements need a reading."""
    for relay in snapshot.relays:
        if relay.info is None:
            continue
        for number in CHANNELS:
            reading = relay.reading.channel(number) if relay.reading is not None else None
            group = reading.group if reading is not None else next(
                (g.group for g in relay.groups if number in g.channels), None
            )
            yield (relay.index, number), _ChannelRow(relay, number, group, reading, relay.voltage_events[number])


def _group_rows(snapshot: Snapshot) -> Iterator[tuple[Oid, _GroupRow]]:
    """A row for each group that exists, once the relay has reported its groups; their state needs a reading."""
    for relay in snapshot.relays:
        for group in _groups(relay):
            yield (relay.index, group.group), _GroupRow(relay, group, group if relay.reading is not None else None)


def _group_state(value: Callable[[RelayGroup], Any]) -> Callable[[_GroupRow], Any]:
    return lambda row: None if row.reading is None else value(row.reading)


def _voltage_events(number: int, name: str, kind: str, attribute: str) -> Column:
    return _count(number, name, f"The number of {kind} on this channel since the agent started, from the relay's "
                  "power-quality log.", lambda row: getattr(row.events, attribute))


RELAY_TABLE = Table(
    number=2,
    name="ionRelayTable",
    entry="ionRelayEntry",
    description="The iON Smart Relays the agent follows: one row for each [relay N] section of its configuration.",
    indexes=(Column(1, "ionRelayIndex", "Unsigned32", "N in the section [relay N] of the agent's configuration.",
                    range="1..65535"),),
    columns=(
        _text(2, "ionRelayName", "The relay's name in the agent's configuration.", lambda r: r.name),
        _text(3, "ionRelayAddress", "The address the agent reads the relay at.", lambda r: r.address),
        _truth(4, "ionRelayReachable", "Whether the relay answered the agent's last reading. While it doesn't, "
               "the relay's measurements and its channels' measurements have no instances.", lambda r: r.reachable),
        _text(5, "ionRelaySerialNumber", "The serial number printed on the relay.",
              lambda r: None if r.info is None else r.info.serial_number),
        _text(6, "ionRelayFirmwareVersion", "The version of the relay's firmware: the part that serves its local "
              "network API. No instance when the relay doesn't say.",
              lambda r: None if r.info is None else r.info.firmware_version or None),
        _text(7, "ionRelayControllerVersion", "The version of the firmware of the relay's measuring chip, which "
              "measures the channels and switches their relays. No instance when the relay doesn't say.",
              lambda r: None if r.info is None else r.info.controller_version or None),
        _truth(8, "ionRelayStale", "Whether the relay's measurements are more than 30 seconds old, which points to "
               "a fault inside the relay.", _from_reading("stale")),
        _watts(9, "ionRelayActivePower", "The relay's active power, summed over its four channels",
               _from_reading("active_power")),
        _watt_hours(10, "ionRelayEnergyImported", "The energy the relay's channels imported, summed",
                    _from_reading("energy_imported")),
        _watt_hours(11, "ionRelayEnergyExported", "The energy the relay's channels exported, summed",
                    _from_reading("energy_exported")),
        _millihertz(12, "ionRelayFrequency", "The frequency of the supply",
                    lambda r: None if r.reading is None else r.reading.channels[0].frequency),
        _count(13, "ionRelayPowerUps", "The number of times the relay started since the agent started.",
               lambda r: r.power_ups),
        _count(14, "ionRelayClockChanges", "The number of times the relay's clock was set or synchronized since "
               "the agent started.", lambda r: r.clock_changes),
    ),
    rows=_relay_rows,
)

CHANNEL_TABLE = Table(
    number=3,
    name="ionChannelTable",
    entry="ionChannelEntry",
    description="The four channels of each relay the agent has reached, with their measurements.",
    parent_index=RELAY_TABLE.indexes[0],
    indexes=(Column(1, "ionChannelIndex", "Unsigned32", "The channel's number, 1 to 4.", range="1..4"),),
    columns=(
        _text(2, "ionChannelName", "The channel's name: Channel 1 to Channel 4.", lambda row: f"Channel {row.number}"),
        Column(3, "ionChannelGroup", "Unsigned32", "The relay group the channel is in, as in ionRelayGroupTable. "
               "It stays while the relay doesn't answer.", lambda row: row.group, range="1..4"),
        _truth(4, "ionChannelRelayOn", "Whether the channel's relay is closed, so that power flows.",
               _from_reading("relay_on")),
        _millivolts(5, "ionChannelVoltage", "The channel's RMS voltage", _from_reading("voltage")),
        _milliamperes(6, "ionChannelCurrent", "The channel's RMS current", _from_reading("current")),
        _watts(7, "ionChannelActivePower", "The channel's active power", _from_reading("active_power")),
        _volt_amperes(8, "ionChannelApparentPower", "The channel's apparent power", _from_reading("apparent_power")),
        _power_factor(9, "ionChannelPowerFactor", "The channel's power factor, negative while it exports",
                      _from_reading("power_factor")),
        _watt_hours(10, "ionChannelEnergyImported", "The energy the channel imported",
                    _from_reading("energy_imported")),
        _watt_hours(11, "ionChannelEnergyExported", "The energy the channel exported",
                    _from_reading("energy_exported")),
        _hundredths_of_a_percent(12, "ionChannelVoltageThd", "The total harmonic distortion of the channel's voltage",
                                 _from_reading("voltage_thd")),
        _hundredths_of_a_percent(13, "ionChannelCurrentThd", "The total harmonic distortion of the channel's current",
                                 _from_reading("current_thd")),
        _voltage_events(14, "ionChannelInterruptions", "interruptions", "interruption"),
        _voltage_events(15, "ionChannelDips", "voltage dips", "dip"),
        _voltage_events(16, "ionChannelSwells", "voltage swells", "swell"),
        _voltage_events(17, "ionChannelRapidVoltageChanges", "rapid voltage changes", "rapid_voltage_change"),
        _voltage_events(18, "ionChannelOtherVoltageEvents", "voltage events of other kinds", "other"),
    ),
    rows=_channel_rows,
)

RELAY_GROUP_TABLE = Table(
    number=4,
    name="ionRelayGroupTable",
    entry="ionRelayGroupEntry",
    description="The relay groups of each relay. A relay switches its channels in groups: each channel is in one "
    "group, the channels of a group switch together, and each group has one mode. A group exists while a channel "
    "is in it, so a relay has one to four. An installer sets the groups up; when they change, rows come and go. A "
    "row stays while its relay doesn't answer; its state then has no instances.",
    parent_index=RELAY_TABLE.indexes[0],
    indexes=(Column(1, "ionRelayGroupIndex", "Unsigned32", "The group's number, 1 to 4.", range="1..4"),),
    columns=(
        _text(2, "ionRelayGroupName", "The group's name: Group 1 to Group 4.",
              lambda row: f"Group {row.group.group}"),
        _text(3, "ionRelayGroupChannels", "The channels in the group, in order and separated by commas, such as "
              "1,2,3.", lambda row: ",".join(str(channel) for channel in row.group.channels)),
        _truth(4, "ionRelayGroupOn", "Whether the group's relays are on (closed), as the relay reports them.",
               _group_state(lambda group: group.on)),
        Column(5, "ionRelayGroupMode", "INTEGER", "What drives the group: its schedule (schedule), switch commands "
               "(manualOverride), the relay's demand management (managed), a switch command on top of the schedule "
               "until the schedule's next event (scheduleOverride), a switch on the relay's panel (localControl), "
               "the measuring chip's own timetable (timetable), a protection that tripped (fault), or a mode the "
               "agent doesn't know (unknown).",
               _group_state(lambda group: _MODE_NUMBERS.get(group.mode, 8)),
               enum=tuple((name, number) for name, number, _ in _GROUP_MODES)),
        _text(6, "ionRelayGroupModeCause", "Why demand management acted, or which protection tripped, as the relay "
              "names it: demandcontrol or overvoltage, for example. Empty when the mode has no cause.",
              _group_state(lambda group: group.mode_cause or "")),
        _truth(7, "ionRelayGroupLocked", "Whether the group is locked: a protection tripped (fault) or someone "
               "switched it on the panel (localControl). A locked group takes no command until it is released, "
               "which puts it in manual override.", _group_state(lambda group: group.locked)),
    ),
    rows=_group_rows,
)


# HANblue meter readers, and the phases and tariffs of the meters they read.


class _PhaseRow(NamedTuple):
    meter: MeterState
    number: int
    reading: PhaseReading | None


class _TariffRow(NamedTuple):
    meter: MeterState
    number: int
    reading: TariffReading | None


def _meter_rows(snapshot: Snapshot) -> Iterator[tuple[Oid, MeterState]]:
    for meter in snapshot.meters:
        yield (meter.index,), meter


def _phase_rows(snapshot: Snapshot) -> Iterator[tuple[Oid, _PhaseRow]]:
    for meter in snapshot.meters:
        current = {p.phase: p for p in meter.reading.phases} if meter.reading is not None else {}
        for number in meter.phases:
            yield (meter.index, number), _PhaseRow(meter, number, current.get(number))


def _tariff_rows(snapshot: Snapshot) -> Iterator[tuple[Oid, _TariffRow]]:
    for meter in snapshot.meters:
        current = {t.tariff: t for t in meter.reading.tariffs} if meter.reading is not None else {}
        for number in meter.tariffs:
            yield (meter.index, number), _TariffRow(meter, number, current.get(number))


def _meter_info(attribute: str) -> Callable[[MeterState], Any]:
    return lambda meter: None if meter.info is None else getattr(meter.info, attribute)


METER_TABLE = Table(
    number=5,
    name="ionMeterTable",
    entry="ionMeterEntry",
    description="The HANblue meter readers the agent follows, and the electricity meter each one reads: one row for "
    "each [hanblue N] section of the agent's configuration. Meters differ, so a value the meter doesn't report has "
    "no instance.",
    indexes=(Column(1, "ionMeterIndex", "Unsigned32", "N in the section [hanblue N] of the agent's configuration.",
                    range="1..65535"),),
    columns=(
        _text(2, "ionMeterName", "The HANblue's name in the agent's configuration.", lambda m: m.name),
        _text(3, "ionMeterAddress", "The address the agent reads the HANblue at.", lambda m: m.address),
        _truth(4, "ionMeterReachable", "Whether the HANblue answered the agent's last reading with a meter reading. "
               "While it doesn't, the meter's measurements have no instances.", lambda m: m.reachable),
        _text(5, "ionMeterDeviceId", "The HANblue's device ID in the iON cloud, usually its MAC address.",
              _meter_info("device_id")),
        _truth(6, "ionMeterCloudConnected", "Whether the HANblue is connected to the iON cloud.",
               _meter_info("cloud_connected")),
        _truth(7, "ionMeterSupplyOn", "Whether the meter's own breaker lets power through to the installation.",
               _from_reading("supply_on")),
        _watts(8, "ionMeterActivePower", "The installation's active power", _from_reading("active_power")),
        _vars(9, "ionMeterReactivePower", "The installation's reactive power", _from_reading("reactive_power")),
        _volt_amperes(10, "ionMeterApparentPower", "The installation's apparent power",
                      _from_reading("apparent_power")),
        _milliamperes(11, "ionMeterCurrent", "The current, summed over the phases", _from_reading("current")),
        _power_factor(12, "ionMeterPowerFactor", "The installation's power factor", _from_reading("power_factor")),
        _millihertz(13, "ionMeterFrequency", "The frequency of the supply", _from_reading("frequency")),
        _milliamperes(14, "ionMeterNeutralCurrent", "The current in the neutral", _from_reading("neutral_current")),
        _watt_hours(15, "ionMeterEnergyImported", "The energy the installation imported, over all tariffs",
                    _from_reading("energy_imported")),
        _watt_hours(16, "ionMeterEnergyExported", "The energy the installation exported, over all tariffs",
                    _from_reading("energy_exported")),
        _var_hours(17, "ionMeterReactiveEnergyImported", "The reactive energy imported",
                   _from_reading("reactive_energy_imported")),
        _var_hours(18, "ionMeterReactiveEnergyExported", "The reactive energy exported",
                   _from_reading("reactive_energy_exported")),
        Column(19, "ionMeterActiveTariff", "Unsigned32", "The tariff (rate) in force, numbered from 1 as in "
               "ionMeterTariffTable.", lambda m: gauge32(_from_reading("active_tariff")(m))),
    ),
    rows=_meter_rows,
)

PHASE_TABLE = Table(
    number=6,
    name="ionMeterPhaseTable",
    entry="ionMeterPhaseEntry",
    description="The phases each meter reports: one on a single-phase meter, three on a three-phase meter. A row "
    "stays while its HANblue doesn't answer; its measurements then have no instances.",
    parent_index=METER_TABLE.indexes[0],
    indexes=(Column(1, "ionMeterPhaseIndex", "Unsigned32", "The phase: 1 to 3 for L1 to L3.", range="1..3"),),
    columns=(
        _text(2, "ionMeterPhaseName", "L1, L2 or L3.", lambda row: f"L{row.number}"),
        _millivolts(3, "ionMeterPhaseVoltage", "The phase's voltage", _from_reading("voltage")),
        _milliamperes(4, "ionMeterPhaseCurrent", "The phase's current", _from_reading("current")),
        _watts(5, "ionMeterPhaseActivePower", "The phase's active power", _from_reading("active_power")),
        _power_factor(6, "ionMeterPhasePowerFactor", "The phase's power factor", _from_reading("power_factor")),
    ),
    rows=_phase_rows,
)

TARIFF_TABLE = Table(
    number=7,
    name="ionMeterTariffTable",
    entry="ionMeterTariffEntry",
    description="The energy counters of each tariff (rate) each meter reports. Meters keep up to six, and the ones "
    "the contract doesn't use read zero. A row stays while its HANblue doesn't answer; its counters then have no "
    "instances.",
    parent_index=METER_TABLE.indexes[0],
    indexes=(Column(1, "ionMeterTariffIndex", "Unsigned32", "The tariff, numbered from 1.", range="1..6"),),
    columns=(
        _text(2, "ionMeterTariffName", "Tariff 1 to Tariff 6.", lambda row: f"Tariff {row.number}"),
        _watt_hours(3, "ionMeterTariffEnergyImported", "The energy imported in this tariff",
                    _from_reading("energy_imported")),
        _watt_hours(4, "ionMeterTariffEnergyExported", "The energy exported in this tariff",
                    _from_reading("energy_exported")),
    ),
    rows=_tariff_rows,
)

AGENT = OBJECTS + (1,)  # ionAgent: the agent's own scalars
SCALARS: tuple[Column, ...] = (
    _text(1, "ionAgentVersion", "The version of the ion-snmp agent.", lambda snapshot: __version__),
)
TABLES: tuple[Table, ...] = (RELAY_TABLE, CHANNEL_TABLE, RELAY_GROUP_TABLE, METER_TABLE, PHASE_TABLE, TARIFF_TABLE)


def table_oid(table: Table) -> Oid:
    return OBJECTS + (table.number,)


def column_oid(table: Table, column: Column) -> Oid:
    return table_oid(table) + (1, column.number)  # the entry is always 1


class Instance(NamedTuple):
    """One value, as pass_persist writes it: its OID, its type word and its text."""

    oid: Oid
    type: str
    value: str


def _wire_value(column: Column, value: Any) -> str:
    if column.wire_type == "string":
        # One line, and at most 255 bytes of UTF-8, as DisplayString allows.
        text = str(value).replace("\r", " ").replace("\n", " ")
        return text.encode()[:255].decode(errors="ignore")
    return str(int(value))


class View:
    """Every instance of a snapshot, in OID order, so that get and getnext are a lookup and a binary search."""

    def __init__(self, snapshot: Snapshot) -> None:
        instances: list[Instance] = []

        def add(oid: Oid, column: Column, value: Any) -> None:
            if value is not None:
                instances.append(Instance(oid, column.wire_type, _wire_value(column, value)))

        for column in SCALARS:
            add(AGENT + (column.number, 0), column, column.get(snapshot))
        for table in TABLES:
            rows = list(table.rows(snapshot))
            for column in table.columns:
                base = column_oid(table, column)
                for index, row in rows:
                    add(base + index, column, column.get(row))
        instances.sort()
        self.instances: tuple[Instance, ...] = tuple(instances)
        self._oids = [instance.oid for instance in instances]
        self._by_oid = {instance.oid: instance for instance in instances}

    def get(self, oid: Oid) -> Instance | None:
        return self._by_oid.get(oid)

    def next(self, oid: Oid) -> Instance | None:
        """The first instance after `oid`, in SNMP's order (which is the order of Python's tuples)."""
        position = bisect.bisect_right(self._oids, oid)
        return self.instances[position] if position < len(self.instances) else None
