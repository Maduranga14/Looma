# Looma Architecture

This document describes the planned system architecture for **Looma**, an AI-powered short-form video production desktop application targeting YouTube Shorts, Instagram Reels, and TikTok.

---

## 1. System Overview

Looma is structured as a decoupled local desktop application:

```text
+-----------------------------------+
|      Flutter Desktop Frontend     |
|        (Dart + Riverpod)          |
+-----------------+-----------------+
                  |
      REST API    |    WebSockets
   (Commands /    |  (Real-time Progress
    Queries)      |   & Event Stream)
                  v
+-----------------+-----------------+
|       Python FastAPI Backend      |
|  - API Routers & WS Manager       |
|  - Job Orchestration              |
|  - SQLAlchemy + Alembic -> SQLite |
+-----------------+-----------------+
                  |
                  v
+-----------------------------------+
|      Media & AI Processing        |
|  - FFmpeg (Video/Audio Engine)    |
|  - Future AI Modules              |
+-----------------------------------+
```

The system runs locally without requiring Docker or specialized GPU hardware.

---

## 2. Flutter Desktop Frontend

- **Location:** `desktop/`
- **Framework:** Flutter + Dart
- **State Management:** Riverpod

### Responsibilities
- Render the desktop user interface (project library, media importer, timeline/preview controls, export settings, and render queue).
- Manage client-side application state, optimistic UI updates, and asynchronous data fetching via Riverpod providers.
- Communicate with the local FastAPI backend over HTTP (REST) for state mutations/queries and WebSockets for live updates.
- Display real-time progress bars, status transitions, and error notifications for background rendering and AI tasks.

---

## 3. Python FastAPI Backend

- **Location:** `backend/`
- **Framework:** FastAPI (Python)

### Responsibilities
- Serve as the local orchestration engine for projects, media assets, timelines, and render jobs.
- Bind exclusively to loopback interfaces (`127.0.0.1` / `::1`) and enforce request validation using Pydantic schemas.
- Enforce authenticated communication (e.g., per-session local bearer token) for REST and WebSocket endpoints rather than relying on localhost binding alone.
- Coordinate managed worker processes outside the FastAPI/ASGI event loop for long-running FFmpeg and AI operations, with explicit support for cancellation and crash/restart recovery.
- Manage local filesystem paths for source media, intermediate artifacts, and final exports.

---

## 4. REST API Communication

- **Protocol:** HTTP/1.1 over localhost
- **Format:** JSON

### Responsibilities
- **Project & Workspace CRUD:** Creating, listing, updating, and deleting video projects and timelines.
- **Asset Management:** Registering imported video, audio, and image files and querying extracted metadata (duration, resolution, FPS, codecs).
- **Job Submission & Control:** Triggering render/export jobs or AI processing tasks, requesting job cancellation, and querying job history or results.
- **Health & Capabilities:** Reporting backend readiness, FFmpeg availability, and supported local processing capabilities.
- **Security & Validation:** Binding only to loopback, validating all inputs strictly, and requiring authenticated requests (localhost alone is not treated as sufficient security).

---

## 5. WebSocket Communication

- **Protocol:** WebSockets (`ws://localhost:<port>/...`)

### Responsibilities
- Push real-time job lifecycle events (queued, started, progress percentage, completed, failed) to the Flutter desktop client.
- Stream structured progress updates from FFmpeg and future AI pipelines without polling.
- Broadcast workspace/project state invalidation signals when background tasks produce new assets or outputs.

---

## 6. SQLite Persistence

- **Database:** SQLite
- **ORM:** SQLAlchemy
- **Migrations:** Alembic

### Responsibilities
- Persist structured application data locally in a single-file SQLite database:
  - Projects and export presets (9:16 vertical formats, target platforms).
  - Imported media assets and probed technical metadata.
  - Timeline/clip configurations, captions, and edit parameters.
  - Background job records, statuses, and output file references.
- Use SQLAlchemy models for type-safe database access and Alembic for reproducible schema migrations across releases.

---

## 7. Video Processing Responsibilities

- **Engine:** FFmpeg (invoked via subprocesses managed by the backend)

