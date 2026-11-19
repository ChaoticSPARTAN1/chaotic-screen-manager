# Adding a data provider

A provider supplies data to screens (CPU load, weather, a battery level, a Discord status...).
Drop a file in `~/.config/chaotic-pixel/providers/`, run `chaotic-pixel providers_reload`, and it
shows up in `list_providers` / `provider_get`. Screens name it in `needs`; the registry starts it
for the first consumer and stops it 30 s after the last one leaves.

```python
# ~/.config/chaotic-pixel/providers/battery.py
from pathlib import Path
from chaotic_pixel.data.base import Provider


class BatteryProvider(Provider):
    id = "battery"
    description = "Controller battery percent from sysfs"
    poll_interval_s = 30.0            # 0 = no polling (push-only)
    pushable = True                   # also accept provider_push id=battery data={...}
    snapshot_schema = {"percent": "int|null"}

    def poll(self):                   # runs on the provider's own thread; return None to keep the old value
        for cap in Path("/sys/class/power_supply").glob("*/capacity"):
            return {"percent": int(cap.read_text())}
        return {"percent": None}
```

* `self.env` (set in `start`) gives `paths`, `runner` (use `runner.run_isolated` for anything
  heavy; never `subprocess` directly), `settings()`, `http_get_json(url, params, headers)`
  (honours `CHAOTIC_PIXEL_NO_NETWORK`) and `now()`.
* `snapshot()` returns `{value, age_s, ok, error}`; exceptions in `poll` become `error`.
* Push-only data from scripts or agents without writing Python: make a provider with
  `pushable = True` and `poll_interval_s = 0`, then `chaotic-pixel provider_push --id battery --data '{"percent": 80}'`.

Built-in providers: `perf`, `fps`, `steam`, `weather`, `codex_quota`. Never read the mangoapp
message queue or the gamescope-stats FIFOs (other programs consume them; a source-tree test enforces this).
