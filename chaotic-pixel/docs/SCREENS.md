# Adding a screen

A screen is one Python class. Drop the file in `~/.config/chaotic-pixel/screens/` (user plugin)
or `src/chaotic_pixel/screens/` (built-in, then add it to `BUILTIN_SCREENS` in `screens/registry.py`),
run `chaotic-pixel screens_reload`, and it appears in `list_screens`, the UI tile grid (with a form
generated from `params_schema`), the CLI and MCP. No core code changes.

```python
# ~/.config/chaotic-pixel/screens/uptime.py
from pathlib import Path

from chaotic_pixel.screens.base import Screen
from chaotic_pixel.gfx.canvas import Canvas
from chaotic_pixel.gfx.fonts import SMALL, TINY


class UptimeScreen(Screen):
    id = "uptime"                     # unique; used by set_screen id=uptime
    name = "Uptime"
    description = "System uptime in hours"
    params_schema = {"type": "object", "additionalProperties": False,
                     "properties": {"color": {"type": "string", "default": "#34d399"}}}
    needs = ("perf",)                 # providers kept running while this screen is shown
    badge_slot = (58, 47, 5, 5)       # a 5x5 area your layout leaves empty (agent badge goes here)

    def tick_key(self, ctx):          # cheap, called at 10 Hz; a change triggers render()
        return int(float(Path("/proc/uptime").read_text().split()[0])) // 60

    def render_still(self, ctx):      # one frame; implement render() instead for animations
        from chaotic_pixel.gfx.canvas import parse_color
        hours = int(float(Path("/proc/uptime").read_text().split()[0])) / 3600
        c = Canvas()
        c.text(TINY, 1, 1, "UPTIME", (110, 110, 125))
        c.text(SMALL, 32, 20, f"{hours:.1f}H", parse_color(ctx.params.get("color", "#34d399")), align="center")
        return c
```

Try it: `chaotic-pixel screens_reload && chaotic-pixel set_screen --id uptime`.

## What a screen gets

`ctx` (`screens/base.py: RenderContext`): `now` (epoch), `local()` (datetime in the configured time
zone), `settings`, `params`, `get("<provider>")` (latest provider value dict), `app` (timers, assets,
agents; `None` in some unit tests), `extra["damped"]` (CPU/GPU/RAM after Do Not Disturb).

## Rules

* 64x54 RGB. Draw with `Canvas` (`rect`, `line`, `pixel`, `text`, `bitmap`, `blit`) and the fonts
  `TINY` (3x5), `SMALL` (5x7, all printable ASCII; accents/™ are NFKD-folded) and `BIG` (10x14 digits).
* Animations: return `Content(frames, delays_ms)` from `render()`. Bright animations are limited to
  8 fps and every frame lasts at least 250 ms on a weak USB port (power guard, `core/hw.py`).
* Per-second elements: set `minute_animation = True` and implement `render_second(ctx, second)`;
  the base class uploads one 60-frame animation per minute instead of one upload per second.
* Keep `tick_key` cheap and stable: the same key means "nothing changed" (no render, no upload).
* `badge_slot` must stay empty in your layout; `tests/test_scheduler.py` checks every built-in.

Built-in screens: `dashboard`, `system`, `weather`, `clock`, `playtime`, `countdown`, `stopwatch`,
`custom` (Personalize), `codex_quota` (AI Agent), `agent_status`, `text`, `blank`. Their stock
module ids are in `screens/registry.py: STOCK_MODULES`.
