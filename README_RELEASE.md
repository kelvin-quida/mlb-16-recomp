# MLB 16 Recomp

**Native Windows x64 static recompilation of MLB The Show 16 (PlayStation 3, `BCUS01089` version `01.00`).**

No game files are included. You need your own copy of the US base disc (`BCUS01089`, `01.00`) and its decrypted `EBOOT.ELF`.

## Requirements

- Windows 10/11 (64-bit)
- Direct3D 12 GPU (feature level `11_0` or higher)
- CPU with AVX2 and FMA support (default release build)

## What You Need

1. Your copy of **MLB The Show 16 (USA, `BCUS01089`, version `01.00`)** as either:
   - A `.iso` disc image (if encrypted, place a `.dkey` file containing the 32 hexadecimal digits next to the ISO with the same base name, or set the `PS3_ISO_DKEY` environment variable), **or**
   - An extracted game folder containing `PS3_GAME/`.
2. The decrypted **`EBOOT.ELF`** from the base disc (`01.00`).
   - For an ISO, select it in the launcher or pass it with `--eboot`.
   - For an extracted folder, place it at `PS3_GAME/USRDIR/EBOOT.ELF`.

## How to Run

### Option 1: Built-in Launcher (`MLB16Launcher.exe`)

1. Run **`MLB16Launcher.exe`**.
2. Select your `.iso` file or extracted game folder, and your decrypted `EBOOT.ELF` if needed.
3. Adjust resolution, window mode, VSync / Unlock FPS, anisotropic filtering, MSAA, and SMAA.
4. Click **PLAY**. The launcher starts the local Diamond Dynasty server automatically when available.

### Option 2: RecompLauncher

This ZIP includes `recomplauncher.json` for [RecompLauncher](https://recomplauncher.com/).

1. Add the extracted release folder in RecompLauncher.
2. In **Setup**, select your US base-game ISO (`BCUS01089`, `01.00`) and decrypted `EBOOT.ELF` (or an extracted folder containing `PS3_GAME/USRDIR/EBOOT.ELF`).
3. Launch the game from its page. RecompLauncher manages per-game saves, trophies, and cache clearing.

### Option 3: Batch Scripts & Command Line (`MLB16Recomp.exe`)

For a quick menu-driven launch, run **`Play_MLB16.bat`** (standard) or **`Play_MLB16_Online.bat`** (starts the local Diamond Dynasty server and passes `--online`).

```powershell
.\MLB16Recomp.exe --eboot .\EBOOT.elf --game "C:\Games\MLB The Show 16 (USA).iso" --data .\gamedata --windowed
```

Useful flags:

| Flag | Description |
| --- | --- |
| `--windowed` / `--fullscreen` | Windowed mode or borderless fullscreen |
| `--resolution=720p\|900p\|1080p\|1440p\|4k` | Internal 3D rendering and window resolution |
| `--vsync=on\|off` | Toggle vertical sync (use with `--flip-pacing=adaptive` to stay capped at 60 FPS) |
| `--unlock-fps` | Disable VSync and remove the 60 FPS limiter in gameplay (menus stay at 60 FPS) |
| `--aniso=0\|2\|4\|8\|16` | Anisotropic filtering level (default: `8`) |
| `--msaa=off\|2\|4` | 3D scene multisample anti-aliasing (default: `4`) |
| `--aa=smaa\|off` | Post-processing SMAA anti-aliasing (default: `smaa`) |
| `--edge-hle=on\|off` | Native Edge geometry path (default: `on`; turn off to troubleshoot glitches) |
| `--online` / `--offline` | Enable or disable the local Diamond Dynasty server bridge |

Environment variables:

- `PS3_ISO_DKEY`: 32-hex disc key for encrypted ISOs (if you don't use a `.dkey` file next to the ISO).
- `MLB16_DEPTH_OF_FIELD=1`: Restore the original cinematic depth-of-field blur (disabled by default for a sharper image).
- `EDGE_HLE_STATS=1`: Print periodic Edge HLE statistics to stderr.

## Folders Included in This ZIP

- `gamedata/` — saves (`dev_hdd0/home/00000001/savedata`) and trophies (`trophies/`).
- `vfs/` — virtual PS3 filesystem (`dev_hdd0`, `dev_hdd1` cache, `game`).
- `server/` — local Diamond Dynasty server with a bundled Python runtime (no separate Python install needed).

## Controllers

SDL3 supports Xbox controllers and recognizes DualShock 4 and DualSense over USB or Bluetooth. Keyboard controls are available when player 1 has no gamepad connected.

For a DualShock 3 on Windows, use the Sony SIXAXIS driver or [DsHidMini in SXS mode](https://docs.nefarius.at/projects/DsHidMini/v3/HID-Device-Modes-Explained/). For Bluetooth with DsHidMini, also use [BthPS3](https://github.com/nefarius/BthPS3).

## Troubleshooting

- **Exit code `2`**: Decrypted `EBOOT.ELF` was not found or could not be loaded. Check the path passed via `--eboot` or place it at `PS3_GAME/USRDIR/EBOOT.ELF`.
- **Exit code `3`**: Game ISO or `PS3_GAME` folder (`BCUS01089`) could not be found. Select it again and make sure a `.dkey` or `PS3_ISO_DKEY` is provided if the ISO is encrypted.
- **Visual glitches**: Try passing `--edge-hle=off`.

## More Information

See `RELEASE_NOTES.md` for changelog details and `BUILD_INFO.txt` for the exact commit information. For source code and build instructions, visit the repository at https://github.com/kelvin-quida/mlb-16-recomp.
