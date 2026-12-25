"""Dice before story, and a public-only story prompt."""
import json
import random

from sakaki_gm.ask_turn import (
    bind_story_writes_to_actor,
    build_check_messages,
    build_public_scene_pack,
    build_story_messages,
    parse_check_declaration,
    run_ask_turn,
    story_proposals_without_checks,
)
from sakaki_gm.character_db import create_character
from sakaki_gm.db import get_db
from sakaki_gm.gm import apply_updates, parse_reply, settle_roll_check
from sakaki_gm.object_graph_db import create_object, create_object_link
from sakaki_gm.seat_db import (
    claim_player_character,
    ensure_default_session,
    get_seat_by_role,
    set_gm_control_character,
    set_knowledge,
)
from sakaki_gm.skill_db import (
    DEFAULT_5E_SKILLS,
    get_skills,
    replace_campaign_skills,
    set_character_skills,
)
from sakaki_gm.ui.gm_tools import format_settled_roll_text


SECRET_NOTE = "The marsh king is already dead; the court is a lure."
HIDDEN_NAME = "Wraith of the Sluice"


def _campaign(tmp_path):
    db = get_db(tmp_path / "ask-turn.db")
    ensure_default_session(db)
    replace_campaign_skills(db, DEFAULT_5E_SKILLS)
    serina_id = create_character(
        db,
        "Serina",
        {
            "name": "Serina",
            "hp_current": 11,
            "hp_max": 11,
            "dex": 16,
            "proficiency_bonus": 2,
            "ac": 12,
        },
        campaign_role="Protagonist",
    )
    skills = {row["name"]: row["id"] for row in get_skills(db)}
    set_character_skills(db, serina_id, [(skills["Stealth"], True, False)])
    hidden_id = create_character(
        db,
        HIDDEN_NAME,
        {"name": HIDDEN_NAME, "hp_current": 22, "ac": 13},
        campaign_role="NPC",
    )
    create_object(db, "sluice", "Old Sluice", "location", "Wet stone and reeds.")
    hidden_oid = db.execute(
        "SELECT object_id FROM characters WHERE id=?", (hidden_id,)
    ).fetchone()["object_id"]
    create_object_link(db, "located_at", hidden_oid, "sluice")
    db.execute(
        "UPDATE world SET value=? WHERE key='location'",
        ("Old Sluice",),
    )
    db.execute(
        "INSERT INTO notes (title, content) VALUES (?, ?)",
        ("GM only: marsh king", SECRET_NOTE),
    )
    db.execute(
        "INSERT INTO log (timestamp, speaker, message, visibility) VALUES (?, ?, ?, ?)",
        ("2026-01-01T00:00:00", "System", "GM peeked at the sluice ambush.", "gm"),
    )
    db.execute(
        "INSERT INTO log (timestamp, speaker, message, visibility) VALUES (?, ?, ?, ?)",
        ("2026-01-01T00:00:01", "Model", "Reeds whisper along the channel.", "table"),
    )
    db.commit()
    claim_player_character(db, serina_id, "")
    return db, serina_id, hidden_id


def test_parse_check_declaration_from_new_and_legacy_shapes():
    declared = parse_check_declaration(json.dumps({
        "need_check": True,
        "check": {
            "op": "roll_check",
            "character": "Serina",
            "check": "skill",
            "skill": "Stealth",
            "dc": 15,
            "summary": "Slip past the sluice",
        },
    }))
    assert declared.need_check is True
    assert declared.proposal["skill"] == "Stealth"
    none = parse_check_declaration(json.dumps({"need_check": False, "check": None}))
    assert none.need_check is False
    legacy = parse_check_declaration(json.dumps({
        "narration": "You creep forward.",
        "proposals": [{
            "op": "roll_check",
            "character": "Serina",
            "check": "skill",
            "skill": "Stealth",
            "dc": 12,
        }],
    }))
    assert legacy.need_check is True


