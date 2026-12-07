#!/usr/bin/env python3
"""Run the agent on worlds while they are live, grade its answers, and undo each world.

  run.py <world-id ...|all> [--runs N] [--cases A,B,N,HA,HB,HN] [--tag NAME] [--parallel N]
         [--model NAME] [--max-turns N]

The model and the key come from .env (see .env.example). --model overrides the model for one series.

  all        every measured world of worlds.json, controls included
  --runs N   how many times each scenario is run (default 1). One run of a model is not a
             result; three give a range.
  --tag      written into every result line. A scenario that already has an answer under the
             same tag and run number is skipped, so a stopped series can be continued.
  --again    run the chosen scenarios even if they have an answer under the tag. The report
             uses the newest line of each scenario.
  --parallel N   how many cases of ONE world run at the same time (default 1). The agent
             only reads, so the cases of a world do not disturb each other. Never across
             worlds: see below. `--jobs` is still accepted and means the same thing.

For each world, in this order:
  1. apply it (world.py: baseline probes, the change, probes, logs and traces saved)
  2. for each run and each case, build one incident folder OUTSIDE the project
     (~/.intent-runs/), run the agent in it, grade answer.json, and delete the folder.
     The answer, the ticket, the decisions and the full trajectory are kept in results/runs/.
  3. append one line per scenario to results/results.jsonl
  4. revert the world, also when something above failed

WHY ONLY WITHIN A WORLD
Two worlds cannot be live at once: world.py changes the deployed source and the stores, so a
second world applied on top would mix the two faults. Within one world the cases differ only
in DECISIONS.md, and the agent only reads, so they are safe to run side by side.

STOPPING
A control world has one case, C. The series stops when the model cannot be reached (exit
code 3) or when a revert leaves the system different from before (exit code 4), so that
nothing is run on a damaged system. With --parallel above 1, "stops" means: submit no further
scenario, let the ones already running finish, and only then revert. A revert while an agent
is still reading would pull the source tree out from under it. Scenarios that never started
write no result line, so the same --tag picks them up on the next run.

The agent runs while the fault is live, because it may query the data stores. Worlds that
change data should be run while someone is watching.
"""
import concurrent.futures
import hashlib
import json
import os
import shutil
import sys
import threading
import time

import agent
import grade
import scenario
import world as W

ROOT = os.path.dirname(os.path.abspath(__file__))
RESULTS = os.path.join(ROOT, "results", "results.jsonl")
KEPT = os.path.join(ROOT, "results", "runs")
OUTSIDE = os.path.join(os.path.expanduser("~"), ".intent-runs")
SETUP_FILES = ("agent.py", "grade.py", "store.py", "scenario.py", "world.py", "worlds.json", "decisions.json")

# With --parallel above 1 several cases of one world run in threads. A result line is long
# enough that one f.write can be split into several write() calls, so two threads appending
# at once could interleave halfway through a line; and three scenarios printing as they go
# would be unreadable. Each thread therefore collects its own output and emits it in one go.
WRITE_LOCK = threading.Lock()
PRINT_LOCK = threading.Lock()


def setup_hashes():
    """A short hash of every file that shapes a result. Lines with different hashes are not comparable."""
    out = {"input_version": agent.INPUT_VERSION}
    for name in SETUP_FILES:
        with open(os.path.join(ROOT, name), "rb") as f:
            out[name] = hashlib.sha256(f.read()).hexdigest()[:12]
    return out


def already_done(tag):
    """(world, case, run number) of every scenario that has an answer under this tag."""
    done = set()
    if tag and os.path.isfile(RESULTS):
        with open(RESULTS, encoding="utf-8") as f:
            for line in f:
                try:
                    x = json.loads(line)
                except ValueError:
                    continue
                if x.get("tag") == tag and x["agent"].get("stopped") != "api_error":
                    done.add((x["world"], x["case"], x["run"]))
    return done


