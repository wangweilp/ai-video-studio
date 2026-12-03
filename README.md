# AI Video Studio

A Windows-first, local-first workbench for producing short AI videos end to end: from a one-line idea to story, storyboard, visual style, keyframes, video prompts, shot generation, editing, delivery review, and publishing copy.

The 0.4.x line combines a FastAPI backend with a React + TypeScript frontend. Project state lives in a local SQLite workspace, generated media stays on disk, and paid cloud generation is quoted before it runs.

## Highlights

- **Full production pipeline**: story → storyboard → style sheets → keyframes → video prompts → shot generation → post-production → delivery review → publishing copy.
- **Pluggable video providers**: ComfyUI MiniMax H3, Hybrid C (H3 + Blender 2.5D), a standalone MiniMax H3 HTTP service, per-shot Blender rendering, ffmpeg still-motion, and Seedance 2.5 cloud.
- **Shot-level control**: per-shot prompts, reference images, durations, provider overrides, Blender scene/camera mapping, regeneration, and version history.
- **Budget-aware paid generation**: quotes, budget reservations, explicit approval, and order recovery for cloud jobs.
- **Execution journal**: resumable job events, draft output, provider fallback records, redacted diagnostics, and per-shot execution details.
- **Local speech tools**: faster-whisper transcription, edge-tts / Windows SAPI voiceover, and ACE-Step music/SFX through ComfyUI.
- **Delivery acceptance**: validates planned vs. measured shot durations, source media, review reports, and supports shot-level rework.
- **Local-first storage**: project files and a SQLite database under `workspace/`; secrets are kept out of the repository.

## Pipeline

| Stage | Output |
|---|---|
| Story | One-line premise, story text, shot list |
| Storyboard | Shot sizes, camera, movement, blocking, motion, transitions, color palette |
| Style & sheets | Style prompt, character/prop reference sheets |
| Keyframes | First and last frame prompts plus reference images per shot |
| Video prompts | Seven-part, second-by-second prompts per shot |
| Shot generation | Provider-specific video clips |
| Post-production | Concatenation, audio mix, final cut |
| Delivery review | Technical checks, audience-style review, rework decisions |
| Publishing copy | Titles, hooks, descriptions, hashtags, platform variants |

## Video providers

| Provider | Runtime | Notes |
|---|---|---|
| `hybrid_c` | Local | Routes push/pull/tilt shots to Blender 2.5D and the rest to H3 first/last frames |
| `comfyui_local` | Local | ComfyUI + MiniMax H3; auto-starts ComfyUI when enabled |
| `minimax_local` | Local | Standalone MiniMax H3 HTTP service |
| `blender` | Local | Renders a `.blend` scene and camera per shot; frame count follows shot duration |
| `still_motion` | Local | ffmpeg pan/zoom and cross-fade; no AI call, useful for timing checks |
| `seedance` | Cloud | Seedance 2.5, billed per second, quoted and approved before submission |

Provider capabilities (first/last-frame requirements, prompt usage, duration range, cost) are declared in `ai-video-studio/studio/tools/video_providers.py`.

## Tech stack

- **Backend**: Python 3.11, FastAPI, Uvicorn, SQLite, `uv`
- **Frontend**: React 19, TypeScript, Vite, Vitest, Playwright
- **Media**: ffmpeg via `imageio-ffmpeg`, faster-whisper, edge-tts / Windows SAPI
- **3D / local models**: Blender 5.3, ComfyUI, ACE-Step 1.5, MiniMax H3
- **Optional CLIs**: Claude Code, Codex CLI, Blender MCP

## Requirements

- Windows 10 or 11
- Python 3.11
- [uv](https://github.com/astral-sh/uv)
- Node.js 20+ and npm
- Disk space for local models and generated media
- Optional: Blender 5.3, ComfyUI, Claude Code, Codex CLI

ffmpeg is provided by the Python dependency `imageio-ffmpeg`; a system ffmpeg installation is not required.

## Quick start

```powershell
git clone https://github.com/wangweilp/ai-video-studio.git
cd ai-video-studio\ai-video-studio

uv venv --python 3.11
uv pip sync --python .\.venv\Scripts\python.exe requirements.lock

cd frontend
npm ci
npm run build
cd ..

.\launch.cmd
```

Open <http://127.0.0.1:8789>.

You can also use the Windows launchers from the repository root:

- `启动工作台.cmd` — production-style launcher, serves the built frontend on port 8789
- `开发模式.cmd` — development mode, backend on 8789 and Vite on <http://127.0.0.1:5173>

## Development

```powershell
# from the repository root
.\开发模式.cmd
```

The backend and frontend share the same local workspace. The launcher takes an exclusive lock on the workspace so only one server instance writes to it at a time.

Useful checks:

```powershell
# backend
.\.venv\Scripts\python.exe -m pytest backend\tests

# frontend
cd frontend
npm run typecheck
npm run lint
npm test
npm run e2e
npm run build
```

Install the Playwright browser once before running E2E tests:

```powershell
npx playwright install chromium
```

## Configuration and secrets

- Configure providers, models, ComfyUI, Blender, and workspace options from the **Settings** page.
- API keys entered in the UI are stored in Windows Credential Manager, with a fallback at `%APPDATA%\ai-video-studio\secrets.env`.
- A legacy `.env` file and process environment variables are still read for compatibility.
- `.env`, `local_settings.json`, `secrets.env`, and the local workspace are ignored by Git and must never be committed.

## Repository layout

```text
ai-video-studio/          Main application
  backend/                FastAPI app, launcher, API routes, tests
  frontend/               React + TypeScript + Vite UI
  static/                 Legacy single-page workbench
  studio/                 Pipeline, storage, billing, providers, media tools
  requirements.in         Top-level Python dependencies
  requirements.lock       Locked Python dependencies
ai-video-workflow/        Standalone workflow/SOP page
bland/                    Blender project, render tools, demo scenes
启动工作台.cmd             Windows production launcher
开发模式.cmd               Windows development launcher
```

The following are intentionally not tracked:

- Runtime and dependency directories: `.venv`, `.uv-cache`, `.uv-python`, `.runtime`, `node_modules`
- Secrets and machine-local settings: `.env`, `local_settings.json`, `secrets.env`
- Project data and generated media: `workspace/`, `bland/output/`, `bland/assets/_hybrid/`, frontend build output
- Third-party Blender skills and MCP repositories under `bland/vendor/`
- Backups, archives, and large reference media

## Data, privacy, and safety

- Project assets, the SQLite database, chat history, and generated clips stay in the local `workspace/` directory.
- Cloud providers receive prompts and reference images only when that provider is explicitly used.
- Seedance jobs are quoted, budget-checked, and require approval before submission.
- edge-tts sends narration text to Microsoft's online speech service; Windows SAPI is the local fallback.
- faster-whisper, Blender, ComfyUI, ACE-Step, and MiniMax run locally when configured on the local machine.
- No API keys or user project data are included in this repository.

## Status

Current version: **0.4.0**. See [CHANGELOG.md](ai-video-studio/CHANGELOG.md) for release notes and [README.md](ai-video-studio/README.md) for the Chinese application guide.

## Legacy workbench

`ai-video-studio/static/` contains the previous single-page workbench. The current application serves the React build and keeps the legacy endpoints for compatibility; new work should target `backend/` and `frontend/`.
