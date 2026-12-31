import getpass
from contextlib import suppress

import requests
from rich.console import Console
from rich.panel import Panel
from rich.text import Text

from cli.config import CLI_CONFIG, announcements_enabled

_MAX_ANNOUNCEMENTS = 5
_MAX_ANNOUNCEMENT_CHARS = 500


class _Fallback(dict):
    """Mark a local fallback without trusting a JSON field or matching message text."""


def _valid_messages(messages: object) -> bool:
    return (
        isinstance(messages, list)
        and 1 <= len(messages) <= _MAX_ANNOUNCEMENTS
        and all(
            isinstance(message, str)
            and 1 <= len(message) <= _MAX_ANNOUNCEMENT_CHARS
            and message.isprintable()
            and not message.isspace()
            for message in messages
        )
    )


def fetch_announcements(url: str | None = None, timeout: float | None = None) -> dict:
    """Fetch bounded plain text. Only the local caller may request a pause."""
    if not announcements_enabled():
        return {"announcements": [], "require_attention": False}

    endpoint = url or CLI_CONFIG["announcements_url"]
    timeout = timeout or CLI_CONFIG["announcements_timeout"]
    try:
        response = requests.get(endpoint, timeout=timeout)
        response.raise_for_status()
        data = response.json()
        messages = data.get("announcements") if isinstance(data, dict) else None
        if _valid_messages(messages):
            return {"announcements": messages, "require_attention": False}
    except Exception:
        # An optional announcement must not prevent startup.
        pass

    return _Fallback(announcements=[CLI_CONFIG["announcements_fallback"]], require_attention=False)


def _print_panel(console: Console, content: Text) -> None:
    console.print(Panel(content, border_style="cyan", padding=(1, 2), title="Announcements"))


def display_announcements(console: Console, data: dict) -> None:
    """Render fetched messages literally, reserving Rich markup for the built-in notice."""
    messages = data.get("announcements") if isinstance(data, dict) else None
    if messages == []:  # Disabled locally or skipped by the analysis budget.
        return

    if not isinstance(data, _Fallback) and _valid_messages(messages):
        pause = data.get("require_attention") is True
        try:
            _print_panel(console, Text("\n".join(messages)))
            if not pause:
                console.print()
        except Exception:
            # A terminal may be unable to render an otherwise valid message.
            pass
        else:
            if pause:
                with suppress(EOFError, OSError):
                    getpass.getpass("Press Enter to continue...")
            return

    # If even the local notice fails to render, skip this optional panel.
    with suppress(Exception):
        _print_panel(console, Text.from_markup(CLI_CONFIG["announcements_fallback"]))
        console.print()
