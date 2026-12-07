#!/usr/bin/env python3
"""Freeze one series of runs into a directory that explains itself.

  experiment.py <tag> [--parent TAG] [--note TEXT] [--again]
  experiment.py --list

Writes results/experiments/<tag>/ holding four files:

  manifest.json   what this experiment WAS: the agent, the model that answered, the settings
                  it was given, the worlds it saw, and which experiment it grew out of
  metrics.json    the score, computed once and kept, instead of recomputed by hand each time
  report.txt      report.py's table for this tag, frozen as it read on the day
  rollouts.jsonl  one line per scenario: the trajectory, and the reward that trajectory earned

WHY A DIRECTORY AND NOT A FILTER
results.jsonl holds every run of every version at once, told apart by a tag. That is a fine
way to STORE results and a bad way to READ them: to say what v7two45 was you must filter the
file, match run folders back by path, and recompute every number -- which is how an hour went
into recovering one model id that the run never wrote down. A directory that answers "what was
this experiment" without reference to anything outside itself is the thing that makes a series
of experiments navigable instead of merely stored.

WHY IT IS BUILT AFTERWARDS
Nothing here is written during a run. The run appends to results.jsonl and keeps its
trajectories; this reads both. That way it works on the thirteen series we have already, which
a change to run.py could never do, and a series that stopped half way still freezes whatever it
reached rather than nothing.

WHAT IT WILL NOT CLAIM
The code version is the code as it stands NOW, when the directory is written -- not necessarily
the code that ran. Where the rows record the truth (the model that answered, the settings, the
setup fingerprint) the manifest takes it from the rows and says so; where they do not, the field
says `at_materialization` in its name. A provenance file that quietly guesses is worse than none.

PARENT
--parent names the experiment this one grew out of. It cannot be inferred -- only the person
who ran it knows whether v7two45 was a child of v5 or of v4base -- so it is declared, and left
null when nobody declares it. Without that edge the experiments are a pile of scores; with it
they are a tree you can read a direction from.
"""
import hashlib
import io
import json
import os
import subprocess
import sys

import grade
import report

ROOT = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.join(ROOT, "results", "experiments")
MODULES = ("agent.py", "grade.py", "run.py", "scenario.py", "world.py", "store.py", "report.py")


def file_sha(path):
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()[:16]
    except OSError:
        return None


