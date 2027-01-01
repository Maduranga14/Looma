# Looma

Looma is an AI-powered short-form video production application designed for creating and exporting vertical video content for **YouTube Shorts**, **Instagram Reels**, and **TikTok**.

---

## Project Objectives

- Provide a responsive desktop workspace for end-to-end short-form video production.
- Automate repetitive editing workflows (clipping, reframing, captioning, audio mixing, and rendering) through modular AI and media pipelines.
- Run locally on standard desktop hardware without mandatory containerization (Docker) or specific GPU vendors (such as NVIDIA).
- Maintain clean separation between the desktop UI, local orchestration backend, media processing engine, and persistent project state.

---

## Technology Stack

| Layer | Technology |
| --- | --- |
| **Desktop GUI** | Flutter + Dart |
| **State Management** | Riverpod |
| **Backend API** | Python + FastAPI |
| **Database** | SQLite |
| **ORM** | SQLAlchemy |
| **Database Migrations** | Alembic |
| **Video Processing** | FFmpeg |
| **Communication** | REST API + WebSockets |

---

## High-Level Architecture

Looma follows a local client-server architecture:

1. **Desktop Frontend (`desktop/`)**: A Flutter desktop application using Riverpod for reactive state management, project timelines, media previews, and job monitoring.
2. **Backend Service (`backend/`)**: A Python FastAPI server exposing REST endpoints for project/asset management and WebSocket channels for real-time job progress and logs.
3. **Persistence Layer**: SQLite managed via SQLAlchemy ORM and versioned with Alembic migrations.
4. **Media Processing**: FFmpeg-driven video and audio pipelines orchestrated by the backend, designed to operate on CPU by default with optional hardware acceleration when available.

See [docs/architecture.md](docs/architecture.md) for detailed architectural documentation.

---

## Development Status

- **Current Phase:** `Phase 0.1 — Initialize Repository`
  - Repository initialized on branch `main`.
  - Base directory structure, `.gitignore`, `README.md`, and `docs/architecture.md` created.
  - Application features and dependencies are not yet implemented.
