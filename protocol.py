"""Predator pixel protocol shared by the background app.

The addon paints a BOTTOMLEFT strip:
  [sync][payload pixels...][end]

Each payload pixel carries 3 bytes in RGB. Integers are big-endian.
"""

from __future__ import annotations

from typing import Any

PROTOCOL_VERSION = 3
PIXEL_SIZE = 8
PAYLOAD_PIXELS = 64
SYNC_RGB = (201, 47, 19)
END_RGB = (19, 47, 201)
COLOR_TOLERANCE = 18

FLAG_SIGNED_UP = 1
FLAG_COMBAT = 2
FLAG_DEAD = 4
FLAG_LEADER = 8
FLAG_GHOST = 16
FLAG_PVP = 32
FLAG_PVP_DROPPING = 64
FLAG_AFK = 128

CLASS_IDS = {
    "WARRIOR": 1,
    "PALADIN": 2,
    "HUNTER": 3,
    "ROGUE": 4,
    "PRIEST": 5,
    "DEATHKNIGHT": 6,
    "SHAMAN": 7,
    "MAGE": 8,
    "WARLOCK": 9,
    "MONK": 10,
    "DRUID": 11,
}
CLASS_NAMES = {
    1: "Warrior",
    2: "Paladin",
    3: "Hunter",
    4: "Rogue",
    5: "Priest",
    6: "Death Knight",
    7: "Shaman",
    8: "Mage",
    9: "Warlock",
    10: "Monk",
    11: "Druid",
}


def class_id(value: Any) -> int:
    text = str(value or "").strip().upper().replace(" ", "")
    if text.isdigit():
        return max(0, min(11, int(text)))
    return CLASS_IDS.get(text, 0)


def class_name(value: Any) -> str:
    return CLASS_NAMES.get(class_id(value), "")


def _u16(hi: int, lo: int) -> int:
    return ((hi & 255) << 8) | (lo & 255)


def _read_str(buf: bytes, i: int) -> tuple[str, int]:
    if i >= len(buf):
        return "", i
    n = buf[i]
    i += 1
    raw = buf[i : i + n]
    i += n
    return raw.decode("utf-8", errors="replace"), i


def pack_preview(state: dict[str, Any]) -> bytes:
    """Build a payload the same way the addon does. Used by tests."""

    def enc(text: str, limit: int) -> bytes:
        raw = (text or "").encode("utf-8")[:limit]
        return bytes([len(raw)]) + raw

    flags = 0
    if state.get("signedUp"):
        flags |= FLAG_SIGNED_UP
    if state.get("inCombat"):
        flags |= FLAG_COMBAT
    if state.get("dead"):
        flags |= FLAG_DEAD
    if state.get("leader"):
        flags |= FLAG_LEADER
    if state.get("ghost"):
        flags |= FLAG_GHOST
    if state.get("pvp"):
        flags |= FLAG_PVP
    if state.get("pvpDropping"):
        flags |= FLAG_PVP_DROPPING
    if state.get("afk"):
        flags |= FLAG_AFK

    map_x = int(round(float(state.get("x") or 0) * 65535))
    map_y = int(round(float(state.get("y") or 0) * 65535))
    map_id = int(state.get("mapId") or 0) & 65535
    members = list(state.get("members") or [])[:5]

    buf = bytearray()
    buf.append(PROTOCOL_VERSION)
    buf.append(int(state.get("seq") or 0) & 255)
    buf.append(flags)
    buf.append(int(state.get("level") or 0) & 255)
    buf.append(int(state.get("groupSize") or 1) & 255)
    buf.append(int(state.get("bracket") or 0) & 255)
    buf.append((map_x >> 8) & 255)
    buf.append(map_x & 255)
    buf.append((map_y >> 8) & 255)
    buf.append(map_y & 255)
    buf.append((map_id >> 8) & 255)
    buf.append(map_id & 255)
    buf.append(int(state.get("health") or 0) & 255)
    buf.extend(enc(str(state.get("name") or ""), 12))
    buf.extend(enc(str(state.get("zone") or ""), 31))
    buf.extend(enc(str(state.get("subZone") or ""), 31))
    buf.append(len(members))
    for member in members:
        buf.extend(enc(str(member), 12))
    buf.extend(enc(str(state.get("realm") or ""), 24))
    buf.append(class_id(state.get("class") or state.get("classId")))
    buf.append(1 if state.get("unfair") else 0)
    checksum = sum(buf) & 255
    buf.append(checksum)
    return bytes(buf)


