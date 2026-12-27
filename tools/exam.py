"""Ask real models every sentence of the exam, and count what they understood.

    python tools/exam.py --url http://127.0.0.1:11434/v1 --model qwen3:14b --times 3

``--key-file`` names a file with the key, which is never printed. ``--model`` may be given several
times, as for ``try_table.py``. ``--only`` plays the lines whose name or text has these words.
``--write`` saves the answers of the first round to ``tests/recorded.json``. Every scene is invented,
so nothing of a real campaign can get into the recordings; the names of models and machines are left out.
"""
import argparse
import json
import sys
import tempfile
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

import exam  # noqa: E402
from recorded import AsNow, Recorder  # noqa: E402

from sakaki_gm.table import examples, reading  # noqa: E402
from sakaki_gm.table.meaning import Meaning  # noqa: E402
from sakaki_gm.table.teller import Model, NoAnswer, Teller  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default="http://127.0.0.1:11434/v1")
    parser.add_argument("--key-file", type=Path)
    parser.add_argument("--model", action="append", required=True)
    parser.add_argument("--times", type=int, default=1)
    parser.add_argument("--lines", type=Path, help="another file of sentences instead of tests/exam.jsonl")
    parser.add_argument("--only", default="")
    parser.add_argument("--side", type=int, default=1, help="how many sentences at the same time")
    parser.add_argument("--first-words", type=float, default=20)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--show", action="store_true", help="print the answers to what went wrong")
    parser.add_argument("--as-now", action="store_true", help="the game without the list, to compare; nothing is written")
    parser.add_argument("--everyday", action="store_true", help="first ask what small things each place has, as the table does")
    parser.add_argument("--meaning", default="", metavar="MODEL", help="an embedding model of the same server, to show the most similar solved sentences")
    args = parser.parse_args()
    if args.write and (args.as_now or args.lines or args.meaning or args.everyday):
        parser.error("only answers to the questions over the list, to tests/exam.jsonl and without solved sentences or everyday things are kept")
    models = []
    for text in args.model:
        name, _, effort = text.partition("@")
        models.append(Model(name, {"reasoning_effort": effort} if effort else {}))
    key = args.key_file.read_text().strip() if args.key_file else "local"
    lines = [line for line in exam.lines(args.lines) if args.only.casefold() in f"{line['name']} {line['say']}".casefold()]
    meaning = Meaning({"base_url": args.url, "api_key": key}, args.meaning) if args.meaning else None
    if meaning and not any(examples.COLLECTION.like(meaning, "I wait.", list(reading._DOES)) for _try in range(20)):
        parser.error("the embedding model does not answer, so no solved sentences would be shown")
    found, like = Counter(), examples.COLLECTION.like

    def counted(*asked):
        near = like(*asked)
        found[bool(near)] += 1
        return near

    examples.COLLECTION.like = counted
    seconds, recorded = [], {}
    small = None
    if args.everyday:
        with tempfile.TemporaryDirectory() as folder:
            small = exam.everyday(Teller({"base_url": args.url, "api_key": key}, models, first_words=args.first_words), Path(folder))
        print("\n".join(f"{place}: {', '.join(names)}" for place, names in small.items()))

    def one(job):
        line, number = job
        teller = Teller({"base_url": args.url, "api_key": key}, models, first_words=args.first_words)
        teller.meaning = meaning
        asker = (AsNow if args.as_now else Recorder)(teller, seconds=seconds)
        with tempfile.TemporaryDirectory() as folder:
            began = time.monotonic()
            try:
                came = exam.play_by_list(line, asker, Path(folder), not args.as_now, small)
            except NoAnswer as exc:
                came = {"after": [f"no answer: {str(exc)[:120]}"], "rolls": [], "refused": False}
            took = time.monotonic() - began
        if number == 0:
            recorded[line["name"]] = asker.kept
        return line, came, took, asker.kept

    jobs = [(line, number) for number in range(args.times) for line in lines]
    with ThreadPoolExecutor(args.side) as pool:
        played = list(pool.map(one, jobs))

    counts, wrong, harm = Counter(), defaultdict(list), []
    for line, came, _took, kept in played:
        want = exam.wanted(line, came)
        kind = ("asked" if came.get("asked") else "right" if came == want else
                "refused" if came["refused"] else "no answer" if "no answer" in str(came["after"]) else "wrong")
        counts[kind] += 1
        if kind == "wrong" and came["after"] != want["after"]:
            harm.append(line["name"])  # something is so that shouldn't be, or the other way round
        if kind != "right":
            wrong[line["name"]].append((kind, line, came, kept))
    for name, slips in wrong.items():
        kind, line, came, kept = slips[0]
        print(f"\n{len(slips)}x {kind}: {name} | {line['say']}")
        print(f"   wanted {line['after']} {line.get('rolls', [])} {'refused' if line.get('refused') else ''}")
        print(f"   came   {came['after']} {came['rolls']} {came.get('why', '')} {came.get('asked') or ''}")
        if args.show:
            for asked, answer in kept.items():
                print(f"      {asked} -> {json.dumps(answer['said'], ensure_ascii=False)}")
    print(f"\n{len(played)} sentences: " + ", ".join(f"{count} {kind}" for kind, count in counts.most_common()))
    print(f"   {len(harm)} left the world other than it should be: {', '.join(sorted(set(harm)))}")
    for what in sorted({what for what, _ in seconds}):
        took = sorted(value for kind, value in seconds if kind == what)
        print(f"   {what}: {len(took)} times, {took[len(took) // 2]:.1f} s in the middle, {took[-1]:.1f} s at most")
    if meaning:
        print(f"   solved sentences were shown {found[True]} times, and {found[False]} times there were none")
    if args.write:
        path = ROOT / "tests" / "recorded.json"
        old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        old.update(recorded)
        path.write_text(json.dumps(dict(sorted(old.items())), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