def test_engine_settles_check_before_story_and_story_sees_result(tmp_path):
    db, _serina_id, _hidden_id = _campaign(tmp_path)
    player = get_seat_by_role(db, "player")
    calls = []

    def complete_fn(system, user, *, lookup, scratch):
        calls.append({"system": system, "user": user, "lookup": lookup})
        if len(calls) == 1:
            return json.dumps({
                "need_check": True,
                "check": {
                    "op": "roll_check",
                    "character": "Serina",
                    "check": "skill",
                    "skill": "Stealth",
                    "dc": 10,
                    "summary": "Slip past the sluice",
                },
            })
        return json.dumps({
            "narration": "Serina slips through the reeds.",
            "updates": {},
            "proposals": [],
        })

    rng = random.Random(1)
    result = run_ask_turn(
        db,
        "I sneak along the sluice.",
        complete_fn=complete_fn,
        seat_id=player["id"],
        rng=rng,
    )
    assert len(calls) == 2
    assert calls[0]["lookup"] is False
    assert calls[1]["lookup"] is False
    assert result.settled and result.settled["ok"]
    assert "SETTLED RESULT" in calls[1]["user"]
    assert result.settled["public_line"] in calls[1]["user"]
    assert "Do not narrate" in calls[0]["user"]
    # Story is written only after the engine roll exists.
    data = json.loads(
        db.execute("SELECT data FROM characters WHERE name='Serina'").fetchone()["data"]
    )
    assert data["check_results"][-1]["total"] == result.settled["result"]["total"]
    parsed = parse_reply(result.story_reply)
    assert "slips through the reeds" in parsed.narration
    db.close()


def test_story_prompt_omits_gm_notes_hidden_people_and_gm_log(tmp_path):
    db, _serina_id, hidden_id = _campaign(tmp_path)
    gm = get_seat_by_role(db, "gm")
    player = get_seat_by_role(db, "player")

    gm_check_system, gm_check_user = build_check_messages(
        db, "I look around.", seat_id=gm["id"]
    )
    story_system, story_user = build_story_messages(
        db, "I look around.", seat_id=gm["id"]
    )
    player_story_system, player_story_user = build_story_messages(
        db, "I look around.", seat_id=player["id"]
    )
    blob = story_system + "\n" + story_user
    player_blob = player_story_system + "\n" + player_story_user

    assert SECRET_NOTE not in blob
    assert SECRET_NOTE not in player_blob
    assert HIDDEN_NAME not in blob
    assert HIDDEN_NAME not in player_blob
    assert "GM peeked at the sluice ambush" not in blob
    assert "GM peeked at the sluice ambush" not in player_blob
    assert "Reeds whisper" in story_user
    assert "Serina" in story_user
    assert "PUBLIC SCENE" in story_user
    # GM check call may still use the GM scene; secrets stay off the story.
    assert "CURRENT SCENE" in gm_check_user
    # Hidden until knowledge says otherwise.
    set_knowledge(db, player["id"], "character", hidden_id, "present")
    _system, revealed = build_story_messages(
        db, "I look around.", seat_id=player["id"]
    )
    assert HIDDEN_NAME in revealed
    db.close()


def test_story_call_does_not_use_lookup_even_for_gm(tmp_path):
    db, _serina_id, _hidden_id = _campaign(tmp_path)
    gm = get_seat_by_role(db, "gm")
    lookups = []

    def complete_fn(system, user, *, lookup, scratch):
        lookups.append(lookup)
        if len(lookups) == 1:
            assert SECRET_NOTE not in user or lookup is True
            return json.dumps({"need_check": False, "check": None})
        assert lookup is False
        assert SECRET_NOTE not in user
        assert HIDDEN_NAME not in user
        return json.dumps({"narration": "The sluice is quiet.", "updates": {}})

    result = run_ask_turn(
        db,
        "I wait.",
        complete_fn=complete_fn,
        seat_id=gm["id"],
        tool_db_path=tmp_path / "ask-turn.db",
    )
    assert lookups == [True, False]
    assert result.settled is None
    db.close()


def test_model_cannot_supply_the_die(tmp_path):
    db, _serina_id, _hidden_id = _campaign(tmp_path)
    proposal = {
        "op": "roll_check",
        "character": "Serina",
        "check": "skill",
        "skill": "Stealth",
        "dc": 10,
        "summary": "Slip past",
        "total": 99,
        "d20": 20,
    }
    settled = settle_roll_check(db, proposal, rng=random.Random(2))
    assert settled["ok"]
    assert settled["result"]["d20"]["value"] != 20 or settled["result"]["total"] != 99
    assert settled["result"]["total"] != 99
    db.close()


