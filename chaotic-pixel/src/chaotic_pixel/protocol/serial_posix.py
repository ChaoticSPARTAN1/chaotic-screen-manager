# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Minimal POSIX serial port on top of ``termios`` (replaces pyserial).

Only the subset of the pyserial API that ``transport.py`` uses is provided:
``timeout``, ``read``, ``write``, ``flush``, ``reset_input_buffer``, ``close``.

Opening is exclusive: ``ioctl(TIOCEXCL)`` is mandatory (a second non-root
opener then gets ``EBUSY``); an advisory ``flock`` additionally keeps a second
Chaotic Pixel instance out. If ``TIOCEXCL`` fails the port is closed and an
error is raised -- it is the one real exclusion against the stock daemon.
"""

from __future__ import annotations

import errno
import fcntl
import os
import select
import termios
import time

TIOCEXCL = getattr(termios, "TIOCEXCL", 0x540C)
TIOCNXCL = getattr(termios, "TIOCNXCL", 0x540D)


class SerialError(OSError):
    pass


def _baud_constant(baudrate: int) -> int:
    name = f"B{int(baudrate)}"
    if not hasattr(termios, name):
        raise SerialError(errno.EINVAL, f"unsupported baud rate {baudrate}")
    return getattr(termios, name)


class PosixSerial:
    def __init__(
        self,
        port: str,
        baudrate: int = 1_000_000,
        timeout: float | None = 1.0,
        write_timeout: float | None = 1.0,
        exclusive: bool = True,
        **_ignored,
    ) -> None:
        self.port = port
        self.baudrate = int(baudrate)
        self.timeout = timeout
        self.write_timeout = write_timeout
        self.fd: int | None = None
        fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            if exclusive:
                try:
                    fcntl.ioctl(fd, TIOCEXCL)
                except OSError as exc:
                    raise SerialError(exc.errno or errno.EIO, f"TIOCEXCL failed on {port}: {exc}") from exc
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError as exc:
                    raise SerialError(errno.EBUSY, f"{port} is locked by another Chaotic Pixel instance") from exc
            self._configure(fd)
        except BaseException:
            os.close(fd)
            raise
        self.fd = fd

    def _configure(self, fd: int) -> None:
        attrs = termios.tcgetattr(fd)
        iflag, oflag, cflag, lflag, ispeed, ospeed, cc = attrs
        # raw mode (cfmakeraw equivalent)
        iflag &= ~(termios.IGNBRK | termios.BRKINT | termios.PARMRK | termios.ISTRIP
                   | termios.INLCR | termios.IGNCR | termios.ICRNL | termios.IXON
                   | termios.IXOFF | termios.IXANY)
        oflag &= ~termios.OPOST
        lflag &= ~(termios.ECHO | termios.ECHONL | termios.ICANON | termios.ISIG | termios.IEXTEN)
        cflag &= ~(termios.CSIZE | termios.PARENB | termios.CSTOPB)
        cflag &= ~getattr(termios, "CRTSCTS", 0)
        cflag |= termios.CS8 | termios.CLOCAL | termios.CREAD
        speed = _baud_constant(self.baudrate)
        cc = list(cc)
        cc[termios.VMIN] = 0
        cc[termios.VTIME] = 0
        termios.tcsetattr(fd, termios.TCSANOW, [iflag, oflag, cflag, lflag, speed, speed, cc])

    # -- pyserial-compatible surface -------------------------------------------------
    def _require(self) -> int:
        if self.fd is None:
            raise SerialError(errno.EBADF, "serial port is closed")
        return self.fd

    def read(self, size: int = 1) -> bytes:
        fd = self._require()
        timeout = self.timeout
        if timeout is None:
            ready, _, _ = select.select([fd], [], [])
        else:
            ready, _, _ = select.select([fd], [], [], max(0.0, float(timeout)))
        if not ready:
            return b""
        try:
            data = os.read(fd, size)
        except BlockingIOError:
            return b""
        except OSError as exc:
            if exc.errno == errno.EIO:  # device unplugged / pty peer closed
                raise SerialError(errno.EIO, "serial device went away") from exc
            raise
        if not data:
            raise SerialError(errno.EIO, "serial device went away")
        return data

    def write(self, data: bytes) -> int:
        fd = self._require()
        view = memoryview(bytes(data))
        deadline = None if self.write_timeout is None else time.monotonic() + float(self.write_timeout)
        written = 0
        while written < len(view):
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                raise SerialError(errno.ETIMEDOUT, "write timeout")
            _, ready, _ = select.select([], [fd], [], remaining)
            if not ready:
                continue
            try:
                written += os.write(fd, view[written:])
            except BlockingIOError:
                continue
        return written

    def flush(self) -> None:
        fd = self._require()
        try:
            termios.tcdrain(fd)
        except termios.error:
            pass

    def reset_input_buffer(self) -> None:
        fd = self._require()
        try:
            termios.tcflush(fd, termios.TCIFLUSH)
        except termios.error:
            pass

    def close(self) -> None:
        fd, self.fd = self.fd, None
        if fd is not None:
            try:
                fcntl.ioctl(fd, TIOCNXCL)
            except OSError:
                pass
            os.close(fd)

    def __del__(self):  # pragma: no cover - best effort
        try:
            self.close()
        except Exception:
            pass
