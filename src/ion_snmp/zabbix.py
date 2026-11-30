"""The Zabbix template, written from the objects the handler serves, so that the two can't drift apart.

    python -m ion_snmp.zabbix > templates/zabbix_ion_snmp.yaml

The template is in Zabbix's export format 7.0, which Zabbix 7.0 and every later version import. It reads each table
with one SNMP walk: a discovery rule finds the table's rows in the walk, and one item prototype per column takes each
row's value from it. Zabbix then sends snmpd one walk per table and interval, not one request per value.
"""

from __future__ import annotations

import hashlib
import re
import sys
import uuid
from collections.abc import Iterator
from typing import Any

from . import __version__
from .objects import AGENT, SCALARS, TABLES, Column, Oid, Table, column_oid, table_oid

FORMAT_VERSION = "7.0"
TEMPLATE = "iON Smart Relay and HANblue by SNMP"
MIB = "SEMITRONICA-ION-MIB"
# Zabbix's own UPS templates are in Templates/Power. With the uuid Zabbix gives that group, an import joins it rather
# than making a second group of the same name.
GROUP = {"uuid": "3dcd5bbe90534f9e8eb5c2d53756af63", "name": "Templates/Power"}
INTERVAL = "{$ION.INTERVAL}"  # how often Zabbix walks each table: a macro, so that each host can set its own

Document = dict[str, Any]  # a part of the template: every value is a str, a list or another Document


def stable_uuid(*path: str) -> str:
    """A uuid for one object of the template, the same each time the template is written.

    Importing a new version of the template then updates what the last import made instead of adding copies. Zabbix
    accepts only the shape of a random (version 4) uuid, so the hash gets that version's bits.
    """
    digest = hashlib.sha256("/".join(("ion-snmp", *path)).encode()).digest()
    return uuid.UUID(bytes=digest[:16], version=4).hex


def oid(parts: Oid) -> str:
    """An OID as Zabbix writes it, without a leading dot."""
    return ".".join(str(part) for part in parts)


# YAML. Every string is single-quoted, so that no value can turn into a number, a boolean or a null on the way in,
# and text of several lines is a block literal.


def to_yaml(document: Document) -> str:
    return "\n".join(_mapping(document, "")) + "\n"


def _mapping(document: Document, indent: str) -> Iterator[str]:
    for key, value in document.items():
        if isinstance(value, (dict, list)) and not value:
            raise ValueError(f"{key} is empty")  # YAML would read it back as a null
        if isinstance(value, dict):
            yield f"{indent}{key}:"
            yield from _mapping(value, indent + "  ")
        elif isinstance(value, list):
            yield f"{indent}{key}:"
            for item in value:
                if isinstance(item, dict):
                    first, *rest = _mapping(item, indent + "    ")
                    yield f"{indent}  - {first.lstrip(' ')}"
                    yield from rest
                else:
                    yield f"{indent}  - {_scalar(item, indent + '    ')}"
        else:
            yield f"{indent}{key}: {_scalar(value, indent + '  ')}"


