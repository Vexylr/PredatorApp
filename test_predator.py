from protocol import decode_payload, pack_preview, pixels_to_payload
from server import (
    FORFEIT_BAN_STREAK,
    app,
    bans,
    compass,
    hunt_view,
    levels_compatible,
    lockouts,
    matches,
    players,
    scores,
)
import server as predator_server

HUNT_KEYS = (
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
)
TOKEN = {"X-Predator-Token": "predator-local"}


def _sample_state(**overrides):
    state = {
        "seq": 9,
        "signedUp": True,
        "inCombat": False,
        "dead": False,
        "leader": True,
        "ghost": False,
        "level": 90,
        "groupSize": 1,
        "bracket": 1,
        "x": 0.42,
        "y": 0.67,
        "mapId": 4,
        "health": 88,
        "name": "Torment",
        "zone": "Durotar",
        "subZone": "Razor Hill",
        "members": ["Torment"],
        "realm": "Stormstout",
        "class": "Warrior",
        "pvp": False,
        "pvpDropping": False,
        "afk": False,
    }
    if "playerClass" in overrides:
        overrides = dict(overrides)
        state["class"] = overrides.pop("playerClass")
    state.update(overrides)
    return state


def test_roundtrip() -> None:
    state = _sample_state()
    decoded = decode_payload(pack_preview(state))
    assert decoded is not None
    assert decoded["name"] == "Torment"
    assert decoded["zone"] == "Durotar"
    assert decoded["level"] == 90
    assert decoded["signedUp"] is True
    assert decoded["class"] == "Warrior"
    assert decoded["pvp"] is False
    assert abs(decoded["x"] - 0.42) < 0.001
    assert abs(decoded["y"] - 0.67) < 0.001


def test_roundtrip_flags_and_party() -> None:
    state = _sample_state(
        seq=41,
        signedUp=True,
        inCombat=True,
        dead=False,
        leader=False,
        ghost=True,
        level=29,
        groupSize=2,
        bracket=2,
        health=77,
        name="Noble",
        zone="Northern Barrens",
        subZone="The Mor'shan Rampart",
        members=["Noble", "Partner"],
        realm="Stormstout",
        playerClass="Mage",
        pvp=True,
        pvpDropping=True,
        afk=True,
        unfair=True,
        mapId=11,
        x=0.4232,
        y=0.1483,
    )
    decoded = decode_payload(pack_preview(state))
    assert decoded is not None
    assert decoded["seq"] == 41
    assert decoded["signedUp"] is True
    assert decoded["inCombat"] is True
    assert decoded["dead"] is False
    assert decoded["leader"] is False
    assert decoded["ghost"] is True
    assert decoded["level"] == 29
    assert decoded["groupSize"] == 2
    assert decoded["bracket"] == 2
    assert decoded["health"] == 77
    assert decoded["name"] == "Noble"
    assert decoded["zone"] == "Northern Barrens"
    assert decoded["subZone"] == "The Mor'shan Rampart"
    assert decoded["members"] == ["Noble", "Partner"]
    assert decoded["realm"] == "Stormstout"
    assert decoded["class"] == "Mage"
    assert decoded["pvp"] is True
    assert decoded["pvpDropping"] is True
    assert decoded["afk"] is True
    assert decoded["unfair"] is True
    assert decoded["mapId"] == 11
    assert abs(decoded["x"] - 0.4232) < 0.001
    assert abs(decoded["y"] - 0.1483) < 0.001


def test_roundtrip_pixels() -> None:
    payload = pack_preview(_sample_state())
    padded = payload + b"\x00" * ((3 - (len(payload) % 3)) % 3)
    pixels = [(padded[i], padded[i + 1], padded[i + 2]) for i in range(0, len(padded), 3)]
    decoded = decode_payload(pixels_to_payload(pixels)[: len(payload)])
    assert decoded is not None
    assert decoded["name"] == "Torment"
    assert decoded["realm"] == "Stormstout"


def test_roundtrip_rejects_bad_payload() -> None:
    payload = bytearray(pack_preview(_sample_state()))
    payload[-1] = (payload[-1] + 1) & 255
    assert decode_payload(bytes(payload)) is None
    assert decode_payload(b"short") is None
    broken = bytearray(pack_preview(_sample_state()))
    broken[0] = 99
    assert decode_payload(bytes(broken)) is None


def test_compass() -> None:
    assert compass(0, -1) == "north"
    assert compass(1, 0) == "east"
    assert compass(0, 1) == "south"
    assert compass(-1, 0) == "west"
    assert compass(1, 1) == "south east"