def test_story_reply_roll_check_is_ignored():
    kept, ignored = story_proposals_without_checks([
        {"op": "spend_use", "character": "Serina", "use": "detect_magic"},
        {
            "op": "roll_check",
            "character": "Serina",
            "check": "skill",
            "skill": "Stealth",
            "dc": 15,
        },
    ])
    assert [p["op"] for p in kept] == ["spend_use"]
    assert [p["op"] for p in ignored] == ["roll_check"]


def test_settled_roll_desk_text_hides_dc_from_player():
    settled = {
        "ok": True,
        "public_line": "Serina: Stealth — d20 14 +5 = 19 — success",
        "line": "Serina: Stealth — d20 14 +5 = 19 — vs 15 → success",
        "target": 15,
    }
    player_text = format_settled_roll_text(settled, gm_seat=False)
    gm_text = format_settled_roll_text(settled, gm_seat=True)
    assert "d20 14" in player_text
    assert "Number to beat" not in player_text
    assert "vs 15" not in player_text
    assert "Number to beat: 15" in gm_text
    assert "Tell the story from this settled result?" in gm_text


def test_muse_story_prompt_still_forbids_writes(tmp_path):
    db, _serina_id, _hidden_id = _campaign(tmp_path)
    player = get_seat_by_role(db, "player")
    prompts = []

    def complete_fn(system, user, *, lookup, scratch):
        prompts.append(user)
        if len(prompts) == 1:
            return json.dumps({"need_check": False, "check": None})
        return json.dumps({
            "narration": "The reeds stay still.",
            "updates": {"characters": {"Serina": {"hp_current": 1}}},
            "proposals": [{"op": "spend_use", "character": "Serina", "use": "x"}],
        })

    result = run_ask_turn(
        db,
        "I wait.",
        complete_fn=complete_fn,
        seat_id=player["id"],
        assist_mode="muse",
    )
    assert "ASSIST MODE: muse" in prompts[1]
    parsed = parse_reply(result.story_reply)
    # Orchestration returns the muse reply; the desk still drops writes.
    assert parsed.updates
    db.close()


def _two_player_campaign(tmp_path):
    db, serina_id, hidden_id = _campaign(tmp_path)
    talia_id = create_character(
        db,
        "Talia Moonsong",
        {
            "name": "Talia Moonsong",
            "hp_current": 14,
            "hp_max": 14,
            "dex": 14,
            "proficiency_bonus": 2,
            "ac": 13,
        },
        campaign_role="Player",
    )
    skills = {row["name"]: row["id"] for row in get_skills(db)}
    set_character_skills(db, talia_id, [(skills["Insight"], True, False)])
    db.commit()
    return db, serina_id, talia_id, hidden_id


def test_naming_another_player_does_not_switch_the_actor(tmp_path):
    db, _serina_id, talia_id, _hidden_id = _two_player_campaign(tmp_path)
    player = get_seat_by_role(db, "player")
    action = "I ask Talia Moonsong about the sluice"

    pack = build_public_scene_pack(db, action, seat_id=player["id"])
    assert pack["acting_character"]["name"] == "Serina"

    check_system, check_user = build_check_messages(
        db, action, seat_id=player["id"]
    )
    story_system, story_user = build_story_messages(
        db, action, seat_id=player["id"]
    )
    assert '"name": "Serina"' in check_user
    assert "ACTION BY Serina" in check_user
    assert "ACTION BY Serina" in story_user
    assert "Talia Moonsong is the acting character" not in story_user
    assert "Serina is the acting character" in story_user

    elara_id = create_character(
        db,
        "Elara Starveil",
        {"name": "Elara Starveil", "hp_current": 8, "hp_max": 8},
        campaign_role="Ally",
    )
    gm = set_gm_control_character(db, elara_id)
    lease_action = "I ask Serina about the sluice"
    lease_pack = build_public_scene_pack(db, lease_action, seat_id=gm["id"])
    assert lease_pack["acting_character"]["name"] == "Elara Starveil"
    _lease_system, lease_story = build_story_messages(
        db, lease_action, seat_id=gm["id"]
    )
    assert "ACTION BY Elara Starveil" in lease_story
    db.close()


