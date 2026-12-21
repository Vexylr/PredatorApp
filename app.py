"""Predator background process.

Reads the addon's pixel strip, talks to the local hunt server, and feeds
hunt state back to the addon. The WoW addon is the player UI.
"""

from __future__ import annotations

import ctypes
import json
import sys
import threading
import time
from ctypes import wintypes
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib import error, request

import mss
import pystray
import win32gui
import win32ui
from PIL import Image

from protocol import (
    END_RGB,
    PAYLOAD_PIXELS,
    SYNC_RGB,
    color_close,
    class_id,
    decode_payload,
    pixels_to_payload,
)

def runtime_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


ROOT = runtime_root()
CONFIG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
INBOX_DIR = ROOT / "inbox"
LIVE_JSON = INBOX_DIR / "live.json"
INBOX_LUA = Path(CONFIG.get("wowRoot") or r"D:\whitemane-18414") / "Interface" / "AddOns" / "Predator" / "Inbox.lua"
LOG_PATH = ROOT / "app.log"
ICON_PATH = ROOT / "predator.ico"
MUTEX_NAME = "PredatorBackgroundApp"

OFFLINE_MESSAGE = "Hunt server is offline."
SKIP_LIVE_MESSAGES = {
    "Waiting for World of Warcraft.",
    "Addon strip not found.",
    OFFLINE_MESSAGE,
}

ctypes.windll.user32.SetProcessDPIAware()

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
_MUTEX_HANDLE = None

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008
MAPVK_VK_TO_VSC = 0
GWL_EXSTYLE = -20
WS_EX_NOACTIVATE = 0x08000000

VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_F13 = 0x7C

# Hardware scan codes so DirectInput / WoW actually sees F13-F24.
SCAN_CODES: dict[int, int] = {
    VK_SHIFT: 0x2A,
    VK_CONTROL: 0x1D,
    0x7C: 0x64,  # F13
    0x7D: 0x65,  # F14
    0x7E: 0x66,  # F15
    0x7F: 0x67,  # F16
    0x80: 0x68,  # F17
    0x81: 0x69,  # F18
    0x82: 0x6A,  # F19
    0x83: 0x6B,  # F20
    0x84: 0x6C,  # F21
    0x85: 0x6D,  # F22
    0x86: 0x6E,  # F23
    0x87: 0x76,  # F24
}

ZONES = (
    "Durotar",
    "Northern Barrens",
    "Southern Barrens",
    "Mulgore",
    "Orgrimmar",
    "Thunder Bluff",
    "Azshara",
    "Ashenvale",
    "Stonetalon Mountains",
    "Desolace",
    "Dustwallow Marsh",
    "Thousand Needles",
    "Feralas",
    "Tanaris",
    "Un'Goro Crater",
    "Silithus",
    "Felwood",
    "Winterspring",
    "Moonglade",
    "Teldrassil",
    "Darnassus",
    "Darkshore",
    "Azuremyst Isle",
    "Bloodmyst Isle",
    "The Exodar",
    "Westfall",
    "Elwynn Forest",
    "Stormwind City",
    "Redridge Mountains",
    "Duskwood",
    "Deadwind Pass",
    "Swamp of Sorrows",
    "Blasted Lands",
    "Burning Steppes",
    "Searing Gorge",
    "Badlands",
    "Loch Modan",
    "Wetlands",
    "Dun Morogh",
    "Ironforge",
    "Tirisfal Glades",
    "Undercity",
    "Silverpine Forest",
    "Hillsbrad Foothills",
    "Alterac Mountains",
    "The Hinterlands",
    "Arathi Highlands",
    "Western Plaguelands",
    "Eastern Plaguelands",
    "Northern Stranglethorn",
    "The Cape of Stranglethorn",
    "Eversong Woods",
    "Ghostlands",
    "Silvermoon City",
    "Isle of Quel'Danas",
    "Hellfire Peninsula",
    "Zangarmarsh",
    "Terokkar Forest",
    "Nagrand",
    "Blade's Edge Mountains",
    "Netherstorm",
    "Shadowmoon Valley",
    "Shattrath City",
    "Borean Tundra",
    "Howling Fjord",
    "Dragonblight",
    "Grizzly Hills",
    "Zul'Drak",
    "Sholazar Basin",
    "The Storm Peaks",
    "Icecrown",
    "Crystalsong Forest",
    "Wintergrasp",
    "Dalaran",
    "Mount Hyjal",
    "Deepholm",
    "Uldum",
    "Twilight Highlands",
    "Tol Barad",
    "Tol Barad Peninsula",
    "Kelp'thar Forest",
    "Shimmering Expanse",
    "Abyssal Depths",
    "The Jade Forest",
    "Valley of the Four Winds",
    "Krasarang Wilds",
    "Kun-Lai Summit",
    "Townlong Steppes",
    "Dread Wastes",
    "Vale of Eternal Blossoms",
    "Isle of Thunder",
    "Isle of Giants",
    "Timeless Isle",
    "Wandering Isle",
    "The Veiled Stair",
)
ZONE_INDEX = {name.lower(): i for i, name in enumerate(ZONES, start=1)}
ZONE_INDEX["the barrens"] = ZONE_INDEX["northern barrens"]
ZONE_INDEX["stranglethorn vale"] = ZONE_INDEX["northern stranglethorn"]

