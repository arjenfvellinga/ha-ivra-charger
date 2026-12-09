"""Tests for the charger protocol, replaying the btsnoop capture of the official app.

Expected values come from the app screenshots taken during the same session.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).parent.parent
FIXTURE = Path(__file__).parent / "fixtures" / "capture.json"

# Load protocol.py on its own: it has no Home Assistant imports.
_spec = importlib.util.spec_from_file_location(
    "ivra_protocol", ROOT / "custom_components" / "ivra_charger" / "protocol.py"
)
protocol = importlib.util.module_from_spec(_spec)
sys.modules["ivra_protocol"] = protocol
_spec.loader.exec_module(protocol)

# In the capture, the line for cycle #6 arrived corrupted (a comma was lost);
# its checksum does not match. This is what the line should have been.
CORRUPTED = b"cy:5,576,31.1,0.5,59,39,18,40,0,0,1*21"
REPAIRED = b"cy:5,576,31.1,0.5,59,39,18,4,0,0,0,1*21"


def _recorded_replies() -> dict[str, bytes]:
    replies: dict[str, bytes] = {}
    for exchange in json.loads(FIXTURE.read_text()):
        replies.setdefault(
            exchange["command"],
            b"".join(bytes.fromhex(n) for n in exchange["notifications"]),
        )
    return replies


class FakeCharger:
    """Answers commands with the recorded replies, in small BLE-sized chunks."""

    def __init__(self, corrupt_cycle_replies: int = 1, chunk: int = 20) -> None:
        self.replies = _recorded_replies()
        self.corrupt_cycle_replies = corrupt_cycle_replies
        self.chunk = chunk
        self.commands: list[str] = []
        self.session = protocol.ChargerSession(self.write, idle_timeout=0.05)

    async def write(self, data: bytes) -> None:
        assert data.endswith(b"\r")
        command = data[:-1].decode()
        self.commands.append(command)
        reply = self.replies[command]
        if command.startswith("CYCLES:"):
            if self.corrupt_cycle_replies > 0:
                self.corrupt_cycle_replies -= 1
                assert CORRUPTED in reply
            else:
                reply = reply.replace(CORRUPTED, REPAIRED)
        loop = asyncio.get_running_loop()
        for i in range(0, len(reply), self.chunk):
            loop.call_soon(self.session.feed, reply[i : i + self.chunk])


def test_checksum_matches_capture() -> None:
    assert protocol.parse_checked_line(REPAIRED.decode(), "cy") is not None
    assert protocol.parse_checked_line(CORRUPTED.decode(), "cy") is None
    assert protocol.parse_checked_line("cu:-1,-*1D", "cu") == ["-1", "-"]


def test_parse_advertised_name() -> None:
    assert protocol.parse_advertised_name("26177600003_____2412") == ("26177600003", "2412")
    assert protocol.parse_advertised_name("Nordic_UART") is None
    assert protocol.parse_advertised_name(None) is None


def test_read_all_matches_app() -> None:
    charger = FakeCharger()
    data = asyncio.run(charger.session.read_all())

    # General information screen
    assert data.serial == "26177600003"
    assert data.firmware == "c-Go2 V1.20 Mar 27 2025"
    assert data.model == "c-Go2"
    assert data.nominal_voltage == 24
    assert data.max_current == 12
    assert data.charge_current == 10
    assert data.active_curve.name == "Gel-combicurve"
    assert data.active_curve.absorption_voltage == 28.8
    assert data.cable_compensation == 20

    # Charge history: cumulative data
    assert data.hours_charging == 118.23
    assert len(data.cycles) == 12
    assert data.cycles_completed == 11
    assert data.cycles_interrupted == 1
    assert data.charged_ah == 272
    assert data.deep_discharges == 0
    assert data.contact_problems == 0

    # Charge history list, as (h:mm, Ah, completed)
    assert [
        (f"{c.duration_minutes // 60:02}:{c.duration_minutes % 60:02}", c.capacity_ah, c.completed)
        for c in data.cycles
    ] == [
        ("05:04", 20, False),
        ("01:10", 1, True),
        ("16:32", 2, True),
        ("13:20", 29, True),
        ("10:08", 27, True),
        ("09:36", 18, True),
        ("10:40", 29, True),
        ("10:08", 18, True),
        ("10:08", 31, True),
        ("11:12", 39, True),
        ("09:36", 24, True),
        ("10:40", 34, True),
    ]

    # Cycle #1 detail screen
    first = data.last_cycle
    assert (first.state, first.voltage, first.current) == ("Absorption charge", 28.8, 1.1)
    assert (first.temperature, first.pwm, first.error) == (36, 54, 0)
    assert not first.deep_discharge and not first.contact_problem
    # Cycle #2 and #3 detail screens
    assert (data.cycles[1].state, data.cycles[1].voltage, data.cycles[1].current) == (
        "Post charge", 31.2, 0.9
    )
    assert (data.cycles[2].voltage, data.cycles[2].current) == (28.7, 0.4)

    # The corrupted line was requested again
    assert charger.commands.count("CYCLES:0,12") == 2


def test_only_read_commands_are_sent() -> None:
    charger = FakeCharger()
    asyncio.run(charger.session.read_all())
    for command in charger.commands:
        # Settings are only ever queried with an empty value.
        assert "=" not in command or command.endswith("=")
    assert set(charger.commands) <= set(_recorded_replies())


def test_gives_up_when_cycle_stays_corrupted() -> None:
    charger = FakeCharger(corrupt_cycle_replies=99)
    with pytest.raises(protocol.ProtocolError, match=r"\[5\]"):
        asyncio.run(charger.session.read_all())
    assert charger.commands.count("CYCLES:0,12") == protocol.ATTEMPTS