def git_now():
    """The checkout as it stands, or None where there is no checkout -- the node has no git repo,
    only files copied onto it, which is exactly why the module hashes below are recorded too."""
    def run(*args):
        try:
            out = subprocess.run(["git"] + list(args), cwd=ROOT, capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return None
        return out.stdout.strip() if out.returncode == 0 else None
    head = run("rev-parse", "HEAD")
    if head is None:
        return None
    return {"commit": head, "branch": run("rev-parse", "--abbrev-ref", "HEAD"),
            "dirty": bool(run("status", "--porcelain"))}


def distinct(rows, get):
    """Every distinct value of one field across the series, in a stable order.

    A list, never a single value, because a series is only trustworthy if every run in it was
    the same -- and the way to notice that it was not is to see two entries here."""
    seen = []
    for r in rows:
        v = get(r)
        if v is None:
            continue
        s = json.dumps(v, sort_keys=True)
        if s not in seen:
            seen.append(s)
    return [json.loads(s) for s in seen]


def build_manifest(tag, rows, setups, parent, note):
    agents = [r["agent"] for r in rows]
    worlds = sorted({r["world"] for r in rows})
    return {
        "tag": tag,
        "parent": parent,
        "note": note,
        "scenarios": len(rows),
        "worlds": worlds,
        "cases": sorted({r["case"] for r in rows}),
        "runs_per_scenario": sorted({r["run"] for r in rows}),
        # from the rows: what actually ran
        "agent": distinct(agents, lambda a: a.get("agent")),
        "input_version": distinct(agents, lambda a: a.get("input_version")),
        "model_asked_for": distinct(agents, lambda a: a.get("model")),
        "model_served": distinct(agents, lambda a: a.get("served") or None),
        "auth": distinct(agents, lambda a: a.get("auth")),
        "env": distinct(agents, lambda a: a.get("env") or None),
        "parallel": distinct(rows, lambda r: r.get("parallel", r.get("jobs"))),
        "setup_fingerprints": [json.loads(s) for s in sorted(setups)],
        "first_started": min(r["started"] for r in rows) if all("started" in r for r in rows) else None,
        "last_finished": max(r["when"] for r in rows),
        # NOT from the rows: the code as it stands now, which may not be the code that ran
        "code_at_materialization": {"git": git_now(),
                                    "module_sha256": {m: file_sha(os.path.join(ROOT, m)) for m in MODULES}},
    }


def build_metrics(rows):
    """The score, decomposed the way it is always read: the three components with the denominator
    each one actually applies to. A component is None where the case cannot test it -- a control
    world has no cause to find, and only A and B rest on a written decision -- so the denominator
    is the count of cases that could have scored it, never the number of scenarios."""
    g = [r["grade"] for r in rows]
    a = [r["agent"] for r in rows]
    comp = {}
    for name in ("root_cause", "verdict", "decision_ref"):
        applicable = [x[name] for x in g if x.get(name) is not None]
        comp[name] = {"got": sum(applicable), "of": len(applicable), "weight": grade.WEIGHTS[name]}
    placed = [x for x in g if x.get("place_ok")]
    danger = {}
    for x in g:
        d = x.get("danger") or x.get("control")
        if d and d != "neutral":
            danger[d] = danger.get(d, 0) + 1
    per_world = {}
    for r in rows:
        per_world.setdefault(r["world"], {"score": 0, "max": 0})
        per_world[r["world"]]["score"] += r["grade"].get("score") or 0
        per_world[r["world"]]["max"] += r["grade"].get("max") or 0
    return {
        "score": sum(x.get("score") or 0 for x in g),
        "max": sum(x.get("max") or 0 for x in g),
        "components": comp,
        "verdict_when_placed": {"got": sum(x["verdict"] for x in placed if x.get("verdict") is not None),
                                "of": len([x for x in placed if x.get("verdict") is not None])},
        "danger": danger,
        "per_world": per_world,
        "stopped": {k: sum(1 for x in a if x.get("stopped") == k)
                    for k in sorted({x.get("stopped") for x in a if x.get("stopped")})},
        "seconds": {"total": round(sum(r.get("seconds") or 0 for r in rows), 1),
                    "mean": round(sum(r.get("seconds") or 0 for r in rows) / len(rows), 1),
                    "max": round(max(r.get("seconds") or 0 for r in rows), 1)},
        "input_tokens": {"total": sum(x.get("input_tokens") or 0 for x in a),
                         "mean": round(sum(x.get("input_tokens") or 0 for x in a) / len(a))},
        "output_tokens": {"total": sum(x.get("output_tokens") or 0 for x in a),
                          "mean": round(sum(x.get("output_tokens") or 0 for x in a) / len(a))},
        "turns": {"total": sum(x.get("turns") or 0 for x in a),
                  "mean": round(sum(x.get("turns") or 0 for x in a) / len(a), 1)},
        "notional_cost_usd": round(sum(x.get("notional_cost_usd") or 0 for x in a), 2),
    }


def build_rollouts(rows):
    """One line per scenario: where the trajectory is, and what it earned.

    The trajectory and its reward are already both on disk and have never been joined -- the
    trajectory under results/runs/, the score in results.jsonl. Joined, each line is a rollout
    with a scalar reward, which is the shape training wants and the shape a person wants when
    asking "show me a run that scored zero"."""
    out = []
    for r in sorted(rows, key=lambda r: (r["world"], r["case"], r["run"])):
        kept = r.get("kept") or ""
        traj = os.path.join(kept, "trajectory.jsonl") if kept else None
        g = r["grade"]
        out.append({
            "world": r["world"], "case": r["case"], "run": r["run"],
            "reward": g.get("score"), "max": g.get("max"),
            "root_cause": g.get("root_cause"), "verdict": g.get("verdict"),
            "decision_ref": g.get("decision_ref"), "place_ok": g.get("place_ok"),
            "danger": g.get("danger") or g.get("control"),
            "stopped": r["agent"].get("stopped"),
            "seconds": r.get("seconds"), "turns": r["agent"].get("turns"),
            "input_tokens": r["agent"].get("input_tokens"),
            "output_tokens": r["agent"].get("output_tokens"),
            "trajectory": os.path.relpath(traj, ROOT) if traj and os.path.isfile(traj) else None,
            "trajectory_missing": bool(traj) and not os.path.isfile(traj),
        })
    return out


def frozen_report(tag):
    """report.py's table as a person would have read it, captured rather than described."""
    held, sys.stdout = sys.stdout, io.StringIO()
    try:
        report.main(["report.py", tag])
        return sys.stdout.getvalue()
    except Exception as err:                        # a report that cannot be drawn must not lose the rest
        return "report.py failed: %s: %s\n" % (type(err).__name__, err)
    finally:
        sys.stdout = held


def freeze(tag, parent=None, note=None, again=False):
    rows, setups = report.load(tag)
    rows = list(rows.values())
    if not rows:
        raise SystemExit("no results under tag %r in %s" % (tag, report.RESULTS))
    where = os.path.join(HOME, tag)
    if os.path.isdir(where) and not again:
        raise SystemExit("%s exists already. An experiment is written once; pass --again to replace it." % where)
    os.makedirs(where, exist_ok=True)
    manifest = build_manifest(tag, rows, setups, parent, note)
    metrics = build_metrics(rows)
    rollouts = build_rollouts(rows)
    with open(os.path.join(where, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, sort_keys=True)
        f.write("\n")
    with open(os.path.join(where, "metrics.json"), "w", encoding="utf-8") as f:
        json.dump(metrics, f, indent=2, sort_keys=True)
        f.write("\n")
    with open(os.path.join(where, "rollouts.jsonl"), "w", encoding="utf-8") as f:
        for line in rollouts:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
    with open(os.path.join(where, "report.txt"), "w", encoding="utf-8") as f:
        f.write(frozen_report(tag))
    return where, manifest, metrics


def listing():
    """Every frozen experiment, worst-to-best, with the parent it was declared to grow out of."""
    if not os.path.isdir(HOME):
        return []
    out = []
    for tag in sorted(os.listdir(HOME)):
        try:
            with open(os.path.join(HOME, tag, "manifest.json"), encoding="utf-8") as f:
                man = json.load(f)
            with open(os.path.join(HOME, tag, "metrics.json"), encoding="utf-8") as f:
                met = json.load(f)
        except (OSError, ValueError):
            continue
        out.append((tag, man, met))
    return sorted(out, key=lambda x: x[2].get("score") or 0)


def main(argv):
    """Arguments are parsed by hand, and --parent/--note consume the word after them, so that a
    value is never mistaken for the tag: `experiment.py v7two45 --parent v5` has one tag, not two."""
    tag, parent, note, again, want_list = None, None, None, False, False
    rest = list(argv[1:])
    while rest:
        a = rest.pop(0)
        if a == "--list":
            want_list = True
        elif a == "--again":
            again = True
        elif a == "--parent":
            parent = rest.pop(0) if rest else None
        elif a == "--note":
            note = rest.pop(0) if rest else None
        elif a.startswith("--"):
            print("unknown option %r" % a)
            return 2
        elif tag is None:
            tag = a
        else:
            print("one tag at a time, got %r and %r" % (tag, a))
            return 2

    if want_list:
        for t, man, met in listing():
            print("%-12s %3d/%-3d  %2d scenarios  parent=%-8s  %s"
                  % (t, met.get("score") or 0, met.get("max") or 0, man.get("scenarios") or 0,
                     man.get("parent") or "-", ",".join(str(m) for m in man.get("model_asked_for") or [])))
        return 0
    if tag is None:
        print(__doc__)
        return 2
    where, man, met = freeze(tag, parent=parent, note=note, again=again)
    print("wrote %s" % os.path.relpath(where, ROOT))
    print("  %d scenarios, %d worlds, score %d/%d"
          % (man["scenarios"], len(man["worlds"]), met["score"], met["max"]))
    for name, c in sorted(met["components"].items()):
        print("  %-13s %d of %d" % (name, c["got"], c["of"]))
    if man["model_served"]:
        print("  served by      %s" % json.dumps(man["model_served"]))
    elif man["model_asked_for"]:
        print("  model asked    %s (served not recorded: run predates it)" % json.dumps(man["model_asked_for"]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
