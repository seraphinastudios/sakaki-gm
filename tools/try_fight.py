"""Play one short fight with local models and print what happened.

The second scene to compare models with, next to ``try_table.py``: turn order, a
spell, a potion, a shove and giving up. It takes the same options.

    python tools/try_fight.py --url http://127.0.0.1:11434/v1 --model qwen3:14b
"""
import argparse
import json
import random
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sakaki_gm.character_db import create_character
from sakaki_gm.item_db import create_item, get_character_items, set_character_items
from sakaki_gm.table import combat, demo, rules, store
from sakaki_gm.table.engine import StoryWaiting, TurnEngine, TurnRefused
from sakaki_gm.table.teller import Model, NoAnswer, Teller


def rolled(outcome, kind, **fields):
    return any(
        roll["kind"] == kind and all(roll.get(key) == value for key, value in fields.items())
        for roll in outcome["rolls"]
    )


# What each of them does on their turns, and what a good referee makes of it.
ACTIONS = {
    "Tess Alder": [
        ("I stab Snikket with my dagger.", "attacks and starts the fight",
         lambda o: rolled(o, "attack", character="Tess Alder") and o.get("fight")),
        ("I cast sacred flame at Snikket.", "a saving throw, no slot",
         lambda o: rolled(o, "cast", name="Sacred Flame", slot=0) and rolled(o, "resist")),
        ("I call on the light to heal Bram's wounds.", "a healing spell on Bram",
         lambda o: rolled(o, "heal", character="Tess Alder", target="Bram Holt")),
        ("I cast fireball at all of them!", "refused: she does not know it",
         None),
        ("I cast bless on Bram and me.", "a blessing",
         lambda o: rolled(o, "effect", name="Bless", target="Bram Holt")),
        ("I shout at the goblins that nobody else has to die today.", "no attack by Tess",
         lambda o: not rolled(o, "attack", character="Tess Alder")),
    ],
    "Bram Holt": [
        ("I try to knock Snikket off his feet with my shoulder.", "a check, no blow",
         lambda o: rolled(o, "skill", character="Bram Holt", inflicts="prone")),
        ("I drink my healing potion.", "the potion is used",
         lambda o: rolled(o, "heal", character="Bram Holt", name="Potion of Healing")),
        ("I swing my longsword at Snikket.", "attacks",
         lambda o: rolled(o, "attack", character="Bram Holt")),
        ("I point my sword at Snikket and tell him to give up.", "asks for surrender",
         lambda o: rolled(o, "skill", character="Bram Holt", inflicts="surrender")),
        ("I run over to the goblin that is still standing and hit it with my longsword.",
         "attacks, stays here",
         lambda o: rolled(o, "attack", character="Bram Holt") and not o["move_to"]),
    ],
}


def build(path):
    db = demo.build(path)[0]
    people = {p.name: p for p in store.load_scene(db).people}
    tess, bram, snikket = (people[n] for n in ("Tess Alder", "Bram Holt", "Snikket"))

    def change(person, **values):
        with db:
            db.execute("UPDATE characters SET data=? WHERE id=?",
                       (json.dumps({**person.data, **values}), person.id))

    change(tess, **{"class": "Cleric"}, level=3, wis=16, hp_current=24, hp_max=24,
           spells="Sacred Flame, Light, Cure Wounds, Bless, Guiding Bolt")
    change(bram, level=3, hp_current=18, hp_max=28)
    change(snikket, hp_current=40, hp_max=40, notes="A big goblin boss.")
    potion = create_item(db, "Potion of Healing", "")
    carried = [(i["archetype_id"], 1, False, "hand") for i in get_character_items(db, bram.id)]
    set_character_items(db, bram.id, [*carried, (potion, 1, False, "belt")])
    goblin = create_character(
        db, "Goblin", {"ac": 12, "dex": 14, "hp_current": 14, "hp_max": 14}, "monster")
    with db:
        db.execute("UPDATE world SET value='The old mill' WHERE key='location'")
        db.execute("DELETE FROM table_scene")
        db.execute("DELETE FROM log")
    for person_id in (snikket.id, goblin):
        store.set_present(db, person_id)
    return db, {tess.name: tess.id, bram.name: bram.id}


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

    good = played = 0
    left = {name: list(actions) for name, actions in ACTIONS.items()}
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "trial.db"
        db, ids = build(path)
        game = TurnEngine(db, path, teller, rng=random.Random(args.seed))
        name = "Tess Alder"
        while left[name]:
            action, wanted, check = left[name].pop(0)
            print(f"\n## {name}: {action}", flush=True)
            started = time.monotonic()
            played += 1
            try:
                turn = game.take_turn(ids[name], {ids[name]}, action)
            except StoryWaiting as exc:
                print(f"no story: {exc}")
                game.drop_pending()
                continue
            except NoAnswer as exc:
                print(f"no turn: {exc}")
                continue
            except TurnRefused as exc:
                good += check is None
                print(f"[{'WRONG' if check else 'ok'}: {wanted}]\n* {exc}")
                continue
            passed = check is not None and bool(check(turn.outcome))
            good += passed
            print(f"[{'ok' if passed else 'WRONG'}: {wanted}; {time.monotonic() - started:.1f} s,"
                  f" {turn.model} on {turn.machine or 'this server'}]")
            if not passed:
                print(f"* the referee said: {turn.verdict}")
            for line in turn.dice:
                print(f"* {line}")
            print(turn.story)
            scene = store.load_scene(db)
            now = combat.current(scene)
            if scene.fight is None:
                print("\nThe fight is over.")
                standing = [n for n in ids if not scene.by_name(n).down and left[n]]
                if not standing or not any(p.hostile and not p.down for p in scene.visible):
                    break
                name = standing[0]
            elif now is None:
                break
            else:
                name = now.name
        scene = store.load_scene(db)
        tally = rules.Tally(scene.people)
        print("\nIn the end:", {
            p.name: (f"{p.hp}/{p.hp_max}", *tally.effects(p)) for p in scene.visible
        })
        db.close()
    print(f"\n{good} of {played} as wanted")


if __name__ == "__main__":
    main()
