"""snmpd with the handler, asked the way a monitoring system asks: SNMPv2c and SNMPv3, walks, gets and a set.

These tests start net-snmp's snmpd as this user, on a free local port, with the handler under the MIB's root. They
run where snmpd and net-snmp's command-line tools are installed: macOS has both, and on Debian or Ubuntu they are
the snmpd and snmp packages. macOS's snmpd doesn't know the rocommunity, rwcommunity and rouser lines and answers
every request, so access control is left to snmpd's own tests. The SETs use a community that snmpd lets write, so
that they reach the handler on Linux as well.
"""

from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from ion_snmp import __version__
from ion_snmp.objects import MIB_ROOT
from ion_snmp.passpersist import oid_text

from .conftest import Simulator
from .samples import oid

SRC = Path(__file__).resolve().parent.parent / "src"
SEARCH = os.pathsep.join([os.environ.get("PATH", ""), "/usr/sbin", "/usr/local/sbin", "/opt/homebrew/sbin"])
SNMPD = shutil.which("snmpd", path=SEARCH)
TOOLS = {tool: shutil.which(tool, path=SEARCH) for tool in ("snmpget", "snmpset", "snmpwalk", "snmpbulkwalk")}

pytestmark = pytest.mark.skipif(
    SNMPD is None or None in TOOLS.values(), reason="net-snmp's snmpd and its command-line tools aren't installed"
)

V2C = ("-v2c", "-c", "public")
V3 = (
    "-v3", "-l", "authPriv", "-u", "monitor", "-a", "SHA", "-A", "auth-passphrase", "-x", "AES", "-X",
    "priv-passphrase",
)
# The README's SNMPv3 user authenticates with SHA-512, which net-snmp has since 5.8.
V3_SHA512 = (
    "-v3", "-l", "authPriv", "-u", "monitor512", "-a", "SHA-512", "-A", "auth-passphrase", "-x", "AES", "-X",
    "priv-passphrase",
)


def net_snmp_version() -> tuple[int, ...]:
    """snmpd's version, such as (5, 9, 3), or () when there is no snmpd or it doesn't say."""
    if SNMPD is None:
        return ()
    done = subprocess.run([SNMPD, "-v"], capture_output=True, text=True, timeout=30)
    match = re.search(r"NET-SNMP version:\s*([0-9]+(?:\.[0-9]+)*)", done.stdout + done.stderr)
    return tuple(int(part) for part in match.group(1).split(".")) if match else ()


SHA512 = net_snmp_version() >= (5, 8)

# The handler as the ion-snmp command runs it, with the package from this repository.
HANDLER = """\
import sys
sys.path.insert(0, {src!r})
from ion_snmp.__main__ import main
sys.exit(main(["--log-file", {log!r}, {config!r}]))
"""

# A varbind as net-snmp's tools print it with -On, such as: .1.3.6.1.4.1.67518.1.1.1.1.0 = STRING: "0.2.0". An empty
# string comes without its type: .1.3.6.1.4.1.67518.1.1.4.1.6.1.1 = ""
VARBIND = re.compile(r"(\.[0-9.]+) = (?:([A-Za-z0-9-]+): ?)?(.*)")

Varbind = tuple[str, str, str]  # OID, type, value


def free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def settings_in(directory: Path) -> dict[str, str]:
    """An environment in which net-snmp keeps its settings in `directory`, and reads none of the user's."""
    directory.mkdir()
    return {
        "PATH": SEARCH, "HOME": str(directory), "SNMP_PERSISTENT_DIR": str(directory), "SNMPCONFPATH": str(directory),
    }


def varbinds(output: str) -> list[Varbind]:
    """The OID, type and value of each varbind a tool printed. A string loses its quotes."""
    found: list[Varbind] = []
    for line in output.splitlines():
        match = VARBIND.fullmatch(line.strip())
        if match:
            name, kind, value = match.groups()
            if kind is None:
                if value != '""':
                    continue
                kind = "STRING"
            if kind == "STRING" and len(value) >= 2 and value[0] == value[-1] == '"':
                value = value[1:-1]
            found.append((name, kind, value))
    return found


