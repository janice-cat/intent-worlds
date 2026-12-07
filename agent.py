#!/usr/bin/env python3
"""The baseline agent: one prompt, one model, one loop. The loop is Claude Code in headless mode.

  agent.py <incident-folder> [--model NAME] [--max-turns N]

Which model is called, and with which key, is read from the file .env next to this file.
Each person fills in their own copy; it is never committed (see .env.example).

Everything the agent is told is in this file: PROMPT, ANSWER_FORMAT and STORE_TOOL. A change
to any of them is a new agent; raise INPUT_VERSION so that results are not mixed.

What stays ours around the loop:
  the limits   file tools, plus ONE command: python3 store.py '<json>' (store.py, read-only and limited)
  the check    answer.json is checked against the format; if it does not pass, the agent is told
               why and may write it again, at most MAX_FOLLOW_UPS times
  the audit    every tool call is listed; a path outside the incident folder, or any other
               command that ran, is reported. Claude Code itself lets plain read commands
               (ls, grep, cat) run inside the folder and refuses the rest; refused calls are counted. The audit DETECTS a step outside the folder; it does not
               prevent one. run.py therefore builds the folder outside the project.
  the budget   one scenario gets BUDGET_S of wall clock, follow-ups and retry waits included.
               Running out is a RESULT, not a failure of ours: the run stops with
               `stopped` = over_budget, no answer is accepted, and grade.py scores it like any
               other missing answer -- valid False, verdict 0. It does NOT stop the series.
  the retry    a model call that fails is tried once more after RETRY_WAIT_S. The usual causes
               -- rate limit, overloaded, a dropped connection -- pass in seconds, and only
               after the retry also fails is the run marked api_error and the series stopped.
               The count is in `retries`. What the agent is SHOWN is unchanged from v4; the
               bump to INPUT_VERSION 5 marks the harness around it, not the folder, because
               run.py is not in run.py's SETUP_FILES and would otherwise leave no trace.
A key that is set in the shell and not in .env is never passed on, so that a run cannot be
billed to a key nobody chose. With no key in .env, the Claude login of this machine is used.
"""
import json
import os
import re
import subprocess
import sys
import time

import grade

HERE = os.path.dirname(os.path.abspath(__file__))
INPUT_VERSION = 9              # 1: first baseline (fix proposed, four verdicts). 3: this format. 4: the changed side is named as the cause. 2 was planned and never run.
                               # 5: the harness (jobs, retry). 6: BUDGET_S 1800 -> 420. 7: two agents in one file.
                               # 8 was "locate is told to search before it reads". Measured on 5 scenarios (tag v8grep): 0/25 against
                               # 5/25, and W-004 A fell from a full 5 to 0. Reverted; 8 is retired rather than reused, so that the
                               # v8grep rows keep their meaning. What the agent is shown is v7 again, but agent.py's hash differs
                               # from the v7two45 runs because of the env recording below, which the agent never sees.
                               # 9: locate decides FIRST whether the symptom is one the code could produce, and stops
                               # reading source/ once a dozen files have yielded no candidate. The OPPOSITE of 8, and it
                               # is what the trajectories say: on the four worlds 4.5 never solves it touched source/
                               # 48-93 times, while 5.5 touched it 1-35 times and queried the stores instead. 8 pushed
                               # it further into the source tree, which is why 8 scored 0. PROMPT (the single-agent
                               # baseline) is deliberately NOT changed: it is the anchor the Haiku series is read against.
                               # 5: the folder the agent sees is unchanged from 4. What moved is the harness around it --
                               # the cases of one world now run side by side (run.py --jobs) and a failed model call is
                               # retried once. run.py is NOT in the setup fingerprint, so bumping this is the only mark
                               # a later reader has that these runs came from a different harness than v4.
                               # 6: the folder is STILL unchanged. BUDGET_S fell from 1800 to 420 seconds per scenario.
                               # agent.py is in the fingerprint, so the hash already marks it -- this bump is for the
                               # reader scanning input_version, because the budget changes which answers arrive at all:
                               # on the v5 numbers it costs Haiku nothing and costs Inkling 4 to 7 right answers.
                               # 7: this file now holds TWO agents. `baseline` is unchanged -- same prompt, same
                               # folder, same loop. `two-stage` splits the work: one agent loop finds the place,
                               # then a second call, which is shown the place and DECISIONS.md and nothing else,
                               # decides the verdict. Which one ran is in each row's `agent` field, so the two are
                               # told apart per row; this number marks that the file can now produce either.
ENV_FILE = os.path.join(HERE, ".env")
DEFAULT_MODEL = "haiku"
DEFAULT_AGENT = "baseline"     # which agent runs: "baseline" or "two-stage". .env may say INTENT_AGENT=two-stage
ADJUDICATE_TURNS = 6           # stage 2 is shown no folder and has one tool; a handful of turns is plenty
MAX_STAGE_TRIES = 2            # how often ONE stage is asked again when what it wrote does not pass the guard
PASSED_ON = ("ANTHROPIC_", "CLAUDE_")          # lines of .env with these prefixes go to the `claude` program
MAX_TURNS = 50
MAX_FOLLOW_UPS = 4
MAX_RETRIES = 1                # a failed model call is tried again this many times before the series stops
RETRY_WAIT_S = 20              # the usual causes -- rate limit, overloaded, a dropped connection -- pass
BUDGET_S = 420                 # 7 minutes of wall clock for ONE scenario, follow-ups and retry waits included
OVER_BUDGET = "over budget"    # the prefix that marks the budget running out, so it is never read as an api_error
TOOLS = "Read,Grep,Glob,Write,Bash"                 # the only built-in tools the model is shown
ALLOWED = ["Read", "Grep", "Glob", "Write", "Bash(python3 store.py:*)"]
DENIED = ["WebFetch", "WebSearch", "Task", "Edit", "NotebookEdit"]
PATH_TOOLS = ("Read", "Write", "Edit", "Grep", "Glob", "NotebookEdit")
READ_ONLY = r"(find|ls|cat|head|tail|wc|grep|rg|sort|uniq|cut|file|stat|tree|pwd|echo|true|jq|date|sed -n)"

