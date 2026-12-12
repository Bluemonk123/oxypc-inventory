"""Care Agent naming and server address (2026-12-13: neutral, no company name).

    APP_NAME      shown in the tray, the dialogs and Windows' list of services / apps
    api_base_url  the server this laptop talks to. Not built into the program:
                  the installer writes it to  %PROGRAMDATA%\\DeviceCareAgent\\config.json
                  ({"server": "https://..."}), so one build works for every company.
                  CARE_API_BASE (environment variable) overrides it on a test PC.

One build for everyone. To show a company's own name instead, change APP_NAME
here and rebuild; nothing else needs editing.
"""
import json
import os

APP_NAME = "Device Care Agent"
SERVICE_KEY = "DeviceCareAgent"          # Windows service name, named pipe, data folder
DATA_DIR = os.path.join(os.environ.get("PROGRAMDATA", r"C:\ProgramData"), SERVICE_KEY)
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")


def api_base_url() -> str:
    env = (os.environ.get("CARE_API_BASE") or "").strip()
    if env:
        return env.rstrip("/")
    try:
        with open(CONFIG_PATH, encoding="utf-8") as fh:
            return str(json.load(fh).get("server") or "").strip().rstrip("/")
    except (OSError, ValueError):
        return ""


def save_server(url: str) -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(CONFIG_PATH, "w", encoding="utf-8") as fh:
        json.dump({"server": url.strip().rstrip("/")}, fh)
