# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""The only place (with core/power.py and the CLI-side integrations) that starts processes.

``Runner.run`` is for light, short commands (systemctl, gdbus, kscreen-doctor).
``Runner.run_isolated`` is for anything heavy (ffmpeg, rsvg-convert, codex): it
runs in its own transient ``systemd-run --user`` unit with its own memory limit so
an OOM there can never take the display daemon (MemoryMax=256M) down with it.
Fallback when systemd-run is unusable: a direct child with RLIMIT_AS.

Tests inject a :class:`FakeRunner`.
"""

from __future__ import annotations

import os
import resource
import shutil
import subprocess
from dataclasses import dataclass, field


@dataclass
class Result:
    returncode: int
    stdout: bytes = b""
    stderr: bytes = b""
    isolated: str = "none"   # "systemd-run" | "rlimit" | "none"
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out

    @property
    def text(self) -> str:
        return self.stdout.decode(errors="replace")

    @property
    def err(self) -> str:
        return self.stderr.decode(errors="replace")


def _mem_bytes(spec: str) -> int:
    spec = spec.strip().upper()
    mult = {"K": 1 << 10, "M": 1 << 20, "G": 1 << 30}.get(spec[-1:], 1)
    return int(float(spec.rstrip("KMG")) * mult)


class Runner:
    def __init__(self, allow_systemd_run: bool = True) -> None:
        self.allow_systemd_run = allow_systemd_run

    @staticmethod
    def which(name: str) -> str | None:
        return shutil.which(name)

    def run(self, argv: list[str], timeout: float = 10.0, input: bytes | None = None,
            env: dict | None = None) -> Result:
        try:
            p = subprocess.run(argv, input=input, capture_output=True, timeout=timeout, env=env,
                               stdin=None if input is not None else subprocess.DEVNULL)
            return Result(p.returncode, p.stdout, p.stderr)
        except FileNotFoundError as exc:
            return Result(127, b"", str(exc).encode())
        except subprocess.TimeoutExpired as exc:
            return Result(124, exc.stdout or b"", exc.stderr or b"", timed_out=True)

    def run_isolated(self, argv: list[str], mem_max: str = "768M", timeout: float = 60.0,
                     input: bytes | None = None, nice: int = 10) -> Result:
        sr = self.which("systemd-run") if self.allow_systemd_run else None
        if sr and os.environ.get("XDG_RUNTIME_DIR"):
            cmd = [sr, "--user", "--quiet", "--collect", "--pipe", "--wait",
                   "-p", f"MemoryMax={mem_max}", "-p", "MemorySwapMax=0",
                   "-p", f"RuntimeMaxSec={int(timeout)}", "-p", f"Nice={nice}", "--", *argv]
            r = self.run(cmd, timeout=timeout + 5, input=input)
            r.isolated = "systemd-run"
            # only when systemd-run itself cannot reach the user manager do we fall back
            if r.ok or b"Failed to connect to bus" not in r.stderr:
                return r
        # RLIMIT_AS counts address space, not RSS: ffmpeg needs ~1 GiB of mappings even for a
        # 64x54 frame (measured: 768 MiB fails, 1 GiB works), so the fallback cap is 1 GiB.
        limit = _mem_bytes("1G")

        def preexec():  # pragma: no cover - runs in the child
            resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
            os.nice(nice)

        try:
            p = subprocess.run(argv, input=input, capture_output=True, timeout=timeout, preexec_fn=preexec,
                               stdin=None if input is not None else subprocess.DEVNULL)
            return Result(p.returncode, p.stdout, p.stderr, isolated="rlimit")
        except FileNotFoundError as exc:
            return Result(127, b"", str(exc).encode(), isolated="rlimit")
        except subprocess.TimeoutExpired as exc:
            return Result(124, exc.stdout or b"", exc.stderr or b"", isolated="rlimit", timed_out=True)

    def start_detached(self, argv: list[str], unit: str | None = None) -> Result:
        """Start a long-lived helper outside our cgroup (UI shell, codex login)."""
        sr = self.which("systemd-run")
        if sr:
            cmd = [sr, "--user", "--collect", "--quiet"] + ([f"--unit={unit}"] if unit else []) + ["--", *argv]
            r = self.run(cmd, timeout=10)
            if r.ok:
                return r
        try:
            subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
            return Result(0)
        except OSError as exc:
            return Result(127, b"", str(exc).encode())

    def popen_lines(self, argv: list[str]):
        """A long-running child whose stdout is read line by line (gdbus monitor)."""
        return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                text=True, bufsize=1)


@dataclass
class FakeRunner:
    """Records commands; answers from ``script`` (argv prefix tuple -> Result or callable)."""

    script: dict = field(default_factory=dict)
    calls: list = field(default_factory=list)
    tools: dict = field(default_factory=dict)   # which() answers

    def which(self, name):
        return self.tools.get(name)

    def _answer(self, argv, input=None):
        self.calls.append(list(argv))
        best = None
        for prefix, ans in self.script.items():
            if tuple(argv[: len(prefix)]) == tuple(prefix) and (best is None or len(prefix) > len(best[0])):
                best = (prefix, ans)
        if best is None:
            return Result(0)
        ans = best[1]
        return ans(argv, input) if callable(ans) else ans

    def run(self, argv, timeout=10.0, input=None, env=None):
        return self._answer(argv, input)

    def run_isolated(self, argv, mem_max="768M", timeout=60.0, input=None, nice=10):
        r = self._answer(argv, input)
        r.isolated = "fake"
        return r

    def start_detached(self, argv, unit=None):
        return self._answer(argv)

    def popen_lines(self, argv):  # pragma: no cover
        raise RuntimeError("FakeRunner.popen_lines not scripted")
