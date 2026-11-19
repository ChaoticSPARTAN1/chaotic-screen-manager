# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Provider registry: built-ins plus user providers from ``~/.config/chaotic-pixel/providers``."""

from __future__ import annotations

import importlib.util
import threading
import time
from pathlib import Path

from ..core import log
from .base import Provider, ProviderEnv, _Slot

LOG = log.get("providers")
IDLE_STOP_S = 30.0


def load_plugin_classes(directory: Path, base: type, module_prefix: str) -> tuple[list[type], list[str]]:
    """Import every ``*.py`` in ``directory`` and return subclasses of ``base`` defined there."""
    classes: list[type] = []
    errors: list[str] = []
    if not directory.is_dir():
        return classes, errors
    for path in sorted(directory.glob("*.py")):
        name = f"{module_prefix}_{path.stem}"
        try:
            spec = importlib.util.spec_from_file_location(name, path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)  # type: ignore[union-attr]
        except Exception as exc:
            errors.append(f"{path.name}: {type(exc).__name__}: {exc}")
            continue
        for obj in vars(mod).values():
            if isinstance(obj, type) and issubclass(obj, base) and obj is not base and obj.__module__ == name:
                classes.append(obj)
    return classes, errors


class ProviderRegistry:
    def __init__(self, env: ProviderEnv, builtins: list[type], user_dir: Path | None = None) -> None:
        self.env = env
        self.builtins = builtins
        self.user_dir = user_dir
        self.slots: dict[str, _Slot] = {}
        self.load_errors: list[str] = []
        self.lock = threading.RLock()
        self.reload()

    def reload(self) -> list[str]:
        classes = list(self.builtins)
        errors: list[str] = []
        if self.user_dir:
            user, errors = load_plugin_classes(self.user_dir, Provider, "cp_user_provider")
            classes += user
        with self.lock:
            old = self.slots
            new: dict[str, _Slot] = {}
            for cls in classes:
                if not getattr(cls, "id", ""):
                    errors.append(f"{cls.__name__}: missing id")
                    continue
                if cls.id in old and type(old[cls.id].provider) is cls:
                    new[cls.id] = old[cls.id]
                    continue
                if cls.id in old:
                    self._stop_slot(old[cls.id])
                try:
                    new[cls.id] = _Slot(cls())
                except Exception as exc:
                    errors.append(f"{cls.__name__}: {exc}")
            for pid, slot in old.items():
                if pid not in new:
                    self._stop_slot(slot)
            self.slots = new
            self.load_errors = errors
        for slot in self.slots.values():
            if slot.consumers:
                self._start_slot(slot)
        return errors

    # ---- consumers ---------------------------------------------------------------------
    def acquire(self, consumer: str, ids) -> None:
        with self.lock:
            for pid in ids:
                slot = self.slots.get(pid)
                if slot is None:
                    continue
                slot.consumers.add(consumer)
                slot.idle_since = None
                self._start_slot(slot)

    def release(self, consumer: str, ids=None) -> None:
        with self.lock:
            for pid, slot in self.slots.items():
                if ids is not None and pid not in ids:
                    continue
                if consumer in slot.consumers:
                    slot.consumers.discard(consumer)
                    if not slot.consumers:
                        slot.idle_since = time.monotonic()

    def reap_idle(self) -> None:
        with self.lock:
            now = time.monotonic()
            for slot in self.slots.values():
                if slot.running and not slot.consumers and slot.idle_since and now - slot.idle_since > IDLE_STOP_S:
                    self._stop_slot(slot)

    # ---- lifecycle -----------------------------------------------------------------------
    def _start_slot(self, slot: _Slot) -> None:
        if slot.running:
            return
        p = slot.provider
        try:
            p.start(self.env)
        except Exception as exc:
            p.fail(f"start failed: {exc}")
            return
        slot.running = True
        slot.stop_evt = threading.Event()
        if p.poll_interval_s > 0:
            slot.thread = threading.Thread(target=self._loop, args=(slot,), name=f"provider-{p.id}", daemon=True)
            slot.thread.start()

    def _loop(self, slot: _Slot) -> None:
        p = slot.provider
        while not slot.stop_evt.is_set():
            p.refresh()
            slot.wake.wait(p.poll_interval_s)
            slot.wake.clear()

    def _stop_slot(self, slot: _Slot) -> None:
        if not slot.running:
            return
        slot.stop_evt.set()
        slot.wake.set()
        try:
            slot.provider.stop()
        except Exception:
            pass
        slot.running = False

    def stop_all(self) -> None:
        with self.lock:
            for slot in self.slots.values():
                self._stop_slot(slot)

    # ---- access ------------------------------------------------------------------------------
    def get(self, pid: str) -> Provider | None:
        slot = self.slots.get(pid)
        return slot.provider if slot else None

    def value(self, pid: str) -> dict:
        p = self.get(pid)
        return p.value() if p else {}

    def refresh(self, pid: str) -> None:
        slot = self.slots.get(pid)
        if slot is None:
            raise KeyError(pid)
        if not slot.running:
            self._start_slot(slot)
        slot.provider.refresh()

    def describe(self) -> list[dict]:
        out = []
        for pid, slot in sorted(self.slots.items()):
            p = slot.provider
            snap = p.snapshot()
            out.append({"id": pid, "description": p.description, "poll_interval_s": p.poll_interval_s,
                        "running": slot.running, "consumers": sorted(slot.consumers),
                        "snapshot_schema": p.snapshot_schema, "pushable": p.pushable,
                        "last_error": snap["error"], "age_s": snap["age_s"]})
        return out
