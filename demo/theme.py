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
THEMES = {
    "Dark": {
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
