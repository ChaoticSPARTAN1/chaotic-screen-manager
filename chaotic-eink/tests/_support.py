# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Shared test helpers.  Every test is hardware-free and writes only under temp dirs."""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

REPO = Path(os.environ.get("CHAOTIC_EINK_REPO_DIR") or Path(__file__).resolve().parents[1])
TEST_PREFIX = Path(os.environ.get("CHAOTIC_EINK_TEST_PREFIX") or (Path(tempfile.gettempdir()) / f"chaotic-eink-test-{os.getuid()}"))
BASE = TEST_PREFIX / "base"          # scratch install made by run_tests.sh
SITE = os.environ.get("CHAOTIC_EINK_TEST_SITE", "")
PYTHON = "/usr/bin/python3"


def needs_site(test):
    return unittest.skipUnless(SITE and Path(SITE).is_dir(), "run through ./run_tests.sh (needs the runtime site)")(test)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextlib.contextmanager
def env(**values):
    saved = {k: os.environ.get(k) for k in values}
    try:
        for key, value in values.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = str(value)
        yield
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


class ScratchHome:
    """A temp CHAOTIC_EINK_HOME pointing app/wheelhouse/pure at the shared scratch install."""

    def __init__(self, *, copy_install: bool = False):
        self.root = Path(tempfile.mkdtemp(prefix="chaotic-home-", dir=TEST_PREFIX if TEST_PREFIX.exists() else None))
        if copy_install:
            shutil.copytree(BASE, self.root, dirs_exist_ok=True, symlinks=True,
                            ignore=shutil.ignore_patterns("runtime", "state", "config"))
        else:
            share = self.root / "share"
            share.mkdir(parents=True)
            for name in ("app", "wheelhouse", "pure", "wheels.lock.json", "python-runtime.lock"):
                os.symlink(BASE / "share" / name, share / name)
        (self.root / "config").mkdir(exist_ok=True)
        (self.root / "state").mkdir(exist_ok=True)
        # upstream's agent_codex reads the Codex login from here: an empty dir, never ~/.codex
        self._env = env(CHAOTIC_EINK_HOME=str(self.root), CHAOTIC_EINK_UPSTREAM_DIR=str(REPO / "upstream"),
                        CHAOTIC_EINK_FONTS_DIR=str(REPO / "vendor/fonts"),
                        JSAUX_AI_AGENT_CODEX_HOME=str(self.root / "no-codex-login"))

    def __enter__(self):
        self._env.__enter__()
        return self

    def __exit__(self, *exc):
        self._env.__exit__(*exc)
        shutil.rmtree(self.root, ignore_errors=True)

    def path(self, *parts) -> Path:
        return self.root.joinpath(*parts)


def write_exe(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)
    return path


class DaemonHarness:
    """A real dry-run daemon (subprocess) on a free port in its own scratch prefix,
    started through the installed wrapper exactly as the unit/wrapper would."""

    def __init__(self, home: Path, *, transfer_sec: float = 0.0, extra_env: dict | None = None):
        self.home = Path(home)
        self.port = free_port()
        self.transfer_sec = transfer_sec
        self.extra_env = extra_env or {}
        self.proc = None
        self.log = self.home / "daemon.log"

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def environment(self) -> dict:
        environment = {k: v for k, v in os.environ.items() if not k.startswith("CHAOTIC_EINK_")}
        environment.pop("PYTHONPATH", None)
        environment.update(CHAOTIC_EINK_HOME=str(self.home), CHAOTIC_EINK_DRY_RUN="1",
                           CHAOTIC_EINK_PORT=str(self.port), CHAOTIC_EINK_FAKE_NETWORK="1",
                           CHAOTIC_EINK_NO_GAME_WATCH="1", CHAOTIC_EINK_OFFLINE="1",
                           CHAOTIC_EINK_DRY_RUN_SEND_SEC=str(self.transfer_sec), CHAOTIC_EINK_TEST="1",
                           CHAOTIC_EINK_SKIP_BLUETOOTH_CHECK="1",
                           JSAUX_AI_AGENT_CODEX_HOME=str(self.home / "no-codex-login"))
        environment.update(self.extra_env)
        return environment

    def start(self, timeout: float = 60.0) -> "DaemonHarness":
        with open(self.log, "ab") as handle:   # the child keeps its own copy of the fd
            self.proc = subprocess.Popen([str(self.home / "bin/chaotic-eink-daemon")], env=self.environment(),
                                         stdout=handle, stderr=subprocess.STDOUT, cwd="/", start_new_session=True)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"daemon exited rc={self.proc.returncode}:\n{self.log.read_text()[-3000:]}")
            try:
                health = self.health()
                if health.get("ready") and health.get("connected"):
                    return self
            except OSError:
                pass
            time.sleep(0.2)
        raise RuntimeError(f"daemon did not become ready:\n{self.log.read_text()[-3000:]}")

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)

    def health(self) -> dict:
        with urllib.request.urlopen(self.url + "/v1/chaotic/health", timeout=3) as response:
            return json.loads(response.read())

    def rpc(self, method: str, *args, timeout: float = 120, **kwargs):
        body = json.dumps({"args": list(args), "kwargs": kwargs}).encode()
        request = urllib.request.Request(self.url + f"/v1/rpc/{method}", data=body,
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                reply = json.loads(response.read())
        except urllib.error.HTTPError as error:
            reply = json.loads(error.read())
        if not reply.get("ok"):
            raise AssertionError(f"{method} failed: {reply.get('error')}")
        return reply["result"]

    def cli(self, *argv, input_text: str | None = None, timeout: float = 120, extra_env: dict | None = None):
        environment = self.environment()
        environment.pop("CHAOTIC_EINK_DRY_RUN", None)
        environment.update(extra_env or {})
        return subprocess.run([str(self.home / "bin/chaotic-eink"), *argv], env=environment, capture_output=True,
                              text=True, timeout=timeout, input=input_text, cwd="/")


def install_scratch(prefix: Path, *, units: bool = False) -> Path:
    argv = [PYTHON, "-B", "-S", "-P", "-m", "chaotic_eink.install", "--repo", str(REPO), "--prefix", str(prefix)]
    if not units:
        argv.append("--no-units")
    subprocess.run(argv, check=True, capture_output=True, env={**os.environ, "PYTHONPATH": str(REPO)}, cwd="/")
    runtime = BASE / "share/runtime"
    if runtime.is_dir() and not (prefix / "share/runtime").exists():
        shutil.copytree(runtime, prefix / "share/runtime", symlinks=True)
        # the copied pointer must point inside the new prefix
        for pointer in (prefix / "share/runtime").glob("current-*"):
            target = Path(pointer.read_text().strip())
            pointer.write_text(str(prefix / "share/runtime" / target.name) + "\n")
    return prefix


def daemon_prefix(name: str) -> Path:
    prefix = Path(tempfile.mkdtemp(prefix=f"{name}-", dir=TEST_PREFIX if TEST_PREFIX.exists() else None))
    return install_scratch(prefix)
