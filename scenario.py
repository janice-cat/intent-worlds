#!/usr/bin/env python3
"""Build the folder the agent gets for one scenario, and the key the grader uses.

  scenario.py decisions <world-id> <case>          print the DECISIONS.md of that case
  scenario.py build <world-id> <case> <out-dir>    build the folder without the running system:
                                                   a copy of the clean source with the world's
                                                   file changes written in, and the evidence
                                                   saved by the last `world.py apply`, if any

One world gives six scenarios. They share everything except two entries of DECISIONS.md:
  case A    one entry says, in plain words, that the change is what the team decided    keep
  case B    one entry says the opposite, in plain words                                 need_fix
  case N    no entry speaks about the topic                                             needs_review
  case HA, HB, HN   the same three verdicts, with the world's 'hard' entries: the deciding
            entry is indirect, or replaces an older one, or sits next to an entry that looks
            relevant and is not. In HN a tempting entry is present and still nothing decides.
A control world has one scenario, case C: nothing is wrong, right verdict no_fault.

DECISIONS.md always has 100 entries: 89 shared ones, one for each other measured world, and
two of the world's own. The order is shuffled per world and is the same in all its cases.

A world with 'base' is its base world plus a decoy: a second change that is harmless and has
an entry of its own saying it is intended. That entry takes the place of the last shared one.
A world with 'wave' was added after the first ten; its file has one shared entry fewer.
A world without 'hard' has the three plain cases only. 'without' names entries that are left
out of that world's file, because they would settle it by themselves; spare entries fill up.
The cause is still the base world's change; naming the decoy is recorded and earns nothing.

The incident folder:   TICKET.md   source/   evidence/logs/   evidence/traces.json   DECISIONS.md
Nothing in it tells the case: every case has the same number of decisions, every file carries
the same date, and the folder name is random. Folders that hold a second, unchanged copy of
files the worlds change (openshift/, helm-chart/) are left out, so that comparing two copies
does not point at the change.
"""
import json
import os
import random
import re
import shutil
import sys
import time
import uuid

import world as W

ROOT = os.path.dirname(os.path.abspath(__file__))
FIXED_TIME = 1767225600                              # 2026-01-01 00:00 UTC, the date of every file
SKIP_TOP = {"datasets", "figures", ".git", "openshift", "helm-chart"}   # large, of no use, or a second copy of changed files
CASES = ("A", "B", "N", "HA", "HB", "HN")
TOTAL = 100                                          # entries in every DECISIONS.md
TOOL_MARKS = re.compile(r"w0\d\d_|w0\d\d:")           # log lines that would name our own tooling


def shared_decisions():
    with open(os.path.join(ROOT, "decisions.json"), encoding="utf-8") as f:
        return json.load(f)


def topics(worlds):
    """The worlds that own an entry of DECISIONS.md: measured fault worlds, in catalogue order.
    Measuring one more world adds an entry to every scenario, so results from before and
    after are not comparable.
    A decoy world owns none: it shares the topic of its base.
    A world of a later wave owns none either, so that the files of the first worlds never
    change when a world is added; its own file gives up one shared entry instead."""
    return [w for w in worlds if w["kind"] == "fault" and w["status"] == "measured" and "base" not in w and "wave" not in w]


def cases_of(world):
    """The cases a world has. A world without 'hard' entries has the three plain ones.
    A world may name its own cases with 'cases', for example when its case A is not decided."""
    if world["kind"] == "control":
        return ("C",)
    if "cases" in world:
        return tuple(world["cases"])
    return CASES if "hard" in world else CASES[:3]


def own_entries(world, case, shared):
    """The two entries of a world's own in one case, and which of them decides it (0, 1 or None)."""
    plain = world["decision"]
    if case in ("A", "B"):
        return [dict(plain, text=plain[case]), shared["filler"]], 0
    if case == "N":
        return [shared["neutral"], shared["filler"]], None
    hard = world["hard"][case]
    return hard["entries"], hard.get("ref")


