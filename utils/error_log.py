"""Where errors.log lives (2026-12-15, Pankaj).

It used to sit next to main.py inside the container, so every deploy (a new
container) wiped it. Now it goes to backups/logs/, which every server mounts
from the host (docker-compose and the docker-run install both mount
./backups), so it survives restarts and deploys. One file per day:
errors.log is today, errors.log.YYYY-MM-DD the earlier days, kept 180 days.
OXYPC_LOG_DIR overrides the folder.
"""
import os

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEEP_DAYS = 180


def log_dir() -> str:
    d = os.environ.get("OXYPC_LOG_DIR") or os.path.join(BASE_DIR, "backups", "logs")
    try:
        os.makedirs(d, exist_ok=True)
        if os.access(d, os.W_OK):
            return d
    except OSError:
        pass
    return BASE_DIR          # fallback: the old place


def log_files():
    """[(label, path)] newest first: 'Today' then each earlier day."""
    d = log_dir()
    out = []
    cur = os.path.join(d, "errors.log")
    if os.path.exists(cur):
        out.append(("Today", cur))
    days = sorted((f for f in os.listdir(d) if f.startswith("errors.log.")), reverse=True)
    out += [(f.split("errors.log.", 1)[1], os.path.join(d, f)) for f in days]
    return out
