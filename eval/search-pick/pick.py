#!/usr/bin/env python3
"""Does search help an agent open the right document?

For each question, a model sees what docs.search_live returns and names the one
document it would open first. Two versions of the engine are compared on the same
questions. This file holds no data: --data points at a private folder with

  corpora/<name>/.island-slices.json   a frozen copy of a project's docs
  questions.json                       [{corpus, q, style, expect: [doc id]}]
                                       an empty `expect` means nothing answers it

  python pick.py --engine OLD_CHECKOUT --data DIR --label old
  python pick.py --engine .            --data DIR --label new
  python pick.py --data DIR --compare old new

Needs the `claude` command line tool. Finished batches are kept, so an
interrupted run continues where it stopped.
"""
from __future__ import annotations

import argparse
import json
import random
import re
import subprocess
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BATCH = 10
PARALLEL = 6
TIMEOUT = 120
TOLERANCE = 0.02     # how much worse one model may get
SHOWN = ("id", "title", "tags", "status", "snippet")
PROMPT = """You are a coding agent. Each numbered case is independent: a question, and the documents a docs tool returned for it. For each case you may open ONE document first.
Reply with one line per case, "<case number>: <document id>", or "<case number>: NONE" if no listed document covers the question. No other text.

"""


def batches(count: int, run: int) -> list[list[int]]:
    order = list(range(count))
    random.Random(100 + run).shuffle(order)
    return [order[i:i + BATCH] for i in range(0, count, BATCH)]


def shown(answer: dict) -> dict:
    """What the model sees: the whole answer, without fields that never matter here."""
    out = {"results": [{k: h[k] for k in SHOWN if k in h} for h in answer["results"]]}
    if "drafts" in answer:
        out["drafts"] = [{k: h[k] for k in (*SHOWN, "note") if k in h} for h in answer["drafts"]]
    if "archive_matches" in answer:
        out["archive_matches"] = answer["archive_matches"]
    return out


def search_all(engine: Path, data: Path, questions: list[dict]) -> list[str]:
    sys.path.insert(0, str(engine.resolve()))
    import memo_bank as mb
    if Path(mb.__file__).resolve().parent != engine.resolve():
        raise SystemExit(f"loaded {mb.__file__}, not the engine asked for")
    feds = {name: mb.load_federation(mb.parse_registry(
                data / "corpora" / name / ".island-slices.json"))
            for name in sorted({q["corpus"] for q in questions})}
    return [json.dumps(shown(mb.fed_search_live(feds[q["corpus"]], q["q"])), ensure_ascii=False)
            for q in questions]


def parse_reply(text: str) -> dict[int, str]:
    found = re.findall(r"^\W*(?:Case )?(\d+)\W*:\s*[`*]*([\w-]+(?:\.[\w-]+)*)", text, re.M)
    return {int(number): choice for number, choice in found}


def ask(model: str, prompt: str) -> str:
    done = subprocess.run(
        ["claude", "-p", "--model", model, "--tools", "", "--strict-mcp-config",
         "--setting-sources", "", "--no-session-persistence",
         "--system-prompt", "Answer exactly as asked.", prompt],
        capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=TIMEOUT)
    return done.stdout if done.returncode == 0 else ""


def collect(args) -> int:
    questions = json.loads((args.data / "questions.json").read_text())
    answers = search_all(args.engine, args.data, questions)
    out = args.data / "out" / args.label
    out.mkdir(parents=True, exist_ok=True)

    def job(item) -> bool:
        model, run, number, batch = item
        path = out / f"{model}-{run}-{number}.json"
        if path.exists():
            return True
        prompt = PROMPT + "\n\n".join(
            f"### Case {n}\nQuestion: {questions[i]['q']}\nAnswer of the docs tool: {answers[i]}"
            for n, i in enumerate(batch, 1))
        for _attempt in range(2):
            try:
                picks = parse_reply(ask(model, prompt))
            except subprocess.TimeoutExpired:
                continue
            if set(picks) == set(range(1, len(batch) + 1)):
                path.write_text(json.dumps([
                    dict(model=model, run=run, question=i, pick=picks[n])
                    for n, i in enumerate(batch, 1)]))
                return True
        return False

    jobs = [(model, run, number, batch) for model in args.models.split(",")
            for run in range(args.runs)
            for number, batch in enumerate(batches(len(questions), run))]
    with ThreadPoolExecutor(PARALLEL) as pool:
        done = sum(pool.map(job, jobs))
    size = sum(map(len, answers)) // len(answers)
    print(f"{args.label}: {done} of {len(jobs)} batches done, {size} characters per answer")
    return 0 if done == len(jobs) else 1


