"""The configuration file."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from ion_snmp.config import Config, ConfigError, HANblueConfig, RelayConfig, load_config


def write(tmp_path: Path, text: str) -> str:
    path = tmp_path / "ion-snmp.conf"
    path.write_text(textwrap.dedent(text), encoding="utf-8")
    return str(path)


def test_a_full_configuration(tmp_path: Path) -> None:
    ca = tmp_path / "ca.pem"
    ca.write_text("-----BEGIN CERTIFICATE-----\n", encoding="utf-8")
    path = write(tmp_path, f"""
        [agent]
        relay_interval = 10
        events_interval = 6   # a comment

        [relay 2]
        name = Plant room
        address = 192.168.1.51
        port = 8443
        https = on
        passcode = 12345678
        ca_cert = {ca}
        verify = no

        [relay 1]
        address = 192.168.1.50

        [hanblue 1]
        name = Main meter
        address = 192.168.1.60
        """)
    config = load_config(path)
    assert config == Config(
        relays=(
            RelayConfig(index=1, name="relay 1", address="192.168.1.50"),  # in index order, named after the section
            RelayConfig(index=2, name="Plant room", address="192.168.1.51", port=8443, https=True,
                        passcode="12345678", ca_cert=str(ca), verify=False),
        ),
        hanblues=(HANblueConfig(index=1, name="Main meter", address="192.168.1.60"),),
        relay_interval=10.0,
        hanblue_interval=15.0,  # the default
        events_interval=6.0,
    )


def test_https(tmp_path: Path) -> None:
    for text, https in (("auto", None), ("on", True), ("off", False), ("OFF", False)):
        path = write(tmp_path, f"[relay 1]\naddress = a\nhttps = {text}\n")
        assert load_config(path).relays[0].https is https


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("[relay 1]\n", "[relay 1]: address is missing"),
        ("[relay 0]\naddress = a\n", "N must be from 1 to 65535"),
        ("[relay 70000]\naddress = a\n", "N must be from 1 to 65535"),
        ("[relay 1]\naddress = a\n[relay 01]\naddress = b\n", "[relay 01]: another [relay N] section has the same N"),
        ("[relays 1]\naddress = a\n", "unknown section"),
        ("[relay 1]\naddress = a\nadress = b\n", "unknown option 'adress'"),
        ("[hanblue 1]\naddress = a\npasscode = 12345678\n", "unknown option 'passcode'"),
        ("[relay 1]\naddress = a\nhttps = maybe\n", "https must be auto, on or off"),
        ("[relay 1]\naddress = a\nport = 70000\n", "port must be a number from 1 to 65535"),
        ("[relay 1]\naddress = a\nport = http\n", "port must be a number from 1 to 65535"),
        ("[relay 1]\naddress = a\nverify = sometimes\n", "verify must be yes or no"),
        ("[relay 1]\naddress = a\nca_cert = /nonexistent/ca.pem\n", "ca_cert: there is no file at"),
        ("[agent]\nrelay_interval = 1\n[relay 1]\naddress = a\n", "relay_interval must be at least 3 seconds"),
        ("[agent]\nhanblue_interval = inf\n[relay 1]\naddress = a\n", "hanblue_interval must be at least 10"),
        ("[agent]\nevents_interval = soon\n[relay 1]\naddress = a\n", "events_interval must be a number of seconds"),
        ("[agent]\nreading_interval = 5\n[relay 1]\naddress = a\n", "unknown option 'reading_interval'"),
        ("[agent]\n", "there is nothing to read"),
        ("[DEFAULT]\nport = 80\n[relay 1]\naddress = a\n", "a [DEFAULT] section isn't supported"),
        ("address = a\n", "File contains no section headers"),
        ("[relay 1]\naddress = a\naddress = b\n", "option 'address' in section 'relay 1' already exists"),
    ],
)
def test_errors(tmp_path: Path, text: str, message: str) -> None:
    with pytest.raises(ConfigError) as error:
        load_config(write(tmp_path, text))
    assert message in str(error.value)
    assert "ion-snmp.conf" in str(error.value)  # it names the file


def test_a_file_that_isnt_there(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="Can't read .*missing.conf: No such file or directory"):
        load_config(str(tmp_path / "missing.conf"))
