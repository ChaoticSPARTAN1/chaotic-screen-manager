# Security

## Reporting a problem

Please open a **private security advisory** on the GitHub repository (Security → *Report a
vulnerability*), not a public issue.

## What runs on your machine

| Piece | Runs as | Listens on | Notes |
|---|---|---|---|
| `chaotic-eink-daemon` | your user (systemd user unit) | `127.0.0.1:39162` only | Talks to the E-Ink panel over Bluetooth LE |
| `chaotic-pixel` | your user (systemd user unit) | `127.0.0.1:39152` only | Talks to the PIXEL panel over USB serial; serves the local web UI |
| MCP servers (`chaotic-eink-mcp`, `chaotic-pixel mcp`) | started by Claude Code / Codex | stdio only, no network port | |
| `chaotic-launcher` | your user, when opened | nothing | Reads both daemons' status on localhost |

No component needs root, sudo or udev changes. Everything is installed under your home folder.

**Local HTTP protection.** Both daemons accept requests only from programs on the same machine
and from their own pages (the Pixel web UI and the E-Ink photo album manager), never from other
web pages:
- The `Host` header must be a loopback name. This blocks DNS rebinding.
- A browser `Origin` header is accepted only when it is the daemon itself; every other origin is
  refused, WebSocket upgrades included.
- `Sec-Fetch-Site: cross-site` or `same-site` is refused, so another site cannot open a daemon
  page in a tab or frame, or load its images. The pages also send `X-Frame-Options: DENY` and a
  strict Content-Security-Policy.
- POST bodies must be `application/json`, so a page cannot send a no-preflight "simple" request.
  Photo uploads instead carry a custom `X-Chaotic-Upload` header, which needs a CORS preflight
  that is never granted. No CORS headers are sent.

These checks stop web pages, not other programs running as your user. Anything you run can talk
to the daemons, the same as it could read your files.

## Photos

- Albums live in `~/Pictures/Chaotic Albums`. Your original files are copied there and never
  changed; Chaotic writes only its own `album.json` and small thumbnails next to them.
- Photos are never uploaded anywhere by Chaotic. Uninstalling, `--purge` included, leaves the
  albums folder alone.
- The album manager's folder browser shows Pictures, Downloads, Desktop and mounted drives
  (`/run/media`). Like the rest of the daemon API, that listing is available to any program
  running as your user.
- **Agents:** the `eink_album_*` preview tools return images to the agent that asked, which sends
  them to its provider (Anthropic or OpenAI). Don't ask an agent to look at photos you want to
  keep off the internet.
- The repository ignores photo files and album data, and the public export refuses them.

## What it reads and writes outside its own folders

- **Agent configs**, only through `register` / `hooks install`, each previewed with `--dry-run` first:
  `~/.claude.json`, `~/.claude/settings.json`, `~/.codex/config.toml`, `~/.codex/hooks.json`.
  Only Chaotic's own entries are added or removed. A backup is written first, and file modes are kept.
- **Agent permissions.** The default (`prompt_destructive`) lets agents use the read and display
  tools freely, but they must ask you before installing, changing configs, handing over panel
  ownership, or anything that runs a program. `--permissions full` removes those prompts. Only
  choose it if you trust everything your agents read: web pages, files and repositories can
  contain prompt-injection text.
- **Steam:** `shortcuts.vdf` and grid art, only through `steam-shortcut install` / `uninstall`.
  Steam is stopped and restarted for this, and the step is refused while a game is running.
- **Codex login** (`~/.codex/auth.json`) is read, never written, to show Codex usage. The token is
  sent only to OpenAI over verified HTTPS. Listing ChatGPT conversation titles is **off** by
  default (`agent.codex_web_conversations`).
- **Plugins:** Python files you put in `~/.config/chaotic-pixel/screens/` or `providers/` run inside
  the Pixel daemon. Only add code you trust. Nothing in Chaotic writes to those folders.

## Network use

Everything Chaotic (and the JSAUX E-Ink code it runs) connects to:

| Host | When | What is sent |
|---|---|---|
| Open-Meteo | weather screens | the forecast location |
| ipwho.is / wttr.in | weather location set to "auto" | your public IP address (choose a city by hand to turn this off); wttr.in is also a weather fallback |
| chatgpt.com | Codex usage on the agent badges, when you are logged in to Codex | your Codex login token, over verified HTTPS, to read your own usage. Conversation titles are **off** by default (`agent.codex_web_conversations`). |
| auth.openai.com | E-Ink only, when chatgpt.com rejects the Codex login (an expired token) | your Codex refresh token, over verified HTTPS; the JSAUX E-Ink code then writes the renewed login back to `~/.codex/auth.json` |
| Steam CDN (`cdn.akamai.steamstatic.com`) | E-Ink "now playing" art | the game's public Steam app id |
| files.pythonhosted.org / pypi.org | only after a SteamOS Python change the shipped wheels don't support | package names and versions |
| python.org | the same situation, to check whether a Python version is final | nothing personal |
| github.com (python-build-standalone) | install, and the Python-change fallback above | nothing personal; the CPython build is pinned by SHA-256 |

- **Python packages.** The E-Ink part ships pinned wheels. If a SteamOS update moves to a Python
  version those wheels don't support, it downloads a matching wheel from PyPI over HTTPS. The
  pinned version is preferred; otherwise the newest compatible one is used. Only
  `files.pythonhosted.org` downloads are accepted, and each must match the SHA-256 PyPI publishes
  for it (a release without one is refused). That is the same trust as `pip install`.
- **Tests.** The test suites never use your logins or the network: `tools/hermetic/run.sh` gives
  each run a private HOME (no `~/.codex`, `~/.claude`, desktop keyring, admin token or live
  daemon is reachable), no desktop session (no X display or cookie, Wayland, session or system
  bus), its own network namespace and a mount namespace that covers the desktop's socket folders,
  and an in-process guard fails the run on any attempt to reach another host or a Unix socket
  outside the test sandbox.
- JSAUX code is never downloaded by Chaotic. You provide the official zip, and every file in it is
  checked against `chaotic-eink/upstream/UPSTREAM.json`.

## What is not in this repository

There are no API keys, tokens or personal data. The public tree is produced by
`tools/export_public.py`, which refuses to export if it finds secrets or listed personal
identifiers (also when split across string literals), and holds back any new or changed image
until a person has looked at it.
