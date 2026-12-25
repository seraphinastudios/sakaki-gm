"""Ask GM turn order: declare a check, settle dice in the engine, then tell the story.

The model never rolls and never does the arithmetic. The story call sees public
text and the settled result. Game Master notes, hidden people, and other GM-only
secrets stay off that story call. The GM seat can still read those secrets on
the desk.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

from sakaki_gm.gm import (
    _gm_focus_log_anchor_id,
    _recent_log,
    _scene_user_message,
    _select_acting_character,
    _short_character_payload,
    build_scene_pack,
    campaign_instructions,
    normalize_proposals,
    parse_reply,
    settle_roll_check,
    world_value,
)
from sakaki_gm.scratch_context import ScratchContext

CHECK_CONTRACT = """Reply with one JSON object and no other text:
{
  "need_check": false,
  "check": null
}
If the action needs a skill, ability, or attack check, set need_check to true and
fill check:
{
  "need_check": true,
  "check": {
    "op": "roll_check",
    "character": "Exact Name",
    "check": "skill",
    "skill": "Stealth",
    "dc": 15,
    "summary": "Slip past the wraith"
  }
}
check is skill, ability, or attack. skill needs skill+dc; ability needs
ability+dc; attack needs item_object_id (owned weapon copy or archetype) and
ac (or dc), optional proficient/advantage/disadvantage.
The check belongs to the acting character named in the scene. Do not name
anyone else on the check.
Do not narrate the outcome. Do not roll a die. Do not add bonuses or damage.
The app rolls and scores the check from bottle stats after this reply.
Never echo app or prompt bookkeeping (seat, desk, controller, operator, muse,
model, scene pack, payload, bottle, or similar).
"""

STORY_CONTRACT = """Reply with one JSON object and no other text:
{
  "narration": "what the table hears",
  "updates": {
    "characters": {"Exact Name": {"hp_current": 8}},
    "world": {"location": "place", "events": ["what just happened"]}
  },
  "cited_record_ids": [],
  "proposals": [
    {
      "op": "spend_use",
      "character": "Exact Name",
      "item_object_id": "catalog-item:4",
      "use": "detect_magic",
      "summary": "Ward Detect Magic spent until long rest"
    }
  ]
}
Use the exact character names as keys. Omit a character to leave them unchanged.
Updates and proposals may name only the acting character. A write that names
anyone else is refused.
Hit points are hp_current and hp_max. For world.events, a string is appended and a list replaces the log.
cited_record_ids lists scratch record_id values you relied on; use [] if none.
proposals are suggested writes that need approval; never put them inside updates.
Supported proposal ops: spend_use, inventory_add, inventory_update, inventory_remove,
note_append, link_create (located_at or contains only).
Do not propose roll_check. Any needed check was already settled by the app.
The acting character is named in the user message. Tell this turn from that
character's action. Do not speak, decide, or feel for other player characters.
Other people may react.
If SETTLED RESULT is present, narrate that hit, miss, success, failure, and
damage. Do not describe a different outcome. Do not roll or recompute the die.
If no check was settled, do not invent a die roll, hit, miss, or damage number.
narration is table-facing story only. Never echo app or prompt bookkeeping
(seat, desk, controller, operator, muse, model, scene pack, payload, bottle,
or similar). In-world wording is fine when the fiction itself uses it.
"""


@dataclass
class CheckDeclaration:
    need_check: bool
    proposal: dict | None = None
    raw: str = ""


@dataclass
class AskTurnResult:
    check_reply: str = ""
    story_reply: str = ""
    settled: dict | None = None
    story_system: str = ""
    story_user: str = ""
    check_system: str = ""
    check_user: str = ""
    skipped_story: bool = False
    declined_check: bool = False
    log_lines: list[tuple[str, str, str]] = field(default_factory=list)
    # (speaker, message, visibility)


def seat_is_gm(db, seat_id: int | None) -> bool:
    from sakaki_gm.seat_db import get_active_seat, get_seat

    seat = get_seat(db, seat_id) if seat_id is not None else None
    if seat is None:
        try:
            seat = get_active_seat(db)
        except Exception:
            seat = None
    return bool(seat and seat.get("role") == "gm")


def public_character_ids(db, *, seat_id: int | None = None) -> set[int]:
    """People the table may hear about: party, bound PCs, known or present."""
    from sakaki_gm.party_db import active_party_for_character, party_member_ids
    from sakaki_gm.seat_db import (
        get_seat,
        get_seat_by_role,
        list_knowledge,
    )

    visible: set[int] = set()
    seats = []
    if seat_id is not None:
        seat = get_seat(db, seat_id)
        if seat is not None:
            seats.append(seat)
    for role in ("player", "gm"):
        try:
            row = get_seat_by_role(db, role)
        except Exception:
            row = None
        if row is not None:
            seats.append(row)
    bound_ids = []
    for seat in seats:
        if seat.get("character_id") is not None:
            bound_ids.append(int(seat["character_id"]))
            visible.add(int(seat["character_id"]))
        try:
            for edge in list_knowledge(db, int(seat["id"]), subject_type="character"):
                if edge.get("level") in {"known", "present"}:
                    visible.add(int(edge["subject_id"]))
        except Exception:
            continue
    for character_id in bound_ids:
        try:
            party = active_party_for_character(db, character_id)
        except Exception:
            party = None
        if party is None:
            continue
        for member_id in party_member_ids(db, party["id"]):
            visible.add(int(member_id))
    # Party-role sheets stay public even before knowledge edges exist.
    try:
        from sakaki_gm.campaign_roles import (
            is_allyish_campaign_role,
            is_playerish_campaign_role,
        )

        for row in db.execute("SELECT id, campaign_role FROM characters"):
            role = row["campaign_role"]
            if is_playerish_campaign_role(role) or is_allyish_campaign_role(role):
                visible.add(int(row["id"]))
    except Exception:
        pass
    return visible


def _character_row_by_id(db, character_id: int):
    return db.execute(
        "SELECT id, name, data, campaign_role, object_id "
        "FROM characters WHERE id=?",
        (int(character_id),),
    ).fetchone()


def public_people(db, action: str, *, seat_id: int | None = None) -> list[dict]:
    visible = public_character_ids(db, seat_id=seat_id)
    people = []
    for character_id in sorted(visible):
        row = _character_row_by_id(db, character_id)
        if row is None:
            continue
        people.append(_short_character_payload(db, row, action))
    return people


def build_public_scene_pack(db, action: str, *, seat_id: int | None = None) -> dict:
    """Player-facing scene: public place, visible people, table log. No notes."""
    scene = build_scene_pack(db, action, seat_id=seat_id)
    visible = public_character_ids(db, seat_id=seat_id)
    acting = _select_acting_character(db, action, seat_id=seat_id)
    from sakaki_gm.seat_db import get_seat

    seat = get_seat(db, seat_id) if seat_id is not None else None
    acting_payload = None
    if acting is not None and int(acting["id"]) in visible:
        acting_payload = _short_character_payload(db, acting, action)
    elif acting is not None:
        # Hidden actor stays hidden; keep the seated character as the lens.
        bound_id = seat.get("character_id") if seat else None
        if bound_id is not None:
            bound = _character_row_by_id(db, int(bound_id))
            if bound is not None:
                acting_payload = _short_character_payload(db, bound, action)
    companions = []
    for companion in scene.get("focus_companions") or []:
        name = companion.get("name")
        row = None
        if name:
            row = db.execute(
                "SELECT id FROM characters WHERE name=?", (name,)
            ).fetchone()
        if row is not None and int(row["id"]) in visible:
            companions.append(companion)
    after_log_id = None
    if (
        seat is not None
        and seat.get("role") == "gm"
        and seat.get("character_id") is not None
        and acting is not None
    ):
        after_log_id = _gm_focus_log_anchor_id(db, acting["name"])
    pack = {
        "acting_character": acting_payload,
        "visible_people": public_people(db, action, seat_id=seat_id),
        "focus_companions": companions,
        "location_text": scene.get("location_text"),
        "place": scene.get("place"),
        "routes": scene.get("routes") or [],
        "recent_log": _recent_log(
            db, 6, include_gm_private=False, after_log_id=after_log_id
        ),
    }
    if scene.get("table_focus"):
        pack["table_focus"] = scene["table_focus"]
    return pack


def _system_prompt(db, contract: str) -> str:
    prompt = world_value(db, "prompt", "")
    if not isinstance(prompt, str):
        prompt = ""
    prompt = prompt.strip()
    parts = [campaign_instructions(db).rstrip()]
    if prompt:
        parts.append("WORLD\n" + prompt)
    parts.append(contract.strip())
    return "\n\n".join(parts)


def _played(action: str) -> str:
    played = action.strip()
    if not played.startswith("[Play]"):
        played = "[Play]\n" + played
    return played


def acting_character_row(db, action: str, *, seat_id: int | None = None):
    """Acting character for this Ask: seat bound character or GM control."""
    return _select_acting_character(db, action, seat_id=seat_id)


def acting_character_name(
    db, action: str, *, seat_id: int | None = None
) -> str | None:
    row = acting_character_row(db, action, seat_id=seat_id)
    if row is None:
        return None
    name = (row["name"] or "").strip()
    return name or None


def who_acts_lines(actor_name: str | None) -> list[str]:
    """Plain-language actor lines for the story call. No bookkeeping words."""
    name = (actor_name or "").strip() or "the acting character"
    return [
        f"ACTION BY {name}",
        f"{name} is the acting character. Tell this turn from {name}'s action.",
        "Do not speak, decide, or feel for other player characters. "
        "Other people may react.",
        "Follow the settled result. Do not invent a different outcome.",
    ]


def check_belongs_to_actor(proposal: dict | None, actor_name: str | None) -> bool:
    if not proposal or not actor_name:
        return False
    named = (proposal.get("character") or "").strip()
    return bool(named) and named == actor_name


def _character_object_ids(db) -> dict[str, str]:
    rows = db.execute(
        "SELECT name, object_id FROM characters WHERE object_id IS NOT NULL"
    ).fetchall()
    return {
        str(row["object_id"]): str(row["name"])
        for row in rows
        if row["object_id"] and row["name"]
    }


def bind_story_writes_to_actor(
    db,
    updates: dict | None,
    proposals: list[dict] | None,
    actor_name: str | None,
) -> tuple[dict | None, list[dict], list[dict], list[str]]:
    """Keep story writes on the acting character. Hold others for the GM.

    Returns ``(kept_updates, kept_proposals, held_proposals, held_lines)``.
    Character updates that name anyone else are not applied. Character-scoped
    proposals that name anyone else are held for the Game Master.
    """
    held_lines: list[str] = []
    held_proposals: list[dict] = []
    actor = (actor_name or "").strip()
    kept_updates = None
    if isinstance(updates, dict):
        kept_updates = dict(updates)
        characters = updates.get("characters")
        if isinstance(characters, dict):
            kept_characters = {}
            for name, patch in characters.items():
                label = str(name)
                if actor and label == actor:
                    kept_characters[label] = patch
                    continue
                held_lines.append(
                    f"Held story update for {label}: only {actor or 'the acting character'} "
                    "may change this turn. The Game Master can apply it."
                )
            if kept_characters:
                kept_updates["characters"] = kept_characters
            else:
                kept_updates.pop("characters", None)
        if not kept_updates:
            kept_updates = None

    object_owners = _character_object_ids(db)
    kept_proposals: list[dict] = []
    for proposal in proposals or []:
        named = (proposal.get("character") or "").strip()
        if named and (not actor or named != actor):
            held_proposals.append(proposal)
            held_lines.append(
                f"Held story proposal {proposal.get('op')}: names {named}, "
                f"not {actor or 'the acting character'}. "
                "The Game Master can apply it."
            )
            continue
        if proposal.get("op") == "link_create":
            other = None
            for key in ("from_object_id", "to_object_id"):
                owner = object_owners.get(str(proposal.get(key) or ""))
                if owner and (not actor or owner != actor):
                    other = owner
                    break
            if other:
                held_proposals.append(proposal)
                held_lines.append(
                    f"Held story proposal link_create: names {other}, "
                    f"not {actor or 'the acting character'}. "
                    "The Game Master can apply it."
                )
                continue
        kept_proposals.append(proposal)
    return kept_updates, kept_proposals, held_proposals, held_lines


def build_check_messages(
    db, action: str, *, seat_id: int | None = None
) -> tuple[str, str]:
    """First Ask GM call: declare whether a check is needed. No story yet."""
    system = _system_prompt(db, CHECK_CONTRACT)
    played = _played(action)
    if seat_is_gm(db, seat_id):
        # GM seat may still use the playbook scene, including GM-private log.
        user = _scene_user_message(db, action, played, seat_id=seat_id)
        user += (
            "\n\nThis call only decides whether a check is needed. "
            "Do not narrate. Do not roll."
        )
        return system, user
    pack = build_public_scene_pack(db, action, seat_id=seat_id)
    actor_name = None
    acting = pack.get("acting_character") or {}
    if isinstance(acting, dict):
        actor_name = acting.get("name")
    user = "\n".join([
        "PUBLIC SCENE",
        json.dumps(pack, ensure_ascii=False),
        "",
        f"ACTION BY {actor_name or 'the acting character'}",
        "PLAYER ACTION",
        played,
        "",
        "This call only decides whether a check is needed. "
        "The check belongs to the acting character. "
        "Do not narrate. Do not roll.",
    ])
    return system, user


def settled_result_for_story(settled: dict | None) -> dict | None:
    """Public settled result the story must follow. DC stays off this pack."""
    if not settled or not settled.get("ok") or not settled.get("result"):
        return None
    result = settled["result"]
    payload = {
        "character": settled.get("character"),
        "label": settled.get("label"),
        "die": result.get("d20", {}).get("value"),
        "rolls": result.get("d20", {}).get("rolls"),
        "mode": result.get("d20", {}).get("mode"),
        "bonus": result.get("bonus"),
        "total": result.get("total"),
        "success": result.get("success"),
        "line": settled.get("public_line"),
    }
    damage = result.get("damage")
    if isinstance(damage, dict) and damage.get("total") is not None:
        payload["damage"] = {
            "total": damage.get("total"),
            "damage_type": damage.get("damage_type"),
            "dice": damage.get("dice"),
        }
    else:
        payload["damage"] = None
    return payload


def build_story_messages(
    db,
    action: str,
    *,
    seat_id: int | None = None,
    settled: dict | None = None,
) -> tuple[str, str]:
    """Second Ask GM call: public text and the settled result only."""
    system = _system_prompt(db, STORY_CONTRACT)
    played = _played(action)
    pack = build_public_scene_pack(db, action, seat_id=seat_id)
    actor_name = None
    acting = pack.get("acting_character") or {}
    if isinstance(acting, dict):
        actor_name = acting.get("name")
    if not actor_name:
        actor_name = acting_character_name(db, action, seat_id=seat_id)
    parts = [
        "PUBLIC SCENE",
        json.dumps(pack, ensure_ascii=False),
        "",
    ]
    parts.extend(who_acts_lines(actor_name))
    parts.append("")
    settled_items = settled if isinstance(settled, list) else (
        [settled] if settled else []
    )
    story_settled = [
        item for item in (
            settled_result_for_story(entry) for entry in settled_items
        ) if item is not None
    ]
    if len(story_settled) == 1:
        parts.extend([
            "SETTLED RESULT",
            json.dumps(story_settled[0], ensure_ascii=False),
            "Narrate this settled result. Do not change the hit, miss, "
            "success, failure, or damage.",
            "",
        ])
    elif story_settled:
        parts.extend([
            "SETTLED RESULTS",
            json.dumps(story_settled, ensure_ascii=False),
            "Narrate these settled results. Do not change the hit, miss, "
            "success, failure, or damage.",
            "",
        ])
    else:
        parts.extend([
            "SETTLED RESULT",
            "No check was settled for this action. Do not invent a die, "
            "hit, miss, or damage number.",
            "",
        ])
    parts.extend(["PLAYER ACTION", played])
    return system, "\n".join(parts)


def parse_check_declaration(text: str) -> CheckDeclaration:
    raw = (text or "").strip()
    obj = None
    if raw:
        try:
            loaded = json.loads(raw)
            if isinstance(loaded, dict):
                obj = loaded
        except json.JSONDecodeError:
            start = raw.find("{")
            end = raw.rfind("}")
            if start >= 0 and end > start:
                try:
                    loaded = json.loads(raw[start : end + 1])
                    if isinstance(loaded, dict):
                        obj = loaded
                except json.JSONDecodeError:
                    obj = None
    if not isinstance(obj, dict):
        parsed = parse_reply(raw)
        checks = [p for p in parsed.proposals if p.get("op") == "roll_check"]
        if checks:
            return CheckDeclaration(need_check=True, proposal=checks[0], raw=raw)
        return CheckDeclaration(need_check=False, raw=raw)
    check = obj.get("check")
    if isinstance(check, dict):
        if "op" not in check:
            check = {**check, "op": "roll_check"}
        proposals = normalize_proposals([check])
        if proposals:
            need = obj.get("need_check")
            if need is False:
                return CheckDeclaration(need_check=False, raw=raw)
            return CheckDeclaration(
                need_check=True, proposal=proposals[0], raw=raw
            )
    proposals = normalize_proposals(obj.get("proposals"))
    checks = [p for p in proposals if p.get("op") == "roll_check"]
    if checks:
        return CheckDeclaration(need_check=True, proposal=checks[0], raw=raw)
    return CheckDeclaration(need_check=False, raw=raw)


def story_proposals_without_checks(proposals: list[dict]) -> tuple[list[dict], list[dict]]:
    kept = []
    ignored = []
    for proposal in proposals:
        if proposal.get("op") == "roll_check":
            ignored.append(proposal)
        else:
            kept.append(proposal)
    return kept, ignored


def run_ask_turn(
    db,
    action: str,
    *,
    complete_fn,
    seat_id: int | None = None,
    assist_mode: str = "manager",
    confirm_check=None,
    confirm_settled=None,
    rng=None,
    scratch: ScratchContext | None = None,
    tool_db_path=None,
    settings: dict | None = None,
) -> AskTurnResult:
    """Declare, settle, then narrate. ``complete_fn`` is the model caller.

    ``complete_fn(system, user, *, lookup, scratch)`` returns reply text.
    ``confirm_check(proposal)`` and ``confirm_settled(settled, gm_seat)``
    return True to continue. Missing callbacks count as yes.
    """
    result = AskTurnResult()
    gm_seat = seat_is_gm(db, seat_id)
    check_system, check_user = build_check_messages(db, action, seat_id=seat_id)
    if assist_mode == "muse":
        check_user += (
            "\n\nASSIST MODE: muse. Declare whether a check is needed. "
            "Do not change campaign state."
        )
    result.check_system = check_system
    result.check_user = check_user
    lookup_for_check = bool(gm_seat and tool_db_path is not None)
    result.check_reply = complete_fn(
        check_system,
        check_user,
        lookup=lookup_for_check,
        scratch=scratch,
    )
    declaration = parse_check_declaration(result.check_reply)
    actor_name = acting_character_name(db, action, seat_id=seat_id)
    settled = None
    if declaration.need_check and declaration.proposal:
        if not check_belongs_to_actor(declaration.proposal, actor_name):
            named = declaration.proposal.get("character") or "someone else"
            result.log_lines.append((
                "System",
                f"Check named {named}, not the acting character "
                f"{actor_name or 'unknown'}. Check skipped.",
                "gm",
            ))
            declaration = CheckDeclaration(
                need_check=False, raw=declaration.raw
            )
    if declaration.need_check and declaration.proposal:
        approved = True
        if confirm_check is not None:
            approved = bool(confirm_check(declaration.proposal))
        if not approved:
            result.declined_check = True
            result.log_lines.append((
                "System",
                "Check declined; story will proceed with no settled roll.",
                "gm",
            ))
        else:
            settled = settle_roll_check(db, declaration.proposal, rng=rng)
            result.settled = settled
            if settled.get("ok"):
                result.log_lines.append((
                    "Dice",
                    settled["public_line"],
                    "table",
                ))
                target = settled.get("target")
                if target is not None:
                    result.log_lines.append((
                        "System",
                        f"Settled check vs {target}.",
                        "gm",
                    ))
                show = True
                if confirm_settled is not None:
                    show = bool(confirm_settled(settled, gm_seat))
                if not show:
                    result.skipped_story = True
                    result.log_lines.append((
                        "System",
                        "Story held. The settled roll stays.",
                        "gm",
                    ))
                    return result
            else:
                result.log_lines.append((
                    "System",
                    settled.get("line") or "Check could not be settled.",
                    "gm",
                ))
                settled = None
                result.settled = None

    story_system, story_user = build_story_messages(
        db, action, seat_id=seat_id, settled=settled
    )
    if assist_mode == "muse":
        story_user += (
            "\n\nASSIST MODE: muse. Return vivid narration and advice only. "
            "Do not change campaign state: updates must be {} and proposals "
            "must be []. Do not claim you applied writes."
        )
    result.story_system = story_system
    result.story_user = story_user
    result.story_reply = complete_fn(
        story_system,
        story_user,
        lookup=False,
        scratch=scratch,
    )
    return result