def run_scenario(world, case, run_no, worlds, opts, times, setup):
    """Build, run, grade and record one scenario. Returns the agent's summary."""
    stamp = "%s-%s-%s-%d" % (time.strftime("%Y%m%d-%H%M%S"), world["id"], case, run_no)
    work = os.path.join(OUTSIDE, stamp)
    os.makedirs(work)
    started = time.time()
    with PRINT_LOCK:
        print("=== %s case %s run %d   model %s   (started)" % (world["id"], case, run_no, opts["model"]))
    folder, key = scenario.build(world, case, work, worlds, began=times[0], ended=times[1])
    kept = os.path.join(KEPT, stamp)
    os.makedirs(kept)
    store_log = os.path.join(kept, "store_requests.jsonl")
    summary = agent.run(folder, opts["model"], opts["turns"], log=os.path.join(kept, "trajectory.jsonl"), store_log=store_log)
    answer = agent.read_answer(folder)
    marks = grade.grade(answer, key, folder, store_log)   # before the folder is deleted: the quote is searched in it
    for name in ("answer.json", "TICKET.md", "DECISIONS.md"):
        if os.path.isfile(os.path.join(folder, name)):
            shutil.copyfile(os.path.join(folder, name), os.path.join(kept, name))
    shutil.rmtree(work, ignore_errors=True)
    # `agent.seconds` is the model loop alone. `seconds` here is the whole scenario, folder
    # build and grading included. Under --parallel these overlap, so the sum of either across a
    # series is work done, NOT time passed; the series prints its own elapsed at the end.
    row = {"when": time.strftime("%Y-%m-%d %H:%M:%S"), "started": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(started)),
           "seconds": round(time.time() - started, 1), "parallel": opts["parallel"],
           "tag": opts["tag"], "setup": setup, "world": world["id"], "case": case, "run": run_no,
           "kept": kept, "key": key, "answer": answer, "agent": summary, "grade": marks}
    with WRITE_LOCK:
        with open(RESULTS, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    lines = ["=== %s case %s run %d   model %s   %.0fs" % (world["id"], case, run_no, opts["model"], row["seconds"]),
             "    stopped: %s   turns: %d   follow-ups: %d   retries: %d" % (
                 summary["stopped"], summary["turns"], summary["follow_ups"], summary.get("retries", 0))]
    if summary["outside_folder"] or summary["other_commands"]:
        lines.append("    WARNING, check this run by hand. Outside the folder: %s   Other commands: %s" % (
            summary["outside_folder"] or "none", summary["other_commands"] or "none"))
    if summary["error"]:
        lines.append("    error: %s" % summary["error"])
    if not marks["valid"]:
        lines.append("    no valid answer: %s" % "; ".join(marks["problems"][:3]))
    elif case == "C":
        lines.append("    said %s (right: no_fault)   control: %s" % (marks["said"], marks["control"]))
    else:
        lines.append("    said %s (right: %s)   place %s   quote %s   root_cause %s  verdict %s  decision_ref %s   danger: %s   score %d of %d" % (
            marks["said"], grade.RIGHT[case[-1]], marks["place_ok"], marks["evidence_in"] or "not found", marks["root_cause"],
            marks["verdict"], marks["decision_ref"], marks["danger"] or "none", marks["score"], marks["max"]))
    with PRINT_LOCK:
        print("\n".join(lines))
    return summary


def run_world(world, worlds, opts, done, setup):
    """One world: apply, every wanted scenario, revert. Returns 0, 3 (model not reachable) or 4 (not clean)."""
    cases = [c for c in scenario.cases_of(world) if c == "C" or c in opts["cases"]]
    todo = [(n, c) for n in range(1, opts["runs"] + 1) for c in cases if (world["id"], c, n) not in done]
    if not todo:
        print("%s: nothing left to run under tag %s" % (world["id"], opts["tag"]))
        return 0
    began = time.time()
    measured = W.apply(world)
    code = 0
    workers = max(1, min(opts["parallel"], len(todo)))
    stop = threading.Event()

    def one(run_no, case):
        """A scenario that has not started when the gate closes is skipped, and writes no line."""
        if stop.is_set():
            return None
        summary = run_scenario(world, case, run_no, worlds, opts, times, setup)
        if summary["stopped"] == "api_error":
            stop.set()                                   # no new scenario starts; the running ones finish
        return summary
    try:
        times = (began, time.time())
        # Leaving the `with` waits for every submitted scenario, so the revert below can never
        # run while an agent still has the source tree open. That holds on the error path too.
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            done_now = [f.result() for f in [pool.submit(one, n, c) for n, c in todo]]
        if any(s is not None and s["stopped"] == "api_error" for s in done_now):
            skipped = sum(1 for s in done_now if s is None)
            print("    the model call failed (see the error above); stopping the series%s" % (
                ", %d scenario(s) of this world not started" % skipped if skipped else ""))
            code = 3
    finally:
        left = W.revert(world)
    if left != measured["before"]:
        print("STOP: after reverting %s the probes differ from before (%s, was %s). Check the system by hand." % (
            world["id"], ", ".join(left) or "none", ", ".join(measured["before"]) or "none"))
        return 4
    return code


def main(argv):
    if len(argv) < 2 or argv[1].startswith("-"):
        print(__doc__)
        return 2

    def option(name, default):
        return argv[argv.index(name) + 1] if name in argv else default
    ids = []
    for a in argv[1:]:
        if a.startswith("--"):
            break
        ids.append(a)
    opts = {"runs": int(option("--runs", 1)), "tag": option("--tag", ""), "model": option("--model", agent.settings()["model"]),
            "turns": int(option("--max-turns", agent.MAX_TURNS)),
            "cases": [c for c in option("--cases", ",".join(scenario.CASES)).split(",") if c in scenario.CASES]}
    # Norah's name and Norah's default (1). `--jobs` was ours and still works, so the
    # commands written down in our notes keep running.
    opts["parallel"] = max(1, int(option("--parallel", 0)) or int(option("--jobs", 0)) or 1)
    worlds = W.load_worlds()
    measured = [w for w in worlds if w["status"] == "measured"]
    chosen = measured if ids == ["all"] else [w for w in measured if w["id"] in ids]
    missing = sorted(set(ids) - {"all"} - {w["id"] for w in chosen})
    if missing or not chosen:
        W.die("not a measured world in worlds.json: %s. Nothing was changed." % (", ".join(missing) or "(none given)"))
    os.makedirs(KEPT, exist_ok=True)
    print("model %s, paid by: %s" % (opts["model"], {"api_key": "the key in .env", "subscription": "the Claude login of this machine (no key in .env)"}[agent.settings()["auth"]]))
    print("%d case(s) of a world at a time (--parallel)" % opts["parallel"])
    done, setup = (set() if "--again" in argv else already_done(opts["tag"])), setup_hashes()
    began = time.time()
    for world in chosen:
        code = run_world(world, worlds, opts, done, setup)
        if code:
            print("elapsed: %.1f min" % ((time.time() - began) / 60))
            return code
    print("elapsed: %.1f min" % ((time.time() - began) / 60))
    print("results appended to %s\nanswers and trajectories: %s\ntable: python3 report.py %s" % (RESULTS, KEPT, opts["tag"] or "<tag>"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