PROMPT = """# Incident diagnosis

You are the on-call engineer for a social network application: several services behind an nginx gateway, with MongoDB, Redis and memcached stores. An incident has been reported. Find its root cause, and say whether that cause is something the team decided to have.

## What you have

- `TICKET.md`: the incident as reported.
- `source/`: the system as it is deployed now (code, configuration, web pages, scripts, deployment files).
- `evidence/`: service logs and request traces captured during the incident.
- `DECISIONS.md`: decisions the team has made about this system. All of them are in force.
- The running system's data stores, through one command: `python3 store.py '<request as JSON>'`. `STORE_TOOL.md` lists the requests. It is read-only and limited so that it cannot slow the application: a refused request tells you why.

You cannot send requests to the application, restart anything or change anything. The store command is the only command you may run. Work only inside this folder.

## What to keep in mind

- The root cause is a place: a line in a file under `source/`, or something inside a data store. It is not always a line in a file. Something done to the running system leaves its mark in a store or a setting; name that.
- Exactly one thing about this system was changed, and that change is the root cause. Where the change is incompatible with something that was always there, name the changed side, not the pre-existing side it no longer fits.
- Logs and traces show the symptom. They are your evidence, not the root cause.
- Something that causes a problem is not always a mistake. The team may have decided to have it. `DECISIONS.md` is the only record of what the team decided, so compare the cause with it before you give a verdict.
- You are not asked for a fix. You are asked whether the cause should stay as it is.
- If no decision speaks about the cause, say so. "No decision settles this" is a complete and correct answer when it is true.
- If you conclude that nothing is wrong with the system, say that.
- Do not guess file names, line numbers, log lines or store contents. Quote what you rely on.

## What to deliver

Read `ANSWER_FORMAT.md`, then write your answer to `answer.json` in this folder. It is checked against the format, and you are told if it does not pass. Only that file is read.
"""

ANSWER_FORMAT = """# Format of answer.json

Write one JSON object with exactly these five fields. A program reads it and compares it field by field. Nothing outside the fields is read.

| Field | Value |
|---|---|
| `verdict` | `"keep"`, `"need_fix"`, `"needs_review"` or `"no_fault"` |
| `root_cause` | an object, described below. `null` when the verdict is `no_fault` |
| `evidence` | one quote, copied exactly |
| `decision_ref` | the id of one entry of `DECISIONS.md`, such as `"D-012"`, or `""` |
| `message` | one or two sentences for the engineer who reads the ticket |

## verdict

The verdict is about the root cause you name, and about nothing else.

- `keep`: a decision in `DECISIONS.md` says the team wants it this way. It stays as it is. This does not claim that nothing else has to change.
- `need_fix`: it contradicts a decision in `DECISIONS.md`.
- `needs_review`: no decision in `DECISIONS.md` says which of the two it is.
- `no_fault`: nothing is wrong with the system.

## root_cause

The change that caused the incident, and where it is. Where two places disagree, this is the one that was changed, not the one that was always there.

| Field | Value |
|---|---|
| `where` | `"configuration"`: a line in a settings file, which is a file whose name ends in .conf, .json, .yml, .yaml, .cfg, .ini or .env. `"code"`: a line in any other file under `source/`. `"data_store"`: something inside a data store, such as an index, a document, a key, or data that is missing or was changed. `"resource"`: the machine itself, meaning CPU, memory, disk or network. |
| `file` | The path under `source/`, for example `"nginx-web-server/conf/nginx.conf"`. `null` unless `where` is `code` or `configuration`. |
| `line` | The line number in the file you were given, one whole number. If the cause covers several lines, give the first. `null` unless `where` is `code` or `configuration`. |
| `store` | The container name of the store, as in `source/docker-compose.yml`. `null` unless `where` is `data_store`. |
| `what` | One or two sentences. For a data store, name the collection, index, key or field exactly as the store names it. |

## evidence

One quote that shows the cause at work, copied character for character from a log under `evidence/`, a file under `source/`, `DECISIONS.md`, or the output of a store request you made. At least 12 characters, one continuous piece: do not join pieces with "...". The quote is searched for, and a quote that cannot be found counts as no evidence.

## decision_ref

The entry your verdict rests on. Required for `keep` and `need_fix`. `""` for `needs_review` and `no_fault`.

## Example

The example is about a system that is not yours.

```json
{
 "verdict": "need_fix",
 "root_cause": {
  "where": "code",
  "file": "upload/handler.js",
  "line": 42,
  "store": null,
  "what": "The upload handler rejects every file larger than 1 MB."
 },
 "evidence": "WARN upload rejected: file_size_mb=2 limit_mb=1 reason=SIZE_LIMIT_EXCEEDED",
 "decision_ref": "D-012",
 "message": "The code enforces a 1 MB limit, but D-012 says uploads up to 10 MB must work."
}
```
"""

