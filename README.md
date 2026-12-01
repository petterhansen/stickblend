# Stickblend Starter Kit

> **Für Agents:** Zuerst [`AGENTS.md`](AGENTS.md) lesen. Das Regelbuch hat Vorrang vor allen anderen Anleitungen.

<p align="center">
  <img src="docs/showcase.gif" alt="Stickblend 2.5D character customization and animation showcase" width="720" />
</p>

Create vertical **2.5D stickman story shorts** rendered in **Blender 5.2 EEVEE** (photorealistic CC0 3D worlds with flat 2.5D stickmen casting real shadows) and composited in **Remotion** (Gemini TTS voiceover, Whisper word timings, royalty-free music, CC0 SFX, captions, and SVG overlays).

### Character Customization & Animation
Mix and match hats (`tophat`, `fedora`, `bowler`, `beret`, `crown`, `pickelhaube`, `cap`, `beanie`), hair (`parted`, `ponytail`, `bun`, `afro`, `curly`, `spiky`, `mohawk`), outfits (`cape`, `apron`, `suspenders`, `tie`, `scarf`, `skirt`, `medals`, `epaulettes`), facial details (`mustache`, `beard`, `goatee`, `freckles`, `scar`, `eyelashes`, `glasses`, `monocle`), **30 facial moods** (including `wink`, `grin`, `hype`, `ooh`, `cringe`, `dead`, `love`, `starstruck`, `cheeky`, `wtf`, `rage`, `cool` + dynamic eye `look`), and procedural poses (`facepalm`, `present`, `clap`, `hips`, `wave`, `bow`, `whisper`, `crossed`, `kick`, `cheer`, `kneel`, `nervous`, `lean_back`, plus walk/run cycles and automatic blinking).

Re-render the showcase yourself with:
```powershell
blender -b --factory-startup -P stickblend/demo_showcase.py
```

### Physics FX (`stickblend/fx.py`)

<p align="center">
  <img src="docs/fx_fire_block.gif" alt="Mantaflow fire and smoke colliding with an obstacle block" width="280" />
  <img src="docs/fx_fire_glassbox.gif" alt="Mantaflow fire and accumulating smoke inside a glass box" width="280" />
</p>
<p align="center">
  <img src="docs/fx_liquids.gif" alt="Mantaflow liquid glass box fill: Water, Slime, and Crusted Lava with reacting Stickman" width="660" />
</p>

- **Mantaflow Fire & Smoke (`fx.fire_sim`):** Real 3D gas/fire fluid simulation with collision obstacles (logs, ceilings, rooms), variable smoke (`flame_smoke`, `smoke_density`, `dissolve_speed=0` for enclosed smoke accumulation), and automatic OpenVDB fingerprint caching.
- **Mantaflow Liquids (`fx.liquid`):** Closed-tank or wave simulations with crystal-clear Fresnel `water`, translucent `slime`, procedural crusted `lava`, `mud`, and `molasses`.
- **Stateless Particle FX:** Analytical fast-path & vectorized curl turbulence for `fx.rain`, `fx.snow`, `fx.leaves`, `fx.confetti` (per-particle color palettes), `fx.poof`, `fx.dust`, and procedural `fx.fire`.

### Video Motion Capture (`stickblend/mocap.py`)

<p align="center">
  <img src="docs/mocap_dance.gif" alt="Video-to-Stickman motion capture side-by-side comparison" width="480" />
</p>

- **Video-to-Stickman Mocap (`stickblend/mocap.py` + `tools/track_pose.py`):** Track any dance or gesture video with YOLO11-Pose (`python stickblend/tools/track_pose.py video.mp4 pose.json`) and retarget directly onto any Stickman with 2-bone arm/leg IK, L/R unswap, despiking, continuous quaternion smoothing, and torso collision avoidance.

## Prerequisites
- **Blender 5.2** (default Windows path: `C:\Program Files\Blender Foundation\Blender 5.2\blender.exe`)
- **Python 3.10+** (`pip install faster-whisper pillow numpy scipy`)
- **Node.js 18+** & **FFmpeg** on `PATH`
- **Gemini API Key** (free or paid) for TTS voiceover

## Quick Setup (~5 minutes)

1. Copy `.env.example` to `.env` and add your `GEMINI_API_KEY`.
2. Run the automated setup script (installs Remotion packages, downloads the reusable royalty-free music + CC0 SFX library, and downloads a starter pack of CC0 Poly Haven PBR textures, models, and pure-sky HDRIs):
   ```powershell
   .\setup.ps1
   ```
   *(Optional: download Quaternius "Ultimate Stylized Nature - May 2022" and extract `AllModels.blend` into `assets3d/quaternius_usn/Ultimate Stylized Nature - May 2022/` for fast instanced nature trees.)*

## Create Your First Short

```powershell
# 1. Scaffold a new short project
.\stickblend-shorts\new_short.ps1 -Slug my-short

# 2. Edit my-short\STORY.md and my-short\script.json, then generate voice + word timings
python my-short\scripts\voice_gemini.py

# 3. Edit my-short\blender\shots.py and preview fast stills
.\my-short\blender\stills_all.ps1

# 4. Render all scenes in parallel (~8-10 min) and sync into remotion\public\shorts\my-short\
.\my-short\blender\render_all.ps1 -Slug my-short -Spp 6 -Pct 75 -Jobs 2

# 5. Register your composition in remotion\src\Root.tsx and export final MP4
cd remotion
npx remotion render src/index.ts MyShort out/my-short/final.mp4 --codec h264 --crf 16
```

## One-Take Shorts & Examples
For a single continuous camera flight (no cuts) use `.\stickblend-shorts\new_short.ps1 -Slug my-short -Template onetake`.
Two complete, reproducible reference shorts live in [`examples/`](examples/README.md) (`aufzug`, `wolkenkratzer`) – scene code,
camera paths, HUD counters, captions, SFX and voice timeline included. Rules for retention and safe zones: [`SHORTS-REGELN.md`](SHORTS-REGELN.md).

## AI Agent Support
This repository includes `.agents/skills/stickblend-shorts/SKILL.md` and `stickblend-shorts/SKILL.md`, so AI coding agents can automatically discover and run the full pipeline.

## Asset Licenses
- **3D Models, PBR Textures & HDRIs:** Poly Haven (CC0 1.0 Public Domain)
- **SFX Packs:** Kenney & OpenGameArt (CC0 1.0 Public Domain)
- **Music Tracks:** Kevin MacLeod / Incompetech (CC BY 4.0 — attribution included in `assets_audio/CREDITS.txt`)
