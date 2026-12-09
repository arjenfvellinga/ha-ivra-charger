"""Tests for the charger protocol, replaying a btsnoop capture of the official app.

The capture (tests/fixtures/capture.json) was taken while charging. Expected
values come from the app screenshots of the same charger.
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

# Synthetic damage, to test that bad lines are detected and requested again.
GOOD_CYCLE = b"cy:5,576,31.1,0.5,59,39,18,4,0,0,0,1*21"
BAD_CYCLE = b"cy:5,576,31.1,0.5,59,39,18,40,0,0,1*21"  # a comma lost
# The Realtime screenshot (27.75 V, 10.1 A, 0.0 Ah, 01:00, 20.0 °C, Bulk charge).
SCREENSHOT_MEAS = "meas:27.749,10.080,20,2,0,1,0.01,637,1100,0,0,1,1,0,0*1A"


def _load_capture() -> tuple[dict[str, bytes], list[bytes]]:
    """Return (first reply per command, every MEAS: reply in order)."""
    replies: dict[str, bytes] = {}
    meas: list[bytes] = []
    for exchange in json.loads(FIXTURE.read_text()):
        reply = b"".join(bytes.fromhex(n) for n in exchange["notifications"])
        if exchange["command"] == "MEAS:":
            meas.append(reply)
        replies.setdefault(exchange["command"], reply)
    return replies, meas


class FakeCharger:
    """Answers commands with the recorded replies, in small BLE-sized chunks."""

    def __init__(
        self,
        corrupt_cycle_replies: int = 0,
        corrupt_meas_replies: int = 0,
        meas_index: int = 0,
        chunk: int = 20,
    ) -> None:
        self.replies, self.meas = _load_capture()
        self.corrupt_cycle_replies = corrupt_cycle_replies
        self.corrupt_meas_replies = corrupt_meas_replies
        self.meas_index = meas_index
        self.chunk = chunk
        self.commands: list[str] = []
        self.session = protocol.ChargerSession(self.write, idle_timeout=0.05)

    def reply_for(self, command: str) -> bytes:
        if command == "MEAS:":
            reply = self.meas[self.meas_index % len(self.meas)]
            self.meas_index += 1
            if self.corrupt_meas_replies > 0:
                self.corrupt_meas_replies -= 1
                reply = reply[: len(reply) // 2]  # cut off, no line end
            return reply
        reply = self.replies[command]
        if command.startswith("CYCLES:") and self.corrupt_cycle_replies > 0:
            self.corrupt_cycle_replies -= 1
            assert GOOD_CYCLE in reply
            reply = reply.replace(GOOD_CYCLE, BAD_CYCLE)
        return reply

    async def write(self, data: bytes) -> None:
        assert data.endswith(b"\r")
        command = data[:-1].decode()
        self.commands.append(command)
        reply = self.reply_for(command)
        loop = asyncio.get_running_loop()
        for i in range(0, len(reply), self.chunk):
            loop.call_soon(self.session.feed, reply[i : i + self.chunk])


def _screenshot_meas_index() -> int:
    _, meas = _load_capture()
    return [m.decode().strip() for m in meas].index(SCREENSHOT_MEAS)


def test_capture_checksums_are_valid() -> None:
    replies, meas = _load_capture()
    lines = b"".join([*replies.values(), *meas]).decode().split("\r\n")
    checked = [line for line in lines if "*" in line]
    assert len(checked) > 200
    for line in checked:
        prefix = line.split(":", 1)[0]
        assert protocol.parse_checked_line(line, prefix) is not None, line


def test_checksum() -> None:
    assert protocol.parse_checked_line(GOOD_CYCLE.decode(), "cy") is not None
    assert protocol.parse_checked_line(BAD_CYCLE.decode(), "cy") is None
    assert protocol.parse_checked_line("cu:-1,-*1D", "cu") == ["-1", "-"]


def test_parse_advertised_name() -> None:
    assert protocol.parse_advertised_name("26177600003_____2412") == ("26177600003", "2412")
    assert protocol.parse_advertised_name("Nordic_UART") is None
    assert protocol.parse_advertised_name(None) is None


def test_read_all_matches_app() -> None:
    charger = FakeCharger(meas_index=_screenshot_meas_index())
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
    assert data.cycle_range == (0, 12)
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

    # Realtime screen
    live = data.measurement
    assert live.state == "Bulk charge" and live.charging
    assert (round(live.voltage, 2), round(live.current, 1)) == (27.75, 10.1)
    assert (live.charged_ah, live.charge_time_minutes) == (0.01, 1)
    assert (live.temperature, live.error) == (20, 0)

    assert charger.commands.count("CYCLES:0,12") == 1


def test_measurement_after_battery_disconnected() -> None:
    _, meas = _load_capture()
    charger = FakeCharger(meas_index=len(meas) - 1)
    live = asyncio.run(charger.session.read_measurement())
    assert live.state == "Not charging" and not live.charging
    assert (live.current, live.charged_ah, live.charge_time_minutes) == (0.0, 0.0, 0)


def test_only_read_commands_are_sent() -> None:
    charger = FakeCharger()
    asyncio.run(charger.session.read_all())
    for command in charger.commands:
        # Settings are only ever queried with an empty value.
        assert "=" not in command or command.endswith("=")
    assert set(charger.commands) <= set(charger.replies)


def test_bad_lines_are_requested_again() -> None:
    charger = FakeCharger(corrupt_cycle_replies=1, corrupt_meas_replies=2)
    data = asyncio.run(charger.session.read_all())
    assert data.cycles[5].capacity_ah == 18
    assert data.measurement is not None
    assert charger.commands.count("CYCLES:0,12") == 2
    assert charger.commands.count("MEAS:") == 3


def test_gives_up_when_cycle_stays_corrupted() -> None:
    charger = FakeCharger(corrupt_cycle_replies=99)
    with pytest.raises(protocol.ProtocolError, match=r"\[5\]"):
        asyncio.run(charger.session.read_all())
    assert charger.commands.count("CYCLES:0,12") == protocol.ATTEMPTS
