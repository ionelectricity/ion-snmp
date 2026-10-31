"""net-snmp's pass_persist protocol: snmpd asks on the handler's stdin and reads the answers on its stdout.

    PING                     ->  PONG
    get, OID                 ->  OID, type, value; or NONE
    getnext, OID             ->  the next instance's OID, type and value; or NONE
    set, OID, type and value ->  not-writable: every object is read only

See "pass_persist" in snmpd.conf(5). snmpd waits for each answer, so answers come from the view the reader keeps
ready, never from a device.
"""

from __future__ import annotations

import os
import select
import time
from typing import Callable, TextIO

from .objects import Instance, Oid, View

# Seconds to wait for the end of a SET's value line. snmpd writes each request whole and then waits for the
# answer, so a line that hasn't ended by then never will: net-snmp 5.6 cuts the value line of a string or an OID
# short, without the value and without the newline.
SET_VALUE_WAIT = 0.2

_CHUNK = 65536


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


class Requests:
    """snmpd's requests, line by line, from a file descriptor: the handler's stdin is 0.

    It reads the descriptor itself rather than through a buffered stream, so that it can stop waiting for a line
    that never ends.
    """

    def __init__(self, fd: int) -> None:
        self.fd = fd
        self._buffer = b""
        self._ended = False

    def line(self, wait: float | None = None) -> str | None:
        """The next line, without its newline, or None once the input has ended. With `wait`, stops waiting for
        the newline after `wait` seconds, and returns what came, which may be nothing."""
        deadline = None if wait is None else time.monotonic() + wait
        while b"\n" not in self._buffer and not self._ended:
            if deadline is not None:
                left = deadline - time.monotonic()
                if left <= 0 or not select.select([self.fd], [], [], left)[0]:
                    break
            chunk = os.read(self.fd, _CHUNK)
            if chunk:
                self._buffer += chunk
            else:
                self._ended = True
        if b"\n" in self._buffer:
            line, self._buffer = self._buffer.split(b"\n", 1)
        elif self._buffer or not self._ended:
            line, self._buffer = self._buffer, b""  # the line didn't end: in time, or before the input did
        else:
            return None
        return line.decode("utf-8", errors="replace")  # a SET's value can hold any bytes


def _answer(found: Instance | None) -> str:
    return "NONE" if found is None else f"{oid_text(found.oid)}\n{found.type}\n{found.value}"


def serve(current_view: Callable[[], View], requests: Requests, answers: TextIO) -> None:
    """Answer snmpd until it closes the pipe."""
    while True:
        line = requests.line()
        if line is None:
            return  # snmpd closed the pipe: it is stopping, or restarting the handler
        command = line.strip().lower()
        if not command:
            continue
        if command == "ping":
            answer = "PONG"
        elif command in ("get", "getnext"):
            oid = parse_oid(requests.line() or "")
            if oid is None:
                answer = "NONE"
            else:
                view = current_view()
                answer = _answer(view.get(oid) if command == "get" else view.next(oid))
        elif command == "set":
            requests.line()  # the OID
            requests.line(wait=SET_VALUE_WAIT)  # the type and the value, when snmpd sends them whole
            answer = "not-writable"
        else:
            answer = "NONE"  # snmpd sends nothing else, but never leave it waiting
        answers.write(answer + "\n")
        answers.flush()
