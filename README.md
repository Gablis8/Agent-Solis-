<div align="center">

# Agent Solis

**A review-first, autonomous coding workspace for Windows.**

Agent Solis turns a high-level software goal into an ordered sequence of executable prompts for the [OpenCode](https://opencode.ai) coding agent, runs them inside an embedded terminal, and closes the loop with Git checkpoints and persistent project memory.

![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11-0078D6?logo=windows&logoColor=white)
![Python](https://img.shields.io/badge/python-3.13-3776AB?logo=python&logoColor=white)
![UI](https://img.shields.io/badge/UI-PySide6%20%2B%20Qt%20WebEngine-41CD52?logo=qt&logoColor=white)
![Model](https://img.shields.io/badge/model-gemini--3.5--flash--lite-4285F4?logo=google&logoColor=white)
![License](https://img.shields.io/badge/license-Apache--2.0-blue)
![Status](https://img.shields.io/badge/status-active%20development-orange)

</div>

---

## Table of contents

- [1. What is Agent Solis?](#1-what-is-agent-solis)
- [2. The problem it solves](#2-the-problem-it-solves)
- [3. Features](#3-features)
  - [3.1 AI-assisted project planning](#31-ai-assisted-project-planning)
  - [3.2 Autonomous coding loop](#32-autonomous-coding-loop)
  - [3.3 Git integration and rollback](#33-git-integration-and-rollback)
  - [3.4 EVIL Mode](#34-evil-mode)
  - [3.5 Image / UI perception evaluation](#35-image--ui-perception-evaluation)
  - [3.6 Project memory](#36-project-memory)
- [4. Screenshots](#4-screenshots)
- [5. System requirements](#5-system-requirements)
- [6. Installation and running](#6-installation-and-running)
- [7. API key configuration](#7-api-key-configuration)
- [8. Usage guide](#8-usage-guide)
- [9. Architecture](#9-architecture)
- [10. Repository layout](#10-repository-layout)
- [11. Development and offline tests](#11-development-and-offline-tests)
- [12. Contributing](#12-contributing)
- [13. License](#13-license)

---

## 1. What is Agent Solis?

Agent Solis is a native Windows desktop application that orchestrates an AI coding agent instead of trying to be one.

The window is split into three working areas:

| Panel | Purpose |
| --- | --- |
| **Left** | A real embedded Windows console (ConPTY via `pywinpty`) where the OpenCode coding agent runs. |
| **Center** | A chat with Agent Solis, backed by Google Gemini. It plans the work and writes the next coding prompt. |
| **Right** | **Version Review** — approve the result (creates a Git checkpoint) or reject it (rolls back and generates a fix prompt). |

Around those panels sit a persistent project memory, an autonomous idea-to-product pipeline (**EVIL Mode**), and a separate **image / UI perception** analysis window.

The UI is built with PySide6 + Qt WebEngine (HTML/CSS/JavaScript in `frontend/`), while all orchestration lives in Python under `backend/` and `desktop/`.

> The application interface is currently in Turkish. This README documents it in English and keeps the original button labels so they can be matched on screen.

---

## 2. The problem it solves

A chat model can write code, but it cannot *run the project loop*. In practice you still have to:

- break the goal into steps yourself,
- copy each prompt into a coding agent and paste the result back,
- remember what was decided three steps ago,
- and manually undo the agent's work when a step goes wrong.

Agent Solis owns that loop. It splits the goal into a plan, produces **one** executable prompt at a time, types it into the OpenCode terminal, waits for a completion marker, captures the output, checkpoints the result with Git, and feeds the outcome into the next step. Every project keeps its own memory in a local SQLite database, so the context survives restarts and project switches.

---

## 3. Features

### 3.1 AI-assisted project planning

- The first goal you send is converted into a **1–12 part production plan** with a single Gemini call (`backend/task_planner.py`, `MIN_PARTS = 1`, `MAX_PARTS = 12`).
- The plan is stored in the project's SQLite memory (`plans` table) and injected into every request as a `[0] ÜRETİM PLANI` block.
- The model is instructed to output **only the next part**, headed `PARÇA i/N — <title>`, instead of dumping the whole plan at once.
- If the planning call fails, is rate-limited, or returns invalid JSON, a local **3-part fallback plan** is used so the workflow never stalls.
- Planning requires persistent memory, which is enabled by default.

### 3.2 Autonomous coding loop

The core loop is implemented by `backend/chat_service.py`, `backend/prompt_detector.py`, `backend/bridge_listener.py` and `desktop/bridge.py`:

1. Gemini returns one prompt wrapped in `[AGENT_SOLIS_PROMPT] ... [/AGENT_SOLIS_PROMPT]`.
2. `prompt_detector` extracts that block, and the app retries generation once or twice if the model answers without the required tags. An output contract asks the agent to finish with the `AGENT_TASK_DONE` marker.
3. The prompt is written into the embedded OpenCode console via ConPTY — multi-line prompts are sent as one bracketed paste followed by `Enter`.
4. Terminal output is collected until `AGENT_TASK_DONE` appears, with a **900-second watchdog** if the marker never arrives.
5. On success the plan advances, and the next step is requested automatically.
6. The loop stops at `TASK_COMPLETE`, when the step budget is exhausted (`25` steps, or plan parts + 2 when a plan exists), or when the user intervenes.

Other loop behaviour that exists in the code:

- Echo-sleeve protection so the agent's own echoed prompt is not mistaken for a result.
- Requests can be cancelled from the UI; the app does not hang on close.
- Transient Gemini errors (HTTP 5xx, empty responses) are retried with backoff.
- The Review panel exposes **TAM OTONOM** / **YARI OTONOM**; the selection is persisted in the config and restored at startup.

### 3.3 Git integration and rollback

`backend/review_service.py` works with a real Git repository, not a snapshot folder:

- **On first use** it verifies the project folder is a Git repository. If not, it runs `git init`, writes a conservative `.gitignore` (Python/Node/IDE/secrets) if none exists, and creates a baseline commit.
- **BEĞENDİM (approve)** → `git add -A` + a commit named `Agent Solis: accept reviewed changes`, stored as the approved checkpoint. A clean worktree is handled without creating an empty commit.
- **BEĞENMEDİM (reject)** → the worktree is restored to the approved checkpoint (`git checkout <hash> -- .` plus `git clean -fd`), then your feedback is turned into a structured fix prompt for OpenCode.
- Git is called as a subprocess without a shell, with a 60-second timeout; long tokens in error output are redacted before logging.

### 3.4 EVIL Mode

EVIL Mode is a separate autonomous pipeline that uses **Groq (`openai/gpt-oss-120b`)** instead of Gemini, and produces complete product ideas and their starting prompts in the background (`backend/evil/`).

It runs five stages, each a separate model call whose output is written to disk:

| Stage | Output file | Content |
| --- | --- | --- |
| S1 — Discovery | `10-kesif.md` | 3–5 real user problems with sources |
| S2 — Idea | `20-fikir.md` | One idea developed through 12 entrepreneurial questions |
| S3 — Validation | `30-pazar-analizi.md` | Competitor analysis and differentiation, backed by web research |
| S4 — Design | `40-urun-tanimi.md` | Full product definition (16 sections) |
| S5 — Prompt | `50-agentspace-prompt.md` | The starting prompt handed to Agent Solis |

Additional behaviour in the code:

- **Research without API keys**: Reddit's public JSON, DuckDuckGo HTML/Lite and Bing are queried; every finding is stored in `kaynaklar/sources.json` and unverified claims are explicitly labelled as assumptions.
- **De-duplication**: ideas with a Jaccard similarity of `>= 0.7` are rejected; between `0.2` and `0.7` a Groq "judge" decides.
- **Limits**: configurable daily project limit (1–20, default `3`), two retries per stage before the run is marked failed, and per-stage token budgets.
- **Crash-safe state**: `state.json` is written atomically and the pipeline resumes from the last completed stage on restart.
- **Hand-off**: a finished idea can be opened as the active project folder; `opencode` is launched automatically (TUI readiness is detected from terminal output) or you can start it yourself.
- **Project root**: defaults to `%USERPROFILE%\Documents\AgentSpace-Evil` and is configurable.

### 3.5 Image / UI perception evaluation

The **ANALİZ ET** button opens a separate window (`desktop/analyze_window.py`, `frontend/analyze.html`) with its own embedded terminal:

1. A dedicated agent prompt asks OpenCode to read the project's HTML/CSS/JS and describe the visual design factually (palette with hex values, typography, layout, components, overall aesthetic).
2. The captured description is scored by Gemini in **seven categories, 0–10**:

| Category | What it measures |
| --- | --- |
| Güven | Trust and credibility |
| Ulaşılmazlık | Premium / aspirational distance |
| Erişilebilirlik | Readability, contrast, intuitive navigation |
| Kalite Algısı | Perceived quality and polish |
| Modernlik | Contemporary design language |
| Profesyonellik | Corporate, serious, reliable feel |
| Tutarlılık | Consistency of color, type, spacing, components |

- Scores are clamped to `0–10`, half-point values are preserved, and the average is computed.
- If the JSON cannot be parsed, the raw model text is still shown; the scorer never raises.
- The API key is never logged or returned to the frontend.

### 3.6 Project memory

`backend/memory_store.py` implements a per-project memory in SQLite (standard library only):

- **Project identity** is the normalized absolute project path, so each folder has its own memory.
- **Pinned intent**: the project's purpose and the user's first requests are stored verbatim (`kind='intent'`, `pinned=1`) and are never pruned.
- **Distillation**: after a step, a single Gemini call extracts a project brief, durable facts, decisions and next steps, which are injected into later prompts as a compact context pack.
- **Search**: FTS5 / BM25 by default; optional semantic search with `gemini-embedding-001` embeddings (off by default to save quota) and hybrid ranking when enabled.
- **Management**: the **HAFIZA** panel shows statistics, lets you search, forget single memories, add global user preferences, export/import a project, run maintenance and delete everything.
- **Local chat commands** (never sent to Gemini): `hatırla: ...`, `unut: ...`, `tercih: ...`, and `hafızayı temizle` / `clear memory`.

Memory data lives in `%LOCALAPPDATA%\AgentSpace\memory.db`; when memory is disabled the app falls back to an in-memory, session-only chat.

### 3.7 Supporting behaviour

- A single Gemini API key is validated before being saved, and legacy multi-key/Groq configurations are migrated automatically.
- The Gemini client contains a cooldown-aware key selector (60 → 600 s backoff on quota errors, 12 h for invalid keys) and masks keys in logs.
- Long-running calls run on a thread pool; the Qt bridge schedules UI updates on the main thread.

---

## 4. Screenshots

**Main workspace** — embedded OpenCode terminal, Agent Solis chat, and the Version Review panel.

![Agent Solis main workspace](assets/screenshot-main-workspace.png)

**Project memory** — the "Hatırladıklarım" panel with statistics, semantic-search toggle, global preferences and memory actions.

![Project memory panel](assets/screenshot-memory.png)

**EVIL Mode** — autonomous idea pipeline, in-progress projects, live log and Groq settings.

![EVIL Mode panel](assets/screenshot-evil-mode.png)

**Image evaluation** — the separate analysis window: agent description on the left, seven-category UI scoring on the right.

![Image evaluation window](assets/screenshot-image-analysis.png)

---

## 5. System requirements

| Requirement | Details |
| --- | --- |
| **OS** | Windows 10 or Windows 11, 64-bit. The terminal layer uses ConPTY and does not run on Linux/macOS. |
| **Python** | Python 3.13 (verified with 3.13.13). Other versions are not tested. |
| **Git** | Git for Windows installed and available on `PATH` (required by the Version Review feature). |
| **Coding agent** | [OpenCode](https://opencode.ai) installed and on `PATH`, configured with a model of your choice. Agent Solis sends prompts to it; it does not ship an agent. |
| **API keys** | A Google Gemini API key. A Groq API key is required only for EVIL Mode. |
| **Network** | Required for Gemini, Groq, and EVIL Mode's web research. |
| **Disk** | A few hundred MB for the Python environment; project memory and logs grow with use. |

---

## 6. Installation and running

```powershell
# 1. Clone the repository
git clone https://github.com/Gablis8/Agent-Solis-.git
cd "Agent Solis"

# 2. Create and activate a virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 3. Install dependencies
python -m pip install --upgrade pip
pip install -r requirements.txt

# 4. Run the desktop app
python main.py
```

`requirements.txt` contains exactly three runtime dependencies:

```text
PySide6>=6.8
google-genai>=1.0
pywinpty>=3.0.5
```

`PySide6` provides the Qt widgets and the embedded Chromium view; `pywinpty` provides the ConPTY terminal; `google-genai` is the Gemini SDK.

No packaging script is included — run the app from source. `paths.py` already resolves resources correctly when bundled with PyInstaller (`sys._MEIPASS`), so packaging can be added later without code changes.

---

## 7. API key configuration

### First run

On first launch the setup screen asks for a **Google Gemini API key**. The key is validated with a real request before it is saved; invalid keys are rejected with the API's error message.

### Later changes

Use the **API GİR** button in the top bar:

- **Google Gemini** — one key, model fixed to `gemini-3.5-flash-lite`.
- **Groq (Evil Mode)** — one key, model `openai/gpt-oss-120b`; verified with a connection test (HTTP 401 rejects the key, network/WAF errors save it with a warning).

### Where keys are stored

Settings are kept **on your machine only**, in:

```text
%LOCALAPPDATA%\AgentSpace\config.json
```

The file is written in plain text and is **not** part of this repository (`config.json` and `.env` are listed in `.gitignore`). Never commit it, and do not paste its contents into issues or screenshots. If a key is exposed, revoke it in Google AI Studio / the Groq console and enter a new one.

The same folder also contains `memory.db` (project memory) and the application log (`Agent Solis.log`).

---

## 8. Usage guide

1. **Launch the app** with `python main.py`.
2. **Add your Gemini key** on the setup screen and press **Save & Continue**.
3. **Select a project folder.** This is the folder the agent will work in; it must be a directory you own. The app initializes Git on the first checkpoint if needed.
4. **Start the coding agent.** In the left panel (titled `opencode`), run `opencode` in the embedded console. You can paste long text with the **Yapıştır** button.
5. **Describe the goal** in the center chat, for example *"Build a small invoice tracker with a dashboard"*.
   Agent Solis creates a production plan and writes the first prompt into the terminal automatically.
6. **Wait for the step to finish.** The agent must end its last message with `AGENT_TASK_DONE`; the output contract asks it to do this. If the marker never appears, the 900-second watchdog returns the partial output instead of hanging.
7. **Review the result** in the right panel:
   - **BEĞENDİM** — creates a Git checkpoint and continues with the next part.
   - **BEĞENMEDİM** — restores the last checkpoint, then turns your written feedback into a fix prompt.
8. **Let it run (TAM OTONOM / YARI OTONOM).** After each successful step the loop requests the next one, up to the step cap. The **OTONOM İZLEME** log shows progress and any retries.
9. **Inspect memory** with **HAFIZA**: search past decisions, add a preference such as *"write code comments in English"*, export the project memory, or run maintenance.
10. **Evaluate the UI** with **ANALİZ ET**: in the analysis window, open `opencode` in its own terminal once, then press **ANALİZ ET** to get the seven-category score.
11. **Try EVIL Mode** with the **EVİL** button (requires a Groq key): start the loop, watch the log, open generated projects with **KLASÖRÜ AÇ**, or resume a half-finished one with **GELİŞTİRMEYE DEVAM ET**.

### Chat commands for memory

| Command | Effect |
| --- | --- |
| `hatırla: <text>` / `remember: <text>` | Store a note in the current project's memory |
| `unut: <text>` / `forget: <text>` | Delete matching memories (project scope) |
| `tercih: <text>` / `preference: <text>` | Add a global user preference |
| `hafızayı temizle` / `clear memory` | Clear the current project's memories |

These commands are handled locally and do not consume Gemini quota.

---

## 9. Architecture

```text
┌──────────────────────────── UI (Qt WebEngine) ────────────────────────────┐
│  OpenCode terminal (ConPTY)  │  Chat panel  │  Version Review  │  modals  │
└───────────────┬──────────────────────┬───────────────┬────────────────────┘
                │ terminal I/O         │ QWebChannel   │ review actions
                ▼                      ▼               ▼
        TerminalManager          desktop/bridge.py ──────────────┐
                ▲                      │                         │
                │ write prompt         │ chat / plan / memory    │ git checkpoint
                │                      ▼                         ▼
        bridge_listener  ◄──── chat_service ──► task_planner   review_service
                │                      │                         │
                │ result marker        ▼                         ▼
                └──────────────► Gemini client ◄──── config_manager (config.json)
                                       │
                                       ├── memory_store (SQLite + FTS5)
                                       └── memory_embedder (optional embeddings)

EVIL Mode:  evil_stages (S1–S5) → evil_research → evil_state → evil_engine
Image UI:   analyze_window → imaj_kopru (terminal 2) → imaj_scorer (Gemini)
```

Design notes that are visible in the code:

- `orchestrator.py` in the repository root is a **standalone reference implementation** of the flow manager (state, pause/resume, hand-off, termination). It is not imported by the running application; the active logic is in `backend/` and `desktop/`.
- `backend/agent_prompt_service.py` is likewise a standalone prompt-service module and is not imported by the desktop app.
- The settings modal reads saved keys back through the local QWebChannel bridge so it can prefill the password fields; the bridge is registered only on the locally loaded `frontend/` page, and keys are never written to logs or project files.
- All heavy work (agent capture, git, memory, model calls) runs off the UI thread.

---

## 10. Repository layout

```text
Agent Solis/
├── main.py                     # application entry point (QApplication + MainWindow)
├── paths.py                    # resource resolution for source and PyInstaller builds
├── orchestrator.py             # standalone reference flow manager (not imported at runtime)
├── requirements.txt
├── assets/                     # README screenshots
├── backend/
│   ├── config_manager.py        # settings, data dir, legacy migration, memory toggles
│   ├── service.py               # facade: API key, project folder, review actions
│   ├── gemini_client.py         # Gemini calls, retries, cancellation, redaction
│   ├── gemini_key_pool.py       # round-robin key selection with cooldown
│   ├── chat_service.py          # chat session, context window, plan injection, distillation
│   ├── task_planner.py          # goal → 1–12 part production plan
│   ├── prompt_detector.py       # tagged prompt extraction, output contract, repair
│   ├── bridge_listener.py       # writes prompts to the PTY and captures results
│   ├── review_service.py        # Git checkpoints, rollback, fix-prompt generation
│   ├── memory_store.py          # project memory (SQLite, FTS5, optional vectors)
│   ├── memory_embedder.py       # Gemini embedding backfill
│   ├── terminal_manager.py      # ConPTY terminals (id 1 = main, id 2 = analysis)
│   ├── agent_prompt_service.py  # standalone prompt service (not wired into the app)
│   ├── evil/                    # EVIL Mode: config, client, research, stages, state, engine
│   └── imaj/                    # image evaluation: prompt, scorer, terminal bridge
├── desktop/
│   ├── window.py                # main window + QWebChannel
│   ├── bridge.py                # Qt ↔ JS bridge, worker pool, loop orchestration
│   └── analyze_window.py        # separate image-analysis window
├── frontend/
│   ├── index.html               # main UI
│   ├── analyze.html             # analysis window UI
│   ├── css/                     # style.css, analyze.css
│   ├── js/                      # app.js, analyze.js
│   └── vendor/                  # xterm.js + fit addon
└── plan/                        # design and implementation notes (Turkish)
```

---

## 11. Development and offline tests

Most backend modules ship with a self-test that runs without network access and without touching your real configuration. Run them with `-m`:

```powershell
python -m backend.config_manager
python -m backend.service
python -m backend.task_planner
python -m backend.prompt_detector
python -m backend.memory_store
python -m backend.memory_embedder
python -m backend.imaj.imaj_prompt
python -m backend.imaj.imaj_scorer
python -m backend.imaj.imaj_kopru
python -m backend.evil.evil_config
python -m backend.evil.evil_state
python -m backend.evil.evil_stages
python -m backend.evil.evil_engine
```

`backend.chat_service`, `backend.gemini_client`, `backend.gemini_key_pool`, `desktop.bridge` and `desktop.analyze_window` also contain self-tests; the Qt ones require a working PySide6 installation.

Conventions used across the codebase:

- Robustness first: model output is treated as untrusted, parsed defensively, and fallbacks are always defined.
- No secret ever reaches the frontend, logs, or a fix prompt.
- Long operations are cancellable.
- Comments and UI strings are Turkish; identifiers are English.

---

## 12. Contributing

Contributions are welcome.

1. Fork the repository and create a branch: `git checkout -b feature/short-name`.
2. Keep changes consistent with the existing layout (`backend/` = logic, `desktop/` = Qt, `frontend/` = UI).
3. Do not commit secrets, `config.json`, `memory.db`, logs, or generated project folders.
4. Run the relevant offline self-tests before opening a pull request.
5. Describe what changed, why it changed, and how you verified it.

Because this is a Windows-specific application, changes to `backend/terminal_manager.py` and `backend/bridge_listener.py` should be tested against a real OpenCode session on Windows.

For bugs and feature requests, open an issue with the application log from `%LOCALAPPDATA%\AgentSpace\Agent Solis.log` — after checking it contains no API keys or private project data.

---

## 13. License

Agent Solis is released under the **Apache License 2.0**.

Copyright 2026 **Gabli**.

- Full license text: [LICENSE](LICENSE)
- Attribution notices: [NOTICE](NOTICE)
- Name and logo policy: [TRADEMARK.md](TRADEMARK.md)

You are free to use, modify, and redistribute this project, including for
commercial purposes. If you distribute a modified version, the license
requires you to keep the `LICENSE` and `NOTICE` files, retain the copyright
and attribution notices, and mark the files you changed.

The **Agent Solis** name and logo are reserved. Forks must use a different
name and may not present the original project as their own work. If your
distribution refers to the original project, credit it as
**"Agent Solis by Gabli"** and link back to this repository.

---

### Attribution

If you build on Agent Solis, please keep the following notice in your
README or About screen:

> Based on Agent Solis by Gabli.

This attribution is required by the `NOTICE` file when you redistribute the
project, and is a condition of the trademark policy when you refer to the
original by name.

---

<div align="center">

Built for Windows, Qt WebEngine, Google Gemini and OpenCode.

</div>
