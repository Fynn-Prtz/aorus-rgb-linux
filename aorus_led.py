#!/usr/bin/env python3
"""Fan / side / top RGB of Gigabyte AORUS RTX 30 MASTER and XTREME cards (the ones with the LCD) on Linux.

No dependencies: plain i2c-dev ioctls. Works as a library (`AorusLed`) and as a command line tool.

Protocol (see README.md) — every command is one 64-byte raw write to 7-bit address 0x60 on the
card's "NVIDIA i2c adapter 1":
  probe  D6 00…            then read 4 bytes -> D6 <firmware, hi.lo nibble> ..
  set    E6 zone mode brightness speed direction count  R G B × count  00…
  save   AA 00…            keep the current lighting across power cycles

Safety: dry run unless --send is given, only address 0x60 on adapter 1 is ever used, only cards
on the known list are touched, the chip has to answer the probe before anything is set, and
every field is limited to the values Gigabyte's own software sends.
"""

from __future__ import annotations

import argparse
import ctypes
import fcntl
import os
import sys
import time
from pathlib import Path

ADDR = 0x60
PACKET = 64
BUS_PREFIX = "NVIDIA i2c adapter 1 at"     # the LED chip (and the LCD) hang off adapter 1; the others are display DDC lines
GIGABYTE = 0x1458
# PCI subsystem device id -> name. Only add a card after its probe answered D6 on real hardware.
CARDS = {
    0x4081: "AORUS GeForce RTX 3080 Ti MASTER 12G",        # tested
    0x403D: "AORUS GeForce RTX 3080 MASTER 10G",           # same controller per SignalRGB, untested here
    0x403E: "AORUS GeForce RTX 3080 MASTER 10G (rev 2)",
    0x40A5: "AORUS GeForce RTX 3080 MASTER 12G",
    0x4080: "AORUS GeForce RTX 3080 Ti XTREME 12G",
    0x4041: "AORUS GeForce RTX 3090 XTREME 24G",
}
ZONES = {"fan1": (2, 3), "fan2": (3, 3), "fan3": (4, 3), "side": (5, 3), "top": (6, 6)}   # name -> (id, LEDs)
MODES = {"static": 1, "pulse": 2, "cycle": 3, "flash": 4, "gradient": 5, "colorshift": 6,
         "wave": 7, "dflash": 8, "tricolor": 11}
MAX_COLORS = 8
# Colours Gigabyte's software sends for the multi-colour effects (the count per effect is fixed there).
RAINBOW = [(255, 0, 0), (255, 0x72, 0), (255, 255, 0), (0, 255, 0), (0, 255, 255), (0, 0, 255), (255, 0, 255), (255, 0x80, 0x80)]
EFFECT_COLORS = {"cycle": RAINBOW, "colorshift": RAINBOW, "wave": RAINBOW,
                 "gradient": [(255, 0x99, 0), (255, 0xF7, 0), (0x5D, 255, 0), (0, 0xD3, 255), (0, 0x2B, 255), (255, 255, 255)],
                 "tricolor": [(0, 0, 255), (0x7D, 0, 255), (255, 0, 255)]}

_I2C_RDWR, _I2C_M_RD = 0x0707, 0x0001

Color = tuple[int, int, int]


class _Msg(ctypes.Structure):
    _fields_ = [("addr", ctypes.c_uint16), ("flags", ctypes.c_uint16), ("len", ctypes.c_uint16),
                ("buf", ctypes.c_void_p)]


class _RdWr(ctypes.Structure):
    _fields_ = [("msgs", ctypes.POINTER(_Msg)), ("nmsgs", ctypes.c_uint32)]


def _pad(data: list[int]) -> bytes:
    if len(data) > PACKET or not all(0 <= b <= 255 for b in data):
        raise ValueError("bad packet")
    return bytes(data) + bytes(PACKET - len(data))


def probe_packet() -> bytes:
    return _pad([0xD6])


def save_packet() -> bytes:
    return _pad([0xAA])


def set_packet(zone: str, colors: list[Color], mode: str = "static",
               bright: int = 10, speed: int = 2, direction: int = 3) -> bytes:
    """bright 0-10 (sent as percent), speed 1-6, direction 3 or 4. A single colour fills the zone;
    several colours are per-LED in static mode and the effect's palette otherwise."""
    zid, n = ZONES[zone]
    if not (0 <= bright <= 10 and 1 <= speed <= 6 and direction in (3, 4) and 1 <= len(colors) <= MAX_COLORS):
        raise ValueError("value outside the range Gigabyte's own software sends")
    if len(colors) == 1:
        colors = list(colors) * n
    flat = [c for rgb in colors for c in rgb]
    return _pad([0xE6, zid, MODES[mode], bright * 10, speed, direction, len(colors), *flat])


def find_bus() -> tuple[int, str, int] | None:
    """(i2c bus number, PCI address, subsystem device id) of a supported card's adapter 1."""
    for d in sorted(Path("/sys/class/i2c-dev").glob("i2c-*")):
        try:
            if not (d / "name").read_text().startswith(BUS_PREFIX):
                continue
            pci = (d / "device").resolve().parent
            if int((pci / "subsystem_vendor").read_text(), 16) != GIGABYTE:
                continue
            sub = int((pci / "subsystem_device").read_text(), 16)
            if sub in CARDS:
                return int(d.name.split("-")[1]), pci.name, sub
        except (OSError, ValueError):
            continue
    return None


