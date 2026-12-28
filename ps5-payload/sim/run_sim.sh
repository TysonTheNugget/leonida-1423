#!/bin/sh
# Host simulation of leonida1423d inside the build container (no PS5 needed).
# Run from the ps5-payload directory:  sh sim/run_sim.sh [sha_slide1] [sha_slide2]
set -e
H1="${1:-32ea4456ba3839fbdedc9dc2767150ac53e2b083b963161d6cdc450d7966f9ce}"
H2="${2:-587573972a57ee63e880d32cf5745df974c6e9b8fabd285227627969e511a909}"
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
