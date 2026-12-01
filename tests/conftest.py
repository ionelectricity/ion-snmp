"""The simulated devices from the ion-lan repository, for the tests that need one.

Those tests run only when ION_LAN_SIMULATOR names simulator/ion_sim.py in the ion-lan repository:

    ION_LAN_SIMULATOR=../ion-lan/simulator/ion_sim.py python -m pytest
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import urllib.request
from collections.abc import Iterator
from typing import Any

import pytest

SIMULATOR = os.environ.get("ION_LAN_SIMULATOR")


class Simulator:
    """A simulated device in a process of its own, on a free local port."""

    def __init__(self, *args: str) -> None:
        assert SIMULATOR
        self.process = subprocess.Popen(
            [sys.executable, SIMULATOR, *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True
        )
        assert self.process.stdout is not None
        self.port = int(json.loads(self.process.stdout.readline())["port"])

    def control(self, actions: dict[str, Any]) -> None:
        """Change the simulated device, through its test interface."""
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/__sim/control", data=json.dumps(actions).encode(),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        with urllib.request.urlopen(request, timeout=5) as answer:
            assert answer.status == 200

    def stop(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            self.process.wait(timeout=5)
        if self.process.stdout is not None:
            self.process.stdout.close()


def _simulator(*args: str) -> Iterator[Simulator]:
    if not SIMULATOR:
        pytest.skip("ION_LAN_SIMULATOR names no simulator script")
    simulator = Simulator(*args)
    try:
        yield simulator
    finally:
        simulator.stop()


@pytest.fixture
def relay() -> Iterator[Simulator]:
    """A simulated relay as it leaves the factory, each channel a group of its own, that refreshes its readings
    every 0.2 s."""
    yield from _simulator("relay", "--refresh", "0.2")


@pytest.fixture
def grouped_relay() -> Iterator[Simulator]:
    """A simulated relay whose channels 1 to 3 are group 1 (on) and channel 4 group 2 (off)."""
    yield from _simulator("relay", "--refresh", "0.2", "--apply-delay", "0.2", "--groups", "1,1,1,2")


@pytest.fixture
def locked_relay() -> Iterator[Simulator]:
    """A simulated relay that asks for the passcode 12345678."""
    yield from _simulator("relay", "--refresh", "0.2", "--passcode", "12345678")


@pytest.fixture
def hanblue() -> Iterator[Simulator]:
    """A simulated HANblue on a three-phase meter, that reads the meter every second."""
    yield from _simulator("hanblue", "--refresh", "1")


def closed_port() -> int:
    """A local port that nothing listens on."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])
