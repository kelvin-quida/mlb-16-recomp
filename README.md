# MLB 16 Recomp

**An experimental native Windows x64 static recompilation project for MLB The Show 16 (PlayStation 3).**

![Platform](https://img.shields.io/badge/platform-Windows%20x64-blue)
![Graphics](https://img.shields.io/badge/graphics-Direct3D%2012-blue)
![Status](https://img.shields.io/badge/status-experimental-orange)
![License](https://img.shields.io/badge/license-BSD--3--Clause-green)

## About

MLB 16 Recomp targets the US PS3 disc release, `BCUS01089` version `01.00`. It uses ps3recomp to translate the game's PPU and SPU programs into native code, with an HLE runtime, Direct3D 12 graphics and WASAPI audio. The port builds on the work in [MLB 15 Recomp](https://github.com/kelvin-quida/mlb-15-recomp).

This repository contains the build scripts and compatibility code. Analysis metadata such as PPU function maps and import lists can be tracked here, as in MLB 15 Recomp. Supply your own game files and disc key locally. Game binaries, extracted assets, disc keys, and generated build outputs are kept outside Git.

## Status

| Milestone | State |
| --- | --- |
| PPU and SPU recompilation | Builds on Windows x64 |
| Native boot from ISO | Verified with the base US disc |
| Intro and main menu | Verified with D3D12 and menu audio |
| Gameplay, match audio and saves | Pending validation |

## Building

Use an x64 Visual Studio developer terminal with the Windows SDK, LLVM (`clang-cl`), CMake, Ninja and Python 3.10 or newer. Place the decrypted base-disc `EBOOT.elf` in the project root. Keep your ISO and its key outside Git.

From the project root, initialize the shared [ps3recomp fork](https://github.com/kelvin-quida/ps3recomp) at the revision pinned by this repository and generate the build inputs:

```powershell
git submodule update --init --recursive
$sdk = (Resolve-Path .\ps3recomp).Path
python -B "$sdk/tools/ppu_loader.py" .\EBOOT.elf -o .\analysis\01.00
python -B "$sdk/tools/ppu_lifter.py" .\EBOOT.elf --functions .\analysis\01.00\EBOOT.functions.json --hle-stubs .\analysis\01.00\EBOOT.imports.json --chunks 260 --jobs 4 --output .\recompiled
python -B "$sdk/tools/gen_hle_nids.py" --out .\generated\ppu_hle_nids.cpp --all
python -B .\tools\build_spu.py --sdk $sdk
cmake -S . -B build -G Ninja "-DPS3RECOMP_DIR=$sdk" -DCMAKE_C_COMPILER=clang-cl -DCMAKE_CXX_COMPILER=clang-cl -DCMAKE_BUILD_TYPE=Release '-DCMAKE_C_FLAGS_RELEASE=/O1 /DNDEBUG' '-DCMAKE_CXX_FLAGS_RELEASE=/O1 /DNDEBUG'
cmake --build build --parallel 8
```

The default SPU build uses AVX2 and FMA. Set `-DMLB16_FAST_SPU=OFF` at configure time for CPUs without them. CMake downloads SDL3 on the first configure and links it into the game executable.

## Running

### RecompLauncher

The Windows release ZIP includes `recomplauncher.json` for [RecompLauncher](https://recomplauncher.com/). In Setup, select your US base-game ISO (`BCUS01089`, version `01.00`) and its `EBOOT.ELF`, or select an extracted game folder with `PS3_GAME/USRDIR/EBOOT.ELF`.

Both the ISO and a decrypted game folder support direct play without the 5 or 10 GB Game Data installation. Keep the original WAD files and their headers in `PS3_GAME/USRDIR`. On first launch, the runtime copies about 14 MB of metadata and SPECIALWAD files into the virtual HDD.

The game's page offers window mode, resolution, VSync, anisotropic filtering, and the native Edge geometry toggle. Auto opens in fullscreen from Big Picture. RecompLauncher keeps saves and trophies in its per-game data folder and offers actions to open saves and clear the temporary PS3 cache.

### Command line

For an encrypted ISO, place a local `.dkey` containing the 32 hexadecimal digits alongside the ISO with the same base name, or set `PS3_ISO_DKEY` in your shell. The port also accepts an extracted game directory containing `PS3_GAME`.

```powershell
.\build\MLB16Recomp.exe --eboot .\EBOOT.elf --game 'C:\Games\MLB The Show 16 (USA).iso' --data .\userdata --windowed
```

The default AVX2/FMA build enables the native Edge HLE geometry path from MLB 15. Pass `--edge-hle off` to disable it. Jobs that fall back to SPU execution can use the recompiled entries at `0x0A8A0` and `0x108EC` in the geometry module. Set `EDGE_HLE_STATS=1` for periodic job counts.

Cinematic depth of field is disabled by default to keep the background sharp during 3D transitions. Set `MLB16_DEPTH_OF_FIELD=1` in the game's environment to restore the original blur.

### Controllers

SDL3 supports Xbox controllers and recognizes DualShock 4 and DualSense over USB or Bluetooth. Existing keyboard controls are available when player 1 has no gamepad.

For a DualShock 3 on Windows, use the Sony SIXAXIS driver or [DsHidMini in SXS mode](https://docs.nefarius.at/projects/DsHidMini/v3/HID-Device-Modes-Explained/). For Bluetooth with DsHidMini, also use [BthPS3](https://github.com/nefarius/BthPS3).

## Profiling

Run the profiler and reproduce the slowdown in a game. The default trace covers roughly minutes two through six after launch, allowing time to enter a match. Adjust `-StartSecond` and `-Seconds` to cover the scene. Close the game normally after the capture.

```powershell
.\tools\profile.ps1 -Game 'C:\Games\MLB The Show 16 (USA).iso' -StartSecond 120 -Seconds 240
```

Each capture under `build/profiling` includes the D3D12/RSX/SPU counters in `stderr.log`, the PPU/SPU/RSX trace in `timeline.txt`, the guest frame intervals in `frames.csv`, Windows process and GPU engine counters in `host.csv`, and `summary.txt`. Guest flip timings measure frame requests by the game. Windows GPU engine utilization is sampled for the game process. Use separate captures with the same teams, stadium and camera when testing settings. The profiler accepts the same data directory as the normal runner via `-Data`.

Use `-EdgeHle on` and `-EdgeHle off` to compare Edge geometry performance. These runs include Edge HLE job counts when the native path is active.

## Credits and license

Thanks to the contributors to [ps3recomp](https://github.com/sp00nznet/ps3recomp) and [MLB 15 Recomp](https://github.com/kelvin-quida/mlb-15-recomp). See [LICENSE](LICENSE) for this project's BSD 3-Clause license.

This is an independent preservation project. MLB The Show and related marks belong to their respective owners.
