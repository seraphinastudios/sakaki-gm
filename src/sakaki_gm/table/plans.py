"""Secret plans, made between the turns: what people of the story mean to do.

While nobody acts, a thinking model plans what the people here want and do next, and one
thing that could happen soon. It also points at notes that the story has overtaken. Code
keeps what it can check; a second question drops signs that would give a secret away.

A plan is an intention, never a fact. The referee reads all of it. The storyteller only gets
what could be noticed. No plan reaches a player's page or an event.
"""

from __future__ import annotations

import json
import re
from contextlib import suppress

from sakaki_gm.table import prompts, rules, store
from sakaki_gm.table.prompts import InvalidAnswer, _cut, _dump, _limited
from sakaki_gm.table.store import _TITLES, Person, Scene
from sakaki_gm.table.teller import NoAnswer

MOST_PEOPLE = 3
MOST_WRONG = 3
MOST_LETTERS = 240
# The referee may still use a plan when the players were quicker than the next one.
TURNS_KEPT = 3
SECONDS = 120
LINES = 16

PLANNER = f"""You plan ahead for the Game Master of a D&D table, in secret. Nobody acts right now.
Think about who wants what, and how the story gets nearer to its quests and its truth. Answer in JSON.
people: the people from "here" who matter most now, at most {MOST_PEOPLE}.
who: their name. wants: what they are after, in one short sentence.
next: what they do next at this place if nobody stops them, in one short sentence. It follows
from their notes and from what the story just told, and it changes something: they speak up,
come out, go to somebody, try to leave, hide a thing.
shows: the beginning of it, as everybody in the room sees or hears it: something they do or say, in one short
sentence that begins with their name. It is new, no mere look or mood, and does not give away why. Empty for whoever is hidden.
soon: one thing that could happen here within minutes and that gives the players a reason to act,
towards the quests and the truth. what: one short sentence. shows: its first sign, as above.
Plans are only intentions. Say nothing that needs dice to be true: no blows, no wounds, no deaths, no numbers.
Say nothing about what the players' characters do. Nobody who is "not_here" does anything.
Use only people, places and things that are named below; do not invent letters, keys or strangers.
Never repeat what the story has told already.
wrong: sentences in "texts" that are no longer true, because "true_now" says something else
about that person, such as dead, unconscious, somewhere else or in the party. "true_now" is always right. Give the
text's id, the sentence exactly as it is written there, and the person. What happened in the
past is not wrong. Usually there are none.
"""

JUDGE = """You check secret plans for a D&D table before they are used. Answer in JSON.
plans: for each id, invented is a thing, person or place that the plan needs and that neither "secrets"
nor "players_know" speaks of, such as a letter or a key. Otherwise it is "none".
signs: the players will read them, and nothing else of this. For each id, learns is what a player knows for certain after reading
only that sentence, such as "somebody got up". tells is the id of a secret that this alone states, or "none".
strikes is true when somebody in it strikes, shoots, lunges, grabs or casts a spell at somebody.
That somebody acts oddly, angrily or afraid, warns, or wants to leave may make players curious, but it states no secret.
notes: for each id, outdated is true when the sentence says that something is so now and "now" says it
is different. A sentence about the past, or one that "now" does not touch, is not outdated.
"""

FOR_REFEREE = """
INTENTIONS
What people of the story secretly want. No player knows it. It is never a reason to strike, and it
makes no action harder.
"""

# Small models heed what stands behind the action, not what the rules said long before it.
AFTER_THE_ACTION = """

WHAT OTHERS MEAN TO DO, unless the action stops them
{}
None of it has happened. When the action is calm, kind or asks for it, let it come true with your own means:
whoever is hidden and comes out or speaks up is in "appears" with "always"; whoever tells the party a secret of
theirs has it in "reveals" with "always". For all other plans do nothing. They change nothing about "reaction" or "move".
"""

FOR_STORYTELLER = """
MEANWHILE
What people here are about to do. Let one of these begin now, beside the action, unless what happened
speaks against it. Tell it in one sentence, without a reason for it, and leave open what comes of it:
"""


