# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Keep a test process away from the network and from the user's real logins.

Every test package (``*/tests/__init__.py``) calls :func:`activate` before any test module is
imported.  It does two things:

* **Private home.**  Unless ``tools/hermetic/run.sh`` already did it, ``HOME`` (the XDG base
  directories are unset so they follow it), ``XDG_RUNTIME_DIR``, ``CODEX_HOME``,
  ``CLAUDE_CONFIG_DIR``, the upstream Codex override and the D-Bus session and system bus
  addresses are pointed at a fresh temp directory, and the desktop session variables
  (``DISPLAY``, ``XAUTHORITY``, ``WAYLAND_DISPLAY``, ``SESSION_MANAGER``, ``XDG_SESSION_*`` ...)
  are dropped, so nothing in the run (this process or a child) can read ``~/.codex/auth.json``,
  ``~/.claude``, the desktop keyring, a Pixel admin token, the X cookie or a live daemon's socket.
* **Network guard.**  ``socket`` is patched so that connecting or sending to anything other than
  this machine, or resolving a host name that is not ``localhost``, raises
  :class:`NetworkBlocked`.  A Unix socket path counts as leaving too unless it lies in the
  sandbox or a temp folder (never the X11/ICE socket folders); abstract names are allowed (they
  belong to the run's own network namespace).  Each attempt is printed to stderr with its stack and appended to
  ``$CHAOTIC_TEST_SANDBOX/network-violations.log``; at exit a run with any attempt ends with exit
  status 3, even when the code under test swallowed the exception.

Child processes cannot be patched from here (the production wrappers start Python with ``-S``),
so ``run.sh`` also puts the whole run in its own network namespace with only a loopback device
(there, a connection to the outside fails in the kernel with "Network is unreachable") and its
own mount namespace, where the live desktop's socket folders (``/tmp/.X11-unix``,
``/run/dbus``, ``/run/user/<uid>`` ...) are covered by empty ones.