### Responsibilities
- **Media Probing:** Extract stream metadata (resolution, aspect ratio, frame rate, audio channels, duration) using `ffprobe`.
- **Vertical Reframing & Scaling:** Convert landscape or arbitrary-aspect-ratio footage into 9:16 short-form formats (e.g., 1080x1920).
- **Trimming & Concatenation:** Cut segments, stitch clips, and apply transitions.
- **Audio Processing:** Normalize loudness, mix background music with voiceover/dialogue, and extract audio tracks for transcription.
- **Caption Burn-in & Overlays:** Render styled subtitles/captions and graphic overlays into final exports.
- **Managed Worker Execution:** Execute FFmpeg subprocesses inside managed worker processes outside the API event loop, supporting graceful cancellation and recovery of interrupted jobs.
- **Hardware Agnosticism:** Default to reliable CPU-based encoding/decoding; any hardware acceleration (e.g., VAAPI, VideoToolbox, QSV, NVENC) must be strictly optional and never assumed.

---

## 8. Future AI Processing Modules

AI capabilities will be added as modular, swappable backend services behind clear internal interfaces:

- **Speech-to-Text / Transcription:** Generate word-level timestamps from extracted audio for automated subtitles and caption styling.
- **Highlight & Scene Detection:** Identify engaging segments, speaker changes, or scene boundaries in long-form source videos.
- **Smart Reframing / Subject Tracking:** Track active speakers or focal subjects to keep them centered in 9:16 vertical crops.
- **Script, Title & Metadata Generation:** Assist with short-form hooks, descriptions, and platform-specific tags.
- **Audio Enhancement & TTS:** Noise reduction, voice isolation, and optional synthetic voiceover generation.

All future AI modules will integrate with the same job queue and WebSocket progress reporting pipeline used by FFmpeg tasks.

---

## 9. Persistent Job Management (Phase 0.4)

Looma persists background task state in SQLite (`jobs` table) via `JobService` (`backend/app/services/job_service.py`), decoupling durable job state from transient WebSocket delivery.

### Job Lifecycle & State Transitions
Supported states: `queued`, `running`, `completed`, `failed`, `cancelling`, `cancelled`.

Enforced transitions:
- `queued -> running`
- `queued -> cancelled` (immediate cancellation before execution starts)
- `running -> completed`
- `running -> failed`
- `running -> cancelling` (cancellation requested while in-flight)
- `cancelling -> cancelled` (worker cleanup finalized)
- `cancelling -> completed` (only if cancellation could not safely interrupt and genuine completion occurred)

Terminal states (`completed`, `failed`, `cancelled`) are immutable. Progress values are constrained to `0..100` and must be monotonically non-decreasing during normal execution.

### Interrupted-Job Recovery Policy
During FastAPI lifespan startup (never on module import), `JobService.recover_interrupted_jobs()` inspects the `jobs` table:
- Any job left in `running` or `cancelling` from a prior process session is marked `failed` with `error_code="INTERRUPTED_BY_SHUTDOWN"` and diagnostic `error_message` preserving its prior state.
- `queued` jobs remain `queued`.
- Interrupted jobs are not automatically restarted; recovery is idempotent.

### WebSocket Event Structure
Job state is persisted to SQLite **before** broadcasting an event via `ConnectionManager`. WebSocket events are best-effort notifications rather than durable delivery guarantees, and strict cross-request event ordering is not guaranteed under concurrent API requests. Clients should always query REST (`GET /api/v1/jobs/{job_id}`) as the authoritative source of truth, and disconnected WebSocket clients never block or fail persistence.

Event payload (`JobEvent`):
```json
{
  "type": "job.progress",
  "job_id": "UUID",
  "project_id": "UUID",
  "status": "running",
  "stage": "transcription",
  "progress": 45,
  "timestamp": "ISO-8601"
}
```
Supported event types: `job.created`, `job.started`, `job.progress`, `job.cancellation_requested`, `job.completed`, `job.failed`, `job.cancelled`. Sensitive `input_data` and API tokens are never included in WebSocket events.

### Worker Execution Boundary & Managed Execution Engine (Phase 0.5)
`JobService` and the API layer have zero direct dependencies on FFmpeg, Whisper, OpenCV, or AI providers.

Phase 0.5 introduces the in-process managed execution engine (`backend/app/execution/`):
- `JobExecutionManager`: Owns the asyncio dispatch loop, bounded concurrency (`LOOMA_JOB_MAX_CONCURRENCY`, default `1`), dedicated `ThreadPoolExecutor` for synchronous/blocking workers, and graceful shutdown (`LOOMA_JOB_SHUTDOWN_TIMEOUT_SECONDS`).
- `WorkerRegistry`: Maps `job_type` strings to `AsyncJobWorker` or `SyncJobWorker` implementations and rejects duplicate registrations unless `overwrite=True`.
- `JobDispatcher`: Polls (`LOOMA_JOB_POLL_INTERVAL_SECONDS`) and wakes on `notify_new_job()` to atomically claim `queued` jobs via `JobService.start_job()`. Unsupported job types are claimed and marked `failed` (`UNSUPPORTED_JOB_TYPE`) rather than remaining queued indefinitely.
- `JobExecutionContext` & `JobCancellationToken`: Expose job metadata, cooperative cancellation checks, and safe progress/stage reporting without exposing SQLAlchemy sessions to workers.