# --- making them ------------------------------------------------------------------------
# ``prepare`` and ``save`` run on the campaign's thread, ``think`` anywhere.


def _telling(db) -> tuple[str, int] | None:
    """The turn that was told last. Its key is never used again, unlike its number."""
    row = db.execute(
        "SELECT id, COALESCE(key, created_at) AS telling FROM table_turns "
        "LEFT JOIN table_tellings ON turn_id = id WHERE status='done' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return (row["telling"], row["id"]) if row else None


def _row(db) -> dict | None:
    row = db.execute("SELECT * FROM table_plans").fetchone()
    return {**dict(row), **json.loads(row["data"])} if row else None


def prepare(db, played=None) -> dict | None:
    """What a model needs to plan on from the last turn, or None when there is nothing to do."""
    told, before = _telling(db), _row(db)
    if told is None or before and before["telling"] == told[0]:
        return None
    scene = store.load_scene(db, played)
    if scene.fight:
        return None  # there, code moves everybody
    here = _able(scene)
    texts = _texts(scene)
    marked = [prompts._story_so_far([line]) for line in scene.lines[-LINES:]]
    known = {"told": prompts.newest(marked, 6000), **_public(scene)}
    situation = {
        "place": scene.location,
        "place_notes": _cut((scene.place or {}).get("description"), 800),
        "exits": _limited(scene.exits, 200),
        "players_characters": [p.name for p in scene.people if p.party and p not in here],
        "here": [{"name": p.name, "role": p.role, "enemy": p.hostile, "hidden": not p.visible,
                  "looks": rules.condition(p.hp, p.hp_max)} for p in here],
        "not_here": _limited([p.name for p in scene.people if not p.party and p not in here], 300),
        "true_now": _limited([_truth(scene, p) for p in scene.people], 900),
        "secrets_nobody_found_out": list(prompts.open_facts(scene).values()),
        "texts": texts,
        "players_know": _public(scene),
    }
    earlier = _fitting(db, scene)
    asked = f"SITUATION\n{_dump(situation)}\n\nSTORY SO FAR\n{known['told']}"
    return {
        "telling": told[0], "turn": told[1], "scene": scene, "here": here, "texts": texts,
        "secret": [*situation["secrets_nobody_found_out"], situation["place_notes"], *(
            text for name, text in texts.items() if name != "the recap")],
        "known": known, "asked": asked, "wrong": earlier["wrong"] if earlier else [],
    }


def think(teller, work: dict) -> dict:
    """Ask for plans, check them, and ask once more what would give a secret away."""
    scene, here = work["scene"], work["here"]
    short = {"type": "string"}
    schema = prompts._object({
        "people": {"type": "array", "maxItems": min(MOST_PEOPLE, len(here)), "items": prompts._object({
            "who": prompts._choice([p.name for p in here] or ["nobody"]),
            "wants": short, "next": short, "shows": short})},
        "soon": prompts._object({"what": short, "shows": short}),
        "wrong": {"type": "array", "maxItems": MOST_WRONG, "items": prompts._object({
            "text": prompts._choice(work["texts"] or ["none"]), "sentence": short,
            "who": prompts._choice([p.name for p in scene.people] or ["nobody"])})},
    })
    tries = []

    def read(raw):
        tries.append(raw)
        return _read(raw, work, last=len(tries) > 1)

    plans = teller.ask_json(
        [{"role": "system", "content": PLANNER}, {"role": "user", "content": work["asked"]}],
        schema, read, max_tokens=900, deadline=SECONDS, think=True).value
    _judge(teller, work, plans)
    return plans


def _read(raw, work: dict, last: bool) -> dict:
    """Keep what code can stand by. The first time, a model may try again when nothing is left."""
    if not isinstance(raw, dict):
        raise InvalidAnswer("Answer with an object.")
    scene, here = work["scene"], {p.name: p for p in work["here"]}
    words = _known_words(work["asked"])
    people, trouble = {}, []
    for entry in prompts._loose(raw, "people")[:MOST_PEOPLE]:
        entry = {key: " ".join(value.split()) for key, value in entry.items()}
        person = here.get(entry.get("who"))
        if person is None or person.id in people:
            continue
        if why := _unfit(entry.get("wants", ""), scene, words) or _unfit(entry.get("next", ""), scene, words):
            trouble.append(why)
            continue
        people[person.id] = {"id": person.id, "name": person.name, "wants": entry["wants"],
                             "next": entry["next"], "shows": _sign(entry, work, words)}
    entry = prompts._texts(raw.get("soon"))
    soon = None
    if what := " ".join(entry.get("what", "").split()):
        if why := _unfit(what, scene, words):
            trouble.append(why)
        else:
            soon = {"what": what, "shows": _sign(entry, work, words)}
    if not people and not soon and trouble and not last:
        raise InvalidAnswer(trouble[0])
    wrong = [one for entry in prompts._loose(raw, "wrong") if (one := _outdated(entry, work))]
    return {"people": list(people.values()), "soon": soon, "wrong": wrong[:MOST_WRONG]}


def _judge(teller, work: dict, plans: dict) -> None:
    """A second question about what code cannot see. Only what it finds in order is kept."""
    made = [one for one in (*plans["people"], plans["soon"]) if one]
    found = {
        "plans": {f"p{n}": f"{one.get('next') or one['what']} {one['shows']}".strip() for n, one in enumerate(made)},
        "signs": {f"s{n}": one["shows"] for n, one in enumerate(made) if one["shows"]},
        "notes": {f"n{n}": {"sentence": one["sentence"], "now": one["truth"]}
                  for n, one in enumerate(plans["wrong"])},
    }
    secrets = {f"x{n}": text for n, text in enumerate(filter(None, work["secret"]))}
    words = _known_words(work["asked"]) | {"none"}
    asks = {"plans": ("invented", {"type": "string"}, "none"),
            "signs": ("tells", prompts._choice(["none", *secrets]), "none"),
            "notes": ("outdated", {"type": "boolean"}, True)}
    schema = prompts._object({
        key: prompts._object({name: prompts._object({
            **({"learns": {"type": "string"}, "strikes": {"type": "boolean"}} if key == "signs" else {}), asks[key][0]: asks[key][1]})
            for name in ids})
        for key, ids in found.items() if ids})
    fine = {}

    def read(raw):
        for key, ids in found.items():
            for name in ids:
                said, wanted = raw[key][name][asks[key][0]], asks[key][2]
                if key == "signs" and raw[key][name]["strikes"] is not False:
                    said = "a blow"  # only dice and code decide about those
                # Some models name a person here whom everybody knows.
                fine[name] = said == wanted or key == "plans" and words.issuperset(_split(said))

    if any(found.values()):
        asked = {"players_know": work["known"], "secrets": secrets, **found}
        with suppress(NoAnswer):
            teller.ask_json(
                [{"role": "system", "content": JUDGE}, {"role": "user", "content": _dump(asked)}],
                schema, _checked(read), max_tokens=700, deadline=SECONDS, think=True)
    for n, one in enumerate(made):
        one["fine"] = fine.get(f"p{n}", False)
        if not fine.get(f"s{n}"):
            one["shows"] = ""
    plans["people"] = [one for one in plans["people"] if one.pop("fine")]
    plans["soon"] = plans["soon"] if plans["soon"] and plans["soon"].pop("fine") else None
    wrong = [one for n, one in enumerate(plans["wrong"]) if fine.get(f"n{n}")]
    told = {one["sentence"] for one in wrong}
    # What was found earlier stays while it holds.
    plans["wrong"] = [*wrong, *(one for one in work["wrong"] if one["sentence"] not in told)][:2 * MOST_WRONG]


def _checked(read):
    """Whatever has another shape than the schema is an answer to ask for again."""
    def safely(raw):
        try:
            return read(raw)
        except (KeyError, TypeError) as exc:
            raise InvalidAnswer("Answer for every id.") from exc
    return safely


def save(db, work: dict, plans: dict) -> bool:
    """False when the story went on, or was undone, while the model was thinking."""
    row = _row(db)
    if _telling(db) != (work["telling"], work["turn"]) or row and row["telling"] == work["telling"]:
        return False
    _put(db, work["telling"], work["turn"], work["scene"].location, plans)
    return True


def clear(db) -> None:
    """No plans until the next turn has been told."""
    if told := _telling(db):
        _put(db, *told, store.load_scene(db).location, {"people": [], "soon": None, "wrong": []})


def _put(db, telling: str, turn: int, place: str, plans: dict) -> None:
    with db:
        db.execute("INSERT OR REPLACE INTO table_plans (id, telling, turn_id, place, data) "
                   "VALUES (1, ?, ?, ?, ?)",
                   (telling, turn, place, json.dumps(plans, ensure_ascii=False)))


# --- what code can check -----------------------------------------------------------------


def _able(scene: Scene) -> list[Person]:
    """Who is here and can do something. Companions without a player count, too."""
    return [p for p in scene.people if p.here and not p.player and not p.down][:8]


def _truth(scene: Scene, person: Person) -> str:
    """What code knows for certain, in one sentence."""
    how = "dead" if person.dead else "unconscious" if person.down else "alive and awake"
    where = ("travels with the party" if person.party
             else f"is here, at {scene.location or 'this place'}" if person.here
             else f"is not here but at {person.place}" if person.place else "is not here")
    return f"{person.name} is {how} and {where}."


def _texts(scene: Scene) -> dict[str, str]:
    """What somebody wrote and the story may have overtaken."""
    found = {
        "the recap": _cut(prompts.newest(scene.recap.split("\n"), 1500), 1500),
        **{f"the notes on {p.name}": prompts._gm_notes(p) for p in scene.people if not p.player},
        **{f"the quest {q['name']}": _cut(q["description"], 400) for q in scene.quests},
        **{f"the note {n['title']}": _cut(n["content"], 800) for n in scene.notes},
        "the world": _cut(scene.world, 1000),
    }
    return dict(_limited([entry for entry in found.items() if entry[1]], 3000))


def _public(scene: Scene) -> dict:
    """What the players know, besides the story."""
    return {
        "world": _cut(scene.world_public, 1500), "place": _cut((scene.place or {}).get("public"), 600),
        "people": _limited([f"{p.name}: {_cut(p.public, 200)}" for p in scene.people if p.seen], 800),
        "quests": _limited([_cut(q["public"], 300) for q in scene.quests if q["public"]], 400),
        "handouts": _limited([_cut(n["public"], 300) for n in scene.notes if n["public"]], 400),
        "found_out": _limited(scene.known, 400),
    }


def _names(person: Person) -> str:
    """A pattern for anything that means this person."""
    words = {person.name, person.sheet_name, *(
        word for word in person.name.split() if len(word) > 2 and word.casefold() not in _TITLES)}
    return rf"(?<!\w)(?:{'|'.join(re.escape(word) for word in sorted(words, key=len, reverse=True))})(?!\w)"


def _known_words(text: str) -> set[str]:
    return {word.removesuffix("'s") for word in _split(text)}


def _split(text: str) -> list[str]:
    return re.findall(r"[^\W\d_]+(?:'[^\W\d_]+)?", text.casefold().replace("’", "'"))


def _unfit(text: str, scene: Scene, words: set[str]) -> str:
    """Why this cannot be a plan, or nothing."""
    if not text or len(text) > MOST_LETTERS:
        return "Every plan is one short sentence."
    bare = text
    for person in scene.people:
        bare = re.sub(_names(person), "Somebody", bare)
        if person.dead and re.search(_names(person), text):
            return f"{person.name} is dead. Plan without them."
        if (person.player or not person.here or person.down) and re.search(
                rf"(?:^|[.;!?]\s+){_names(person)}(?!['’])", text):
            return f"{person.name} cannot act in a plan. Plan only for people who are here."
    if re.search(r"\d", bare):
        return "Plans have no numbers."
    # A name begins with a capital letter in the middle of a sentence.
    for found in re.finditer(r"(?<=[\w,;'’)] )[A-Z][^\W\d_]+", bare):
        if found[0] != "Somebody" and found[0].casefold() not in words:
            return f"Nobody and nothing is called {found[0]}. Use only names from the situation."
    return ""


def _sign(entry: dict, work: dict, words: set[str]) -> str:
    """What may show of a plan, or nothing if it is unfit or uses a word only secrets have."""
    text, scene = " ".join(entry.get("shows", "").split()), work["scene"]
    if not text or _unfit(text, scene, words):
        return ""
    if any(not p.seen and re.search(_names(p), text) for p in scene.people):
        return ""
    if re.search("[\u2e80-\uffff]", text):
        return ""  # without spaces between the words, the next line would miss everything
    secret = {word for text in work["secret"] for word in _split(text) if len(word) > 4}
    return "" if (secret - set(_split(_dump(work["known"])))) & set(_split(text)) else text


def _outdated(entry: dict, work: dict) -> dict | None:
    """The model points at a sentence and a person. What is true instead, code says."""
    scene, sentence = work["scene"], entry.get("sentence", "").strip()
    person = scene.by_name(entry.get("who"))
    if (person is None or len(sentence) < 10 or re.search(r"[.!?]\s", sentence) or sentence not in work["texts"].get(entry.get("text"), "")
            or not re.search(_names(person), sentence + " " + entry["text"])):
        return None
    return {"text": entry["text"], "sentence": sentence, "id": person.id, "truth": _truth(scene, person)}


# --- using them ---------------------------------------------------------------------------


def _fitting(db, scene: Scene) -> dict | None:
    """What still holds of the plans, whatever happened or was edited since."""
    row, told = _row(db), _telling(db)
    if row is None or told is None:
        return None
    able = {p.id: p.name for p in _able(scene)}
    fresh = (row["place"] == scene.location and 0 <= told[1] - row["turn_id"] < TURNS_KEPT
             and not scene.fight)
    texts = _texts(scene)
    people = {p.id: p for p in scene.people}
    return {
        "turn": row["turn_id"], "newest": row["telling"] == told[0],
        "people": [one for one in row["people"] if fresh and able.get(one["id"]) == one["name"]],
        "soon": row["soon"] if fresh else None,
        "wrong": [one for one in row["wrong"] if one["sentence"] in texts.get(one["text"], "")
                  and one["id"] in people and _truth(scene, people[one["id"]]) == one["truth"]],
    }


def for_gm(db, scene: Scene) -> dict | None:
    """For the page with the secrets, or None while there is nothing to show."""
    found = _fitting(db, scene)
    return found if found and (found["people"] or found["soon"] or found["wrong"]) else None


def for_referee(db, scene: Scene, messages: list[dict]) -> list[dict]:
    """The referee knows all secrets, so also these."""
    found = _fitting(db, scene)
    if not found:
        return messages
    lines = [f"- {one['name']} wants: {one['wants']} Next: {one['next']}" for one in found["people"]]
    if found["soon"]:
        lines.append(f"- Could happen soon: {found['soon']['what']}")
    text = FOR_REFEREE + "\n".join(lines) + "\n" if lines else ""
    if found["wrong"]:
        text += "\nOUT OF DATE\n" + "\n".join(
            f"- “{one['sentence']}” in {one['text']}. True now: {one['truth']}" for one in found["wrong"]) + "\n"
    # Named there, an enemy's plan makes models strike back at harmless words.
    friendly = {p.id: "" if p.visible else " (hidden)" for p in scene.people if not p.hostile}
    mean = [f"- {one['name']}{friendly[one['id']]}: {one['next']}"
            for one in found["people"] if one["id"] in friendly]
    *others, last = _add(messages, text)
    if mean:
        last = {**last, "content": last["content"] + AFTER_THE_ACTION.format("\n".join(mean))}
    return [*others, last]


def _public_plans(db, scene: Scene, outcome: dict) -> tuple[list[str], list[str]]:
    """Signs that may begin now, and what is true whatever the recap says."""
    found = _fitting(db, scene)
    if not found or not found["newest"] or outcome.get("arrivals"):
        return [], []
    signs = []
    blows = any(roll["kind"] == "attack" for roll in outcome["rolls"])
    if not outcome["move_to"] and not outcome.get("fight") and not blows:
        seen = {p.id for p in scene.visible}
        signs = [f"{one['name']}: {one['shows']}" for one in found["people"]
                 if one["shows"] and one["id"] in seen]
        if found["soon"] and found["soon"]["shows"]:
            signs.append(found["soon"]["shows"])
    met = {p.id for p in scene.people if p.party or p.visible}
    return signs, [one["truth"] for one in found["wrong"]
                   if one["text"] == "the recap" and one["id"] in met]


def for_storyteller(db, scene: Scene, outcome: dict, messages: list[dict]) -> list[dict]:
    """Only what anybody could notice, once, and only while the scene stays calm."""
    signs, true = _public_plans(db, scene, outcome)
    listed = lambda lines: "".join(f"- {line}\n" for line in lines)  # noqa: E731
    text = FOR_STORYTELLER + listed(signs) if signs else ""
    if true:
        text += "\nTRUE NOW, WHATEVER \"EARLIER\" SAYS\n" + listed(true)
    return _add(messages, text)


def for_checker(db, scene: Scene, outcome: dict) -> list[str]:
    """What the storyteller was told, so that nobody takes it for a slip."""
    signs, true = _public_plans(db, scene, outcome)
    return [*(f"This may begin now, so it is fine: {sign}" for sign in signs), *true]


def _add(messages: list[dict], text: str) -> list[dict]:
    system, *others = messages
    return [{**system, "content": system["content"] + text}, *others] if text else messages


# --- at the table ---------------------------------------------------------------------------


def watch(table) -> None:
    """Plan after every turn that was told, once, while nobody acts and nothing else runs."""
    from sakaki_gm.table.host import Busy  # it needs the engine, which needs this file

    helper, owner = table.helper, (table.number, None)
    if helper is None:
        return
    asked = [None]  # the telling the last job was for

    def stop(engine=None) -> None:
        """At a pause, or when the story is no longer where the plans begin."""
        job = helper.find("plans", owner)
        if job and (engine is None or _telling(engine.db) != asked[0]):
            job.cancel()

    def begin(engine) -> None:
        if engine.is_checking:
            return  # plans follow the story as it stays; the end of the check calls this again
        job = helper.find("plans", owner)
        if job and job.state != "cancelled" and _telling(engine.db) == asked[0]:
            return
        work = prepare(engine.db, {c for seat in table.seats.all() for c in seat.characters})
        if work is None:
            return
        asked[0] = work["telling"], work["turn"]

        def keep(plans) -> None:
            def write(same) -> None:
                if save(same.db, work, plans):
                    table.publish("changed", {}, to="gm")

            with suppress(Busy):
                table.start(write)

        with suppress(Busy):
            helper.start("plans", owner, lambda teller, _job: think(teller, work), keep, yields=True)
        if table.status == "paused":
            stop()  # the pause came between

    def look(kind, data, _to) -> None:
        if kind == "status" and data["status"] == "paused":
            stop()

    table.after_change(stop)
    table.watch(look)
    table.when_ready(begin)


def _clear(request) -> dict:
    table = request.table
    if table.helper and (job := table.helper.find("plans", (table.number, None))):
        job.cancel()
    table.call(lambda engine: clear(engine.db))
    table.publish("changed", {}, to="gm")
    return {}


def register(app) -> None:
    app.route("POST", "/api/gm/plans/clear", _clear, who="gm")
    app.for_each_table(watch)
