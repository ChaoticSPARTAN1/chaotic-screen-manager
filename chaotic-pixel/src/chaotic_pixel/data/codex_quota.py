# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Codex usage for the AI Agent screen.

Three read-only inputs (Codex's ``auth.json`` is read, never written):

* the ChatGPT backend usage endpoint that the Codex CLI polls for its ``/status`` view. Its
  response (``RateLimitStatusPayload`` in openai/codex, Apache-2.0) carries ``plan_type``, a
  ``rate_limit`` block with ``primary_window`` / ``secondary_window`` snapshots
  (``used_percent``, ``limit_window_seconds``, ``reset_after_seconds``, ``reset_at``),
  ``additional_rate_limits`` (each ``limit_name`` + its own ``rate_limit``) and ``credits``;
* the files Codex keeps under ``CODEX_HOME``: ``sessions/YYYY/MM/DD/rollout-<time>-<id>.jsonl``
  (one JSON event per line; ``token_count`` events hold the running ``total_token_usage``),
  ``session_index.jsonl`` (``id`` -> ``thread_name``) and ``thread-writer-locks/<id>.lock``
  (locked while a Codex process writes that thread; seen in ``/proc/locks``, never locked here);
* optionally (``agent.codex_web_conversations``), the ChatGPT conversation list.

Model used here, chosen for this screen:

* a *limit* is one usage window: where it came from, its length, how much is used, when it resets;
  the 5 h and 7 d figures are the windows whose length is nearest those spans;
* a *thread* is one Codex conversation: ``busy`` while its writer lock is held (or, when
  ``/proc/locks`` cannot be read, while its rollout changed in the last ``BUSY_FALLBACK_S``
  seconds), otherwise counted while it saw activity in the last ``RECENT_S`` seconds;
* token figures are measured per time window from the timestamps of the ``token_count`` events
  (usage inside the window), not from file modification times.

The panel payload keeps the stock ``/v1/aiagent`` field names because the panel firmware
interface defines them.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import stat
import threading
import time
from pathlib import Path

from .. import __version__
from .base import Provider

USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
CONVERSATIONS_URL = "https://chatgpt.com/backend-api/conversations"
USER_AGENT = f"chaotic-pixel/{__version__} (+local panel daemon)"

SPANS = {"5h": 5 * 3600, "7d": 7 * 24 * 3600}
RECENT_S = 10 * 60             # a thread with activity this recent counts as an open conversation
BUSY_FALLBACK_S = 60           # no /proc/locks: a rollout written this recently means busy
PROC_LOCKS = "/proc/locks"
MAX_PROC_LOCKS = 4 << 20
QUOTA_EVERY_S = 240.0          # usage endpoint: at most one call per 4 minutes unless forced
WEB_EVERY_S = 120.0
LOCAL_EVERY_S = 30.0
MANUAL_HOLD_S = 900.0          # a pushed payload stays on screen this long
HTTP_TIMEOUT_S = 10.0
MAX_SMALL_FILE = 1 << 20       # auth.json, session_index.jsonl
MAX_ROLLOUT_SCAN = 16 << 20    # first read of a huge rollout starts this far from its end
CONVERSATION_CAP = 99
NO_VALUE = "--"

_ROLLOUT = re.compile(r"^rollout-.*-([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})$")
_UNITS = ((10 ** 12, "T"), (10 ** 9, "B"), (10 ** 6, "M"), (10 ** 3, "K"))


# ---------------------------------------------------------------- small helpers
def _read_small(path: Path, limit: int = MAX_SMALL_FILE) -> bytes | None:
    """Read a regular file of at most ``limit`` bytes; never blocks on a FIFO or device."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
            return None
        return os.read(fd, limit + 1)[:limit]
    except OSError:
        return None
    finally:
        os.close(fd)


def _as_int(v) -> int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)) and math.isfinite(v):
        return int(v)
    return None


def _epoch(v) -> float | None:
    """Epoch seconds from a number or an ISO-8601 string (naive strings are UTC)."""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v) if math.isfinite(v) else None
    if not isinstance(v, str) or not v:
        return None
    try:
        t = dt.datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=dt.timezone.utc)
    return t.timestamp()


def short_count(n: int | None) -> str:
    """Compact token count for a 4-character slot: 812, 1.2K, 251K, 7.3M, 3B."""
    if n is None:
        return NO_VALUE
    n = max(0, int(n))
    for size, unit in _UNITS:
        if n >= size:
            whole, rest = divmod(n, size)
            if whole < 10:
                tenth = rest * 10 // size
                return f"{whole}.{tenth}{unit}" if tenth else f"{whole}{unit}"
            return f"{whole}{unit}"
    return str(n)


# ---------------------------------------------------------------- usage endpoint
def _limit(source: str, snap) -> dict | None:
    if not isinstance(snap, dict):
        return None
    length = _as_int(snap.get("limit_window_seconds"))
    used = snap.get("used_percent")
    if not length or length <= 0 or isinstance(used, bool) or not isinstance(used, (int, float)):
        return None
    resets = _epoch(snap.get("reset_at"))
    return {"source": source, "length_s": length, "used_pct": float(used), "resets_at": resets}


def read_limits(data) -> list[dict]:
    """Every usage window in a usage response, main block first."""
    out: list[dict] = []
    if not isinstance(data, dict):
        return out
    blocks = [("codex", data.get("rate_limit"))]
    for extra in data.get("additional_rate_limits") or ():
        if isinstance(extra, dict):
            name = extra.get("limit_name") or extra.get("metered_feature") or "additional"
            blocks.append((str(name), extra.get("rate_limit")))
    for source, block in blocks:
        if isinstance(block, dict):
            for key in ("primary_window", "secondary_window"):
                lim = _limit(source, block.get(key))
                if lim:
                    out.append(lim)
    return out


def nearest_limit(limits: list[dict], span_s: int) -> dict | None:
    """The window closest in length to ``span_s`` (within a factor of two); main block wins ties."""
    best, best_key = None, None
    for lim in limits:
        ratio = abs(math.log(lim["length_s"] / span_s))
        if ratio > math.log(2):
            continue
        key = (lim["source"] != "codex", ratio)
        if best_key is None or key < best_key:
            best, best_key = lim, key
    return best


def remaining_pct(lim: dict | None) -> int | None:
    if not lim:
        return None
    return int(min(100.0, max(0.0, round(100.0 - lim["used_pct"]))))


# ---------------------------------------------------------------- local Codex state
def thread_titles(codex_home: Path) -> dict[str, str]:
    raw = _read_small(codex_home / "session_index.jsonl", 8 * MAX_SMALL_FILE)
    titles: dict[str, str] = {}
    for line in (raw or b"").splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict) and isinstance(rec.get("id"), str) and isinstance(rec.get("thread_name"), str):
            titles[rec["id"]] = rec["thread_name"]   # later lines rename the thread
    return titles


_LOCK_ID = re.compile(r"^([0-9a-fA-F]+):([0-9a-fA-F]+):(\d+)$")


def held_locks(proc_locks: str = PROC_LOCKS) -> set[tuple[int, int, int]] | None:
    """(major, minor, inode) of every file with a granted lock, from ``/proc/locks``; None when it
    cannot be read.  Waiters (``->`` lines) are not holders."""
    raw = _read_proc(proc_locks, MAX_PROC_LOCKS)
    if raw is None:
        return None
    held: set[tuple[int, int, int]] = set()
    for line in raw.decode(errors="replace").splitlines():
        fields = line.split()
        if len(fields) < 2 or fields[1] == "->":
            continue
        for field in fields[2:]:
            m = _LOCK_ID.match(field)
            if m:
                held.add((int(m.group(1), 16), int(m.group(2), 16), int(m.group(3))))
                break
    return held


def _read_proc(path: str, limit: int) -> bytes | None:
    """A /proc text file (st_size is 0 there, so no size check), non-blocking, capped."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        chunks, left = [], limit
        while left > 0:
            chunk = os.read(fd, min(left, 1 << 16))
            if not chunk:
                break
            chunks.append(chunk)
            left -= len(chunk)
        return b"".join(chunks)
    except OSError:
        return None
    finally:
        os.close(fd)


def writer_lock_held(path: Path, held: set | None = None, proc_locks: str = PROC_LOCKS) -> bool | None:
    """True when some process holds a lock on this Codex thread lock file, False when none does, None
    when that cannot be told (``/proc/locks`` unreadable).  The file is only stat'ed: taking even a
    shared lock on it could get in the way of the Codex process that owns it."""
    if held is None:
        held = held_locks(proc_locks)
        if held is None:
            return None
    try:
        st = os.stat(path, follow_symlinks=False)
    except OSError:
        return False
    if not stat.S_ISREG(st.st_mode):
        return False
    major, minor = os.major(st.st_dev), os.minor(st.st_dev)
    if (major, minor, st.st_ino) in held:
        return True
    # btrfs subvolumes and overlayfs report a different anonymous device in stat than in /proc/locks
    return major == 0 and any(maj == 0 and ino == st.st_ino for maj, _mn, ino in held)


def rollout_files(codex_home: Path, now: float, horizon_s: float):
    """(thread id, path, mtime) for rollouts modified within ``horizon_s``."""
    root = codex_home / "sessions"
    cutoff = now - horizon_s
    oldest_day = time.strftime("%Y%m%d", time.localtime(cutoff - 86400))
    stack = [(root, "")]
    while stack:
        d, prefix = stack.pop()
        try:
            entries = list(os.scandir(d))
        except OSError:
            continue
        for e in entries:
            if e.is_dir(follow_symlinks=False):
                tag = prefix + e.name
                # sessions/YYYY/MM/DD: skip whole days older than the horizon
                if len(tag) in (4, 6, 8) and tag.isdigit() and tag < oldest_day[:len(tag)]:
                    continue
                stack.append((Path(e.path), tag))
                continue
            if not e.name.endswith(".jsonl"):
                continue
            m = _ROLLOUT.match(e.name[:-6])
            if not m:
                continue
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode) and st.st_mtime >= cutoff:
                yield m.group(1).lower(), Path(e.path), st.st_mtime


