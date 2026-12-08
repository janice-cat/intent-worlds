#!/usr/bin/env bash
# Runs ON YOUR LAPTOP. One public world per Emulab node, all at the same time.
#
#   bash cluster/run_cluster.sh setup     copy the patch and .env, prepare every node (about 20-30 min, all nodes together)
#   bash cluster/run_cluster.sh check     the last lines of each node's setup log
#   bash cluster/run_cluster.sh run TAG   start the worlds, one per node (more per node if there are fewer nodes than worlds)
#   bash cluster/run_cluster.sh agent FILE    put another agent.py on every node ("agent baseline" restores the repo's)
#   bash cluster/run_cluster.sh status    which nodes are still running
#   bash cluster/run_cluster.sh collect TAG   bring the results home and add them to results/results.jsonl
#
# Nodes come from cluster/nodes.txt (user@host, one per line; not in git, it changes with each
# experiment), or the file named in NODES_FILE. PARALLEL (default 3) is passed
# to run.py as --parallel. Only public worlds go to the nodes; the hidden set stays here.
set -uo pipefail
cd "$(dirname "$0")/.."
NODES=($(grep -v '^#' "${NODES_FILE:-cluster/nodes.txt}" | sed '/^$/d'))
WORLDS=(W-010 W-001 W-000 W-010C W-009 W-112C W-120C W-008 W-014 W-003 W-007 W-104 W-110 W-111 W-117 W-118 W-122 W-123 W-109 W-004 W-006 W-107 W-002 W-005 W-157)
PARALLEL=${PARALLEL:-3}
SSH="ssh -o StrictHostKeyChecking=accept-new -o ConnectTimeout=15 -o ServerAliveInterval=5 -o ServerAliveCountMax=3"
SCP="scp -q -o StrictHostKeyChecking=accept-new"

worlds_of() {                     # the worlds of node number $1: slowest first, dealt back and forth
  local i=$1 n=${#NODES[@]} out=() w r p
  for ((w=0; w<${#WORLDS[@]}; w++)); do
    r=$((w / n)); p=$((w % n)); ((r % 2)) && p=$((n - 1 - p))
    [ "$p" -eq "$i" ] && out+=("${WORLDS[$w]}")
  done
  echo "${out[@]}"
}

case "${1:-}" in
setup)
  ENV_FILE=${ENV_FILE:-.env}                    # ENV_FILE=.env.haiku sends another key file as the nodes' .env
  [ -f "$ENV_FILE" ] || { echo "no $ENV_FILE here"; exit 1; }
  [ -f cluster/eval-deployment.patch ] || { echo "no cluster/eval-deployment.patch"; exit 1; }
  for n in "${NODES[@]}"; do
    ( $SSH "$n" 'mkdir -p ~/cluster-in' &&
      $SCP "$ENV_FILE" "$n":cluster-in/.env && $SCP cluster/eval-deployment.patch cluster/node_setup.sh "$n":cluster-in/ &&
      $SSH -n "$n" 'nohup bash ~/cluster-in/node_setup.sh > ~/setup.log 2>&1 < /dev/null &' &&
      echo "setup started on $n" ) &
  done; wait ;;
check)
  for n in "${NODES[@]}"; do echo "== $n"; $SSH "$n" 'tail -4 ~/setup.log'; done ;;
run)
  TAG=${2:?give a tag, such as dev1}
  for i in "${!NODES[@]}"; do
    ws=$(worlds_of "$i"); [ -n "$ws" ] || continue
    n=${NODES[$i]}
    (                             # every node on its own, so one slow node holds up nobody
      if $SSH -n "$n" 'pgrep -f "[p]ython3 run.py" >/dev/null'; then echo "$n: already running, left alone"; exit; fi
      $SSH -f -n "$n" "cd /mydata/intent-worlds && nohup python3 run.py $ws --tag $TAG --parallel $PARALLEL > ~/run-$TAG.log 2>&1 < /dev/null &" &&
        echo "$n: $ws started" || echo "$n: COULD NOT START ($ws)"
    ) &
  done
  wait ;;
agent)                            # put another agent.py on every node; "agent baseline" puts the repo's own back
  F=${2:?give the agent file, or the word baseline}
  for n in "${NODES[@]}"; do
    ( if [ "$F" = baseline ]; then
        $SSH -n "$n" 'cd /mydata/intent-worlds && git checkout -q -- agent.py && echo "$(hostname -s): baseline agent.py"'
      else
        $SCP "$F" "$n":/mydata/intent-worlds/agent.py && echo "$n: agent.py replaced by $F"
      fi ) &
  done; wait ;;
status)
  for n in "${NODES[@]}"; do
    if $SSH -n "$n" 'pgrep -f "[p]ython3 run.py" >/dev/null'; then echo "$n  running"; else echo "$n  done"; fi
  done ;;
collect)
  TAG=${2:?give the tag}
  mkdir -p results/cluster-$TAG
  for n in "${NODES[@]}"; do
    h=${n#*@}; h=${h%%.*}
    $SCP "$n":/mydata/intent-worlds/results/results.jsonl "results/cluster-$TAG/$h.jsonl" 2>/dev/null || continue
    $SCP "$n":run-$TAG.log "results/cluster-$TAG/$h.log" 2>/dev/null
    rsync -aq -e "$SSH" "$n":/mydata/intent-worlds/results/runs/ results/runs/ 2>/dev/null
  done
  python3 - "$TAG" <<'PY'
import json, glob, sys
tag = sys.argv[1]
have = set()
try:
    for l in open("results/results.jsonl"):
        x = json.loads(l); have.add((x["tag"], x["world"], x["case"], x["run"], x["when"]))
except FileNotFoundError:
    pass
added = 0
with open("results/results.jsonl", "a") as out:
    for f in sorted(glob.glob("results/cluster-%s/*.jsonl" % tag)):
        for l in open(f):
            x = json.loads(l)
            k = (x["tag"], x["world"], x["case"], x["run"], x["when"])
            if x.get("tag") == tag and k not in have:
                out.write(l if l.endswith("\n") else l + "\n"); have.add(k); added += 1
print("added %d result lines under tag %s" % (added, tag))
PY
  echo "table: python3 report.py $TAG" ;;
*) sed -n 2,12p "$0" ;;
esac
