# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Find the panel by reading sysfs only. Never opens a device node."""

from __future__ import annotations

import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from .dy_frame import is_known_usb_ids

BUS_PORT_RE = re.compile(r"^\d+-\d+(\.\d+)*$")
STRONG_BUS_PORTS = frozenset({"7-1", "5-1", "1-2"})


@dataclass(frozen=True)
class SerialDevice:
    device: str
    name: str
    vid: int | None
    pid: int | None
    bus_port: str | None
    by_id: str | None
    description: str = ""

    @property
    def allowlisted(self) -> bool:
        return self.vid is not None and self.pid is not None and is_known_usb_ids(self.vid, self.pid)

    def as_dict(self) -> dict:
        d = asdict(self)
        d["vid"] = None if self.vid is None else f"{self.vid:04x}"
        d["pid"] = None if self.pid is None else f"{self.pid:04x}"
        d["usb_id"] = None if self.vid is None or self.pid is None else f"{self.vid:04x}:{self.pid:04x}"
        d["allowlisted"] = self.allowlisted
        return d


def _read_hex(path: Path) -> int | None:
    try:
        return int(path.read_text().strip(), 16)
    except (OSError, ValueError):
        return None


def _usb_parent(sys_device: Path) -> Path | None:
    """Walk up from the tty's device dir to the USB device that has idVendor."""
    cur = sys_device
    for _ in range(8):
        if (cur / "idVendor").exists() and (cur / "idProduct").exists():
            return cur
        if cur.parent == cur:
            break
        cur = cur.parent
    return None


def _by_id_links(dev_root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    by_id = dev_root / "serial" / "by-id"
    try:
        for link in by_id.iterdir():
            try:
                target = os.path.realpath(link)
            except OSError:
                continue
            out[os.path.basename(target)] = str(link)
    except OSError:
        pass
    return out


def enumerate_serial(sys_root: str | Path = "/sys", dev_root: str | Path = "/dev") -> list[SerialDevice]:
    sys_root, dev_root = Path(sys_root), Path(dev_root)
    tty_class = sys_root / "class" / "tty"
    links = _by_id_links(dev_root)
    found: list[SerialDevice] = []
    try:
        names = sorted(p.name for p in tty_class.iterdir() if re.match(r"^tty(USB|ACM)\d+$", p.name))
    except OSError:
        return []
    for name in names:
        try:
            sys_device = (tty_class / name / "device").resolve()
        except OSError:
            continue
        usb = _usb_parent(sys_device)
        vid = pid = None
        bus_port = None
        desc = ""
        if usb is not None:
            vid = _read_hex(usb / "idVendor")
            pid = _read_hex(usb / "idProduct")
            if BUS_PORT_RE.match(usb.name):
                bus_port = usb.name
            try:
                desc = (usb / "product").read_text().strip()
            except OSError:
                desc = ""
        found.append(SerialDevice(str(dev_root / name), name, vid, pid, bus_port, links.get(name), desc))
    return found


def list_allowlisted(sys_root: str | Path = "/sys", dev_root: str | Path = "/dev") -> list[SerialDevice]:
    return [d for d in enumerate_serial(sys_root, dev_root) if d.allowlisted]


def supply_mode_for(bus_port: str | None, forced: str = "auto") -> str:
    if forced in ("weak", "strong"):
        return forced
    return "strong" if bus_port in STRONG_BUS_PORTS else "weak"