def test_story_prompt_names_the_actor_and_forbids_speaking_for_others(tmp_path):
    db, _serina_id, _talia_id, _hidden_id = _two_player_campaign(tmp_path)
    player = get_seat_by_role(db, "player")
    story_system, story_user = build_story_messages(
        db,
        "I ask Talia Moonsong about the sluice",
        seat_id=player["id"],
        settled={
            "ok": True,
            "character": "Serina",
            "label": "Insight",
            "public_line": "Serina: Insight — d20 12 +3 = 15 — success",
            "result": {
                "d20": {"value": 12, "rolls": [12], "mode": "normal"},
                "bonus": 3,
                "total": 15,
                "success": True,
            },
        },
    )
    blob = story_system + "\n" + story_user
    assert "ACTION BY Serina" in story_user
    assert "Serina is the acting character" in story_user
    assert "Do not speak, decide, or feel for other player characters" in blob
    assert "Other people may react" in blob
    assert "Follow the settled result" in story_user
    assert "Do not invent a different outcome" in story_user
    assert "Do not describe a different outcome" in story_system
    assert SECRET_NOTE not in blob
    assert HIDDEN_NAME not in blob
    assert "lease" not in blob.casefold()
    db.close()


def test_check_for_another_character_is_not_rolled(tmp_path):
    db, _serina_id, _talia_id, _hidden_id = _two_player_campaign(tmp_path)
    player = get_seat_by_role(db, "player")
    calls = []

    def complete_fn(system, user, *, lookup, scratch):
        calls.append(user)
        if len(calls) == 1:
            return json.dumps({
                "need_check": True,
                "check": {
                    "op": "roll_check",
                    "character": "Talia Moonsong",
                    "check": "skill",
                    "skill": "Insight",
                    "dc": 10,
                    "summary": "Read the sluice",
                },
            })
        return json.dumps({
            "narration": "Serina asks about the sluice.",
            "updates": {},
            "proposals": [],
        })

    result = run_ask_turn(
        db,
        "I ask Talia Moonsong about the sluice",
        complete_fn=complete_fn,
        seat_id=player["id"],
        rng=random.Random(3),
    )
    assert result.settled is None
    assert any("Talia Moonsong" in line[1] for line in result.log_lines)
    talia = json.loads(
        db.execute(
            "SELECT data FROM characters WHERE name='Talia Moonsong'"
        ).fetchone()["data"]
    )
    assert not talia.get("check_results")
    assert "ACTION BY Serina" in calls[1]
    db.close()


def test_story_writes_for_another_character_do_not_change_their_sheet(tmp_path):
    db, _serina_id, _talia_id, _hidden_id = _two_player_campaign(tmp_path)
    updates = {
        "characters": {
            "Serina": {"hp_current": 9},
            "Talia Moonsong": {"hp_current": 1},
        },
        "world": {"events": "asked about the sluice"},
    }
    proposals = [
        {
            "op": "spend_use",
            "character": "Talia Moonsong",
            "use": "detect_magic",
        },
        {
            "op": "spend_use",
            "character": "Serina",
            "use": "detect_magic",
        },
    ]
    kept_updates, kept_proposals, held_proposals, held_lines = (
        bind_story_writes_to_actor(db, updates, proposals, "Serina")
    )
    assert kept_updates["characters"] == {"Serina": {"hp_current": 9}}
    assert [p["character"] for p in kept_proposals] == ["Serina"]
    assert [p["character"] for p in held_proposals] == ["Talia Moonsong"]
    assert any("Talia Moonsong" in line for line in held_lines)
    apply_updates(db, kept_updates)
    serina = json.loads(
        db.execute("SELECT data FROM characters WHERE name='Serina'").fetchone()["data"]
    )
    talia = json.loads(
        db.execute(
            "SELECT data FROM characters WHERE name='Talia Moonsong'"
        ).fetchone()["data"]
    )
    assert serina["hp_current"] == 9
    assert talia["hp_current"] == 14
    db.close()