def decode_payload(buf: bytes) -> dict[str, Any] | None:
    if len(buf) < 16:
        return None
    if buf[0] != PROTOCOL_VERSION:
        return None

    flags = buf[2]
    map_x = _u16(buf[6], buf[7])
    map_y = _u16(buf[8], buf[9])
    map_id = _u16(buf[10], buf[11])
    i = 13
    name, i = _read_str(buf, i)
    zone, i = _read_str(buf, i)
    sub_zone, i = _read_str(buf, i)
    if i >= len(buf):
        return None
    member_count = buf[i]
    i += 1
    members: list[str] = []
    for _ in range(member_count):
        member, i = _read_str(buf, i)
        if member:
            members.append(member)
    realm, i = _read_str(buf, i)
    if i >= len(buf):
        return None
    class_byte = buf[i]
    i += 1
    if i >= len(buf):
        return None
    unfair_byte = buf[i]
    i += 1
    if i >= len(buf):
        return None
    checksum = buf[i]
    if (sum(buf[:i]) & 255) != checksum:
        return None
    if not name:
        return None

    return {
        "seq": buf[1],
        "signedUp": bool(flags & FLAG_SIGNED_UP),
        "inCombat": bool(flags & FLAG_COMBAT),
        "dead": bool(flags & FLAG_DEAD),
        "leader": bool(flags & FLAG_LEADER),
        "ghost": bool(flags & FLAG_GHOST),
        "pvp": bool(flags & FLAG_PVP),
        "pvpDropping": bool(flags & FLAG_PVP_DROPPING),
        "afk": bool(flags & FLAG_AFK),
        "level": buf[3],
        "groupSize": max(1, buf[4]),
        "bracket": buf[5],
        "x": map_x / 65535.0,
        "y": map_y / 65535.0,
        "mapId": map_id,
        "health": buf[12],
        "name": name,
        "zone": zone,
        "subZone": sub_zone,
        "members": members or [name],
        "realm": realm,
        "classId": class_byte,
        "class": class_name(class_byte),
        "unfair": unfair_byte == 1,
    }


def color_close(got: tuple[int, int, int], want: tuple[int, int, int], tol: int = COLOR_TOLERANCE) -> bool:
    return all(abs(got[i] - want[i]) <= tol for i in range(3))


def pixels_to_payload(pixels: list[tuple[int, int, int]]) -> bytes:
    out = bytearray()
    for r, g, b in pixels:
        out.extend((r & 255, g & 255, b & 255))
    return bytes(out)


def format_inbox_line(
    seq: int,
    role: str | None,
    queued: bool | int | str,
    match_id: str | None,
    kills: int,
    deaths: int,
    message: str,
) -> str:
    """Build the live addon return line: seq|role|queued|matchId|kills|deaths|message."""

    queued_flag = "1" if queued in (True, 1, "1", "true", "True") else "0"
    text = (message or "").replace("\n", " ").replace("\r", " ")
    return (
        f"{int(seq)}|{role or ''}|{queued_flag}|{match_id or ''}|"
        f"{int(kills)}|{int(deaths)}|{text}"
    )


def parse_inbox_line(line: str) -> dict[str, Any] | None:
    raw = (line or "").strip()
    if raw.lower().startswith("inbox "):
        raw = raw[6:].strip()
    parts = raw.split("|", 6)
    if len(parts) != 7:
        return None
    seq, role, queued, match_id, kills, deaths, message = parts
    role = role.strip().lower()
    match_id = match_id.strip()
    queued_text = queued.strip().lower()
    try:
        seq_n = int(seq.strip() or 0)
        kills_n = int(kills.strip() or 0)
        deaths_n = int(deaths.strip() or 0)
    except ValueError:
        return None
    return {
        "seq": seq_n,
        "role": role or None,
        "queued": queued_text in ("1", "true"),
        "matchId": match_id or None,
        "kills": kills_n,
        "deaths": deaths_n,
        "message": message,
    }
