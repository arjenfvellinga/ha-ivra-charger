"""Read-only protocol for the c-Go battery charger over Bluetooth LE.

The charger exposes a Nordic UART Service (NUS). Commands are ASCII lines
terminated by ``\\r`` written to the RX characteristic; replies arrive as
``\\r\\n`` terminated ASCII lines on the TX characteristic (notifications).

This module has no Home Assistant imports so it can be tested on its own.

Only the commands the official app sends to *read* data are used. Commands
ending in ``=`` (``SN=``, ``CABLE=``, ``REDUCE=``) are settings queried with an
empty value; this module never sends a value after the ``=``.

Reverse engineered from a btsnoop capture of the official app:

    SN=          -> sn=26177600003_____,3
    SW:          -> sw:c-Go2 V1.20 Mar 27 2025
    HW:          -> hw:24V12A
    CURVES:      -> curves:5,0  followed by cu:<idx>,...*CS lines
    CABLE=       -> cable=20
    REDUCE=      -> reduce=2
    NR_CYCLES:   -> nr_cycles:0,12
    CYCLES:0,12  -> cycles:0,12 followed by cy:<idx>,...*CS lines

``cu`` and ``cy`` lines carry an NMEA style checksum: the XOR of every byte
between the ``:`` and the ``*``, as two hex digits. Lines can get corrupted in
transit (the capture contains one), so they are validated and re-requested.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from functools import reduce
import logging
import re

_LOGGER = logging.getLogger(__name__)

NUS_SERVICE_UUID = "6e400001-b5a3-f393-e0a9-e50e24dcca9e"
NUS_RX_CHAR_UUID = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"  # we write here
NUS_TX_CHAR_UUID = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"  # charger notifies here

# Advertised name: serial number, padded with underscores, plus a date code,
# e.g. "26177600003_____2412".
_NAME_RE = re.compile(r"^(?P<serial>\d{6,})_*(?P<date>\d{4})$")
_HW_RE = re.compile(r"^(?P<voltage>\d+)V(?P<current>\d+)A$")

# Cycle states seen in the capture, as labelled by the app. Others are unknown.
CYCLE_STATES: dict[int, str] = {
    3: "Absorption charge",
    4: "Post charge",
}

# Curve names seen in the app, keyed by the curve code (2nd field of a cu line).
CURVE_NAMES: dict[int, str] = {
    10: "Gel-combicurve",
}

IDLE_TIMEOUT = 3.0  # seconds without a new line before a reply is considered done
ATTEMPTS = 3


class ProtocolError(Exception):
    """The charger did not answer as expected."""


def parse_advertised_name(name: str | None) -> tuple[str, str] | None:
    """Return (serial, date code) if the name looks like one of these chargers."""
    if not name:
        return None
    match = _NAME_RE.match(name)
    if match is None:
        return None
    return match["serial"], match["date"]


def checksum(payload: str) -> int:
    """XOR of all characters, as used by the cu/cy lines."""
    return reduce(lambda acc, char: acc ^ ord(char), payload, 0)


def parse_checked_line(line: str, prefix: str) -> list[str] | None:
    """Parse ``<prefix>:a,b,c*CS``. Return the fields, or None if invalid."""
    if not line.startswith(f"{prefix}:") or "*" not in line:
        return None
    payload, _, received = line[len(prefix) + 1 :].rpartition("*")
    try:
        if int(received, 16) != checksum(payload):
            return None
    except ValueError:
        return None
    return payload.split(",")


@dataclass(frozen=True, slots=True)
class ChargeCurve:
    """One charge curve stored in the charger (``cu`` line).

    Only the voltages are interpreted (they match the cycle data: 28.8 V in
    absorption, 31.2 V in post charge). The other fields are kept raw.
    """

    index: int
    code: int
    absorption_voltage: float
    post_charge_voltage: float
    float_voltage: float
    raw: tuple[int, ...]

    @property
    def name(self) -> str:
        return CURVE_NAMES.get(self.code, f"Curve {self.code}")

    @classmethod
    def from_fields(cls, fields: list[str]) -> ChargeCurve | None:
        """Build from the fields of a cu line; None for empty slots (cu:-1,-)."""
        try:
            values = tuple(int(value) for value in fields)
        except ValueError:
            return None
        if len(values) < 6 or values[0] < 0:
            return None
        return cls(
            index=values[0],
            code=values[1],
            absorption_voltage=values[3] / 1000,
            post_charge_voltage=values[4] / 1000,
            float_voltage=values[5] / 1000,
            raw=values,
        )


@dataclass(frozen=True, slots=True)
class ChargeCycle:
    """One entry of the charge history (``cy`` line). Index 0 is the newest."""

    index: int
    duration_minutes: int
    voltage: float
    current: float
    pwm: int
    temperature: int
    capacity_ah: int
    state_code: int
    deep_discharge: bool
    contact_problem: bool
    error: int
    completed: bool

    @property
    def state(self) -> str:
        return CYCLE_STATES.get(self.state_code, f"Unknown ({self.state_code})")

    @classmethod
    def from_fields(cls, fields: list[str]) -> ChargeCycle | None:
        if len(fields) != 12:
            return None
        try:
            return cls(
                index=int(fields[0]),
                duration_minutes=int(fields[1]),
                voltage=float(fields[2]),
                current=float(fields[3]),
                pwm=int(fields[4]),
                temperature=int(fields[5]),
                capacity_ah=int(fields[6]),
                state_code=int(fields[7]),
                deep_discharge=fields[8] != "0",
                contact_problem=fields[9] != "0",
                error=int(fields[10]),
                completed=fields[11] != "0",
            )
        except ValueError:
            return None

    def as_dict(self) -> dict[str, object]:
        """Summary for the history attribute, numbered like the app (1 = newest)."""
        return {
            "cycle": self.index + 1,
            "duration_minutes": self.duration_minutes,
            "capacity_ah": self.capacity_ah,
            "completed": self.completed,
            "state": self.state,
            "voltage": self.voltage,
            "current": self.current,
            "temperature": self.temperature,
            "pwm": self.pwm,
            "deep_discharge": self.deep_discharge,
            "contact_problem": self.contact_problem,
            "error": self.error,
        }


@dataclass(slots=True)
class ChargerData:
    """Everything read from the charger in one session."""

    serial: str
    firmware: str
    hardware: str
    nominal_voltage: int | None = None
    max_current: int | None = None
    active_curve_index: int | None = None
    curves: dict[int, ChargeCurve] = field(default_factory=dict)
    cable_compensation: int | None = None
    current_reduction: int | None = None
    cycle_count: int = 0
    cycles: list[ChargeCycle] = field(default_factory=list)

    @property
    def model(self) -> str:
        """e.g. 'c-Go2' from 'c-Go2 V1.20 Mar 27 2025'."""
        return self.firmware.split(" ", 1)[0]

    @property
    def active_curve(self) -> ChargeCurve | None:
        if self.active_curve_index is None:
            return None
        return self.curves.get(self.active_curve_index)

    @property
    def charge_current(self) -> int | None:
        # Assumption: the app shows 10 A for a 12 A charger with reduce=2.
        if self.max_current is None or self.current_reduction is None:
            return None
        return self.max_current - self.current_reduction

    @property
    def last_cycle(self) -> ChargeCycle | None:
        return self.cycles[0] if self.cycles else None

    # Cumulative values are computed the same way the app does: over the history.
    @property
    def hours_charging(self) -> float:
        return round(sum(c.duration_minutes for c in self.cycles) / 60, 2)

    @property
    def cycles_completed(self) -> int:
        return sum(c.completed for c in self.cycles)

    @property
    def cycles_interrupted(self) -> int:
        return len(self.cycles) - self.cycles_completed

    @property
    def charged_ah(self) -> int:
        return sum(c.capacity_ah for c in self.cycles)

    @property
    def deep_discharges(self) -> int:
        return sum(c.deep_discharge for c in self.cycles)

    @property
    def contact_problems(self) -> int:
        return sum(c.contact_problem for c in self.cycles)


class ChargerSession:
    """Talks to the charger over any transport.

    ``write`` sends bytes to the NUS RX characteristic; the owner must call
    :meth:`feed` with every notification received on the TX characteristic.
    """

    def __init__(
        self,
        write: Callable[[bytes], Awaitable[object]],
        idle_timeout: float = IDLE_TIMEOUT,
    ) -> None:
        self._write = write
        self._idle_timeout = idle_timeout
        self._buffer = bytearray()
        self._lines: asyncio.Queue[str] = asyncio.Queue()

    def feed(self, data: bytes) -> None:
        """Handle a notification: split into lines and queue them."""
        self._buffer.extend(data)
        while (end := self._buffer.find(b"\n")) != -1:
            raw = bytes(self._buffer[:end]).rstrip(b"\r")
            del self._buffer[: end + 1]
            line = raw.decode("ascii", errors="replace")
            if line:
                self._lines.put_nowait(line)

    async def _exchange(
        self, command: str, done: Callable[[list[str]], bool]
    ) -> list[str]:
        """Send a command and collect lines until ``done`` or the line flow stops."""
        while not self._lines.empty():
            stale = self._lines.get_nowait()
            _LOGGER.debug("Discarding stale line %r", stale)
        _LOGGER.debug("> %s", command)
        await self._write(f"{command}\r".encode("ascii"))
        lines: list[str] = []
        while not done(lines):
            try:
                async with asyncio.timeout(self._idle_timeout):
                    line = await self._lines.get()
            except TimeoutError:
                break
            _LOGGER.debug("< %s", line)
            lines.append(line)
        return lines

    async def _query(self, command: str, prefix: str) -> str:
        """Send a command that has a single-line answer ``<prefix><value>``."""
        for _ in range(ATTEMPTS):
            lines = await self._exchange(
                command, lambda got: any(line.startswith(prefix) for line in got)
            )
            for line in lines:
                if line.startswith(prefix):
                    return line[len(prefix) :]
        raise ProtocolError(f"No answer to {command!r}")

    async def read_curves(self) -> tuple[int | None, dict[int, ChargeCurve]]:
        """Return (active curve index, curves)."""
        active: int | None = None
        count: int | None = None
        curves: dict[int, ChargeCurve] = {}

        def done(lines: list[str]) -> bool:
            """Finished once the last curve line arrived (valid or not)."""
            nonlocal count, active
            header = next((line for line in lines if line.startswith("curves:")), None)
            if header is None:
                return False
            first, _, second = header[7:].partition(",")
            count, active = int(first), int(second)
            return any(line.startswith(f"cu:{count - 1},") for line in lines)

        for _ in range(ATTEMPTS):
            count = None
            for line in await self._exchange("CURVES:", done):
                if (fields := parse_checked_line(line, "cu")) and (
                    curve := ChargeCurve.from_fields(fields)
                ):
                    curves[curve.index] = curve
            if count is not None and all(i in curves for i in range(count)):
                break
        return active, curves

    async def read_cycles(self) -> tuple[int, list[ChargeCycle]]:
        """Return (number of cycles, cycles newest first).

        Lines that fail their checksum are requested again; valid lines from
        every attempt are merged.
        """
        first, _, last = (await self._query("NR_CYCLES:", "nr_cycles:")).partition(",")
        start, end = int(first), int(last)
        wanted = set(range(start, end))
        if not wanted:
            return 0, []

        cycles: dict[int, ChargeCycle] = {}
        command = f"CYCLES:{start},{end}"
        for attempt in range(ATTEMPTS):
            lines = await self._exchange(
                command,
                lambda got: sum(line.startswith("cy:") for line in got) >= len(wanted),
            )
            for line in lines:
                if (fields := parse_checked_line(line, "cy")) and (
                    cycle := ChargeCycle.from_fields(fields)
                ):
                    cycles[cycle.index] = cycle
                elif line.startswith("cy:"):
                    _LOGGER.debug("Invalid cycle line (attempt %s): %r", attempt + 1, line)
            if wanted <= cycles.keys():
                break
        missing = wanted - cycles.keys()
        if missing:
            raise ProtocolError(f"Could not read cycles {sorted(missing)}")
        return end - start, [cycles[i] for i in sorted(wanted)]

    async def read_all(self) -> ChargerData:
        """Read everything the app shows."""
        serial_raw = await self._query("SN=", "sn=")
        firmware = await self._query("SW:", "sw:")
        hardware = await self._query("HW:", "hw:")
        data = ChargerData(
            serial=serial_raw.split(",", 1)[0].rstrip("_"),
            firmware=firmware,
            hardware=hardware,
        )
        if match := _HW_RE.match(hardware):
            data.nominal_voltage = int(match["voltage"])
            data.max_current = int(match["current"])
        data.active_curve_index, data.curves = await self.read_curves()
        data.cable_compensation = int(await self._query("CABLE=", "cable="))
        data.current_reduction = int(await self._query("REDUCE=", "reduce="))
        data.cycle_count, data.cycles = await self.read_cycles()
        return data
