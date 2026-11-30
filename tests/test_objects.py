"""The object tables: what each object holds and in which unit, and the order in which a walk visits them."""

from __future__ import annotations

import dataclasses

from ion_lan import RelayMode

from ion_snmp import __version__
from ion_snmp.objects import (
    MIB_ROOT,
    RELAY_GROUP_TABLE,
    SCALARS,
    TABLES,
    View,
    column_oid,
    counter64,
    gauge32,
    integer32,
    table_oid,
    truth,
)
from ion_snmp.state import RelayState, Snapshot

from .samples import group, grouped_relay, meter, oid, snapshot


def read(view: View, name: str, *index: int) -> tuple[str, str] | None:
    """An instance's type and value, or None when it has no instance."""
    found = view.get(oid(name, *index))
    return None if found is None else (found.type, found.value)


def test_every_object_has_its_own_name_and_oid() -> None:
    names = [column.name for column in SCALARS]
    oids = []
    for table in TABLES:
        assert table_oid(table)[: len(MIB_ROOT)] == MIB_ROOT
        assert table.description.isascii() and '"' not in table.description
        numbers = [column.number for column in table.indexes + table.columns]
        assert len(set(numbers)) == len(numbers), table.name
        for column in table.indexes + table.columns:
            names.append(column.name)
            oids.append(column_oid(table, column))
            # Each description becomes a quoted ASCII string in the MIB.
            assert column.description.endswith("."), column.name
            assert column.description.isascii() and '"' not in column.description, column.name
    assert len(set(names)) == len(names)
    assert len(set(oids)) == len(oids)


def test_a_relay() -> None:
    view = View(snapshot())
    assert read(view, "ionAgentVersion") == ("string", __version__)
    assert read(view, "ionRelayName", 1) == ("string", "Workshop")
    assert read(view, "ionRelayAddress", 1) == ("string", "192.168.1.50")
    assert read(view, "ionRelayReachable", 1) == ("integer", "1")  # TruthValue true
    assert read(view, "ionRelaySerialNumber", 1) == ("string", "SIM00001")
    assert read(view, "ionRelayFirmwareVersion", 1) == ("string", "2.3.0")
    assert read(view, "ionRelayControllerVersion", 1) == ("string", "1.4.2")
    assert read(view, "ionRelayStale", 1) == ("integer", "2")  # TruthValue false
    assert read(view, "ionRelayActivePower", 1) == ("integer", "1088")  # 950 - 812 + 0 + 950 W
    assert read(view, "ionRelayEnergyImported", 1) == ("counter64", "500002")  # 4 x 125000.4 Wh, rounded
    assert read(view, "ionRelayEnergyExported", 1) == ("counter64", "64000")
    assert read(view, "ionRelayFrequency", 1) == ("gauge", "50012")  # mHz
    assert read(view, "ionRelayPowerUps", 1) == ("counter", "0")

    assert read(view, "ionChannelName", 1, 1) == ("string", "Channel 1")
    assert read(view, "ionChannelGroup", 1, 1) == ("gauge", "1")
    assert read(view, "ionChannelRelayOn", 1, 1) == ("integer", "1")
    assert read(view, "ionChannelVoltage", 1, 1) == ("gauge", "230500")  # mV
    assert read(view, "ionChannelCurrent", 1, 1) == ("gauge", "4250")  # mA
    assert read(view, "ionChannelActivePower", 1, 1) == ("integer", "950")
    assert read(view, "ionChannelApparentPower", 1, 1) == ("gauge", "980")
    assert read(view, "ionChannelPowerFactor", 1, 1) == ("integer", "970")
    assert read(view, "ionChannelEnergyImported", 1, 1) == ("counter64", "125000")
    assert read(view, "ionChannelVoltageThd", 1, 1) == ("gauge", "310")  # 3.1 %
    assert read(view, "ionChannelCurrentThd", 1, 1) == ("gauge", "1200")  # 12 %
    assert read(view, "ionChannelDips", 1, 1) == ("counter", "0")

    # Channel 2 exports; channel 3 is off, in group 3.
    assert read(view, "ionChannelActivePower", 1, 2) == ("integer", "-812")
    assert read(view, "ionChannelPowerFactor", 1, 2) == ("integer", "-970")
    assert read(view, "ionChannelEnergyExported", 1, 2) == ("counter64", "64000")
    assert read(view, "ionChannelRelayOn", 1, 3) == ("integer", "2")
    assert [read(view, "ionChannelGroup", 1, n) for n in (2, 3, 4)] == [("gauge", "1"), ("gauge", "3"), ("gauge", "4")]
    assert read(view, "ionChannelName", 1, 5) is None


