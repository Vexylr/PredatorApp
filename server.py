"""Predator matchmaking and hunt relay.

Two parties of the same size (1v1 through 5v5) match only when every
player in the hunt is within 1 level of every other player.
"""

from __future__ import annotations

import json
import math
import socket
import threading
import time
import uuid
from pathlib import Path
from typing import Any
from urllib import error, request

from flask import Flask, jsonify, request as flask_request
from werkzeug.exceptions import HTTPException

from maps import MAPS
from protocol import class_name

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"
DATA_PATH = ROOT / "predator-data.json"
CONFIG: dict[str, Any] = {}

app = Flask(__name__)
lock = threading.Lock()

players: dict[str, dict[str, Any]] = {}
matches: dict[str, dict[str, Any]] = {}
scores: dict[str, dict[str, Any]] = {}
lockouts: dict[str, float] = {}
bans: dict[str, bool] = {}
LOCKOUT_SEC = 300
NOTICE_SEC = 20
FORFEIT_BAN_STREAK = 3
LEADERBOARD_SIZE = 10
MIN_LEVEL = 10
MAX_LEVEL = 90
MAJOR_CITIES = {
    "stormwind city",
    "orgrimmar",
    "darnassus",
    "thunder bluff",
    "ironforge",
    "undercity",
    "the exodar",
    "silvermoon city",
    "shattrath city",
    "dalaran",
    "shrine of two moons",
    "shrine of seven stars",
}
persist_enabled = True

HUNT_FIELDS = (
    "ok",
    "name",
    "signedUp",
    "queued",
    "matchId",
    "role",
    "message",
    "opponentNames",
    "opponentClass",
    "opponentClasses",
    "enablePvp",
    "lockRemaining",
    "opponentZone",
    "direction",
    "sameZone",
    "nearby",
    "yards",
    "kills",
    "deaths",
    "hunts",
    "rank",
    "rating",
    "forfeitStreak",
    "banned",
    "leaderboard",
)


def load_config() -> dict[str, Any]:
    global CONFIG
    try:
        CONFIG = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        if not CONFIG:
            CONFIG = {
                "host": "0.0.0.0",
                "port": 8755,
                "token": "predator-local",
                "telemetryTimeoutSec": 15,
                "nearbyDistance": 40,
            }
    return CONFIG


load_config()


def as_int(value: Any, default: int = 0) -> int:
    try:
        if value is None or value is False or value == "":
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def as_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None or value is False or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def player_key(realm: str, name: str) -> str:
    return f"{(realm or '').strip().lower()}::{(name or '').strip().lower()}"


def party_key(realm: str, members: list[str]) -> str:
    names = sorted({m.strip().lower() for m in members if m and m.strip()})
    return f"{(realm or '').strip().lower()}::{','.join(names)}"


def now() -> float:
    return time.time()


def score_for(key: str) -> dict[str, Any]:
    if key not in scores:
        scores[key] = {
            "kills": 0,
            "deaths": 0,
            "hunts": 0,
            "forfeits": 0,
            "forfeitStreak": 0,
            "banned": False,
            "name": "",
            "realm": "",
            "class": "",
        }
    row = scores[key]
    row.setdefault("kills", 0)
    row.setdefault("deaths", 0)
    row.setdefault("hunts", 0)
    row.setdefault("forfeits", 0)
    row.setdefault("forfeitStreak", 0)
    row.setdefault("banned", False)
    row.setdefault("name", "")
    row.setdefault("realm", "")
    row.setdefault("class", "")
    return row


def save_data() -> None:
    if not persist_enabled:
        return
    payload = {
        "scores": scores,
        "lockouts": lockouts,
        "bans": bans,
    }
    tmp = DATA_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    tmp.replace(DATA_PATH)


def load_data() -> None:
    if not DATA_PATH.exists():
        return
    try:
        payload = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    except Exception:
        return
    loaded_scores = payload.get("scores") or {}
    if isinstance(loaded_scores, dict):
        scores.clear()
        for key, row in loaded_scores.items():
            if isinstance(row, dict):
                scores[str(key)] = dict(row)
                score_for(str(key))
    loaded_lockouts = payload.get("lockouts") or {}
    if isinstance(loaded_lockouts, dict):
        lockouts.clear()
        for key, until in loaded_lockouts.items():
            lockouts[str(key)] = as_float(until)
    loaded_bans = payload.get("bans") or {}
    if isinstance(loaded_bans, dict):
        bans.clear()
        for key, banned in loaded_bans.items():
            if banned:
                bans[str(key)] = True
                score_for(str(key))["banned"] = True