# Live hunt updates use F13-F24 so the addon can react without opening chat.
# Value is (virtual key, shift, ctrl).
HUNT_SIGNALS: dict[str, tuple[int, bool, bool]] = {
    "idle": (VK_F13, True, False),
    "queued": (VK_F13 + 1, True, False),
    "hunted": (VK_F13 + 2, True, False),
    "prey_zone": (VK_F13 + 3, True, False),
    "prey_near": (VK_F13 + 4, True, False),
    "hunter_near": (VK_F13 + 5, True, False),
    "forfeit": (VK_F13 + 6, True, False),
    "locked": (VK_F13 + 7, True, False),
    "prey_north": (VK_F13, False, False),
    "prey_north_east": (VK_F13 + 1, False, False),
    "prey_east": (VK_F13 + 2, False, False),
    "prey_south_east": (VK_F13 + 3, False, False),
    "prey_south": (VK_F13 + 4, False, False),
    "prey_south_west": (VK_F13 + 5, False, False),
    "prey_west": (VK_F13 + 6, False, False),
    "prey_north_west": (VK_F13 + 7, False, False),
    "hunter_north": (VK_F13 + 8, False, False),
    "hunter_north_east": (VK_F13 + 9, False, False),
    "hunter_east": (VK_F13 + 10, False, False),
    "hunter_south_east": (VK_F13 + 11, False, False),
    "hunter_south": (VK_F13 + 8, True, False),
    "hunter_south_west": (VK_F13 + 9, True, False),
    "hunter_west": (VK_F13 + 10, True, False),
    "hunter_north_west": (VK_F13 + 11, True, False),
}

DIR_ORDER = (
    "north east",
    "north west",
    "south east",
    "south west",
    "north",
    "south",
    "east",
    "west",
)


class KEYBDINPUT(ctypes.Structure):
    _fields_ = (
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    )


class INPUT(ctypes.Structure):
    class _INPUT(ctypes.Union):
        _fields_ = (("ki", KEYBDINPUT),)

    _anonymous_ = ("_input",)
    _fields_ = (("type", wintypes.DWORD), ("_input", _INPUT))


