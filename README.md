# MLB 16 Recomp

<p align="center">
  <strong>Native Windows x64 static recompilation of <em>MLB The Show 16</em> (PlayStation 3, <code>BCUS01089</code>, version <code>01.00</code>).</strong>
</p>

<p align="center">
  <a href="https://github.com/kelvin-quida/mlb-16-recomp/releases/tag/0.6.0"><img src="https://img.shields.io/badge/Release-0.6.0-blue" alt="Release 0.6.0" /></a>
  <img src="https://img.shields.io/badge/Platform-Windows%20x64-0078D6" alt="Windows x64" />
  <img src="https://img.shields.io/badge/Method-Static%20Recomp-informational" alt="Static recompilation" />
  <img src="https://img.shields.io/badge/Graphics-Direct3D%2012-blueviolet" alt="Direct3D 12" />
  <img src="https://img.shields.io/badge/Input%20%26%20Audio-SDL3%20%2B%20WASAPI-blue" alt="SDL3 and WASAPI" />
  <img src="https://img.shields.io/badge/Status-Playable%20%2B%20Local%20DD-orange" alt="Playable with local Diamond Dynasty" />
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-BSD--3--Clause-green" alt="BSD-3-Clause" /></a>
</p>

<p align="center">
  <a href="https://recomplauncher.com"><picture><source media="(prefers-color-scheme: dark)" srcset="https://recomplauncher.com/assets/press/launcher/badge-light.svg"><img alt="Get it on RecompLauncher" src="https://recomplauncher.com/assets/press/launcher/badge-dark.svg" height="48"></picture></a>
</p>

<p align="center">
  <a href="#overview">Overview</a> •
  <a href="#project-status">Status</a> •
  <a href="#game-mode-compatibility">Modes</a> •
  <a href="#system-requirements">Requirements</a> •
  <a href="#installation--quick-start">Quick Start</a> •
  <a href="#graphics--performance">Performance</a> •
  <a href="#controls">Controls</a> •
  <a href="#building-from-source">Build</a>
</p>

---

## Overview

**MLB 16 Recomp** runs the US PS3 disc release of *MLB The Show 16* (**BCUS01089**, version **01.00**) natively on Windows x64 by statically recompiling the game's executable and SPU code, building on [MLB 15 Recomp](https://github.com/kelvin-quida/mlb-15-recomp) and the shared [ps3recomp](https://github.com/kelvin-quida/ps3recomp) fork.

- **Static PPU & SPU recompilation (`ps3recomp`)** translates the game's PowerPC (`15,768` functions) and SPU programs (embedded audio/WWS and job modules) to native x64 code, backed by an HLE runtime and hybrid AVX2/FMA + GPU-offloaded Edge geometry.
- **RSX → Direct3D 12** translates PS3 RSX graphics commands to Direct3D 12 with asynchronous PSO compilation, persistent on-disk shader caching, `720p`–`4K` rendering, MSAA, SMAA, and anisotropic filtering.
- **SDL3 & WASAPI** handle gamepad input (with a dedicated background polling thread for DualSense, DualShock 4, DualShock 3, and Xbox), keyboard fallback, native Win32 save-data/text dialogs, and audio output on Windows.
- **Local Diamond Dynasty server (`--online`)** provides a built-in loopback HTTP/1.1 XML (`127.0.0.1:10218`) and `989fls` TCP (`127.0.0.1:10219`) server with 345 REST routes for solo/local Diamond Dynasty.

