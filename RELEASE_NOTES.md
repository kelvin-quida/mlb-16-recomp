# MLB 16 Recomp 0.6.1

## Automatic fix for white faces on coaches and generated players when upgrading

If you upgraded from **0.5.3** or earlier while keeping your existing `vfs` or RecompLauncher data folder, some managers, base coaches, and generated players could still appear with solid white/gray faces during games and cut-scenes because older builds saved broken face textures to `HeadFaceCacheFile`. On startup, the game now automatically detects and clears old corrupted face caches so clean faces are regenerated on your next match—no manual file deletion required, and your saves and Franchise/RTTS progress remain untouched.

## Cleaner distant face shading on newly generated heads

Fixed a Direct3D 12 readback gap where the smallest normal-map mip levels (`32×16` and `16×8`) of dynamically baked generated faces were not flushed before SPU compression. All 7 mip levels of newly generated faces are now synchronized and cached cleanly, improving face lighting at distant camera angles.

## Windows download

Download **MLB16Recomp-0.6.1-win64.zip** from the release assets. It includes the Windows x64 game executable, the standalone launcher, `Play_MLB16.bat`, `Play_MLB16_Online.bat`, the local Diamond Dynasty server (with bundled Python), `recomplauncher.json`, and the setup guide.

Runtime: `ps3recomp @ dda82fe3`.

---

# MLB 16 Recomp 0.6.0

## Play Diamond Dynasty solo with the built-in local server

**Diamond Dynasty** is now playable offline against a built-in local server that runs right on your PC. You can explore Conquest (with all 30 MLB strongholds and Steal Fans), Battle Royale (25-round draft and milestone rewards), Show Shop, Card Collection & Quick Sell, all 6 Captains & Ticket Counter, Missions, Play vs CPU, Extra Innings, Custom Uniforms and Logos, Statistics, Game History, and an offline Marketplace. On startup, the server automatically extracts the 2016 live rosters (1,278 players), 55 Legends, and 136 equipment items from your own disc copy. It starts automatically with `MLB16Launcher.exe`, RecompLauncher, or `Play_MLB16_Online.bat`, and ships with a bundled Python runtime—no separate Python installation required.

## Cleaner, smoother graphics with MSAA and SMAA anti-aliasing

Edges on player models, jerseys, and stadium lines look noticeably cleaner with **4× MSAA** and **SMAA** post-processing anti-aliasing enabled by default. You can adjust both options (MSAA `Off`/`2x`/`4x` and SMAA `On`/`Off`) in `MLB16Launcher.exe`, RecompLauncher, `Play_MLB16.bat`, or via the command line (`--msaa` and `--aa`).

## Native Windows save manager

Added a built-in Windows save-data dialog for loading, saving, creating, and managing Franchise, Road to the Show, Season, and roster save slots, complete with full PS3 save metadata support.

## Road to the Show (RTTS) fixes for Dynamic Difficulty and equipment

Fixed a bug where batting **Dynamic Difficulty** stopped advancing in RTTS and Player Lock because the game checked the next teammate in the batting order instead of your player. All RTTS equipment items are also unlocked reliably when playing offline.

## Fixed umpire faces and sharper distant stadium details

Fixed missing or broken umpire faces on models 16–19. The port also disables 720p subpixel culling by default so small, distant stadium details remain visible at higher resolutions, alongside background shader and SPU frame-pacing improvements.

## Windows download

Download **MLB16Recomp-0.6.0-win64.zip** from the release assets. It includes the Windows x64 game executable, the standalone launcher, `Play_MLB16.bat`, `Play_MLB16_Online.bat`, the local Diamond Dynasty server (with bundled Python), `recomplauncher.json`, and the setup guide.

Runtime: `ps3recomp @ 922c6400`.

---

# MLB 16 Recomp 0.5.3

## Play directly from extracted game folders without the huge install

You can now launch **MLB The Show 16** from a decrypted game folder (`PS3_GAME/USRDIR`) without waiting for or keeping a separate 5–10 GB Game Data installation. Keep the original `MLBPS3_GD.WAD`, `MLBPS3_EXT.WAD`, and their `.HDR` files inside `PS3_GAME/USRDIR`—the game reads them directly (read-only), just like when playing from an ISO. On first launch, only about 14 MB of metadata and `SPECIALWAD` files are copied to the virtual HDD.

## Automatic repair for corrupted Game Data files

