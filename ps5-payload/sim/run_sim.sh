#!/bin/sh
# Host simulation of leonida1423d inside the build container (no PS5 needed).
# Run from the ps5-payload directory:  sh sim/run_sim.sh [sha_slide1] [sha_slide2]
set -e
H1="${1:-a46c332968f3dcdfa8ce1417a2cb823235394f73fec43818bb3c89f3a4f320fb}"
H2="${2:-2abdeff0ca4e8cd48f9c9365ec243280d5f2f4d37c530d307bddac6dd832e441}"
WORK=/tmp/l1423
rm -rf "$WORK"; mkdir -p "$WORK"
cp ../LeonidaLoader_v0.7.1.elf "$WORK/LeonidaLoader_v0.7.1.elf"
printf '02301040\n' > "$WORK/vipatch.cfg"
printf '[2026-12-27 01:00:00] in story mode: hud 0x1 (10 children)\n[2026-12-27 01:00:00] pid 4242, title PPSA38500, build 01.002.001 ok\n[2026-12-27 01:00:01] Leonida: Menu v0.7.1 loaded\n' > "$WORK/loader.log"
gcc -O2 -Wall -o /tmp/leonida1423d_host daemon.c plan_apply.c sha256.c \
    -DWORKDIR="\"$WORK\"" -DVIPATCH_CFG="\"$WORK/vipatch.cfg\"" -DLOADER_LOG="\"$WORK/loader.log\""
if ! python3 sim/sim_test.py /tmp/leonida1423d_host "$WORK" "$H1" "$H2"; then
    echo "--- daemon.log (last 60 lines) ---"
    tail -60 "$WORK/daemon.log"
    exit 1
fi
