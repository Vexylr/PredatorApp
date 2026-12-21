"""Check local Predator server, background app, and inbox freshness."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"


def load_config() -> dict:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def decode_console(raw: bytes) -> str:
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        return raw.decode("utf-16", errors="replace")
    if b"\x00" in raw[:64]:
        return raw.decode("utf-16-le", errors="replace")
    return raw.decode("utf-8", errors="replace")


def python_processes() -> list[tuple[int, str]]:
    ps = (
        "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false; "
        "Get-CimInstance Win32_Process | "
        "Where-Object { $_.Name -eq 'python.exe' -or $_.Name -eq 'pythonw.exe' -or $_.Name -eq 'Predator.exe' } | "
        "ForEach-Object { "
        "$cmd = $_.CommandLine; if (-not $cmd) { $cmd = '' }; "
        "'{0}|{1}' -f $_.ProcessId, ($cmd -replace '[\\r\\n]', ' ') "
        "}"
    )
    try:
        raw = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", ps],
            timeout=15,
        )
    except Exception:
        return []
    rows: list[tuple[int, str]] = []
    for line in decode_console(raw).splitlines():
        if "|" not in line:
            continue
        pid_s, cmd = line.split("|", 1)
        try:
            rows.append((int(pid_s.strip()), cmd.strip()))
        except ValueError:
            continue
    return rows


def cmdline_runs_script(cmd: str, script_name: str) -> bool:
    low = (cmd or "").lower().replace("/", "\\")
    needle = script_name.lower()
    if not low:
        return False
    return (
        low.endswith(needle)
        or f"\\{needle}" in low
        or f" {needle}" in f" {low}"
        or f'"{needle}"' in low
    )


def script_running(script_name: str) -> list[tuple[int, str]]:
    return [(pid, cmd) for pid, cmd in python_processes() if cmdline_runs_script(cmd, script_name)]


def predator_window_pids() -> list[int]:
    ps = (
        "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false; "
        "Get-Process | Where-Object { $_.MainWindowTitle -eq 'Predator' } | "
        "ForEach-Object { $_.Id }"
    )
    try:
        raw = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", ps],
            timeout=10,
        )
    except Exception:
        return []
    pids: list[int] = []
    for line in decode_console(raw).splitlines():
        line = line.strip()
        if line.isdigit():
            pids.append(int(line))
    return pids


def health_url(config: dict) -> str:
    server_url = str(config.get("serverUrl") or "http://127.0.0.1:8755")
    return server_url.rstrip("/") + "/health"


def check_health(config: dict) -> tuple[bool, str]:
    url = health_url(config)
    try:
        with urllib.request.urlopen(url, timeout=3) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.URLError as exc:
        return False, f"server /health unreachable ({exc.reason})"
    except Exception as exc:
        return False, f"server /health failed ({exc})"
    if not payload.get("ok"):
        return False, f"server /health not ok: {payload}"
    players = payload.get("players", "?")
    matches = payload.get("matches", "?")
    return True, f"server /health ok  players={players} matches={matches}"


def port_is_open(config: dict) -> bool:
    port = int(config.get("port") or 8755)
    sock = socket.socket()
    sock.settimeout(1)
    try:
        sock.connect(("127.0.0.1", port))
        return True
    except Exception:
        return False
    finally:
        sock.close()


def predator_exe_pids() -> list[int]:
    hits = script_running("Predator.exe")
    return [pid for pid, _ in hits]


def check_app() -> tuple[bool, str]:
    exe_pids = predator_exe_pids()
    hits = script_running("app.py")
    if exe_pids:
        pids = ", ".join(str(pid) for pid in exe_pids)
        return True, f"Predator.exe running  pid={pids}"
    if hits:
        pids = ", ".join(str(pid) for pid, _ in hits)
        extra = f" ({len(hits)} copies)" if len(hits) > 1 else ""
        return True, f"Predator app running  pid={pids}{extra}"
    return False, "Predator app is not running"


def inbox_path(config: dict) -> Path:
    raw = config.get("inbox") or str(ROOT / "inbox" / "live.json")
    return Path(raw)


def inbox_lua_path(config: dict) -> Path:
    wow_root = Path(config.get("wowRoot") or r"D:\whitemane-18414")
    return wow_root / "Interface" / "AddOns" / "Predator" / "Inbox.lua"


def check_inbox(config: dict) -> tuple[bool, str]:
    """Inbox must exist and be recent."""
    path = inbox_path(config)
    if not path.exists():
        return False, f"inbox {path} missing"
    age = time.time() - path.stat().st_mtime
    limit = max(30.0, float(config.get("telemetryTimeoutSec") or 15) * 2)
    if age <= limit:
        return True, f"inbox {path.name} recent  age={age:.1f}s"
    return False, f"inbox {path.name} stale  age={age:.1f}s  limit={limit:.0f}s"


def check_inbox_lua(config: dict) -> tuple[bool, str]:
    """Inbox.lua only needs to exist. A data snapshot is valid."""
    path = inbox_lua_path(config)
    if path.is_file():
        return True, f"Inbox.lua present  {path}"
    return False, f"Inbox.lua missing  {path}"


def run_full_check() -> int:
    config = load_config()
    server_url = str(config.get("serverUrl") or "http://127.0.0.1:8755")
    results = [
        check_health(config),
        check_app(),
        check_inbox(config),
        check_inbox_lua(config),
    ]

    print("Predator check")
    print(f"URL  {server_url}")
    failed = False
    for ok, msg in results:
        tag = "OK" if ok else "FAIL"
        print(f"[{tag}]  {msg}")
        if not ok:
            failed = True

    print("FAIL" if failed else "OK")
    return 1 if failed else 0


def main(argv: list[str]) -> int:
    config = load_config()
    if "--probe-health" in argv:
        ok, _msg = check_health(config)
        return 0 if ok else 1
    if "--probe-port" in argv:
        return 0 if port_is_open(config) else 1
    if "--probe-app" in argv:
        ok, _msg = check_app()
        return 0 if ok else 1
    return run_full_check()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
