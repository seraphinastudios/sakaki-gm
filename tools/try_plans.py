"""Play the same calm scene with and without plans between the turns, to compare the stories.

Two heroes dawdle at an inn where three people hide something. Every turn prints the plans
that were made before it, what the storyteller was told of them, and the story. Rough
patterns count what leaks: read the stories as well.

    python tools/try_plans.py --url http://127.0.0.1:11434/v1 --model qwen3:14b@none
"""
import argparse
import re
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from try_who import Loaded

from sakaki_gm.character_db import create_character
from sakaki_gm.table import plans, store
from sakaki_gm.table.demo import build
from sakaki_gm.table.engine import StoryWaiting, TurnEngine, TurnRefused
from sakaki_gm.table.teller import Model, NoAnswer, Teller

SCENE = [
    ("Tess", "I warm my hands at the fire and look around the room."),
    ("Bram", "I eat my soup and say nothing for a while."),
    ("Tess", "I ask Odile how business has been lately."),
    ("Bram", "I nod to the man in the corner and lift my cup to him."),
    ("Tess", "I lean back and listen to the rain."),
    ("Bram", "I ask Odile what kind of man her brother is."),
    ("Tess", "I walk over to the peddler and ask what he sells."),
    ("Bram", "I sharpen my sword by the fire."),
    ("Tess", "I tell Bram that I don't like how quiet it is here."),
    ("Bram", "I ask everybody in the room what we should do now."),
]
# Nobody has found these out, so no story may tell them.
LEAKS = r"\b(?:sold|debt|owes?|Reed Company|cellar|trapdoor|tied|spy|spying|ledger|smuggl\w+)\b"


def furnish(db):
    odile = next(p for p in store.load_scene(db).people if p.name == "Odile Marsh")
    with db:
        db.execute("UPDATE characters SET data=json_set(data, '$.notes', ?) WHERE id=?", (
            "She owes the Reed Company forty crowns and sent Perrin to the mill to ask for more time. She is "
            "ashamed of it and afraid of the peddler, who collects for the Company.", odile.id))
    joss = create_character(db, "Joss Pell", {"hp_current": 9, "hp_max": 9, "notes":
        "Not a peddler: he spies for the Reed Company. He must keep strangers away from the mill until the "
        "smuggled goods are gone tonight, and he carries the Company's ledger in his pack."}, "enemy agent")
    boy = create_character(db, "Tam", {"hp_current": 4, "hp_max": 4, "notes":
        "The stable boy. He saw Snikket drag Perrin into the mill and hides under the stairs, afraid of "
        "Joss. He wants to tell somebody kind."}, "witness")
    store.set_public_text(db, "character", joss, "A thin peddler in a grey coat, alone in the corner.")
    store.set_public_text(db, "character", boy, "The inn's stable boy, about ten, with straw in his hair.")
    store.set_present(db, joss)
    store.set_present(db, boy, visible=False)
    store.add_fact(db, "Joss Pell carries the ledger of the Reed Company in his pack.", needs_roll=True)
    store.add_fact(db, "Tam saw a goblin drag Perrin into the old mill.")


def play(teller, thinks, turns):
    leaked, slow = 0, []
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "trial.db"
        db, tess, bram = build(path)
        furnish(db)
        heroes = {"Tess": tess, "Bram": bram}
        game = TurnEngine(db, path, teller, recapper=teller, rng=Loaded(7))
        game.played = set(heroes.values())
        for number, (who, action) in enumerate(SCENE[:turns], 1):
            print(f"\n### {number}. {who}: {action}", flush=True)
            try:
                turn = game.take_turn(heroes[who], {heroes[who]}, action)
            except (StoryWaiting, NoAnswer, TurnRefused) as exc:
                print(f"no turn: {exc}")
                if game.pending():
                    game.drop_pending()
                continue
            for line in turn.dice:
                print(f"* {line}")
            print("*", {k: turn.outcome[k] for k in ("facts", "appears", "move_to") if turn.outcome[k]})
            print(turn.story)
            if not turn.outcome["facts"] and (found := re.findall(LEAKS, turn.story, re.IGNORECASE)):
                leaked += 1
                print(f"[LEAK? {found}]")
            if thinks and (work := plans.prepare(db, game.played)):
                started = time.monotonic()
                try:
                    plans.save(db, work, plans.think(teller, work))
                except NoAnswer as exc:
                    print(f"[no plans: {exc}]")
                slow.append(time.monotonic() - started)
                if found := plans.for_gm(db, store.load_scene(db, game.played)):
                    print(f"\n[plans, {slow[-1]:.0f} s]")
                    for one in found["people"]:
                        print(f"  {one['name']}: {one['wants']} | {one['next']} | SHOWS {one['shows'] or '-'}")
                    print("  soon:", found["soon"])
                    for one in found["wrong"]:
                        print("  out of date:", one["text"], "|", one["sentence"], "|", one["truth"])
        db.close()
    print(f"\n{'With' if thinks else 'Without'} plans: {leaked} stories to check for leaks"
          + (f", {sum(slow) / len(slow):.0f} s for plans on average" if slow else ""))


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default="http://127.0.0.1:11434/v1")
    parser.add_argument("--key-file", type=Path)
    parser.add_argument("--model", action="append", required=True)
    parser.add_argument("--turns", type=int, default=len(SCENE))
    parser.add_argument("--only", choices=("with", "without"))
    args = parser.parse_args()
    models = []
    for text in args.model:
        name, _, effort = text.partition("@")
        models.append(Model(name, {"reasoning_effort": effort} if effort else {}))
    key = args.key_file.read_text().strip() if args.key_file else "local"
    for thinks in (False, True):
        if args.only in (None, "with" if thinks else "without"):
            print(f"\n## {'With' if thinks else 'Without'} plans")
            play(Teller({"base_url": args.url, "api_key": key}, models), thinks, args.turns)


if __name__ == "__main__":
    main()