class Agent:
    """snmpd on a free local port, with the handler for the iON objects."""

    def __init__(self, tmp_path: Path, config: Path) -> None:
        self.handler_log = tmp_path / "ion-snmp.log"
        handler = tmp_path / "handler.py"
        handler.write_text(
            HANDLER.format(src=str(SRC), log=str(self.handler_log), config=str(config)), encoding="utf-8"
        )
        command = f"{sys.executable} {handler}"
        if len(command.split()) != 2:
            pytest.skip("snmpd splits a pass_persist command at spaces, and a path here has one")
        self.port = free_udp_port()
        conf = tmp_path / "snmpd.conf"
        conf.write_text(
            f"agentAddress udp:127.0.0.1:{self.port}\n"
            "rocommunity public 127.0.0.1\n"
            "rwcommunity private 127.0.0.1\n"  # so that SETs reach the handler, which refuses them
            'createUser monitor SHA "auth-passphrase" AES "priv-passphrase"\n'
            "rouser monitor priv\n"
            + ('createUser monitor512 SHA-512 "auth-passphrase" AES "priv-passphrase"\nrouser monitor512 priv\n'
               if SHA512 else "")
            + f"pass_persist {oid_text(MIB_ROOT)} {command}\n",
            encoding="utf-8",
        )
        self.log = tmp_path / "snmpd.log"
        self.tool_settings = settings_in(tmp_path / "tools")
        assert SNMPD
        self.process = subprocess.Popen(
            [SNMPD, "-f", "-C", "-c", str(conf), "-Lf", str(self.log), "-p", str(tmp_path / "snmpd.pid")],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env=settings_in(tmp_path / "agent"),
        )

    def ask(
        self, tool: str, version: tuple[str, ...], *args: str, timeout: int = 5
    ) -> subprocess.CompletedProcess[str]:
        """Run one of net-snmp's tools against this agent, with numeric OIDs in what it prints."""
        path = TOOLS[tool]
        assert path
        return subprocess.run(
            [path, *version, "-On", "-t", str(timeout), "-r", "1", f"udp:127.0.0.1:{self.port}", *args],
            capture_output=True, text=True, env=self.tool_settings, timeout=120,
        )

    def get(self, version: tuple[str, ...], name: str, *index: int) -> tuple[str, str] | None:
        """The type and value of one instance, or None while it has none."""
        found = varbinds(self.ask("snmpget", version, oid_text(oid(name, *index)), timeout=2).stdout)
        return (found[0][1], found[0][2]) if found else None

    def walk(self, tool: str, version: tuple[str, ...]) -> list[Varbind]:
        """Every instance under the MIB's root."""
        done = self.ask(tool, version, oid_text(MIB_ROOT))
        assert done.returncode == 0 and "Timeout" not in done.stderr, done.stdout + done.stderr + self.logs()
        return varbinds(done.stdout)

    def logs(self) -> str:
        """The end of snmpd's log and of the handler's, to explain a failure."""
        text = ""
        for path in (self.log, self.handler_log):
            content = path.read_text(encoding="utf-8", errors="replace") if path.exists() else "(none)"
            text += f"\n--- {path.name} ---\n{content[-3000:]}"
        return text

    def stop(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)


@pytest.fixture
def agent(relay: Simulator, hanblue: Simulator, tmp_path: Path) -> Iterator[Agent]:
    """snmpd with the handler, for a simulated relay and a simulated HANblue."""
    config = tmp_path / "ion-snmp.conf"
    config.write_text(
        f"[relay 1]\nname = Kitchen\naddress = 127.0.0.1\nport = {relay.port}\nhttps = off\n\n"
        f"[hanblue 1]\nname = Main meter\naddress = 127.0.0.1\nport = {hanblue.port}\n",
        encoding="utf-8",
    )
    started = Agent(tmp_path, config)
    try:
        yield started
    finally:
        started.stop()