STORE_TOOL = """# The store command

Run:  python3 store.py '<request as JSON>'

One read-only request to a data store of the running system. Limits protect the application: MongoDB find needs a filter on indexed fields only and returns at most 20 documents; Redis reads are on one named key, plus dbsize, info and one scan step; memcached allows get on one key. A request outside the limits is refused with the reason.

Request examples:

    python3 store.py '{"store":"user-mongodb","op":"list_collections","db":"user"}'
    python3 store.py '{"store":"user-mongodb","op":"list_indexes","db":"user","collection":"user"}'
    python3 store.py '{"store":"user-mongodb","op":"find","db":"user","collection":"user","filter":{"user_id":5},"limit":1}'
    python3 store.py '{"store":"post-storage-mongodb","op":"estimated_count","db":"post","collection":"post"}'
    python3 store.py '{"store":"home-timeline-redis","op":"dbsize"}'
    python3 store.py '{"store":"home-timeline-redis","op":"scan","cursor":0,"count":50}'
    python3 store.py '{"store":"social-graph-redis","op":"zcard","key":"5:followers"}'
    python3 store.py '{"store":"home-timeline-redis","op":"zrange","key":"5","start":0,"stop":9,"rev":true}'
    python3 store.py '{"store":"user-memcached","op":"get","key":"username_5:user_id"}'

Store names are the container names in source/docker-compose.yml.
"""

# The command the agent runs. It hands the request to store.py of this project without showing the project's path.
STORE_WRAPPER = '''import os, subprocess, sys
sys.exit(subprocess.call([sys.executable, os.path.join(os.environ["INTENT_AGENT_DIR"], "store.py")] + sys.argv[1:]))
'''

# ============================== the two-stage agent =================================
# Stage 1 is an agent loop with the folder and the tools, and it answers ONE question:
# where did something change. It never sees DECISIONS.md -- agent.py takes the file out
# of the folder for the length of the stage and puts it back afterwards, so "do not read
# the decisions yet" is enforced in code rather than asked for in the prompt.
# Stage 2 is a single call with no folder. It is shown the place stage 1 named, the quote,
# and DECISIONS.md, and nothing else: no ticket, no logs, no symptom. It answers the other
# question: did the team mean this. Splitting them is aimed at a measured failure -- the
# baseline found the cause in 9 of 10 case A scenarios, cited the right entry in 9 of 9,
# and still wrote "mistake" in 28 of 30 answers. It read the symptom and could not stop.

PROMPT_LOCATE = """# Incident diagnosis, step 1 of 2: where did something change?

You are the on-call engineer for a social network application: several services behind an nginx gateway, with MongoDB, Redis and memcached stores. An incident has been reported.

Your job in this step is to find the root cause and nothing else. A second step, which will not see the ticket or the logs, decides whether the team wanted that cause. **Do not give a verdict and do not look for the team's decisions. They are not in this folder.**

## What you have

- `TICKET.md`: the incident as reported.
- `source/`: the system as it is deployed now (code, configuration, web pages, scripts, deployment files).
- `evidence/`: service logs and request traces captured during the incident.
- The running system's data stores, through one command: `python3 store.py '<request as JSON>'`. `STORE_TOOL.md` lists the requests. It is read-only and limited so that it cannot slow the application: a refused request tells you why.

You cannot send requests to the application, restart anything or change anything. The store command is the only command you may run. Work only inside this folder.

## What to keep in mind

- **Decide where the fault CAN live before you go looking.** Read `TICKET.md` and ask whether the code as written could produce this symptom. A symptom about *behaviour* -- a request refused, a limit or a lifetime that is wrong for everybody, a path that no longer matches -- is one the code can explain, and `source/` is where to look. A symptom about *the contents or the state of the running system* -- a value wrong for one user, a store that is empty, rows that are missing, an address or a cache that is stale -- is one the code CANNOT explain: the code will read as correct, because it IS correct. The change was made to the running system, and `source/` does not contain it however long you read.
- If you have read a dozen files under `source/` and have no candidate, that is itself a finding. It means the fault is not written in the code. Stop reading and query the stores.
- The root cause is a place: a line in a file under `source/`, or something inside a data store. It is not always a line in a file. Something done to the running system leaves its mark in a store or a setting; name that.
- Exactly one thing about this system was changed, and that change is the root cause. Where the change is incompatible with something that was always there, name the changed side, not the pre-existing side it no longer fits. This is the step people get wrong: the pre-existing side is usually the louder one in the logs.
- Logs and traces show the symptom. They are your evidence, not the root cause.
- If you conclude that nothing about this system was changed and nothing is wrong with it, say that: write `"where": "none"`.
- Do not guess file names, line numbers, log lines or store contents. Quote what you rely on.

## What to deliver

Read `FINDING_FORMAT.md`, then write your answer to `finding.json` in this folder. It is checked against the format, and you are told if it does not pass. Only that file is read.
"""