**Ownership, Cancellation & Future Subprocess Limitations:**
- **Single-process execution ownership:** Active job tracking and concurrency limits apply within a single backend process. Multi-process worker coordination and an IPC/queue bridge are not yet implemented.
- **Cooperative thread cancellation & shutdown timeouts:** Arbitrary synchronous Python threads cannot be forcibly terminated when `shutdown_timeout_seconds` expires. `JobExecutionManager` tracks draining synchronous worker threads separately from cancelled asyncio wrapper tasks, prevents unsafe restarts while threads are still draining, and leaves unfinished jobs in `cancelling`/`running` states for `JobService.recover_interrupted_jobs()` on next startup. Non-cooperative synchronous threads can delay interpreter exit.
- **Future managed subprocesses:** Actual FFmpeg and AI workloads in future phases will run in managed subprocesses so they can be cleanly signalled and terminated on cancellation or shutdown timeouts.

---

## 10. Media Infrastructure Foundation (Phase 0.6)

Looma manages local media imports, technical probing, and thumbnail generation under `backend/app/media/`.

### Media Storage Layout
Managed files live under `LOOMA_MEDIA_STORAGE_DIR` (defaulting to `backend/data/media`), separate from SQLite database files and final exports:
- `originals/<project_id>/<uuid><ext>`: Imported media files stored under generated UUID filenames.
- `thumbnails/<project_id>/<asset_id>_<rand>.jpg`: Generated JPEG thumbnails.
- `tmp/`: Staging directory for atomic `os.replace()` placement and cleanup on failure.
- `quarantine/`: Staging directory for safe quarantine-then-commit-then-purge asset deletion.

### Media Lifecycle, Recovery & Orphan Reconciliation (Phase 0.6.1)
`MediaAsset` states: `importing`, `imported`, `probing`, `ready`, `failed` (enforced by `VALID_MEDIA_TRANSITIONS` and SQLite check constraints).
- **Streaming import & coordination:** `LocalMediaStorage.stage_and_store_file()` copies source files in 1 MiB chunks into `tmp/`, enforces `LOOMA_MEDIA_MAX_FILE_SIZE_BYTES`, and atomically moves into `originals/`. User source files are never modified or deleted. Active imports and asset operations are coordinated in-process so deletion cannot race with active work.
- **Quarantine deletion & manifest lifecycle:** `MediaImportService.delete_media_asset()` refuses deletion (`409 Conflict`) if an asset is actively processing or has queued/running jobs. Otherwise it creates a quarantine batch under `quarantine/<batch_id>/`, atomically writes `manifest.json` (`schema_version`, `batch_id`, `operation_type`, `asset_id`, `project_id`, `created_at`, `files` mapping) before moving any file, moves managed files into the batch, deletes the DB row, and purges the batch after commit (restoring files if DB commit fails, or failing with `409 Conflict` before DB deletion if Windows holds an OS file lock).
- **Project deletion cleanup:** `DELETE /api/v1/projects/{project_id}` refuses deletion (`409 Conflict`) if imports are active, any job is `running`/`cancelling`, or any **media job** (`target_asset_id IS NOT NULL`) is `queued`. Non-media `queued` jobs cascade-delete with the project. After DB commit, `originals/<project_id>/` and `thumbnails/<project_id>/` are removed off the event loop without following symlinks.
- **Startup recovery & crash-safe quarantine reconciliation:** Before `JobExecutionManager` starts dispatching, `MediaImportService.reconcile_storage_on_startup()` atomically marks `importing`/`probing` assets as `failed` (`INTERRUPTED_BY_SHUTDOWN`), reconciles `quarantine/` batches using `manifest.json` (**restoring** files if `asset_id` still exists in `media_assets` without overwriting existing destination files, **purging** if `asset_id` was deleted, and **preserving** batches with missing/malformed/unsafe manifests for manual inspection), removes `tmp/` files older than `LOOMA_MEDIA_TMP_CLEANUP_AGE_SECONDS`, and removes orphaned project directories and unmanaged files.
- **Duplicate processing protection:** `jobs.target_asset_id` + partial unique index `uq_jobs_active_asset_job_type` (`WHERE target_asset_id IS NOT NULL AND status IN ('queued', 'running', 'cancelling')`) atomically prevents duplicate active `media_probe` or `thumbnail_generation` jobs per asset (`409 Conflict`), while allowing retries after terminal states.
- **Thumbnail replacement & cancellation:** New thumbnails are written to `tmp/`, validated as JPEG, moved to a unique filename, and checked against `JobCancellationToken` immediately before DB publication (discarding the new file and preserving the old thumbnail if cancelled). Only after DB commit succeeds is the previous thumbnail deleted.