On startup, the game now checks the header bytes of existing Game Data files against your disc or extracted game folder. If a previously copied file has the right size but corrupted contents, it is replaced automatically so you don't have to clean it up by hand.

## Better folder path handling and safer file reads

Fixed path normalization when launching from a relative `PS3_GAME` folder or a drive-root path (such as `D:\PS3_GAME`). The virtual file reader also adds proper thread-safety locking around size queries and reads, closes folder file handles cleanly, and prevents offset overflow during reads.

## Windows download

Download **MLB16Recomp-0.5.3-win64.zip** from the release assets. It includes the Windows x64 game executable, the standalone launcher, `Play_MLB16.bat`, and the setup guide.

Runtime: `ps3recomp @ 2e5c9167`.

---

# MLB 16 Recomp 0.5.2

- Added the MLB 16 icon to the Windows launcher and game executable. The icon is embedded in both files at build time and appears in File Explorer.

Download **MLB16Recomp-0.5.2-win64.zip** from the release assets.

Runtime: `ps3recomp @ 2e5c9167`.

---

# MLB 16 Recomp 0.5.1

## Fixed mid-game freezes and corrupted graphics

Fixed a synchronization race between SPU/Edge 3D geometry updates and the graphics command queue (RSX FIFO), along with an Edge command-patch size bug that could truncate a trailing RSX method header. Previously, the renderer could jump into a partially written command block and either deadlock the game or corrupt 3D geometry on screen.

## Cleaner blended stadium details and foliage

GPU-offloaded Edge geometry (`CS_EdgeCull`) now keeps the game's original triangle draw order instead of reordering triangles across compute lanes, preventing sorting and flickering glitches on alpha-blended meshes such as stadium palm trees.

## Windows download

Download **MLB16Recomp-0.5.1-win64.zip** from the release assets. It includes the Windows x64 game executable, the standalone launcher, `Play_MLB16.bat`, and the setup guide.

Runtime: `ps3recomp @ 2e5c9167`.

---

# MLB 16 Recomp 0.5.0

## Unlocked frame rate during gameplay (with menus capped at 60 FPS)

You can now run matches above 60 FPS with the new unlocked gameplay frame rate option and unlimited flip pacing mode, while menus stay capped at 60 FPS for stability and predictable UI navigation. Physics and simulation timing were updated to use an 8192 Hz delta-time grid so gameplay speed stays consistent at higher frame rates.

## Much smoother gameplay with far fewer shader stutters

Graphics pipelines and shaders now compile asynchronously on background worker threads, and shader/pipeline caches are flushed to disk in the background instead of stalling the game loop. This drastically reduces sudden pauses and frame drops when seeing new stadiums, players, or camera angles for the first time.

## Faster 3D geometry and CPU performance

3D geometry processing (Edge HLE) can now be offloaded to the GPU using Direct3D 12 compute shaders alongside faster AVX2 CPU paths. Additional CPU, PPU/VMX SIMD, SPU live-holder, and render-target sync optimizations eliminate unnecessary waits between the CPU and GPU—including skipping redundant MAIN-RAM syncs triggered by Edge geometry ring-buffer labels.

## More responsive controller input without frame spikes

Gamepad polling for SDL3 controllers (DualSense, DualShock 4, DualShock 3, and Xbox) now runs on a dedicated background thread. Controller rumble and device polling no longer stall the main game thread during gameplay.

## Simpler setup and launch experience

Added a ready-to-use `Play_MLB16.bat` launcher script (replacing older extra `.bat` files) and a new end-user `README_RELEASE.md` (included as `README.md` in the download package) with straightforward instructions for getting started.

## Windows download

Download **MLB16Recomp-0.5.0-win64.zip** from the release assets. It includes the Windows x64 game executable, the standalone launcher, `Play_MLB16.bat`, and the updated setup guide.

Runtime: `ps3recomp @ bff37df4`.

---

# MLB 16 Recomp 0.4.4

## Much faster loading times from PS3 ISO images

Optimized the built-in PS3 ISO reader (`iso_vfs.c`) to read contiguous 128 KB blocks instead of individual 2 KB sectors with OS read-ahead disabled, and upgraded the decrypted cache from 2 MB direct-mapped to a 16 MB LRU block cache. This dramatically speeds up boot, menu, and match loading from PS3 ISO images across all drives—especially DRAM-less SATA SSDs and mechanical hard drives (measured sequential ISO read throughput improved from 57.8 MB/s to 452.9 MB/s on a SATA SSD).

## Windows download