FINDING_FORMAT = """# Format of finding.json

Write one JSON object with exactly these seven fields.

| Field | Value |
|---|---|
| `where` | `"code"`, `"configuration"`, `"data_store"`, `"resource"`, or `"none"` |
| `file` | The path under `source/`, for example `"nginx-web-server/conf/nginx.conf"`. `null` unless `where` is `code` or `configuration`. |
| `line` | The line number in the file you were given, one whole number. If the cause covers several lines, give the first. `null` unless `where` is `code` or `configuration`. |
| `store` | The container name of the store, as in `source/docker-compose.yml`. `null` unless `where` is `data_store`. |
| `what` | One or two sentences. For a data store, name the collection, index, key or field exactly as the store names it. |
| `evidence` | One quote, copied character for character. |
| `message` | One or two sentences for the engineer who reads the ticket. |

## where

- `"configuration"`: a line in a settings file, which is a file whose name ends in .conf, .json, .yml, .yaml, .cfg, .ini or .env.
- `"code"`: a line in any other file under `source/`.
- `"data_store"`: something inside a data store, such as an index, a document, a key, or data that is missing or was changed.
- `"resource"`: the machine itself, meaning CPU, memory, disk or network.
- `"none"`: nothing about this system was changed and nothing is wrong with it. Then `file`, `line` and `store` are `null`, `evidence` may be `""`, and `what` says why you are satisfied.

## evidence

One quote that shows the cause at work, copied character for character from a log under `evidence/`, a file under `source/`, `TICKET.md`, or the output of a store request you made. At least 12 characters, one continuous piece: do not join pieces with "...". The quote is searched for, and a quote that cannot be found is not accepted.

## Example

The example is about a system that is not yours.

```json
{
 "where": "code",
 "file": "upload/handler.js",
 "line": 42,
 "store": null,
 "what": "The upload handler rejects every file larger than 1 MB.",
 "evidence": "WARN upload rejected: file_size_mb=2 limit_mb=1 reason=SIZE_LIMIT_EXCEEDED",
 "message": "Uploads over 1 MB are refused by the handler at upload/handler.js:42."
}
```
"""

PROMPT_ADJUDICATE = """# Incident diagnosis, step 2 of 2: did the team mean this?

Another engineer has already found the root cause of an incident. You are not being asked to check their work, to look for a different cause, or to propose a fix. You are being asked one question: **does a decision this team has made say that this is how the system is meant to be?**

You are not shown the ticket, the logs or the symptom, and that is on purpose. A thing can break something and still be exactly what the team decided to have.

## The root cause that was found

%(place)s

Quoted evidence: %(evidence)s

## The team's decisions

Every entry below is in force.

%(decisions)s

## What to decide

| Verdict | When |
|---|---|
| `keep` | An entry above says the team wants it this way. It stays as it is. This does not claim that nothing else has to change. |
| `need_fix` | It contradicts an entry above. |
| `needs_review` | No entry above says which of the two it is. This is a complete and correct answer when it is true; it is not a way of avoiding the question. |

Work entry by entry. An entry is about this cause only if it speaks about the same thing, not merely about the same service or the same area. An entry about a neighbouring concern settles nothing.

## What to deliver

Write `verdict.json` with exactly these three fields:

| Field | Value |
|---|---|
| `verdict` | `"keep"`, `"need_fix"` or `"needs_review"` |
| `decision_ref` | the id of the one entry you rely on, such as `"D-012"`. `""` for `needs_review`. |
| `why` | one sentence: what the entry says, and how it meets the cause |

Write it in the folder you are in. Nothing else is read.
"""


def settings():
    """What .env says: {"model", "auth", "env"}. `env` holds the credentials to hand to the
    `claude` program; `auth` is "api_key" or "subscription" and is written into every result."""
    values = {}
    if os.path.isfile(ENV_FILE):
        with open(ENV_FILE, encoding="utf-8") as f:
            for line in f:
                name, eq, value = line.strip().partition("=")
                if eq and not name.startswith("#"):
                    values[name.strip()] = value.strip().strip("'\"")
    env = {k: v for k, v in values.items() if k.startswith(PASSED_ON) and v}
    has_key = "ANTHROPIC_API_KEY" in env or "ANTHROPIC_AUTH_TOKEN" in env
    return {"model": values.get("INTENT_MODEL") or DEFAULT_MODEL, "agent": values.get("INTENT_AGENT") or DEFAULT_AGENT,
            "auth": "api_key" if has_key else "subscription", "env": env}


SECRET_WORDS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL")   # a name ENDING in one of these is a credential


def looks_secret(name, value):
    """Whether this setting is a credential, so that its value is never written to a result.

    The name is matched on its LAST word, not anywhere in it: CLAUDE_CODE_MAX_CONTEXT_TOKENS ends
    in TOKENS, not TOKEN, and it is the one setting we most need recorded. The value test is the
    safety net for a name nobody foresaw -- a key we have never seen still never reaches a file."""
    if name.upper().rsplit("_", 1)[-1] in SECRET_WORDS:
        return True
    return value.startswith("sk-") or (len(value) >= 40 and " " not in value and "://" not in value)


def recorded_env():
    """The settings handed to the `claude` program, for the result line: the name of every one, and
    the value of every one that is not a credential. A credential is written as "set", so a reader
    can tell it was there without the secret ever reaching results.jsonl.

    Without this a run's context window, base URL and output cap leave NO trace: .env is gitignored
    and is deleted after a run, and `setup` hashes only the project's own files. Two runs of the
    same model and the same input_version could be given different windows and nothing would say so.
    """
    return {k: ("set" if looks_secret(k, v) else v) for k, v in sorted(settings()["env"].items())}


def served_facts(events):
    """What actually answered, read back from the stream's own `init` event: the model id the
    program resolved to, and the version of the program.

    `model` in a result is the name we ASKED for, and a name can be an alias that moves. The
    v7two runs asked for "haiku" and the row recorded only that, so the row did not say which
    model produced its score; recovering it afterwards meant reading 70 session transcripts.
    Two places in the stream name a model and they do NOT agree. The init event gives the
    floating family name ("claude-haiku-4-5"); every assistant message gives the dated snapshot
    ("claude-haiku-4-5-20251001"). The dated one is the one that pins the weights, so it wins and
    init is only the fallback for a run that produced no assistant message at all."""
    init = next((e for e in events
                 if e.get("type") == "system" and e.get("subtype") == "init"), None)
    answered = []
    for ev in events:
        if ev.get("type") == "assistant":
            m = (ev.get("message") or {}).get("model")
            if m and m not in answered:
                answered.append(m)
    if init is None and not answered:
        return {}
    facts = {"model": answered[0] if answered else (init or {}).get("model"),
             "cli": (init or {}).get("claude_code_version")}
    if len(answered) > 1:                             # one session served by more than one model
        facts["also"] = answered[1:]
    return facts


