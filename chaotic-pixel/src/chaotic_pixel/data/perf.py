# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""CPU (aggregate + per core), RAM and GPU load from /proc and sysfs at 1 Hz."""

from __future__ import annotations

import glob

from .base import Provider


def read_cpu_times(path: str = "/proc/stat") -> dict[str, tuple[int, int]]:
    """cpu name -> (busy, total) jiffies."""
    out = {}
    try:
        with open(path) as f:
            lines = f.read().splitlines()
    except OSError:
        return out
    for line in lines:
        if not line.startswith("cpu"):
            continue
        parts = line.split()
        vals = [int(x) for x in parts[1:]]
        idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
        total = sum(vals[:8])
        out[parts[0]] = (total - idle, total)
    return out


def cpu_percent(prev: dict, cur: dict, name: str = "cpu") -> float | None:
    if name not in prev or name not in cur:
        return None
    db = cur[name][0] - prev[name][0]
    dt = cur[name][1] - prev[name][1]
    return max(0.0, min(100.0, 100.0 * db / dt)) if dt > 0 else 0.0


def ram_percent(path: str = "/proc/meminfo") -> float | None:
    info = {}
    try:
        with open(path) as f:
            text = f.read()
        for line in text.splitlines():
            k, _, v = line.partition(":")
            info[k.strip()] = int(v.split()[0])
    except (OSError, ValueError, IndexError):
        return None
    total = info.get("MemTotal")
    if not total:
        return None
    used = total - info.get("MemFree", 0) - info.get("Buffers", 0) - info.get("Cached", 0) - info.get("SReclaimable", 0)
    return max(0.0, min(100.0, 100.0 * used / total))


def gpu_percent(pattern: str = "/sys/class/drm/card*/device/gpu_busy_percent") -> float | None:
    vals = []
    for path in sorted(glob.glob(pattern)):
        try:
            with open(path) as f:
                vals.append(float(f.read().strip()))
        except (OSError, ValueError):
            continue
    return max(vals) if vals else None


class PerfProvider(Provider):
    id = "perf"
    description = "CPU (aggregate and per core), GPU busy and RAM percent, sampled at 1 Hz"
    poll_interval_s = 1.0
    snapshot_schema = {"cpu": "percent", "cpu_cores": "[percent]", "gpu": "percent|null", "ram": "percent"}

    def __init__(self, stat_path: str = "/proc/stat", meminfo_path: str = "/proc/meminfo",
                 gpu_glob: str = "/sys/class/drm/card*/device/gpu_busy_percent") -> None:
        super().__init__()
        self.stat_path, self.meminfo_path, self.gpu_glob = stat_path, meminfo_path, gpu_glob
        self._prev: dict = {}

    def poll(self) -> dict | None:
        cur = read_cpu_times(self.stat_path)
        prev, self._prev = self._prev, cur
        if not prev:
            return None
        cores = []
        i = 0
        while f"cpu{i}" in cur:
            v = cpu_percent(prev, cur, f"cpu{i}")
            cores.append(round(v or 0.0, 1))
            i += 1
        return {"cpu": round(cpu_percent(prev, cur) or 0.0, 1), "cpu_cores": cores,
                "gpu": gpu_percent(self.gpu_glob), "ram": round(ram_percent(self.meminfo_path) or 0.0, 1)}
