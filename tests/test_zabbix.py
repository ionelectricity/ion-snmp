"""The Zabbix template: the file in the repository is what the generator writes, and it holds what Zabbix needs."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from ion_snmp import zabbix
from ion_snmp.objects import TABLES, column_oid, table_oid

TEMPLATE_FILE = Path(__file__).resolve().parent.parent / "templates" / "zabbix_ion_snmp.yaml"


def _template() -> dict[str, Any]:
    (template,) = zabbix.template()["zabbix_export"]["templates"]
    return template


def _prototypes(template: dict[str, Any]) -> list[dict[str, Any]]:
    return [prototype for rule in template["discovery_rules"] for prototype in rule["item_prototypes"]]


def test_the_file_is_what_the_generator_writes() -> None:
    assert TEMPLATE_FILE.read_text(encoding="utf-8") == zabbix.to_yaml(zabbix.template()), (
        f"{TEMPLATE_FILE.name} is out of date. Write it again: python -m ion_snmp.zabbix > "
        f"templates/{TEMPLATE_FILE.name}"
    )


def test_yaml_reads_the_file_back_as_written() -> None:
    yaml = pytest.importorskip("yaml")
    assert yaml.safe_load(TEMPLATE_FILE.read_text(encoding="utf-8")) == zabbix.template()


def test_strings_stay_strings() -> None:
    yaml = pytest.importorskip("yaml")
    document = {
        "a": ["it's", "1", "0.5", "yes", "null", "~", "", "{$X}", "#x: y", "- z", {"b": "one\n\ntwo\n", "c": ["0"]}],
        "d": "several\nlines",
    }
    assert yaml.safe_load(zabbix.to_yaml(document)) == document


@pytest.mark.parametrize(
    "document",
    [
        {"a": 1},
        {"a": []},
        {"a": {}},
        {"a": " indented\nline"},
        {"a": "a space \nat the end"},
        {"a": "\nblank first line"},
        {"a": "blank last line\n\n"},
    ],
)
def test_what_the_writer_refuses(document: dict[str, Any]) -> None:
    with pytest.raises((TypeError, ValueError)):
        zabbix.to_yaml(document)


def test_uuids_are_unique_and_shaped_like_random_ones() -> None:
    uuids = re.findall(r"uuid: '([^']*)'", zabbix.to_yaml(zabbix.template()))
    assert len(uuids) == len(set(uuids)) > 70
    for value in uuids:  # Zabbix refuses a uuid without the version 4 and variant bits
        assert re.fullmatch(r"[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}", value), value


def test_each_table_has_a_walk_and_a_discovery_rule_with_an_item_per_column() -> None:
    template = _template()
    items = {item["key"]: item for item in template["items"]}
    rules = {rule["key"]: rule for rule in template["discovery_rules"]}
    assert len(rules) == len(TABLES)
    for table in TABLES:
        walk = items[f"{zabbix.table_key(table)}.walk"]
        assert walk["type"] == "SNMP_AGENT" and walk["value_type"] == "TEXT"
        assert walk["snmp_oid"].startswith(f"walk[{zabbix.oid(table_oid(table) + (1,))}")
        rule = rules[f"{zabbix.table_key(table)}.discovery"]
        assert rule["master_item"] == {"key": walk["key"]}
        assert rule["preprocessing"][0]["type"] == "SNMP_WALK_TO_JSON"
        columns = [column for column in table.columns if not column.name.endswith("Name")]
        assert len(rule["item_prototypes"]) == len(columns)
        for prototype, column in zip(rule["item_prototypes"], columns):
            assert prototype["key"].endswith("[{#SNMPINDEX}]")
            assert prototype["master_item"] == {"key": walk["key"]}
            assert prototype["preprocessing"][0] == {
                "type": "SNMP_WALK_VALUE",
                "parameters": [f"{zabbix.oid(column_oid(table, column))}.{{#SNMPINDEX}}", "0"],
                "error_handler": "DISCARD_VALUE",
            }


def test_the_units_a_person_reads() -> None:
    by_key = {prototype["key"]: prototype for prototype in _prototypes(_template())}
    voltage = by_key["ion.channel.voltage[{#SNMPINDEX}]"]
    assert (voltage["value_type"], voltage["units"]) == ("FLOAT", "V")
    assert voltage["preprocessing"][1] == {"type": "MULTIPLIER", "parameters": ["0.001"]}
    power = by_key["ion.meter.active_power[{#SNMPINDEX}]"]
    assert (power["value_type"], power["units"]) == ("FLOAT", "W")  # signed: negative while exporting
    energy = by_key["ion.relay.energy_imported[{#SNMPINDEX}]"]
    assert "value_type" not in energy and energy["units"] == "Wh"  # unsigned, as Zabbix's default
    mode = by_key["ion.relay.group.mode[{#SNMPINDEX}]"]
    assert mode["valuemap"] == {"name": "SEMITRONICA-ION-MIB::ionRelayGroupMode"}
    assert mode["name"] == "Relay {#DEVICE}, {#NAME}: Mode"


def test_triggers_and_value_maps_name_what_the_template_has() -> None:
    template = _template()
    prototypes = _prototypes(template)
    keys = {item["key"] for item in template["items"]}
    triggers = [trigger for item in template["items"] for trigger in item.get("triggers", [])]
    for trigger in triggers:
        assert any(f"/{zabbix.TEMPLATE}/{key}" in trigger["expression"] for key in keys), trigger["expression"]
    prototype_keys = {prototype["key"] for prototype in prototypes}
    trigger_prototypes = [trigger for prototype in prototypes for trigger in prototype.get("trigger_prototypes", [])]
    for trigger in trigger_prototypes:
        assert any(f"/{zabbix.TEMPLATE}/{key}" in trigger["expression"] for key in prototype_keys), trigger
    assert len(triggers) + len(trigger_prototypes) == 12
    names = {trigger["name"]: trigger for trigger in trigger_prototypes}
    tripped = names["Relay {#DEVICE}, {#NAME}: Protection tripped"]
    assert tripped["expression"] == f"last(/{zabbix.TEMPLATE}/ion.relay.group.mode[{{#SNMPINDEX}}])=7"  # fault(7)
    assert tripped["priority"] == "HIGH"
    panel = names["Relay {#DEVICE}, {#NAME}: Switched on the panel"]
    assert panel["expression"].endswith("ion.relay.group.mode[{#SNMPINDEX}])=5")  # localControl(5)
    used = {part["valuemap"]["name"] for part in template["items"] + prototypes if "valuemap" in part}
    assert used == {valuemap["name"] for valuemap in template["valuemaps"]}


def test_the_javascript_step_names_each_row_after_its_device() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node isn't installed")
    rule = next(rule for rule in _template()["discovery_rules"] if rule["key"] == "ion.channel.discovery")
    (script,) = next(step for step in rule["preprocessing"] if step["type"] == "JAVASCRIPT")["parameters"]
    assert not re.search(r"=>|\blet\b|\bconst\b|`", script)  # ECMAScript 5, as Zabbix's Duktape runs
    # What SNMP walk to JSON makes of a channel walk: the relays' names come in rows of their own.
    walked = [
        {"{#SNMPINDEX}": "1", "{#DEVICE}": "Kitchen"},
        {"{#SNMPINDEX}": "2", "{#DEVICE}": "Garage"},
        {"{#SNMPINDEX}": "1.1", "{#NAME}": "Channel 1"},
        {"{#SNMPINDEX}": "2.4", "{#NAME}": "N"},
        {"{#SNMPINDEX}": "3.1", "{#NAME}": "L1"},  # a relay whose name the walk didn't get
    ]
    # Zabbix runs the script as the body of a function of `value`.
    program = f"process.stdout.write((function (value) {{\n{script}\n}})({json.dumps(json.dumps(walked))}));"
    result = subprocess.run([node, "-e", program], capture_output=True, text=True, timeout=30, check=True)
    assert json.loads(result.stdout) == [
        {"{#SNMPINDEX}": "1.1", "{#NAME}": "Channel 1", "{#DEVICE}": "Kitchen"},
        {"{#SNMPINDEX}": "2.4", "{#NAME}": "N", "{#DEVICE}": "Garage"},
        {"{#SNMPINDEX}": "3.1", "{#NAME}": "L1", "{#DEVICE}": "3"},
    ]