def test_relay_groups() -> None:
    view = View(snapshot())
    # Group 1: channels 1 and 2, on its schedule. Group 2 has no channels, so it has no row.
    assert read(view, "ionRelayGroupName", 1, 1) == ("string", "Group 1")
    assert read(view, "ionRelayGroupChannels", 1, 1) == ("string", "1,2")
    assert read(view, "ionRelayGroupOn", 1, 1) == ("integer", "1")
    assert read(view, "ionRelayGroupMode", 1, 1) == ("integer", "1")  # schedule
    assert read(view, "ionRelayGroupModeCause", 1, 1) == ("string", "")
    assert read(view, "ionRelayGroupLocked", 1, 1) == ("integer", "2")
    assert read(view, "ionRelayGroupName", 1, 2) is None
    # Group 3: a protection tripped. Group 4: demand management.
    assert read(view, "ionRelayGroupOn", 1, 3) == ("integer", "2")
    assert read(view, "ionRelayGroupMode", 1, 3) == ("integer", "7")  # fault
    assert read(view, "ionRelayGroupModeCause", 1, 3) == ("string", "overvoltage")
    assert read(view, "ionRelayGroupLocked", 1, 3) == ("integer", "1")
    assert read(view, "ionRelayGroupMode", 1, 4) == ("integer", "3")  # managed
    assert read(view, "ionRelayGroupModeCause", 1, 4) == ("string", "demandcontrol")
    assert read(view, "ionRelayGroupLocked", 1, 4) == ("integer", "2")
    # The second relay: one group of all four channels, switched by hand on the panel.
    assert read(view, "ionRelayGroupChannels", 2, 2) == ("string", "1,2,3,4")
    assert read(view, "ionRelayGroupMode", 2, 2) == ("integer", "5")  # localControl
    assert read(view, "ionRelayGroupLocked", 2, 2) == ("integer", "1")
    assert [read(view, "ionChannelGroup", 2, n) for n in (1, 2, 3, 4)] == [("gauge", "2")] * 4
    assert read(view, "ionRelayGroupName", 3, 1) is None  # a relay the agent has never reached has no groups


def test_every_mode_has_its_number() -> None:
    column = next(column for column in RELAY_GROUP_TABLE.columns if column.name == "ionRelayGroupMode")
    assert dict(column.enum) == {
        "schedule": 1, "manualOverride": 2, "managed": 3, "scheduleOverride": 4, "localControl": 5, "timetable": 6,
        "fault": 7, "unknown": 8,
    }
    relay = grouped_relay()
    assert relay.reading is not None
    served = {}
    for mode in RelayMode:
        groups = (dataclasses.replace(relay.groups[0], mode=mode),)
        reading = dataclasses.replace(relay.reading, groups=groups)
        view = View(Snapshot(relays=[dataclasses.replace(relay, reading=reading, groups=groups)]))
        served[mode] = read(view, "ionRelayGroupMode", 1, 1)
    assert served[RelayMode.UNKNOWN] == ("integer", "8")
    assert sorted(served.values()) == [("integer", str(n)) for n in range(1, 9)]  # each mode a number of its own


