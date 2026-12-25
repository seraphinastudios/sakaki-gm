"""Optional Referee consult on fixture bottles. Does not open the live bottle."""
import json

from sakaki_gm.ask_turn import build_story_messages, run_ask_turn
from sakaki_gm.character_db import create_character
from sakaki_gm.db import get_db
from sakaki_gm.gm import parse_reply
from sakaki_gm.object_graph_db import create_object, create_object_link
from sakaki_gm.referee import (
    bottle_fingerprint,
    build_consult_messages,
    consult_main,
    consult_referee,
    consult_roll_proposals,
    format_consult_text,
    parse_consult_reply,
)
from sakaki_gm.seat_db import (
    claim_player_character,
    ensure_default_session,
    get_seat_by_role,
    set_gm_control_character,
)
from sakaki_gm.skill_db import (
    DEFAULT_5E_SKILLS,
    get_skills,
    replace_campaign_skills,
    set_character_skills,
)
from sakaki_gm.__main__ import main as launch_main


SECRET_NOTE = "The marsh king is already dead; the court is a lure."
HIDDEN_NAME = "Wraith of the Sluice"
TURN_23 = (
    "Tess starts feeling woozy and says she suffers a heart attack and dies."
)


def _campaign(tmp_path):
    db = get_db(tmp_path / "referee.db")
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
    db.commit()
    claim_player_character(db, serina_id, "")
    return db, serina_id, hidden_id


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
    db.commit()
    return db, serina_id, talia_id, hidden_id


def test_parse_consult_maps_difficulty_words():
    consult = parse_consult_reply(
        json.dumps({
            "possible": True,
            "reason": "none",
            "checks": [{
                "kind": "skill",
                "skill": "Stealth",
                "difficulty": "medium",
                "summary": "Slip past the sluice",
            }],
            "ruling": "A quiet sneak may need a Stealth check.",
        }),
        actor_name="Serina",
    )
    assert consult.possible is True
    assert consult.checks[0]["dc"] == 15
    assert consult.checks[0]["character"] == "Serina"
    assert consult.checks[0]["difficulty"] == "medium"


def test_turn_23_refusal_and_ruling_do_not_contradict():
    consult = parse_consult_reply(
        json.dumps({
            "possible": False,
            "reason": "not their character",
            "checks": [{
                "kind": "ability",
                "ability": "con",
                "difficulty": "hard",
            }],
            "ruling": "Tess Alder suffers a heart attack and dies.",
        }),
        actor_name="Tess Alder",
    )
    assert consult.possible is False
    assert consult.checks == []
    assert "dies" not in consult.ruling.casefold()
    assert "heart attack" not in consult.ruling.casefold()
    assert "does not happen" in consult.ruling
    assert "cannot decide that for someone else" in consult.ruling
    card = format_consult_text(consult)
    assert "Ruling: Tess Alder suffers a heart attack and dies." not in card
    assert "The action does not happen." in card


def test_consult_does_not_roll_write_or_tell_story(tmp_path):
    db, _serina_id, _hidden_id = _campaign(tmp_path)
    gm = get_seat_by_role(db, "gm")
    before = bottle_fingerprint(db)
    calls = []

    def complete_fn(system, user, *, lookup, scratch):
        calls.append({"system": system, "user": user, "lookup": lookup})
        return json.dumps({
            "possible": True,
            "reason": "none",
            "checks": [{
                "kind": "skill",
                "skill": "Stealth",
                "difficulty": "easy",
                "summary": "Slip past the sluice",
            }],
            "ruling": "Stealth may be needed.",
        })

    consult = consult_referee(
        db,
        "I sneak along the sluice.",
        complete_fn=complete_fn,
        seat_id=gm["id"],
    )
    after = bottle_fingerprint(db)
    assert after == before
    assert len(calls) == 1
    assert calls[0]["lookup"] is False
    assert consult.possible is True
    assert consult.checks[0]["dc"] == 10
    serina = json.loads(
        db.execute("SELECT data FROM characters WHERE name='Serina'").fetchone()["data"]
    )
    assert not serina.get("check_results")
    db.close()


def test_consult_keeps_the_seated_actor(tmp_path):
    db, _serina_id, _talia_id, _hidden_id = _two_player_campaign(tmp_path)
    player = get_seat_by_role(db, "player")
    action = "I ask Talia Moonsong about the sluice"
    _system, user = build_consult_messages(db, action, seat_id=player["id"])
    assert "ACTION BY Serina" in user
    assert SECRET_NOTE not in user

    def complete_fn(system, user, *, lookup, scratch):
        return json.dumps({
            "possible": True,
            "reason": "none",
            "checks": [{
                "kind": "skill",
                "skill": "Insight",
                "difficulty": "medium",
                "character": "Talia Moonsong",
                "summary": "Read Talia",
            }],
            "ruling": "Serina asks a question.",
        })

    consult = consult_referee(
        db, action, complete_fn=complete_fn, seat_id=player["id"]
    )
    assert consult.actor == "Serina"
    assert consult.checks[0]["character"] == "Serina"

    elara_id = create_character(
        db,
        "Elara Starveil",
        {"name": "Elara Starveil", "hp_current": 8, "hp_max": 8},
        campaign_role="Ally",
    )
    gm = set_gm_control_character(db, elara_id)
    gm_consult = consult_referee(
        db,
        "I ask Serina about the sluice",
        complete_fn=complete_fn,
        seat_id=gm["id"],
    )
    assert gm_consult.actor == "Elara Starveil"
    db.close()