def local_threads(codex_home: Path, now: float, proc_locks: str = PROC_LOCKS) -> list[dict]:
    titles = thread_titles(codex_home)
    seen: dict[str, dict] = {}

    def note(tid: str, when: float, busy: bool) -> None:
        cur = seen.get(tid)
        if cur is None:
            seen[tid] = cur = {"id": tid, "origin": "cli", "last_seen": when, "busy": busy}
        cur["last_seen"] = max(cur["last_seen"], when)
        cur["busy"] = cur["busy"] or busy

    rollout_at: dict[str, float] = {}
    for tid, _path, mtime in rollout_files(codex_home, now, RECENT_S):
        note(tid, mtime, False)
        rollout_at[tid] = max(rollout_at.get(tid, 0.0), mtime)
    try:
        locks = list(os.scandir(codex_home / "thread-writer-locks"))
    except OSError:
        locks = []
    held = held_locks(proc_locks) if locks else None
    for e in locks:
        if not e.name.endswith(".lock"):
            continue
        tid = e.name[:-5].lower()
        if held is None:      # no /proc/locks: a rollout that is still being written
            busy = now - rollout_at.get(tid, float("-inf")) <= BUSY_FALLBACK_S
        else:
            busy = bool(writer_lock_held(Path(e.path), held))
        try:
            mtime = e.stat(follow_symlinks=False).st_mtime
        except OSError:
            continue
        if busy or now - mtime <= RECENT_S:
            note(tid, now if busy else mtime, busy)
    out = []
    for rec in seen.values():
        rec["title"] = titles.get(rec["id"]) or f"thread {rec['id'][:8]}"
        out.append(rec)
    return out