> [!IMPORTANT]
> You need your own legally obtained copy of *MLB The Show 16* (USA, `BCUS01089`, version `01.00`) as an `.iso` disc image (with a `.dkey` file or `PS3_ISO_DKEY` if encrypted) or an extracted `PS3_GAME` folder, along with its decrypted `EBOOT.ELF`. Game binaries, extracted assets, disc keys, and generated outputs are kept outside Git. See [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

---

## Project Status

**Current release · [0.6.0](RELEASE_NOTES.md)**

| Area | Status | Summary |
| --- | --- | --- |
| Boot and disc/folder loading | Working | Direct play from encrypted/decrypted `.iso` (`.dkey` / `PS3_ISO_DKEY`) or extracted `PS3_GAME` folders without the 5–10 GB Game Data install, plus automatic corrupted Game Data repair. |
| Launchers and setup | Working | Bundles standalone `MLB16Launcher.exe` (with ISO `EBOOT.BIN` extractor), `recomplauncher.json`, `Play_MLB16.bat`, and `Play_MLB16_Online.bat`. |
| Intro, menus, and dialogs | Working | Opening sequence, main hub, WASAPI audio, native Win32 text-input (`cellOskDialog`), and native Win32 save-data picker. |
| In-stadium gameplay | Verified in release tests | Pitching, batting, broadcast transitions, stadium lighting, video boards, team logos, umpire faces, and atomic saves run at 60 FPS or unlocked FPS. |
| Graphics and performance | Active development | Direct3D 12 `720p`–`4K`, MSAA (`Off`/`2x`/`4x`), SMAA, `0x`–`16x` anisotropic filtering, async PSOs, and hybrid GPU + AVX2 Edge geometry. |
| Online / Diamond Dynasty | Local server supported | Solo/local Diamond Dynasty runs via the bundled loopback server (Conquest, Battle Royale, Missions, Captains, Show Shop, Play vs CPU, Extra Innings, offline Marketplace). Official PSN/SDS multiplayer is unsupported. |

## Features

- **Standalone Windows Launcher (`MLB16Launcher.exe`).** Validates your `.iso` or extracted `PS3_GAME` folder (`BCUS01089`), auto-detects or extracts `EBOOT.BIN` from an ISO, auto-starts the local online server, configures Render/Output Resolution (`720p`–`4K`), Fullscreen, VSync, Unlock FPS, Anisotropic Filtering, MSAA, and SMAA, and saves logs to `%APPDATA%\MLB16Launcher\last_run.log` and `server.log`. See [launcher documentation](launcher/README.md).
- **RecompLauncher Integration (`recomplauncher.json`).** Automatic `BCUS01089` detection, straight-to-game launch (`--online`), Display/Graphics/Advanced controls, persistent saves/trophies/server profiles, and one-click `dev_hdd1` cache clearing.
- **Direct ISO & Folder Playback (No 5–10 GB Install).** Contiguous 128 KB block ISO reader with a 16 MB LRU decryption cache (452.9 MB/s measured on a SATA SSD) and direct read-only WAD reading from `PS3_GAME/USRDIR` (~14 MB initial metadata copy).
- **Direct3D 12 Graphics, Anti-Aliasing & Unlocked Gameplay FPS.** `720p`–`4K` rendering, `MSAA` (`Off`/`2x`/`4x`), `SMAA` post-processing, `0x`–`16x` anisotropic filtering, async PSO compilation, persistent shader cache, 100% TV safe-area default, cinematic DoF disabled by default (`MLB16_DEPTH_OF_FIELD=1` to restore), and `--unlock-fps` on an 8192 Hz simulation timing grid (menus remain capped at 60 FPS).
- **Hybrid GPU + AVX2 Edge Geometry (`Edge HLE`).** Offloads Edge SPU skinning and culling to Direct3D 12 compute (`CS_EdgeCull`, preserving triangle draw order) and AVX2/FMA native CPU paths, with automatic SPU fallback and `--edge-hle=off` troubleshooting toggle.
- **Local Diamond Dynasty Server (`server/`).** Implements 345 REST routes + `989fls` TCP, extracts 2016 live rosters (1,278 players), 136 equipment/sponsorship items, and `services.xml` from your own disc, and includes 55 Legends, 66 stadiums, Show Shop, Card Collection/Quick Sell, 6 Captains & Ticket Counter, Missions, Conquest (30 strongholds), Battle Royale (25-round draft), and Game History. See the [local online server guide](docs/ONLINE_SERVER.md).
- **RTTS & Gameplay Fixes.** Build-local `01.00` patches for umpire faces, RTTS batting Dynamic Difficulty, and RTTS equipment unlocks, plus atomic `cellSaveData` slot recreation and Win32 save-data/text-input dialogs.
- **Audio & Input Polish.** Background-threaded SDL3 gamepad polling and rumble (DualSense, DualShock 4, DualShock 3, Xbox), automatic keyboard fallback, and WASAPI audio.
- **Diagnostics & Profiling.** One-command capture (`tools/profile.ps1`) exporting D3D12/RSX/SPU traces, guest frame intervals, and Windows CPU/GPU counters. See [PROFILING_REPORT.md](PROFILING_REPORT.md) and [PROFILING_INGAME_1080P.md](PROFILING_INGAME_1080P.md).

---

## Game Mode Compatibility

| Mode or area | Status | Notes |
| --- | --- | --- |
| Main menu | Working | Navigation, logos, WASAPI audio, and native text/save dialogs are verified. |
| Play Now & Home Run Derby | Gameplay verified | Release testing and profiling cover pitching, batting, lighting, video boards, and transitions. |
| Road to the Show (RTTS) | Playable | Includes build-local `01.00` patches for batting Dynamic Difficulty and equipment unlocks. |
| Franchise & Season | Menu & saves supported | Uses atomic `cellSaveData` slot recreation and the native Win32 save-data picker. |
| Diamond Dynasty | Local server supported | Solo/local Conquest, Battle Royale, Missions, Captains, Show Shop, Play vs CPU, Extra Innings, and offline Marketplace run on `127.0.0.1:10218`/`10219`. Official PSN/SDS servers are unsupported. |

---

## System Requirements

- Windows 10 or 11 (64-bit).
- CPU with **AVX2** and **FMA** support (required by the default release build).
- Your own legally obtained copy of *MLB The Show 16* for PS3 (`BCUS01089`, version `01.00`) plus its decrypted `EBOOT.ELF`.
- A Direct3D 12-capable graphics card (feature level `11_0` or higher) with up-to-date drivers.
- Microsoft Visual C++ Redistributable 2015–2022 (x64). [Download from Microsoft](https://learn.microsoft.com/cpp/windows/latest-supported-vc-redist).

| | Minimum | Recommended |
| --- | --- | --- |
| Gameplay target | 720p output, 60 FPS | 1080p–1440p output, 60+ FPS |
| Processor | AMD Ryzen 3 3100 or Intel Core i3-10100 (4 cores, 8 threads, AVX2/FMA) | AMD Ryzen 5 5600G or Intel Core i5-11400 (6 cores, 12 threads) |
| Graphics card | NVIDIA GeForce GTX 1050 Ti (4 GB) or AMD Radeon RX 570 (4 GB) | NVIDIA GeForce RTX 2060 (6 GB) or AMD Radeon RX 6650 XT (8 GB) |
| Memory | 8 GB RAM | 16 GB RAM |
| Free space | 25 GB | 30 GB |

The free-space estimates cover the game ISO (~21 GB) or extracted folder, runtime, saves, and shader cache — no separate 5–10 GB Game Data install is required.

The hardware tiers are estimates. Actual performance varies by stadium, graphics settings, and driver. The Ryzen 5 5600G and Radeon RX 6650 XT were used for the project’s [performance measurements](#graphics--performance).

---

## Installation & Quick Start

1. Download **`MLB16Recomp-0.6.0-win64.zip`** from [GitHub Releases](https://github.com/kelvin-quida/mlb-16-recomp/releases).
2. Extract the entire archive to a writable folder. Keep `gamedata\`, `vfs\`, and (when included) `server\` next to **`MLB16Recomp.exe`** and **`MLB16Launcher.exe`**.
3. Prepare your US base-disc copy of **`BCUS01089`** (version **`01.00`**) and its decrypted **`EBOOT.ELF`**:
   - **ISO image (`.iso`):** if encrypted, place a `.dkey` file containing the 32 hexadecimal digits alongside the ISO with the same base name, or set `PS3_ISO_DKEY`.
   - **Extracted folder:** select the folder containing `PS3_GAME\` (keep the original WAD and `.HDR` files in `PS3_GAME\USRDIR\`). Place `EBOOT.ELF` at `PS3_GAME\USRDIR\EBOOT.ELF` or select it manually.

### Option 1 — Standalone Windows Launcher (Recommended)

Open **`MLB16Launcher.exe`**, click **Game ISO...** or **Game Folder...**, open **Settings** if you need to browse for `EBOOT.ELF` (or click **Extract EBOOT.BIN from ISO** to extract it for decryption with your own tool), adjust resolution, fullscreen, VSync, Unlock FPS, anisotropic filtering, MSAA, or SMAA, and click **`PLAY`**.

### Option 2 — RecompLauncher

The repository and release ZIP include **`recomplauncher.json`**. When added in [RecompLauncher](https://recomplauncher.com), it validates your `BCUS01089` ISO or extracted folder, launches straight into the game with `--online`, manages persistent saves, trophies, and server profiles in `{data}`, and exposes Display, Graphics, Advanced toggles, and one-click `dev_hdd1` cache clearing.

### Option 3 — Batch Scripts & PowerShell CLI

For a quick menu-driven launch from a release folder or checkout, run **`Play_MLB16.bat`** (offline/standard) or **`Play_MLB16_Online.bat`** (starts the local Diamond Dynasty server and passes `--online`).

You can also invoke **`MLB16Recomp.exe`** directly from PowerShell:

~~~powershell
.\MLB16Recomp.exe --eboot .\EBOOT.elf --game "C:\Games\MLB The Show 16 (USA).iso" --data .\gamedata --windowed
~~~

Useful CLI flags:
- `--game=<path>` — PS3 `.iso` image or extracted folder containing `PS3_GAME`
- `--eboot=<path>` — path to decrypted `EBOOT.ELF`
- `--data=<path>` — writable directory for `gamedata`, trophies, `dev_hdd0`, and `dev_hdd1`
- `--fullscreen` / `--windowed` — borderless fullscreen or windowed mode
- `--resolution=720p` — internal/window resolution (`720p`, `900p`, `1080p`, `1440p`, `4k`, or `WxH`)
- `--vsync=on` — toggle VSync (`on` or `off`)
- `--unlock-fps` — disable VSync and unlock gameplay FPS (menus stay capped at 60 FPS)
- `--flip-pacing=<mode>` — override flip pacing (e.g. `adaptive` or `unlimited`)
- `--aniso=8` — anisotropic filtering level (`0`, `2`, `4`, `8`, `16`; default `8`)
- `--msaa=4` — 3D scene MSAA (`off`/`0`, `2`/`2x`, `4`/`4x`)
- `--aa=smaa` — post-processing anti-aliasing (`off` or `smaa`)
- `--edge-hle=on` — toggle native Edge geometry path (`on` or `off`)
- `--online` / `--offline` — enable or disable the local Diamond Dynasty server bridge
- `--server-host=<host>` / `--server-port=<port>` — override local server endpoint (default port `10218`)
- `--online-id=<id>` — set the local `NP` online ID

Environment variables:
- `PS3_ISO_DKEY` — 32-hex disc key for encrypted ISOs (alternative to a `<name>.dkey` sidecar)
- `MLB16_DEPTH_OF_FIELD=1` — restore the original cinematic depth-of-field blur (disabled by default for a sharper image)
- `EDGE_HLE_STATS=1` — print periodic Edge HLE job statistics to `stderr`

---

## Graphics & Performance

MLB 16 Recomp renders with **Direct3D 12** and supports resolutions from **720p to 4K**, **MSAA** (`Off`, `2x`, `4x`), **SMAA**, and up to **16× anisotropic filtering** — all configurable directly in `MLB16Launcher.exe` or RecompLauncher. Background shader compilation and a persistent shader cache keep frame pacing smooth after your first few games, and **Unlock FPS** lets matches run above 60 FPS while menus stay locked at 60 FPS.

> [!NOTE]
> Cinematic depth of field is turned off by default so backgrounds stay sharp during 3D camera transitions. If you prefer the original PS3 blur, set `MLB16_DEPTH_OF_FIELD=1` before launching.

| Metric | Result |
| --- | --- |
| 1080p unlocked gameplay (in-match) | ~90 FPS average |
| ISO loading speed | 452.9 MB/s (up from 57.8 MB/s before v0.4.4) |
| First-launch disk setup | ~14 MB (direct ISO/folder play, no 5–10 GB install) |

Measurements were taken on a Ryzen 5 5600G and Radeon RX 6650 XT. See the [release notes](RELEASE_NOTES.md) and [profiling report](PROFILING_REPORT.md) for detailed benchmarks.

## Controls

| PS3 action | Keyboard | SDL3 controller |
| --- | --- | --- |
| D-pad / Left stick | Arrow keys | D-pad / Left stick |
| Cross (confirm / skip) | `Z` | South button (A / ✕) |
| Circle (back) | `X` | East button (B / ○) |
| Square / Triangle | `A` / `S` | West / North (X / Y) |
| L1 / R1 | `Q` / `W` | LB / RB |
| L2 / R2 | `1` / `2` | LT / RT |
| Start / Select | `Enter` / `Tab` | Start / Menu & Back / View |
| Close window | `Esc` | — |

SDL3 supports Xbox controllers and recognizes DualSense and DualShock 4 over USB or Bluetooth. Keyboard controls activate automatically when player 1 has no gamepad connected. For a DualShock 3 on Windows, use the Sony SIXAXIS driver or [DsHidMini in SXS mode](https://docs.nefarius.at/projects/DsHidMini/v3/HID-Device-Modes-Explained/); for Bluetooth with DsHidMini, also install [BthPS3](https://github.com/nefarius/BthPS3).

---

## Building from Source

### Prerequisites

- x64 Visual Studio Developer Terminal with the Windows SDK.
- LLVM (`clang-cl`), CMake 3.20 or newer, Ninja, and Python 3.10 or newer.
- Git with recursive submodule support.
- Your decrypted base-disc `EBOOT.elf` placed in the project root (keep your ISO and `.dkey` outside Git).

### Generate, build, and package

From the project root, initialize the pinned [ps3recomp](https://github.com/kelvin-quida/ps3recomp) submodule, generate the PPU/SPU inputs, and build **`MLB16Recomp.exe`**:

~~~powershell
git clone --recursive https://github.com/kelvin-quida/mlb-16-recomp.git
cd mlb-16-recomp
$sdk = (Resolve-Path .\ps3recomp).Path
python -B "$sdk/tools/ppu_loader.py" .\EBOOT.elf -o .\analysis\01.00
python -B "$sdk/tools/ppu_lifter.py" .\EBOOT.elf --functions .\analysis\01.00\EBOOT.functions.json --hle-stubs .\analysis\01.00\EBOOT.imports.json --chunks 260 --jobs 4 --output .\recompiled
python -B "$sdk/tools/gen_hle_nids.py" --out .\generated\ppu_hle_nids.cpp --all
python -B .\tools\build_spu.py --sdk $sdk
cmake -S . -B build -G Ninja "-DPS3RECOMP_DIR=$sdk" -DCMAKE_C_COMPILER=clang-cl -DCMAKE_CXX_COMPILER=clang-cl -DCMAKE_BUILD_TYPE=Release '-DCMAKE_C_FLAGS_RELEASE=/O1 /DNDEBUG' '-DCMAKE_CXX_FLAGS_RELEASE=/O1 /DNDEBUG'
cmake --build build --parallel 8
~~~

CMake fetches SDL3 automatically on the first configure and links it statically into `MLB16Recomp.exe`. Optional configure flags include `-DMLB16_FAST_SPU=OFF` (for CPUs without AVX2/FMA), `-DMLB16_FAST_PPU=ON` (`/O2` + `PPU_FAST_FP` on recompiled PPU units, long rebuild), and `-DMLB16_PROFILE_SYMBOLS=ON` (emit PDB and linker MAP).

To build the standalone launcher, test the local Diamond Dynasty server, and assemble a release ZIP in `dist\`:

~~~powershell
cmake -S launcher -B build_launcher -G Ninja -DCMAKE_CXX_COMPILER=clang-cl -DCMAKE_BUILD_TYPE=Release
cmake --build build_launcher
python -B -m unittest discover -s server -p "test_*.py" -v
.\tools\package_release.ps1 -Version 0.6.0
~~~

### Repository layout

| Path | Purpose |
| --- | --- |
| [main.cpp](main.cpp) and [iso_vfs.c](iso_vfs.c) | Windows entry point, CLI flags, frame clock, and block-cached PS3 ISO / folder VFS |
| [ps3recomp](ps3recomp) | Shared static recompilation SDK, HLE runtime, D3D12 RSX backend, and SDL3 input |
| [src](src) and [cmake](cmake) | Edge HLE (`src/spu`), local online bridge (`src/online`), Win32 save picker, and `01.00` patches |
| [server](server) | Local loopback HTTP/XML + `989fls` TCP Diamond Dynasty server and disc asset extractor |
| [launcher](launcher) | Standalone Windows GUI launcher (`MLB16Launcher.exe`) |
| [recomplauncher.json](recomplauncher.json) | RecompLauncher manifest (Schema v1) |
| [analysis](analysis) | Tracked PPU function maps and import metadata (`01.00`, `01.10`) |
| [tools](tools) and [docs](docs) | SPU generator, profiling scripts, release packager, and local online server guide |

---

## Known Issues

- Rendering and performance vary by stadium, game mode, resolution, and GPU driver; occasional readback or PSO creation spikes can occur in unlocked-FPS testing.
- Default release builds require a CPU with **AVX2** and **FMA** (rebuild with `-DMLB16_FAST_SPU=OFF` otherwise).
- Unlocked FPS is optional; menus remain capped at 60 FPS.
- Official PSN/SDS multiplayer is unsupported. Diamond Dynasty runs locally against the built-in loopback server.
- **Upgrading from `0.1.0`:** delete `vfs\dev_hdd0\game\BCUS01089_R\USRDIR\US32_1220648747.dat` (or raise **Display Area** to `100%` in-game) to clear the old `93%` overscan borders.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| Exit code `2` | Decrypted `EBOOT.ELF` was not found or could not be loaded. Check `--eboot` or place it at `PS3_GAME\USRDIR\EBOOT.ELF`. |
| Exit code `3` | Game `.iso` or `PS3_GAME` folder (`BCUS01089`) was not found. Re-select it and confirm `.dkey` or `PS3_ISO_DKEY` for encrypted ISOs. |
| Visual glitches | Pass `--edge-hle=off` to test without the native Edge geometry path. |
| Diamond Dynasty cannot connect | Launch via `MLB16Launcher.exe`, RecompLauncher, or `Play_MLB16_Online.bat` (`--online`), check ports `10218`/`10219`, and inspect `server.log`. |
| DualShock 3 not detected | Install the Sony SIXAXIS driver or DsHidMini in SXS mode (plus BthPS3 for Bluetooth). |
| Where are launcher logs? | Inspect `%APPDATA%\MLB16Launcher\last_run.log` and `%APPDATA%\MLB16Launcher\server.log`. |

## Contributing

Include the release version or commit hash, CPU and GPU, driver version, game mode or stadium, CLI flags, and reproduction steps when reporting a problem. For crashes or performance issues, attach logs or a profiling summary. See [GitHub Issues](https://github.com/kelvin-quida/mlb-16-recomp/issues).

- [Release notes](RELEASE_NOTES.md)
- [Local Diamond Dynasty server guide](docs/ONLINE_SERVER.md)
- [Launcher documentation](launcher/README.md)
- [Profiling report](PROFILING_REPORT.md) · [1080p in-game profiling](PROFILING_INGAME_1080P.md)

## Credits & Acknowledgments

Built on **[ps3recomp](https://github.com/sp00nznet/ps3recomp)** (and the shared [kelvin-quida/ps3recomp](https://github.com/kelvin-quida/ps3recomp) fork) and **[MLB 15 Recomp](https://github.com/kelvin-quida/mlb-15-recomp)**. Uses **SDL3**, **Direct3D 12**, and **WASAPI**. Community launcher integration is provided via **[RecompLauncher](https://recomplauncher.com)**. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for attributions.

## License

MLB 16 Recomp is an independent preservation project licensed under **BSD-3-Clause**. *MLB The Show 16* and related marks belong to their respective owners. See [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