def wait_for_readings(agent: Agent, timeout: float = 60) -> None:
    """Wait until snmpd answers and the handler has both devices' info and a reading from each, after which the
    set of instances stays the same."""
    deadline = time.monotonic() + timeout
    while not (
        agent.get(V2C, "ionRelaySerialNumber", 1) == ("STRING", "SIM00001")
        and agent.get(V2C, "ionChannelVoltage", 1, 1) is not None
        and agent.get(V2C, "ionMeterReachable", 1) == ("INTEGER", "1")
        and agent.get(V2C, "ionMeterDeviceId", 1) is not None
    ):
        if agent.process.poll() is not None:
            raise AssertionError(f"snmpd stopped with status {agent.process.returncode}" + agent.logs())
        if time.monotonic() > deadline:
            raise AssertionError(f"no readings through snmpd after {timeout} s" + agent.logs())
        time.sleep(0.5)


def numeric(name: str) -> tuple[int, ...]:
    return tuple(int(part) for part in name.lstrip(".").split("."))


def test_snmpv2c_and_snmpv3_managers_read_the_devices(agent: Agent) -> None:
    wait_for_readings(agent)

    # SNMPv2c with GETBULK requests, which snmpd turns into one getnext after another to the handler.
    walked = agent.walk("snmpbulkwalk", V2C)
    order = [numeric(name) for name, _, _ in walked]
    assert order == sorted(set(order)), "the instances aren't in increasing order"
    found = {name: (kind, value) for name, kind, value in walked}
    assert found[oid_text(oid("ionAgentVersion"))] == ("STRING", __version__)
    assert found[oid_text(oid("ionRelayName", 1))] == ("STRING", "Kitchen")
    assert found[oid_text(oid("ionMeterName", 1))] == ("STRING", "Main meter")
    kind, millivolts = found[oid_text(oid("ionChannelVoltage", 1, 1))]
    assert kind == "Gauge32" and int(millivolts) > 0
    assert found[oid_text(oid("ionChannelEnergyImported", 1, 1))][0] == "Counter64"
    assert found[oid_text(oid("ionChannelDips", 1, 1))] == ("Counter32", "0")
    assert found[oid_text(oid("ionChannelGroup", 1, 4))] == ("Gauge32", "4")  # each channel is a group of its own
    assert found[oid_text(oid("ionRelayGroupChannels", 1, 4))] == ("STRING", "4")
    assert found[oid_text(oid("ionRelayGroupMode", 1, 1))] == ("INTEGER", "1")  # schedule
    assert found[oid_text(oid("ionRelayGroupModeCause", 1, 1))] == ("STRING", "")
    assert {"STRING", "INTEGER", "Gauge32", "Counter32", "Counter64"} <= {kind for kind, _ in found.values()}

    # SNMPv3 with authentication and encryption sees the same objects.
    assert [name for name, _, _ in agent.walk("snmpwalk", V3)] == [name for name, _, _ in walked]
    assert agent.get(V3, "ionRelaySerialNumber", 1) == ("STRING", "SIM00001")

    # Every object is read only. snmpd lets the community "private" write, so the SETs reach the handler, which
    # refuses them. net-snmp 5.6 sends a string's SET without its value and without the newline after it.
    writer = ("-v2c", "-c", "private")
    for target, kind, value in ((oid("ionRelayName", 1), "s", "Hall"), (oid("ionRelayGroupMode", 1, 1), "i", "2")):
        refused = agent.ask("snmpset", writer, oid_text(target), kind, value)
        said = refused.stdout + refused.stderr
        assert refused.returncode != 0 and "notWritable" in said, said + agent.logs()
    assert agent.get(V2C, "ionRelayName", 1) == ("STRING", "Kitchen")  # unchanged, and snmpd still answers

    agent.stop()
    log = agent.handler_log.read_text(encoding="utf-8")
    assert "Started for 1 relay and 1 HANblue" in log and "Traceback" not in log, agent.logs()


@pytest.mark.skipif(not SHA512, reason="this snmpd is older than net-snmp 5.8, which brought SHA-512")
def test_snmpv3_with_sha512_as_the_readme_sets_it_up(agent: Agent) -> None:
    wait_for_readings(agent)
    assert agent.get(V3_SHA512, "ionRelaySerialNumber", 1) == ("STRING", "SIM00001")
    names = [name for name, _, _ in agent.walk("snmpwalk", V3_SHA512)]
    assert oid_text(oid("ionRelayGroupMode", 1, 1)) in names and oid_text(oid("ionMeterName", 1)) in names
