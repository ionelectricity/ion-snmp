"""SEMITRONICA-ION-MIB, written from the object tables that the agent serves, so the two can't drift apart.

    python -m ion_snmp.mib > mibs/SEMITRONICA-ION-MIB.txt

A test checks that the file in the repository is what this writes. MIB files are 7-bit ASCII, so the company's
name is written without its accent.
"""

from __future__ import annotations

import sys
import textwrap
from collections.abc import Iterable

from .objects import (
    AGENT,
    CHANNEL_TABLE,
    ENTERPRISE_NUMBER,
    METER_TABLE,
    OBJECTS,
    PHASE_TABLE,
    RELAY_GROUP_TABLE,
    RELAY_TABLE,
    SCALARS,
    TABLES,
    TARIFF_TABLE,
    Column,
    Table,
)

MODULE = "SEMITRONICA-ION-MIB"

# Change both when the objects change, and describe the change in REVISIONS. Nothing was released before this
# revision, so it is the first: the objects moved from the documentation enterprise number to Semitronica's own, and
# relay groups replaced the relay's variants and the channels' modes.
LAST_UPDATED = "202611300000Z"
REVISIONS = (("202611300000Z", "The first version."),)

DESCRIPTION = (
    "The iON Smart Relay and the HANblue meter reader, as the ion-snmp agent serves them. The agent reads each "
    "device over the local network and answers from what it last read. Measurements are integers in fixed units, "
    "which each object's UNITS clause names. A value the device doesn't report has no instance, and a device that "
    "doesn't answer keeps its rows but loses its measurements."
)

# Conformance groups, named ...ObjectsGroup so that they don't read as the relay's own groups.
GROUPS = (
    ("ionAgentObjectsGroup", "The agent's own objects.", None),
    ("ionRelayObjectsGroup", "The iON Smart Relays, their channels and their relay groups.",
     (RELAY_TABLE, CHANNEL_TABLE, RELAY_GROUP_TABLE)),
    ("ionMeterObjectsGroup", "The HANblue meter readers, and the phases and tariffs of their meters.",
     (METER_TABLE, PHASE_TABLE, TARIFF_TABLE)),
)
_TITLES = {  # a comment above each table
    RELAY_TABLE.name: "iON Smart Relays",
    CHANNEL_TABLE.name: "The relays' channels",
    RELAY_GROUP_TABLE.name: "The relays' relay groups",
    METER_TABLE.name: "HANblue meter readers, and the meters they read",
    PHASE_TABLE.name: "The meters' phases",
    TARIFF_TABLE.name: "The meters' tariffs",
}

_SMI = ("Integer32", "Unsigned32", "Gauge32", "Counter32", "Counter64")
_TC = ("DisplayString", "TruthValue")


def _quoted(text: str, indent: str = "        ") -> str:
    """A MIB string: the text in double quotes, wrapped to fit 72 columns."""
    lines = textwrap.wrap(text, width=72 - len(indent) - 1, break_on_hyphens=False)
    return indent + '"' + ("\n" + indent).join(lines) + '"'


def _syntax(column: Column) -> str:
    if column.enum:
        values = [f"{name}({number})" for name, number in column.enum]
        one_line = "INTEGER { " + ", ".join(values) + " }"
        if len("    SYNTAX      ") + len(one_line) <= 72:
            return one_line
        indent = " " * len("    SYNTAX      ")
        return "INTEGER {\n" + ",\n".join(f"{indent}    {value}" for value in values) + f"\n{indent}}}"
    if column.syntax == "DisplayString":
        return "DisplayString (SIZE (0..255))"
    if column.range:
        return f"{column.syntax} ({column.range})"
    return column.syntax


def _sequence_type(column: Column) -> str:
    """The type in a SEQUENCE, which takes no ranges or sizes."""
    return "INTEGER" if column.enum else column.syntax


def _object_type(column: Column, parent: str, accessible: bool = True) -> str:
    lines = [f"{column.name} OBJECT-TYPE", f"    SYNTAX      {_syntax(column)}"]
    if column.units:
        lines.append(f'    UNITS       "{column.units}"')
    lines += [
        f"    MAX-ACCESS  {'read-only' if accessible else 'not-accessible'}",
        "    STATUS      current",
        "    DESCRIPTION",
        _quoted(column.description),
        f"    ::= {{ {parent} {column.number} }}",
    ]
    return "\n".join(lines)


