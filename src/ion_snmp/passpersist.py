"""net-snmp's pass_persist protocol: snmpd asks on the handler's stdin and reads the answers on its stdout.

    PING                     ->  PONG
    get, OID                 ->  OID, type, value; or NONE
    getnext, OID             ->  the next instance's OID, type and value; or NONE
    set, OID, type and value ->  not-writable: every object is read only

See "pass_persist" in snmpd.conf(5). snmpd waits for each answer, so answers come from the view the reader keeps
ready, never from a device.
"""

from __future__ import annotations

from typing import Callable, TextIO

from .objects import Instance, Oid, View


def parse_oid(text: str) -> Oid | None:
    """An OID as snmpd writes it, ".1.3.6.1.4.1...", or None if it isn't one."""
    parts = text.strip().lstrip(".").split(".")
    try:
        oid = tuple(int(part) for part in parts)
    except ValueError:
        return None
    return oid if all(part >= 0 for part in oid) else None


def oid_text(oid: Oid) -> str:
    return "." + ".".join(str(part) for part in oid)


def _answer(found: Instance | None) -> str:
    return "NONE" if found is None else f"{oid_text(found.oid)}\n{found.type}\n{found.value}"


def serve(current_view: Callable[[], View], requests: TextIO, answers: TextIO) -> None:
    """Answer snmpd until it closes the pipe."""
    while True:
        line = requests.readline()
        if not line:
            return  # snmpd closed the pipe: it is stopping, or restarting the handler
        command = line.strip().lower()
        if not command:
            continue
        if command == "ping":
            answer = "PONG"
        elif command in ("get", "getnext"):
            oid = parse_oid(requests.readline())
            view = current_view()
            if oid is None:
                answer = "NONE"
            else:
                answer = _answer(view.get(oid) if command == "get" else view.next(oid))
        elif command == "set":
            requests.readline()  # the OID
            requests.readline()  # the type and the value
            answer = "not-writable"
        else:
            answer = "NONE"  # snmpd sends nothing else, but never leave it waiting
        answers.write(answer + "\n")
        answers.flush()
