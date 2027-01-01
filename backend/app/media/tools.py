"""FFmpeg and FFprobe subprocess integration with bounded output, timeout, and cancel."""

import logging
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import IO

from app.execution.cancellation import JobCancellationToken, JobCancelledError

logger = logging.getLogger(__name__)

_PIPE_READ_CHUNK = 64 * 1024  # 64 KiB


class MediaToolError(Exception):
    """Base error for FFmpeg/FFprobe tool execution."""


class MediaToolUnavailableError(MediaToolError):
    """Raised when FFmpeg or FFprobe is missing or cannot be started."""


class MediaToolTimeoutError(MediaToolError):
    """Raised when a media tool subprocess exceeds its configured timeout."""


class MediaToolExecutionError(MediaToolError):
    """Raised when a media tool subprocess exits with a non-zero code."""


class MediaToolOutputLimitError(MediaToolError):
    """Raised when subprocess stdout exceeds the configured maximum byte limit."""


@dataclass(frozen=True)
class ToolCommandResult:
    """Captured bounded output of a completed media tool subprocess."""

    returncode: int
    stdout: str
    stderr: str


def resolve_executable(configured_path: str | None, default_name: str) -> str | None:
    """Resolve an executable from explicit config or PATH without bundling/downloading."""
    if configured_path and configured_path.strip():
        candidate = Path(configured_path.strip())
        if candidate.is_file():
            return str(candidate)
        found = shutil.which(configured_path.strip())
        return found if found and Path(found).is_file() else None

    found = shutil.which(default_name)
    return found if found and Path(found).is_file() else None


def _terminate_process(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=2.0)
    except OSError:
        pass


def _emit_line_safely(callback: Callable[[str], None], raw_line: bytes) -> None:
    try:
        text = raw_line.decode("utf-8", errors="replace").strip()
        if text:
            callback(text)
    except Exception:
        logger.debug("Ignoring exception in stdout line callback.")


def _read_bounded_stream(
    stream: IO[bytes] | None,
    max_bytes: int,
    out_buffer: bytearray,
    exceeded_flag: list[bool],
    limit_event: threading.Event | None = None,
    on_line: Callable[[str], None] | None = None,
) -> None:
    """Drain stream in chunks without buffering beyond max_bytes in memory."""
    if stream is None:
        return
    line_buf = bytearray()
    try:
        while True:
            chunk = stream.read(_PIPE_READ_CHUNK)
            if not chunk:
                break
            remaining = max_bytes - len(out_buffer)
            if remaining > 0:
                out_buffer.extend(chunk[:remaining])
            if len(chunk) > remaining:
                exceeded_flag[0] = True
                if limit_event is not None:
                    limit_event.set()

            if on_line is not None and not exceeded_flag[0]:
                normalized = chunk.replace(b"\r", b"\n")
                line_buf.extend(normalized)
                while b"\n" in line_buf:
                    raw_line, _, rest = line_buf.partition(b"\n")
                    line_buf = bytearray(rest)
                    _emit_line_safely(on_line, bytes(raw_line))
        if on_line is not None and line_buf and not exceeded_flag[0]:
            _emit_line_safely(on_line, bytes(line_buf))
    except OSError:
        pass
    finally:
        try:
            stream.close()
        except OSError:
            pass


