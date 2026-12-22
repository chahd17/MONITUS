"""Approved MONITUS palette, shared styles and local branding."""

import base64
from functools import lru_cache
from pathlib import Path
from stat import S_ISREG

DEEP = "#0B1A30"
SAPPHIRE = "#004C87"
HEDERA = "#009BC4"
CYAN = "#00E5FF"
GREEN = "#10B981"
MEDICAL = "#E5E7EB"
WHITE = "#FFFFFF"
GRAY = "#374151"

DEFAULT_THEME = "Dark"
ICONS = {
    "pulse": '<path d="M2 12h5l3-7 4 14 3-7h5"/>',
    "hospital": '<path d="M3 21V7h5V3h8v4h5v14H3Zm6 0v-5h6v5M9 10h6m-3-3v6"/>',
    "network": '<circle cx="12" cy="5" r="3"/><circle cx="5" cy="19" r="3"/><circle cx="19" cy="19" r="3"/><path d="m10.5 8-4 8m7-8 4 8M8 19h8"/>',
    "calendar": '<rect x="3" y="5" width="18" height="16" rx="3"/><path d="M7 3v5m10-5v5M3 10h18m-13 6 2 2 5-5"/>',
    "shield": '<path d="m12 2 8 3v6c0 4.5-3 8-8 11-5-3-8-6.5-8-11V5l8-3Zm-4 10 3 3 5-6"/>',
}


def icon(name: str) -> str:
    return (
        '<span class="mu-glyph" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" '
        'stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">'
        f"{ICONS[name]}</svg></span>"
    )


THEMES = {
    "Dark": {
        "chrome": "#101F36",
        "panel": "#132B46",
        "ambient": "rgba(0,155,196,.17)",
        "panel-accent": "rgba(0,229,255,.10)",
        "background": DEEP,
        "surface": DEEP,
        "secondary": GRAY,
        "text": WHITE,
        "muted": "rgba(255,255,255,.78)",
        "heading": CYAN,
        "primary": CYAN,
        "on-primary": DEEP,
        "focus": CYAN,
        "border": "rgba(255,255,255,.19)",
        "grid": "rgba(255,255,255,.15)",
        "observed": CYAN,
        "baseline": "rgba(255,255,255,.72)",
        "warning": "#FCD34D",
        "critical": "#FCA5A5",
        "positive": GREEN,
    },
    "Light": {
        "chrome": "#EAF2FA",
        "panel": "#F1F7FB",
        "ambient": "rgba(0,76,135,.17)",
        "panel-accent": "rgba(0,155,196,.12)",
        "background": WHITE,
        "surface": WHITE,
        "secondary": MEDICAL,
        "text": DEEP,
        "muted": "rgba(11,26,48,.83)",
        "heading": SAPPHIRE,
        "primary": SAPPHIRE,
        "on-primary": WHITE,
        "focus": SAPPHIRE,
        "border": "rgba(11,26,48,.20)",
        "grid": MEDICAL,
        "observed": SAPPHIRE,
        "baseline": "rgba(11,26,48,.71)",
        "warning": "#854D0E",
        "critical": "#991B1B",
        "positive": DEEP,
    },
}

SHARED_CSS = Path(__file__).with_name("theme.css").read_text(encoding="utf-8")


@lru_cache(maxsize=8)
def _image_data_uri(path: Path, _modified_ns: int) -> str:
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:image/{path.suffix.lstrip('.').lower()};base64,{encoded}"


def local_image_data_uri(path: Path) -> str | None:
    """Reuse local asset encoding across reruns and pick up updated files."""
    try:
        info = path.stat()
        return _image_data_uri(path, info.st_mtime_ns) if S_ISREG(info.st_mode) else None
    except FileNotFoundError:
        return None


@lru_cache(maxsize=len(THEMES))
def stylesheet(mode: str) -> str:
    """Expose the same theme roles to all DOM surfaces, including popovers."""
    colors = {
        "deep": DEEP,
        "sapphire": SAPPHIRE,
        "hedera": HEDERA,
        "cyan": CYAN,
        "green": GREEN,
        **THEMES[mode],
    }
    variables = "".join(f"--mu-{name}:{color};" for name, color in colors.items())
    return f"<style>:root{{{variables}}}{SHARED_CSS}</style>"