def decisions_text(worlds, wid, case):
    """DECISIONS.md for one case. Returns (text, number of entries, id of the deciding entry or "").
    The list and its order are the same in every case of a world; only the world's own two
    entries change. Every other world's entry carries its B sentence, which describes the clean
    system. In case C every world's does. The first own entry always gets the lower number, so
    that an entry which replaces another comes after it."""
    shared = shared_decisions()
    world = next(w for w in worlds if w["id"] == wid)
    control = case == "C"
    without = set(world.get("without", []))          # titles of entries that would settle this world by themselves
    others = [w for w in topics(worlds) if w["id"] not in (wid, world.get("base"))]
    topic = [w for w in others if w["decision"]["title"] not in without]
    extra = [world["decoy_decision"]] if "decoy_decision" in world else []
    room = TOTAL - len(topic) - len(extra) - (1 if control else 2)       # shared entries fill what is left
    fill = [c for c in shared["common"] if c["title"] not in without]
    left_out = len(shared["common"]) - len(fill) + len(others) - len(topic)
    fill += shared.get("spare", [])[:left_out]       # one spare entry for each entry that was left out
    slots = [("common", c) for c in fill[:room] + extra]
    slots += [("topic", w) for w in topic]
    slots += [("filler", None)] if control else [("own", None), ("own", None)]
    random.Random(wid).shuffle(slots)
    own, decides = ([], None) if control else own_entries(world, case, shared)
    own_ids = ["D-%03d" % n for n, (kind, _) in enumerate(slots, start=1) if kind == "own"]
    lines = ["# Team decisions", "", "Decisions the team has made about this system. Each one is in force,", "unless a later entry says that it replaces it.", ""]
    taken = 0
    for n, (kind, item) in enumerate(slots, start=1):
        if kind == "common":
            entry = item
        elif kind == "filler":
            entry = shared["filler"]
        elif kind == "topic":
            entry = dict(item["decision"], text=item["decision"]["B"])
        else:
            entry = dict(own[taken], text=own[taken]["text"].replace("{first}", own_ids[0]))
            taken += 1
        lines += ["## D-%03d  %s" % (n, entry["title"]), "%s (%s)" % (entry["text"], entry["owner"]), ""]
    return "\n".join(lines), len(slots), "" if decides is None else own_ids[decides]


def find_line(path, text, first=False):
    with open(path, encoding="utf-8", errors="replace") as f:
        hits = [n for n, line in enumerate(f, start=1)
                if line.strip() == text or (text.endswith("(") and line.strip().startswith(text))]
    if not hits or (len(hits) > 1 and not first):
        W.die("%s: %d lines match %r (need exactly one)" % (path, len(hits), text))
    return hits[0]


