"""The reader, against the simulated devices."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from ion_snmp.config import Config, HANblueConfig, RelayConfig
from ion_snmp.reader import Reader

from .conftest import Simulator, closed_port
from .samples import oid


def value(reader: Reader, name: str, *index: int) -> str | None:
    found = reader.view().get(oid(name, *index))
    return None if found is None else found.value


def wait_for(condition: Callable[[], bool], timeout: float = 10) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError(f"still not true after {timeout} s")
        time.sleep(0.05)


def relay_settings(port: int, index: int = 1, **settings: Any) -> RelayConfig:
    return RelayConfig(index=index, name=f"Relay {index}", address="127.0.0.1", port=port, https=False, **settings)


def hanblue_settings(port: int, index: int = 1) -> HANblueConfig:
    return HANblueConfig(index=index, name="Main meter", address="127.0.0.1", port=port)


@contextmanager
def reading(*relays: RelayConfig, hanblues: tuple[HANblueConfig, ...] = ()) -> Iterator[Reader]:
    """A reader that reads every 0.2 s, and checks the event logs as often as the package allows."""
    config = Config(relays=relays, hanblues=hanblues, relay_interval=0.2, hanblue_interval=0.2, events_interval=3)
    reader = Reader(config)
    reader.start()
    try:
        yield reader
    finally:
        reader.stop()


def warnings_from_the_agent(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name.startswith("ion_snmp") and r.levelname == "WARNING"]


def test_relays_and_a_hanblue(relay: Simulator, grouped_relay: Simulator, hanblue: Simulator) -> None:
    with reading(relay_settings(relay.port, 1), relay_settings(grouped_relay.port, 2),
                 hanblues=(hanblue_settings(hanblue.port),)) as reader:
        wait_for(lambda: [value(reader, "ionRelayReachable", n) for n in (1, 2)] == ["1", "1"]
                 and value(reader, "ionMeterReachable", 1) == "1")
        assert value(reader, "ionRelaySerialNumber", 1) == "SIM00001"
        assert value(reader, "ionRelayFirmwareVersion", 1) == "2.3.0"
        assert value(reader, "ionRelayControllerVersion", 1) == "1.4.2"
        assert 220_000 < int(value(reader, "ionChannelVoltage", 1, 1) or 0) < 240_000
        assert int(value(reader, "ionChannelActivePower", 1, 2) or 0) < 0  # the simulated inverter exports
        assert value(reader, "ionChannelRelayOn", 1, 3) == "2"  # channel 3's relay is off
        assert [value(reader, "ionChannelGroup", 1, n) for n in (1, 2, 3, 4)] == ["1", "2", "3", "4"]
        assert [value(reader, "ionRelayGroupChannels", 1, n) for n in (1, 2, 3, 4)] == ["1", "2", "3", "4"]
        assert value(reader, "ionRelayGroupMode", 1, 1) == "1"  # schedule

        assert [value(reader, "ionChannelGroup", 2, n) for n in (1, 2, 3, 4)] == ["1", "1", "1", "2"]
        assert [value(reader, "ionRelayGroupChannels", 2, n) for n in (1, 2, 3, 4)] == ["1,2,3", "4", None, None]
        assert [value(reader, "ionRelayGroupOn", 2, n) for n in (1, 2)] == ["1", "2"]

        assert value(reader, "ionMeterDeviceId", 1) == "sim-hanblue-0001"
        assert value(reader, "ionMeterCloudConnected", 1) == "1"
        assert value(reader, "ionMeterSupplyOn", 1) == "1"
        assert [value(reader, "ionMeterPhaseName", 1, n) for n in (1, 2, 3)] == ["L1", "L2", "L3"]
        assert value(reader, "ionMeterPhasePowerFactor", 1, 1) is not None
        assert value(reader, "ionMeterTariffName", 1, 6) == "Tariff 6"  # meters keep six tariff registers
        assert int(value(reader, "ionMeterEnergyImported", 1) or 0) > 4_000_000


def test_relay_groups_follow_the_relay(grouped_relay: Simulator, caplog: pytest.LogCaptureFixture) -> None:
    """A protection trip, demand management, a switch on the panel and an installer's regrouping."""
    caplog.set_level(logging.INFO, logger="ion_snmp")
    with reading(relay_settings(grouped_relay.port)) as reader:
        wait_for(lambda: value(reader, "ionRelayGroupMode", 1, 2) == "1")
        grouped_relay.control({"fault": {"2": "overvoltage"}, "chip_mode": {"1": "managed_demandcontrol"}})
        wait_for(lambda: value(reader, "ionRelayGroupMode", 1, 2) == "7" and value(reader, "ionRelayGroupMode", 1, 1)
                 == "3")
        assert value(reader, "ionRelayGroupModeCause", 1, 2) == "overvoltage"
        assert value(reader, "ionRelayGroupLocked", 1, 2) == "1"
        assert value(reader, "ionRelayGroupModeCause", 1, 1) == "demandcontrol"
        assert value(reader, "ionRelayGroupLocked", 1, 1) == "2"

        grouped_relay.control({"local_control": {"1": True}})
        wait_for(lambda: value(reader, "ionRelayGroupMode", 1, 1) == "5")
        assert value(reader, "ionRelayGroupLocked", 1, 1) == "1"
        assert value(reader, "ionRelayGroupModeCause", 1, 1) == ""

        grouped_relay.control({"groups": [1, 2, 2, 3]})
        wait_for(lambda: value(reader, "ionRelayGroupChannels", 1, 3) == "4")
        assert [value(reader, "ionRelayGroupChannels", 1, n) for n in (1, 2, 3)] == ["1", "2,3", "4"]
        assert [value(reader, "ionChannelGroup", 1, n) for n in (1, 2, 3, 4)] == ["1", "2", "2", "3"]
        grouped_relay.stop()
        wait_for(lambda: value(reader, "ionRelayReachable", 1) == "2")
        assert value(reader, "ionRelayGroupChannels", 1, 2) == "2,3"  # the rows stay
        assert value(reader, "ionRelayGroupMode", 1, 2) is None  # but not the state
    assert ("Relay 1 (Relay 1 at 127.0.0.1): its relay groups changed: group 1: channel 1; group 2: channels 2, 3; "
            "group 3: channel 4") in caplog.messages


