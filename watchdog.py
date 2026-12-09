import json
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parent
HEALTH_URLS = {
    "CTB": ("http://127.0.0.1:8050/api/status", "main.py"),
    "AIR": ("http://127.0.0.1:8051/api/status?bot_id=biconomy", "air_main.py"),
}
LOG_FILE = ROOT / "watchdog.log"


def log(message: str) -> None:
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {message}\n"
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(line)


def server_is_healthy(url: str) -> bool:
    try:
        with urlopen(url, timeout=8) as response:
            if response.status != 200:
                return False
            json.load(response)
            return True
    except Exception as exc:
        log(f"health check failed: {exc}")
        return False


def main() -> int:
    py_exe = sys.executable
    if py_exe.lower().endswith("pythonw.exe"):
        candidate = py_exe[:-11] + "python.exe"
        if Path(candidate).exists():
            py_exe = candidate
    for name, (url, script) in HEALTH_URLS.items():
        if server_is_healthy(url):
            log(f"{name} server healthy; no action")
            continue
        log(f"{name} server unavailable; starting {script}")
        subprocess.Popen(
            [py_exe, script],
            cwd=str(ROOT),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