def web_threads(data, now: float) -> list[dict]:
    out = []
    items = data.get("items") if isinstance(data, dict) else None
    for item in items or ():
        if not isinstance(item, dict) or not item.get("id"):
            continue
        when = _epoch(item.get("update_time"))
        if when is None or now - when > RECENT_S:
            continue
        out.append({"id": str(item["id"]), "origin": "web", "last_seen": min(when, now), "busy": False,
                    "title": str(item.get("title") or "web chat")})
    return out


def combine_threads(*groups: list[dict], now: float | None = None) -> list[dict]:
    """One list, newest activity first, each thread once."""
    by_id: dict[str, dict] = {}
    for group in groups:
        for rec in group:
            old = by_id.get(rec["id"])
            if old is None or rec["last_seen"] > old["last_seen"]:
                by_id[rec["id"]] = dict(rec, busy=rec.get("busy") or bool(old and old.get("busy")))
    out = sorted(by_id.values(), key=lambda r: r["last_seen"], reverse=True)
    if now is not None:
        for rec in out:
            rec["age_s"] = max(0, int(now - rec["last_seen"]))
    return out


# ---------------------------------------------------------------- token windows
def _event_total(rec) -> int | None:
    payload = rec.get("payload") if isinstance(rec, dict) else None
    info = payload.get("info") if isinstance(payload, dict) else None
    usage = info.get("total_token_usage") if isinstance(info, dict) else None
    if not isinstance(usage, dict):
        return None
    total = _as_int(usage.get("total_tokens"))
    if total is None:
        parts = [_as_int(usage.get(k)) for k in ("input_tokens", "output_tokens")]
        if all(p is None for p in parts):
            return None
        total = sum(p or 0 for p in parts)
    return max(0, total)