def test_events_are_counted(relay: Simulator) -> None:
    with reading(relay_settings(relay.port)) as reader:
        wait_for(lambda: value(reader, "ionRelayReachable", 1) == "1")
        time.sleep(1)  # events count from the reader's first look at the relay's logs
        relay.control({
            "pq_event": [{"channel": 2, "type": "DIP"}, {"channel": 2, "type": "DIP"},
                         {"channel": 3, "type": "SWELL"}, {"channel": 1, "type": "INTERRUPT"},
                         {"channel": 4, "type": "RVC"}],
            "system_event": ["POWERUP", "TIMECHANGED", "SYNCHRONIZED"],
        })
        expected = {
            ("ionChannelDips", 1, 2): "2",
            ("ionChannelSwells", 1, 3): "1",
            ("ionChannelInterruptions", 1, 1): "1",
            ("ionChannelRapidVoltageChanges", 1, 4): "1",
            ("ionRelayPowerUps", 1): "1",
            ("ionRelayClockChanges", 1): "2",
        }
        wait_for(lambda: all(value(reader, name, *index) == count for (name, *index), count in expected.items()),
                 timeout=15)
        assert value(reader, "ionChannelDips", 1, 1) == "0"


def test_a_refused_passcode_then_the_right_one(locked_relay: Simulator, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="ion_snmp")
    with reading(relay_settings(locked_relay.port, passcode="12345678")) as reader:
        wait_for(lambda: value(reader, "ionRelayReachable", 1) == "1")
        locked_relay.control({"passcode": "87654321"})
        wait_for(lambda: value(reader, "ionRelayReachable", 1) == "2")
        assert value(reader, "ionChannelVoltage", 1, 1) is None  # no old measurements
        assert value(reader, "ionRelaySerialNumber", 1) == "SIM00001"  # but what the agent knows stays
        time.sleep(1)  # a few more refused readings
        locked_relay.control({"passcode": "12345678"})
        wait_for(lambda: value(reader, "ionRelayReachable", 1) == "1" and value(reader, "ionChannelVoltage", 1, 1))
    refused = [w for w in warnings_from_the_agent(caplog) if "can't follow" not in w]
    assert refused == ["Relay 1 (Relay 1 at 127.0.0.1): The device refused the passcode."]  # once, not every reading
    assert "Relay 1 (Relay 1 at 127.0.0.1): answers again" in caplog.messages


def test_a_relay_that_stops_answering(relay: Simulator) -> None:
    with reading(relay_settings(relay.port)) as reader:
        wait_for(lambda: value(reader, "ionRelayReachable", 1) == "1")
        relay.stop()
        wait_for(lambda: value(reader, "ionRelayReachable", 1) == "2")
        assert value(reader, "ionChannelVoltage", 1, 1) is None
        assert value(reader, "ionChannelName", 1, 1) == "Channel 1"


def test_relays_the_agent_cant_reach(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    not_a_certificate = tmp_path / "ca.pem"
    not_a_certificate.write_text("-----BEGIN CERTIFICATE-----\nnot a certificate\n-----END CERTIFICATE-----\n")
    nobody = relay_settings(closed_port(), 1)
    wrong_settings = RelayConfig(index=2, name="Relay 2", address="127.0.0.1", https=True,
                                 ca_cert=str(not_a_certificate))
    with reading(nobody, wrong_settings) as reader:
        wait_for(lambda: [value(reader, "ionRelayReachable", n) for n in (1, 2)] == ["2", "2"])
        assert value(reader, "ionRelayName", 1) == "Relay 1"
        assert value(reader, "ionRelaySerialNumber", 1) is None
        assert value(reader, "ionChannelName", 1, 1) is None  # no channels until the agent knows the relay
    warnings = warnings_from_the_agent(caplog)
    assert any(w.startswith("Relay 1 (Relay 1 at 127.0.0.1): ") for w in warnings)
    assert any(w.startswith("Relay 2 (Relay 2 at 127.0.0.1): ") for w in warnings)


def test_a_hanblue_without_a_meter_reading_yet(hanblue: Simulator) -> None:
    hanblue.control({"snapshot": {}})
    with reading(hanblues=(hanblue_settings(hanblue.port),)) as reader:
        wait_for(lambda: value(reader, "ionMeterReachable", 1) == "2")
        assert value(reader, "ionMeterName", 1) == "Main meter"
        assert value(reader, "ionMeterPhaseName", 1, 1) is None
        hanblue.control({"snapshot": None})  # it has read the meter
        wait_for(lambda: value(reader, "ionMeterReachable", 1) == "1")
        assert value(reader, "ionMeterPhaseName", 1, 3) == "L3"
        hanblue.stop()
        wait_for(lambda: value(reader, "ionMeterReachable", 1) == "2")
        assert value(reader, "ionMeterPhaseName", 1, 3) == "L3"  # the rows stay
        assert value(reader, "ionMeterPhaseVoltage", 1, 3) is None
