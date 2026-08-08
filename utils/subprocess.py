"""Reusable async subprocess runner.

Every external command in Hermes Relay goes through :func:`run_command`. It uses
``asyncio.create_subprocess_exec`` exclusively — there is no code path in this
project that spawns a shell, so no argument can ever be re-interpreted as shell
syntax.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

from models.command import CommandResult
from utils.sanitization import sanitize, sanitize_args

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 120.0
_KILL_GRACE_SECONDS = 5.0
_MAX_CAPTURED_CHARS = 64_000

# Minimal environment for privileged helper invocations (no PYTHONPATH / LD_*).
HELPER_SAFE_ENV: dict[str, str] = {
    "PATH": "/usr/sbin:/usr/bin:/bin",
    "LANG": "C.UTF-8",
    "LC_ALL": "C.UTF-8",
}


def _decode(raw: bytes | None) -> str:
    if not raw:
        return ""
    text = raw.decode("utf-8", errors="replace")
    if len(text) > _MAX_CAPTURED_CHARS:
        omitted = len(text) - _MAX_CAPTURED_CHARS
        text = text[:_MAX_CAPTURED_CHARS] + f"\n… [{omitted} characters omitted]"
    return text


async def _terminate(process: asyncio.subprocess.Process) -> None:
    """Terminate, then kill, a process that outlived its timeout."""
    if process.returncode is not None:
        return
    try:
        process.terminate()
    except ProcessLookupError:
        return
    try:
        await asyncio.wait_for(process.wait(), timeout=_KILL_GRACE_SECONDS)
        return
    except TimeoutError:
        pass
    except ProcessLookupError:
        return
    try:
        process.kill()
    except ProcessLookupError:
        return
    try:
        await asyncio.wait_for(process.wait(), timeout=_KILL_GRACE_SECONDS)
    except (TimeoutError, ProcessLookupError):
        logger.warning("Process %s did not exit after SIGKILL", process.pid)


async def run_command(
    args: Sequence[str],
    *,
    cwd: str | Path | None = None,
    timeout: float | None = DEFAULT_TIMEOUT_SECONDS,
    env_overrides: Mapping[str, str] | None = None,
    inherit_env: bool = True,
    log_label: str | None = None,
) -> CommandResult:
    """Run ``args`` and capture stdout, stderr, exit code and duration.

    Never raises for command failures: a missing executable, a non-zero exit and
    a timeout are all reported through the returned :class:`CommandResult`.
    """
    if not args:
        raise ValueError("args must contain at least the executable")

    arg_list = [str(arg) for arg in args]
    safe_args = sanitize_args(arg_list)
    label = log_label or safe_args[0]

    env: dict[str, str] | None = None
    if env_overrides:
        env = dict(os.environ) if inherit_env else {}
        env.update({str(k): str(v) for k, v in env_overrides.items()})
    elif not inherit_env:
        env = {}

    started = time.perf_counter()
    logger.debug(
        "Executing [%s]: %s (cwd=%s, timeout=%s)", label, " ".join(safe_args), cwd, timeout
    )

    # Checked up front, because a missing cwd and a missing executable both
    # surface as FileNotFoundError and would otherwise be indistinguishable.
    if cwd is not None and not Path(cwd).is_dir():
        logger.error("Working directory does not exist for [%s]: %s", label, cwd)
        return CommandResult(
            args=safe_args,
            returncode=126,
            stdout="",
            stderr=f"Working directory does not exist: {cwd}",
            duration_seconds=time.perf_counter() - started,
            error="invalid_cwd",
        )

    try:
        process = await asyncio.create_subprocess_exec(
            *arg_list,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(cwd) if cwd is not None else None,
            env=env,
        )
    except FileNotFoundError:
        duration = time.perf_counter() - started
        logger.error("Executable not found for [%s]: %s", label, safe_args[0])
        return CommandResult(
            args=safe_args,
            returncode=127,
            stdout="",
            stderr=f"Executable not found: {safe_args[0]}",
            duration_seconds=duration,
            executable_missing=True,
            error="executable_not_found",
        )
    except PermissionError as exc:
        duration = time.perf_counter() - started
        logger.error("Permission denied for [%s]: %s", label, sanitize(str(exc)))
        return CommandResult(
            args=safe_args,
            returncode=126,
            stdout="",
            stderr=f"Permission denied when executing {safe_args[0]}",
            duration_seconds=duration,
            error="permission_denied",
        )
    except NotADirectoryError as exc:
        duration = time.perf_counter() - started
        logger.error("Invalid working directory for [%s]: %s", label, sanitize(str(exc)))
        return CommandResult(
            args=safe_args,
            returncode=126,
            stdout="",
            stderr=f"Invalid working directory: {cwd}",
            duration_seconds=duration,
            error="invalid_cwd",
        )
    except OSError as exc:
        duration = time.perf_counter() - started
        logger.error("Failed to spawn [%s]: %s", label, sanitize(str(exc)))
        return CommandResult(
            args=safe_args,
            returncode=1,
            stdout="",
            stderr=f"Failed to start process: {sanitize(str(exc))}",
            duration_seconds=duration,
            error="spawn_failed",
        )

    timed_out = False
    try:
        stdout_raw, stderr_raw = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except TimeoutError:
        timed_out = True
        stdout_raw, stderr_raw = b"", b""
        await _terminate(process)
    except asyncio.CancelledError:
        await _terminate(process)
        raise

    duration = time.perf_counter() - started

    if timed_out:
        logger.warning(
            "Command [%s] timed out after %.2fs: %s", label, duration, " ".join(safe_args)
        )
        return CommandResult(
            args=safe_args,
            returncode=process.returncode if process.returncode is not None else -1,
            stdout="",
            stderr=f"Command timed out after {timeout:.0f}s",
            duration_seconds=duration,
            timed_out=True,
            error="timeout",
        )

    result = CommandResult(
        args=safe_args,
        returncode=process.returncode if process.returncode is not None else -1,
        stdout=_decode(stdout_raw),
        stderr=_decode(stderr_raw),
        duration_seconds=duration,
    )

    if result.ok:
        logger.debug("Command [%s] succeeded in %.2fs", label, duration)
    else:
        # Never attach raw stdout/stderr — they may contain host paths, IPs or
        # guest details. Exit code + timeout/missing flags are enough.
        logger.warning(
            "Command [%s] exited with %s in %.2fs (timed_out=%s missing=%s)",
            label,
            result.returncode,
            duration,
            result.timed_out,
            result.executable_missing,
        )
    return result