def _scalar(value: str, indent: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{value!r} isn't a str")
    if "\n" not in value:
        return "'" + value.replace("'", "''") + "'"
    lines = value.split("\n")
    chomping = "|" if lines[-1] == "" else "|-"  # keep the one final line break, or have none
    if chomping == "|":
        lines.pop()
    # Blank lines at either end, spaces before the first line (which sets the indentation) and spaces at the ends of
    # lines wouldn't read back the same.
    if not lines[0] or not lines[-1] or lines[0][0].isspace() or any(line != line.rstrip() for line in lines):
        raise ValueError(f"{value!r} can't be a block literal")
    return chomping + "".join(f"\n{indent}{line}" if line else "\n" for line in lines)


def _fields(**fields: Any) -> Document:
    """A part of the template with its fields in the order given, leaving out empty lists."""
    return {key: value for key, value in fields.items() if value != []}


# Names. A table's key comes from its MIB name ('ionMeterPhaseTable': ion.meter.phase), and so do a column's key and
# title, from the words after its table's ('ionMeterPhaseVoltage': voltage, 'Voltage').

_ACRONYMS = {"Id": "ID", "Thd": "THD"}
_TITLES = {"ionRelayPowerUps": "Power-ups"}


def _words(name: str) -> list[str]:
    """'ionMeterPhaseTable': ['ion', 'Meter', 'Phase', 'Table']."""
    return re.findall(r"[A-Z]?[a-z]+", name)


def _prefix(table: Table) -> str:
    """'ionMeterPhaseTable': 'ionMeterPhase', which begins the name of every column in the table."""
    if not table.name.endswith("Table"):
        raise ValueError(f"{table.name} isn't named like a table")
    return table.name[: -len("Table")]


def table_key(table: Table) -> str:
    """'ionMeterPhaseTable': 'ion.meter.phase'."""
    return ".".join(word.lower() for word in _words(_prefix(table)))


def _own_words(prefix: str, column: Column) -> list[str]:
    """The words of a column's name after `prefix`: 'ionMeterPhaseVoltage' after 'ionMeterPhase' is ['Voltage']."""
    words, before = _words(column.name), _words(prefix)
    if words[: len(before)] != before or len(words) == len(before):
        raise ValueError(f"{column.name} isn't named after {prefix}")
    return words[len(before):]


def _key(prefix_key: str, words: list[str]) -> str:
    return f"{prefix_key}.{'_'.join(word.lower() for word in words)}"


def _title(column: Column, words: list[str]) -> str:
    """['Voltage', 'Thd']: 'Voltage THD'."""
    if column.name in _TITLES:
        return _TITLES[column.name]
    text = " ".join(_ACRONYMS.get(word, word.lower()) for word in words)
    return text[0].upper() + text[1:]


# Values. Zabbix stores each column as text, as an unsigned integer or as a float, in the unit a person reads.


def _valuemap_name(column: Column) -> str:
    return "SNMPv2-TC::TruthValue" if column.syntax == "TruthValue" else f"{MIB}::{column.name}"


def _value_fields(column: Column) -> Document:
    """A column's value type (unsigned when left out), unit and value map."""
    unit, factor = column.display
    fields: Document = {}
    if column.syntax == "DisplayString":
        fields.update(trends="0", value_type="CHAR")
    elif factor is not None or column.syntax == "Integer32":
        fields["value_type"] = "FLOAT"  # scaled, or signed: Zabbix's unsigned type can't hold an exported power
    if unit:
        fields["units"] = unit
    if column.enum or column.syntax == "TruthValue":
        fields["valuemap"] = {"name": _valuemap_name(column)}
    return fields


def _steps(column: Column) -> list[Document]:
    """What Zabbix does to a value once it has it: scale it to the unit a person reads, or keep a text only when it
    changes (and once a day)."""
    factor = column.display[1]
    if factor is not None:
        return [{"type": "MULTIPLIER", "parameters": [format(factor, "g")]}]
    if column.syntax == "DisplayString":
        return [{"type": "DISCARD_UNCHANGED_HEARTBEAT", "parameters": ["1d"]}]
    return []


def _description(column: Column) -> str:
    """The object's name and description from the MIB, and the unit the item stores its value in."""
    text = f"MIB: {MIB}::{column.name}\n{column.description}"
    unit, factor = column.display
    if factor is not None:
        stored = f"in {unit}" if unit else "as a plain number"
        text += f"\nThis item stores it {stored}: the MIB's value times {format(factor, 'g')}."
    return text


# Items on the host itself: one walk per table, and the agent's own scalars.


def _walk_key(table: Table) -> str:
    return f"{table_key(table)}.walk"


def _walk_item(table: Table) -> Document:
    """The walk of one whole table, which its discovery rule and its item prototypes read.

    A table whose rows belong to a device's (a relay's channels, a meter's phases and tariffs) also walks the
    devices' names, so that its discovery rule can name each row after its device.
    """
    key = _walk_key(table)
    walked = [table_oid(table) + (1,)]
    description = f"All of {table.name} in one walk"
    parent = _parent(table)
    if parent is not None:
        walked.append(column_oid(parent, _name_column(parent)))
        description += f", with the names in {_name_column(parent).name}"
    return _fields(
        uuid=stable_uuid("item", key),
        name=f"SNMP walk of {table.name}",
        type="SNMP_AGENT",
        snmp_oid=f"walk[{','.join(oid(part) for part in walked)}]",
        key=key,
        delay=INTERVAL,
        history="0",
        trends="0",
        value_type="TEXT",
        description=f"MIB: {MIB}\n{description}. The items of its rows take their values from it.",
        tags=[{"tag": "component", "value": "raw"}],
    )


def _agent_item(column: Column) -> Document:
    """One of the agent's own scalars, such as its version."""
    words = _own_words("ionAgent", column)
    key = _key("ion.agent", words)
    return _fields(
        uuid=stable_uuid("item", key),
        name=f"iON agent: {_title(column, words)}",
        type="SNMP_AGENT",
        snmp_oid=oid(AGENT + (column.number, 0)),
        key=key,
        delay="1h",
        **_value_fields(column),
        description=_description(column),
        preprocessing=_steps(column),
        tags=[{"tag": "component", "value": "agent"}],
    )


# Discovery. Each table's rule names its rows from the table's Name column, and a channel, a phase or a tariff also
# gets the name of its relay or meter.


def _name_column(table: Table) -> Column:
    (column,) = (column for column in table.columns if _own_words(_prefix(table), column) == ["Name"])
    return column


def _parent(table: Table) -> Table | None:
    """The relay or meter table whose rows a channel, phase or tariff row belongs to."""
    if table.parent_index is None:
        return None
    (parent,) = (other for other in TABLES if any(index is table.parent_index for index in other.indexes))
    return parent


_DEVICES = {"ion.relay": "Relay", "ion.meter": "HANblue"}  # what a person calls each device
_DISCOVERIES = {
    "ionRelayTable": "Relay discovery",
    "ionChannelTable": "Relay channel discovery",
    "ionRelayGroupTable": "Relay group discovery",
    "ionMeterTable": "HANblue discovery",
    "ionMeterPhaseTable": "Meter phase discovery",
    "ionMeterTariffTable": "Meter tariff discovery",
}


def _device(table: Table) -> str:
    """'Relay' or 'HANblue': what a row of the table is, or is part of."""
    return _DEVICES[table_key(_parent(table) or table)]


# SNMP walk to JSON makes one row per index, so the devices' names come out as rows of their own, indexed by the
# device alone. This moves each device's name onto the rows whose index starts with the device's, and drops the
# devices' own rows. Zabbix runs it in Duktape, so it is ECMAScript 5.
_NAME_ROWS_AFTER_DEVICES = """\
var rows = JSON.parse(value), devices = {}, named = [];
rows.forEach(function (row) {
    if (row['{#DEVICE}'] !== undefined) devices[row['{#SNMPINDEX}']] = row['{#DEVICE}'];
});
rows.forEach(function (row) {
    if (row['{#NAME}'] === undefined) return;
    var device = row['{#SNMPINDEX}'].split('.')[0];
    named.push({
        '{#SNMPINDEX}': row['{#SNMPINDEX}'],
        '{#NAME}': row['{#NAME}'],
        '{#DEVICE}': devices[device] === undefined ? device : devices[device]
    });
});
return JSON.stringify(named);"""


def _discovery_rule(table: Table) -> Document:
    key = f"{table_key(table)}.discovery"
    parent = _parent(table)
    fields = ["{#NAME}", oid(column_oid(table, _name_column(table))), "0"]
    if parent is not None:
        fields += ["{#DEVICE}", oid(column_oid(parent, _name_column(parent))), "0"]
    steps: list[Document] = [{"type": "SNMP_WALK_TO_JSON", "parameters": fields}]
    if parent is not None:
        steps.append({"type": "JAVASCRIPT", "parameters": [_NAME_ROWS_AFTER_DEVICES]})
    return _fields(
        uuid=stable_uuid("discovery", key),
        name=_DISCOVERIES[table.name],
        type="DEPENDENT",
        key=key,
        delay="0",
        description=f"MIB: {MIB}::{table.name}\n{table.description}",
        item_prototypes=[_prototype(table, column) for column in table.columns if column is not _name_column(table)],
        master_item={"key": _walk_key(table)},
        preprocessing=steps,
    )


def _prototype(table: Table, column: Column) -> Document:
    """One column, for each row the table's discovery rule finds."""
    words = _own_words(_prefix(table), column)
    key = f"{_key(table_key(table), words)}[{{#SNMPINDEX}}]"
    device = _device(table)
    subject = f"{device} {{#NAME}}" if _parent(table) is None else f"{device} {{#DEVICE}}, {{#NAME}}"
    walk_value = {
        "type": "SNMP_WALK_VALUE",
        "parameters": [f"{oid(column_oid(table, column))}.{{#SNMPINDEX}}", "0"],
        # No instance (a device that doesn't answer, a value the meter doesn't report) means no new value rather
        # than an error: the trigger on the device's Reachable item says why.
        "error_handler": "DISCARD_VALUE",
    }
    return _fields(
        uuid=stable_uuid("prototype", key),
        name=f"{subject}: {_title(column, words)}",
        type="DEPENDENT",
        key=key,
        delay="0",
        **_value_fields(column),
        description=_description(column),
        preprocessing=[walk_value, *_steps(column)],
        master_item={"key": _walk_key(table)},
        tags=[
            {"tag": "component", "value": table_key(table).split(".")[-1]},
            {"tag": device.lower(), "value": "{#NAME}" if _parent(table) is None else "{#DEVICE}"},
        ],
        trigger_prototypes=_triggers(column, key, subject),
    )


# Triggers, by column: when each problem starts, its name, its severity and what to check. A condition can name the
# column's enumeration values, such as {fault}.
_TRIGGERS = {
    "ionRelayReachable": [(
        "last({item})=2", "Not answering", "WARNING",
        "The agent's last reading of the relay got no answer. Check that the relay has power and is on the "
        "network, and its address and passcode in the agent's configuration.",
    )],
    "ionRelayStale": [(
        "last({item})=1", "Measurements are stale", "WARNING",
        "The relay answers, but its measurements are more than 30 seconds old, which points to a fault inside "
        "the relay.",
    )],
    "ionRelayGroupMode": [
        (
            "last({item})={fault}", "Protection tripped", "HIGH",
            "A protection of the relay tripped and opened the group's relays: the group's Mode cause item says "
            "which. The group is locked, and takes no command until it is released, which puts it in manual "
            "override. Find out why it tripped before releasing it.",
        ),
        (
            "last({item})={localControl}", "Switched on the panel", "WARNING",
            "Someone switched the group by hand on the relay's panel. The group is locked, and takes no command "
            "from the network until it is released, which puts it in manual override.",
        ),
    ],
    "ionMeterReachable": [(
        "last({item})=2", "Not answering", "WARNING",
        "The agent's last reading of the HANblue got no meter reading. Check that the HANblue is on the network "
        "and on the meter's customer port, and its address in the agent's configuration.",
    )],
    "ionMeterSupplyOn": [(
        "last({item})=2", "Supply is cut off", "HIGH",
        "The meter's own breaker has cut the power to the installation.",
    )],
}
# Voltage events, which the relay logs: a problem for each walk that finds a new one.
_EVENTS = {
    "ionChannelInterruptions": ("Supply interruption", "supply interruptions"),
    "ionChannelDips": ("Voltage dip", "voltage dips"),
    "ionChannelSwells": ("Voltage swell", "voltage swells"),
    "ionChannelRapidVoltageChanges": ("Rapid voltage change", "rapid voltage changes"),
    "ionChannelOtherVoltageEvents": ("Voltage event", "voltage events of other kinds"),
}


def _triggers(column: Column, key: str, subject: str) -> list[Document]:
    item = f"/{TEMPLATE}/{key}"
    problems: list[tuple[str, str, str, str]] = []  # expression, name, priority, description
    if column.name in _EVENTS:
        name, kind = _EVENTS[column.name]
        problems.append((f"change({item})>0", name, "INFO", f"The relay logged one or more {kind} on this channel "
                         "since the last walk. The problem ends at the next walk that finds none."))
    for condition, name, priority, description in _TRIGGERS.get(column.name, []):
        problems.append((condition.format(item=item, **dict(column.enum)), name, priority, description))
    return [
        _fields(
            uuid=stable_uuid("trigger", key, name),
            expression=expression,
            name=f"{subject}: {name}",
            priority=priority,
            description=description,
        )
        for expression, name, priority, description in problems
    ]


# Whether snmpd answers at all, with the item and trigger Zabbix's own SNMP templates use.


def _availability_item() -> Document:
    key = "zabbix[host,snmp,available]"
    return _fields(
        uuid=stable_uuid("item", key),
        name="SNMP agent availability",
        type="INTERNAL",
        key=key,
        history="7d",
        description="Whether Zabbix's SNMP checks of this host get answers: 0 not available, 1 available, 2 unknown.",
        valuemap={"name": "zabbix.host.available"},
        tags=[{"tag": "component", "value": "health"}],
        triggers=[
            _fields(
                uuid=stable_uuid("trigger", key),
                expression=f"max(/{TEMPLATE}/{key},{{$SNMP.TIMEOUT}})=0",
                name="No SNMP data collection",
                opdata="Current state: {ITEM.LASTVALUE1}",
                priority="WARNING",
                description="Zabbix gets no answers from snmpd on this host. Check that snmpd runs, the host's SNMP "
                "interface (address, port, version and credentials), and any firewall between them.",
            )
        ],
    )


def _valuemaps() -> list[Document]:
    """TruthValue, the MIB's enumerations, and Zabbix's states of availability."""
    maps = {"SNMPv2-TC::TruthValue": [("1", "true"), ("2", "false")]}
    for column in (column for table in TABLES for column in table.columns):
        if column.enum:
            maps[_valuemap_name(column)] = [(str(number), name) for name, number in column.enum]
    maps["zabbix.host.available"] = [("0", "not available"), ("1", "available"), ("2", "unknown")]
    return [
        _fields(
            uuid=stable_uuid("valuemap", name),
            name=name,
            mappings=[{"value": value, "newvalue": text} for value, text in mappings],
        )
        for name, mappings in maps.items()
    ]


# The template.

_DESCRIPTION = f"""\
The iON Smart Relays and HANblue meter readers that an ion-snmp agent reads. Link this template to the host that \
runs snmpd with ion-snmp, and give that host an SNMP interface (SNMPv2c or SNMPv3).

Zabbix walks each of the agent's tables every {{$ION.INTERVAL}}. From the walks it discovers the relays with their \
channels and relay groups, and the HANblue meter readers with their meters' phases and tariffs.

MIBs used:
{MIB}

Written by ion-snmp {__version__} (python -m ion_snmp.zabbix). Setup: https://github.com/ionelectricity/ion-snmp
"""

_MACROS = (
    (INTERVAL, "1m", "How often Zabbix walks each of the agent's tables."),
    ("{$SNMP.TIMEOUT}", "5m", "How long snmpd may go without answering before the problem 'No SNMP data "
     "collection' starts."),
)


def template() -> Document:
    """The whole export, for to_yaml()."""
    return {
        "zabbix_export": {
            "version": FORMAT_VERSION,
            "template_groups": [GROUP],
            "templates": [
                _fields(
                    uuid=stable_uuid("template"),
                    template=TEMPLATE,
                    name=TEMPLATE,
                    description=_DESCRIPTION,
                    vendor={"name": "Semitrónica", "version": __version__},
                    groups=[{"name": GROUP["name"]}],
                    items=[_availability_item(), *map(_agent_item, SCALARS), *map(_walk_item, TABLES)],
                    discovery_rules=[_discovery_rule(table) for table in TABLES],
                    tags=[{"tag": "class", "value": "power"}, {"tag": "target", "value": "ion"}],
                    macros=[{"macro": name, "value": value, "description": text} for name, value, text in _MACROS],
                    valuemaps=_valuemaps(),
                )
            ],
        }
    }


def main() -> None:
    sys.stdout.buffer.write(to_yaml(template()).encode())  # UTF-8 whatever the locale, for the brand's accent


if __name__ == "__main__":
    main()