def _table(table: Table) -> str:
    entry_type = table.entry_type
    columns = table.indexes + table.columns
    width = max(len(column.name) for column in columns)
    sequence = ",\n".join(f"    {column.name.ljust(width)}  {_sequence_type(column)}" for column in columns)
    parts = [
        "\n".join([
            f"{table.name} OBJECT-TYPE",
            f"    SYNTAX      SEQUENCE OF {entry_type}",
            "    MAX-ACCESS  not-accessible",
            "    STATUS      current",
            "    DESCRIPTION",
            _quoted(table.description),
            f"    ::= {{ ionObjects {table.number} }}",
        ]),
        "\n".join([
            f"{table.entry} OBJECT-TYPE",
            f"    SYNTAX      {entry_type}",
            "    MAX-ACCESS  not-accessible",
            "    STATUS      current",
            "    DESCRIPTION",
            _quoted(f"One row of {table.name}."),
            f"    INDEX       {{ {', '.join(column.name for column in table.all_indexes)} }}",
            f"    ::= {{ {table.name} 1 }}",
        ]),
        f"{entry_type} ::= SEQUENCE {{\n{sequence}\n}}",
    ]
    parts += [_object_type(column, table.entry, accessible=False) for column in table.indexes]
    parts += [_object_type(column, table.entry) for column in table.columns]
    return "\n\n".join(parts)


def _names(columns: Iterable[Column], indent: str = "        ") -> str:
    """Object names for an OBJECTS clause, several to a line."""
    return textwrap.fill(", ".join(column.name for column in columns), width=72, initial_indent=indent,
                         subsequent_indent=indent, break_on_hyphens=False)


def _group(name: str, description: str, tables: tuple[Table, ...] | None, number: int) -> str:
    columns = list(SCALARS) if tables is None else [column for table in tables for column in table.columns]
    return "\n".join([
        f"{name} OBJECT-GROUP",
        "    OBJECTS {",
        _names(columns),
        "    }",
        "    STATUS      current",
        "    DESCRIPTION",
        _quoted(description),
        f"    ::= {{ ionGroups {number} }}",
    ])


def mib_text() -> str:
    """The whole MIB module."""
    syntaxes = {column.syntax for column in SCALARS} | {
        column.syntax for table in TABLES for column in table.indexes + table.columns
    }
    smi = textwrap.fill(
        ", ".join(["MODULE-IDENTITY", "OBJECT-TYPE", "enterprises", *(s for s in _SMI if s in syntaxes)]),
        width=72, initial_indent="    ", subsequent_indent="    ", break_on_hyphens=False,
    )
    tc = ", ".join(s for s in _TC if s in syntaxes)
    revisions = "\n".join(
        f'    REVISION    "{date}"\n    DESCRIPTION\n{_quoted(text)}' for date, text in REVISIONS
    )
    assert OBJECTS[-2:] == (1, 1) and AGENT[-1] == 1, "the MIB below writes this layout"
    header = f"""{MODULE} DEFINITIONS ::= BEGIN

-- Written by ion-snmp from the objects it serves: python -m ion_snmp.mib
-- Don't edit by hand. Change src/ion_snmp/objects.py and write it again.

IMPORTS
{smi}
        FROM SNMPv2-SMI
    {tc}
        FROM SNMPv2-TC
    MODULE-COMPLIANCE, OBJECT-GROUP
        FROM SNMPv2-CONF;

semitronicaIonMIB MODULE-IDENTITY
    LAST-UPDATED "{LAST_UPDATED}"
    ORGANIZATION "Semitronica - Tecnologias em Microelectronica, Lda."
    CONTACT-INFO
        "Semitronica
        https://github.com/ionelectricity/ion-snmp/issues"
    DESCRIPTION
{_quoted(DESCRIPTION)}
{revisions}
    ::= {{ semitronica 1 }}

-- Semitronica's Private Enterprise Number, registered with IANA.
semitronica OBJECT IDENTIFIER ::= {{ enterprises {ENTERPRISE_NUMBER} }}

ionObjects     OBJECT IDENTIFIER ::= {{ semitronicaIonMIB 1 }}
ionConformance OBJECT IDENTIFIER ::= {{ semitronicaIonMIB 2 }}
ionCompliances OBJECT IDENTIFIER ::= {{ ionConformance 1 }}
ionGroups      OBJECT IDENTIFIER ::= {{ ionConformance 2 }}

-- The agent

ionAgent OBJECT IDENTIFIER ::= {{ ionObjects 1 }}"""
    sections = [header]
    sections += [_object_type(column, "ionAgent") for column in SCALARS]
    for table in TABLES:
        sections.append(f"-- {_TITLES[table.name]}")
        sections.append(_table(table))
    sections.append("-- Conformance")
    sections.append("\n".join([
        "ionCompliance MODULE-COMPLIANCE",
        "    STATUS      current",
        "    DESCRIPTION",
        _quoted("An agent that serves the iON Smart Relay and HANblue objects."),
        "    MODULE",
        "        MANDATORY-GROUPS {",
        textwrap.fill(", ".join(name for name, _, _ in GROUPS), width=72, initial_indent=" " * 12,
                      subsequent_indent=" " * 12, break_on_hyphens=False),
        "        }",
        "    ::= { ionCompliances 1 }",
    ]))
    sections += [_group(name, text, tables, n) for n, (name, text, tables) in enumerate(GROUPS, start=1)]
    sections.append("END")
    return "\n\n".join(sections) + "\n"


def main() -> None:
    sys.stdout.write(mib_text())


if __name__ == "__main__":
    main()
