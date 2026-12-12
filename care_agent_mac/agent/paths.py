"""Device Care Agent for macOS — names and where things are kept (2026-12-13).

Neutral: no company name, no server address built in. The address is saved the
first time the Mac is connected (menu bar -> "Connect this Mac…", or
`DeviceCareAgentService pair <code> --server https://…`).
"""
import json
import os

APP_NAME = "Device Care Agent"
DAEMON_LABEL = "com.devicecare.agent"        # LaunchDaemon (runs as root, in the background)
MENUBAR_LABEL = "com.devicecare.menubar"     # LaunchAgent (menu bar icon for the signed-in user)

# CARE_AGENT_DATA / CARE_AGENT_SOCKET let a developer run it without root.
DATA_DIR = os.environ.get("CARE_AGENT_DATA", "/Library/Application Support/DeviceCareAgent")
SOCKET_PATH = os.environ.get("CARE_AGENT_SOCKET", "/var/run/devicecareagent.sock")
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
CREDENTIAL_PATH = os.path.join(DATA_DIR, "credential.json")
QUEUE_PATH = os.path.join(DATA_DIR, "queue.json")
LOG_PATH = os.path.join(DATA_DIR, "agent.log")


def ensure_data_dir() -> None:
    os.makedirs(DATA_DIR, mode=0o700, exist_ok=True)
    try:
        os.chmod(DATA_DIR, 0o700)      # only root can read the device identity and the queue
    except OSError:
        pass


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
    ensure_data_dir()
    with open(CONFIG_PATH, "w", encoding="utf-8") as fh:
        json.dump({"server": url.strip().rstrip("/")}, fh)
    os.chmod(CONFIG_PATH, 0o600)


def valid_server(url: str) -> bool:
    u = (url or "").strip().lower()
    return u.startswith("https://") or u.startswith("http://localhost") or u.startswith("http://127.0.0.1")
