"""The handler as snmpd runs it: requests on its stdin, answers on its stdout, and its stderr on the same pipe."""

from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

from ion_snmp import __version__
from ion_snmp.objects import MIB_ROOT
from ion_snmp.passpersist import oid_text

from .conftest import Simulator
from .samples import oid

SRC = Path(__file__).resolve().parent.parent / "src"


def handler_env() -> dict[str, str]:
    """The environment for a handler process, with this repository's package first on the path."""
    path = os.environ.get("PYTHONPATH")
    return dict(os.environ, PYTHONPATH=f"{SRC}{os.pathsep}{path}" if path else str(SRC))


def handler_command(config: Path, log: Path) -> list[str]:
    return [sys.executable, "-m", "ion_snmp", "--log-file", str(log), str(config)]


# Run in a process of its own: finds whether stderr is safe to write to, keeps stdout for the answers, then writes
# everywhere a library or the interpreter might, and answers once.
STRAY_WRITES = r"""
import os, sys, warnings
from ion_snmp.__main__ import _keep_stdout_for_answers, _stderr_is_safe
safe = _stderr_is_safe()
answers = _keep_stdout_for_answers()
print("print on stdout")
print("print on stderr", file=sys.stderr)
os.write(1, b"write on file descriptor 1\n")
os.write(2, b"write on file descriptor 2\n")
warnings.warn("a warning")
answers.write(f"PONG {safe}\n")
answers.flush()
"""


def test_only_the_answers_reach_snmpd() -> None:
    command = [sys.executable, "-c", STRAY_WRITES]
    # snmpd gives the handler's stderr the same pipe as its stdout.
    shared = subprocess.run(
        command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=handler_env(), timeout=30
    )
    assert (shared.returncode, shared.stdout) == (0, "PONG False\n")
    # Run by hand with stderr apart, messages may go to stderr until the handler takes it over.
    apart = subprocess.run(command, capture_output=True, text=True, env=handler_env(), timeout=30)
    assert (apart.returncode, apart.stdout, apart.stderr) == (0, "PONG True\n", "")


def test_a_configuration_file_it_cant_use(tmp_path: Path) -> None:
    config = tmp_path / "ion-snmp.conf"
    config.write_text("[relay one]\naddress = 127.0.0.1\n", encoding="utf-8")
    log = tmp_path / "ion-snmp.log"
    problem = "[relay one]: unknown section"
    as_snmpd_runs_it = subprocess.run(
        handler_command(config, log), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, env=handler_env(), timeout=30,
    )
    assert (as_snmpd_runs_it.returncode, as_snmpd_runs_it.stdout) == (2, "")  # nothing snmpd could take for an answer
    assert problem in log.read_text(encoding="utf-8")
    by_hand = subprocess.run(
        handler_command(config, log), stdin=subprocess.DEVNULL, capture_output=True, text=True, env=handler_env(),
        timeout=30,
    )
    assert (by_hand.returncode, by_hand.stdout) == (2, "")
    assert problem in by_hand.stderr


class Handler:
    """The handler in a process of its own, run as snmpd runs it."""

    def __init__(self, config: Path, log: Path) -> None:
        self.process = subprocess.Popen(
            handler_command(config, log), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, env=handler_env(),
        )
        self._lines: queue.Queue[str] = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        assert self.process.stdout is not None
        for line in self.process.stdout:
            self._lines.put(line.rstrip("\n"))

    def ask(self, *request: str) -> tuple[str, ...]:
        """Send one request, and read its answer: one line, or an instance's OID, type and value."""
        assert self.process.stdin is not None
        self.process.stdin.write("".join(line + "\n" for line in request))
        self.process.stdin.flush()
        first = self._lines.get(timeout=15)
        if not first.startswith("."):
            return (first,)
        return (first, self._lines.get(timeout=15), self._lines.get(timeout=15))

    def value(self, name: str, *index: int, timeout: float = 20) -> tuple[str, str]:
        """The type and value of an instance, once the handler has read it from its device."""
        deadline = time.monotonic() + timeout
        while True:
            answer = self.ask("get", oid_text(oid(name, *index)))
            if answer != ("NONE",):
                return answer[1], answer[2]
            if time.monotonic() > deadline:
                raise AssertionError(f"still no {name} after {timeout} s")
            time.sleep(0.1)

    def close(self) -> int:
        """Close the pipe, as snmpd does when it stops, and wait for the handler to end."""
        assert self.process.stdin is not None
        self.process.stdin.close()
        return self.process.wait(timeout=20)

    def kill(self) -> None:
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait(timeout=5)


def test_answers_from_the_devices(relay: Simulator, hanblue: Simulator, tmp_path: Path) -> None:
    config = tmp_path / "ion-snmp.conf"
    config.write_text(
        f"[relay 1]\nname = Kitchen\naddress = 127.0.0.1\nport = {relay.port}\nhttps = off\n\n"
        f"[hanblue 1]\nname = Main meter\naddress = 127.0.0.1\nport = {hanblue.port}\n",
        encoding="utf-8",
    )
    log = tmp_path / "ion-snmp.log"
    handler = Handler(config, log)
    try:
        assert handler.ask("PING") == ("PONG",)
        assert handler.ask("getnext", oid_text(MIB_ROOT)) == (oid_text(oid("ionAgentVersion")), "string", __version__)
        assert handler.value("ionRelayName", 1) == ("string", "Kitchen")
        assert handler.value("ionRelaySerialNumber", 1) == ("string", "SIM00001")
        kind, millivolts = handler.value("ionChannelVoltage", 1, 1)
        assert kind == "gauge" and int(millivolts) > 0
        assert handler.value("ionMeterReachable", 1) == ("integer", "1")
        assert handler.ask("set", oid_text(oid("ionRelayName", 1)), "string Hall") == ("not-writable",)
        assert handler.close() == 0
    finally:
        handler.kill()
    text = log.read_text(encoding="utf-8")
    assert "Started for 1 relay and 1 HANblue" in text and "snmpd closed the pipe" in text
    assert "Traceback" not in text