def test_levels() -> None:
    assert not levels_compatible([{"level": 90}], [{"level": 89}])
    assert levels_compatible([{"level": 90}], [{"level": 90}])
    assert levels_compatible([{"level": 30}], [{"level": 29}])
    assert not levels_compatible([{"level": 90}], [{"level": 50}])
    assert not levels_compatible([{"level": 10}], [{"level": 9}])
    assert not levels_compatible([{"level": 90}, {"level": 90}], [{"level": 90}, {"level": 89}])


def test_levels_edges() -> None:
    assert levels_compatible([{"level": 90}], [{"level": 90}])
    assert not levels_compatible([{"level": 90}], [{"level": 89}])
    assert not levels_compatible([{"level": 90}], [{"level": 91}])
    assert levels_compatible([{"level": 89}, {"level": 88}], [{"level": 89}, {"level": 89}])
    assert not levels_compatible([{"level": 90}, {"level": 90}], [{"level": 89}, {"level": 90}])
    assert not levels_compatible([], [])
    assert not levels_compatible([{"level": 0}], [{"level": 0}])
    assert not levels_compatible([{"level": 9}], [{"level": 10}])
    assert not levels_compatible([{"level": 90}], [{"level": 0}])


def _reset_server() -> None:
    predator_server.persist_enabled = False
    players.clear()
    matches.clear()
    scores.clear()
    lockouts.clear()
    bans.clear()


def _assert_hunt_payload(payload: dict) -> None:
    missing = [key for key in HUNT_KEYS if key not in payload]
    assert not missing, f"hunt payload missing {missing}: {payload}"
    assert payload["opponentZone"] is not None
    assert payload["direction"] is not None
    assert payload["message"] is not None
    assert "role" in payload
    assert "queued" in payload
    assert "matchId" in payload
    assert "sameZone" in payload
    assert "nearby" in payload


def _post(client, **fields):
    name = fields["name"]
    body = {
        "realm": "Stormstout",
        "signedUp": True,
        "bracket": 1,
        "groupSize": 1,
        "health": 80,
        "dead": False,
        "ghost": False,
        "members": [name],
        "mapId": 4,
        "x": 0.4,
        "y": 0.4,
        "zone": "Durotar",
        "level": 90,
        "class": "Warrior",
        "pvp": True,
        "pvpDropping": False,
    }
    if "playerClass" in fields:
        fields = dict(fields)
        body["class"] = fields.pop("playerClass")
    body.update(fields)
    response = client.post("/telemetry", json=body, headers=TOKEN)
    payload = response.get_json()
    _assert_hunt_payload(payload)
    return response.status_code, payload


def _hunt(client, name: str) -> dict:
    response = client.get(f"/hunt?name={name}&realm=Stormstout", headers=TOKEN)
    payload = response.get_json()
    _assert_hunt_payload(payload)
    return payload


def test_health_needs_no_token() -> None:
    client = app.test_client()
    response = client.get("/health")
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["ok"] is True


def test_telemetry_requires_token_and_returns_hunt_fields() -> None:
    _reset_server()
    client = app.test_client()
    denied = client.post("/telemetry", json={"name": "Alpha", "realm": "Stormstout"})
    assert denied.status_code == 401
    status, payload = _post(client, name="Alpha", signedUp=False, bracket=0)
    assert status == 200
    assert payload["signedUp"] is False
    assert payload["queued"] is False
    assert payload["matchId"] is None
    assert payload["role"] is None
    view = hunt_view(players[next(iter(players))])
    _assert_hunt_payload(view)


def test_level_90_vs_50_unmatched() -> None:
    _reset_server()
    client = app.test_client()
    _post(client, name="Alpha", level=90)
    _post(client, name="Bravo", level=50)
    alpha = _hunt(client, "Alpha")
    bravo = _hunt(client, "Bravo")
    assert alpha["matchId"] is None
    assert bravo["matchId"] is None
    assert alpha["queued"] is True
    assert bravo["queued"] is True
    assert not levels_compatible([{"level": 90}], [{"level": 50}])


