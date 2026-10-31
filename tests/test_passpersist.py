"""The pass_persist protocol, the way snmpd speaks it over the handler's stdin and stdout."""

from __future__ import annotations

import io

from ion_snmp.objects import View
from ion_snmp.passpersist import oid_text, parse_oid, serve
from ion_snmp.state import Snapshot

from .samples import four_channel_relay, oid, snapshot


def talk(*lines: str, view: View | None = None) -> list[str]:
    """Send `lines` as snmpd would, and return the handler's answer lines."""
    current = view or View(snapshot())
    answers = io.StringIO()
    serve(lambda: current, io.StringIO("".join(line + "\n" for line in lines)), answers)
    return answers.getvalue().splitlines()


def test_ping() -> None:
    assert talk("PING") == ["PONG"]


def test_get() -> None:
    name = oid_text(oid("ionRelayName", 1))
    assert talk("get", name) == [name, "string", "Workshop"]
    assert talk("get", oid_text(oid("ionRelayNeutralCurrent", 1))) == ["NONE"]  # no neutral on a four-channel relay
    assert talk("get", oid_text(oid("ionRelayName"))) == ["NONE"]  # a column, not an instance


def test_getnext() -> None:
    first = oid_text(oid("ionRelayName", 1))
    assert talk("getnext", oid_text(oid("ionRelayName"))) == [first, "string", "Workshop"]
    assert talk("getnext", ".1.3.6.1.4.1") == [oid_text(oid("ionAgentVersion")), "string", "0.1.0"]
    assert talk("getnext", oid_text(oid("ionMeterTariffEnergyExported", 1, 3))) == ["NONE"]  # the last instance


def test_set_is_refused() -> None:
    assert talk("set", oid_text(oid("ionRelayName", 1)), "string Kitchen", "PING") == ["not-writable", "PONG"]


def test_requests_snmpd_never_sends() -> None:
    assert talk("get", "not an oid", "bogus", "", "PING") == ["NONE", "NONE", "PONG"]


def test_several_requests_over_one_pipe() -> None:
    power = oid_text(oid("ionChannelActivePower", 1, 2))
    assert talk("PING", "get", power, "getnext", power) == [
        "PONG",
        power, "integer", "-812",
        oid_text(oid("ionChannelActivePower", 1, 3)), "integer", "0",
    ]


def test_each_request_uses_the_latest_view() -> None:
    off = four_channel_relay()
    off.reading = None
    views = iter([View(snapshot()), View(Snapshot(relays=[off]))])
    answers = io.StringIO()
    voltage = oid_text(oid("ionChannelVoltage", 1, 1))
    serve(lambda: next(views), io.StringIO(f"get\n{voltage}\nget\n{voltage}\n"), answers)
    assert answers.getvalue().splitlines() == [voltage, "gauge", "230500", "NONE"]


def test_parse_oid() -> None:
    assert parse_oid(".1.3.6.1.4.1\n") == (1, 3, 6, 1, 4, 1)
    assert parse_oid("1.3.6") == (1, 3, 6)
    assert parse_oid(".1.-3") is None
    assert parse_oid("") is None
    assert oid_text((1, 3, 6)) == ".1.3.6"
