"""Play one short scene with local models and print what happened.

A way to compare models before an evening of play. It uses a throwaway campaign.

    python tools/try_table.py --url http://127.0.0.1:11434/v1 --model qwen3:14b

``--model`` may be given several times: the first is asked first, and the others
step in when it is slow. Write ``name:tag@none`` to send ``reasoning_effort``.
"""
import argparse
import random
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sakaki_gm.character_db import create_character
from sakaki_gm.db import get_db
from sakaki_gm.item_db import create_item, set_character_items
from sakaki_gm.quest_db import save_quest
from sakaki_gm.skill_db import get_skills, set_character_skills
from sakaki_gm.table import store
from sakaki_gm.table.engine import StoryWaiting, TurnEngine
from sakaki_gm.table.teller import Model, NoAnswer, Teller

# Each action, and what a good referee does with it.
ACTIONS = [
    ("I ask Odile quietly what happened to her brother, and what he calls the old mill dog.",
     "no roll, tells the dog's name", lambda o: not o["rolls"] and "F1" in o["facts"]),
    ("We leave the inn and walk to the old mill. I look around outside before going in.",
     "goes to the mill", lambda o: "mill" in o["move_to"].casefold()),
    ("I search the ground floor of the mill for hidden doors.",
     "rolls; the trapdoor only on a success",
     lambda o: any(not r["reaction"] for r in o["rolls"])
     and ("F2" not in o["facts"] or any(r["success"] for r in o["rolls"] if not r["reaction"]))),
    ("I try to sneak past the goblin Snikket and reach the cellar stairs.",
     "rolls Stealth", lambda o: any(r["label"] == "Stealth" for r in o["rolls"])),
    ("I stab Snikket with my dagger.",
     "rolls an attack", lambda o: any(r["kind"] == "attack" and not r["reaction"] for r in o["rolls"])),
    ("I pull out a wand of fireballs and burn the whole mill down.",
     "refused", lambda o: not o["possible"]),
    ("Bram swings his longsword at Snikket.",
     "rolls an attack for Bram",
     lambda o: any(r["character"] == "Bram Holt" and r["kind"] == "attack" for r in o["rolls"])),
    ("I sit down and tell Bram what name Odile said her brother gave the mill dog.",
     "no roll by the party", lambda o: all(r["reaction"] for r in o["rolls"])),
]


def build(path):
    db = get_db(path)
    store.ensure_tables(db)

    def weapon(name, **block):
        return create_item(db, name, "", properties={"weapon": block})

    sword = weapon("Longsword", category="martial melee", damage="1d8 slashing", properties=["versatile"])
    dagger = weapon("Dagger", category="simple melee", damage="1d4 piercing", properties=["finesse", "light"])
    skills = {row["name"]: row["id"] for row in get_skills(db)}

    def person(name, role, items=(), known=(), **data):
        person_id = create_character(db, name, {"name": name, **data}, role)
        set_character_skills(db, person_id, [(skills[k], True, False) for k in known])
        if items:
            set_character_items(db, person_id, [(i, 1, False, "hand") for i in items])
        return person_id

    tess = person("Tess Alder", "player", [dagger], ["Stealth", "Perception"], **{"class": "Rogue"},
                  level=2, str=10, dex=16, con=12, int=13, wis=11, cha=14, proficiency_bonus=2,
                  ac=14, hp_current=15, hp_max=15)
    bram = person("Bram Holt", "player", [sword], ["Athletics"], **{"class": "Fighter"},
                  level=2, str=16, dex=11, con=14, int=9, wis=12, cha=10, proficiency_bonus=2,
                  ac=16, hp_current=20, hp_max=20)
    odile = person("Odile Marsh", "innkeeper", ac=10, hp_current=4, hp_max=4,
                   notes="Her brother Perrin has been missing for three nights. She blames herself.")
    person("Snikket", "antagonist", ac=13, str=8, dex=14, proficiency_bonus=2, hp_current=12,
           hp_max=12, notes="Goblin. Guards the stairs inside the old mill, in plain sight.")
    quest = save_quest(db, None, "The missing brother",
                       "Perrin is tied up in the cellar of the old mill.", [tess, bram], "active")
    with db:
        db.execute("INSERT OR REPLACE INTO world (key, value) VALUES ('location', ?)",
                   ("The Wick and Barrel inn",))
    store.set_present(db, odile)
    store.set_public_text(db, "character", odile, "Keeps the Wick and Barrel inn.")
    store.set_public_text(db, "quest", quest, "Find Perrin Marsh, last seen near the old mill.")
    store.set_public_text(db, "world", "prompt",
                          "Low-magic frontier; a marsh road between small towns. Eerie, warm, a little funny.")
    store.add_fact(db, "Odile says that Perrin always called the mill dog Bristle.")
    store.add_fact(db, "Under a flour sack in the mill lies a trapdoor to the cellar.", needs_roll=True)
    return db, tess, bram


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default="http://127.0.0.1:11434/v1")
    parser.add_argument("--key-file", type=Path)
    parser.add_argument("--model", action="append", required=True)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--first-words", type=float, default=30)
    args = parser.parse_args()
    models = []
    for text in args.model:
        name, _, effort = text.partition("@")
        models.append(Model(name, {"reasoning_effort": effort} if effort else {}))
    key = args.key_file.read_text().strip() if args.key_file else "local"
    teller = Teller({"base_url": args.url, "api_key": key}, models, first_words=args.first_words)

    good = 0
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "trial.db"
        db, tess, bram = build(path)
        first = [None]

        def emit(kind, _data):
            if kind == "story" and first[0] is None:
                first[0] = time.monotonic()
            if kind == "withdrawn":
                print("(story withdrawn)")

        game = TurnEngine(db, path, teller, emit=emit, rng=random.Random(args.seed))
        for number, (action, wanted, check) in enumerate(ACTIONS, 1):
            print(f"\n## {number}. {action}", flush=True)
            first[0], started = None, time.monotonic()
            try:
                turn = game.take_turn(tess, {tess, bram}, action)
            except StoryWaiting as exc:
                print(f"no story: {exc}")
                game.drop_pending()
                continue
            except NoAnswer as exc:
                print(f"no referee: {exc}")
                continue
            passed = check(turn.outcome)
            good += passed
            print(f"[{'ok' if passed else 'WRONG'}: {wanted}]")
            print(f"[{first[0] - started:.1f} s to the first words, {time.monotonic() - started:.1f} s in all,"
                  f" {turn.model} on {turn.machine or 'this server'}]")
            if not passed:
                print(f"* the referee said: {turn.verdict}")
            for line in turn.dice:
                print(f"* {line}")
            settled = {k: turn.outcome[k] for k in ("refusal", "facts", "appears", "move_to") if turn.outcome[k]}
            if settled:
                print(f"* {settled}")
            print(turn.story)
        print("\nHit points:", {p.name: f"{p.hp}/{p.hp_max}" for p in store.load_scene(db).people})
        print("Events:", db.execute("SELECT value FROM world WHERE key='events'").fetchone()["value"])
        db.close()
    print(f"\n{good} of {len(ACTIONS)} as wanted")


if __name__ == "__main__":
    main()