def test_level_90_vs_89_matched_and_hunt_messages() -> None:
    _reset_server()
    client = app.test_client()
    _post(client, name="Alpha", level=30, zone="Northern Barrens", mapId=11, x=0.40, y=0.40, playerClass="Mage")
    _post(client, name="Bravo", level=29, zone="Durotar", mapId=4, x=0.55, y=0.55, playerClass="Warrior")
    alpha = _hunt(client, "Alpha")
    bravo = _hunt(client, "Bravo")
    assert alpha["matchId"]
    assert alpha["matchId"] == bravo["matchId"]
    assert {alpha["role"], bravo["role"]} == {"hunter", "prey"}
    hunter = alpha if alpha["role"] == "hunter" else bravo
    prey = bravo if hunter is alpha else alpha
    assert hunter["queued"] is False
    assert prey["queued"] is False
    assert hunter["sameZone"] is False
    assert prey["sameZone"] is False
    assert hunter["yards"] == 0
    assert hunter["direction"] == ""
    assert hunter["message"] == f"Your prey is {hunter['opponentZone']}"
    assert prey["message"] == "You're being hunted"
    assert prey["opponentZone"]
    assert hunter["opponentZone"]
    assert hunter["enablePvp"] is True
    assert prey["enablePvp"] is True
    assert hunter["opponentClass"] in {"Mage", "Warrior"}
    assert prey["opponentClass"] in {"Mage", "Warrior"}
    assert hunter["opponentClass"] != prey["opponentClass"]
    assert "Alpha" not in hunter["message"]
    assert "Bravo" not in hunter["message"]
    assert "Alpha" not in prey["message"]
    assert "Bravo" not in prey["message"]
    assert levels_compatible([{"level": 30}], [{"level": 29}])

    hunter_name = hunter["name"]
    prey_name = prey["name"]
    hunter_level = 30 if hunter_name == "Alpha" else 29
    prey_level = 29 if prey_name == "Bravo" else 30
    _post(client, name=hunter_name, level=hunter_level, zone="Durotar", mapId=4, x=0.40, y=0.40)
    _post(client, name=prey_name, level=prey_level, zone="Durotar", mapId=4, x=0.55, y=0.55)
    hunter = _hunt(client, hunter_name)
    prey = _hunt(client, prey_name)
    assert hunter["sameZone"] is True
    assert prey["sameZone"] is True
    assert hunter["nearby"] is False
    assert prey["nearby"] is False
    assert hunter["direction"]
    assert prey["direction"]
    assert hunter["yards"] > 40
    assert prey["yards"] > 40
    assert hunter["message"] == f"Your prey is {hunter['yards']} yards {hunter['direction']}"
    assert prey["message"] == f"Your hunter is {prey['yards']} yards {prey['direction']}"

    _post(client, name=hunter_name, level=hunter_level, zone="Durotar", mapId=4, x=0.500, y=0.500)
    _post(client, name=prey_name, level=prey_level, zone="Durotar", mapId=4, x=0.502, y=0.502)
    hunter = _hunt(client, hunter_name)
    prey = _hunt(client, prey_name)
    assert hunter["nearby"] is True
    assert prey["nearby"] is True
    assert hunter["message"].startswith("Your prey is nearby")
    assert prey["message"].startswith("Your hunter is nearby")
    assert hunter["direction"] == "nearby"
    assert prey["direction"] == "nearby"
    assert hunter["yards"] < 40
    assert prey["yards"] < 40


def test_kill_ends_hunt_and_signed_up_players_rematch() -> None:
    _reset_server()
    client = app.test_client()
    _post(client, name="Alpha", level=90, zone="Durotar", mapId=4, x=0.40, y=0.40)
    _post(client, name="Bravo", level=90, zone="Durotar", mapId=4, x=0.55, y=0.55)
    alpha = _hunt(client, "Alpha")
    bravo = _hunt(client, "Bravo")
    match_id = alpha["matchId"]
    assert match_id and match_id == bravo["matchId"]
    prey_name = "Alpha" if alpha["role"] == "prey" else "Bravo"
    hunter_name = "Bravo" if prey_name == "Alpha" else "Alpha"
    prey_level = 90
    hunter_level = 90

    _post(
        client,
        name=prey_name,
        level=prey_level,
        zone="Durotar",
        mapId=4,
        x=0.55,
        y=0.55,
        dead=True,
        health=0,
    )
    prey = _hunt(client, prey_name)
    hunter = _hunt(client, hunter_name)
    assert prey["matchId"] is None
    assert hunter["matchId"] is None
    assert prey["queued"] is False
    assert hunter["queued"] is True

    _post(client, name=prey_name, level=prey_level, zone="Durotar", mapId=4, x=0.55, y=0.55)
    _post(client, name=hunter_name, level=hunter_level, zone="Durotar", mapId=4, x=0.40, y=0.40)
    alpha = _hunt(client, "Alpha")
    bravo = _hunt(client, "Bravo")
    assert alpha["matchId"]
    assert alpha["matchId"] == bravo["matchId"]
    assert alpha["matchId"] != match_id


