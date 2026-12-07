# After rebasing onto slim 6e6d43b — what to tell Norah

Written 2026-12-07. Everything below was read in the code or run, not assumed;
each item says which.

## 1. The runner: one version, hers

*Done.* `--parallel N` is now the flag, with her default of 1. `--jobs` is still
accepted so our own written-down commands keep working. The field recorded in each
result line is `parallel`; `experiment.py` still reads the older `jobs` field so the
frozen experiment directories keep their meaning. Her `scenario.cases_of()` is back in
`run_world`. 41 tests pass locally and on the node.

What we kept that hers does not have, and why it is worth merging back into hers:

- **A gate, not a cancel.** On a failed model call ours starts no further case of that
  world, lets the running ones finish, and only then reverts. Hers calls
  `future.cancel()`, which cannot stop a case that has already started, and then reverts.
  A revert while an agent still has the source tree open pulls the tree out from under it.
- **A case that never started writes no result line**, so the same `--tag` picks it up on
  the next run. That is what makes a stopped series resumable.
- **Three fields per line: `started`, `seconds`, `parallel`.** Hers records none of them.
  Without `seconds` a run cannot be placed on a time axis at all, which is the whole
  budget argument. (The model-loop seconds are inside the `agent` summary, which her
  run.py does store — so if she uses our `agent.py` she gets that much for free. The
  top-level `seconds` covers folder build and grading too.)

## 2. Pin the model by name

*Measured today.* `agent.py`'s `DEFAULT_MODEL` is the bare alias `haiku`. A run with no
`.env` and no `--model` prints `model haiku`, and which Haiku that resolves to is the
CLI's business, not ours. Every comparable run must pass `--model claude-haiku-4-5`
explicitly, or set `INTENT_MODEL` in `.env`.

Her question was which model and which key. The answer:

- model: `claude-haiku-4-5`
- key: **none needed.** `agent.py` shells out to the `claude` program and uses whatever
  login that machine has (`auth: subscription` in the result line). A key is only read if
  `ANTHROPIC_API_KEY` or `ANTHROPIC_AUTH_TOKEN` is in `.env`, and then the line says
  `auth: api_key`. So she can run it on her own login and nobody has to hand over a key.
- the `claude` program must be on `PATH`.
- `INTENT_BASE` must point at the DeathStarBench clone.

## 3. What the new commit does and does not do to the old 32

*Measured.* `scenario.decisions_text` was computed under both the old and the new code for
W-001, W-007 and W-009 in all three cases: **the DECISIONS.md text is byte-identical**
(same SHA-256). Diffing `worlds.json` entry by entry, **the only existing world whose
entry changed is W-014** — it gained a `cases` key and is now B, N, HB, HN rather than six
cases. W-000 through W-010C are untouched.

So her warning that "your numbers on the old 32 are not directly comparable" is true of
W-014 and not of the original twelve worlds. The original 32 scenarios stand.

Two things do change for them, and they should be said out loud rather than discovered:

- *Read in the code.* `world.py` now writes `containers.txt` at measure time and
  `scenario.py` copies it into `evidence/`. Every world gains one evidence file it did not
  have. The fault, the ticket and the decisions are the same; the folder is not.
- *Read in the code.* `SETUP_FILES` covers grade.py, scenario.py, world.py, worlds.json and
  decisions.json, all of which changed. The setup fingerprint of any new run therefore
  differs from v9store's, and `report.py` will show two setups if the tags are mixed.

## 4. One open interface question

*Read in the code.* `grade.WHERE` already includes `resource`, and so does our answer
contract, so that part fits. What our `PROMPT_LOCATE` does not mention is
`evidence/containers.txt` — the agent is never told the file exists. Among the 12 new
public worlds exactly one (W-157) has a `resource` place; how many of the 47 held-out
worlds do is unknown to us.

Telling the agent about `containers.txt` is a one-line prompt change, but it is a change to
what the agent sees, so it is a new INPUT_VERSION and the old numbers stop being
prompt-identical. Decide before sending `agent.py`, not after.

## 5. The smoke run, and how many machines we actually have

*Run today on apt005, W-005, `--parallel 3`, tag `slimsmoke`.* The harness is correct:
the three cases started together, and when every one of them failed the gate did exactly
what it is for — no further case started, the three running ones finished, the world was
reverted, and all eighteen probes passed after the revert. Exit code 3. 1.4 minutes.

They failed for a reason that is not the code: `Not logged in · Please run /login`.
`~/.claude/.credentials.json` is not on the node — it was removed after the last run, by
our own rule that the credential only lives there while a run is going. Putting it back for
the length of a run is all that stands between us and a real sweep.

**Machines.** *Measured.* `apt005.apt.emulab.net` is `node0` (10.10.1.1) of a five-node
emulab experiment. The other four answer to `node0`…`node4` by name but refuse our key, and
node0 is not a swarm manager — the 27 containers are a plain `docker compose` deployment on
node0 alone, listening on `127.0.0.1:8080` only. So from our side the honest number today
is **one machine**: `--parallel N` across the cases of one world, and nothing across worlds,
because there is exactly one deployment to apply a world to.

Whatever Norah has deployed elsewhere, we cannot see it or reach it from here. Running the
public set across five nodes needs, on each: the DeathStarBench clone, this repo, a `claude`
login, and a key we can ssh with.