class MediaToolRunner:
    """Executes FFmpeg and FFprobe subprocesses safely without shell=True."""

    def __init__(
        self,
        *,
        ffmpeg_path: str | None = None,
        ffprobe_path: str | None = None,
        default_timeout_seconds: float = 60.0,
        max_stdout_bytes: int = 10 * 1024 * 1024,
        max_stderr_bytes: int = 256 * 1024,
    ) -> None:
        self._configured_ffmpeg = ffmpeg_path
        self._configured_ffprobe = ffprobe_path
        self._default_timeout_seconds = default_timeout_seconds
        self._max_stdout_bytes = max_stdout_bytes
        self._max_stderr_bytes = max_stderr_bytes

    def get_ffmpeg_path(self) -> str | None:
        """Resolve FFmpeg executable path if available."""
        return resolve_executable(self._configured_ffmpeg, "ffmpeg")

    def get_ffprobe_path(self) -> str | None:
        """Resolve FFprobe executable path if available."""
        return resolve_executable(self._configured_ffprobe, "ffprobe")

    def require_ffmpeg(self) -> str:
        """Return validated FFmpeg executable path or raise MediaToolUnavailableError."""
        path = self.get_ffmpeg_path()
        if path is None:
            raise MediaToolUnavailableError("FFmpeg executable is not available.")
        return path

    def require_ffprobe(self) -> str:
        """Return validated FFprobe executable path or raise MediaToolUnavailableError."""
        path = self.get_ffprobe_path()
        if path is None:
            raise MediaToolUnavailableError("FFprobe executable is not available.")
        return path

    def get_version(self, executable: str) -> str | None:
        """Capture the first line of `<tool> -version` safely."""
        try:
            result = self.run(executable, ["-version"], timeout_seconds=5.0)
        except MediaToolError:
            return None
        first_line = result.stdout.strip().splitlines()
        return first_line[0] if first_line else None

    def run(
        self,
        executable: str,
        args: list[str],
        *,
        timeout_seconds: float | None = None,
        cancellation_token: JobCancellationToken | None = None,
        on_stdout_line: Callable[[str], None] | None = None,
    ) -> ToolCommandResult:
        """Execute a media tool without shell=True with bounded pipe draining."""
        exe_path = Path(executable)
        if not exe_path.is_file():
            raise MediaToolUnavailableError("Configured media executable does not exist.")

        timeout = (
            timeout_seconds if timeout_seconds is not None else self._default_timeout_seconds
        )
        cmd = [str(exe_path), *args]

        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                shell=False,
            )
        except (OSError, ValueError) as exc:
            raise MediaToolUnavailableError("Failed to start media executable.") from exc

        stdout_buf = bytearray()
        stderr_buf = bytearray()
        stdout_exceeded = [False]
        stderr_exceeded = [False]
        limit_event = threading.Event()

        t_out = threading.Thread(
            target=_read_bounded_stream,
            args=(
                proc.stdout,
                self._max_stdout_bytes,
                stdout_buf,
                stdout_exceeded,
                limit_event,
                on_stdout_line,
            ),
            daemon=True,
        )
        t_err = threading.Thread(
            target=_read_bounded_stream,
            args=(proc.stderr, self._max_stderr_bytes, stderr_buf, stderr_exceeded, None),
            daemon=True,
        )
        t_out.start()
        t_err.start()

        deadline = time.monotonic() + timeout
        try:
            while proc.poll() is None:
                if cancellation_token is not None and cancellation_token.is_cancelled:
                    _terminate_process(proc)
                    raise JobCancelledError("Media subprocess cancelled cooperatively.")

                if stdout_exceeded[0]:
                    _terminate_process(proc)
                    raise MediaToolOutputLimitError(
                        f"{exe_path.name} stdout exceeded maximum limit of "
                        f"{self._max_stdout_bytes} bytes."
                    )

                if time.monotonic() >= deadline:
                    _terminate_process(proc)
                    raise MediaToolTimeoutError(
                        f"Media tool timed out after {timeout:.1f} seconds."
                    )
                limit_event.wait(timeout=0.02)
        except BaseException:
            _terminate_process(proc)
            raise
        finally:
            t_out.join(timeout=2.0)
            t_err.join(timeout=2.0)

        if stdout_exceeded[0]:
            raise MediaToolOutputLimitError(
                f"{exe_path.name} stdout exceeded maximum limit of "
                f"{self._max_stdout_bytes} bytes."
            )

        stdout_text = stdout_buf.decode("utf-8", errors="replace")
        stderr_text = stderr_buf.decode("utf-8", errors="replace")

        if proc.returncode != 0:
            logger.warning(
                "Media tool exited with code=%d tool=%s stderr_truncated=%s",
                proc.returncode,
                exe_path.name,
                stderr_exceeded[0],
            )
            raise MediaToolExecutionError(
                f"{exe_path.name} exited with non-zero status {proc.returncode}."
            )

        return ToolCommandResult(
            returncode=proc.returncode or 0,
            stdout=stdout_text,
            stderr=stderr_text,
        )