def test_pvp_off_forfeits_and_locks_queue() -> None:
    _reset_server()
    client = app.test_client()
    _post(client, name="Alpha", level=90, playerClass="Mage")
    _post(client, name="Bravo", level=90, playerClass="Warrior")
    alpha = _hunt(client, "Alpha")
    bravo = _hunt(client, "Bravo")
    assert alpha["matchId"] and alpha["matchId"] == bravo["matchId"]
    assert alpha["opponentClass"] == "Warrior"
    assert bravo["opponentClass"] == "Mage"

    _post(client, name="Alpha", level=90, playerClass="Mage", pvp=True, pvpDropping=True)
    alpha = _hunt(client, "Alpha")
    bravo = _hunt(client, "Bravo")
    assert alpha["matchId"] is None
    assert bravo["matchId"] is None
    assert alpha["queued"] is False
    assert alpha["lockRemaining"] > 0
    assert "Queue locked" in alpha["message"]
    assert bravo["message"] == "The Mage turned off PvP."
    assert "Alpha" not in bravo["message"]
    assert alpha["forfeitStreak"] == 1

    _post(client, name="Alpha", level=90, playerClass="Mage", pvp=True, pvpDropping=False)
    _post(client, name="Bravo", level=90, playerClass="Warrior")
    assert _hunt(client, "Alpha")["matchId"] is None
    assert _hunt(client, "Bravo")["matchId"] is None


def test_afk_and_leave_forfeit_the_hunt() -> None:
    _reset_server()
    client = app.test_client()
    _post(client, name="Alpha", level=90, playerClass="Mage")
    _post(client, name="Bravo", level=90, playerClass="Warrior")
    assert _hunt(client, "Alpha")["matchId"]
    _post(client, name="Alpha", level=90, playerClass="Mage", afk=True)
    alpha = _hunt(client, "Alpha")
    bravo = _hunt(client, "Bravo")
    assert alpha["matchId"] is None
    assert bravo["matchId"] is None
    assert alpha["forfeitStreak"] == 1
    assert "AFK" in alpha["message"] or "Queue locked" in alpha["message"]
    assert bravo["message"] == "The Mage went AFK."

    lockouts.clear()
    _post(client, name="Alpha", level=90, playerClass="Mage", signedUp=True)
    _post(client, name="Bravo", level=90, playerClass="Warrior")
    assert _hunt(client, "Alpha")["matchId"]
    _post(client, name="Alpha", level=90, playerClass="Mage", signedUp=False)
    alpha = _hunt(client, "Alpha")
    bravo = _hunt(client, "Bravo")
    assert alpha["matchId"] is None
    assert bravo["message"] == "The Mage left the hunt."
    assert alpha["forfeitStreak"] == 2


def test_three_forfeits_in_a_row_ban_from_predator() -> None:
    _reset_server()
    client = app.test_client()
    for _ in range(FORFEIT_BAN_STREAK):
        lockouts.clear()
        _post(client, name="Alpha", level=90, playerClass="Mage", signedUp=True, afk=False)
        _post(client, name="Bravo", level=90, playerClass="Warrior", signedUp=True)
        assert _hunt(client, "Alpha")["matchId"]
        _post(client, name="Alpha", level=90, playerClass="Mage", signedUp=True, afk=True)
    alpha = _hunt(client, "Alpha")
    assert alpha["banned"] is True
    assert alpha["queued"] is False
    assert "Banned" in alpha["message"]
    _post(client, name="Alpha", level=90, playerClass="Mage", signedUp=True, afk=False)
    _post(client, name="Bravo", level=90, playerClass="Warrior", signedUp=True)
    assert _hunt(client, "Alpha")["matchId"] is None
    assert _hunt(client, "Alpha")["banned"] is True


def test_kills_raise_rank_and_leaderboard() -> None:
    _reset_server()
    client = app.test_client()
    _post(client, name="Alpha", level=90, playerClass="Mage")
    _post(client, name="Bravo", level=90, playerClass="Warrior")
    alpha = _hunt(client, "Alpha")
    prey_name = "Alpha" if alpha["role"] == "prey" else "Bravo"
    hunter_name = "Bravo" if prey_name == "Alpha" else "Alpha"
    prey_class = "Mage" if prey_name == "Alpha" else "Warrior"
    hunter_class = "Warrior" if hunter_name == "Bravo" else "Mage"
    _post(client, name=prey_name, level=90, playerClass=prey_class, dead=True, health=0)
    hunter = _hunt(client, hunter_name)
    prey = _hunt(client, prey_name)
    assert hunter["kills"] == 1
    assert hunter["rating"] == 1
    assert hunter["rank"] == 1
    assert prey["deaths"] == 1
    board = hunter["leaderboard"]
    assert board
    assert board[0]["name"] == hunter_name
    assert board[0]["kills"] == 1
    response = client.get("/leaderboard", headers=TOKEN)
    assert response.status_code == 200
    assert response.get_json()["leaderboard"][0]["name"] == hunter_name