def correct(question: dict, pick: str) -> bool:
    return pick in question["expect"] if question["expect"] else pick.upper() == "NONE"


def load_picks(data: Path, label: str) -> dict:
    """{model: {run: {question number: pick}}}"""
    picks = defaultdict(lambda: defaultdict(dict))
    for path in (data / "out" / label).glob("*.json"):
        for row in json.loads(path.read_text()):
            picks[row["model"]][row["run"]][row["question"]] = row["pick"]
    return picks


def interval(questions, gains: dict[int, float]) -> tuple[float, float]:
    """95% bootstrap interval, resampling documents: questions on one are not independent."""
    groups = defaultdict(list)
    for i, gain in gains.items():
        groups[questions[i]["corpus"], questions[i]["expect"][0]].append(gain)
    groups, rng, means = list(groups.values()), random.Random(7), []
    for _ in range(5000):
        sample = [g for group in rng.choices(groups, k=len(groups)) for g in group]
        means.append(sum(sample) / len(sample))
    means.sort()
    return means[125], means[4874]


def compare(data: Path, old: str, new: str) -> bool:
    questions = json.loads((data / "questions.json").read_text())
    picks = {label: load_picks(data, label) for label in (old, new)}
    models = sorted(picks[old])
    everything = set(range(len(questions)))
    for label in (old, new):
        if sorted(picks[label]) != models or not models:
            raise SystemExit(f"{label}: models differ or nothing was collected")
        for model in models:
            runs = picks[label][model]
            if len(runs) != len(picks[old][model]) or any(set(r) != everything for r in runs.values()):
                raise SystemExit(f"{label}/{model}: incomplete, run the collection again")
    known = [i for i in everything if questions[i]["expect"]]
    unknown = [i for i in everything if not questions[i]["expect"]]
    average, none = defaultdict(dict), defaultdict(int)
    for model in models:
        rate = {}
        for label in (old, new):
            runs = picks[label][model]
            rate[label] = {i: sum(correct(questions[i], r[i]) for r in runs.values()) / len(runs)
                           for i in everything}
            average[label][model] = sum(rate[label][i] for i in known) / len(known)
            none[label] += sum(correct(questions[i], r[i]) for r in runs.values() for i in unknown)
            per_run = [sum(correct(questions[i], r[i]) for i in known) for _, r in sorted(runs.items())]
            styles = {s: [rate[label][i] for i in known if questions[i]["style"] == s]
                      for s in ("sentence", "keywords")}
            print(f"{model:8} {label:6} right {average[label][model]:.3f}  runs {per_run} of {len(known)}  "
                  + "  ".join(f"{s} {sum(v) / len(v):.3f}" for s, v in styles.items() if v))
        gains = {i: rate[new][i] - rate[old][i] for i in known}
        low, high = interval(questions, gains)
        print(f"{model:8} change {sum(gains.values()) / len(known):+.3f}  95% interval {low:+.3f} to {high:+.3f}")
    total = {label: sum(average[label].values()) / len(models) for label in (old, new)}
    print(f"both models: {total[old]:.3f} -> {total[new]:.3f};  correct NONE: {none[old]} -> {none[new]}")
    passed = (total[new] > total[old]
              and all(average[new][m] >= average[old][m] - TOLERANCE for m in models)
              and none[new] >= none[old])
    print("PASS" if passed else "FAIL")
    return passed


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--engine", type=Path)
    ap.add_argument("--label")
    ap.add_argument("--models", default="haiku,sonnet")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--compare", nargs=2, metavar=("OLD", "NEW"))
    args = ap.parse_args()
    if args.compare:
        return 0 if compare(args.data, *args.compare) else 1
    if not (args.engine and args.label):
        ap.error("--engine and --label are needed unless --compare is used")
    return collect(args)


if __name__ == "__main__":
    raise SystemExit(main())
