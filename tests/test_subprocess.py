"""Subprocess runner behaviour: capture, exit codes, timeouts and cleanup."""

from __future__ import annotations

import asyncio
import sys

import pytest

from utils.subprocess import run_command


async def test_captures_stdout_returncode_and_duration() -> None:
    result = await run_command([sys.executable, "-c", "print('hello')"], timeout=30)
    assert result.ok
    assert result.returncode == 0
    assert result.stdout.strip() == "hello"
    assert result.stderr == ""
    assert result.duration_seconds >= 0
    assert result.timed_out is False


async def test_captures_stderr_and_nonzero_exit() -> None:
    code = "import sys; sys.stderr.write('boom'); sys.exit(3)"
    result = await run_command([sys.executable, "-c", code], timeout=30)
    assert not result.ok
    assert result.returncode == 3
    assert "boom" in result.stderr


async def test_timeout_is_reported_and_process_is_terminated() -> None:
    result = await run_command([sys.executable, "-c", "import time; time.sleep(30)"], timeout=0.5)
    assert result.timed_out
    assert not result.ok
    assert "timed out" in result.stderr.lower()
    # The runner must return promptly rather than waiting out the sleep.
    assert result.duration_seconds < 20


async def test_timeout_kills_a_process_that_ignores_sigterm() -> None:
    code = "import signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\ntime.sleep(60)\n"
    result = await run_command([sys.executable, "-c", code], timeout=0.5)
    assert result.timed_out
    assert result.duration_seconds < 25


async def test_missing_executable_is_reported_without_raising() -> None:
    result = await run_command(["definitely-not-a-real-binary-xyz"], timeout=5)
    assert result.executable_missing
    assert not result.ok
    assert result.returncode == 127
    assert "not found" in result.stderr.lower()


async def test_working_directory_is_honoured(tmp_path) -> None:
    result = await run_command(
        [sys.executable, "-c", "import os; print(os.getcwd())"], cwd=tmp_path, timeout=30
    )
    assert result.ok
    assert result.stdout.strip() == str(tmp_path)


async def test_invalid_working_directory_is_reported() -> None:
    result = await run_command(
        [sys.executable, "-c", "pass"], cwd="/nonexistent/path/xyz", timeout=5
    )
    assert not result.ok
    assert result.error in {"invalid_cwd", "spawn_failed"}


async def test_environment_overrides_are_applied() -> None:
    code = "import os; print(os.environ.get('HERMES_TEST_VALUE', 'missing'))"
    result = await run_command(
        [sys.executable, "-c", code], env_overrides={"HERMES_TEST_VALUE": "present"}, timeout=30
    )
    assert result.stdout.strip() == "present"


async def test_stored_arguments_are_sanitized() -> None:
    """A credential passed on a command line must not survive in the result."""
    result = await run_command(
        [sys.executable, "-c", "pass", "--password", "sup3rs3cret"], timeout=30
    )
    assert "sup3rs3cret" not in result.command_display
    assert "***" in result.command_display


async def test_no_shell_is_used() -> None:
    """Shell metacharacters must be passed through as literal text."""
    result = await run_command(
        [sys.executable, "-c", "import sys; print(sys.argv[1])", "a; echo b"], timeout=30
    )
    assert result.stdout.strip() == "a; echo b"


async def test_empty_arguments_are_rejected() -> None:
    with pytest.raises(ValueError):
        await run_command([])


async def test_output_combines_stdout_and_stderr() -> None:
    code = "import sys; print('out'); sys.stderr.write('err')"
    result = await run_command([sys.executable, "-c", code], timeout=30)
    combined = result.output()
    assert "out" in combined
    assert "err" in combined


async def test_concurrent_commands_do_not_interfere() -> None:
    results = await asyncio.gather(
        *(run_command([sys.executable, "-c", f"print({index})"], timeout=30) for index in range(5))
    )
    assert [result.stdout.strip() for result in results] == ["0", "1", "2", "3", "4"]


async def test_cancellation_terminates_the_child() -> None:
    task = asyncio.create_task(
        run_command([sys.executable, "-c", "import time; time.sleep(30)"], timeout=30)
    )
    await asyncio.sleep(0.3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