def test_level_90s_queue_separately() -> None:
    _reset_server()
    client = app.test_client()
    _post(client, name="Alpha", level=90, zone="Durotar", mapId=4)
    _post(client, name="Bravo", level=89, zone="Durotar", mapId=4)
    assert _hunt(client, "Alpha")["matchId"] is None
    assert _hunt(client, "Bravo")["matchId"] is None
    _post(client, name="Bravo", level=90, zone="Durotar", mapId=4)
    assert _hunt(client, "Alpha")["matchId"]


def test_level_10_minimum_and_major_cities() -> None:
    _reset_server()
    client = app.test_client()
    _post(client, name="Alpha", level=9, zone="Durotar", mapId=4)
    _post(client, name="Bravo", level=10, zone="Durotar", mapId=4)
    alpha = _hunt(client, "Alpha")
    assert alpha["matchId"] is None
    assert alpha["queued"] is False
    assert alpha["message"] == "Predator starts at level 10."
    assert _hunt(client, "Bravo")["matchId"] is None

    _post(client, name="Alpha", level=30, zone="Orgrimmar", mapId=321)
    _post(client, name="Bravo", level=30, zone="Durotar", mapId=4)
    assert _hunt(client, "Alpha")["matchId"] is None
    assert _hunt(client, "Alpha")["message"] == "Leave the city to be matched."
    assert _hunt(client, "Bravo")["matchId"] is None
    _post(client, name="Alpha", level=30, zone="Durotar", mapId=4)
    assert _hunt(client, "Alpha")["matchId"]


def test_unfair_solo_kill_does_not_rank() -> None:
    _reset_server()
    client = app.test_client()
    _post(client, name="Alpha", level=30, zone="Durotar", mapId=4, x=0.40, y=0.40)
    _post(client, name="Bravo", level=30, zone="Durotar", mapId=4, x=0.55, y=0.55)
    alpha = _hunt(client, "Alpha")
    prey_name = "Alpha" if alpha["role"] == "prey" else "Bravo"
    hunter_name = "Bravo" if prey_name == "Alpha" else "Alpha"
    _post(client, name=hunter_name, level=30, zone="Durotar", mapId=4, x=0.40, y=0.40, unfair=True)
    _post(client, name=prey_name, level=30, zone="Durotar", mapId=4, x=0.55, y=0.55, dead=True, health=0, unfair=True)
    hunter = _hunt(client, hunter_name)
    prey = _hunt(client, prey_name)
    assert hunter["matchId"] is None
    assert hunter["kills"] == 0
    assert prey["deaths"] == 0
    assert hunter["message"] == "Not a FairFight."
    assert prey["message"] == "Not a FairFight."


def test_same_bracket_and_group_size_required() -> None:
    _reset_server()
    client = app.test_client()
    _post(client, name="Alpha", level=90, bracket=1, groupSize=1)
    _post(
        client,
        name="Bravo",
        level=90,
        bracket=2,
        groupSize=2,
        members=["Bravo", "Buddy"],
    )
    assert _hunt(client, "Alpha")["matchId"] is None
    assert _hunt(client, "Bravo")["matchId"] is None


if __name__ == "__main__":
    test_roundtrip()
    test_roundtrip_flags_and_party()
    test_roundtrip_pixels()
    test_roundtrip_rejects_bad_payload()
    test_compass()
    test_levels()
    test_levels_edges()
    test_health_needs_no_token()
    test_telemetry_requires_token_and_returns_hunt_fields()
    test_level_90_vs_50_unmatched()
    test_level_90s_queue_separately()
    test_level_10_minimum_and_major_cities()
    test_unfair_solo_kill_does_not_rank()
    test_level_90_vs_89_matched_and_hunt_messages()
    test_kill_ends_hunt_and_signed_up_players_rematch()
    test_pvp_off_forfeits_and_locks_queue()
    test_afk_and_leave_forfeit_the_hunt()
    test_three_forfeits_in_a_row_ban_from_predator()
    test_kills_raise_rank_and_leaderboard()
    test_same_bracket_and_group_size_required()
    print("ok")