def remember_player(row: dict[str, Any]) -> None:
    stats = score_for(row["key"])
    stats["name"] = str(row.get("name") or stats.get("name") or "")
    stats["realm"] = str(row.get("realm") or stats.get("realm") or "")
    label = pretty_class(row)
    if label:
        stats["class"] = label


def ranked_rows() -> list[dict[str, Any]]:
    rows = []
    for key, stats in scores.items():
        name = str(stats.get("name") or key.split("::")[-1] or key)
        kills = as_int(stats.get("kills"), 0)
        if kills <= 0:
            continue
        rows.append(
            {
                "key": key,
                "name": name,
                "class": str(stats.get("class") or ""),
                "kills": kills,
                "deaths": as_int(stats.get("deaths"), 0),
                "hunts": as_int(stats.get("hunts"), 0),
            }
        )
    rows.sort(key=lambda item: (-item["kills"], item["deaths"], item["name"].lower()))
    for index, item in enumerate(rows, 1):
        item["rank"] = index
    return rows


def leaderboard(limit: int = LEADERBOARD_SIZE) -> list[dict[str, Any]]:
    board = []
    for item in ranked_rows()[: max(1, limit)]:
        board.append(
            {
                "rank": item["rank"],
                "name": item["name"],
                "class": item["class"],
                "kills": item["kills"],
                "deaths": item["deaths"],
            }
        )
    return board


def rank_for(key: str) -> int:
    for item in ranked_rows():
        if item["key"] == key:
            return int(item["rank"])
    return 0


def is_banned(key: str) -> bool:
    return bool(bans.get(key) or score_for(key).get("banned"))


def record_forfeit(key: str) -> None:
    stats = score_for(key)
    stats["forfeits"] = as_int(stats.get("forfeits"), 0) + 1
    stats["forfeitStreak"] = as_int(stats.get("forfeitStreak"), 0) + 1
    if stats["forfeitStreak"] >= FORFEIT_BAN_STREAK:
        stats["banned"] = True
        bans[key] = True
    save_data()


def clear_forfeit_streak(key: str) -> None:
    stats = score_for(key)
    if as_int(stats.get("forfeitStreak"), 0):
        stats["forfeitStreak"] = 0
        save_data()


def prune() -> None:
    timeout = float(CONFIG.get("telemetryTimeoutSec") or 15)
    cutoff = now() - timeout
    dead = [key for key, row in players.items() if row.get("seen", 0) < cutoff]
    for key in dead:
        drop_player(key)


def drop_player(key: str) -> None:
    row = players.get(key)
    if not row:
        return
    match_id = row.get("matchId")
    if match_id and match_id in matches:
        forfeit_match(match_id, key, reason="leave")
    players.pop(key, None)


def living_players() -> list[dict[str, Any]]:
    prune()
    return list(players.values())


def party_members(party: str) -> list[dict[str, Any]]:
    return [row for row in living_players() if row.get("partyKey") == party]


def lock_remaining(key: str) -> int:
    until = float(lockouts.get(key) or 0)
    left = until - now()
    if left <= 0:
        lockouts.pop(key, None)
        return 0
    return int(math.ceil(left))


def pretty_class(row: dict[str, Any] | None) -> str:
    if not row:
        return ""
    return class_name(row.get("class") or row.get("classId")) or ""


def party_ready(rows: list[dict[str, Any]], bracket: int) -> bool:
    if len(rows) != bracket:
        return False
    if any(not row.get("signedUp") for row in rows):
        return False
    if any(row.get("matchId") for row in rows):
        return False
    if any(lock_remaining(row["key"]) > 0 for row in rows):
        return False
    if any(row.get("dead") or row.get("ghost") for row in rows):
        return False
    if any(int(row.get("bracket") or 0) != bracket for row in rows):
        return False
    if any(int(row.get("groupSize") or 0) != bracket for row in rows):
        return False
    if any(int(row.get("level") or 0) < MIN_LEVEL for row in rows):
        return False
    if any(in_major_city(row) for row in rows):
        return False
    names = {row["name"].lower() for row in rows}
    for row in rows:
        reported = {m.lower() for m in row.get("members") or []}
        if reported and reported != names:
            return False
    return True


