"""The agent's configuration: the devices to follow, and how often to read them.

    [agent]
    relay_interval = 5
    hanblue_interval = 15
    events_interval = 5

    [relay 1]
    name = Workshop
    address = 192.168.1.50
    passcode = 12345678

    [hanblue 1]
    address = 192.168.1.60

N in [relay N] and [hanblue N] is the device's index in the SNMP tables, so a device keeps its index when others
are added or removed. The README describes every option.
"""

from __future__ import annotations

import configparser
import math
import os
import re
from dataclasses import dataclass

RELAY_MIN_INTERVAL = 3.0  # the relay refreshes its measurements every 3 seconds
HANBLUE_MIN_INTERVAL = 10.0  # the HANblue reads the meter at most every 10 seconds
EVENTS_MIN_INTERVAL = 3.0


class ConfigError(ValueError):
    """The configuration can't be used. The message names the file, the section and the option."""


@dataclass(frozen=True)
class RelayConfig:
    index: int
    name: str
    address: str
    port: int | None = None
    https: bool | None = None  # None: HTTPS, or plain HTTP when nothing answers on the HTTPS port
    passcode: str | None = None
    ca_cert: str | None = None  # file paths
    verify: bool = True
    client_cert: str | None = None
    client_key: str | None = None


@dataclass(frozen=True)
class HANblueConfig:
    index: int
    name: str
    address: str
    port: int | None = None


@dataclass(frozen=True)
class Config:
    relays: tuple[RelayConfig, ...] = ()
    hanblues: tuple[HANblueConfig, ...] = ()
    relay_interval: float = 5.0
    hanblue_interval: float = 15.0
    events_interval: float = 5.0


_SECTION = re.compile(r"(relay|hanblue) ([0-9]+)")
_INTERVALS = {
    "relay_interval": RELAY_MIN_INTERVAL,
    "hanblue_interval": HANBLUE_MIN_INTERVAL,
    "events_interval": EVENTS_MIN_INTERVAL,
}
_RELAY_KEYS = {"name", "address", "port", "https", "passcode", "ca_cert", "verify", "client_cert", "client_key"}
_HANBLUE_KEYS = {"name", "address", "port"}
_HTTPS = {"auto": None, "on": True, "off": False}


def load_config(path: str) -> Config:
    """Read the configuration file at `path`. Raises ConfigError, saying what is wrong and where."""
    parser = configparser.ConfigParser(interpolation=None, inline_comment_prefixes=("#", ";"))
    try:
        with open(path, encoding="utf-8") as file:
            parser.read_file(file)
    except OSError as exc:
        raise ConfigError(f"Can't read {path}: {exc.strerror or exc}") from exc
    except (configparser.Error, UnicodeDecodeError) as exc:
        raise ConfigError(f"{path}: {exc}") from exc
    if parser.defaults():
        raise ConfigError(f"{path}: a [DEFAULT] section isn't supported. Give each device its own options.")

    relays: list[RelayConfig] = []
    hanblues: list[HANblueConfig] = []
    intervals: dict[str, float] = {}
    for section in parser.sections():
        options = parser[section]
        where = f"{path}, [{section}]"
        if section == "agent":
            _check_keys(where, options, set(_INTERVALS))
            intervals = {key: _interval(where, key, options[key]) for key in options}
            continue
        match = _SECTION.fullmatch(section)
        if match is None:
            raise ConfigError(f"{where}: unknown section. Sections are [agent], [relay N] and [hanblue N].")
        kind, index = match.group(1), int(match.group(2))
        if not 1 <= index <= 65535:
            raise ConfigError(f"{where}: N must be from 1 to 65535.")
        known = relays if kind == "relay" else hanblues
        if any(device.index == index for device in known):
            raise ConfigError(f"{where}: another [{kind} N] section has the same N.")
        name = options.get("name", section).strip() or section
        address = _required(where, options, "address")
        if kind == "relay":
            _check_keys(where, options, _RELAY_KEYS)
            https = options.get("https", "auto").strip().lower()
            if https not in _HTTPS:
                raise ConfigError(f"{where}: https must be auto, on or off, not {https!r}.")
            try:
                verify = options.getboolean("verify", fallback=True)
            except ValueError as exc:
                raise ConfigError(f"{where}: verify must be yes or no.") from exc
            relays.append(RelayConfig(
                index=index, name=name, address=address, port=_port(where, options), https=_HTTPS[https],
                passcode=options.get("passcode", "").strip() or None, verify=verify,
                ca_cert=_file(where, options, "ca_cert"), client_cert=_file(where, options, "client_cert"),
                client_key=_file(where, options, "client_key"),
            ))
        else:
            _check_keys(where, options, _HANBLUE_KEYS)
            hanblues.append(HANblueConfig(index=index, name=name, address=address, port=_port(where, options)))
    if not relays and not hanblues:
        raise ConfigError(f"{path}: no [relay N] or [hanblue N] section, so there is nothing to read.")
    return Config(
        relays=tuple(sorted(relays, key=lambda r: r.index)),
        hanblues=tuple(sorted(hanblues, key=lambda h: h.index)),
        **intervals,
    )


def _check_keys(where: str, options: configparser.SectionProxy, allowed: set[str]) -> None:
    unknown = sorted(set(options) - allowed)
    if unknown:
        raise ConfigError(f"{where}: unknown option {unknown[0]!r}. The options here are {', '.join(sorted(allowed))}.")


def _required(where: str, options: configparser.SectionProxy, key: str) -> str:
    value = options.get(key, "").strip()
    if not value:
        raise ConfigError(f"{where}: {key} is missing.")
    return value


def _port(where: str, options: configparser.SectionProxy) -> int | None:
    text = options.get("port", "").strip()
    if not text:
        return None
    if not text.isdigit() or not 1 <= int(text) <= 65535:
        raise ConfigError(f"{where}: port must be a number from 1 to 65535, not {text!r}.")
    return int(text)


def _file(where: str, options: configparser.SectionProxy, key: str) -> str | None:
    path = options.get(key, "").strip()
    if not path:
        return None
    if not os.path.isfile(path):
        raise ConfigError(f"{where}: {key}: there is no file at {path}.")
    return path


def _interval(where: str, key: str, text: str) -> float:
    minimum = _INTERVALS[key]
    try:
        seconds = float(text)
    except ValueError as exc:
        raise ConfigError(f"{where}: {key} must be a number of seconds, not {text!r}.") from exc
    if not (math.isfinite(seconds) and seconds >= minimum):
        raise ConfigError(f"{where}: {key} must be at least {minimum:g} seconds.")
    return seconds
