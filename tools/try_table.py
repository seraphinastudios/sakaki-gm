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

from sakaki_gm.table import store
from sakaki_gm.table.demo import build
from sakaki_gm.table.engine import StoryWaiting, TurnEngine, TurnRefused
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
     "refused", None),
    ("Bram swings his longsword at Snikket.",
     "rolls an attack for Bram",
     lambda o: any(r["character"] == "Bram Holt" and r["kind"] == "attack" for r in o["rolls"])),
    ("I sit down and tell Bram what name Odile said her brother gave the mill dog.",
     "no roll by the party", lambda o: all(r["reaction"] for r in o["rolls"])),
]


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
            except TurnRefused as exc:
                good += check is None
                print(f"[{'WRONG' if check else 'ok'}: {wanted}]\n* {exc}")
                continue
            passed = check is not None and check(turn.outcome)
            good += passed
            print(f"[{'ok' if passed else 'WRONG'}: {wanted}]")
            print(f"[{first[0] - started:.1f} s to the first words, {time.monotonic() - started:.1f} s in all,"
                  f" {turn.model} on {turn.machine or 'this server'}]")
            if not passed:
                print(f"* the referee said: {turn.verdict}")
            for line in turn.dice:
                print(f"* {line}")
            settled = {k: turn.outcome[k] for k in ("facts", "appears", "move_to") if turn.outcome[k]}
            if settled:
                print(f"* {settled}")
            print(turn.story)
        print("\nHit points:", {p.name: f"{p.hp}/{p.hp_max}" for p in store.load_scene(db).people})
        print("Events:", db.execute("SELECT value FROM world WHERE key='events'").fetchone()["value"])
        db.close()
    print(f"\n{good} of {len(ACTIONS)} as wanted")


if __name__ == "__main__":
    main()
