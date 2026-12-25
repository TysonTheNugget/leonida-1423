# Leonida Menu v0.7.1 — PS5 firmware 14.23 community patch (test build)

**Download: [v0.1.2 release zip](https://github.com/TysonTheNugget/leonida-1423/releases/latest)** — the PC tool + both required ELFs in one file, for testers who just want to run it.

Run the **Leonida Menu v0.7.1** (by AlexZero) on a **PS5 on firmware 14.23** (ElNino jailbreak).

Status: **Dec 25, 2026 — early test build.** Verified on one retail PS5 (FW 14.23, ElNino, kstuff ElKerninoStuff 0.1.3, ps5debug-NG 14.23, GTA VI PPSA38500 v01.002.001):

- Leonida Menu v0.7.1 loads in Story Mode and its pages open (Teleport, Player Model, View & Camera, ...)
- Teleport to waypoint works
- Free cam / Top-down / Wardrobe / Orbit cam now pass the camera checks (no more "the game refused the camera")
- VI-Patches (Misc → VI-Patches) now apply: No clothing (incl. the Down + R3 hotkey), Weather fix, Close game fix work; Skip intro logos, resolution/preset/ultrawide are written by the tool as soon as the game starts (keep the tool running before you launch GTA VI)
- Close Game from the PS menu: the tool also write the 7-byte SPACECHECK00.dat probe bypass (the fix verified on 14.xx, from ViceTuner) at launch, so closing the game no longer hang with CE-108255-1 — the VI-Patch `close game fix` byte alone was not enough on 14.23
- some actions still answer "Needs loader update" (see Known issues)

There is no official 14.23 build of Leonida yet. This is a community rebase of the official 0.7.1 loader + its embedded menu so it runs on 14.23. Test it, break it, post logs — let's fix the rest together.

Trying another firmware (14.00, 14.10, 14.20, 14.40, 14.42, ...)? See [Enable it on another firmware](#enable-it-on-another-firmware-1400-1410-1420-1440-1442-) — the method we used, with Superbot: https://superbot.gg/invite/4WJ6-H11E-K5NE-VR4N

## Why a tool is needed

On firmware 14.23 GTA VI (`eboot.bin`) is loaded at a **different random base address on every launch** (ASLR), while the loader and its embedded menu were linked for the old fixed base `0x400000` (13.60). So a single static ELF cannot work for everybody.

`leonida1423.py` does the per-launch work for you:

1. finds GTA VI (`eboot.bin`) through ps5debug-NG (port 744)
2. reads its load address → `slide = base - 0x400000`
3. builds the 14.23 loader for that launch (all fixes live in `build_loader.py`)
4. sends the ELF to the console's elfldr (port 9021)
5. applies the two live patches the menu needs (menu-open destructor stubs)
6. prints the tail of `/data/leonida/logs/loader.log` when ftpsrv is reachable

## What you need

On the PS5:

- **Firmware 14.23** (do not update past it)
- **ElNino** jailbreak running → elfldr listening on port 9021
- **kstuff** — ElKerninoStuff 0.1.1 or newer (0.1.3 tested) — https://github.com/Fenix46/kstuff-ng-14.23/releases
- **GTA VI `PPSA38500` v01.002.001** installed and launchable (for example a fake-PKG install mounted with ShadowMountPlus)
- **ps5debug-NG 14.23** running, port 744 open → `ps5debug-NG-14.23.elf` in this repo (load it with Payload Manager or send it to elfldr :9021)

On the PC:

- Python 3.10+
- Capstone: `pip install -r requirements.txt`
- Network access to the PS5 (ports 744 and 9021; ports 2121 ftpsrv and 8084 Payload Manager are optional)

## Quick start

1. Boot the PS5, load ElNino → kstuff → your game mounter (ShadowMountPlus) → **ps5debug-NG-14.23.elf** (port 744 must be listening).
   ⚠️ If your Payload Manager autoload list also starts the **original** `LeonidaLoader-0.7.1` on 14.23, remove it from the autoload list: that build can't see Story Mode on 14.23 (it sits on `hud children 0`) and hold the loader lock, so the rebuilt loader just say `a Leonida loader is already running` and exit. The tool now stop a running unpatched loader by itself (via Payload Manager :8084), but a clean autoload list is less confusing.
2. Make sure GTA VI is **not** running (close it if it is).
3. On the PC:

   ```
   pip install -r requirements.txt
   python leonida1423.py --ps5 <your-PS5-IP>
   ```

   It prints `waiting for GTA VI (eboot.bin) ...` and keeps running.
4. Launch **GTA VI** on the PS5 and load into **Story Mode**.
5. Watch the PC: the tool detects the launch within a second, writes your enabled VI-Patches into the game, builds the loader for it, sends it (`loader sent to elfldr :9021`), applies the menu-open patches and shows the loader log.
6. Open the menu in game. On our test console the loader printed **R3 + Right** after loading — a few seconds after "Leonida: Menu v0.7.1 loaded" shows in the log.

Every new game launch gets a new random base. Leave the tool running: it waits for the next launch and handles it automatically (if a GTA VI process is closed, it goes back to waiting). It only handles **GTA VI (PPSA38500)**: every PS5 app runs as an `eboot.bin` process, so the tool checks the title id first and ignores anything else (BlackBox, Overdrive…) instead of sending the loader to the console. If you start the tool while the game and a loader are already running, it just re-applies the patches — if the menu doesn't load, close GTA VI, make sure the tool is running first, then launch the game again.

Useful flags: `--once` (handle the current game and exit), `--force` (send the loader even if a `payload.elf` loader is already running), `--timeout N` (stop after N seconds), `--out path` (where the built loader ELF is written), `--no-log`.

## Enable it on another firmware (14.00, 14.10, 14.20, 14.40, 14.42, ...)

This whole 14.23 port was done by hand, one log line and one crash at a time — and the method works for any other firmware the same way. You need a PS5 with a working jailbreak entry, FTP, a PC, and **Superbot**.

**Recommended: use Superbot — https://superbot.gg**

Superbot is the AI desktop app we used for the entire 14.23 port: it ran the Python tools, pulled the logs off the PS5 over FTP, read game memory through ps5debug, disassembled the loader and the embedded menu with capstone, patched `build_loader.py`, pushed the rebuilt ELF back to the console and read the next log. A Superbot subscription is what made the loop fast enough to chase down the ~20 different 13.60 leftovers in about a day — doing it by hand means editing and re-reading those files yourself between every test.

> Invite link (we both get rewarded): https://superbot.gg/invite/4WJ6-H11E-K5NE-VR4N — invite code `4WJ6-H11E-K5NE-VR4N`

**What to have on the PS5 (the same stack as 14.23, for your firmware):**

- **A jailbreak entry** for your firmware (on 14.xx that's ElNino) → elfldr on port **9021**, and **kstuff** for your firmware (ElKerninoStuff 0.1.1+ on 14.23) — https://github.com/Fenix46/kstuff-ng-14.23
- **ps5debug-NG built for your firmware** → port **744**. The loader and the PC tool talk to it; the 14.23 build is in this repo, other firmwares need their own (Fenix46's ps5debug-NG branch).
- **ftpsrv** → port **2121**. This is the FTP link between the PC and the console — files back and forth: pull `/data/leonida/logs/loader.log` and `/data/leonida/logs/menu.log` off, push rebuilt ELFs and patch configs back. https://github.com/ps5-payload-dev/ftpsrv/releases
- **Payload Manager** → port **8084** (optional): upload/restart payloads, keep the autoload list clean (do **not** autoload the unmodified Leonida 0.7.1 loader on 14.xx).
- **PC:** Python 3.10+ with `pip install capstone`, and this repo's `leonida1423.py` as the template for the per-launch rebuild.

**The basic method (what we did on 14.23, step by step):**

1. **Prove the entry point.** Load your firmware's ps5debug-NG and the unmodified `LeonidaLoader_v0.7.1.elf`, launch GTA VI into Story Mode and read `loader.log`. The first stop is usually the firmware gate (the loader checks the firmware word, e.g. `0x14230000`).
2. **Get the two numbers.** Read GTA VI's load base for that launch through ps5debug (:744) → `slide = base - 0x400000`; and the firmware word. On 14.xx the game gets a **new random base every launch**, so the loader has to be rebuilt per launch from the `slide`.
3. **FTP back and forth, loop and test.** Pull the logs to the PC → find the address in the loader/menu that is still the old 13.60 layout → patch `build_loader.py` → rebuild → push the ELF back over FTP or send it to elfldr :9021 → relaunch GTA VI → read the next log line. Each fix usually only reveals the next layer — keep the loop small and read the log line right before the crash or the message on screen.
4. **Work down the layers in order.** On 14.23 it went: firmware gate + offset table → per-launch rebase of the loader code constants, hook tables and bounds checks → story-mode detection (range check, HUD filter, fingerprint loop) → script-hook bounds ("actions disabled") → the E-31 menu integrity gate → the embedded menu (code rebase, data-table pointers, seal digest + string table, modified-page flag) → live patches the menu-open path needs → VI-Patch record addresses, early write at launch, the Close Game probe bypass.
5. **Package it for your firmware.** Copy `build_loader.py` and `leonida1423.py` and swap the 14.23-specific numbers (slide, firmware word, bounds, digests, addresses) for the ones you find. **`14.23-PATCHES.md`** §1–§9 is the checklist: every fix, where it lived and what the log showed before it was fixed.

**Share what you find:** open an issue with your firmware, your `loader.log` / `menu.log` and the addresses you found — or send a PR adding your firmware to `build_loader.py` so everyone on that firmware can use it.


## Files

| File | What it is |
|---|---|
| `leonida1423.py` | The tool you run on your PC. Handles one launch (or watch mode). |
| `build_loader.py` | The 14.23 patch pipeline: official loader ELF → loader ELF built for a given game slide. |
| `LeonidaLoader_v0.7.1.elf` | Official, unmodified Leonida loader v0.7.1 by AlexZero (sha256 `c9742632003c7fa05a2c5fd17c2bd7265b35b3653144b91c15c639babd41abbc`). Included so the tool works out of the box; all rights belong to the author. |
| `ps5debug-NG-14.23.elf` | ps5debug-NG rebuilt for 14.23 (required: the Leonida loader talks to it on port 744). From Fenix46/ps5debug-NG's 14.xx branch, sha256 `85982b087dfced385c6bb715ca9a4098908a69ea848a9fed7e580677af5f06ff`. |
| `14.23-PATCHES.md` | Every 14.23 change, with addresses and reasons — for other devs who want to help. |
| `requirements.txt` | `capstone` (only the PC tool needs it; the PS5 needs nothing extra). |

## Known issues / what to test

- **"Needs loader update"** on actions such as Model Changer / Model Swap / Animals. The menu checks for a capability block (magic `HDT1`) in shared memory before allowing those actions; on 14.23 that lookup misses. **Open.**
- **Free cam etc.** — the camera checks now pass (the "game refused the camera" error is gone), but please confirm whether the camera actually move/go back to normal on your console and report.
- **VI-Patches** — the tool now write **every enabled VI-Patch** (Misc → VI-Patches: No clothing, Weather fix, Skip intro logos, ...) into the game the moment the new GTA VI process appears, before the loader is even built. Start the tool first (`python leonida1423.py --ps5 <ip>`) and leave it running, then launch GTA VI. Skip intro logos is read by the game in the first seconds of the launch, so it only work when the tool was already watching. No clothing also works in game with Down + R3.
- **Close Game (CE-108255-1)** — when the Close game fix bit is on, the tool also write the 7-byte `SPACECHECK00.dat` probe bypass at game VA `0x69742c0` (`lea rbx,[rbp-0x1ac]` → `xor ebx,ebx ; jmp 0x6974710`). On 14.xx the game's save-space probe mount SAVEDATA00 read-write and never finish, so closing the game time out and show CE-108255-1. The bypass must be in memory before the probe run (~5 s after launch) — keep the tool running before you launch GTA VI.
- **ps5debug polling** — the tool poll gently (2 s) after a launch is handled and re-send the loader if it die while GTA VI is still open, so it does not race the loader's own ps5debug commands.
- **Another app open (YouTube, ...)** — the official loader pick the game process by build bytes, not by title id: with YouTube open next to GTA VI it attached to YouTube (PPSA01650) and waited there for Story Mode, so the menu never loaded. Close other apps before launching GTA VI; the tool now print a warning while another app's `eboot.bin` process is open, and tell you in the log tail if the loader went to the wrong process.
- Only tested with **PPSA38500 v01.002.001**. Other GTA VI versions/title IDs (PPSA01547, PPSA29660) are untested.
- Loader is built per game launch; after restarting GTA VI the menu needs the tool running again.
- Reboot / Rest Mode: the tool doesn't replace the jailbreak chain; re-run ElNino + kstuff + ps5debug as usual after a reboot.
- Any option that does nothing, crashes, freezes or shows an odd message — that's exactly what we want to hear about.

## Reporting

Open an issue here with:

- your firmware (should be 14.23) and how you run the jailbreak
- which GTA VI title/version you run
- what you pressed and what happened (screenshot of the console crash screen if any)
- if ftpsrv (port 2121) is running: the files `/data/leonida/logs/loader.log` and `/data/leonida/logs/menu.log` from the PS5

The menu log tells us exactly where a broken option stops, so it usually takes one log to pinpoint the next 14.23 gap.

## Credits

- **Leonida Menu v0.7.1 / LeonidaLoader v0.7.1** — AlexZero (https://goodfeelings.cc/leonida)
- **ps5debug-NG** — Fenix46 / ps5debug-NG contributors (14.xx branch)
- **ElNino** — BreadJS / UnknownLabs; **kstuff (ElKerninoStuff)** — Fenix46 / EchoStretch
- **14.23 rebase + patch pipeline** — put together Dec 24–25, 2026 on a retail 14.23 PS5

Fan-made patch, not affiliated with AlexZero or Rockstar. The official loader ELF is bundled unmodified for convenience — if the author wants it removed, open an issue and it's gone.
