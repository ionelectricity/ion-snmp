"""The pass_persist protocol, the way snmpd speaks it over the handler's stdin and stdout."""

from __future__ import annotations

import io
import os
import queue
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

from ion_snmp import __version__
from ion_snmp.objects import View
from ion_snmp.passpersist import SET_VALUE_WAIT, Requests, oid_text, parse_oid, serve
from ion_snmp.state import Snapshot

from .samples import grouped_relay, oid, snapshot


@contextmanager
def requests_from(data: bytes) -> Iterator[Requests]:
    """Requests that read `data` from a pipe, as the handler reads snmpd's, and then the end of the input."""
    read_end, write_end = os.pipe()
    try:
        os.write(write_end, data)
    finally:
        os.close(write_end)
    try:
        yield Requests(read_end)
    finally:
        os.close(read_end)


def talk(*lines: str, view: View | None = None) -> list[str]:
    """Send `lines` as snmpd would, and return the handler's answer lines."""
    current = view or View(snapshot())
    answers = io.StringIO()
    with requests_from("".join(line + "\n" for line in lines).encode()) as requests:
        serve(lambda: current, requests, answers)
    return answers.getvalue().splitlines()


def test_ping() -> None:
    assert talk("PING") == ["PONG"]


def test_get() -> None:
    name = oid_text(oid("ionRelayName", 1))
    assert talk("get", name) == [name, "string", "Workshop"]
    assert talk("get", oid_text(oid("ionRelayGroupName", 1, 2))) == ["NONE"]  # group 2 has no channels
    assert talk("get", oid_text(oid("ionRelayName"))) == ["NONE"]  # a column, not an instance


def test_getnext() -> None:
    first = oid_text(oid("ionRelayName", 1))
    assert talk("getnext", oid_text(oid("ionRelayName"))) == [first, "string", "Workshop"]
    assert talk("getnext", ".1.3.6.1.4.1") == [oid_text(oid("ionAgentVersion")), "string", __version__]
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
    off = grouped_relay()
    off.reading = None
    views = iter([View(snapshot()), View(Snapshot(relays=[off]))])
    answers = io.StringIO()
    voltage = oid_text(oid("ionChannelVoltage", 1, 1))
    with requests_from(f"get\n{voltage}\nget\n{voltage}\n".encode()) as requests:
        serve(lambda: next(views), requests, answers)
    assert answers.getvalue().splitlines() == [voltage, "gauge", "230500", "NONE"]


def test_parse_oid() -> None:
    assert parse_oid(".1.3.6.1.4.1\n") == (1, 3, 6, 1, 4, 1)
    assert parse_oid("1.3.6") == (1, 3, 6)
    assert parse_oid(".1.-3") is None
    assert parse_oid("") is None
    assert oid_text((1, 3, 6)) == ".1.3.6"


def test_requests_line_by_line() -> None:
    with requests_from(b"PING\nget\n.1.3\n\xff\ntail") as requests:
        assert [requests.line() for _ in range(7)] == ["PING", "get", ".1.3", "\ufffd", "tail", None, None]


def test_a_line_that_doesnt_end_in_time() -> None:
    read_end, write_end = os.pipe()
    try:
        requests = Requests(read_end)
        os.write(write_end, b"string ")
        started = time.monotonic()
        assert requests.line(wait=0.1) == "string "
        assert requests.line(wait=0.1) == ""  # nothing came in time, though the input hasn't ended
        assert time.monotonic() - started < 2
        os.write(write_end, b"PING\n")
        assert requests.line(wait=0.1) == "PING"
    finally:
        os.close(write_end)
        os.close(read_end)


class Answers:
    """The handler's answers, line by line, for a test to wait on while the handler runs."""

    def __init__(self) -> None:
        self.lines: queue.Queue[str] = queue.Queue()

    def write(self, text: str) -> int:
        for line in text.splitlines():
            self.lines.put(line)
        return len(text)

    def flush(self) -> None:
        pass


def test_a_set_whose_value_line_never_ends() -> None:
    """net-snmp 5.6 sends a SET of a string as "set", the OID and "string " without a newline, and then waits for
    the answer. The handler answers anyway, and goes on answering."""
    read_end, write_end = os.pipe()
    answers = Answers()
    current = View(snapshot())
    handler = threading.Thread(target=serve, args=(lambda: current, Requests(read_end), answers), daemon=True)
    handler.start()
    try:
        os.write(write_end, f"set\n{oid_text(oid('ionRelayName', 1))}\nstring ".encode())
        started = time.monotonic()
        assert answers.lines.get(timeout=5) == "not-writable"
        assert time.monotonic() - started < SET_VALUE_WAIT + 1
        os.write(write_end, b"PING\n")
        assert answers.lines.get(timeout=5) == "PONG"
    finally:
        os.close(write_end)
        handler.join(timeout=5)
        os.close(read_end)
    assert not handler.is_alive()