def test_a_relay_the_agent_has_never_reached() -> None:
    view = View(snapshot())
    assert read(view, "ionRelayName", 3) == ("string", "Garage")
    assert read(view, "ionRelayReachable", 3) == ("integer", "2")
    for name in ("ionRelaySerialNumber", "ionRelayFirmwareVersion", "ionRelayStale", "ionRelayActivePower"):
        assert read(view, name, 3) is None, name
    assert read(view, "ionChannelName", 3, 1) is None  # no channels until the agent knows the relay
    assert read(view, "ionRelayPowerUps", 3) == ("counter", "0")

    # Before the agent's first attempt ends, it doesn't say whether the relay is reachable.
    starting = RelayState(index=1, name="New", address="192.0.2.1")
    assert read(View(Snapshot(relays=[starting])), "ionRelayReachable", 1) is None


def test_a_relay_that_stopped_answering() -> None:
    relay = dataclasses.replace(grouped_relay(), reachable=False, reading=None)
    relay.voltage_events[2].dip = 3
    view = View(Snapshot(relays=[relay]))
    assert read(view, "ionRelayReachable", 1) == ("integer", "2")
    assert read(view, "ionRelaySerialNumber", 1) == ("string", "SIM00001")  # what the agent knows stays
    assert read(view, "ionChannelName", 1, 2) == ("string", "Channel 2")
    assert read(view, "ionChannelGroup", 1, 3) == ("gauge", "3")
    assert read(view, "ionChannelDips", 1, 2) == ("counter", "3")
    for name in ("ionChannelVoltage", "ionChannelRelayOn"):
        assert read(view, name, 1, 2) is None, name  # but no old measurements
    assert read(view, "ionRelayActivePower", 1) is None
    # The groups' rows stay, with their channels, but not their state.
    assert read(view, "ionRelayGroupChannels", 1, 1) == ("string", "1,2")
    for name in ("ionRelayGroupOn", "ionRelayGroupMode", "ionRelayGroupModeCause", "ionRelayGroupLocked"):
        assert read(view, name, 1, 3) is None, name


def test_a_relay_that_regrouped() -> None:
    relay = grouped_relay()
    groups = (group(1, (1,)), group(2, (2, 3, 4), on=False))
    channels = tuple(dataclasses.replace(c, group=1 if c.channel == 1 else 2) for c in relay.reading.channels)
    reading = dataclasses.replace(relay.reading, channels=channels, groups=groups)
    view = View(Snapshot(relays=[dataclasses.replace(relay, reading=reading, groups=groups)]))
    assert [read(view, "ionRelayGroupChannels", 1, n) for n in (1, 2, 3, 4)] == [
        ("string", "1"), ("string", "2,3,4"), None, None,
    ]
    assert read(view, "ionChannelGroup", 1, 4) == ("gauge", "2")