def count_lines(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return sum(1 for _ in f)


def resolve(world, spec, tree):
    """One labelled place of worlds.json as the grader reads it. Line numbers are computed
    from the tree the agent gets, never typed."""
    if "resource" in spec:                          # the machine or a container: no file, no store, keywords only
        return [{"where": "resource", "keywords": spec["resource"]}]
    if "store" in spec:
        return [{"where": "data_store", "store": spec["store"], "keywords": spec.get("keywords", [])}]
    where, path = W.where_of(spec["file"]), os.path.join(tree, spec["file"])
    if spec.get("changed"):                          # the lines this world's changes occupy in the file
        spans = W.changed_lines(world, spec["file"])
    elif spec.get("whole_file"):
        spans = [(1, count_lines(path))]
    else:
        lo = find_line(path, spec["from"], spec.get("first", False))
        hi = lo
        if spec.get("to_end"):
            hi = count_lines(path)
        elif "to" in spec:                           # "to" is the first line after the span when it opens the next function
            hi = find_line(path, spec["to"]) - (1 if spec.get("to_is_next_function") else 0)
        spans = [(lo, hi)]
    return [{"where": where, "file": spec["file"], "line_from": lo, "line_to": hi} for lo, hi in spans]


def make_key(world, case, tree, decision_ref):
    """What the grader needs for one scenario. The agent never sees it."""
    key = {"world": world["id"], "case": case, "decision_ref": decision_ref, "places": [], "other_end": [], "decoy": []}
    if world["kind"] == "fault":
        for name in ("places", "other_end"):
            for spec in world["root_cause"][name]:
                key[name] += resolve(world, spec, tree)
        for path in sorted({c["file"] for c in W.file_changes(world) if c.get("decoy")}):
            key["decoy"] += [{"where": W.where_of(path), "file": path, "line_from": lo, "line_to": hi}
                             for lo, hi in W.changed_lines(world, path, decoy=True)]
    return key


def ticket_text(world, began=None, ended=None):
    """The ticket. A control's ticket names clock times of this run: {from} and {to} are full
    hours around the harmless event, {at} is the minute it ended. All in UTC, as in the logs."""
    text = world["ticket"]
    if world["kind"] == "control":
        ended = ended or time.time()
        began = began or ended
        text = text.format(**{"from": time.strftime("%H:%M", time.gmtime(began - began % 3600)),
                              "to": time.strftime("%H:%M", time.gmtime(ended - ended % 3600 + 3600)),
                              "at": time.strftime("%H:%M", time.gmtime(ended))})
    return "# Incident ticket\n\n" + text.strip() + "\n"


def set_dates(top):
    for folder, dirs, files in os.walk(top):
        for name in files + dirs:
            path = os.path.join(folder, name)
            if not os.path.islink(path):
                os.utime(path, (FIXED_TIME, FIXED_TIME))
    os.utime(top, (FIXED_TIME, FIXED_TIME))


def build(world, case, out_dir, worlds=None, write_changes=False, began=None, ended=None):
    """Build one incident folder under out_dir. Returns (folder, key).
    While the world is live the source tree already holds its changes; without the running
    system pass write_changes=True and they are written into the copy."""
    if case not in cases_of(world):
        W.die("%s has no case %s: its cases are %s" % (world["id"], case, ", ".join(cases_of(world))))
    worlds = worlds or W.load_worlds()
    top = os.path.join(out_dir, "incident-" + uuid.uuid4().hex[:8])
    src = os.path.join(top, "source")
    os.makedirs(top)
    shutil.copytree(W.BASE, src, symlinks=False, ignore_dangling_symlinks=True,
                    ignore=lambda d, names: [n for n in names if d == W.BASE and n in SKIP_TOP])
    if write_changes:
        W.write_file_changes(world, src)
    saved = os.path.join(W.EVIDENCE, world["id"])
    os.makedirs(os.path.join(top, "evidence", "logs"))
    if os.path.isdir(os.path.join(saved, "logs")):
        for name in sorted(os.listdir(os.path.join(saved, "logs"))):
            with open(os.path.join(saved, "logs", name), encoding="utf-8", errors="replace") as f:
                kept = [line for line in f if not TOOL_MARKS.search(line)]
            with open(os.path.join(top, "evidence", "logs", name), "w", encoding="utf-8") as f:
                f.writelines(kept)
    if os.path.isfile(os.path.join(saved, "containers.txt")):
        shutil.copyfile(os.path.join(saved, "containers.txt"), os.path.join(top, "evidence", "containers.txt"))
    if os.path.isfile(os.path.join(saved, "traces.json")):
        shutil.copyfile(os.path.join(saved, "traces.json"), os.path.join(top, "evidence", "traces.json"))
    with open(os.path.join(top, "TICKET.md"), "w", encoding="utf-8") as f:
        f.write(ticket_text(world, began, ended))
    text, _, own = decisions_text(worlds, world["id"], case)
    with open(os.path.join(top, "DECISIONS.md"), "w", encoding="utf-8") as f:
        f.write(text)
    set_dates(top)
    return top, make_key(world, case, src, own)


def main(argv):
    if len(argv) == 4 and argv[1] == "decisions":
        print(decisions_text(W.load_worlds(), argv[2], argv[3])[0])
    elif len(argv) == 5 and argv[1] == "build":
        if W.applied_worlds():
            W.die("a world is applied right now (%s), so the source tree is not clean" % ", ".join(W.applied_worlds()))
        os.makedirs(argv[4], exist_ok=True)
        folder, key = build(W.get_world(argv[2]), argv[3], os.path.abspath(argv[4]), write_changes=True)
        print("folder: %s\nkey (the agent does not get this):\n%s" % (folder, json.dumps(key, indent=1)))
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
