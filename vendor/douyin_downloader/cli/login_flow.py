"""CLI-only interactive re-login flow.

Detects nothing itself — invoked by cli.main when a LoginRequiredError
bubbles up. Opens a browser via the cookie fetcher, guides manual Douyin
login, then loads the freshly captured cookies from disk.

NOT shared with the desktop project: the desktop app drives its own GUI
login surface instead of this terminal-driven Playwright flow.
"""

from __future__ import annotations

def can_interactive_login(*, serve: bool = False) -> bool:
    """The host project owns the browser login flow."""
    return False


async def interactive_relogin(
    *args, **kwargs
):
    """Compatibility stub; use ``douyin_profile_login.py`` in the host project."""
    return None
