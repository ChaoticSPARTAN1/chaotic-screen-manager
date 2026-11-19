# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Sleep / shutdown blanking via logind (``gdbus monitor``) with a delay inhibitor.

On PrepareForSleep(true) / PrepareForShutdown(true): blank the panel, then release the
inhibitor so the system may proceed. On PrepareForSleep(false): restore and take a new
inhibitor. Saved settings are never changed by blanking.
"""

from __future__ import annotations

import re
import subprocess
import threading

from . import log

LOG = log.get("power")
_SIG = re.compile(r"\.(PrepareForSleep|PrepareForShutdown)\s*\((true|false)", re.I)


def parse_line(line: str) -> tuple[str, bool] | None:
    m = _SIG.search(line)
    if not m:
        return None
    return m.group(1), m.group(2).lower() == "true"


class PowerMonitor:
    def __init__(self, runner, on_sleep, on_shutdown) -> None:
        self.runner = runner
        self.on_sleep = on_sleep
        self.on_shutdown = on_shutdown
        self._monitor: subprocess.Popen | None = None
        self._inhibitor: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None
        self.available = False

    def handle(self, line: str) -> None:
        ev = parse_line(line)
        if ev is None:
            return
        name, starting = ev
        if name == "PrepareForSleep":
            if starting:
                self.on_sleep(True)
                self.release_inhibitor()
            else:
                self.on_sleep(False)
                self.take_inhibitor()
        elif starting:
            self.on_shutdown()
            self.release_inhibitor()

    def take_inhibitor(self) -> None:
        if self._inhibitor and self._inhibitor.poll() is None:
            return
        tool = self.runner.which("systemd-inhibit")
        if not tool:
            return
        try:
            self._inhibitor = subprocess.Popen(
                [tool, "--what=sleep:shutdown", "--mode=delay", "--who=chaotic-pixel",
                 "--why=blank the LED panel first", "sleep", "infinity"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as exc:
            LOG.warning("inhibitor failed: %s", exc)

    def release_inhibitor(self) -> None:
        p, self._inhibitor = self._inhibitor, None
        if p and p.poll() is None:
            p.terminate()
            try:
                p.wait(2)
            except subprocess.TimeoutExpired:
                p.kill()

    def start(self) -> bool:
        tool = self.runner.which("gdbus")
        if not tool:
            LOG.info("gdbus missing: sleep blanking degrades to blank-on-stop only")
            return False
        try:
            self._monitor = self.runner.popen_lines([tool, "monitor", "--system", "--dest", "org.freedesktop.login1",
                                                     "--object-path", "/org/freedesktop/login1"])
        except OSError as exc:
            LOG.warning("gdbus monitor failed: %s", exc)
            return False
        self.take_inhibitor()
        self.available = True
        self._thread = threading.Thread(target=self._read, name="power-monitor", daemon=True)
        self._thread.start()
        return True

    def _read(self) -> None:
        assert self._monitor and self._monitor.stdout
        for line in self._monitor.stdout:
            try:
                self.handle(line)
            except Exception:
                LOG.exception("power event handling failed")

    def stop(self) -> None:
        self.release_inhibitor()
        if self._monitor and self._monitor.poll() is None:
            self._monitor.terminate()