def api(method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    url = CONFIG["serverUrl"].rstrip("/") + path
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Predator-Token", CONFIG.get("token") or "")
    try:
        with request.urlopen(req, timeout=3) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except error.HTTPError as exc:
        try:
            payload = json.loads(exc.read().decode("utf-8"))
            payload.setdefault("ok", False)
            return payload
        except Exception:
            return {"ok": False, "error": str(exc)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def looks_like_transport_error(text: str) -> bool:
    low = (text or "").lower()
    return (
        "urlopen" in low
        or "winerror" in low
        or "traceback" in low
        or low.startswith("<")
        or "actively refused" in low
        or "failed to establish" in low
    )


def player_hunt_message(text: Any) -> str:
    message = str(text or "").strip()
    if not message or looks_like_transport_error(message):
        return OFFLINE_MESSAGE
    return message


def find_wow() -> int | None:
    found: list[int] = []

    def cb(hwnd: int, _: Any) -> None:
        if win32gui.IsWindowVisible(hwnd) and "World of Warcraft" in win32gui.GetWindowText(hwnd):
            found.append(hwnd)

    win32gui.EnumWindows(cb, None)
    return found[0] if found else None


def client_box(hwnd: int) -> tuple[int, int, int, int] | None:
    try:
        left, top, right, bottom = win32gui.GetClientRect(hwnd)
        sx, sy = win32gui.ClientToScreen(hwnd, (left, top))
        ex, ey = win32gui.ClientToScreen(hwnd, (right, bottom))
        return sx, sy, ex, ey
    except Exception:
        return None


def grab_client_printwindow(hwnd: int) -> Image.Image | None:
    hwnd_dc = None
    mfc_dc = None
    save_dc = None
    bmp = None
    try:
        wr = win32gui.GetWindowRect(hwnd)
        ww, hh = wr[2] - wr[0], wr[3] - wr[1]
        if ww < 1 or hh < 1:
            return None
        hwnd_dc = win32gui.GetWindowDC(hwnd)
        mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
        save_dc = mfc_dc.CreateCompatibleDC()
        bmp = win32ui.CreateBitmap()
        bmp.CreateCompatibleBitmap(mfc_dc, ww, hh)
        save_dc.SelectObject(bmp)
        if not ctypes.windll.user32.PrintWindow(hwnd, save_dc.GetSafeHdc(), 2):
            return None
        info = bmp.GetInfo()
        bits = bmp.GetBitmapBits(True)
        img = Image.frombuffer("RGB", (info["bmWidth"], info["bmHeight"]), bits, "raw", "BGRX", 0, 1)
        sx, sy = win32gui.ClientToScreen(hwnd, (0, 0))
        ox, oy = sx - wr[0], sy - wr[1]
        _cl, _ct, cr, cb = win32gui.GetClientRect(hwnd)
        client = img.crop((ox, oy, ox + max(1, cr), oy + max(1, cb)))
        extrema = client.convert("L").resize((32, 32)).getextrema()
        if extrema[1] <= 8:
            return None
        return client
    except Exception:
        return None
    finally:
        if bmp is not None:
            win32gui.DeleteObject(bmp.GetHandle())
        if save_dc is not None:
            save_dc.DeleteDC()
        if mfc_dc is not None:
            mfc_dc.DeleteDC()
        if hwnd_dc is not None:
            win32gui.ReleaseDC(hwnd, hwnd_dc)


def grab_bottom_left(hwnd: int) -> Image.Image | None:
    client = grab_client_printwindow(hwnd)
    if client is not None:
        width, height = client.size
        crop_w = min(1400, max(1, width))
        crop_h = min(64, max(1, height))
        return client.crop((0, height - crop_h, crop_w, height))

    box = client_box(hwnd)
    if not box:
        return None
    left, top, right, bottom = box
    width = min(1400, max(1, right - left))
    height = min(64, max(1, bottom - top))
    with mss.MSS() as sct:
        shot = sct.grab({"left": left, "top": bottom - height, "width": width, "height": height})
    return Image.frombytes("RGB", shot.size, shot.rgb)


def find_sync(img: Image.Image) -> tuple[int, int, int] | None:
    px = img.load()
    width, height = img.size
    hits: list[tuple[int, int]] = []
    for y in range(height):
        for x in range(min(width, 120)):
            if color_close(px[x, y], SYNC_RGB, 12):
                hits.append((x, y))
    if len(hits) < 8:
        return None
    xs = [p[0] for p in hits]
    ys = [p[1] for p in hits]
    cell = max(max(xs) - min(xs) + 1, max(ys) - min(ys) + 1)
    if cell < 4 or cell > 40:
        return None
    return (min(xs) + max(xs)) // 2, (min(ys) + max(ys)) // 2, cell


def read_strip(hwnd: int) -> dict[str, Any] | None:
    img = grab_bottom_left(hwnd)
    if img is None:
        return None
    found = find_sync(img)
    if not found:
        return None
    cx, cy, cell = found
    px = img.load()
    width, _ = img.size
    pixels: list[tuple[int, int, int]] = []
    for i in range(1, PAYLOAD_PIXELS + 2):
        x = cx + i * cell
        if x >= width:
            return None
        color = px[x, cy]
        if color_close(color, END_RGB, 18):
            return decode_payload(pixels_to_payload(pixels)) if pixels else None
        pixels.append(color)
    return None


def split_csv(payload: str) -> list[str]:
    fields: list[str] = []
    buf: list[str] = []
    quoted = False
    for ch in payload:
        if ch == '"':
            quoted = not quoted
            continue
        if ch == "," and not quoted:
            fields.append("".join(buf))
            buf = []
            continue
        buf.append(ch)
    fields.append("".join(buf))
    return fields


def lua_escape(value: Any) -> str:
    text = "" if value is None else str(value)
    return (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
    )


def lua_bool(value: Any) -> str:
    return "true" if value else "false"


def lua_names(rows: Any) -> str:
    if not isinstance(rows, list):
        return "{}"
    parts = [f'"{lua_escape(name)}"' for name in rows if name]
    return "{ " + ", ".join(parts) + " }"


def lua_leaderboard(rows: Any) -> str:
    if not isinstance(rows, list):
        return "{}"
    parts = []
    for row in rows[:10]:
        if not isinstance(row, dict):
            continue
        parts.append(
            "{ "
            f"rank={int(row.get('rank') or 0)}, "
            f'name="{lua_escape(row.get("name") or "")}", '
            f'class="{lua_escape(row.get("class") or "")}", '
            f"kills={int(row.get('kills') or 0)}, "
            f"deaths={int(row.get('deaths') or 0)}"
            " }"
        )
    return "{ " + ", ".join(parts) + " }"


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def log_line(message: str) -> None:
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"{stamp} {message}\n"
    try:
        with LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(line)
    except Exception:
        pass
    print(message, flush=True)


def scan_code_for(vk: int) -> int:
    scan = SCAN_CODES.get(vk)
    if scan:
        return scan
    mapped = int(user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC) or 0)
    return mapped


def send_key(vk: int, up: bool = False) -> None:
    scan = scan_code_for(vk)
    # WoW/DirectInput needs the hardware scan code. MSDN: wVk must be 0 when
    # KEYEVENTF_SCANCODE is set.
    flags = KEYEVENTF_SCANCODE | (KEYEVENTF_KEYUP if up else 0)
    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    inp.ki = KEYBDINPUT(0, scan, flags, 0, None)
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def wow_is_foreground(hwnd: int) -> bool:
    try:
        return bool(hwnd) and win32gui.GetForegroundWindow() == hwnd
    except Exception:
        return False


def tap_chord(hwnd: int, vk: int, shift: bool = False, ctrl: bool = False) -> bool:
    if not wow_is_foreground(hwnd):
        return False
    held: list[int] = []
    try:
        if ctrl:
            send_key(VK_CONTROL, False)
            held.append(VK_CONTROL)
        if shift:
            send_key(VK_SHIFT, False)
            held.append(VK_SHIFT)
        time.sleep(0.02)
        if not wow_is_foreground(hwnd):
            return False
        send_key(vk, False)
        time.sleep(0.05)
        send_key(vk, True)
        time.sleep(0.04)
        return True
    except Exception as exc:
        log_line(f"live delivery failed: {exc}")
        return False
    finally:
        for mod in reversed(held):
            send_key(mod, True)


def zone_index(name: str) -> int:
    key = " ".join(str(name or "").strip().lower().split())
    if not key or key in {"unknown", "none"}:
        return 0
    return int(ZONE_INDEX.get(key) or 0)


def zone_digits(name: str) -> tuple[int, int, int]:
    index = zone_index(name)
    if index <= 0:
        return (0, 0, 0)
    return (index // 64, (index // 8) % 8, index % 8)


def zone_from_message(message: str) -> str:
    text = str(message or "").strip()
    low = text.lower()
    marker = "hunter is in "
    if marker in low:
        return text[low.index(marker) + len(marker) :].strip(" .")
    prefix = "your prey is "
    if low.startswith(prefix):
        rest = text[len(prefix) :].strip(" .")
        rest_low = rest.lower()
        if rest_low in {"nearby", "lost"} or rest_low in DIR_ORDER:
            return ""
        return rest
    return ""


def match_direction(text: str) -> str | None:
    low = " ".join(str(text or "").strip().lower().replace("_", " ").split())
    if not low:
        return None
    for direction in DIR_ORDER:
        if low == direction or low.endswith(" " + direction) or low.endswith(direction):
            return direction
    return None


def hunt_signal(payload: dict[str, Any]) -> str:
    message = str(payload.get("message") or "")
    low = message.lower()
    role = str(payload.get("role") or "").lower()
    direction = str(payload.get("direction") or "")
    signed = bool(payload.get("signedUp"))
    queued = bool(payload.get("queued"))
    match_id = payload.get("matchId")

    if int(payload.get("lockRemaining") or 0) > 0 or "queue locked" in low:
        return "locked"
    if (
        "turned off pvp" in low
        or "forfeit" in low
        or "went afk" in low
        or "left the hunt" in low
        or "banned from predator" in low
    ):
        return "forfeit"
    if not signed and not queued and not match_id:
        if "queued" in low or "waiting" in low:
            return "queued"
        return "idle"
    if queued and not match_id:
        return "queued"
    if not match_id and ("queued" in low or "waiting for a match" in low):
        return "queued"

    nearby = direction.lower() == "nearby" or "nearby" in low
    if nearby:
        if role == "hunter" or low.startswith("your prey"):
            return "prey_near"
        return "hunter_near"

    found_dir = match_direction(direction) or match_direction(low)
    if found_dir:
        prey = role == "hunter" or low.startswith("your prey")
        return f"{'prey' if prey else 'hunter'}_{found_dir.replace(' ', '_')}"

    if role == "hunter" or low.startswith("your prey"):
        return "prey_zone"
    if role == "prey" or "hunted" in low:
        return "hunted"
    if signed:
        return "queued"
    return "idle"


def distance_digits(yards: Any) -> tuple[int, int, int]:
    try:
        value = int(round(float(yards or 0) / 10.0))
    except (TypeError, ValueError):
        value = 0
    value = max(0, min(511, value))
    return (value // 64, (value // 8) % 8, value % 8)


def class_digits(value: Any) -> tuple[int, int, int]:
    cid = class_id(value)
    return (cid // 64, (cid // 8) % 8, cid % 8)


def send_digit_triplet(hwnd: int, digits: tuple[int, int, int]) -> bool:
    time.sleep(0.04)
    for digit in digits:
        if digit < 0 or digit > 7:
            return False
        if not tap_chord(hwnd, VK_F13 + digit, shift=False, ctrl=True):
            return False
        time.sleep(0.03)
    return True


def send_live_update(
    hwnd: int,
    signal: str,
    digits: tuple[int, int, int] | None,
    dist_digits: tuple[int, int, int] | None = None,
    class_digit_values: tuple[int, int, int] | None = None,
) -> bool:
    if not hwnd or signal not in HUNT_SIGNALS:
        return False
    if not wow_is_foreground(hwnd):
        return False
    vk, shift, ctrl = HUNT_SIGNALS[signal]
    if not tap_chord(hwnd, vk, shift=shift, ctrl=ctrl):
        return False
    if digits is not None and not send_digit_triplet(hwnd, digits):
        return False
    if dist_digits is not None and not send_digit_triplet(hwnd, dist_digits):
        return False
    if class_digit_values is not None and not send_digit_triplet(hwnd, class_digit_values):
        return False
    return True


def already_running() -> bool:
    global _MUTEX_HANDLE
    _MUTEX_HANDLE = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    return kernel32.GetLastError() == 183


def load_tray_image() -> Image.Image:
    if ICON_PATH.exists():
        return Image.open(ICON_PATH).convert("RGBA")
    return Image.new("RGBA", (64, 64), (20, 18, 16, 255))


INBOX_LUA_API = '''
Predator = Predator or {}

function Predator.ParseInboxLine( line )
    line = tostring( line or "" ):gsub( "^%s+", "" ):gsub( "%s+$", "" )
    if line == "" then
        return nil
    end
    local seq, role, queued, matchId, kills, deaths, message =
        line:match( "^([^|]*)|([^|]*)|([^|]*)|([^|]*)|([^|]*)|([^|]*)|(.*)$" )
    if seq == nil then
        return nil
    end
    role = tostring( role or "" ):gsub( "^%s+", "" ):gsub( "%s+$", "" ):lower()
    matchId = tostring( matchId or "" ):gsub( "^%s+", "" ):gsub( "%s+$", "" )
    return {
        seq = tonumber( seq ) or 0,
        role = role ~= "" and role or nil,
        queued = queued == "1" or tostring( queued ):lower() == "true",
        matchId = matchId ~= "" and matchId or nil,
        kills = tonumber( kills ) or 0,
        deaths = tonumber( deaths ) or 0,
        message = message or "",
    }
end

function Predator.ApplyInbox( data )
    if type( data ) ~= "table" then
        return false
    end
    PredatorInbox = PredatorInbox or {}
    for key, value in pairs( data ) do
        PredatorInbox[ key ] = value
    end
    if Predator.Refresh then
        Predator.Refresh()
    end
    return true
end
'''


class CombatTail:
    def __init__(self, path: str) -> None:
        self.path = Path(path)
        self.offset = self.path.stat().st_size if self.path.exists() else 0

    def lines(self) -> list[str]:
        if not self.path.exists():
            return []
        size = self.path.stat().st_size
        if size < self.offset:
            self.offset = 0
        if size == self.offset:
            return []
        with self.path.open("r", encoding="utf-8", errors="replace") as fh:
            fh.seek(self.offset)
            data = fh.read()
            self.offset = fh.tell()
        return [line for line in data.splitlines() if line.strip()]


class PredatorApp:
    def __init__(self) -> None:
        self.wow_ok = False
        self.addon_ok = False
        self.server_ok = False
        self.telemetry: dict[str, Any] | None = None
        self.hunt: dict[str, Any] = {}
        self.last_match = None
        self.reported_match = None
        self.combat = CombatTail(CONFIG.get("combatLog") or "")
        self.running = True
        self.inbox_seq = 0
        self.last_inbox_key: tuple[Any, ...] | None = None
        self.last_live_key: tuple[Any, ...] | None = None
        self.last_live_at = 0.0
        self.pending_live: dict[str, Any] | None = None
        self.last_log_key: tuple[Any, ...] | None = None
        self.last_log_at = 0.0
        self.last_good_tel: dict[str, Any] | None = None
        self.last_good_at = 0.0
        self.strip_grace_until = 0.0
        self.health_misses = 0
        self.lock = threading.Lock()
        self.tray: pystray.Icon | None = None

        log_line("Predator starting")
        self.worker = threading.Thread(target=self.loop, daemon=True)
        self.worker.start()
        self.tooltip_worker = threading.Thread(target=self.refresh_tray, daemon=True)
        self.tooltip_worker.start()

    def status_text(self) -> str:
        with self.lock:
            wow_ok = self.wow_ok
            addon_ok = self.addon_ok
            server_ok = self.server_ok
            hunt = dict(self.hunt or {})
            tel = dict(self.telemetry) if self.telemetry else None

        if not wow_ok:
            detail = "Waiting for World of Warcraft."
        elif not tel:
            detail = "Addon strip not found."
        elif not server_ok:
            detail = OFFLINE_MESSAGE
        else:
            raw = str(hunt.get("message") or "Linked.")
            detail = OFFLINE_MESSAGE if looks_like_transport_error(raw) else raw
        wow = "ok" if wow_ok else "waiting"
        addon = "ok" if addon_ok else "waiting"
        server = "ok" if server_ok else "waiting"
        return f"Predator  WoW {wow}  Addon {addon}  Server {server}  {detail}"

    def refresh_tray(self) -> None:
        while self.running:
            if self.tray is not None:
                try:
                    self.tray.title = self.status_text()[:127]
                except Exception:
                    pass
            time.sleep(1.0)

    def close(self, icon: pystray.Icon | None = None, _item: Any = None) -> None:
        self.running = False
        try:
            self.write_inbox(app_ok=False)
        except Exception:
            pass
        log_line("Predator stopping")
        tray = icon or self.tray
        if tray is not None:
            tray.stop()

    def report(self, outcome: str) -> None:
        tel = self.telemetry
        if not tel:
            return
        match_id = (self.hunt or {}).get("matchId")
        if not match_id or match_id == self.reported_match:
            return
        self.reported_match = match_id
        api(
            "POST",
            "/result",
            {"name": tel["name"], "realm": tel.get("realm") or "", "outcome": outcome, "token": CONFIG.get("token")},
        )

    def absorb_combat(self, tel: dict[str, Any] | None) -> bool:
        unfair = False
        if not tel:
            self.combat.lines()
            return False
        me = str(tel.get("name") or "").split("-")[0].lower()
        members = {str(m).split("-")[0].lower() for m in tel.get("members") or [tel.get("name") or ""]}
        hunt = self.hunt or {}
        opponents = {str(n).split("-")[0].lower() for n in hunt.get("opponentNames") or []}
        solo = int(tel.get("groupSize") or 1) <= 1 and int(tel.get("bracket") or 1) <= 1
        match_id = str((hunt or {}).get("matchId") or "")
        if match_id != getattr(self, "unfair_match", ""):
            self.unfair_match = match_id
            self.unfair_seen = False
        for line in self.combat.lines():
            if "  " not in line:
                continue
            fields = split_csv(line.split("  ", 1)[1])
            if len(fields) < 7:
                continue
            event = fields[0]
            if str(fields[2]).lower().startswith("0x") or str(fields[2]).lower().startswith("player-"):
                src = str(fields[3] if len(fields) > 3 else "").split("-")[0].lower()
                dst = str(fields[7] if len(fields) > 7 else "").split("-")[0].lower()
                flags = fields[4] if len(fields) > 4 else "0"
            else:
                src = str(fields[2] or "").split("-")[0].lower()
                dst = str(fields[6] or "").split("-")[0].lower()
                flags = fields[3] if len(fields) > 3 else "0"
            try:
                player = int(str(flags), 16) & 0x400
            except ValueError:
                player = False
            if event == "UNIT_DIED":
                if dst == me:
                    self.report("loss")
                elif dst in opponents and (src in members or src == me or src == ""):
                    self.report("unfair" if self.unfair_seen else "win")
            if not solo or not match_id or not player or not src or src in members or src == me:
                continue
            if src in opponents and event != "SPELL_HEAL" and event != "SPELL_PERIODIC_HEAL":
                continue
            if event in {"SWING_DAMAGE", "SPELL_DAMAGE", "SPELL_PERIODIC_DAMAGE", "RANGE_DAMAGE", "SPELL_HEAL", "SPELL_PERIODIC_HEAL"}:
                if opponents or event in {"SPELL_HEAL", "SPELL_PERIODIC_HEAL"}:
                    self.unfair_seen = True
                    unfair = True
        return unfair or bool(getattr(self, "unfair_seen", False))

    def watch_combat(self) -> None:
        tel = self.telemetry
        hunt = self.hunt or {}
        opponents = {n.lower() for n in hunt.get("opponentNames") or []}
        if not tel or not hunt.get("matchId") or not opponents:
            self.combat.lines()
            return
        me = tel["name"].lower()
        members = {m.lower() for m in tel.get("members") or [tel["name"]]}
        for line in self.combat.lines():
            if "  " not in line:
                continue
            payload = line.split("  ", 1)[1]
            fields = split_csv(payload)
            if len(fields) < 7 or fields[0] != "UNIT_DIED":
                continue
            src = (fields[2] or "").split("-")[0].lower()
            dst = (fields[6] or "").split("-")[0].lower()
            if dst == me:
                self.report("loss")
                return
            if dst in opponents and (src in members or src == me or src == ""):
                self.report("win")
                return

    def hunt_message(self) -> str:
        hunt = self.hunt or {}
        tel = self.telemetry
        if not self.wow_ok:
            return "Waiting for World of Warcraft."
        if not tel:
            return "Addon strip not found."
        if not self.server_ok:
            return OFFLINE_MESSAGE
        raw = hunt.get("message") or hunt.get("error") or ""
        if raw:
            return player_hunt_message(raw) if looks_like_transport_error(str(raw)) else str(raw)
        if tel.get("signedUp"):
            return "Waiting for a match."
        return "Not signed up."

    def inbox_payload(self, app_ok: bool = True) -> dict[str, Any]:
        tel = self.telemetry or {}
        hunt = self.hunt or {}
        queued = bool(hunt.get("queued")) if hunt else bool(tel.get("signedUp") and not hunt.get("matchId"))
        return {
            "seq": self.inbox_seq,
            "name": tel.get("name") or hunt.get("name") or "",
            "realm": tel.get("realm") or "",
            "signedUp": bool(tel.get("signedUp") or hunt.get("signedUp")),
            "queued": queued,
            "matchId": hunt.get("matchId") or "",
            "role": hunt.get("role") or "",
            "message": self.hunt_message(),
            "opponentClass": hunt.get("opponentClass") or "",
            "opponentNames": [str(n) for n in (hunt.get("opponentNames") or []) if n],
            "opponentZone": hunt.get("opponentZone") or "",
            "lockRemaining": int(hunt.get("lockRemaining") or 0),
            "enablePvp": bool(hunt.get("enablePvp")),
            "direction": hunt.get("direction") or "",
            "yards": int(hunt.get("yards") or 0),
            "kills": int(hunt.get("kills") or 0),
            "deaths": int(hunt.get("deaths") or 0),
            "rank": int(hunt.get("rank") or 0),
            "rating": int(hunt.get("rating") or hunt.get("kills") or 0),
            "forfeitStreak": int(hunt.get("forfeitStreak") or 0),
            "banned": bool(hunt.get("banned")),
            "leaderboard": hunt.get("leaderboard") if isinstance(hunt.get("leaderboard"), list) else [],
            "serverOk": bool(self.server_ok),
            "appOk": bool(app_ok),
        }

    def write_inbox(self, app_ok: bool = True) -> dict[str, Any]:
        payload = self.inbox_payload(app_ok=app_ok)
        key = (
            payload["name"],
            payload["realm"],
            payload["signedUp"],
            payload["queued"],
            payload["matchId"],
            payload["role"],
            payload["message"],
            payload["opponentClass"],
            tuple(payload.get("opponentNames") or []),
            payload["opponentZone"],
            payload["direction"],
            payload["yards"],
            payload["lockRemaining"],
            payload["kills"],
            payload["deaths"],
            payload["rank"],
            payload["banned"],
            json.dumps(payload["leaderboard"], sort_keys=True),
            payload["serverOk"],
            payload["appOk"],
        )
        if key != self.last_inbox_key:
            self.inbox_seq += 1
            payload["seq"] = self.inbox_seq
            self.last_inbox_key = key
        else:
            payload["seq"] = self.inbox_seq

        atomic_write(LIVE_JSON, json.dumps(payload, indent=2))
        lua = (
            "PredatorInbox = { "
            f"seq={int(payload['seq'])}, "
            f'name="{lua_escape(payload["name"])}", '
            f'realm="{lua_escape(payload["realm"])}", '
            f"signedUp={lua_bool(payload['signedUp'])}, "
            f"queued={lua_bool(payload['queued'])}, "
            f'matchId="{lua_escape(payload["matchId"])}", '
            f'role="{lua_escape(payload["role"])}", '
            f'message="{lua_escape(payload["message"])}", '
            f'opponentClass="{lua_escape(payload["opponentClass"])}", '
            f"opponentNames={lua_names(payload.get('opponentNames'))}, "
            f'opponentZone="{lua_escape(payload["opponentZone"])}", '
            f'direction="{lua_escape(payload["direction"])}", '
            f"yards={int(payload['yards'])}, "
            f"lockRemaining={int(payload['lockRemaining'])}, "
            f"kills={int(payload['kills'])}, "
            f"deaths={int(payload['deaths'])}, "
            f"rank={int(payload['rank'])}, "
            f"rating={int(payload['rating'])}, "
            f"forfeitStreak={int(payload['forfeitStreak'])}, "
            f"banned={lua_bool(payload['banned'])}, "
            f"leaderboard={lua_leaderboard(payload['leaderboard'])}, "
            f"serverOk={lua_bool(payload['serverOk'])}, "
            f"appOk={lua_bool(payload['appOk'])} "
            "}\n"
            + INBOX_LUA_API
        )
        atomic_write(INBOX_LUA, lua)
        return payload

    def _flush_pending(self, hwnd: int | None) -> None:
        pending = self.pending_live
        if not pending or not hwnd:
            return
        if pending.get("key") == self.last_live_key:
            self.pending_live = None
            return
        if time.time() - self.last_live_at < 0.8:
            return
        if not wow_is_foreground(hwnd):
            return
        signal = str(pending.get("signal") or "")
        digits = pending.get("digits")
        dist_digits = pending.get("dist_digits")
        class_digit_values = pending.get("class_digits")
        if send_live_update(hwnd, signal, digits, dist_digits, class_digit_values):
            self.last_live_key = pending.get("key")
            self.last_live_at = time.time()
            self.pending_live = None
            extra = ""
            if digits is not None:
                extra = f" zone={digits[0]}{digits[1]}{digits[2]}"
            if dist_digits is not None:
                extra += f" dist={dist_digits[0]}{dist_digits[1]}{dist_digits[2]}"
            if class_digit_values is not None:
                extra += f" class={class_digit_values[0]}{class_digit_values[1]}{class_digit_values[2]}"
            log_line(
                f"delivered live signal {signal}{extra} seq={pending.get('seq')} message={pending.get('message')}"
            )

    def deliver_live(self, hwnd: int | None, payload: dict[str, Any]) -> None:
        message = str(payload.get("message") or "").replace("\n", " ").replace("\r", " ")
        if message in SKIP_LIVE_MESSAGES or looks_like_transport_error(message):
            self._flush_pending(hwnd)
            return

        signal = hunt_signal(payload)
        digits: tuple[int, int, int] | None = None
        dist_digits: tuple[int, int, int] | None = None
        class_digit_values: tuple[int, int, int] | None = None
        if signal in {"prey_zone", "hunted"}:
            zone_name = str(payload.get("opponentZone") or "") or zone_from_message(message)
            digits = zone_digits(zone_name)
        if signal.startswith("prey_") or signal.startswith("hunter_") or signal in {"prey_zone", "hunted", "prey_near", "hunter_near"}:
            if int(payload.get("yards") or 0) > 0 and signal not in {"prey_zone", "hunted"}:
                dist_digits = distance_digits(payload.get("yards"))
            class_digit_values = class_digits(payload.get("opponentClass"))
        yards = int(payload.get("yards") or 0)
        live_key = (
            signal,
            digits,
            class_digit_values,
            payload.get("matchId") or "",
            payload.get("role") or "",
            payload.get("opponentZone") or "",
            payload.get("opponentClass") or "",
            payload.get("direction") or "",
            yards // 10,
            payload.get("lockRemaining") or 0,
        )
        if live_key == self.last_live_key:
            self.pending_live = None
            return

        self.pending_live = {
            "key": live_key,
            "signal": signal,
            "digits": digits,
            "dist_digits": dist_digits,
            "class_digits": class_digit_values,
            "message": message,
            "seq": payload.get("seq"),
        }
        self._flush_pending(hwnd)

    def maybe_log(self) -> None:
        wow = "found" if self.wow_ok else "missing"
        addon = "linked" if self.addon_ok else "unlinked"
        server = "ok" if self.server_ok else "down"
        message = self.hunt_message()
        key = (wow, addon, server, message)
        now = time.time()
        if key != self.last_log_key or now - self.last_log_at >= 10:
            log_line(f"wow {wow}, addon {addon}, server {server}, last message: {message}")
            self.last_log_key = key
            self.last_log_at = now

    def loop(self) -> None:
        while self.running:
            now = time.time()
            hwnd = find_wow()
            fresh = read_strip(hwnd) if hwnd else None
            if fresh:
                self.last_good_tel = fresh
                self.last_good_at = now
                tel = fresh
            elif self.last_good_tel and (
                now - self.last_good_at <= 2.5 or now < self.strip_grace_until
            ):
                tel = self.last_good_tel
            else:
                tel = None

            health = api("GET", "/health")
            if health.get("ok"):
                self.health_misses = 0
                server_ok = True
            else:
                self.health_misses += 1
                server_ok = self.health_misses < 4 and self.server_ok

            hunt: dict[str, Any]
            telemetry_failed = False
            if tel and health.get("ok"):
                if self.absorb_combat(tel):
                    tel = dict(tel)
                    tel["unfair"] = True
                hunt = api("POST", "/telemetry", {**tel, "token": CONFIG.get("token")})
                failed = hunt.get("ok") is False or (
                    bool(hunt.get("error")) and not hunt.get("message")
                )
                if failed:
                    telemetry_failed = True
                    kept = dict(self.hunt or {})
                    kept.pop("error", None)
                    kept["message"] = OFFLINE_MESSAGE
                    hunt = kept
            elif not server_ok:
                hunt = {"message": OFFLINE_MESSAGE}
            else:
                hunt = dict(self.hunt or {})

            if telemetry_failed:
                server_ok = False

            if hunt.get("message"):
                hunt["message"] = (
                    OFFLINE_MESSAGE
                    if looks_like_transport_error(str(hunt.get("message")))
                    else hunt.get("message")
                )
            if hunt.get("error") and looks_like_transport_error(str(hunt.get("error"))):
                hunt.pop("error", None)
                hunt["message"] = OFFLINE_MESSAGE

            with self.lock:
                self.wow_ok = bool(hwnd)
                self.addon_ok = bool(tel)
                self.server_ok = server_ok
                self.telemetry = tel
                self.hunt = hunt
                match_id = hunt.get("matchId")
                if match_id != self.last_match:
                    self.last_match = match_id
                    self.reported_match = None

            if tel and server_ok:
                self.watch_combat()

            payload = self.write_inbox(app_ok=True)
            self.deliver_live(hwnd, payload)
            self.maybe_log()
            time.sleep(0.12)

    def run(self) -> None:
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Predator")
        except Exception:
            pass
        menu = pystray.Menu(pystray.MenuItem("Exit", self.close))
        self.tray = pystray.Icon("Predator", load_tray_image(), "Predator", menu)
        self.tray.run()


if __name__ == "__main__":
    if already_running():
        raise SystemExit(0)
    PredatorApp().run()