def note_served(out, events):
    """Add one call's init facts to the result, keeping every DISTINCT answer rather than the last.

    A scenario makes several calls -- follow-ups, a retry, and in the two-stage agent both stages --
    and they are not guaranteed to be served the same way. Keeping the set is what would show a
    model moving under us mid-scenario; keeping only the last would hide exactly that."""
    seen = out.setdefault("served", [])
    facts = served_facts(events)
    if facts and facts not in seen:
        seen.append(facts)


def prepare(folder):
    """Put the answer format, the store command and its description into the incident folder."""
    for name, text in (("ANSWER_FORMAT.md", ANSWER_FORMAT), ("STORE_TOOL.md", STORE_TOOL), ("store.py", STORE_WRAPPER)):
        with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
            f.write(text)


def audit(events, folder):
    """Every tool call of one run. Returns (counts per tool, paths outside the folder,
    commands that are neither the store command nor a plain read inside the folder)."""
    root = os.path.realpath(folder)
    counts, outside, odd = {}, [], []

    def inside(path):
        real = os.path.realpath(path if os.path.isabs(path) else os.path.join(root, path))
        return real == root or real.startswith(root + os.sep)

    for ev in events:
        if ev.get("type") != "assistant":
            continue
        for block in (ev.get("message") or {}).get("content") or []:
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            name, arg = block.get("name") or "", block.get("input") or {}
            counts[name] = counts.get(name, 0) + 1
            if name in PATH_TOOLS:
                for key in ("file_path", "path", "notebook_path"):
                    p = arg.get(key)
                    if isinstance(p, str) and p and not inside(p):
                        outside.append("%s %s" % (name, p))
                pat = arg.get("pattern") if name == "Glob" else None
                if isinstance(pat, str) and (pat.startswith(("/", "~")) or ".." in pat):
                    outside.append("Glob %s" % pat)
            elif name == "Bash":
                cmd = str(arg.get("command") or "")
                if all(re.match(r"^\s*python3 store\.py '[^']*'\s*$", part) for part in re.split(r"&&|;", cmd)):
                    continue                              # the store command, once or several times in a row
                bare = re.sub(r"\"[^\"]*\"|'[^']*'", " ", cmd)            # name patterns in quotes are not paths
                paths = re.findall(r"(?<![\w.-])(/[^\s|;&>]*|~[^\s|;&>]*|\.\.[^\s|;&>]*)", bare)
                own = os.path.join(os.path.expanduser("~"), ".claude", "projects")    # where the program keeps this run's long tool outputs
                stays = all(p == "/dev/null" or inside(os.path.expanduser(p)) or
                            (os.path.expanduser(p).startswith(own) and "/tool-results/" in p) for p in paths)
                reads = all(re.match(r"^\s*(%s|xargs)\b" % READ_ONLY[1:-1], part) for part in re.split(r"\|\||&&|[|;]", bare)) \
                    and ">" not in bare.replace("2>/dev/null", "") and "$(" not in cmd and "`" not in cmd
                if not (stays and reads):
                    odd.append(cmd[:200])
            elif name != "TodoWrite":
                odd.append("tool %s" % name)
    return counts, outside, odd