:func:`expect_blocked` lets a test trigger the guard on purpose without failing the run.
"""
from __future__ import annotations

import atexit
import contextlib
import errno
import ipaddress
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import traceback
import unittest
from pathlib import Path

EXIT_STATUS = 3
LOG_NAME = "network-violations.log"
LOCAL_NAMES = frozenset({"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback"})
INET_FAMILIES = frozenset({socket.AF_INET, socket.AF_INET6})
# the live desktop's socket folders: run.sh covers them with empty ones, the guard refuses them
DESKTOP_SOCKET_DIRS = ("/tmp/.X11-unix", "/tmp/.ICE-unix", "/tmp/.XIM-unix", "/tmp/.font-unix",
                       "/run/dbus", "/var/run/dbus")


class NetworkBlocked(ConnectionRefusedError):
    """A test process tried to reach a host other than this machine."""


_state = {"active": False, "violations": [], "expected": None, "sandbox": None, "owned": False}
_originals: dict[str, object] = {}


# -- private home --------------------------------------------------------------------------------

def sandbox_env(root: Path) -> dict[str, str]:
    """The variables ``run.sh`` exports, for a sandbox at ``root``."""
    home = root / "home"
    run = root / "run"
    return {
        "CHAOTIC_TEST_SANDBOX": str(root),
        "HOME": str(home),
        "XDG_RUNTIME_DIR": str(run),
        "CODEX_HOME": str(home / ".codex"),
        "CLAUDE_CONFIG_DIR": str(home / ".claude"),
        "JSAUX_AI_AGENT_CODEX_HOME": str(home / ".codex"),
        "GNUPGHOME": str(home / ".gnupg"),
        "DBUS_SESSION_BUS_ADDRESS": f"unix:path={run}/no-session-bus",
        "DBUS_SYSTEM_BUS_ADDRESS": f"unix:path={run}/no-system-bus",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
    }


# the XDG base dirs (left unset they follow HOME, so a test that moves HOME moves them too)
XDG_BASE_DIRS = ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME")
# variables that hand a process a login, the live desktop (X server and its cookie, Wayland, the
# session manager, logind's session) or a way out to the network
DROP = XDG_BASE_DIRS + (
    "SSH_AUTH_SOCK", "GH_TOKEN", "GITHUB_TOKEN", "OPENAI_API_KEY", "ANTHROPIC_API_KEY",
    "http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY",
    "DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY", "WAYLAND_SOCKET", "SESSION_MANAGER", "ICEAUTHORITY",
    "XDG_SESSION_ID", "XDG_SESSION_PATH", "XDG_SESSION_TYPE", "XDG_SESSION_CLASS", "XDG_SESSION_DESKTOP",
    "XDG_SEAT", "XDG_SEAT_PATH", "XDG_VTNR", "NOTIFY_SOCKET", "PULSE_SERVER", "PIPEWIRE_REMOTE",
    "GNOME_KEYRING_CONTROL", "KRB5CCNAME")


def make_sandbox(root: Path) -> dict[str, str]:
    values = sandbox_env(root)
    for key in ("HOME", "CODEX_HOME", "CLAUDE_CONFIG_DIR", "GNUPGHOME"):
        Path(values[key]).mkdir(parents=True, exist_ok=True, mode=0o700)
    Path(values["XDG_RUNTIME_DIR"]).mkdir(parents=True, exist_ok=True, mode=0o700)
    return values


def real_home() -> Path:
    import pwd  # noqa: PLC0415
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def _isolate_home() -> None:
    sandbox = os.environ.get("CHAOTIC_TEST_SANDBOX", "").strip()
    if sandbox and Path(sandbox).is_dir() and os.environ.get("HOME", "").startswith(sandbox):
        _state["sandbox"] = Path(sandbox)
        return
    # started without run.sh (plain ``python3 -m unittest``): make a sandbox for this process
    root = Path(tempfile.mkdtemp(prefix="cht."))
    values = make_sandbox(root)
    for key in DROP:
        os.environ.pop(key, None)
    os.environ.update(values)
    _state["sandbox"], _state["owned"] = root, True
    print("hermetic: private HOME at %s; child processes are NOT network-isolated without "
          "tools/hermetic/run.sh" % root, file=sys.stderr)


# -- network guard -------------------------------------------------------------------------------

def _local_host(host) -> bool:
    if host is None:
        return True
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    host = str(host).strip().rstrip(".").lower()
    if host in LOCAL_NAMES or host == "":
        return True
    host = host.split("%", 1)[0]   # IPv6 scope id
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return address.is_loopback or address.is_unspecified


def _numeric(host) -> bool:
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    try:
        ipaddress.ip_address(str(host).split("%", 1)[0])
        return True
    except ValueError:
        return False


def _record(what: str) -> None:
    frames = [f for f in traceback.extract_stack()[:-1] if f.filename != __file__]
    stack = "".join(traceback.format_list(frames[-40:]))
    expected = _state["expected"]
    if expected is not None:
        expected.append(what)
        raise NetworkBlocked(f"network guard: {what}")
    _state["violations"].append(what)
    message = f"\n*** NETWORK GUARD: blocked {what} (tests must not leave this machine)\n{stack}"
    print(message, file=sys.__stderr__, flush=True)
    sandbox = _state["sandbox"]
    if sandbox is not None:
        try:
            with open(Path(sandbox) / LOG_NAME, "a", encoding="utf-8") as log:
                log.write(f"pid {os.getpid()}: {what}\n")
        except OSError:
            pass
    raise NetworkBlocked(f"network guard: {what}")


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def _unix_allowed(address) -> bool:
    """A Unix socket inside the sandbox or a temp folder, or an abstract name (abstract names
    live in the network namespace, so under run.sh they are the run's own)."""
    if isinstance(address, (bytes, bytearray)):
        address = os.fsdecode(bytes(address))
    if not isinstance(address, str) or address == "" or address.startswith("\0"):
        return True
    real = os.path.realpath(os.path.abspath(address))
    for desktop in DESKTOP_SOCKET_DIRS:
        if _under(real, desktop) or _under(real, os.path.realpath(desktop)):
            return False
    roots = [tempfile.gettempdir(), "/tmp", "/dev/shm"]
    if _state["sandbox"] is not None:
        roots.append(str(_state["sandbox"]))
    return any(_under(real, os.path.realpath(root)) for root in roots)


def _check_address(sock, address, verb: str) -> None:
    family = getattr(sock, "family", None)
    if family == getattr(socket, "AF_UNIX", None):
        if not _unix_allowed(address):
            _record(f"{verb} to the Unix socket {address!r} (outside the test sandbox)")
        return
    if family not in INET_FAMILIES:
        return
    host = address[0] if isinstance(address, tuple) and address else address
    if not _local_host(host):
        _record(f"{verb} to {address!r}")


def _patch() -> None:
    cls = socket.socket
    _originals.update(connect=cls.connect, connect_ex=cls.connect_ex, sendto=cls.sendto,
                      sendmsg=cls.sendmsg, getaddrinfo=socket.getaddrinfo,
                      gethostbyname=socket.gethostbyname, gethostbyname_ex=socket.gethostbyname_ex)

    def connect(self, address):
        _check_address(self, address, "connect")
        return _originals["connect"](self, address)

    def connect_ex(self, address):
        _check_address(self, address, "connect")
        return _originals["connect_ex"](self, address)

    def sendto(self, data, *args):
        if args:
            _check_address(self, args[-1], "sendto")
        return _originals["sendto"](self, data, *args)

    def sendmsg(self, buffers, ancdata=(), flags=0, address=None, /):
        if address is not None:
            _check_address(self, address, "sendmsg")
            return _originals["sendmsg"](self, buffers, ancdata, flags, address)
        return _originals["sendmsg"](self, buffers, ancdata, flags)

    def _resolve_check(host) -> None:
        if not _local_host(host) and not _numeric(host):
            _record(f"name lookup of {host!r}")

    def getaddrinfo(host, *args, **kwargs):
        _resolve_check(host)
        return _originals["getaddrinfo"](host, *args, **kwargs)

    def gethostbyname(host):
        _resolve_check(host)
        return _originals["gethostbyname"](host)

    def gethostbyname_ex(host):
        _resolve_check(host)
        return _originals["gethostbyname_ex"](host)

    cls.connect, cls.connect_ex, cls.sendto, cls.sendmsg = connect, connect_ex, sendto, sendmsg
    socket.getaddrinfo, socket.gethostbyname, socket.gethostbyname_ex = getaddrinfo, gethostbyname, gethostbyname_ex


def _at_exit() -> None:
    violations = _state["violations"]
    if _state["owned"] and _state["sandbox"] is not None:
        shutil.rmtree(_state["sandbox"], ignore_errors=True)
    if violations:
        print(f"\n*** NETWORK GUARD: {len(violations)} blocked attempt(s) to leave this machine:",
              file=sys.__stderr__)
        for what in violations:
            print(f"    {what}", file=sys.__stderr__)
        for stream in (sys.stdout, sys.stderr, sys.__stdout__, sys.__stderr__):
            try:
                stream.flush()
            except (AttributeError, OSError, ValueError):
                pass
        os._exit(EXIT_STATUS)


@contextlib.contextmanager
def expect_blocked():
    """Collect the guard's blocks inside the block (a list) instead of failing the run."""
    saved, _state["expected"] = _state["expected"], []
    try:
        yield _state["expected"]
    finally:
        _state["expected"] = saved


def violations() -> list[str]:
    return list(_state["violations"])


def in_network_namespace() -> bool:
    return os.environ.get("CHAOTIC_TEST_NETNS", "") == "1"


def sandbox() -> Path | None:
    return _state["sandbox"]


def activate() -> None:
    """Idempotent: isolate HOME and install the network guard in this process."""
    if _state["active"]:
        return
    _isolate_home()
    _patch()
    atexit.register(_at_exit)   # registered first, so it runs after every other exit handler
    _state["active"] = True


# -- the checks every suite runs (tests/test_hermetic.py subclasses this) -------------------------

TEST_NET = ("192.0.2.1", 9)   # RFC 5737 documentation address: never routed


class GuardChecks(unittest.TestCase):
    def test_home_and_logins_are_private(self):
        root = sandbox()
        self.assertIsNotNone(root)
        self.assertNotEqual(Path.home(), real_home())
        for key in ("HOME", "XDG_RUNTIME_DIR", "CODEX_HOME", "CLAUDE_CONFIG_DIR", "JSAUX_AI_AGENT_CODEX_HOME"):
            with self.subTest(key=key):
                self.assertTrue(Path(os.environ[key]).resolve().is_relative_to(Path(root).resolve()), key)
        self.assertFalse((Path.home() / ".codex/auth.json").exists())
        self.assertFalse((Path(os.environ["CODEX_HOME"]) / "auth.json").exists())
        self.assertTrue(os.environ["DBUS_SESSION_BUS_ADDRESS"].startswith(f"unix:path={os.environ['XDG_RUNTIME_DIR']}"))
        self.assertTrue(os.environ["DBUS_SYSTEM_BUS_ADDRESS"].startswith(f"unix:path={os.environ['XDG_RUNTIME_DIR']}"))
        for key in DROP:
            if key in XDG_BASE_DIRS and key in os.environ:   # a test may set one for itself
                self.assertTrue(Path(os.environ[key]).resolve().is_relative_to(Path(root).resolve()), key)
            else:
                self.assertNotIn(key, os.environ)

    def test_guard_blocks_a_connection_to_another_host(self):
        with expect_blocked() as seen, self.assertRaises(NetworkBlocked):
            socket.create_connection(TEST_NET, timeout=2)
        self.assertEqual(len(seen), 1, seen)
        with expect_blocked() as seen, socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as sock:
            self.assertRaises(NetworkBlocked, sock.connect_ex, ("2001:db8::1", 443))
        self.assertTrue(seen)

    def test_guard_blocks_name_lookups_and_datagrams(self):
        with expect_blocked() as seen:
            self.assertRaises(NetworkBlocked, socket.getaddrinfo, "chatgpt.com", 443)
            self.assertRaises(NetworkBlocked, socket.gethostbyname, "auth.openai.com")
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                self.assertRaises(NetworkBlocked, sock.sendto, b"x", TEST_NET)
        self.assertEqual(len(seen), 3, seen)

    def test_urllib_https_to_the_codex_endpoint_is_blocked(self):
        import urllib.error  # noqa: PLC0415
        import urllib.request  # noqa: PLC0415
        request = urllib.request.Request("https://chatgpt.com/backend-api/wham/usage",
                                         headers={"Authorization": "Bearer not-a-real-token"})
        with expect_blocked() as seen, self.assertRaises((urllib.error.URLError, NetworkBlocked)):
            urllib.request.urlopen(request, timeout=3)
        self.assertTrue(seen)

    def test_live_desktop_sockets_are_blocked(self):
        """No X display, X cookie or system bus is handed to the run, and dialing the live
        desktop's sockets by absolute path is refused before any connection is made."""
        for key in ("DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY", "SESSION_MANAGER"):
            self.assertNotIn(key, os.environ)
        if not hasattr(socket, "AF_UNIX"):
            self.skipTest("no Unix sockets here")
        for path in ("/tmp/.X11-unix/X0", f"/run/user/{os.getuid()}/bus", "/run/dbus/system_bus_socket",
                     str(real_home() / ".codex/some.sock")):
            with self.subTest(path=path), expect_blocked() as seen, \
                    socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                self.assertRaises(NetworkBlocked, sock.connect, path)
                self.assertEqual(len(seen), 1, seen)

    def test_sandbox_and_abstract_unix_sockets_still_work(self):
        if not hasattr(socket, "AF_UNIX"):
            self.skipTest("no Unix sockets here")
        folder = tempfile.mkdtemp(prefix="u.", dir="/tmp" if len(tempfile.gettempdir()) > 60 else None)
        try:
            path = os.path.join(folder, "s")
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
                server.bind(path)
                server.listen(1)
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                    client.connect(path)
            name = "\0chaotic-hermetic-%d" % os.getpid()
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
                server.bind(name)
                server.listen(1)
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                    client.connect(name)
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def test_children_cannot_see_the_live_desktop_sockets(self):
        if os.environ.get("CHAOTIC_TEST_MOUNTNS", "") != "1":
            self.skipTest("not inside tools/hermetic/run.sh's mount namespace")
        import stat  # noqa: PLC0415
        for folder in ("/tmp/.X11-unix", "/tmp/.ICE-unix", "/run/dbus", f"/run/user/{os.getuid()}"):
            if not os.path.isdir(folder):
                continue
            # a covered folder is an empty tmpfs; files a test wrote there since are harmless, but no
            # live socket, X cookie or session directory may show through
            live = []
            for name in os.listdir(folder):
                with contextlib.suppress(OSError):
                    if (stat.S_ISSOCK(os.lstat(os.path.join(folder, name)).st_mode)
                            or name.startswith(("xauth", "bus", "wayland-", "pipewire-", "pulse", "systemd", "X"))):
                        live.append(name)
            with self.subTest(folder=folder):
                self.assertEqual(live, [], folder)

    def test_loopback_still_works(self):
        with socket.create_server(("127.0.0.1", 0)) as server:
            with socket.create_connection(server.getsockname(), timeout=2):
                pass
        with socket.create_server(("localhost", 0)) as server:
            with socket.create_connection(("localhost", server.getsockname()[1]), timeout=2):
                pass

    def test_a_swallowed_attempt_still_fails_the_run(self):
        """Code under test that catches the error cannot hide it: the process exits with status 3."""
        code = ("import importlib.util, socket, sys\n"
                "spec = importlib.util.spec_from_file_location('g', sys.argv[1])\n"
                "g = importlib.util.module_from_spec(spec); spec.loader.exec_module(g); g.activate()\n"
                "try:\n    socket.create_connection(('192.0.2.1', 9), timeout=2)\n"
                "except OSError:\n    pass\n"
                "print('swallowed')\n")
        environment = {k: v for k, v in os.environ.items() if k != "CHAOTIC_TEST_SANDBOX"}
        result = subprocess.run([sys.executable, "-I", "-B", "-c", code, __file__], env=environment,
                                capture_output=True, text=True, timeout=60)
        self.assertIn("swallowed", result.stdout)
        self.assertEqual(result.returncode, EXIT_STATUS, result.stderr)
        self.assertIn("NETWORK GUARD", result.stderr)
        self.assertIn("192.0.2.1", result.stderr)

    def test_child_processes_have_no_route_out(self):
        if not in_network_namespace():
            self.skipTest("not inside tools/hermetic/run.sh's network namespace")
        code = ("import errno, socket\n"
                "try:\n    socket.create_connection(('192.0.2.1', 9), timeout=3)\n"
                "except OSError as e:\n    print(e.errno)\n")
        result = subprocess.run(["/usr/bin/python3", "-I", "-S", "-B", "-c", code], capture_output=True,
                                text=True, timeout=30)
        self.assertEqual(result.stdout.strip(), str(errno.ENETUNREACH), result.stderr)
