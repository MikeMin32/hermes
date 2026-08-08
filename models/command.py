"""Result model for an executed subprocess."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class CommandResult:
    """Outcome of a single subprocess execution.

    ``args`` holds the *sanitized* argument list so that neither logs nor stored
    results can leak a credential that was passed on a command line.
    """

    args: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str
    duration_seconds: float
    timed_out: bool = False
    executable_missing: bool = False
    error: str | None = field(default=None)

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out and not self.executable_missing

    @property
    def command_display(self) -> str:
        """Human readable, already sanitized command line for log messages."""
        return " ".join(self.args)

    def output(self) -> str:
        """Combined stdout and stderr, stdout first, blank sections dropped."""
        parts = [part.strip() for part in (self.stdout, self.stderr) if part and part.strip()]
        return "\n".join(parts)
