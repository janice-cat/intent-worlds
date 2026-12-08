#!/usr/bin/env bash
# Runs ON one Emulab node (Ubuntu 22.04). Makes it a copy of the measuring machine:
# Docker, DeathStarBench socialNetwork at the pinned commit with the eval patch, seeded data,
# the intent-worlds repo (public worlds only), and the `claude` program for the agent.
# Called by run_cluster.sh; it expects eval-deployment.patch and .env in ~/cluster-in/.
set -euo pipefail
log() { echo "[$(hostname -s) $(date +%H:%M:%S)] $*"; }
DSB_COMMIT=6ecb09706140f8730b5385c08f1386c654c3c526
IN=~/cluster-in

# 1. Disk: the root partition of an Emulab image is small; Docker goes to the extra disk.
if [ ! -d /mydata ]; then
  log "making /mydata on the extra disk"
  sudo mkdir -p /mydata
  sudo /usr/local/etc/emulab/mkextrafs.pl -f /mydata || log "mkextrafs failed; /mydata stays on the root disk"
fi
sudo chown "$(id -u):$(id -g)" /mydata

# 2. Docker, Python, Node, claude
if ! command -v docker >/dev/null; then
  log "installing Docker"
  sudo mkdir -p /etc/docker
  echo '{"data-root": "/mydata/docker"}' | sudo tee /etc/docker/daemon.json >/dev/null
  curl -fsSL https://get.docker.com | sudo sh >/dev/null
fi
sudo chmod 666 /var/run/docker.sock          # run.py calls docker without sudo
sudo apt-get -qq update && sudo apt-get -qq install -y python3-pip git tmux >/dev/null
python3 -m pip install -q --user aiohttp
if ! command -v claude >/dev/null; then
  log "installing Node 20 and Claude Code"
  curl -fsSL https://deb.nodesource.com/setup_20.x | sudo -E bash - >/dev/null
  sudo apt-get -qq install -y nodejs >/dev/null
  sudo npm install -g -s @anthropic-ai/claude-code
fi

# 3. The repo and the system
cd /mydata
[ -d intent-worlds ] || git clone -q -b slim https://github.com/nora-alshareef/intent-worlds.git
cd intent-worlds && git pull -q --ff-only
cp "$IN/.env" .env
if [ ! -d base/socialNetwork ]; then
  log "cloning DeathStarBench"
  git clone -q https://github.com/delimitrou/DeathStarBench.git base
  git -C base checkout -q "$DSB_COMMIT"
  git -C base apply "$IN/eval-deployment.patch"
fi
cd base/socialNetwork
log "starting socialNetwork"
docker compose up -d >/dev/null 2>&1 || docker compose up -d
sleep 30
if [ ! -f /mydata/.seeded ]; then
  log "seeding the social graph (socfb-Reed98)"
  python3 scripts/init_social_graph.py --graph=socfb-Reed98 >/mydata/seed.log 2>&1
  touch /mydata/.seeded
fi

# 4. Check: the same probe table as on the laptop must show no failing probe
cd /mydata/intent-worlds
python3 world.py probe T1 F1 | tail -3
log "node ready"