class AorusLed:
    """One supported card. open() probes the chip; nothing else is sent before that succeeded."""

    def __init__(self):
        self.fd: int | None = None
        self.bus = self.pci = self.name = self.fw = None
        self._shown: dict[str, bytes] = {}       # last packet per zone, to skip redundant writes

    def open(self) -> str:
        found = find_bus()
        if not found:
            raise OSError("no supported Gigabyte AORUS card found (is the i2c-dev module loaded?)")
        self.bus, self.pci, sub = found
        self.name = CARDS[sub]
        self.fd = os.open(f"/dev/i2c-{self.bus}", os.O_RDWR)
        try:
            self._write(probe_packet())
            buf = (ctypes.c_uint8 * 4)()
            self._xfer(_I2C_M_RD, buf)
            if buf[0] != 0xD6 or bytes(buf) == b"\xd6" * 4:
                raise OSError(f"unexpected probe reply {bytes(buf).hex(' ')} — not the LED controller")
        except OSError:
            self.close()
            raise
        self.fw = f"{buf[1] >> 4}.{buf[1] & 0xF}"
        return self.fw

    def close(self) -> None:
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def _xfer(self, flags: int, buf) -> None:
        if self.fd is None:
            raise OSError("not open")
        fcntl.ioctl(self.fd, _I2C_RDWR, _RdWr((_Msg * 1)(_Msg(ADDR, flags, len(buf), ctypes.addressof(buf))), 1))

    def _write(self, packet: bytes) -> None:
        if len(packet) != PACKET or packet[0] not in (0xD6, 0xE6, 0xAA):
            raise ValueError("refusing to send an unknown packet")
        self._xfer(0, (ctypes.c_uint8 * PACKET).from_buffer_copy(packet))
        time.sleep(0.01)                         # Gigabyte's software waits 10 ms after every packet

    def invalidate(self) -> None:
        """Forget what the card shows (after suspend, or when something else may have changed it)."""
        self._shown.clear()

    def set_zone(self, zone: str, colors: list[Color], mode: str = "static",
                 bright: int = 10, speed: int = 2, direction: int = 3) -> bool:
        """Returns False when the zone already shows exactly this (nothing written)."""
        packet = set_packet(zone, colors, mode, bright, speed, direction)
        if self._shown.get(zone) == packet:
            return False
        self._write(packet)
        self._shown[zone] = packet
        return True

    def set_all(self, colors: list[Color], mode: str = "static", bright: int = 10, speed: int = 2, direction: int = 3) -> None:
        for zone in ZONES:
            self.set_zone(zone, colors, mode, bright, speed, direction)

    def set_leds(self, rgb: bytes) -> None:
        """Static per-LED colours for the whole card: 18 × RGB in zone order (fan1, fan2, fan3, side, top)."""
        if len(rgb) != 3 * LED_COUNT:
            raise ValueError(f"need {LED_COUNT} RGB triplets")
        i = 0
        for zone, (_, n) in ZONES.items():
            self.set_zone(zone, [tuple(rgb[i + 3 * k:i + 3 * k + 3]) for k in range(n)])
            i += 3 * n

    def save(self) -> None:
        """Store the current lighting on the card (flash write — don't call this in a loop)."""
        self._write(save_packet())


LED_COUNT = sum(n for _, n in ZONES.values())


def main() -> int:
    ap = argparse.ArgumentParser(description="RGB control for Gigabyte AORUS RTX 30 MASTER/XTREME cards (dry run unless --send)")
    ap.add_argument("command", choices=["probe", "set", "off", "save"])
    ap.add_argument("--zone", choices=[*ZONES, "all"], default="all")
    ap.add_argument("--color", default=None, help="RRGGBB; several comma-separated values = per-LED (static) or palette (effects)")
    ap.add_argument("--mode", choices=list(MODES), default="static")
    ap.add_argument("--bright", type=int, default=10, help="0-10")
    ap.add_argument("--speed", type=int, default=2, help="1-6")
    ap.add_argument("--reverse", action="store_true", help="other direction for wave/gradient/colorshift/tricolor")
    ap.add_argument("--send", action="store_true", help="actually write to the card (default: only print the packets)")
    a = ap.parse_args()

    if a.color:
        colors = [tuple(bytes.fromhex(c.strip().lstrip("#"))) for c in a.color.split(",")]
        if any(len(c) != 3 for c in colors):
            ap.error("colours are RRGGBB")
    else:
        colors = EFFECT_COLORS.get(a.mode, [(255, 0, 0)])
    if a.command == "off":
        colors, a.mode, a.bright = [(0, 0, 0)], "static", 0
    zones = list(ZONES) if a.zone == "all" else [a.zone]
    direction = 4 if a.reverse else 3
    try:
        packets = {"probe": [probe_packet()], "save": [save_packet()]}.get(a.command) or \
            [set_packet(z, colors, a.mode, a.bright, a.speed, direction) for z in zones]
    except ValueError as e:
        ap.error(str(e))
    for p in packets:
        print(f"0x{ADDR:02x} <- {p[:31].hex(' ')} … ({len(p)} bytes)")
    if not a.send:
        print("dry run — add --send to write to the card")
        return 0
    led = AorusLed()
    try:
        fw = led.open()                          # probes; raises before anything else is written
        print(f"{led.name} on /dev/i2c-{led.bus} ({led.pci}), LED firmware {fw}")
        if a.command == "save":
            led.save()
        elif a.command != "probe":
            for z in zones:
                led.set_zone(z, colors, a.mode, a.bright, a.speed, direction)
    except OSError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    finally:
        led.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