### FFmpeg & FFprobe Integration & Subprocess Lifecycle
- **External requirement:** FFmpeg and FFprobe are **not** bundled or downloaded automatically; users must install them on `PATH` or configure `LOOMA_FFMPEG_PATH` and `LOOMA_FFPROBE_PATH`.
- **Execution & bounded output:** `MediaToolRunner` executes binaries with `shell=False`, converts `Popen` `OSError` into `MediaToolUnavailableError`, drains `stdout`/`stderr` in bounded chunks (`LOOMA_MEDIA_SUBPROCESS_MAX_STDOUT_BYTES` / `LOOMA_MEDIA_SUBPROCESS_MAX_STDERR_BYTES`) to prevent memory exhaustion and pipe deadlocks, terminates the subprocess immediately inside the polling loop if `stdout` exceeds its limit (`MediaToolOutputLimitError`), enforces `LOOMA_MEDIA_SUBPROCESS_TIMEOUT_SECONDS`, and terminates/kills child subprocesses on timeout or `JobCancellationToken` cancellation.

### Security Boundaries & Limitations
- **Source-path import boundary:** The backend runs with the OS permissions of its host process; an authenticated caller holding `LOOMA_API_TOKEN` can request import of eligible files accessible to that process unless `LOOMA_MEDIA_ALLOWED_IMPORT_ROOTS` is configured to restrict allowed import root directories.
- Path traversal (`..`), null bytes, absolute managed paths, and symlinks (both on import sources and inside managed storage) are rejected.
- Original user filenames are stored as metadata only and never used as filesystem paths.
- Extension allowlists (`LOOMA_MEDIA_ALLOWED_EXTENSIONS`) and successful `ffprobe` parsing are preliminary checks, not guarantees that arbitrary untrusted media is safe for every downstream decoder.
- Unrestricted file-download endpoints are not exposed, and server-side absolute paths are omitted from `MediaAssetResponse`.
- **Known Windows limitations:** Open file handles held by external processes or antivirus scanners can trigger `PermissionError` during `os.replace()` or `unlink()`; quarantine-before-DB-delete prevents DB/disk divergence by returning `409 Conflict` cleanly and leaving startup reconciliation to clean any deferred files.

---

## 11. Core Video Processing & Export Pipeline (Phase 0.7)

Looma implements CPU-baseline short-form MP4 rendering under `backend/app/media/export_service.py` and `ExportWorker`.

### ExportArtifact Lifecycle & Transitions
States: `pending`, `rendering`, `ready`, `failed`, `cancelled`.
- `pending -> rendering | cancelled | failed`
- `rendering -> ready | failed | cancelled`
- `ready`, `failed`, `cancelled` are terminal.

### Storage Layout & Quarantine
- Exports are staged in `tmp/export_<id>.mp4`, validated via `ffprobe`, atomically moved to `exports/<project_id>/<export_id>.mp4`, and deleted via manifest-backed `quarantine/` (`operation_type="delete_export_artifact"`).
- `exports/<project_id>/` is included in project deletion cleanup and startup orphan reconciliation.

### Presets, Encoding Defaults & Progress
- **Supported presets:** `9:16` (`1080x1920`, `720x1280`, `540x960`), `16:9` (`1920x1080`, `1280x720`), `1:1` (`1080x1080`, `720x720`), `4:5` (`1080x1350`, `720x900`), with `crop` or `pad` scaling modes.
- **CPU baseline:** `libx264` (`-preset medium`, `-crf 23`, `-pix_fmt yuv420p`, `-movflags +faststart`) and `aac` (`128k`) when audio is present (`-an` for video-only sources).
- **Progress & cancellation:** `MediaToolRunner` streams `-progress pipe:1` lines incrementally (`out_time_us`), updating job progress monotonically (`10%..89%` render, `92%` FFprobe validation, `100%` only after atomic `BEGIN IMMEDIATE` publication). Cancellation is guarded by `EXISTS (SELECT 1 FROM jobs WHERE id = :job_id AND status = 'running')`, and `ExportService.recover_interrupted_exports()` marks interrupted `rendering` exports as `failed` (`INTERRUPTED_BY_SHUTDOWN`) on startup.