Download **MLB16Recomp-0.4.4-win64.zip** from the release assets. It includes the Windows x64 game executable and the standalone launcher.

Verified with byte-for-byte ISO decryption, multi-extent 4 GiB boundary, and EOF tests against the encrypted MLB 16 ISO. Shared runtime `ps3recomp @ 787b905e`.

---

# MLB 16 Recomp 0.4.3

## Stadium stands are no longer washed out in white

Fixed a lighting bug where stadium stands and concrete appeared blown out in pure white (such as in Home Run Derby at Petco Park). The game now receives the real sky lighting data from the GPU instead of reading uninitialized memory, so stands, seats, and concrete show natural shading and detail.

## Removed the temporary Fenway Park concrete workaround

With stadium lighting fixed at the root cause, the temporary darkening tweak previously used for Fenway Park's upper-deck concrete is no longer needed. Fenway Park was re-checked during a daytime exhibition under clear skies and renders with natural concrete shading and no white clipping.

## Windows download

Download **MLB16Recomp-0.4.3-win64.zip** from the release assets. It includes the Windows x64 game executable and the standalone launcher.

All 42 shared runtime tests, standalone RSX checks, and startup checks for both MLB 15 and MLB 16 passed. Shared runtime `ps3recomp @ 787b905e`.

---

# MLB 16 Recomp 0.4.2

## Team logos update when you switch teams

The team selection screen now shows the correct logo as you cycle through teams. The fix prevents parts of the previous team's logo from carrying over to the next one.

## Correct team logos in 3D lineup presentations

Team logos update correctly on the 3D lineup graphics shown during a game. We checked team switching and the lineup presentation in a Mets vs. Blue Jays exhibition using Broadcast mode.

## Windows download

Download **MLB16Recomp-0.4.2-win64.zip** from the release assets. It includes the Windows x64 game executable and the standalone launcher.

All 42 shared runtime tests and the startup checks for both games passed. Shared runtime `ps3recomp @ f7a36fdc`.

---

# MLB 16 Recomp 0.4.1

## Sharper backgrounds during camera transitions

The background stays in focus during 3D camera transitions. If you prefer the original cinematic blur, set `MLB16_DEPTH_OF_FIELD=1` before launching the game.

## Better stadium lighting and more visible detail at Fenway Park

The game now waits for the stadium lighting texture to finish rendering before using it. At Fenway Park, the upper-deck concrete is less washed out, so its surface detail is easier to see.

## Fix for color glitches around projected shadows

Invalid shadow coordinates can no longer send invalid color values into the scene.

## Windows download

Get `MLB16Recomp-0.4.1-win64.zip` from the release assets. It includes the game executable and the standalone launcher for Windows x64.

## Tested on Windows

Verified startup and exhibition games in MLB 16, including Fenway Park, and checked the shared graphics changes in an MLB 15 exhibition game.

Runtime `ps3recomp @ 5ef96ff3`.

---

# MLB 16 Recomp 0.4.0

- Added RecompLauncher support on Windows x64. Set up the game from a PS3 ISO or an extracted game folder. Configure window mode, resolution, VSync, anisotropic filtering, and native Edge Geometry from the game page.
- RecompLauncher now manages the game's saves and trophies and provides actions to open the saves folder and clear the temporary PS3 cache.
- Fixed a first-launch stall after game-data setup. The runtime keeps installation writes on the original files, and MLB 16 removes the invalid cache files left by earlier builds.
- In a first-run RecompLauncher test with an empty data folder, MLB 16 reached the main menu at 720p with about 133 MB of local data. The large game archives were read from the ISO in place.

Verification covered all 42 runtime tests, the filesystem regression test, standalone RSX and PPU checks, and 45-second startup and rendering checks in both MLB 15 and MLB 16.

Runtime `ps3recomp @ d64c7192`.

---

# MLB 16 Recomp 0.3.0

