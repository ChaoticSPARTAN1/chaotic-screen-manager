# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Logging: rotating file (1 MB x 3), stderr, and an in-memory ring for ``logs_tail``."""

from __future__ import annotations

import collections
import logging
import logging.handlers
from pathlib import Path

_RING: collections.deque = collections.deque(maxlen=2000)


class _RingHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            _RING.append((record.levelname, self.format(record)))
        except Exception:  # pragma: no cover
            pass


def setup(log_file: Path | None, level: int = logging.INFO, stderr: bool = True) -> logging.Logger:
    root = logging.getLogger("chaotic_pixel")
    root.setLevel(level)
    root.handlers.clear()
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    ring = _RingHandler()
    ring.setFormatter(fmt)
    root.addHandler(ring)
    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(log_file, maxBytes=1 << 20, backupCount=3)
        fh.setFormatter(fmt)
        root.addHandler(fh)
    if stderr:
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)
    return root


def tail(lines: int = 100, level: str | None = None) -> list[str]:
    order = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
    min_i = order.index(level.upper()) if level and level.upper() in order else 0
    out = [text for lvl, text in _RING if lvl in order and order.index(lvl) >= min_i]
    return out[-lines:]


def get(name: str) -> logging.Logger:
    return logging.getLogger(f"chaotic_pixel.{name}")