class TokenLedger:
    """Per rollout: (timestamp, running total) checkpoints, read incrementally as files grow."""

    def __init__(self) -> None:
        self._files: dict[str, dict] = {}

    def _update(self, path: Path, mtime: float, keep_after: float) -> list[tuple[float, int]]:
        key = str(path)
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        except OSError:
            self._files.pop(key, None)
            return []
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                return []
            ent = self._files.get(key)
            if ent is None or ent["ino"] != st.st_ino or st.st_size < ent["offset"]:
                start = max(0, st.st_size - MAX_ROLLOUT_SCAN)
                ent = {"ino": st.st_ino, "offset": start, "points": [], "skip_partial": start > 0}
                self._files[key] = ent
            with os.fdopen(os.dup(fd), "rb") as f:
                f.seek(ent["offset"])
                if ent.pop("skip_partial", False):
                    ent["offset"] += len(f.readline())
                while True:
                    line = f.readline()
                    if not line.endswith(b"\n"):
                        break          # incomplete last line: read it next time
                    ent["offset"] += len(line)
                    if b"token_count" not in line and b"total_token_usage" not in line:
                        continue
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    total = _event_total(rec)
                    if total is None:
                        continue
                    when = _epoch(rec.get("timestamp")) if isinstance(rec, dict) else None
                    ent["points"].append((when if when is not None else mtime, total))
        except OSError:
            return []
        finally:
            os.close(fd)
        pts = ent["points"]
        # keep the last checkpoint before the oldest window as that window's baseline
        first_in = next((i for i, (t, _n) in enumerate(pts) if t >= keep_after), len(pts))
        if first_in > 1:
            del pts[:first_in - 1]
        return pts

    def windows(self, codex_home: Path, now: float) -> dict[str, int | None]:
        longest = max(SPANS.values())
        sums: dict[str, int | None] = {name: None for name in SPANS}
        live, measured = set(), False
        for _tid, path, mtime in rollout_files(codex_home, now, longest):
            live.add(str(path))
            pts = self._update(path, mtime, now - longest)
            if not pts:
                continue
            measured = True
            last = pts[-1][1]
            for name, span in SPANS.items():
                start = now - span
                if pts[-1][0] < start:
                    continue
                base = 0
                for t, n in pts:
                    if t < start:
                        base = n
                    else:
                        break
                sums[name] = (sums[name] or 0) + max(0, last - base)
        for gone in set(self._files) - live:
            del self._files[gone]
        if measured:
            sums = {name: v or 0 for name, v in sums.items()}
        return sums


# ---------------------------------------------------------------- panel payload
def panel_payload(limits: list[dict], threads: list[dict], tokens: dict) -> dict:
    five = remaining_pct(nearest_limit(limits, SPANS["5h"]))
    seven = remaining_pct(nearest_limit(limits, SPANS["7d"]))
    return {"conversations": min(len(threads), CONVERSATION_CAP),
            "primaryPercent": -1 if five is None else five,
            "secondaryPercent": -1 if seven is None else seven,
            "tokensPrimary": short_count(tokens.get("5h")),
            "tokensSecondary": short_count(tokens.get("7d"))}


def codex_login(codex_home: Path) -> tuple[str, str] | None:
    raw = _read_small(codex_home / "auth.json")
    try:
        tokens = (json.loads(raw) or {}).get("tokens") if raw else None
    except (ValueError, AttributeError):
        return None
    if not isinstance(tokens, dict):
        return None
    access, account = tokens.get("access_token"), tokens.get("account_id")
    if isinstance(access, str) and access and isinstance(account, str) and account:
        return access, account
    return None


