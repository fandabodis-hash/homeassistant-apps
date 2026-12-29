"""Realistic Modbus RTU replay of Rotek ECU-RTG3 holding-register answers.

The fake ECU speaks framed RTU with CRC16 on a PTY. The reader sends FC03
requests and decodes the ECU bytes. No live serial port is opened.
"""
from __future__ import annotations

import os
import select
import threading
import time
import tty
from typing import Any


SLAVE_ID = 1

# Standby 00011: engine stopped, battery present, fuel sensor reporting.
STANDBY_REGISTERS = {
    0: 120,    # 12.0 kWh with high word 0
    1: 0,
    9: 0,
    10: 0,
    14: 0x0100,  # remote start input present, engine not running
    15: 0,
    16: 0,
    17: 0,
    18: 0,
    19: 0,
    20: 0,
    21: 18,
    22: 0,
    23: 21,
    24: 126,   # 12.6 V
    25: 0,
    26: 0,
}

# Running snapshot using documented scales. Not a live 00011 measurement.
RUNNING_REGISTERS = {
    0: 4520,
    1: 0,
    9: 98,
    10: 82,    # 8.2 kW
    14: 0x0100,
    15: 120,   # 12.0 A
    16: 118,
    17: 121,
    18: 231,
    19: 230,
    20: 229,
    21: 82,
    22: 350,   # 3.50 bar
    23: 21,
    24: 138,   # 13.8 V
    25: 500,   # 50.0 Hz
    26: 1500,
}


def crc16_modbus(data: bytes) -> int:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ 0xA001
            else:
                crc >>= 1
    return crc & 0xFFFF


def append_crc(frame: bytes) -> bytes:
    crc = crc16_modbus(frame)
    return frame + bytes((crc & 0xFF, crc >> 8))


def check_crc(frame: bytes) -> bool:
    if len(frame) < 4:
        return False
    body, lo, hi = frame[:-2], frame[-2], frame[-1]
    crc = crc16_modbus(body)
    return lo == (crc & 0xFF) and hi == (crc >> 8)


class FakeRotekEcu:
    """ECU-RTG3 stand-in: answers FC03, records every request, never accepts writes."""

    def __init__(self, registers: dict[int, int], slave_id: int = SLAVE_ID):
        self.registers = dict(registers)
        self.slave_id = slave_id
        self.requests: list[bytes] = []
        self.function_codes: list[int] = []
        self._stop = threading.Event()
        self.master_fd, self.slave_fd = os.openpty()
        tty.setraw(self.master_fd)
        tty.setraw(self.slave_fd)
        self.slave_path = os.ttyname(self.slave_fd)
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        try:
            os.close(self.master_fd)
        except OSError:
            pass
        try:
            os.close(self.slave_fd)
        except OSError:
            pass
        self._thread.join(timeout=1.0)

    def _serve(self) -> None:
        buf = bytearray()
        while not self._stop.is_set():
            ready, _, _ = select.select([self.master_fd], [], [], 0.05)
            if not ready:
                continue
            try:
                chunk = os.read(self.master_fd, 256)
            except OSError:
                return
            if not chunk:
                return
            buf.extend(chunk)
            while len(buf) >= 8:
                frame = bytes(buf[:8])
                if not check_crc(frame):
                    del buf[0]
                    continue
                del buf[:8]
                self.requests.append(frame)
                reply = self._reply(frame)
                if reply:
                    os.write(self.master_fd, reply)

    def _reply(self, frame: bytes) -> bytes:
        slave, function = frame[0], frame[1]
        self.function_codes.append(function)
        if slave != self.slave_id:
            return b""
        if function != 3:
            # Illegal function. A write must never succeed.
            return append_crc(bytes((slave, function | 0x80, 0x01)))
        start = (frame[2] << 8) | frame[3]
        count = (frame[4] << 8) | frame[5]
        if count < 1 or count > 16:
            return append_crc(bytes((slave, 0x83, 0x03)))
        payload = bytearray((slave, 0x03, count * 2))
        for offset in range(count):
            value = int(self.registers.get(start + offset, 0)) & 0xFFFF
            payload.append(value >> 8)
            payload.append(value & 0xFF)
        return append_crc(bytes(payload))


class _RtuResponse:
    def __init__(self, registers: list[int] | None, error: bool = False):
        self.registers = registers or []
        self._error = error

    def isError(self) -> bool:
        return self._error


class RtuReplayClient:
    """Minimal FC03 RTU client used by the adapter during replay."""

    def __init__(self, port: str, timeout: float = 1.0, **_kwargs: Any):
        self.port = port
        self.timeout = timeout
        self.fd: int | None = None
        self.writes: list[bytes] = []

    def connect(self) -> bool:
        self.fd = os.open(self.port, os.O_RDWR | os.O_NOCTTY)
        return True

    def close(self) -> None:
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def write_register(self, *args: Any, **kwargs: Any) -> None:
        raise RuntimeError("WRITE_FORBIDDEN")

    def read_holding_registers(
        self,
        address: int,
        count: int,
        device_id: int = SLAVE_ID,
        slave: int | None = None,
    ) -> _RtuResponse:
        if self.fd is None:
            return _RtuResponse(None, error=True)
        unit = device_id if slave is None else slave
        request = append_crc(bytes((
            unit,
            0x03,
            (address >> 8) & 0xFF,
            address & 0xFF,
            (count >> 8) & 0xFF,
            count & 0xFF,
        )))
        os.write(self.fd, request)
        deadline = time.time() + self.timeout
        buf = bytearray()
        expected = 5 + count * 2
        while time.time() < deadline and len(buf) < expected:
            ready, _, _ = select.select([self.fd], [], [], 0.05)
            if not ready:
                continue
            chunk = os.read(self.fd, expected - len(buf))
            if not chunk:
                break
            buf.extend(chunk)
        frame = bytes(buf)
        self.writes.append(request)
        if not check_crc(frame) or len(frame) < 5 or frame[1] != 0x03:
            return _RtuResponse(None, error=True)
        byte_count = frame[2]
        data = frame[3:3 + byte_count]
        if byte_count != count * 2 or len(data) != byte_count:
            return _RtuResponse(None, error=True)
        registers = [
            (data[index] << 8) | data[index + 1]
            for index in range(0, len(data), 2)
        ]
        return _RtuResponse(registers)


def replay_probe(adapter: Any, payload: dict[str, Any], inventory: list[dict[str, Any]],
                 registers: dict[int, int]) -> tuple[dict[str, Any], FakeRotekEcu]:
    ecu = FakeRotekEcu(registers)
    try:
        def factory(**kwargs: Any) -> RtuReplayClient:
            return RtuReplayClient(port=ecu.slave_path, timeout=kwargs.get("timeout", 1.0))

        result = adapter.probe_rotek_ecu_rtg3_readonly(
            payload,
            inventory=inventory,
            client_factory=factory,
            identity={
                "device_uuid": adapter.DEVICE_UUID,
                "site_id": adapter.SITE_ID,
                "serial_number": adapter.SERIAL,
            },
        )
        return result, ecu
    except Exception:
        ecu.close()
        raise
