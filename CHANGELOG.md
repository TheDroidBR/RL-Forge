# Changelog - RL Forge

All notable changes to RL Forge will be documented in this file.

---

## [2.3.0] - 2027-01-01

### 🚀 Added

- **Inline Custom Decals — Zero `.tfc` / Zero `mods/` (`core/decal_injector.py`, `api/server.py`, `electron/renderer/`):**
  - New **Decal** tab enabling custom PNG/JPG/AlphaConsole decals injected **100% inline** inside native Rocket League `.upk` packages (`PF_A8R8G8B8`, `flags=0x010000`, zero extra `.tfc` files, zero `mods/` folder) with full `UE3PackageLoader` pre-flight validation and original `FGuid` preservation.
  - Supports **Octane**, **Fennec**, **Dominus** (Esports home `1_Diffuse_Skin` + `2_Diffuse_Skin_Mask` shader layout) and **Universal (`Use_UV1=1`)** templates for all cars.
  - Added finish presets (**Painted/Matte**, **Metallic/Gloss**, or **Custom RGB Mask PNG**), resolution selector (`2048×2048` / `1024×1024`), automatic or custom `256×256` inventory thumbnail replacement (`_T_SF.upk`), and persisted source copies under `%APPDATA%\RLForge\custom_decals\applied\` for **Repair Swaps**.
- **Universal Hood Logos (`TrimSheet`) Support (`core/decal_injector.py`, `core/decal_library.py`, `electron/renderer/decal_viewer3d.js`):**
  - Uses pure full-color RLCS Universal Esports logo templates (`skin_autonrg_01` with ordered fallback to `skin_autofalcons_01`, `skin_autonip_01`, `skin_autotwistedminds_01`, `skin_autounifut_01`, and `skin_autosplittone`) so both full-color diffuse artwork and RGBA hood logos render accurately in-game without `RGB` mask darkening.
  - Automatically composites hood logos onto `256×256` library and inventory thumbnails (`thumb_mode="auto"`), displays a **`LOGO`** badge on library cards, and renders the logo live on the hood in the 3D Showroom using Universal UV1 coordinates.
- **External Custom Decal Library & AlphaConsole Importer (`core/decal_library.py`, `api/server.py`, `electron/main.js`, `electron/preload.js`, `electron/renderer/`):**
  - Imports single images (`.png`/`.jpg`/`.webp`/`.bmp`), AlphaConsole `.zip` packs (with Zip Slip path-traversal protection), and local folders with automatic JSON/filename parsing for car template, diffuse, mask, logo, and thumbnail.
  - Stores all library assets, imported packs, and 3D mesh caches strictly outside Rocket League's folder under `%APPDATA%\RLForge\`.
- **Interactive 3D WebGL Car Showroom & 2D UV Inspector (`core/car_mesh.py`, `electron/renderer/decal_viewer3d.js`):**
  - Extracts authentic UE3 `USkeletalMesh` LOD0 geometry (positions, normals, `UV0`, and `UV1`) for Octane, Fennec, and Dominus directly from clean game packages (read-only, cached under `%APPDATA%\RLForge\mesh_cache\`).
  - Zero-dependency offline WebGL1 showroom with studio 3-point lighting, drag-to-orbit, zoom, camera presets (3/4, Side, Top, Rear), auto-rotate, matte/metallic preview, real-time hood logo projection, and a switchable 2D UV pan/zoom inspector with wireframe, original diffuse, and blueprint guides.
- **Classic BakkesMod / AlphaConsole Infinium Black Preset (`core/upk.py`, `core/engines/wheel_engine.py`, `core/engines/base.py`, `core/swapper.py`, `api/server.py`, `core/i18n.py`, `data/images/infinium_black_thumb.png`, `electron/renderer/`):**
  - Dedicated toggle card shown automatically when the target wheel is **Infinium** (`Wheel_InfinityMirror`), patching all `CustomColor` / `TireColor` / emissive / `PaintEmissiveMultiplier` parameters strictly in-place to recreate the classic "Black Hole Infinium" look while preserving the bright silver-white outer ring.
  - Automatically locks wheel paint selection (UI and backend) when enabled to avoid conflicts, supports same-item swaps (`Infinium → Infinium Black`), persists inside `active_swaps.json` / **Repair Swaps** / Combo share codes (`"ib": 1`), and replaces the inventory icon (`Wheel_InfinityMirror_T_SF.upk`) with the matching bundled Infinium Black thumbnail.

### 🐛 Fixes

- **Neon Underglow Height Fine-Tuning (`core/neon_injector.py`):** Tuned automatic per-car `Underglow` Z offset clearance (`+0.96`, Fennec `StartLocation.Z = -8.65`) to eliminate clipping into arena snow/grass while keeping wheel clearance balanced across maps.
- **Bundled Image Fallback in Local API (`api/server.py`):** `/api/images/<name>` now falls back to `get_base_dir() / "data" / "images" / <name>` so bundled UI images (such as `infinium_black_thumb.png`) serve cleanly in both development and frozen PyInstaller builds.
- **Custom Decal Logo Detection & Auto-Heal (`core/decal_library.py`):** Expanded logo filename/JSON key detection (`trim_sheet`, `decal_logo`, `universal_logo`, `auto_logo`, `team_logo`, `crest`, `badge`) and auto-heals legacy library entries missing `has_logo` when an unbaked `logo.png` is present.

---

## [2.2.0] - 2026-12-30

### 🚀 Added

- **Dynamic Vehicle Neon Underglow (`core/neon_injector.py`, `core/engines/body_engine.py`, `core/engines/base.py`, `core/swapper.py`, `api/server.py`, `core/i18n.py`, `electron/renderer/`):**
  - Injects native, unlit additive `ParticleSystem` layers (`Car_FX.Materials.Glow_Mat`, `PSA_Rectangle`, `EPAL_Z`, single-sprite `BurstList`) onto each vehicle's `Underglow` socket via `FXActor_TA.Attachments`, illuminating arena grass, snow, walls, and the garage floor without bleeding onto the car sides.
  - Added automatic per-car height calculation (`_auto_compute_z_offset`) using each vehicle's `SkeletalMeshSocket` (`Underglow`), front wheel bone Z position, and `WheelMeshRadius`, plus fallback attachment cloning with zeroed delays for cars without a `Spawned` attachment (e.g., Takumi `Body_Import`).
  - Added 9 active Neon presets with live animated CSS preview bar and custom color pickers: **Cyber Combo** (Base + Boost + SuperSonic), **RGB Rainbow Loop**, **Boost Reactive** (custom primary/boost colors), **Solid Color**, **Pulse / Breathing**, **Dual Color Fade**, **Police Strobe**, **Fire & Ice**, and **Team Sync + Boost** (`Team0`/`Team1`). All layers detach automatically while airborne (`FXActorEvents.InAir`).
  - Supports applying Neon onto the user's current car without changing the model, persists Neon settings inside `active_swaps.json` for **Repair Swaps**, and encodes/decodes optional Neon fields (`np`, `nc`, `nc2`) in shareable Combo codes.
- **Post-Update "Repair Swaps" Button (`core/swapper.py`, `api/server.py`, `electron/renderer/`):**
  - Persists active swap recipes and applied file SHA-256 hashes inside `_RL_Forge_Backups_<Platform>/active_swaps.json` (atomically updated on swap and cleaned up on restore).
  - Automatically detects swaps overwritten by a Rocket League game update (`needs_repair`) and displays an amber badge plus counter on the new **Repair Swaps** button in the Backups tab.
  - Added `POST /api/swaps/repair-all` to refresh backups with the newly updated official game files before re-applying all saved swaps (preserving custom RGB paint and running full 6-phase UE3 validation).
- **Automatic `products.csv` Sync (`core/swapper.py`, `api/server.py`, `electron/renderer/app.js`):**
  - Updated local and `%APPDATA%\RLForge\data\products.csv` to the latest Toga-Files database (**9,725 items**, +430 new / 141 updated).
  - Implemented non-blocking background auto-update on app startup (`POST /api/products/auto-update`) using `ETag` (`If-None-Match` / HTTP 304), SHA-256 comparison, a 6-hour cooldown, UTF-8 + schema + minimum-row validation, and atomic `.tmp_csv` replacement.
  - Added bundled CSV fallback in `load_products()` and detailed count/delta reporting for the manual **Update Items** button.
- **Dedicated Isolated Swap Engines for All Remaining Cosmetic Slots (`core/engines/`):**
  - Added `AntennaSwapEngine`, `TopperSwapEngine`, `PlayerBannerSwapEngine`, `TrailSwapEngine`, `EngineAudioSwapEngine`, `AvatarBorderSwapEngine`, and `PaintFinishSwapEngine`, all wired into `SwapEngineDispatcher`.
  - Added slot-specific FName extractors in `core/upk.py` (materials, meshes, FX actors, audio profiles, SFX events, short banner names, and thumbnails) plus `extra_mappings` support in `patch_names`.
  - Texture companion packages (`_T_SF.upk`) are now routed cleanly through `BaseSwapEngine` (`slot="__texture__"`) to keep root package mappings (`{pkg}_T`, `{pkg}_T_SF`) and `TThumbnail` aligned without slot-specific asset leakage.
- **Shared-Container & Non-Swappable Slot Safety Guards (`core/swapper.py`):**
  - Blocks slots with no standalone UPK packages (`Bot`, `Player Title`, `Logo`, `Crate`, `Blueprint`) and cross-package swaps on large shared multi-item packs (e.g. `MX_Anthems_*`, `*_premium_skins`, `explosion_esports*`) with clear error messages, while keeping small variant groups (e.g. `explosion_basic`, `wheel_soccerball`) working.

### 🐛 Fixes

- **Import-Safe FName Collision Resolution (`core/upk.py`):** When replacing items whose target UPK already imports the equipped item's name (e.g. `AvatarBorder_Default`, `Antenna_Standard`), `patch_upk_names` now redirects `Import` and `Export` FName references from `dup_idx` to `find_idx` before renaming the old slot, preventing broken `*_` imports and crashes.
- **Stride-36 Chunk Table Shifting & `delta > 0` Fixes (`core/upk.py`, `core/engines/boost_engine.py`):** Added `detect_chunk_stride()` (validating `UPK_MAGIC` at chunk compressed offsets for both 24- and 36-byte entries). Fixed `patch_upk_names` leaving chunk `[2+]` unshifted on `LicenseeVersion >= 34` packages when `delta > 0`, and fixed `BoostSwapEngine.encrypt` to apply `delta` to uncompressed chunk slice bounds and `u_off`.
- **Native Single-Chunk & Multi-Chunk Decrypt/Encrypt (`core/engines/base.py`):** Extended the lossless native zlib AES-256 pipeline to cover single-chunk SeekFree packages (`num_chunks >= 1`) as well as multi-chunk packages, with dual-key fallback (custom AES -> default RL key). Eliminates `RLUPKTool.exe` hangs and `UnicodeDecodeError` crashes on `_T_SF.upk` files. Added `encoding="utf-8", errors="replace"` to `RLUPKTool.exe` subprocess calls as fallback safety.
- **Decal Package & Material Mapping (`core/engines/decal_engine.py`, `core/upk.py`):** `DecalSwapEngine` now always remaps `target_package -> orig_package` (fixing the 152 decals where `Package != Name`), and `get_decal_names_from_list` skips car `Body_*_MIC` materials in favor of decal-specific materials.
- **Base Package Remapping & Texture Placeholder Cleanup (`core/engines/base.py`, `core/swapper.py`):** `BaseSwapEngine.patch_nametable` now always remaps `target_package -> orig_package` (and preserves `{base}_T` when `orig_name != orig_package`, e.g. `Explosion_Basic_Green` inside `explosion_basic_T_SF.upk`). Temporary `_T_SF.upk` placeholders are now cleaned up on failure so 25-byte stubs are never left in `CookedPCConsole`.
- **Full Deep ULinkerLoad Validation in `UE3PackageLoader` (`core/ue3_loader.py`, `core/engines/base.py`, `core/swapper.py`):**
  - Uses `detect_chunk_stride()`, verifies `UncompressedOffset` continuity across all chunks, and decompresses/size-checks *every* zlib sub-block (not just the first).
  - Parses the **entire** `NameTable` (removed the 2,000-name cap), strips in-place null-padding correctly, and rejects duplicate `FName` entries (which corrupt UE3's `GNames` hash table).
  - Validates `Import` (`ClassPackage`, `ClassName`, `ObjectName`, `OuterIndex`) and `Export` (`ObjectName`, `ClassIndex`, `SuperIndex`, `OuterIndex`, `ArchetypeIndex`, and `SerialOffset + SerialSize` strictly within the decompressed chunk range).
  - Scans serialized `LinearColor` / `Vector` `StructProperty` payloads inside every Export for `NaN`/`Inf` values (catching UE3 additive-shader / octree crashes before launch).
  - Added optional **Contract Check** comparing the modified package against its original backup (`orig_backup_path`) to verify expected package identity and `ProductAsset_*` class parity. Wired into both `BaseSwapEngine.validate()` and `audit_all_swaps()`.
- **True-black Alpha Boost:** `patch_upk_colors` now also patches the `GlowColor` particle instance parameter (stored under the generic `Vector` / `Color` property names inside `ParticleSysParam`) and the `LensFlareColor` distribution fallback (previously left at white `1,1,1`). These untouched sources caused the grayish tint and lens-flare sparkles when painting the boost black.
- **AES Partial Trailing-Block Corruption & `BoostSwapEngine` Unification (`core/engines/base.py`, `core/engines/boost_engine.py`, `core/ue3_loader.py`):** Fixed `BaseSwapEngine.decrypt`/`encrypt` and `UE3PackageLoader` to AES-256-ECB decrypt/encrypt only complete 16-byte header blocks (`(hdr_len // 16) * 16`) and preserve trailing plaintext bytes verbatim (matching Psyonix's UPK format, e.g., the final 8 zero bytes of `Boost_AlphaReward_SF.upk` before Chunk 0), eliminating header-tail corruption and Chunk 0 magic spillover. Removed duplicated legacy `decrypt`/`encrypt` logic from `BoostSwapEngine` so boosts share the unified single/multi-chunk lossless + dual-key AES pipeline, and ensured `target_package -> orig_package` remapping when package and item names differ.
- **Duplicate Package `FGuid` Preservation & Boost `LookupTable` Min/Max Fix (`core/engines/base.py`, `core/upk.py`):** `BaseSwapEngine._preserve_original_guid()` now restores the original package's `FPackageFileSummary.Guid` from its backup so swapped packages never collide with the target package's `FGuid` inside UE3's linker/cache (e.g., `Boost_Standard_SF.upk` vs `Boost_AlphaReward_SF.upk` both sharing `e0d81863...` during the same session). Also fixed `patch_upk_colors()` to update both `min` and `max` entries of `RawDistributionVector.LookupTable` (previously leaving `min=0.125 > max=0.001` when painting black).
- **Neon Underglow Particle Pool & Attachment Isolation (`core/neon_injector.py`):** Set `bIsCachedInPool = False` on injected `ParticleSystemComponent` exports and cleared `bExistingAttachment = False` on cloned `FXActor_TA.Attachments` entries. Previously, loading a Neon-swapped car first in a session could cause swapped Rocket Boosts (e.g., `Boost_Standard` → `Boost_AlphaReward`) to fall back to the default Standard flame particles.

---

## [2.1.0] - 2026-09-16

### 🚀 Major Stability, Engine Overhaul & Zero-Crash Mega Audit

- **Modular Specialized Swap Engines (`core/engines/`):**
  - **Strategy Pattern & Absolute Slot Isolation:** Decoupled the monolithic swapping logic into dedicated, isolated engine classes (`WheelSwapEngine`, `BodySwapEngine`, `DecalSwapEngine`, `GoalExplosionSwapEngine`, `BoostSwapEngine`, and `SwapEngineDispatcher`). Any tweak or experimental logic applied to one specific slot (e.g. Rocket Boosts) is now 100% physically isolated and cannot impact or regress any other cosmetic types (Wheels, Bodies, Decals).
  - **WheelSwapEngine:** Specialized in 3-way FName dynamic mapping (`wheel_mat`, `wheel_mat_painted`, `wheel_sm`), supporting full custom RGB/HSV paint injection with deep black support.
  - **BodySwapEngine:** Dedicated chassis and body material preservation, ensuring car geometry and trim remain perfectly aligned.
  - **DecalSwapEngine:** Dynamic decal material and thumbnail remapping without unwanted shader color contamination.
  - **BoostSwapEngine:** Dedicated particle systems, combustion jet flame (`rgb_color_flame`), and tailpipe smoke styling with micro-epsilon protection (`0.001`) preventing UE3 vector collapse.
  - **Full Volumetric Boost Smoke & Trail Painting:** Extended `patch_upk_colors` to traverse Cascade particle systems and patch `RawDistributionVector` lookup tables (`StartColor`, `ColorOverLife`) across all keyframes with proportional intensity scaling. Additionally expanded `AlphaReward_MIC` vector lookback window to 160 bytes in reverse order to patch `CoreColor`, ensuring the entire long smoke trail renders in pitch black (or selected custom RGB) with complete visual cohesion instead of only the initial exhaust nozzle puff.
  - **GoalExplosionSwapEngine & Multi-Chunk Realignment:**
    - Resolved `Failed to read 16 bytes at offset ... from 'explosion_basic_SF.upk' (Chunk 2 ultrapassa tamanho do arquivo)` when swapping from Standard Goal Explosion (`explosion_basic`) to multi-chunk explosions such as Hellfire (`Explosion_Skull`, 15 chunks) or Sub-Zero (`Explosion_Ice`, 8 chunks).
    - Added universal multi-chunk engine support to `BaseSwapEngine` (supporting 36-byte stride with 12-byte padding, 24-byte stride, and dynamic `delta` header shifting), and updated `GoalExplosionSwapEngine.patch_nametable` to map root packages (`target_package` -> `orig_package`), SeekFree package entries (`{pkg}_SF`), and distinct item names (`target_name` -> `orig_name`).
    - Preserved strict modular isolation so `BoostSwapEngine` and all other engines remain completely independent and unmodified.
  - **Lossless Multi-Chunk UE3 Engine (`BoostSwapEngine`):** Native multi-chunk decompression and recompression supporting both 36-byte stride (with 12-byte padding) and 24-byte stride. Preserves all auxiliary chunks (such as Chunk 1's Wwise audio event `Play_UI_BoostFail` in Alpha Boost) which were previously discarded by legacy tools, eliminating crashes on boost activation.
  - **Zero-Delta Duplicate Name Renaming:** When target names pre-exist in the package name table (e.g. `Boost_Standard` existing at index 88 of `Boost_AlphaReward_SF.upk`), candidate names now maintain the exact same string length (`len(candidate) == len(existing)`), enforcing bit-for-bit in-place null-padding (`delta = 0`) and completely preventing header and table offset misalignments.
- **Deep Linker Integrity & `Bad name index` Detection in `UE3PackageLoader` (`core/ue3_loader.py`):**
  - **Phase 4 Linker Scrutiny:** Added strict traversal of `FObjectImport` (28-byte stride) and `FObjectExport` (72-byte stride) tables. If any `ObjectNameIndex` or `ClassNameIndex` is out of bounds (`< 0` or `>= NameCount`), the validator flags a `CRITICAL` error and predicts the fatal engine `appError called: Bad name index X/Y` before the game is even launched, completely preventing game crashes and keeping original backups intact.

- **Native Loss-Less UE3 Compression & Encryption Engine (`core/upk.py`):**
  - **Replaced Buggy Legacy Tool for Multi-Chunk Packages:** Discovered that legacy community tools (`RLUPKTool.exe`) read chunk entries with a fixed 24-byte stride (`u_off`: 8, `u_sz`: 4, `c_off`: 8, `c_sz`: 4), whereas modern Rocket League (LicenseeVersion 33) uses a 36-byte stride with 12 bytes of padding. This caused legacy tools to read chunk 1 offsets into the padding, completely discarding chunk 1 (containing essential audio and particle events like `Play_UI_BoostFail`), resulting in fatal crashes upon boost initialization.
  - **High-Performance Native Pipeline:** Implemented pure-Python native decryption, multi-chunk decompression, unified single-chunk recompression with level 9 zlib, and AES-256 ECB encryption. Guarantees 100% byte preservation, zero dropped chunks, and instant (sub-second) execution without external subprocesses.
- **Deep zlib Chunk & Sub-Block Verification in `UE3PackageLoader` (`core/ue3_loader.py`):**
  - **Decompression Integrity Verification:** Upgraded the linker simulator to inspect compression headers, verify that block uncompressed totals match header summary declarations, and test zlib stream decompression on chunk sub-blocks. Corrupted, truncated, or empty chunks now trigger immediate `CRITICAL` flags before files ever reach the game directory.
- **Atomic Pre-Flight Validation Gate in Swap Pipeline:**
  - Every modified file must pass 100% of `UE3PackageLoader` checks (including deep zlib decompression) before being committed to `CookedPCConsole`. If any anomaly is detected, the swap is aborted immediately and original files remain completely untouched.
- **Dedicated "Validador" Tab in RL Forge GUI:**
  - Added a new "Validador" tab with real-time health status banners, 1-click audit of all active game swaps, individual UPK file inspection, and an interactive UE3 Linker diagnostics console.
- **Zero-Crash UE3 Cooked UPK Header & Table Realignment:**
  - **Comprehensive Header Table Pointer Shifting:** Resolved fatal engine memory access violations and `Bad name index` crashes by fully shifting absolute file offsets in `FPackageFileSummary` (`DependsOffset`, `ImportExportGuidsOffset`, thumbnail pointers, and summary-embedded chunk offsets) whenever string buffer deltas occur (`delta != 0`).
  - **Universal Export Serial Offset Synchronization:** Removed legacy `serial_size > 0` constraints; all exports whose serial offsets reside after modified name tables are dynamically shifted and aligned with chunk memory payloads.
  - **4KB Fast-Path Header Buffer:** Expanded initial package probe buffer from 512 bytes to 4096 bytes, guaranteeing 100% instant native header inspection even for packages with unusually deep header offset tables (up to 750+ bytes).
- **Crash-Proof Boost & Particle Swaps (Alpha Boost, Standard, etc.):**
  - **Dynamic Collision-Free FName Deduplication:** Replaced static name redirection with a dynamic collision-free generator verifying candidate names against the entire package name table, completely preventing Unreal Engine FName hash table corruption.
  - **Single-Quoted Composite Object & Archetype Resolution:** Expanded composite object scanner to detect and remap quoted archetype references (e.g. `ClassName'Package.Object'`) alongside standard dot notation, ensuring all particle systems, meshes, and sound cues resolve cleanly.
- **Robust AES-256 Cryptographic Pipeline & Dual Fallback:**
  - **Base64 Argument Compliance:** Corrected `RLUPKTool.exe` parameter formatting from hexadecimal to Base64, eliminating invalid key length exceptions on encrypted packages.
  - **Dual Cryptographic Fallback Engine:** Implemented dual-path fallback in both decryption and encryption phases: custom CSV keys are attempted first with automatic fallback to RLUPKTool's embedded master key (and vice-versa), guaranteeing flawless swaps for custom-keyed items (such as the Grand Slam Goal Explosion, DLCs, and third-party UPKs).
- **Decal & Skin Dynamic Material & Thumbnail Remapping:**
  - **Full `Skin_` Item Classification:** Added dynamic material (`MIC_Body_...`, internal skin MICs) and thumbnail (`T_Skin_...`) extraction and remapping for Decal swaps, preventing untextured models or crashes when rendering custom decals on vehicles.
- **Synthetic Companion Texture Packages (`_T_SF.upk`) & Pure Restore:**
  - **Dynamic Companion Package Instantiation:** If a target cosmetic requires a separate companion texture package (`_T_SF.upk`) while the equipped item had none, RL Forge automatically creates the necessary synthetic companion package and registers an atomic placeholder backup.
  - **Pristine Rollback Cleanup:** Restoring an item now detects synthetic placeholders and purges them completely from `CookedPCConsole`, restoring original game directory state with 100% fidelity.
- **Precision Structural Color Patching & Zero-Crash Black Paint:**
  - **Bit-for-Bit Structure Preservation & In-Place Null-Padding:** Enforced strict in-place null-padding when replacement names fit within the original FString buffer (`len(new_bytes) <= old_data_len`), guaranteeing `delta = 0` and eliminating shifts in Cooked SeekFree chunk offset tables and export serial pointers. This permanently eliminates the fatal `Failed to read 16 bytes at offset ... Please delete file and recook` crash on boost swaps (such as Standard -> Gold Rush / Alpha Boost).
  - **Fixed Black Boost Rendering Crash:** Resolved crash on map/match load caused by setting exact zeros `(0, 0, 0)` in additive particle shaders (which resulted in `NaN` / division by zero during particle vector normalization and octree bounding box registration). Black paint now injects a safe micro-epsilon `0.001` that renders 100% pitch black in the UE3 viewport while keeping vector math completely finite and stable.
  - **Full Boost Flame & Jet Integration:** Added `Outer_Color` alongside `Inner_Color`, `CarBoostGlowColor`, and `SourceColor` to combustion parameters, ensuring black boost smoke and black tailpipe flame render with flawless visual cohesion.
  - **Alpha / Intensity Multiplier Preservation:** Preserved native HDR intensity and opacity multipliers on particle parameters (`Inner_Color` 6.0, `Outer_Color` 3.0), preventing particle attenuation destruction.
  - **Complete Wheel Color Coverage (Alpha Wheels / Goldstone):** Replaced rigid export serial range filters with strict property structure validation (`ParameterValue -> LinearColor` preceded by `ParameterName`). All 14 color instances of Goldstone wheels (`CustomColor` and `RimColor`) across all LOD levels and seekfree preload tables are now 100% cleanly painted.
- **Zero-Setup Multi-Tier Auto-Detection (Steam & Epic Games):**
  - Implemented multi-tier discovery inspecting Windows Uninstall Registry (HKLM/HKCU, 64-bit and 32-bit), Steam `libraryfolders.vdf` across all custom library drives, Epic Games JSON manifests (`%ProgramData%\Epic\...\Manifests`), and brute-force scans across drive letters `C:` through `I:`.
  - Intelligent directory resolver ensuring `TAGame\CookedPCConsole` and `Startup.upk` presence.
  - Silent background auto-detection on application startup and instant detection on platform toggle switch.
- **Pre-Flight Write & Permission Verification (UAC / `C:\Program Files`):**
  - Pre-flight write check immediately validates write access to `CookedPCConsole` and `_RL_Forge_Backups` before attempting swaps.
  - Configured Electron build with `requestedExecutionLevel: "highestAvailable"`, prompting for administrative privileges when installed in protected directories.
  - Actionable error diagnosis modal with explicit instructions to "Run as Administrator" instead of vague system errors.
- **Atomic & Crash-Safe UPK Replacement:**
  - Replaced direct in-place file writes with atomic staging (`.tmp_swap` committed via `os.replace`), completely preventing 0-byte or corrupted game files if interrupted.
- **UPK Binary Integrity & Magic Verification:**
  - Enforced Unreal Engine UPK magic validation (`0x9E2A83C1`) and file size verification on decryption and encryption passes.
- **Strict Slot Isolation in Name Table Patching:**
  - Wheel and rim material mappings are now strictly isolated to wheel swaps (`is_wheels`), and chassis mappings to car bodies (`is_body`), eliminating cross-slot asset contamination on complex packages (e.g. Alpha Boost cones being treated as wheels).
- **Post-Swap Garage Guidance Modal:**
  - Added an intuitive visual guide after successful swaps, showing the exact item to equip in the in-game Garage and what it will transform into on the field, with a persistent "Don't show again" preference.
- **Interactive Error Diagnosis Modal:**
  - Replaced quick-fading toast errors with a persistent diagnostic modal providing step-by-step guidance for game running, permissions, and directory configuration.
- **Full Internationalization (i18n) & UI Parity:**
  - Complete English and Portuguese (pt-BR) coverage across all interface modals, error screens, preset exporter/importer, and console logs, with persistent language toggle state.

---

## [2.0.2] - 2026-09-13

### 🐛 Bug Fixes & Engine Stability

- **Fixed UE3 Engine Crash on All Swapped Items:** Deep reverse-engineering revealed that in Unreal Engine 3 Cooked SeekFree UPK packages, exports resolve payload data via chunk-relative offsets. In-place null-padding preservation is now strictly maintained whenever replacement strings fit within the original buffer (`delta = 0`), ensuring zero table offsets shift and 100% bit-for-bit chunk layout integrity.
- **Chunk Synchronization & Header Integrity:** When string expansions occur (`delta > 0`), both `UncompressedOffset` and `CompressedOffset` in the Cooked SeekFree Chunk Table (`FCompressedChunkInfo`) are synchronized alongside `Export.SerialOffset` and table pointers. Erroneous header padding before the chunk table was completely eliminated, preventing `Bad name index` engine lookup crashes.
- **Instant Native Package Name Extraction:** Integrated native AES-256-ECB header decryption via `cryptography`, speeding up target package inspection and dynamic chassis/material detection from ~5–10 seconds down to ~5 milliseconds.
- **Updated Item Database:** Synced local `products.csv` database with the latest Toga-Files repository (9,295 items across 22 cosmetic categories).
- **Environment & Launcher Enhancements:** Improved Python virtual environment auto-detection in Electron `main.js` across junction points and Windows shortcuts.

---

## [2.0.1] - 2026-08-07

### 🐛 Bug Fixes & Stability

- **Initial FName & Header Adjustments:** Early adjustments to name table patching and binary table realignment.
- **Dependency & CSV Updates:** Updated database dependencies and package handling.

---

## [2.0.0] - 2026-05-24

> **Complete rewrite.** Version 2.0.0 is a total refactoring of RL Forge — new architecture, new interface, new features, and radically superior performance. Users of 1.0.0 will experience a completely different product.

### 🏗️ Architecture

- **Migration to Hybrid Electron + Flask:** Complete departure from CustomTkinter in favor of a native desktop UI running on Electron (HTML5/CSS3/JS) with a headless Flask backend in Python. The interface loads instantly, is pixel-perfect, and utilizes GPU acceleration via Chromium.
- **Independent Steam and Epic Modes:** Each platform has its own game directory (`pkg_dir_epic` / `pkg_dir_steam`) and its own backups folder (`_RL_Forge_Backups_Epic` / `_RL_Forge_Backups_Steam`). A visual platform toggle pill in the title bar allows switching between modes with a single click, preserving all configurations for each platform.
- **Automatic Migration of Legacy Settings:** Upon opening for the first time after the update, the previous `pkg_dir` is automatically migrated to the active platform's configuration key without any data loss.

### ✨ New Features

- **Dynamic Painting System (RGB):** Full color picker allowing the application of any hexadecimal color to any in-game item.
- **Brightness/Intensity Control:** Slider to adjust the intensity of the applied color, enabling high-intensity neon and glow effects.
- **Self-Item Painting:** Allows selecting the same item on both sides to apply only the custom paint/color without changing the item's baseline model.
- **Recent Colors Grid (2×4):** The 8 most frequently used colors are saved and displayed as clickable swatches. Recent colors are only added after a successful swap using the chosen color — never upon mere selection.
- **Out-of-the-Box Color Preloading:** When launching the app for the first time, the grid comes pre-populated with vibrant and classic neon colors.
- **Color Variants in Picker:** When selecting an item on the right side, a bar of colored dots displays all available painted variants for quick selection.
- **Combo System (Presets):** Save, apply, and share entire swap combos. Supports exporting and importing via compressed, URL-safe Base64 codes.
- **Automatic Game Folder Detection:** An algorithm that reads the Windows Registry and Steam/Epic manifest files to auto-configure the directory in a single click, respecting the active platform.
- **Favorites System:** Mark items as favorites with ★ and filter to see only them in both pickers simultaneously.
- **Embedded Execution Console:** A collapsible panel at the footer displays all operation logs in real time, with visual distinction by type (error, success, info).
- **Internationalization (PT-BR / EN):** The entire interface is dynamically translated. Includes a language toggle in the title bar.
- **Real-Time Game Status:** An indicator in the title bar displays whether Rocket League is running, utilizing polling every 10 seconds.

### ⚡ Performance

- **Pre-computed Product Index:** When loading the catalog's 9,008 items, all search fields (`_labelL`, `_nameL`, `_slotL`) and display properties (`_slotName`, `_baseLabel`, `_slotColor`, `_emote`) are computed **only once** and cached. Subsequent searches are pure O(n) string comparisons without object allocation.
- **List Virtualization (Infinite Scroll):** Renders only 80 cards per batch. An `IntersectionObserver` monitors an invisible sentinel at the end of the list and automatically loads the next batch on scroll — no pagination, no buttons. The DOM never holds more than ~80–160 card nodes per list simultaneously.
- **Intelligent Debounce with `requestAnimationFrame`:** Searches with `< 2` characters are instantaneous; longer queries wait for a 250ms typing pause, and rendering is scheduled in the next animation frame to prevent blocking the input thread.
- **Global Constants:** `COLORS_SORTED` and `SEARCH_SHORTHANDS` are defined once at the module level — eliminating the recreation of arrays on every keystroke that occurred previously.
- **Result:** Search UI responsiveness went from a ~400ms freeze per keystroke to `< 16ms` (1 frame) on any search.

### 🐛 Bug Fixes

- **`Cannot read properties of null (reading 'style')` Crash in Backups:** Fixed a DOM lifecycle bug where the `#backups-empty` element was destroyed by `innerHTML = ""` and consequently returned `null` on subsequent `getElementById` calls. The element is now detached before clearing the container and always re-appended (even when hidden) at the end of each render path.
- **Complete Painting of Alpha Boost (Black/Dark):** Identified and corrected binary signatures for particle emission and ignition (`CarBoostGlowColor`, `SourceColor`, `ParameterValue`), allowing clean dark custom paint effects.
- **Automatic Texture Synchronization:** Implemented automatic detection and replacement of companion texture packages (`_T_SF.upk`), completely eliminating the "smooth/flat" chassis visual bug after swapping.
- **Seekfree Composite Package Resolution:** Fixed a game crash when swapping Dueling Dragons (`explosion_Dragon`) to Classic (`Explosion_Default`) by implementing a composite prefix scanner to dynamically detect and remap nested resource paths inside seekfree packages (e.g., skeletal meshes and particle systems).
- **Dynamic Casing Resolver:** Integrated case-insensitive lookup resolving generic lowercased replacements to their original capitalized strings (e.g., thumbnail assets and skeletal meshes) for stable asset binding.
- **Chain Swap Protection:** The swap engine prioritizes reading from original clean backups, preventing previous swaps from contaminating new swap operations.
- **Unicode (UTF-16) Support:** Unicode names now parse and encrypt correctly (e.g., Dieci Wheels).
- **Hidden `.upk` Extension in Backups List:** Backup file names are now displayed without their technical file extensions, resulting in a cleaner UI.
- **Recent Colors Behavior:** Colors are no longer added to the grid simply by clicking them — they are only added after a successful swap is completed with that color.

### 🔒 Security

- **Triton / Cannonboy Safety Block:** Explicitly disabled and blocked any swaps containing Triton wheels (internal name `cannonboy`) as source or target to avoid fatal UI/icon rendering crashes in the game's garage.
- **Painted Octane Blocking:** Swaps using RGB paint or painted variants on `Body_Octane` are explicitly blocked, as their materials reside in the global `Startup.upk`. Unpainted swaps remain allowed.
- **OEM / Startup.upk Safety Block:** Validation and blocking of swaps targeting OEM wheels (which are preloaded in the `Startup.upk` memory space), safeguarding the user's account from Easy Anti-Cheat (EAC) flag risks.
- **Active Game Detection:** Prevents swap operations while Rocket League is actively running.

---

## [1.0.0] - 2026-05-14

- Initial release of RL Forge.
- Basic Item Swapping system (UPK substitution).
- Support for Decals, Wheels, Cars, and Boosts.
- Modern dark mode interface (CustomTkinter).
- Automatic backup and restoration system.