class CodexQuotaProvider(Provider):
    id = "codex_quota"
    description = ("Codex usage windows (5 h / 7 d remaining), open conversations and token use from the "
                   "usage endpoint and ~/.codex; payload in the stock /v1/aiagent shape")
    poll_interval_s = LOCAL_EVERY_S
    pushable = True
    snapshot_schema = {"payload": "{conversations, primaryPercent, secondaryPercent, tokensPrimary, tokensSecondary}",
                       "windows": "{5h, 7d}: limit|null", "limits": "[limit]", "sessions": "[thread]",
                       "tokens": "{5h, 7d}: int|null", "plan": "str|null", "credits": "dict|null",
                       "status": "{quota, web, manual}"}

    def __init__(self) -> None:
        super().__init__()
        self._mutex = threading.Lock()
        self._ledger = TokenLedger()
        self._limits: list[dict] = []
        self._held: dict[str, dict] = {}     # last good 5h / 7d window, used if a reply omits it
        self._plan = self._credits = None
        self._quota_state, self._quota_at = "not fetched", 0.0
        self._web: list[dict] = []
        self._web_state, self._web_at = "off", 0.0
        self._manual: tuple[dict, float] | None = None

    # ------------------------------------------------------------------ network
    def _headers(self, login: tuple[str, str]) -> dict:
        return {"Authorization": f"Bearer {login[0]}", "ChatGPT-Account-Id": login[1],
                "Accept": "application/json", "User-Agent": USER_AGENT}

    @staticmethod
    def _describe(exc: Exception) -> str:
        code = getattr(exc, "code", None)
        if code in (401, 403):
            return "login rejected: run `codex login`"
        return f"error: {type(exc).__name__}: {exc}"

    def _refresh_quota(self, login, now: float) -> None:
        try:
            data = self.env.http_get_json(USAGE_URL, None, self._headers(login), HTTP_TIMEOUT_S)
        except Exception as exc:  # network, HTTP or JSON: keep the last figures, report the error
            self._quota_state = self._describe(exc)
            return
        limits = read_limits(data)
        for name, span in SPANS.items():
            got = nearest_limit(limits, span)
            if got:
                self._held[name] = got
            else:
                old = self._held.get(name)
                if old and old.get("resets_at") and old["resets_at"] > now and old not in limits:
                    limits.append(dict(old, carried=True))
                else:
                    self._held.pop(name, None)
        self._limits = limits
        self._plan = data.get("plan_type") if isinstance(data, dict) else None
        credits = data.get("credits") if isinstance(data, dict) else None
        self._credits = ({k: credits[k] for k in ("has_credits", "unlimited", "balance") if k in credits}
                         if isinstance(credits, dict) else None)
        self._quota_state = "ok"

    def _refresh_web(self, login, now: float) -> None:
        try:
            data = self.env.http_get_json(CONVERSATIONS_URL, {"limit": 28, "order": "updated"},
                                          self._headers(login), HTTP_TIMEOUT_S)
        except Exception as exc:
            self._web_state = self._describe(exc)
            return
        self._web, self._web_state = web_threads(data, now), "ok"

    # ------------------------------------------------------------------ state
    def status(self, force: bool = False) -> dict:
        with self._mutex:
            now = self.env.now()
            home = Path(self.env.paths.codex_home)
            settings = (self.env.settings() or {}).get("agent") or {}
            login = codex_login(home)
            if login is None:
                self._quota_state = "not logged in: run `codex login`"
            elif force or now - self._quota_at >= QUOTA_EVERY_S:
                self._quota_at = now
                self._refresh_quota(login, now)
            if not settings.get("codex_web_conversations"):
                self._web, self._web_state = [], "off"
            elif login is not None and (force or now - self._web_at >= WEB_EVERY_S):
                self._web_at = now
                self._refresh_web(login, now)
            threads = combine_threads(local_threads(home, now),
                                      [w for w in self._web if now - w["last_seen"] <= RECENT_S], now=now)
            tokens = self._ledger.windows(home, now)
            payload = panel_payload(self._limits, threads, tokens)
            manual = None
            if self._manual and not force and now - self._manual[1] < MANUAL_HOLD_S:
                payload, manual = dict(self._manual[0]), round(MANUAL_HOLD_S - (now - self._manual[1]))
            return {"payload": payload,
                    "windows": {name: nearest_limit(self._limits, span) for name, span in SPANS.items()},
                    "limits": [dict(lim) for lim in self._limits], "sessions": threads, "tokens": tokens,
                    "plan": self._plan, "credits": self._credits,
                    "status": {"quota": self._quota_state, "web": self._web_state, "manual_hold_s": manual}}

    def poll(self) -> dict:
        return self.status()

    def push(self, data: dict) -> None:
        with self._mutex:
            self._manual = (dict(data), self.env.now() if self.env else time.time())
        value = self.value()
        value["payload"] = dict(data)
        self.publish(value)