def test_a_meter() -> None:
    view = View(snapshot())
    assert read(view, "ionMeterName", 1) == ("string", "Main meter")
    assert read(view, "ionMeterDeviceId", 1) == ("string", "sim-hanblue-0001")
    assert read(view, "ionMeterCloudConnected", 1) == ("integer", "1")
    assert read(view, "ionMeterSupplyOn", 1) == ("integer", "1")
    assert read(view, "ionMeterActivePower", 1) == ("integer", "3010")
    assert read(view, "ionMeterReactivePower", 1) == ("integer", "-120")
    assert read(view, "ionMeterApparentPower", 1) == ("gauge", "3240")
    assert read(view, "ionMeterCurrent", 1) == ("gauge", "14100")
    assert read(view, "ionMeterPowerFactor", 1) == ("integer", "930")
    assert read(view, "ionMeterFrequency", 1) is None  # this meter doesn't report it
    assert read(view, "ionMeterNeutralCurrent", 1) is None
    assert read(view, "ionMeterEnergyImported", 1) == ("counter64", "4339000")
    assert read(view, "ionMeterReactiveEnergyExported", 1) == ("counter64", "95000")
    assert read(view, "ionMeterActiveTariff", 1) == ("gauge", "2")
    assert read(view, "ionMeterPhaseName", 1, 2) == ("string", "L2")
    assert read(view, "ionMeterPhaseVoltage", 1, 2) == ("gauge", "229500")
    assert read(view, "ionMeterPhaseActivePower", 1, 3) == ("integer", "1030")
    assert read(view, "ionMeterPhasePowerFactor", 1, 1) == ("integer", "950")
    assert read(view, "ionMeterPhasePowerFactor", 1, 3) is None  # not reported for L3
    assert read(view, "ionMeterTariffName", 1, 1) == ("string", "Tariff 1")
    assert read(view, "ionMeterTariffEnergyImported", 1, 1) == ("counter64", "2481000")
    assert read(view, "ionMeterTariffEnergyExported", 1, 3) == ("counter64", "0")
    assert read(view, "ionMeterTariffName", 1, 4) is None  # the meter reported three tariffs

    # While the HANblue doesn't answer, the rows stay and the measurements go.
    silent = dataclasses.replace(meter(), reachable=False, reading=None)
    view = View(Snapshot(meters=[silent]))
    assert read(view, "ionMeterReachable", 1) == ("integer", "2")
    assert read(view, "ionMeterPhaseName", 1, 3) == ("string", "L3")
    assert read(view, "ionMeterPhaseVoltage", 1, 3) is None
    assert read(view, "ionMeterTariffEnergyImported", 1, 1) is None
    assert read(view, "ionMeterActivePower", 1) is None


def test_conversions_stay_within_their_types() -> None:
    assert gauge32(-0.5, 1000) == 0  # a current a little below zero, measurement noise: gauges can't be negative
    assert gauge32(5e9) == 2**32 - 1
    assert integer32(-3e9) == -(2**31)
    assert counter64(-1.0) == 0
    assert counter64(None) is None
    assert gauge32(float("nan")) is None  # not a number: no instance, rather than an exception
    assert integer32(float("inf")) is None
    assert (truth(True), truth(False), truth(None)) == (1, 2, None)


def test_event_counts_wrap_like_counter32() -> None:
    relay = grouped_relay()
    relay.voltage_events[1].swell = 2**32 + 5
    relay.power_ups = 7
    view = View(Snapshot(relays=[relay]))
    assert read(view, "ionChannelSwells", 1, 1) == ("counter", "5")
    assert read(view, "ionRelayPowerUps", 1) == ("counter", "7")


def test_text_is_one_line_of_at_most_255_bytes() -> None:
    relay = dataclasses.replace(grouped_relay(), name="Line one\nline two", address="é" * 200)
    view = View(Snapshot(relays=[relay]))
    assert read(view, "ionRelayName", 1) == ("string", "Line one line two")
    assert read(view, "ionRelayAddress", 1) == ("string", "é" * 127)  # 254 bytes: no half character


def test_a_walk_visits_every_instance_once_in_oid_order() -> None:
    view = View(snapshot())
    walked = []
    found = view.next(MIB_ROOT)
    while found is not None:
        walked.append(found)
        found = view.next(found.oid)
    assert walked == list(view.instances)
    assert [i.oid for i in walked] == sorted({i.oid for i in walked})
    assert walked[0].oid == oid("ionAgentVersion")
    assert walked[-1].oid == oid("ionMeterTariffEnergyExported", 1, 3)
    # Tables are walked a column at a time: each relay's name, then each relay's address.
    assert view.next(oid("ionRelayName")).oid == oid("ionRelayName", 1)
    assert view.next(oid("ionRelayName", 3)).oid == oid("ionRelayAddress", 1)
    assert view.next(oid("ionChannelName", 2, 4)).oid == oid("ionChannelGroup", 1, 1)  # relay 3 has no channels
    assert view.next(oid("ionRelayGroupName", 1, 4)).oid == oid("ionRelayGroupName", 2, 2)  # each relay's groups
    assert view.next(MIB_ROOT[:-1] + (2,)) is None  # past the module
