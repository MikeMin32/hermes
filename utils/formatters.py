"""Presentation helpers: status symbols, HTML escaping, truncation."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from html import escape as _html_escape

# Consistent status symbols across the whole UI.
SYMBOL_ACTIVE = "🟢"
SYMBOL_INACTIVE = "🔴"
SYMBOL_PARTIAL = "🟡"
SYMBOL_NONE = "⚪"
SYMBOL_UNAVAILABLE = "⚠️"
SYMBOL_RUNNING = "⏳"
SYMBOL_DONE = "✅"
SYMBOL_FAILED = "❌"

EMPTY_VALUE = "—"

# Telegram hard-limits messages at 4096 characters; stay well below it so that a
# command output block can never push a page over the edge.
TELEGRAM_MESSAGE_LIMIT = 4096
OUTPUT_BLOCK_LIMIT = 1200


def escape(value: object | None) -> str:
    """Escape a dynamic value for safe insertion into HTML parse mode."""
    if value is None:
        return EMPTY_VALUE
    return _html_escape(str(value), quote=False)


def optional(value: object | None, fallback: str = EMPTY_VALUE) -> str:
    """Escape ``value``, falling back to a neutral placeholder when empty."""
    if value is None:
        return fallback
    text = str(value).strip()
    if not text:
        return fallback
    return escape(text)


def vm_status_symbol(status: str | None) -> str:
    """Map a Proxmox VM status string onto a status symbol."""
    normalised = (status or "").strip().lower()
    if normalised == "running":
        return SYMBOL_ACTIVE
    if normalised in {"stopped", "shutdown"}:
        return SYMBOL_INACTIVE
    if normalised in {"paused", "suspended", "prelaunch", "hibernated"}:
        return SYMBOL_PARTIAL
    if not normalised or normalised == "unknown":
        return SYMBOL_UNAVAILABLE
    return SYMBOL_PARTIAL


def vm_status_label(status: str | None) -> str:
    """Human readable VM status, e.g. ``running`` -> ``Running``."""
    normalised = (status or "").strip()
    if not normalised:
        return "Unknown"
    return normalised[:1].upper() + normalised[1:]


# Display-only short network identifiers (three octets). Never used for control.
# Control identity remains the numeric VMID everywhere else.
VM_NETWORK_LABELS: dict[int, str] = {
    103: "95.134.115",
    104: "102.135.20",
    105: "9.142.199",
    106: "109.229.219",
    108: "155.103.170",
    109: "91.124.242",
}


def format_vm_label(vmid: int) -> str:
    """UI label for a VM: ``VM103 - 95.134.115``, or ``VM101`` when unmapped."""
    network = VM_NETWORK_LABELS.get(vmid)
    if network is None:
        return f"VM{vmid}"
    return f"VM{vmid} - {network}"


def format_vm_status_line(vmid: int, status: str | None) -> str:
    """List/button label: ``VM103 - 95.134.115 - Running`` or ``VM101 - Running``."""
    status_text = vm_status_label(status)
    network = VM_NETWORK_LABELS.get(vmid)
    if network is None:
        return f"VM{vmid} - {status_text}"
    return f"VM{vmid} - {network} - {status_text}"


def format_uptime(seconds: int | None) -> str:
    """Render an uptime in compact ``3d 12h`` / ``14m`` form."""
    if seconds is None or seconds < 0:
        return EMPTY_VALUE
    if seconds < 60:
        return f"{int(seconds)}s"
    minutes, _ = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def format_bytes_as_gb(num_bytes: int | None) -> str:
    """Render a byte count as a compact GiB string labeled ``GB``.

    Values under 100 GiB keep one decimal place (``31.4 GB``); larger values
    round to whole numbers (``374 GB``). Binary GiB math is used consistently;
    the UI label remains ``GB`` for brevity.
    """
    if num_bytes is None or num_bytes < 0:
        return EMPTY_VALUE
    gib = num_bytes / (1024**3)
    if gib >= 100:
        return f"{gib:.0f} GB"
    return f"{gib:.1f} GB"


def format_usage_percent(value: float | None) -> str:
    """Render a usage percentage with one decimal place (``37.2%``)."""
    if value is None or value < 0 or value > 100:
        return EMPTY_VALUE
    quantized = Decimal(str(value)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return f"{quantized}%"


def truncate(text: str, limit: int = OUTPUT_BLOCK_LIMIT, suffix: str = "…") -> str:
    """Truncate ``text`` to ``limit`` characters on a line or word boundary."""
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    budget = limit - len(suffix)
    if budget <= 0:
        return suffix[:limit]
    head = text[:budget]
    newline = head.rfind("\n")
    if newline >= budget // 2:
        head = head[:newline]
    else:
        space = head.rfind(" ")
        if space >= budget // 2:
            head = head[:space]
    return head.rstrip() + suffix


def format_output_block(text: str, limit: int = OUTPUT_BLOCK_LIMIT) -> str:
    """Render command output as an escaped, truncated ``<pre>`` block.

    The caller is responsible for sanitizing ``text`` first; this only handles
    length and HTML safety.
    """
    stripped = (text or "").strip()
    if not stripped:
        return ""
    # Keep the tail of long output: errors and results appear at the end.
    if len(stripped) > limit:
        kept = stripped[-(limit):]
        newline = kept.find("\n")
        if 0 <= newline < 200:
            kept = kept[newline + 1 :]
        stripped = "… " + kept
    return f"<pre>{escape(stripped)}</pre>"