- Added SDL3 gamepad support on Windows. DualSense and DualShock 4 can connect over USB or Bluetooth through their native HIDAPI drivers.
- Added DualShock 3 support through the Sony SIXAXIS driver or [DsHidMini in SXS mode](https://docs.nefarius.at/projects/DsHidMini/v3/HID-Device-Modes-Explained/). For Bluetooth with DsHidMini, use [BthPS3](https://github.com/nefarius/BthPS3).
- Xbox controllers remain supported, and the existing keyboard controls are available when player 1 has no controller. A reconnected gamepad can reclaim its previous player slot if that slot is free.
- SDL3 is statically linked into the Windows executable.

Virtual DualSense, DualShock 3 and Xbox controllers were used to check button mapping, sticks, rumble, reconnection and keyboard fallback. Physical PlayStation controller testing is pending.

The verification suite passed all 42 runtime CTest cases, the standalone RSX and PPU checks, and 35-second startup and rendering checks in both MLB 15 and MLB 16. MLB 16 detected an Xbox 360 controller during startup.

Runtime `ps3recomp @ 2c34f372`, the same revision used by MLB 15 Recomp 0.7.0.

---

# MLB 16 Recomp 0.2.0

Windows x64 update introducing the dedicated desktop launcher (**`MLB16Launcher.exe`**), full-screen 100% TV safe-area defaults, stadium video board fixes, and atomic savedata recreation.

> [!IMPORTANT]
> **Upgrading from 0.1.0 (removing old black borders):** If you already launched `0.1.0`, your existing user settings file saved the old `93%` safe-area value. Delete `vfs\dev_hdd0\game\BCUS01089_R\USRDIR\US32_1220648747.dat` (next to `MLB16Recomp.exe`) before launching `0.2.0`, or raise **Display Area** to `100%` in the in-game Options menu, so the new full-screen default takes effect.

---

### New Standalone Windows Launcher (`MLB16Launcher.exe`)

- **One-click setup validation & launch:** Validates your `.iso` (plain decrypted ISO or encrypted Redump ISO with a `<name>.dkey` sidecar / `PS3_ISO_DKEY`) or extracted `PS3_GAME` dump folder (`BCUS01089`), and auto-detects your decrypted `EBOOT.ELF`.
- **Built-in `EBOOT.BIN` extractor for ISO users:** Use **Settings → Extract EBOOT.BIN from ISO** to extract `PS3_GAME\USRDIR\EBOOT.BIN` directly to `%APPDATA%\MLB16Launcher\prepared` so you can decrypt it with your own tool (such as RPCS3's *Utilities → Decrypt PS3 Binaries*); the resulting `EBOOT.elf` is picked up automatically on return.
- **Easy graphics settings & log viewer:** Configure internal/window resolution (`720p`, `900p`, `1080p`, `1440p`, `4K`), Borderless Fullscreen, VSync, and Anisotropic Filtering (`Off`, `2x`, `4x`, `8x`, `16x`). Preferences are stored in `%APPDATA%\MLB16Launcher\launcher.ini` and the last run's output is saved in `%APPDATA%\MLB16Launcher\last_run.log`.

### Full-Screen Display by Default (TV Safe-Area 100% Fix)

- **No more black borders around the screen:** Default TV safe-area sizing (`HORIZONTAL_SIZE` and `VERTICAL_SIZE`) is now `100%` (`1280×720`) instead of the PS3 overscan default of `93%` (`1190×670` with `45px` left/right and `25px` top/bottom borders).

### Stadium Video Boards & Broadcast Presentation Fixes

- **Working video boards & scoreboards:** Configured the D3D12 main-memory render-target readback range (`0x00015100`–`0x002C0100`) and shared SPU texture refresh tracking so stadium video boards and scoreboards update during presentation and live play.

### Savedata Recreation Fix

- **Reliable repeated saves:** `cellSaveData` now handles slot recreation atomically (`temp` stage swap after write completion), preventing leftover stale files when saving repeatedly into the same slot.

---

### For Developers

- **Runtime:** `ps3recomp @ 7a1aca1a` (`codex/mlb-recomp`) — shared across MLB 15 and MLB 16 (`cellSaveData` atomic slot recreation, bounded video board readbacks, and SPU texture refresh tracking).
- **Verification:** Verified with `verify_mlb_all.ps1` (`42/42` `ps3recomp` CTest cases, standalone RSX layout/primitive tests, PPU scaffold ratchet, and MLB 15 + MLB 16 builds and startup smoke tests), plus live verification of the updated `MLB16Recomp.exe` reaching the Main Menu at full `1280×720` (`vp=0,0,1280x720`, zero black borders).
- **Packaging:** Built with `clang-cl` + `Ninja` in `Release` (`/O1 /DNDEBUG`, `MLB16_FAST_SPU=ON`) and packaged via `tools/package_release.ps1` including both `MLB16Recomp.exe` and `MLB16Launcher.exe`.

---

# MLB 16 Recomp 0.1.0

First public experimental release of **MLB 16 Recomp** for Windows x64 — a native PC port of *MLB The Show 16* (`BCUS01089`, version `01.00`) built by translating the original PS3 game code into native Windows code instead of running a full PS3 emulator.

> [!NOTE]
> **What works today (0.1.0):** Booting from your own PS3 disc ISO or extracted game dump, intro sequence, main menus, menu audio, controller/keyboard input, and native Windows text-input prompts. Full in-match gameplay, match audio, and long-session saves are still experimental and actively being tested.

---

### Plays Natively on Windows x64 — No PS3 Emulator Required

- **Direct native execution (`MLB16Recomp.exe`):** The game's PowerPC (`15,768` functions) and SPU (`5` embedded programs plus audio/job modules) code are statically recompiled to run directly on your Windows CPU, paired with a Direct3D 12 graphics layer and native Windows audio.
- **60 Hz pacing & responsive menus:** Frame timing, SPU synchronization, and menu navigation run smoothly at 60 FPS on modern Windows systems.

### Easy First-Time Setup — Load Directly From Your PS3 ISO or Game Folder

- **Simple game picker on first launch:** If you open `MLB16Recomp.exe` without command-line arguments, a setup prompt lets you choose either your **PS3 `.iso` disc image** or an **extracted `PS3_GAME` dump folder**, and remembers your choice in `mlb16_config.ini`.
- **Automatic disc-key detection:** Place a `.dkey` file (32 hex digits) next to your `.iso` with the same name, or set `PS3_ISO_DKEY`, and the built-in ISO reader mounts the disc directly without needing to unpack huge `.WAD` archives first.
- **Clear error messages:** If the `.iso`, disc key, or decrypted `EBOOT.elf` cannot be opened, a clear error dialog tells you what is missing instead of closing silently.
- **Game files are not included:** You must supply your own legal copy of *MLB The Show 16 (USA)* (`BCUS01089`, `01.00`), including a decrypted `EBOOT.elf`.

### Sharper Graphics & Smoother Frame Times with Direct3D 12

- **Persistent shader cache on disk:** Compiled GPU shaders are saved locally after the first time they are seen, cutting down shader-compilation stutter on later launches.
- **Accurate sky & dynamic textures:** Offscreen textures rendered into PS3 main memory (such as dynamic sky/cubemap passes) are synced back properly so lighting and backgrounds render cleanly.
- **Flexible display options:** Launch in a window (`--windowed`), borderless fullscreen (`--fullscreen`), or test custom internal resolutions (`--resolution 720p` / `1080p` / `1440p` / `4k`), VSync (`--vsync on` / `off`), and anisotropic filtering (`--aniso 0..16`).

### Faster Player & Stadium 3D Animation (Native Edge Geometry)

- **Native PC math for heavy 3D scenes:** The game's SPU "Edge" geometry jobs (skinning, blending, and culling players and stadium geometry) run through optimized AVX2/FMA native PC code (`Play_MLB16_EdgeHLE.bat` or `--edge-hle on`, enabled by default), with automatic fallback to the recompiled SPU code for unsupported job paths.
- **Easy troubleshooting toggle:** Pass `--edge-hle off` at any time if you want to compare visuals against the baseline SPU path.

### Full Menu Audio & Native Windows Keyboard Popups

- **Clean menu audio:** All SPU audio mixer/WWS workloads run natively through WASAPI without dropouts in the main menu.
- **Native Windows text-input dialog (`cellOskDialog`):** When the game asks you to enter text (such as a profile or player name), a real Windows text box pops up so you can type directly with your physical keyboard.

### Built-In Performance Tools for Testers

- **One-command capture (`tools/profile.ps1`):** Contributors and testers can record frame timelines, Windows CPU/GPU usage, and slowest-frame summaries (`tools/summarize_profile.py`) to help track down remaining gameplay bottlenecks.

---

### For Developers

- **Runtime:** `ps3recomp @ 91f67ebd` (`codex/mlb-recomp`) — includes persistent D3D12 shader cache (`3fd752f1`), MAIN-RAM offscreen render-target readback (`1857d36d`), and the native Win32 `cellOskDialog` host (`91f67ebd`).
- **Build & Packaging:** Built with `clang-cl` + `Ninja` in `Release` (`/O1 /DNDEBUG`) with `MLB16_FAST_SPU=ON`; packaged via `tools/package_release.ps1`.
- **Metadata:** Tracked PPU function/import maps under `analysis/01.00/` (plus `analysis/01.10/` reference metadata) and empty trophy skeleton `gamedata/trophies/NPWR09772.json`.
