"""Health check on a Mac. Read-only, and only this fixed list of items ever
leaves the function (the same names the server accepts from the Windows agent).
Uses tools that are part of macOS: system_profiler, sw_vers, diskutil, df.
Never read: files, browsing history, passwords, screenshots, what is typed.
"""
import json
import plistlib
import subprocess

ALLOWED_FIELDS = ("bios_serial", "manufacturer", "model", "cpu", "ram_gb", "os_version",
                  "storage_summary", "smart_status", "battery_health_pct", "battery_cycle_count")
MAX_LEN = 2000


def _run(cmd: list, timeout: int = 12) -> bytes:
    try:
        return subprocess.run(cmd, capture_output=True, timeout=timeout, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return b""


def _profiler(data_type: str) -> list:
    try:
        return json.loads(_run(["/usr/sbin/system_profiler", "-json", data_type], 20) or b"{}").get(data_type, []) or []
    except ValueError:
        return []


def hardware() -> dict:
    """Serial number, model and processor (also used when connecting the Mac)."""
    hw = (_profiler("SPHardwareDataType") or [{}])[0]
    mem = str(hw.get("physical_memory") or "")          # "16 GB"
    try:
        ram = int(float(mem.split()[0])) if mem else 0
    except (ValueError, IndexError):
        ram = 0
    name, ident = hw.get("machine_name") or "", hw.get("machine_model") or ""
    return {"bios_serial": (hw.get("serial_number") or "").strip(), "manufacturer": "Apple",
            "model": (f"{name} ({ident})" if name and ident else name or ident).strip(),
            "cpu": (hw.get("chip_type") or hw.get("cpu_type") or "").strip(), "ram_gb": ram}


def _os_version() -> str:
    name = _run(["/usr/bin/sw_vers", "-productName"]).decode("utf-8", "ignore").strip()
    ver = _run(["/usr/bin/sw_vers", "-productVersion"]).decode("utf-8", "ignore").strip()
    return f"{name} {ver}".strip()


def _storage() -> tuple:
    summary, smart = "unknown", "unavailable"
    try:
        info = plistlib.loads(_run(["/usr/sbin/diskutil", "info", "-plist", "/"]) or b"")
        total, free = int(info.get("TotalSize") or 0), int(info.get("APFSContainerFree") or info.get("FreeSpace") or 0)
        if total:
            summary = f"{round(total / 1e9)} GB total, {round(free / 1e9)} GB free"
        status = str(info.get("SMARTStatus") or "").lower()
        if status:
            smart = "ok" if status == "verified" else ("failing" if "fail" in status else "unavailable")
    except Exception:   # noqa: BLE001 — a missing value is fine, a crash is not
        pass
    return summary, smart


def _battery() -> tuple:
    health, cycles = -1, -1
    for item in _profiler("SPPowerDataType"):
        h = item.get("sppower_battery_health_info") or {}
        if h:
            try:
                cycles = int(h.get("sppower_battery_cycle_count"))
            except (TypeError, ValueError):
                pass
            cap = str(h.get("sppower_battery_health_maximum_capacity") or "").strip().rstrip("%")
            try:
                health = int(float(cap))
            except ValueError:
                pass
    return health, cycles


def collect_profile(profile: str = "support_basic_v1") -> dict:
    out = dict(hardware())
    out["os_version"] = _os_version()
    out["storage_summary"], out["smart_status"] = _storage()
    out["battery_health_pct"], out["battery_cycle_count"] = _battery()
    result = {}
    for k in ALLOWED_FIELDS:
        v = out.get(k)
        if v in (None, "", -1):
            continue
        result[k] = v[:MAX_LEN] if isinstance(v, str) else v
    return result