def test_gm_consult_may_see_notes_story_still_does_not(tmp_path):
    db, _serina_id, _hidden_id = _campaign(tmp_path)
    gm = get_seat_by_role(db, "gm")
    _system, consult_user = build_consult_messages(
        db, "I look around.", seat_id=gm["id"]
    )
    _story_system, story_user = build_story_messages(
        db, "I look around.", seat_id=gm["id"]
    )
    assert SECRET_NOTE in consult_user
    assert SECRET_NOTE not in story_user
    assert HIDDEN_NAME not in story_user
    assert "GM peeked at the sluice ambush" not in story_user
    db.close()


def test_muse_consult_still_does_not_write(tmp_path):
    db, _serina_id, _hidden_id = _campaign(tmp_path)
    player = get_seat_by_role(db, "player")
    before = bottle_fingerprint(db)
    prompts = []

    def complete_fn(system, user, *, lookup, scratch):
        prompts.append(user)
        return json.dumps({
            "possible": True,
            "reason": "none",
            "checks": [],
            "ruling": "Waiting needs no check.",
        })

    consult_referee(
        db,
        "I wait.",
        complete_fn=complete_fn,
        seat_id=player["id"],
        assist_mode="muse",
    )
    assert "ASSIST MODE: muse" in prompts[0]
    assert bottle_fingerprint(db) == before
    db.close()


def test_ask_gm_without_consult_still_settles_before_story(tmp_path):
    db, _serina_id, _hidden_id = _campaign(tmp_path)
    player = get_seat_by_role(db, "player")
    calls = []

    def complete_fn(system, user, *, lookup, scratch):
        calls.append(user)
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

    result = run_ask_turn(
        db,
        "I sneak along the sluice.",
        complete_fn=complete_fn,
        seat_id=player["id"],
    )
    assert len(calls) == 2
    assert result.settled and result.settled["ok"]
    assert "SETTLED RESULT" in calls[1]
    parsed = parse_reply(result.story_reply)
    assert "slips through the reeds" in parsed.narration
    db.close()


def test_consult_roll_proposals_do_not_roll(tmp_path):
    db, _serina_id, _hidden_id = _campaign(tmp_path)
    consult = parse_consult_reply(
        json.dumps({
            "possible": True,
            "reason": "none",
            "checks": [{
                "kind": "skill",
                "skill": "Stealth",
                "difficulty": "hard",
                "summary": "Slip past the sluice",
            }],
            "ruling": "Stealth may be needed.",
        }),
        actor_name="Serina",
    )
    before = bottle_fingerprint(db)
    proposals = consult_roll_proposals(db, consult)
    assert proposals[0]["dc"] == 20
    assert proposals[0]["character"] == "Serina"
    assert bottle_fingerprint(db) == before
    db.close()


def test_direct_consult_cli_is_documented_entry(tmp_path, monkeypatch, capsys):
    bottle = tmp_path / "cli-referee.db"
    db, _serina_id, _hidden_id = _campaign(tmp_path)
    db.close()
    # Recreate at the named path used by the CLI.
    src = tmp_path / "referee.db"
    bottle.write_bytes(src.read_bytes())

    def fake_complete(settings, system, user, **kwargs):
        assert kwargs.get("lookup") is False
        return json.dumps({
            "possible": True,
            "reason": "none",
            "checks": [],
            "ruling": "Looking around needs no check.",
        })

    monkeypatch.setattr("sakaki_gm.llm_client.complete", fake_complete)
    monkeypatch.setattr(
        "sakaki_gm.llm_config.load_config",
        lambda *args, **kwargs: {
            "models": [{
                "id": "default",
                "provider": "openai_compatible",
                "base_url": "http://127.0.0.1:11434/v1",
                "model": "fixture",
            }],
            "default_model_id": "default",
        },
    )
    code = consult_main([
        "--campaign",
        str(bottle),
        "--action",
        "I look around.",
        "--seat",
        "gm",
    ])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["possible"] is True
    assert payload["actor"]
    assert "ruling" in payload

    try:
        launch_main(["consult-referee", "--help"])
    except SystemExit as exc:
        assert exc.code == 0


def test_gm_desk_exposes_consult_referee_and_player_hides_it(tmp_path):
    import tkinter as tk

    from sakaki_gm.ui.main_window import MainWindow

    bottle = tmp_path / "desk.db"
    db = get_db(bottle)
    ensure_default_session(db)
    serina_id = create_character(
        db,
        "Serina",
        {"name": "Serina", "hp_current": 11, "hp_max": 11},
        campaign_role="Protagonist",
    )
    db.commit()
    claim_player_character(db, serina_id, "")
    db.close()

    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps({
            "campaigns": [{
                "id": "fixture",
                "name": "Fixture",
                "path": str(bottle),
            }],
            "active_campaign": "fixture",
            "ui": {"desk_mode": "gm"},
        }),
        encoding="utf-8",
    )
    MainWindow.prompt_seat_login = lambda self: setattr(
        self, "_seat_session_active", True
    )
    root = tk.Tk()
    try:
        win = MainWindow(
            root,
            config_path=config_path,
            campaigns_dir=tmp_path / "campaigns",
            legacy_db=tmp_path / "missing-legacy.db",
        )
        root.geometry("1700x1100")
        root.deiconify()
        root.update()
        assert win.consult_button.cget("text") == "Consult Referee"
        assert win.ask_button.winfo_ismapped()
        assert win.consult_button.winfo_ismapped()
        assert win.ask_button.winfo_x() > win.consult_button.winfo_x()
        win.apply_desk_audience("player")
        root.update()
        assert win.consult_button.winfo_manager() != "pack"
        assert win.ask_button.winfo_ismapped()
        assert win.ask_button.cget("text") == "Ask GM"
    finally:
        root.destroy()
