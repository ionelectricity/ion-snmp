"""The MIB: the file in the repository is what the generator writes, and net-snmp reads it as the agent serves it."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from ion_snmp.mib import MODULE, mib_text
from ion_snmp.objects import AGENT, SCALARS, TABLES, column_oid, table_oid
from ion_snmp.passpersist import oid_text

MIBS = Path(__file__).resolve().parent.parent / "mibs"
MIB_FILE = MIBS / f"{MODULE}.txt"
SNMPTRANSLATE = shutil.which("snmptranslate")
needs_net_snmp = pytest.mark.skipif(SNMPTRANSLATE is None, reason="net-snmp's snmptranslate isn't installed")


def test_the_file_is_what_the_generator_writes() -> None:
    assert MIB_FILE.read_text(encoding="ascii") == mib_text(), (
        f"{MIB_FILE.name} is out of date. Write it again: python -m ion_snmp.mib > mibs/{MIB_FILE.name}"
    )


def test_plain_ascii_in_short_lines() -> None:
    text = mib_text()
    assert text.isascii() and "\t" not in text
    assert max(len(line) for line in text.splitlines()) <= 80


def expected_oids() -> dict[str, str]:
    """Every name the MIB defines for the agent's objects, and the OID the agent serves it at."""
    names = {column.name: oid_text(AGENT + (column.number,)) for column in SCALARS}
    for table in TABLES:
        names[table.name] = oid_text(table_oid(table))
        names[table.entry] = oid_text(table_oid(table) + (1,))
        for column in table.indexes + table.columns:
            names[column.name] = oid_text(column_oid(table, column))
    return names


def snmptranslate(tmp_path: Path, *args: str) -> str:
    """net-snmp's snmptranslate with this repository's MIB added, and none of the user's own settings."""
    assert SNMPTRANSLATE
    env = {
        "PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path),
        "SNMP_PERSISTENT_DIR": str(tmp_path), "SNMPCONFPATH": str(tmp_path),
    }
    done = subprocess.run(
        [SNMPTRANSLATE, "-M", f"+{MIBS}", "-m", MODULE, *args], capture_output=True, text=True, env=env, timeout=30
    )
    notices = ("No log handling enabled", "Created directory")  # about its index of MIB files, not about ours
    problems = [line for line in done.stderr.splitlines() if line.strip() and not line.startswith(notices)]
    assert done.returncode == 0 and not problems, done.stderr
    return done.stdout


@needs_net_snmp
def test_net_snmp_finds_every_object_where_the_agent_serves_it(tmp_path: Path) -> None:
    expected = expected_oids()
    output = snmptranslate(tmp_path, "-On", *(f"{MODULE}::{name}" for name in expected))
    assert [line for line in output.splitlines() if line.strip()] == list(expected.values())


@needs_net_snmp
def test_net_snmp_reads_types_units_and_access(tmp_path: Path) -> None:
    voltage = snmptranslate(tmp_path, "-Td", f"{MODULE}::ionChannelVoltage")
    assert "Gauge32" in voltage and '"mV"' in voltage and "read-only" in voltage
    mode = snmptranslate(tmp_path, "-Td", f"{MODULE}::ionRelayGroupMode")
    assert "manualOverride(2)" in mode and "fault(7)" in mode and "unknown(8)" in mode
    group_entry = snmptranslate(tmp_path, "-Td", f"{MODULE}::ionRelayGroupEntry")
    assert "ionRelayIndex, ionRelayGroupIndex" in group_entry
    index = snmptranslate(tmp_path, "-Td", f"{MODULE}::ionRelayIndex")
    assert "not-accessible" in index and "1..65535" in index
    entry = snmptranslate(tmp_path, "-Td", f"{MODULE}::ionChannelEntry")
    assert "ionRelayIndex, ionChannelIndex" in entry