def in_major_city(row: dict[str, Any]) -> bool:
    for field in ("zone", "subZone"):
        text = " ".join(str(row.get(field) or "").strip().lower().split())
        if text in MAJOR_CITIES:
            return True
    return False


def levels_compatible(a: list[dict[str, Any]], b: list[dict[str, Any]]) -> bool:
    levels = [int(row.get("level") or 0) for row in a + b]
    if not levels or min(levels) < MIN_LEVEL:
        return False
    if any(level >= MAX_LEVEL for level in levels):
        return all(level == MAX_LEVEL for level in levels)
    return max(levels) - min(levels) <= 1


def queued_parties() -> dict[int, list[str]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in living_players():
        if not row.get("signedUp") or row.get("matchId") or is_banned(row["key"]) or lock_remaining(row["key"]) > 0:
            continue
        grouped.setdefault(row["partyKey"], []).append(row)

    by_bracket: dict[int, list[str]] = {i: [] for i in range(1, 6)}
    for key, rows in grouped.items():
        bracket = int(rows[0].get("bracket") or 0)
        if bracket < 1 or bracket > 5:
            continue
        if party_ready(rows, bracket):
            by_bracket[bracket].append(key)
    return by_bracket


def start_match(party_a: str, party_b: str, bracket: int) -> str:
    match_id = uuid.uuid4().hex[:12]
    side_a = party_members(party_a)
    side_b = party_members(party_b)
    hunter_is_a = (int(time.time() * 1000) % 2) == 0
    hunters = side_a if hunter_is_a else side_b
    prey = side_b if hunter_is_a else side_a
    match = {
        "id": match_id,
        "bracket": bracket,
        "started": now(),
        "hunterParty": hunters[0]["partyKey"],
        "preyParty": prey[0]["partyKey"],
        "hunterKeys": [row["key"] for row in hunters],
        "preyKeys": [row["key"] for row in prey],
        "aliveHunter": {row["key"] for row in hunters},
        "alivePrey": {row["key"] for row in prey},
    }
    matches[match_id] = match
    for row in hunters + prey:
        row["matchId"] = match_id
        score_for(row["key"])["hunts"] += 1
    return match_id


def try_match() -> None:
    by_bracket = queued_parties()
    for bracket, parties in by_bracket.items():
        unused = list(parties)
        while len(unused) >= 2:
            left = unused.pop(0)
            left_rows = party_members(left)
            found = None
            for right in unused:
                if levels_compatible(left_rows, party_members(right)):
                    found = right
                    break
            if not found:
                continue
            unused.remove(found)
            start_match(left, found, bracket)


def compass(dx: float, dy: float) -> str:
    # Map x grows east, map y grows south.
    angle = math.degrees(math.atan2(dx, -dy))
    dirs = [
        "north",
        "north east",
        "east",
        "south east",
        "south",
        "south west",
        "west",
        "north west",
    ]
    idx = int((angle + 360.0 + 22.5) % 360.0 // 45.0)
    return dirs[idx]


def valid_map_pos(row: dict[str, Any]) -> bool:
    x = as_float(row.get("x"))
    y = as_float(row.get("y"))
    return not (x <= 0.0 and y <= 0.0)


def map_info(row: dict[str, Any]) -> tuple[str, int, int, float, float, float, float] | None:
    return MAPS.get(as_int(row.get("mapId")))


def world_point(row: dict[str, Any]) -> tuple[int, int, float, float] | None:
    info = map_info(row)
    if not info or not valid_map_pos(row):
        return None
    _name, continent, transform, width, height, ulx, uly = info
    x = as_float(row.get("x"))
    y = as_float(row.get("y"))
    return continent, transform, ulx + x * width, uly - y * height


def track_delta(me: dict[str, Any], target: dict[str, Any]) -> tuple[float, float, float] | None:
    """Return east yards, north yards, and distance. Uses zone size so maps are not treated as squares."""
    if in_same_zone(me, target) and valid_map_pos(me) and valid_map_pos(target):
        info = map_info(me) or map_info(target)
        if info:
            _name, _continent, _transform, width, height, _ulx, _uly = info
            east = (as_float(target.get("x")) - as_float(me.get("x"))) * width
            north = (as_float(me.get("y")) - as_float(target.get("y"))) * height
            return east, north, math.hypot(east, north)
        east = as_float(target.get("x")) - as_float(me.get("x"))
        north = as_float(me.get("y")) - as_float(target.get("y"))
        return east, north, math.hypot(east, north)

    mine = world_point(me)
    theirs = world_point(target)
    if mine and theirs and mine[0] == theirs[0] and mine[1] == theirs[1]:
        east = theirs[2] - mine[2]
        north = theirs[3] - mine[3]
        return east, north, math.hypot(east, north)
    return None


def in_same_zone(a: dict[str, Any], b: dict[str, Any]) -> bool:
    map_a = as_int(a.get("mapId"))
    map_b = as_int(b.get("mapId"))
    if map_a and map_b:
        return map_a == map_b
    zone_a = str(a.get("zone") or "").strip().lower()
    zone_b = str(b.get("zone") or "").strip().lower()
    return bool(zone_a and zone_b and zone_a == zone_b)


def nearest_opponent(me: dict[str, Any], opponents: list[dict[str, Any]]) -> dict[str, Any] | None:
    live = [row for row in opponents if not row.get("dead") and not row.get("ghost")]
    pool = live or opponents
    if not pool:
        return None
    same = [row for row in pool if in_same_zone(me, row)]
    use = same or pool

    def dist(row: dict[str, Any]) -> float:
        delta = track_delta(me, row)
        if delta:
            return delta[2]
        if not in_same_zone(me, row):
            return 9.0
        dx = as_float(row.get("x")) - as_float(me.get("x"))
        dy = as_float(row.get("y")) - as_float(me.get("y"))
        return math.hypot(dx, dy)

    return min(use, key=dist)


def empty_hunt(name: str = "", message: str = "Not signed up.") -> dict[str, Any]:
    return {
        "ok": True,
        "name": name,
        "signedUp": False,
        "queued": False,
        "matchId": None,
        "role": None,
        "message": message,
        "opponentNames": [],
        "opponentClass": "",
        "opponentClasses": [],
        "enablePvp": False,
        "lockRemaining": 0,
        "opponentZone": "",
        "direction": "",
        "sameZone": False,
        "nearby": False,
        "yards": 0,
        "kills": 0,
        "deaths": 0,
        "hunts": 0,
        "rank": 0,
        "rating": 0,
        "forfeitStreak": 0,
        "banned": False,
        "leaderboard": [],
    }


def finalize_hunt(payload: dict[str, Any]) -> dict[str, Any]:
    """Guarantee the hunt payload always carries the fields apps and the addon read."""
    defaults = empty_hunt(str(payload.get("name") or ""), str(payload.get("message") or "Not signed up."))
    for key, value in defaults.items():
        payload.setdefault(key, value)
    if payload.get("opponentZone") is None:
        payload["opponentZone"] = ""
    if payload.get("direction") is None:
        payload["direction"] = ""
    if payload.get("message") is None:
        payload["message"] = ""
    payload["sameZone"] = bool(payload.get("sameZone"))
    payload["nearby"] = bool(payload.get("nearby"))
    payload["yards"] = as_int(payload.get("yards"), 0)
    payload["queued"] = bool(payload.get("queued"))
    payload["signedUp"] = bool(payload.get("signedUp"))
    payload["enablePvp"] = bool(payload.get("enablePvp"))
    payload["lockRemaining"] = as_int(payload.get("lockRemaining"), 0)
    payload["rank"] = as_int(payload.get("rank"), 0)
    payload["rating"] = as_int(payload.get("rating"), 0)
    payload["forfeitStreak"] = as_int(payload.get("forfeitStreak"), 0)
    payload["banned"] = bool(payload.get("banned"))
    if not isinstance(payload.get("leaderboard"), list):
        payload["leaderboard"] = []
    if payload.get("opponentClass") is None:
        payload["opponentClass"] = ""
    if not isinstance(payload.get("opponentClasses"), list):
        payload["opponentClasses"] = []
    return payload


def hunt_view(row: dict[str, Any]) -> dict[str, Any]:
    key = row["key"]
    stats = score_for(key)
    locked = lock_remaining(key)
    banned = is_banned(key)
    level = int(row.get("level") or 0)
    city = in_major_city(row)
    queued = bool(
        row.get("signedUp")
        and not row.get("matchId")
        and not row.get("dead")
        and not row.get("ghost")
        and locked <= 0
        and not banned
        and level >= MIN_LEVEL
        and not city
    )
    base = empty_hunt(row["name"], "Signed up. Waiting for a match." if row.get("signedUp") else "Not signed up.")
    base.update(
        {
            "signedUp": bool(row.get("signedUp")) and not banned,
            "queued": queued,
            "matchId": row.get("matchId"),
            "lockRemaining": locked,
            "kills": stats["kills"],
            "deaths": stats["deaths"],
            "hunts": stats["hunts"],
            "rank": rank_for(key),
            "rating": stats["kills"],
            "forfeitStreak": as_int(stats.get("forfeitStreak"), 0),
            "banned": banned,
            "leaderboard": leaderboard(),
        }
    )
    match_id = row.get("matchId")
    if not match_id or match_id not in matches:
        notice = str(row.get("notice") or "")
        notice_until = float(row.get("noticeUntil") or 0)
        if banned:
            base["message"] = "Banned from Predator."
        elif locked > 0:
            base["message"] = f"Queue locked for {locked}s."
        elif notice and notice_until > now():
            base["message"] = notice
        elif level < MIN_LEVEL:
            base["message"] = "Predator starts at level 10."
        elif city and row.get("signedUp"):
            base["message"] = "Leave the city to be matched."
        elif row.get("signedUp"):
            if queued:
                bracket = int(row.get("bracket") or 1)
                base["message"] = f"Queued for {bracket} v {bracket}."
            elif row.get("dead") or row.get("ghost"):
                base["message"] = "Signed up. Waiting to rematch."
            else:
                base["message"] = "Signed up. Waiting for a match."
        return finalize_hunt(base)

    match = matches[match_id]
    hunter = key in match["hunterKeys"]
    their_side = match["preyKeys"] if hunter else match["hunterKeys"]
    opponents = [players[k] for k in their_side if k in players]
    target = nearest_opponent(row, opponents)
    role = "hunter" if hunter else "prey"
    classes = [pretty_class(p) for p in opponents if pretty_class(p)]
    base["role"] = role
    base["queued"] = False
    base["enablePvp"] = True
    base["opponentNames"] = [p["name"] for p in opponents]
    base["opponentClasses"] = classes
    base["opponentClass"] = pretty_class(target) if target else (classes[0] if classes else "")
    base["bracket"] = match["bracket"]

    if not target:
        label = base["opponentClass"]
        if label:
            base["message"] = f"Matched with {article_for(label)} {label}."
        else:
            base["message"] = "Your prey is lost." if hunter else "You're being hunted."
        return finalize_hunt(base)

    same_zone = in_same_zone(row, target)
    base["sameZone"] = same_zone
    base["opponentZone"] = target.get("zone") or "unknown"
    nearby_cut = float(CONFIG.get("nearbyYards") or CONFIG.get("nearbyDistance") or 40)
    if nearby_cut < 1:
        nearby_cut = 40
    delta = track_delta(row, target)
    yards = int(round(delta[2])) if delta else 0
    base["yards"] = yards

    def tracked_message(kind: str) -> str:
        if not delta:
            if hunter:
                return f"Your prey is {base['opponentZone']}"
            if target.get("zone"):
                return f"You're being hunted. Hunter is in {target.get('zone')}"
            return "You're being hunted"
        east, north, dist = delta
        if dist <= nearby_cut:
            base["nearby"] = True
            base["direction"] = "nearby"
            if yards > 0:
                return f"Your {kind} is nearby, {yards} yards"
            return f"Your {kind} is nearby"
        direction = compass(east, -north)
        base["direction"] = direction
        if yards > 0:
            return f"Your {kind} is {yards} yards {direction}"
        return f"Your {kind} is {direction}"

    if not same_zone:
        base["yards"] = 0
        base["direction"] = ""
        if hunter:
            base["message"] = f"Your prey is {base['opponentZone']}"
        else:
            base["message"] = "You're being hunted"
        return finalize_hunt(base)

    base["message"] = tracked_message("prey" if hunter else "hunter")
    return finalize_hunt(base)


def article_for(label: str) -> str:
    return "an" if label[:1].lower() in "aeiou" else "a"


def forfeit_reason_text(reason: str) -> str:
    if reason == "afk":
        return "went AFK"
    if reason == "leave":
        return "left the hunt"
    if reason == "pvp":
        return "turned off PvP"
    return "forfeited"


def forfeit_match(match_id: str, forfeiter_key: str, reason: str = "forfeit") -> dict[str, Any]:
    match = matches.get(match_id)
    if not match:
        return {"ok": False, "error": "no match"}
    forfeiter = players.get(forfeiter_key) or {}
    remember_player(forfeiter if forfeiter else {"key": forfeiter_key})
    label = pretty_class(forfeiter)
    record_forfeit(forfeiter_key)
    banned = is_banned(forfeiter_key)
    if not banned:
        lockouts[forfeiter_key] = now() + LOCKOUT_SEC
    result = end_match(match_id, winner_side=None, reason="forfeit", rematch=False)
    action = forfeit_reason_text(reason)
    for key in match["hunterKeys"] + match["preyKeys"]:
        row = players.get(key)
        if not row:
            continue
        if key == forfeiter_key:
            row["signedUp"] = False
            if banned:
                row["notice"] = "Banned from Predator."
            else:
                row["notice"] = f"You {action}. Queue locked for {LOCKOUT_SEC}s."
        elif label:
            row["notice"] = f"The {label} {action}."
        else:
            row["notice"] = f"Your opponent {action}."
        row["noticeUntil"] = now() + NOTICE_SEC
    save_data()
    try_match()
    return result


def end_match(match_id: str, winner_side: str | None, reason: str, rematch: bool = True) -> dict[str, Any]:
    match = matches.pop(match_id, None)
    if not match:
        return {"ok": False, "error": "no match"}

    winners = match["hunterKeys"] if winner_side == "hunter" else match["preyKeys"] if winner_side == "prey" else []
    losers = match["preyKeys"] if winner_side == "hunter" else match["hunterKeys"] if winner_side == "prey" else []
    if reason != "unfair":
        for key in winners:
            score_for(key)["kills"] += 1
            clear_forfeit_streak(key)
        for key in losers:
            score_for(key)["deaths"] += 1
            clear_forfeit_streak(key)
    save_data()
    for key in match["hunterKeys"] + match["preyKeys"]:
        row = players.get(key)
        if not row:
            continue
        if reason == "unfair":
            row["notice"] = "Not a FairFight."
        elif reason == "fair" and key in winners:
            row["notice"] = "FairFight. You won."
        elif reason == "fair" and key in losers:
            row["notice"] = "FairFight. You lost."
        else:
            continue
        row["noticeUntil"] = now() + NOTICE_SEC

    for key in match["hunterKeys"] + match["preyKeys"]:
        row = players.get(key)
        if row:
            row["matchId"] = None
            row["lastResult"] = {
                "reason": reason,
                "won": key in winners,
                "lost": key in losers,
            }
    if rematch:
        try_match()
    return {"ok": True, "matchId": match_id, "reason": reason, "winnerSide": winner_side}


def require_token() -> bool:
    token = CONFIG.get("token") or ""
    if not token:
        return True
    got = flask_request.headers.get("X-Predator-Token") or flask_request.args.get("token") or ""
    if flask_request.is_json:
        body = flask_request.get_json(silent=True) or {}
        got = got or body.get("token") or ""
    return got == token


def health_ok(port: int) -> bool:
    try:
        with request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1.5) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            return bool(payload.get("ok"))
    except (error.URLError, TimeoutError, json.JSONDecodeError, OSError, ValueError):
        return False


def port_bound(port: int) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0
    finally:
        sock.close()


@app.before_request
def _auth() -> Any:
    load_config()
    if flask_request.path in ("/health", "/"):
        return None
    if not require_token():
        return jsonify({"ok": False, "error": "bad token"}), 401
    return None


@app.errorhandler(Exception)
def _errors(exc: Exception) -> Any:
    if isinstance(exc, HTTPException):
        return jsonify({"ok": False, "error": exc.description}), exc.code
    return jsonify({"ok": False, "error": "server error"}), 500


load_data()


@app.get("/")
@app.get("/health")
def health() -> Any:
    with lock:
        prune()
        return jsonify(
            {
                "ok": True,
                "players": len(players),
                "matches": len(matches),
                "queued": {str(k): len(v) for k, v in queued_parties().items()},
            }
        )


@app.post("/telemetry")
def telemetry() -> Any:
    body = flask_request.get_json(force=True, silent=True) or {}
    name = str(body.get("name") or "").strip()
    realm = str(body.get("realm") or "").strip()
    if not name:
        payload = finalize_hunt(empty_hunt("", "name required"))
        payload["ok"] = False
        payload["error"] = "name required"
        return jsonify(payload), 400

    members = [str(m).strip() for m in (body.get("members") or [name]) if str(m).strip()]
    if name not in members:
        members.append(name)

    group_size = max(1, min(5, as_int(body.get("groupSize"), 1)))
    bracket = as_int(body.get("bracket"), 0)
    if bracket < 0 or bracket > 5:
        bracket = 0

    key = player_key(realm, name)
    with lock:
        row = players.get(key) or {"key": key, "matchId": None}
        map_id = as_int(body.get("mapId"), 0)
        x = as_float(body.get("x"), 0.0)
        y = as_float(body.get("y"), 0.0)
        if x <= 0.0 and y <= 0.0 and valid_map_pos(row) and as_int(row.get("mapId")) == map_id:
            x = as_float(row.get("x"))
            y = as_float(row.get("y"))
        row.update(
            {
                "key": key,
                "name": name,
                "realm": realm,
                "level": as_int(body.get("level"), 0),
                "groupSize": group_size,
                "bracket": bracket,
                "signedUp": bool(body.get("signedUp")),
                "leader": bool(body.get("leader")),
                "inCombat": bool(body.get("inCombat")),
                "dead": bool(body.get("dead")),
                "ghost": bool(body.get("ghost")),
                "class": class_name(body.get("class") or body.get("classId")) or str(body.get("class") or ""),
                "classId": as_int(body.get("classId"), 0),
                "pvp": bool(body.get("pvp")),
                "pvpDropping": bool(body.get("pvpDropping")),
                "afk": bool(body.get("afk")),
                "unfair": bool(row.get("unfair")) or bool(body.get("unfair")),
                "health": as_int(body.get("health"), 0),
                "zone": str(body.get("zone") or ""),
                "subZone": str(body.get("subZone") or ""),
                "mapId": map_id,
                "x": x,
                "y": y,
                "members": members,
                "partyKey": party_key(realm, members),
                "seen": now(),
            }
        )
        if int(row.get("level") or 0) < MIN_LEVEL:
            row["signedUp"] = False
        if not row.get("matchId"):
            row["unfair"] = False
        elif body.get("unfair"):
            row["unfair"] = True
        players[key] = row
        remember_player(row)
        if is_banned(key):
            row["signedUp"] = False
            match_id = row.get("matchId")
            if match_id and match_id in matches:
                forfeit_match(match_id, key, reason="forfeit")
        elif row.get("matchId") and row.get("matchId") in matches:
            match_id = row.get("matchId")
            if row.get("afk"):
                forfeit_match(match_id, key, reason="afk")
            elif row.get("pvpDropping"):
                forfeit_match(match_id, key, reason="pvp")
            elif not row.get("signedUp"):
                forfeit_match(match_id, key, reason="leave")
        if row.get("dead") or row.get("ghost"):
            match_id = row.get("matchId")
            if match_id and match_id in matches:
                match = matches[match_id]
                if key in match["aliveHunter"]:
                    match["aliveHunter"].discard(key)
                if key in match["alivePrey"]:
                    match["alivePrey"].discard(key)
                solo = int(match.get("bracket") or 1) == 1
                unfair = solo and any(
                    (players.get(k) or {}).get("unfair") for k in match["hunterKeys"] + match["preyKeys"]
                )
                if not match["aliveHunter"]:
                    if unfair:
                        end_match(match_id, None, "unfair")
                    elif solo:
                        end_match(match_id, "prey", "fair")
                    else:
                        end_match(match_id, "prey", "wipe")
                elif not match["alivePrey"]:
                    if unfair:
                        end_match(match_id, None, "unfair")
                    elif solo:
                        end_match(match_id, "hunter", "fair")
                    else:
                        end_match(match_id, "hunter", "wipe")
        try_match()
        current = players.get(key) or row
        return jsonify(finalize_hunt(hunt_view(current)))


@app.get("/hunt")
def hunt() -> Any:
    name = str(flask_request.args.get("name") or "").strip()
    realm = str(flask_request.args.get("realm") or "").strip()
    key = player_key(realm, name)
    with lock:
        row = players.get(key)
        if not row:
            payload = finalize_hunt(empty_hunt(name, "unknown player"))
            payload["ok"] = False
            payload["error"] = "unknown player"
            return jsonify(payload), 404
        return jsonify(finalize_hunt(hunt_view(row)))


@app.post("/result")
def result() -> Any:
    body = flask_request.get_json(force=True, silent=True) or {}
    name = str(body.get("name") or "").strip()
    realm = str(body.get("realm") or "").strip()
    outcome = str(body.get("outcome") or "").strip().lower()
    key = player_key(realm, name)
    with lock:
        row = players.get(key)
        if not row or not row.get("matchId"):
            return jsonify({"ok": False, "error": "not in a hunt"}), 400
        match = matches.get(row["matchId"])
        if not match:
            return jsonify({"ok": False, "error": "match gone"}), 400
        hunter = key in match["hunterKeys"]
        solo = int(match.get("bracket") or 1) == 1
        unfair = outcome == "unfair" or (solo and (row.get("unfair") or body.get("unfair")))
        if unfair and solo:
            return jsonify(end_match(match["id"], None, "unfair"))
        if outcome == "win":
            winner = "hunter" if hunter else "prey"
        elif outcome == "loss":
            winner = "prey" if hunter else "hunter"
        else:
            return jsonify({"ok": False, "error": "outcome must be win or loss"}), 400
        reason = "fair" if solo else outcome
        return jsonify(end_match(match["id"], winner, reason))


@app.get("/state")
def state() -> Any:
    with lock:
        prune()
        return jsonify(
            {
                "ok": True,
                "players": list(players.values()),
                "matches": [
                    {
                        **{k: v for k, v in match.items() if k not in ("aliveHunter", "alivePrey")},
                        "aliveHunter": sorted(match["aliveHunter"]),
                        "alivePrey": sorted(match["alivePrey"]),
                    }
                    for match in matches.values()
                ],
                "scores": scores,
                "bans": bans,
                "leaderboard": leaderboard(),
            }
        )


@app.get("/leaderboard")
def leaderboard_view() -> Any:
    with lock:
        return jsonify({"ok": True, "leaderboard": leaderboard()})


def main() -> None:
    load_config()
    load_data()
    host = str(CONFIG.get("host") or "0.0.0.0")
    port = as_int(CONFIG.get("port"), 8755)
    if health_ok(port):
        print(f"Predator server already healthy on http://127.0.0.1:{port}", flush=True)
        return
    if port_bound(port):
        print(f"Port {port} is in use but /health did not succeed.", flush=True)
        raise SystemExit(1)

    print(f"Predator server on {host}:{port}", flush=True)
    print(f"Local clients: http://127.0.0.1:{port}", flush=True)
    try:
        from waitress import serve

        serve(app, host=host, port=port, threads=8, ident="Predator")
    except ImportError:
        app.run(host=host, port=port, threaded=True, use_reloader=False, debug=False)


if __name__ == "__main__":
    main()
