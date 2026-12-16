"""Small stand-alone helpers, plus the embedded / bundled binary data.

Nothing in this module depends on the rest of the package, so it is safe for
every other module to import from here without creating cycles.
"""

from __future__ import annotations

import base64
import lzma
from pathlib import Path

# =============================================================================
#  EMBEDDED DATA
# =============================================================================

# goldensun_synth.raw (8 KB) — LZMA-compressed and base85-encoded.
# psg_data.raw (2.8 MB) is too large to embed sensibly and ships as a real
# file in gba_mus_ripper/data/ instead (see find_psg_data below).
_GOLDENSUN_SYNTH_B85 = (
    "{Wp48S^xk9=GL@E0stWa8~^|S5YJf5;2?hi8C?JX0X1i)TsoHY^yaZw<u&MxWPj_{-415Gw6hOnt=^?<N=87Y6<V"
    "br@X`Vye3O|kO$PURc&H>HOg`xF`f5d;SP+yGA+4VoXM}kKv0m}t1>bx~*fJh+MvTYU$KNXN0mh3cso0_Ur{<%51"
    "9>$9Jul#4vDgJ!r?6KZ`*o`$RpVpGhRf0eCrNovMb!+vT@aVeqXnSuUb^gk_Q$FIL2mRWdD&;>N>Fj1xJ2NqLWVF"
    "=81Q+?rf!-Y3fHZUL9*(j7XlcEgXGt-F^CG^dpzCUUb=hmoE#MR-{wh(Hu-#@*W?^KeVkj->jy^%8nyny<4kL;W_"
    "_-r-6m=HL6*nah#CcG<01lx;7Uql6-TXk!8zan000004dwVU5Sa->00FfEfI$ENw^WmFvBYQl0ssI200dcD"
)


def load_goldensun_synth() -> bytes:
    return lzma.decompress(base64.b85decode(_GOLDENSUN_SYNTH_B85))


def find_psg_data() -> Path | None:
    """Locate psg_data.raw.

    Checked in order: the package's bundled ``data/`` directory (the normal
    case for an installed/cloned copy of this project), then the current
    working directory (lets a user override it by dropping their own copy
    next to where they run the tool from).
    """
    candidates = (
        Path(__file__).resolve().parent / "data" / "psg_data.raw",
        Path.cwd() / "psg_data.raw",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


# =============================================================================
#  SMALL HELPERS
# =============================================================================


def hex_str(n: int) -> str:
    """Format a 32-bit unsigned integer as lowercase hex without leading zeroes."""
    s = f"{n & 0xFFFFFFFF:08x}".lstrip("0")
    return s if s else "0"


def _dec4(n: int) -> str:
    return f"{n % 10000:04d}"


def human_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if abs(n) < 1024 or unit == "GB":
            return f"{int(n)} B" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def human_time(seconds: float) -> str:
    if seconds < 1:
        return f"{seconds * 1000:.0f} ms"
    if seconds < 60:
        return f"{seconds:.1f} s"
    m, s = divmod(int(seconds), 60)
    return f"{m}m {s:02d}s"


# Non-fatal problems found while converting (shown in the final report).
# Shared, mutable, module-level state — every ripper appends to the same
# list so the CLI can print one combined warning summary at the end of a run.
WARNINGS: list[str] = []