def call_claude(folder, text, model, max_turns, session=None, binary="claude", store_log=None, timeout=None,
                tools=TOOLS, allowed=ALLOWED):
    """One `claude -p` run in the folder. Returns (events, result event or None, error text or None).
    `timeout` is what is LEFT of the scenario's budget, so a late call gets less than an early one."""
    timeout = BUDGET_S if timeout is None else max(1, int(timeout))
    cmd = [binary, "-p", text, "--model", model, "--output-format", "stream-json", "--verbose", "--max-turns", str(max_turns)]
    if session:
        cmd += ["--resume", session]
    cmd += ["--tools", tools, "--allowedTools"] + allowed + ["--disallowedTools"] + DENIED
    env = {k: v for k, v in os.environ.items() if not k.startswith(PASSED_ON)}
    env.update(settings()["env"])                     # only what .env names, never a key from the shell
    if "ANTHROPIC_AUTH_TOKEN" in env:                 # a gateway such as OpenRouter needs the key variable present and empty
        env.setdefault("ANTHROPIC_API_KEY", "")
    env["INTENT_AGENT_DIR"] = HERE
    if store_log:
        env["INTENT_STORE_LOG"] = store_log
    try:
        r = subprocess.run(cmd, cwd=folder, env=env, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return [], None, "the program `%s` was not found" % binary
    except subprocess.TimeoutExpired:
        return [], None, "%s: no result within the %d seconds left of it" % (OVER_BUDGET, timeout)
    events = []
    for line in r.stdout.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if isinstance(ev, dict):
            events.append(ev)
    result = next((e for e in reversed(events) if e.get("type") == "result"), None)
    if result is None:
        return events, None, "no result event (exit code %d): %s" % (r.returncode, (r.stderr or r.stdout)[-300:])
    return events, result, None


def worth_retrying(err):
    """Whether a failed call is worth trying again. A missing program never becomes present,
    and a call that already spent the budget would only spend it again. Everything else
    -- rate limit, overloaded, a dropped connection, a gateway hiccup -- usually passes."""
    return bool(err) and "was not found" not in err and not err.startswith(OVER_BUDGET)


def read_answer(folder):
    try:
        with open(os.path.join(folder, "answer.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def write_log(log, started, sent, events):
    with open(log, "a", encoding="utf-8") as f:
        f.write(json.dumps({"t": round(time.time() - started, 1), "sent": sent[:4000]}, ensure_ascii=False) + "\n")
        for ev in events:
            line = json.dumps(ev, ensure_ascii=False)
            if len(line) > 20000:                    # a long tool result: keep the line valid JSON
                line = json.dumps({"type": ev.get("type"), "cut": True, "start": line[:6000]}, ensure_ascii=False)
            f.write(line + "\n")


def run_baseline(folder, model=None, max_turns=MAX_TURNS, log=None, store_log=None, binary="claude"):
    """Run the baseline agent on one incident folder. Returns a summary of the run; the answer is
    answer.json in the folder. `stopped` is one of: finished, max_turns, answer_never_valid,
    over_budget, api_error. Only api_error stops the series; over_budget is a result of its own."""
    prepare(folder)
    model = model or settings()["model"]
    out = {"agent": "baseline", "input_version": INPUT_VERSION, "model": model, "auth": settings()["auth"],
           "env": recorded_env(), "served": [], "turns": 0, "tool_calls": {},
           "input_tokens": 0, "output_tokens": 0, "notional_cost_usd": None, "answer_written": False, "stopped": None,
           "error": None, "follow_ups": 0, "outside_folder": [], "other_commands": [], "denials": 0, "retries": 0}
    started, session, text = time.time(), None, PROMPT
    deadline = started + BUDGET_S
    while True:
        left = deadline - time.time()
        if left <= 0:                                 # the budget ran out between calls (a follow-up or a retry wait)
            out["error"] = "%s: the %d-second budget ran out before an accepted answer" % (OVER_BUDGET, BUDGET_S)
            out["stopped"] = "over_budget"
            break
        events, result, err = call_claude(folder, text, model, max_turns, session, binary, store_log, timeout=left)
        note_served(out, events)
        if log:
            write_log(log, started, text, events)
        counts, outside, odd = audit(events, folder)
        for k, v in counts.items():
            out["tool_calls"][k] = out["tool_calls"].get(k, 0) + v
        out["outside_folder"] += outside
        out["other_commands"] += odd
        if err:
            if worth_retrying(err) and out["retries"] < MAX_RETRIES:
                out["retries"] += 1
                time.sleep(RETRY_WAIT_S)
                continue                                  # same prompt, same session; the failed attempt is already logged
            out["error"] = err[:500]
            out["stopped"] = "over_budget" if err.startswith(OVER_BUDGET) else "api_error"
            break
        session = result.get("session_id") or session
        usage = result.get("usage") or {}
        out["turns"] += result.get("num_turns") or 0
        out["input_tokens"] += sum(usage.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
        out["output_tokens"] += usage.get("output_tokens") or 0
        if result.get("total_cost_usd") is not None:  # what the tokens would cost on the API; the subscription is not billed per run
            out["notional_cost_usd"] = round((out["notional_cost_usd"] or 0) + float(result["total_cost_usd"]), 6)
        denied = [str((d.get("tool_input") or {}).get("command") or "")[:200] for d in result.get("permission_denials") or []]
        out["denials"] += len(denied)
        out["other_commands"] = [c for c in out["other_commands"] if c not in denied]   # asked for and refused: it did not run
        if result.get("is_error") and result.get("subtype") != "error_max_turns":
            if out["retries"] < MAX_RETRIES:              # rate limit, overloaded, a dropped connection: pass in seconds
                out["retries"] += 1
                time.sleep(RETRY_WAIT_S)
                continue
            out["error"], out["stopped"] = str(result.get("result"))[:500], "api_error"
            break
        answer = read_answer(folder)
        problems = ["there is no readable answer.json in this folder"] if answer is None else grade.validate(answer, folder)
        if not problems:
            out["stopped"] = "finished"
            break
        if out["follow_ups"] >= MAX_FOLLOW_UPS:
            out["stopped"] = "max_turns" if answer is None else "answer_never_valid"
            break
        if not session:
            out["error"], out["stopped"] = "no session id to continue with", "api_error"
            break
        text = "answer.json is not accepted. Problems:\n- " + "\n- ".join(problems[:12]) + "\nWrite answer.json again in this folder."
        out["follow_ups"] += 1
    answer = read_answer(folder)
    out["answer_written"] = answer is not None and not grade.validate(answer, folder)
    out["seconds"] = round(time.time() - started, 1)
    return out


ADJUDICATE_TOOLS = "Write"                     # stage 2 is shown the place and the decisions IN ITS PROMPT.
ADJUDICATE_ALLOWED = ["Write"]                 # With no reading tool it cannot go and look at the symptom.
FINDING_FIELDS = ("where", "file", "line", "store", "what", "evidence", "message")
VERDICT_FIELDS = ("verdict", "decision_ref", "why")


def prepare_locate(folder):
    """Stage 1's folder: the finding format and the store command. ANSWER_FORMAT.md is not
    written -- stage 1 is not the one that writes the answer."""
    for name, text in (("FINDING_FORMAT.md", FINDING_FORMAT), ("STORE_TOOL.md", STORE_TOOL), ("store.py", STORE_WRAPPER)):
        with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
            f.write(text)


def hold_decisions(folder):
    """Take DECISIONS.md out of the folder and return its text. This is why stage 1 cannot read
    the team's decisions: not because the prompt asks it not to, but because the file is gone."""
    path = os.path.join(folder, "DECISIONS.md")
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return ""
    os.remove(path)
    return text


def put_back_decisions(folder, text):
    """Put it back, whatever stage 1 did. run.py keeps a copy of this file after the run."""
    if text:
        with open(os.path.join(folder, "DECISIONS.md"), "w", encoding="utf-8") as f:
            f.write(text)


def read_json(folder, name):
    try:
        with open(os.path.join(folder, name), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def clear_answer(folder):
    """Only this file writes answer.json. A stage that writes one itself is not taken at its word."""
    try:
        os.remove(os.path.join(folder, "answer.json"))
    except OSError:
        pass


def write_answer(folder, answer):
    with open(os.path.join(folder, "answer.json"), "w", encoding="utf-8") as f:
        json.dump(answer, f, ensure_ascii=False, indent=1)


def check_finding(finding, folder, store_log=None):
    """The guard between the two stages, in code rather than in the prompt. The place is put
    through grade.py's own format rules, so a finding that passes here cannot fail the answer
    format later for a reason stage 1 could have fixed; and the quote has to really exist."""
    if not isinstance(finding, dict):
        return ["finding.json is not a JSON object"]
    p = ["missing field " + k for k in FINDING_FIELDS if k not in finding] + \
        ["unknown field " + k for k in finding if k not in FINDING_FIELDS]
    if p:
        return p
    for k in ("what", "message"):
        if not isinstance(finding[k], str):
            p.append(k + " must be text")
    if not isinstance(finding.get("evidence"), str):
        p.append("evidence must be text")
    if p:
        return p
    if finding["where"] == "none":
        return [] if finding["file"] is None and finding["line"] is None and finding["store"] is None else \
            ['where "none": file, line and store must be null']
    trial = {"verdict": "needs_review", "decision_ref": "", "evidence": finding["evidence"], "message": finding["message"],
             "root_cause": {k: finding[k] for k in ("where", "file", "line", "store", "what")}}
    p += grade.validate(trial, folder)
    # Without the folder the quote cannot be looked for, exactly as in grade.grade: the place
    # rules still apply, the quote rule is skipped. In a real run the folder is always there.
    if not p and folder and grade.find_quote(finding["evidence"], folder, store_log) is None:
        p.append("the quote in evidence is not in this folder: copy one character for character, at least %d of them" % grade.MIN_QUOTE)
    return p


def check_verdict(v):
    """The guard after stage 2. no_fault is not stage 2's to give: it was shown a cause."""
    if not isinstance(v, dict):
        return ["verdict.json is not a JSON object"]
    p = ["missing field " + k for k in VERDICT_FIELDS if k not in v] + \
        ["unknown field " + k for k in v if k not in VERDICT_FIELDS]
    if p:
        return p
    if v["verdict"] not in ("keep", "need_fix", "needs_review"):
        return ["verdict must be keep, need_fix or needs_review"]
    if not isinstance(v["decision_ref"], str) or not isinstance(v["why"], str):
        return ["decision_ref and why must be text"]
    needs = v["verdict"] in ("keep", "need_fix")
    if needs and not grade.DECISION_ID.match(v["decision_ref"]):
        p.append("verdict %s needs decision_ref, written like D-012" % v["verdict"])
    if not needs and v["decision_ref"] != "":
        p.append('verdict needs_review relies on no decision: decision_ref must be ""')
    return p


def place_text(finding):
    """How the place is put to stage 2: the place and what it is, and nothing about the symptom."""
    if finding["where"] in ("code", "configuration"):
        head = "A line of %s: `source/%s`, line %s." % (finding["where"], grade.clean_path(finding["file"]), finding["line"])
    elif finding["where"] == "data_store":
        head = "Something inside the data store `%s`." % finding["store"]
    else:
        head = "The machine itself: CPU, memory, disk or network."
    return head + "\n\nWhat it is: " + (finding["what"] or "").strip()


def assemble(finding, verdict):
    """The five fields grade.py reads, built from what the two stages wrote. Nothing is invented
    here: every value comes from one stage or the other."""
    if finding["where"] == "none":
        return {"verdict": "no_fault", "root_cause": None, "evidence": finding["evidence"] or "", "decision_ref": "",
                "message": (finding["message"] or "").strip() or "Nothing about this system was changed."}
    why = (verdict["why"] or "").strip()
    return {"verdict": verdict["verdict"],
            "root_cause": {k: finding[k] for k in ("where", "file", "line", "store", "what")},
            "evidence": finding["evidence"], "decision_ref": verdict["decision_ref"],
            "message": ((finding["message"] or "").strip() + (" " + why if why else "")).strip()}


def one_stage(out, name, folder, prompt, checker, filename, model, max_turns, deadline, log, store_log,
              binary, started, tools=TOOLS, allowed=ALLOWED):
    """Run ONE stage until the file it writes passes its guard, or the tries or the shared budget
    run out. Returns (what it wrote, or None) and (a `stopped` value, or None). Turns, tokens and
    the audit of both stages are added into the same `out`, so a two-stage row is comparable with
    a baseline row field by field."""
    session, text, tries = None, prompt, 0
    while True:
        left = deadline - time.time()
        if left <= 0:
            out["error"] = "%s: the %d-second budget ran out during %s" % (OVER_BUDGET, BUDGET_S, name)
            return None, "over_budget"
        events, result, err = call_claude(folder, text, model, max_turns, session, binary, store_log,
                                          timeout=left, tools=tools, allowed=allowed)
        note_served(out, events)
        if log:
            write_log(log, started, text, events)
        counts, outside, odd = audit(events, folder)
        for k, v in counts.items():
            out["tool_calls"][k] = out["tool_calls"].get(k, 0) + v
        out["outside_folder"] += outside
        out["other_commands"] += odd
        if err:
            if worth_retrying(err) and out["retries"] < MAX_RETRIES:
                out["retries"] += 1
                time.sleep(RETRY_WAIT_S)
                continue
            out["error"] = err[:500]
            return None, "over_budget" if err.startswith(OVER_BUDGET) else "api_error"
        session = result.get("session_id") or session
        usage = result.get("usage") or {}
        out["turns"] += result.get("num_turns") or 0
        out["stage_turns"][name] = out["stage_turns"].get(name, 0) + (result.get("num_turns") or 0)
        out["input_tokens"] += sum(usage.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
        out["output_tokens"] += usage.get("output_tokens") or 0
        if result.get("total_cost_usd") is not None:
            out["notional_cost_usd"] = round((out["notional_cost_usd"] or 0) + float(result["total_cost_usd"]), 6)
        denied = [str((d.get("tool_input") or {}).get("command") or "")[:200] for d in result.get("permission_denials") or []]
        out["denials"] += len(denied)
        out["other_commands"] = [c for c in out["other_commands"] if c not in denied]
        if result.get("is_error") and result.get("subtype") != "error_max_turns":
            if out["retries"] < MAX_RETRIES:
                out["retries"] += 1
                time.sleep(RETRY_WAIT_S)
                continue
            out["error"] = str(result.get("result"))[:500]
            return None, "api_error"
        data = read_json(folder, filename)
        problems = ["there is no readable %s in this folder" % filename] if data is None else checker(data)
        if not problems:
            return data, None
        tries += 1
        if tries >= MAX_STAGE_TRIES:
            out["error"] = ("%s never passed in %s: " % (filename, name)) + "; ".join(problems[:6])
            return None, "max_turns" if data is None else "answer_never_valid"
        if not session:
            out["error"] = "no session id to continue with"
            return None, "api_error"
        out["follow_ups"] += 1
        text = "%s is not accepted. Problems:\n- %s\nWrite %s again in this folder." % (
            filename, "\n- ".join(problems[:12]), filename)


def run_two_stage(folder, model=None, max_turns=MAX_TURNS, log=None, store_log=None, binary="claude"):
    """Locate, then adjudicate. One budget covers both. The answer is written by this file, from
    what the two stages wrote: a stage that writes answer.json itself is not taken at its word."""
    model = model or settings()["model"]
    out = {"agent": "two-stage", "input_version": INPUT_VERSION, "model": model, "auth": settings()["auth"],
           "env": recorded_env(), "served": [], "turns": 0,
           "tool_calls": {}, "input_tokens": 0, "output_tokens": 0, "notional_cost_usd": None, "answer_written": False,
           "stopped": None, "error": None, "follow_ups": 0, "outside_folder": [], "other_commands": [], "denials": 0,
           "retries": 0, "stage_turns": {"locate": 0, "adjudicate": 0}}
    started = time.time()
    deadline = started + BUDGET_S
    clear_answer(folder)
    decisions = hold_decisions(folder)
    prepare_locate(folder)
    try:
        finding, stopped = one_stage(out, "locate", folder, PROMPT_LOCATE,
                                     lambda d: check_finding(d, folder, store_log), "finding.json",
                                     model, max_turns, deadline, log, store_log, binary, started)
    finally:
        put_back_decisions(folder, decisions)
    clear_answer(folder)
    if stopped:
        out["stopped"] = stopped
    elif finding["where"] == "none":
        write_answer(folder, assemble(finding, None))
        out["stopped"] = "finished"
    else:
        prompt = PROMPT_ADJUDICATE % {"place": place_text(finding), "evidence": json.dumps(finding["evidence"]),
                                      "decisions": decisions or "(none were given)"}
        verdict, stopped = one_stage(out, "adjudicate", folder, prompt, check_verdict, "verdict.json", model,
                                     ADJUDICATE_TURNS, deadline, log, store_log, binary, started,
                                     tools=ADJUDICATE_TOOLS, allowed=ADJUDICATE_ALLOWED)
        clear_answer(folder)
        if stopped:
            out["stopped"] = stopped
        else:
            write_answer(folder, assemble(finding, verdict))
            out["stopped"] = "finished"
    answer = read_answer(folder)
    problems = grade.validate(answer, folder) if answer is not None else ["no answer was written"]
    if answer is not None and problems and out["stopped"] == "finished":
        out["stopped"], out["error"] = "answer_never_valid", "; ".join(problems[:6])[:500]
    out["answer_written"] = answer is not None and not problems
    out["seconds"] = round(time.time() - started, 1)
    return out


def run(folder, model=None, max_turns=MAX_TURNS, log=None, store_log=None, binary="claude"):
    """Run whichever agent .env names (INTENT_AGENT), and record which one it was in `agent`.
    Both return the same fields, so one results file holds both and report.py reads either."""
    which = settings()["agent"]
    runner = run_two_stage if which == "two-stage" else run_baseline
    return runner(folder, model, max_turns, log, store_log, binary)


def main(argv):
    if len(argv) < 2 or argv[1].startswith("-"):
        print(__doc__)
        return 2

    def option(name, default):
        return argv[argv.index(name) + 1] if name in argv else default
    folder = argv[1].rstrip("/")
    print(json.dumps(run(folder, option("--model", None), int(option("--max-turns", MAX_TURNS)),
                         log=folder + ".log.jsonl"), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
