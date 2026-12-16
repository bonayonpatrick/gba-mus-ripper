#!/usr/bin/env python3
"""
GBA Mus Ripper — all-in-one
===========================

Rips music from Game Boy Advance games that use the Nintendo "Sappy" (m4a /
MusicPlayer2000) sound engine:

    ROM  ──►  song sequences  ──►  Standard MIDI files   (.mid)
         └─►  instrument banks ─►  SoundFont 2 files      (.sf2)

Everything lives in this single file (formerly 12 modules):

    hex_string · sf2_types · midi · sf2 · gba_samples · gba_instr
    sappy_detector · song_ripper · sound_font_ripper · gba_mus_ripper

Commands
--------
    rip        Rip a whole ROM: every song + every sound bank   (default)
    detect     Find the Sappy sound engine and print its parameters
    song       Convert a single song to MIDI
    soundfont  Build a SoundFont from one or more instrument banks

Run with no arguments, or with -h, for the full help screen.

Requires: Python 3.9+ and `rich`   (pip install rich)
Optional: `psg_data.raw` next to this script (Game Boy pulse / noise samples).

Original tools (c) 2012-2015 Bregalad, loveemu.
"""

from __future__ import annotations

import argparse
import base64
import lzma
import math
import re
import struct
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path
from typing import BinaryIO, Callable, Iterable, Iterator, NoReturn, Sequence, TextIO

try:
    from rich import box
    from rich.align import Align
    from rich.console import Console, Group
    from rich.markup import escape
    from rich.panel import Panel
    from rich.progress import (
        BarColumn,
        MofNCompleteColumn,
        Progress,
        SpinnerColumn,
        TaskProgressColumn,
        TextColumn,
        TimeElapsedColumn,
        TimeRemainingColumn,
    )
    from rich.table import Column, Table
    from rich.text import Text
    from rich.theme import Theme
    from rich.tree import Tree
except ImportError:  # pragma: no cover
    sys.stderr.write(
        "\n  This tool needs the 'rich' package for its interface.\n"
        "  Install it with:   pip install rich\n\n"
    )
    raise SystemExit(1)

__version__ = "2.1"
APP_NAME = "GBA Mus Ripper"

# =============================================================================
#  EMBEDDED DATA
# =============================================================================

# goldensun_synth.raw (8 KB) — LZMA-compressed and base85-encoded.
# psg_data.raw (2.8 MB) is too large to embed sensibly and is loaded from disk.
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
    """Look for psg_data.raw next to this script, then in the working directory."""
    for base in (Path(__file__).resolve().parent, Path.cwd()):
        candidate = base / "psg_data.raw"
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
WARNINGS: list[str] = []


# =============================================================================
#  USER INTERFACE
# =============================================================================

THEME = Theme(
    {
        "key": "dim",
        "val": "bold white",
        "accent": "bold bright_cyan",
        "pink": "bold magenta",
        "hex": "bright_yellow",
        "ok": "bold green",
        "warn": "bold yellow",
        "err": "bold red",
        "muted": "dim",
        "path": "underline bright_blue",
    }
)

_GRAD_A = (255, 106, 193)  # pink
_GRAD_B = (103, 232, 249)  # cyan


def gradient_text(s: str, c1=_GRAD_A, c2=_GRAD_B) -> Text:
    t = Text()
    n = max(len(s) - 1, 1)
    for i, ch in enumerate(s):
        f = i / n
        r, g, b = (round(lo + (hi - lo) * f) for lo, hi in zip(c1, c2))
        t.append(ch, style=f"bold #{r:02x}{g:02x}{b:02x}")
    return t


def hx(n: int) -> str:
    """Rich-markup hex address."""
    return f"[hex]0x{n:x}[/]"


class UI:
    """All terminal output goes through here. `quiet` silences everything but errors."""

    def __init__(self, quiet: bool = False, no_color: bool = False) -> None:
        self.quiet = quiet
        self.console = Console(theme=THEME, highlight=False, quiet=quiet, no_color=no_color)
        self.err = Console(theme=THEME, stderr=True, highlight=False, no_color=no_color)
        enc = (self.console.encoding or "").lower()
        self.fancy = enc.startswith("utf")
        self.sym = (
            {"ok": "✔", "fail": "✘", "warn": "⚠", "arrow": "›", "note": "♪", "dot": "•", "bullet": "▸"}
            if self.fancy
            else {"ok": "+", "fail": "x", "warn": "!", "arrow": ">", "note": "*", "dot": "-", "bullet": ">"}
        )
        self.box = box.ROUNDED if self.fancy else box.ASCII

    # ---- chrome -----------------------------------------------------------

    def banner(self) -> None:
        title = gradient_text("G B A   M U S   R I P P E R")
        sub = Text(f"Sappy sound engine  {self.sym['arrow']}  MIDI  +  SoundFont 2", style="muted")
        ver = Text(f"v{__version__}", style="muted")
        body = Group(Align.center(title), Align.center(sub), Align.center(ver))
        self.console.print()
        self.console.print(
            Panel(body, box=self.box, border_style="magenta", padding=(1, 6), expand=False),
            justify="center",
        )

    def stage(self, n: int | str, title: str, detail: str = "") -> None:
        t = Text()
        t.append(f" {n} ", style="bold black on magenta")
        t.append(f" {title}", style="bold")
        if detail:
            t.append(f"  {detail}", style="muted")
        self.console.print()
        self.console.print(t)

    def line(self, kind: str, msg: str) -> None:
        style = {"ok": "ok", "fail": "err", "warn": "warn", "info": "accent"}.get(kind, "muted")
        sym = self.sym.get(kind, self.sym["bullet"]) if kind != "info" else self.sym["bullet"]
        self.console.print(f"  [{style}]{sym}[/] {msg}")

    def ok(self, msg: str) -> None:
        self.line("ok", msg)

    def warn(self, msg: str) -> None:
        self.line("warn", msg)

    def info(self, msg: str) -> None:
        self.line("info", msg)

    def hint(self, msg: str) -> None:
        self.console.print(f"    [muted]{msg}[/]")

    def error(self, title: str, detail: str = "", hint: str = "") -> None:
        body = Text()
        if detail:
            body.append(detail)
        if hint:
            body.append(("\n\n" if detail else "") + hint, style="muted")
        self.err.print()
        self.err.print(
            Panel(
                body,
                title=f"[err]{self.sym['fail']} {escape(title)}[/]",
                title_align="left",
                border_style="red",
                box=self.box,
                padding=(1, 2),
                expand=False,
            )
        )

    # ---- widgets ----------------------------------------------------------

    @staticmethod
    def kv(rows: Iterable[tuple[str, object]]) -> Table:
        t = Table.grid(padding=(0, 2))
        t.add_column(style="key", justify="right", no_wrap=True)
        t.add_column(style="val")
        for k, v in rows:
            t.add_row(k, v if isinstance(v, (Text, Table)) else Text.from_markup(str(v)))
        return t

    def panel(self, body, title: str, style: str = "cyan") -> None:
        self.console.print(
            Panel(
                body,
                title=f"[bold]{title}[/]",
                title_align="left",
                border_style=style,
                box=self.box,
                padding=(0, 2),
                expand=False,
            )
        )

    def make_progress(self, with_bar: bool = True) -> Progress:
        cols: list = [
            TextColumn(" "),
            SpinnerColumn("dots", style="magenta", finished_text=f"[ok]{self.sym['ok']}[/]"),
            TextColumn("{task.description}", table_column=Column(min_width=30, no_wrap=True)),
        ]
        if with_bar:
            cols += [
                BarColumn(bar_width=None, complete_style="bright_cyan", finished_style="green", pulse_style="magenta"),
                MofNCompleteColumn(),
                TaskProgressColumn(),
            ]
        cols += [TimeElapsedColumn()]
        if with_bar:
            cols += [TimeRemainingColumn()]
        return Progress(*cols, console=self.console, transient=False, expand=True)

    @contextmanager
    def spinner(self, text: str, done_text: str | None = None) -> Iterator[None]:
        """Indeterminate spinner with elapsed time; leaves a ✔ line behind."""
        with self.make_progress(with_bar=False) as prog:
            task = prog.add_task(text, total=1)
            try:
                yield
            except BaseException:
                prog.remove_task(task)  # don't leave a frozen spinner behind an error
                raise
            prog.update(task, completed=1, description=done_text or text)


# =============================================================================
#  SOUNDFONT 2 TYPES
# =============================================================================


class SampleType(IntEnum):
    UNSIGNED_8 = 0
    SIGNED_8 = 1
    SIGNED_16 = 2
    GAMEBOY_CH3 = 3
    BDPCM = 4


@dataclass(frozen=True)
class RangesType:
    byLo: int
    byHi: int

    def to_u16(self) -> int:
        return (self.byLo & 0xFF) | ((self.byHi & 0xFF) << 8)


class SFSampleLink(IntEnum):
    monoSample = 1
    rightSample = 2
    leftSample = 4
    linkedSample = 8


class SFGenerator(IntEnum):
    _null = 0
    startAddrsOffset = 0
    endAddrsOffset = 1
    startloopAddrsOffset = 2
    endloopAddrsOffset = 3
    startAddrsCoarseOffset = 4
    modLfoToPitch = 5
    vibLfoToPitch = 6
    modEnvToPitch = 7
    initialFilterFc = 8
    initialFilterQ = 9
    modLfoToFilterFc = 10
    modEnvToFilterFc = 11
    endAddrsCoarseOffset = 12
    modLfoToVolume = 13
    chorusEffectsSend = 15
    reverbEffectsSend = 16
    pan = 17
    delayModLFO = 21
    freqModLFO = 22
    delayVibLFO = 23
    freqVibLFO = 24
    delayModEnv = 25
    attackModEnv = 26
    holdModEnv = 27
    decayModEnv = 28
    sustainModEnv = 29
    releaseModEnv = 30
    keynumToModEnvHold = 31
    keynumToModEnvDecay = 32
    delayVolEnv = 33
    attackVolEnv = 34
    holdVolEnv = 35
    decayVolEnv = 36
    sustainVolEnv = 37
    releaseVolEnv = 38
    keynumToVolEnvHold = 39
    keynumToVolEnvDecay = 40
    instrument = 41
    keyRange = 43
    velRange = 44
    startloopAddrsCoarseOffset = 45
    keynum = 46
    velocity = 47
    initialAttenuation = 48
    endloopAddrsCoarseOffset = 50
    coarseTune = 51
    fineTune = 52
    sampleID = 53
    sampleModes = 54
    scaleTuning = 56
    exclusiveClass = 57
    overridingRootKey = 58
    endOper = 60


class SFModulator(IntEnum):
    _null = 0
    none = 0
    noteOnVelocity = 1
    noteOnKey = 2
    polyPressure = 10
    chnPressure = 13
    pitchWheel = 14
    ptchWeelSensivity = 16


class SFTransform(IntEnum):
    _null = 0
    linear = 0
    concave = 1
    convex = 2


# =============================================================================
#  MIDI WRITER (Standard MIDI File, format 0)
# =============================================================================


class MIDIEventType(IntEnum):
    NOTEOFF = 8
    NOTEON = 9
    NOTEAFT = 10
    CONTROLLER = 11
    PCHANGE = 12
    CHNAFT = 13
    PITCHBEND = 14


class MIDI:
    """Builds a Standard MIDI File (Format 0) using an internal tick counter."""

    def __init__(self, delta_time: int = 24) -> None:
        self.delta_time_per_beat: int = delta_time & 0xFFFF
        self.last_rpn_type: list[int] = [-1] * 16
        self.last_nrpn_type: list[int] = [-1] * 16
        self.last_type: list[int] = [-1] * 16
        self.chn_reorder: list[int] = list(range(16))

        self.last_channel: int = -1
        self.last_event_type: MIDIEventType | None = None
        self.time_ctr: int = 0
        self.data: bytearray = bytearray()

    def clock(self) -> None:
        self.time_ctr += 1

    def _add_vlength_code(self, code: int) -> None:
        word1 = code & 0x7F
        word2 = (code >> 7) & 0x7F
        word3 = (code >> 14) & 0x7F
        word4 = (code >> 21) & 0x7F

        if word4 != 0:
            self.data.append(word4 | 0x80)
            self.data.append(word3 | 0x80)
            self.data.append(word2 | 0x80)
        elif word3 != 0:
            self.data.append(word3 | 0x80)
            self.data.append(word2 | 0x80)
        elif word2 != 0:
            self.data.append(word2 | 0x80)
        self.data.append(word1)

    def _add_delta_time(self) -> None:
        self._add_vlength_code(self.time_ctr)
        self.time_ctr = 0

    def _add_event(self, event_type: MIDIEventType, chn: int, param1: int, param2: int | None = None) -> None:
        self._add_delta_time()
        if chn != self.last_channel or event_type != self.last_event_type:
            self.last_channel = chn
            self.last_event_type = event_type
            self.data.append((int(event_type) << 4) | (self.chn_reorder[chn] & 0x0F))
        self.data.append(param1 & 0xFF)
        if param2 is not None:
            self.data.append(param2 & 0xFF)

    def add_note_on(self, chn: int, key: int, vel: int) -> None:
        self._add_event(MIDIEventType.NOTEON, chn, key, vel)

    def add_note_off(self, chn: int, key: int, vel: int) -> None:
        self._add_event(MIDIEventType.NOTEOFF, chn, key, vel)

    def add_controller(self, chn: int, ctrl: int, value: int) -> None:
        self._add_event(MIDIEventType.CONTROLLER, chn, ctrl, value)

    def add_chanaft(self, chn: int, value: int) -> None:
        self._add_event(MIDIEventType.CHNAFT, chn, value)

    def add_pchange(self, chn: int, number: int) -> None:
        self._add_event(MIDIEventType.PCHANGE, chn, number)

    def add_pitch_bend(self, chn: int, value: int, msb_only: bool = False) -> None:
        if msb_only:
            self._add_event(MIDIEventType.PITCHBEND, chn, 0, value & 0x7F)
        else:
            lo = value & 0x7F
            hi = (value >> 7) & 0x7F
            self._add_event(MIDIEventType.PITCHBEND, chn, lo, hi)

    def add_rpn(self, chn: int, rpn_type: int, value: int, msb_only: bool = False) -> None:
        if msb_only:
            value = (value & 0xFF) << 7
        if self.last_rpn_type[chn] != rpn_type or self.last_type[chn] != 0:
            self.last_rpn_type[chn] = rpn_type
            self.last_type[chn] = 0
            self._add_event(MIDIEventType.CONTROLLER, chn, 101, (rpn_type >> 7) & 0x7F)
            self._add_event(MIDIEventType.CONTROLLER, chn, 100, rpn_type & 0x7F)
        self._add_event(MIDIEventType.CONTROLLER, chn, 6, (value >> 7) & 0x7F)
        if (value & 0x7F) != 0:
            self._add_event(MIDIEventType.CONTROLLER, chn, 38, value & 0x7F)

    def add_nrpn(self, chn: int, nrpn_type: int, value: int, msb_only: bool = False) -> None:
        if msb_only:
            value = (value & 0xFF) << 7
        if self.last_nrpn_type[chn] != nrpn_type or self.last_type[chn] != 1:
            self.last_nrpn_type[chn] = nrpn_type
            self.last_type[chn] = 1
            self._add_event(MIDIEventType.CONTROLLER, chn, 99, (nrpn_type >> 7) & 0x7F)
            self._add_event(MIDIEventType.CONTROLLER, chn, 98, nrpn_type & 0x7F)
        self._add_event(MIDIEventType.CONTROLLER, chn, 6, (value >> 7) & 0x7F)
        if (value & 0x7F) != 0:
            self._add_event(MIDIEventType.CONTROLLER, chn, 38, value & 0x7F)

    def add_marker(self, text: str) -> None:
        self._add_delta_time()
        raw = text.encode("ascii", errors="replace")
        self.data.append(0xFF)
        self.data.append(0x06)
        self._add_vlength_code(len(raw))
        self.data.extend(raw)

    def add_sysex(self, sysex_data: bytes | bytearray) -> None:
        self._add_delta_time()
        self.data.append(0xF0)
        self._add_vlength_code(len(sysex_data) + 1)
        self.data.extend(sysex_data)
        self.data.append(0xF7)

    def add_tempo(self, tempo: float) -> None:
        t = int(60_000_000.0 / tempo)
        self._add_delta_time()
        self.data.append(0xFF)
        self.data.append(0x51)
        self.data.append(0x03)
        self.data.append((t >> 16) & 0xFF)
        self.data.append((t >> 8) & 0xFF)
        self.data.append(t & 0xFF)

    def to_bytes(self) -> bytes:
        track_body = bytearray(self.data)
        track_body.extend(b"\x00\xFF\x2F\x00")
        mthd = struct.pack(">4sIHHH", b"MThd", 6, 0, 1, self.delta_time_per_beat)
        mtrk = struct.pack(">4sI", b"MTrk", len(track_body)) + bytes(track_body)
        return mthd + mtrk

    def write(self, out: str | Path | BinaryIO) -> int:
        payload = self.to_bytes()
        if isinstance(out, (str, Path)):
            Path(out).write_bytes(payload)
        else:
            out.write(payload)
        return len(payload)


# =============================================================================
#  SOUNDFONT 2 BUILDER
# =============================================================================


def _pack_name20(name: str) -> bytes:
    raw = name.encode("ascii", errors="replace")[:20]
    return raw.ljust(20, b"\x00")


def _signed_i8(val: int) -> int:
    val &= 0xFF
    return val - 256 if val >= 128 else val


@dataclass
class _SampleEntry:
    source: bytes | bytearray | memoryview
    sample_type: SampleType
    pointer: int
    size: int
    loop_flag: bool
    loop_pos: int


@dataclass
class _PresetHeader:
    name: str
    patch: int
    bank: int
    preset_bag_ndx: int

    def pack(self) -> bytes:
        return struct.pack(
            "<20sHHHIII",
            _pack_name20(self.name),
            self.patch & 0xFFFF,
            self.bank & 0xFFFF,
            self.preset_bag_ndx & 0xFFFF,
            0,
            0,
            0,
        )


@dataclass
class _Bag:
    gen_ndx: int
    mod_ndx: int

    def pack(self) -> bytes:
        return struct.pack("<HH", self.gen_ndx & 0xFFFF, self.mod_ndx & 0xFFFF)


@dataclass
class _ModList:
    src_oper: SFModulator = SFModulator._null
    dest_oper: SFGenerator = SFGenerator._null
    mod_amount: int = 0
    amt_src_oper: SFModulator = SFModulator._null
    trans_oper: SFTransform = SFTransform._null

    def pack(self) -> bytes:
        return struct.pack(
            "<HHhHH",
            int(self.src_oper),
            int(self.dest_oper),
            self.mod_amount,
            int(self.amt_src_oper),
            int(self.trans_oper),
        )


@dataclass
class _GenList:
    gen_oper: SFGenerator = SFGenerator._null
    gen_amount: int = 0

    def pack(self) -> bytes:
        return struct.pack("<HH", int(self.gen_oper), self.gen_amount & 0xFFFF)


@dataclass
class _Inst:
    name: str
    inst_bag_ndx: int

    def pack(self) -> bytes:
        return struct.pack("<20sH", _pack_name20(self.name), self.inst_bag_ndx & 0xFFFF)


@dataclass
class _SampleHeader:
    name: str
    start: int
    end: int
    start_loop: int
    end_loop: int
    sample_rate: int
    original_pitch: int
    pitch_correction: int
    sample_link: int = 0
    sample_type: SFSampleLink = SFSampleLink.monoSample

    def pack(self) -> bytes:
        return struct.pack(
            "<20sIIIIIbbHH",
            _pack_name20(self.name),
            self.start & 0xFFFFFFFF,
            self.end & 0xFFFFFFFF,
            self.start_loop & 0xFFFFFFFF,
            self.end_loop & 0xFFFFFFFF,
            self.sample_rate & 0xFFFFFFFF,
            _signed_i8(self.original_pitch),
            _signed_i8(self.pitch_correction),
            self.sample_link & 0xFFFF,
            int(self.sample_type),
        )


class SF2:
    """SoundFont 2.1 file assembler."""

    _GB3_CONV_TBL = (
        -0x4000, -0x3800, -0x3000, -0x2800, -0x2000, -0x1800, -0x0100, -0x0800,
        0x0000, 0x0800, 0x1000, 0x1800, 0x2000, 0x2800, 0x3000, 0x3800,
    )

    _BDPCM_DELTA_LUT = (
        0, 1, 4, 9, 16, 25, 36, 49, -64, -49, -36, -25, -16, -9, -4, -1
    )

    def __init__(self, sample_rate: int = 22050) -> None:
        self.default_sample_rate: int = sample_rate
        self._smpl_entries: list[_SampleEntry] = []
        self._smpl_size: int = 0

        self._phdr: list[_PresetHeader] = []
        self._pbag: list[_Bag] = []
        self._pmod: list[_ModList] = []
        self._pgen: list[_GenList] = []

        self._inst: list[_Inst] = []
        self._ibag: list[_Bag] = []
        self._imod: list[_ModList] = []
        self._igen: list[_GenList] = []

        self._shdr: list[_SampleHeader] = []

    @property
    def preset_count(self) -> int:
        return len(self._phdr)

    @property
    def instrument_count(self) -> int:
        return len(self._inst)

    @property
    def sample_count(self) -> int:
        return len(self._smpl_entries)

    def get_ibag_size(self) -> int:
        return len(self._ibag)

    def get_igen_size(self) -> int:
        return len(self._igen)

    def get_imod_size(self) -> int:
        return len(self._imod)

    def get_pbag_size(self) -> int:
        return len(self._pbag)

    def get_pgen_size(self) -> int:
        return len(self._pgen)

    def get_pmod_size(self) -> int:
        return len(self._pmod)

    def add_new_preset(self, name: str, patch: int, bank: int) -> None:
        self._phdr.append(_PresetHeader(name, patch, bank, self.get_pbag_size()))

    def add_new_instrument(self, name: str) -> None:
        self._inst.append(_Inst(name, self.get_ibag_size()))

    def add_new_inst_bag(self) -> None:
        self._ibag.append(_Bag(self.get_igen_size(), self.get_imod_size()))

    def add_new_preset_bag(self) -> None:
        self._pbag.append(_Bag(self.get_pgen_size(), self.get_pmod_size()))

    def add_new_preset_modulator(self) -> None:
        self._pmod.append(_ModList())

    def add_new_preset_generator(
        self,
        operation: SFGenerator = SFGenerator._null,
        value: int = 0,
        hi: int | None = None,
    ) -> None:
        amount = RangesType(value, hi).to_u16() if hi is not None else (value & 0xFFFF)
        self._pgen.append(_GenList(operation, amount))

    def add_new_inst_modulator(self) -> None:
        self._imod.append(_ModList())

    def add_new_inst_generator(
        self,
        operation: SFGenerator = SFGenerator._null,
        value: int = 0,
        hi: int | None = None,
    ) -> None:
        amount = RangesType(value, hi).to_u16() if hi is not None else (value & 0xFFFF)
        self._igen.append(_GenList(operation, amount))

    def add_new_sample_header(
        self,
        name: str,
        start: int,
        end: int,
        start_loop: int,
        end_loop: int,
        sample_rate: int,
        original_pitch: int,
        pitch_correction: int,
    ) -> None:
        self._shdr.append(
            _SampleHeader(
                name=name,
                start=start,
                end=end,
                start_loop=start_loop,
                end_loop=end_loop,
                sample_rate=sample_rate,
                original_pitch=original_pitch,
                pitch_correction=pitch_correction,
            )
        )

    def add_new_sample(
        self,
        source: bytes | bytearray | memoryview,
        sample_type: SampleType,
        name: str,
        pointer: int,
        size: int,
        loop_flag: bool,
        loop_pos: int,
        original_pitch: int,
        pitch_correction: int,
        sample_rate: int | None = None,
    ) -> None:
        if sample_rate is None:
            sample_rate = self.default_sample_rate

        dir_offset = self._smpl_size >> 1
        if loop_flag:
            self._smpl_size += (size + 8 + 46) * 2
            dir_end = dir_offset + size + 8
            dir_loop_end = dir_offset + size
            dir_loop_start = dir_offset + loop_pos
        else:
            self._smpl_size += (size + 46) * 2
            dir_end = dir_offset + size
            dir_loop_end = 0
            dir_loop_start = 0

        self._smpl_entries.append(
            _SampleEntry(
                source=source,
                sample_type=sample_type,
                pointer=pointer,
                size=size,
                loop_flag=loop_flag,
                loop_pos=loop_pos,
            )
        )

        self.add_new_sample_header(
            name, dir_offset, dir_end, dir_loop_start, dir_loop_end, sample_rate, original_pitch, pitch_correction
        )

    def _add_terminals(self) -> None:
        self.add_new_sample_header("EOS", 0, 0, 0, 0, 0, 0, 0)
        self.add_new_instrument("EOI")
        self.add_new_inst_bag()
        self.add_new_inst_generator()
        self.add_new_inst_modulator()
        self.add_new_preset("EOP", 255, 255)
        self.add_new_preset_bag()
        self.add_new_preset_generator()
        self.add_new_preset_modulator()

    def _decode_sample_pcm16(self, entry: _SampleEntry) -> list[int]:
        src = entry.source
        ptr = entry.pointer
        size = entry.size
        outbuf = [0] * size

        if entry.sample_type == SampleType.UNSIGNED_8:
            chunk = src[ptr : ptr + size]
            for j, b in enumerate(chunk):
                outbuf[j] = ((b - 0x80) << 8)
        elif entry.sample_type == SampleType.SIGNED_8:
            chunk = src[ptr : ptr + size]
            for j, b in enumerate(chunk):
                sb = b - 256 if b >= 128 else b
                outbuf[j] = sb << 8
        elif entry.sample_type == SampleType.SIGNED_16:
            avail = min(size, max(0, (len(src) - ptr) // 2))
            if avail > 0:
                unpacked = struct.unpack_from(f"<{avail}h", src, ptr)
                outbuf[:avail] = unpacked
        elif entry.sample_type == SampleType.GAMEBOY_CH3:
            num_of_repts = size // 32
            data = src[ptr : ptr + 16]
            idx = 0
            for j in range(16):
                b = data[j] if j < len(data) else 0
                hi_val = self._GB3_CONV_TBL[b >> 4]
                lo_val = self._GB3_CONV_TBL[b & 0x0F]
                for _ in range(num_of_repts):
                    if idx < size:
                        outbuf[idx] = hi_val
                        idx += 1
                for _ in range(num_of_repts):
                    if idx < size:
                        outbuf[idx] = lo_val
                        idx += 1
        elif entry.sample_type == SampleType.BDPCM:
            nblocks = size // 64
            for block in range(nblocks):
                blk_off = ptr + block * 33
                if blk_off + 33 > len(src):
                    break
                b0 = src[blk_off]
                sample = b0 - 256 if b0 >= 128 else b0
                outbuf[64 * block] = sample << 8
                sample = _signed_i8(sample + self._BDPCM_DELTA_LUT[src[blk_off + 1] & 0x0F])
                outbuf[64 * block + 1] = sample << 8
                for j in range(1, 32):
                    d = src[blk_off + j + 1]
                    sample = _signed_i8(sample + self._BDPCM_DELTA_LUT[d >> 4])
                    outbuf[64 * block + 2 * j] = sample << 8
                    sample = _signed_i8(sample + self._BDPCM_DELTA_LUT[d & 0x0F])
                    outbuf[64 * block + 2 * j + 1] = sample << 8

        return outbuf

    @staticmethod
    def _subchunk(tag: bytes, payload: bytes) -> bytes:
        return struct.pack("<4sI", tag, len(payload)) + payload

    def to_bytes(self) -> bytes:
        self._add_terminals()

        def str_subchunk(tag: bytes, text: str) -> bytes:
            raw = text.encode("ascii", errors="replace") + b"\x00"
            return self._subchunk(tag, raw)

        info_body = (
            b"INFO"
            + self._subchunk(b"ifil", struct.pack("<HH", 2, 1))
            + str_subchunk(b"isng", "EMU8000")
            + str_subchunk(b"INAM", "Unnamed")
            + str_subchunk(b"IENG", "Nintendo Game Boy Advance SoundFont")
            + str_subchunk(b"ICOP", "Ripped with SF2Ripper v0.0 (c) 2012 by Bregalad")
        )
        info_list = self._subchunk(b"LIST", info_body)

        smpl_bytes = bytearray()
        for entry in self._smpl_entries:
            pcm = self._decode_sample_pcm16(entry)
            clamped = [max(-32768, min(32767, v)) for v in pcm]
            smpl_bytes.extend(struct.pack(f"<{len(clamped)}h", *clamped))
            if entry.loop_flag:
                loop_slice = clamped[entry.loop_pos : entry.loop_pos + 8]
                if len(loop_slice) < 8:
                    loop_slice.extend([0] * (8 - len(loop_slice)))
                smpl_bytes.extend(struct.pack("<8h", *loop_slice))
            smpl_bytes.extend(b"\x00" * (2 * 46))

        sdta_body = b"sdta" + self._subchunk(b"smpl", bytes(smpl_bytes))
        sdta_list = self._subchunk(b"LIST", sdta_body)

        pdta_body = (
            b"pdta"
            + self._subchunk(b"phdr", b"".join(x.pack() for x in self._phdr))
            + self._subchunk(b"pbag", b"".join(x.pack() for x in self._pbag))
            + self._subchunk(b"pmod", b"".join(x.pack() for x in self._pmod))
            + self._subchunk(b"pgen", b"".join(x.pack() for x in self._pgen))
            + self._subchunk(b"inst", b"".join(x.pack() for x in self._inst))
            + self._subchunk(b"ibag", b"".join(x.pack() for x in self._ibag))
            + self._subchunk(b"imod", b"".join(x.pack() for x in self._imod))
            + self._subchunk(b"igen", b"".join(x.pack() for x in self._igen))
            + self._subchunk(b"shdr", b"".join(x.pack() for x in self._shdr))
        )
        pdta_list = self._subchunk(b"LIST", pdta_body)

        riff_payload = b"sfbk" + info_list + sdta_list + pdta_list
        return struct.pack("<4sI", b"RIFF", len(riff_payload)) + riff_payload

    def write(self, outfile: str | Path | BinaryIO) -> int:
        payload = self.to_bytes()
        if isinstance(outfile, (str, Path)):
            Path(outfile).write_bytes(payload)
        else:
            outfile.write(payload)
        return len(payload)


# =============================================================================
#  GBA SAMPLES  (ROM samples  ->  SoundFont samples)
# =============================================================================


class GBASamples:
    """Deals with internal representation of GBA samples and converts them to SF2 samples."""

    def __init__(
        self,
        sf2: SF2,
        rom_data: bytes,
        psg_data: bytes | None = None,
        goldensun_synth: bytes | None = None,
    ) -> None:
        self.samples_list: list[int] = []
        self.sf2 = sf2
        self.rom_data = rom_data
        self.psg_data = psg_data
        self.goldensun_synth = goldensun_synth

    def build_sample(self, pointer: int) -> int:
        for i in range(len(self.samples_list) - 1, -1, -1):
            if self.samples_list[i] == pointer:
                return i

        if pointer < 0 or pointer + 16 > len(self.rom_data):
            raise ValueError("Invalid sample pointer")

        loop, pitch, loop_pos, length = struct.unpack_from("<IIII", self.rom_data, pointer)

        bdpcm_en = False
        if loop == 0x40000000:
            loop_en = True
        elif loop == 0x00000000:
            loop_en = False
        elif loop == 0x1:
            bdpcm_en = True
            loop_en = False
        else:
            raise ValueError("Invalid sample loop flag")

        if pitch == 0:
            raise ValueError("Invalid sample pitch")

        delta_note = 12.0 * math.log2(self.sf2.default_sample_rate * 1024.0 / pitch)
        int_delta_note = round(delta_note)
        pitch_correction = int((int_delta_note - delta_note) * 100)
        original_pitch = 60 + int(int_delta_note)

        # Detect Golden Sun synth samples
        if self.goldensun_synth is not None and length == 0 and loop_pos == 0:
            if pointer + 20 > len(self.rom_data):
                raise ValueError("Truncated Golden Sun synth header")
            if self.rom_data[pointer + 16] != 0x80:
                raise ValueError("Invalid Golden Sun synth marker")
            synth_type = self.rom_data[pointer + 17]
            if synth_type == 0:
                name = "Square @0x" + hex_str(pointer)
                duty_cycle = self.rom_data[pointer + 18]
                change_speed = self.rom_data[pointer + 19]
                if change_speed == 0:
                    base_pointer = 128 + 64 * (duty_cycle >> 2)
                    self.sf2.add_new_sample(
                        self.goldensun_synth, SampleType.UNSIGNED_8, name,
                        base_pointer, 64, True, 0, original_pitch, pitch_correction,
                    )
                else:
                    self.sf2.add_new_sample(
                        self.goldensun_synth, SampleType.UNSIGNED_8, name,
                        128, 8192, True, 0, original_pitch, pitch_correction,
                    )
            elif synth_type == 1:
                name = "Saw @0x" + hex_str(pointer)
                self.sf2.add_new_sample(
                    self.goldensun_synth, SampleType.UNSIGNED_8, name,
                    0, 64, True, 0, original_pitch, pitch_correction,
                )
            elif synth_type == 2:
                name = "Triangle @0x" + hex_str(pointer)
                self.sf2.add_new_sample(
                    self.goldensun_synth, SampleType.UNSIGNED_8, name,
                    64, 64, True, 0, original_pitch, pitch_correction,
                )
            else:
                raise ValueError("Unsupported Golden Sun synth type")
        else:
            if length < 16 or length > 0x3FFFFF:
                raise ValueError("Sample length out of range")
            if loop_pos > length - 8:
                WARNINGS.append(f"Illegal loop point in sample @0x{hex_str(pointer)} (reset to 0)")
                loop_pos = 0

            name = ("BDPCM @0x" if bdpcm_en else "Sample @0x") + hex_str(pointer)
            self.sf2.add_new_sample(
                self.rom_data,
                SampleType.BDPCM if bdpcm_en else SampleType.SIGNED_8,
                name,
                pointer + 16,
                length,
                loop_en,
                loop_pos,
                original_pitch,
                pitch_correction,
            )

        self.samples_list.append(pointer)
        return len(self.samples_list) - 1

    def build_gb3_samples(self, pointer: int) -> int:
        for i in range(len(self.samples_list) - 1, -1, -1):
            if self.samples_list[i] == pointer:
                return i

        name = "GB3 @0x" + hex_str(pointer)
        self.sf2.add_new_sample(self.rom_data, SampleType.GAMEBOY_CH3, name + "A", pointer, 256, True, 0, 53, 24, 22050)
        self.sf2.add_new_sample(self.rom_data, SampleType.GAMEBOY_CH3, name + "B", pointer, 128, True, 0, 65, 24, 22050)
        self.sf2.add_new_sample(self.rom_data, SampleType.GAMEBOY_CH3, name + "C", pointer, 64, True, 0, 77, 24, 22050)
        self.sf2.add_new_sample(self.rom_data, SampleType.GAMEBOY_CH3, name + "D", pointer, 32, True, 0, 89, 24, 22050)

        for _ in range(4):
            self.samples_list.append(pointer)
        return len(self.samples_list) - 1

    def build_pulse_samples(self, duty_cycle: int) -> int:
        if self.psg_data is None:
            raise RuntimeError("psg_data.raw is required for pulse samples")

        for i in range(len(self.samples_list) - 1, -1, -1):
            if self.samples_list[i] == duty_cycle:
                return i

        if duty_cycle == 0:
            name = "square 12.5%"
        elif duty_cycle == 2:
            name = "square 50%"
        else:
            name = "square 25%"

        pointer_tbl = (
            (0x0000, 0x2166, 0x3C88, 0x4BD2, 0x698A),
            (0x7798, 0x903E, 0xA15E, 0xB12C, 0xBF4A),
            (0xC958, 0xE200, 0xF4EC, 0x10534, 0x11360),
        )
        size_tbl = (
            (0x10B3, 0xD91, 0x7A5, 0xDEC, 0x707),
            (0xC53, 0x890, 0x7E7, 0x70F, 0x507),
            (0xC54, 0x976, 0x824, 0x716, 0x36B),
        )
        loop_size = (689, 344, 172, 86, 43)

        for i in range(5):
            sz = size_tbl[duty_cycle][i]
            self.sf2.add_new_sample(
                self.psg_data,
                SampleType.SIGNED_16,
                name + chr(ord("A") + i),
                pointer_tbl[duty_cycle][i],
                sz,
                True,
                sz - loop_size[i],
                36 + 12 * i,
                38,
                44100,
            )
            self.samples_list.append(duty_cycle)

        return len(self.samples_list) - 1

    def build_noise_sample(self, metallic: bool, key: int) -> int:
        if self.psg_data is None:
            raise RuntimeError("psg_data.raw is required for noise samples")

        if key < 42:
            key = 42
        if key > 77:
            key = 76

        num = (3 + (key - 42)) if metallic else (80 + (key - 42))
        for i in range(len(self.samples_list) - 1, -1, -1):
            if self.samples_list[i] == num:
                return i

        name = f"Noise {'metallic ' if metallic else 'normal '}{key}"

        pointer_tbl = (
            72246, 160446, 248646, 336846, 425046, 513246, 601446, 689646, 777846,
            866046, 954246, 1042446, 1130646, 1218846, 1307046, 1395246, 1483446, 1571646, 1659846,
            1748046, 1836246, 1924446, 2012646, 2100846, 2189046, 2277246, 2387493, 2475690, 2552863,
            2619011, 2674134, 2718233, 2756819, 2789893, 2817455, 2839504, 2856041, 2867066, 2872578,
        )
        normal_len_tbl = (
            88200, 88200, 88200, 88200, 88200, 88200, 88200, 88200, 88200, 88200,
            88200, 88200, 88200, 88200, 88200, 88200, 88200, 88200, 88200, 88200, 88200, 88200, 88200,
            88200, 88200, 110247, 88197, 77173, 66148, 55123, 44099, 38586, 33074, 27562, 22049, 16537,
            11025, 5512, 2756,
        )
        metallic_len_tbl = (
            43755, 38286, 32817, 27347, 21878, 19143, 16408, 13674, 10939, 9572,
            8204, 6837, 5469, 4786, 4102, 3418, 2735, 2393, 2051, 1709, 1367, 1196, 1026, 855, 684,
            598, 513, 427, 342, 299, 256, 214, 171, 150, 128, 107, 85, 64,
        )

        idx = key - 42
        self.sf2.add_new_sample(
            self.psg_data,
            SampleType.UNSIGNED_8,
            name,
            pointer_tbl[idx],
            metallic_len_tbl[idx] if metallic else normal_len_tbl[idx],
            True,
            0,
            key,
            0,
            44100,
        )
        self.samples_list.append(num)
        return len(self.samples_list) - 1


# =============================================================================
#  GBA INSTRUMENTS  (ROM voicegroups  ->  SoundFont instruments)
# =============================================================================


@dataclass(frozen=True)
class InstData:
    word0: int
    word1: int
    word2: int


class GBAInstr:
    """Deals with internal representation of GBA instruments and converts them to SF2 instruments."""

    def __init__(
        self,
        sf2: SF2,
        rom_data: bytes,
        psg_data: bytes | None = None,
        goldensun_synth: bytes | None = None,
    ) -> None:
        self.cur_inst_index: int = 0
        self.inst_map: dict[InstData, int] = {}
        self.sf2 = sf2
        self.rom_data = rom_data
        self.samples = GBASamples(sf2, rom_data, psg_data=psg_data, goldensun_synth=goldensun_synth)

    def _generate_adsr_generators(self, adsr: int) -> None:
        attack = adsr & 0xFF
        decay = (adsr >> 8) & 0xFF
        sustain = (adsr >> 16) & 0xFF
        release = (adsr >> 24) & 0xFF

        if attack != 0xFF and attack != 0:
            att_time = (256.0 / 60.0) / attack
            att = int(1200.0 * math.log2(att_time)) & 0xFFFF
            self.sf2.add_new_inst_generator(SFGenerator.attackVolEnv, att)

        if sustain != 0xFF:
            sus = int(100.0 * math.log(256.0 / sustain)) & 0xFFFF if sustain != 0 else 1000
            self.sf2.add_new_inst_generator(SFGenerator.sustainVolEnv, sus)

            if 0 < decay < 256:
                dec_time = (math.log(256.0) / (math.log(256.0) - math.log(decay))) / 60.0
                dec_time *= 10.0 / math.log(256.0)
                dec = int(1200.0 * math.log2(dec_time)) & 0xFFFF
                self.sf2.add_new_inst_generator(SFGenerator.decayVolEnv, dec)

        if release != 0x00 and release < 256:
            rel_time = (math.log(256.0) / (math.log(256.0) - math.log(release))) / 60.0
            rel = int(1200.0 * math.log2(rel_time)) & 0xFFFF
            self.sf2.add_new_inst_generator(SFGenerator.releaseVolEnv, rel)

    def _generate_psg_adsr_generators(self, adsr: int) -> None:
        attack = adsr & 0xFF
        decay = (adsr >> 8) & 0xFF
        sustain = (adsr >> 16) & 0xFF
        release = (adsr >> 24) & 0xFF

        if attack > 15 or decay > 15 or sustain > 15 or release > 15:
            raise ValueError("Invalid PSG ADSR parameters")

        if attack != 0:
            att = int(1200.0 * math.log2(attack / 5.0)) & 0xFFFF
            self.sf2.add_new_inst_generator(SFGenerator.attackVolEnv, att)

        if sustain != 15:
            sus = int(100.0 * math.log(15.0 / sustain)) & 0xFFFF if sustain != 0 else 1000
            self.sf2.add_new_inst_generator(SFGenerator.sustainVolEnv, sus)
            dec = int(1200.0 * math.log2((decay / 5.0) + 1.0)) & 0xFFFF
            self.sf2.add_new_inst_generator(SFGenerator.decayVolEnv, dec)

        if release != 0:
            rel = int(1200.0 * math.log2(release / 5.0)) & 0xFFFF
            self.sf2.add_new_inst_generator(SFGenerator.releaseVolEnv, rel)

    def build_sampled_instrument(self, inst: InstData) -> int:
        if inst in self.inst_map:
            return self.inst_map[inst]

        no_scale = (inst.word0 & 0xFF) == 0x08
        sample_pointer = inst.word1 & 0x3FFFFFF

        if (sample_pointer | 3) >= len(self.rom_data):
            raise ValueError("Sample pointer out of ROM bounds")
        loop_flag = self.rom_data[sample_pointer | 3] == 0x40

        sample_index = self.samples.build_sample(sample_pointer)
        self.sf2.add_new_instrument("sample @0x" + hex_str(sample_pointer))
        self.sf2.add_new_inst_bag()

        if no_scale:
            self.sf2.add_new_inst_generator(SFGenerator.scaleTuning, 0)

        self._generate_adsr_generators(inst.word2)
        self.sf2.add_new_inst_generator(SFGenerator.sampleModes, 1 if loop_flag else 0)
        self.sf2.add_new_inst_generator(SFGenerator.sampleID, sample_index)

        self.inst_map[inst] = self.cur_inst_index
        self.cur_inst_index += 1
        return self.cur_inst_index - 1

    def build_every_keysplit_instrument(self, inst: InstData) -> int:
        if inst in self.inst_map:
            return self.inst_map[inst]

        baseaddress = inst.word1 & 0x3FFFFFF
        self.sf2.add_new_instrument("EveryKeySplit @0x" + hex_str(baseaddress))

        for key in range(128):
            try:
                entry_off = baseaddress + 12 * key
                if entry_off + 12 > len(self.rom_data):
                    continue

                instr_type, keynum, _unused, panning, main_word, adsr = struct.unpack_from(
                    "<BBBBII", self.rom_data, entry_off
                )
                no_scale = False
                loop_flag = True
                t_low = instr_type & 0x0F

                if t_low in (0, 8):
                    if t_low == 8:
                        no_scale = True
                    sample_pointer = main_word & 0x3FFFFFF
                    if (sample_pointer | 3) >= len(self.rom_data) or sample_pointer + 8 > len(self.rom_data):
                        continue
                    loop_flag = self.rom_data[sample_pointer | 3] == 0x40
                    pitch = struct.unpack_from("<I", self.rom_data, sample_pointer + 4)[0]
                    if pitch == 0:
                        continue

                    sample_index = self.samples.build_sample(sample_pointer)
                    self.sf2.add_new_inst_bag()
                    self._generate_adsr_generators(adsr)
                    if no_scale:
                        self.sf2.add_new_inst_generator(SFGenerator.scaleTuning, 0)

                    delta_note = 12.0 * math.log2(self.sf2.default_sample_rate * 1024.0 / pitch)
                    rootkey = 60 + int(round(delta_note))
                    self.sf2.add_new_inst_generator(SFGenerator.overridingRootKey, (rootkey - keynum + key) & 0xFFFF)
                    self.sf2.add_new_inst_generator(SFGenerator.keyRange, key, key)

                elif t_low in (4, 12):
                    if main_word == 0x1000000:
                        metal_flag = True
                    elif main_word == 0:
                        metal_flag = False
                    else:
                        continue

                    sample_index = self.samples.build_noise_sample(metal_flag, keynum)
                    self.sf2.add_new_inst_bag()
                    self._generate_psg_adsr_generators(adsr)
                    self.sf2.add_new_inst_generator(SFGenerator.overridingRootKey, key)
                    self.sf2.add_new_inst_generator(SFGenerator.keyRange, key, key)
                else:
                    continue

                if panning != 0:
                    pan_val = int((panning - 192) * (500.0 / 128.0)) & 0xFFFF
                    self.sf2.add_new_inst_generator(SFGenerator.pan, pan_val)
                self.sf2.add_new_inst_generator(SFGenerator.sampleModes, 1 if loop_flag else 0)
                self.sf2.add_new_inst_generator(SFGenerator.sampleID, sample_index)
            except Exception:
                pass

        self.inst_map[inst] = self.cur_inst_index
        self.cur_inst_index += 1
        return self.cur_inst_index - 1

    def build_keysplit_instrument(self, inst: InstData) -> int:
        if inst in self.inst_map:
            return self.inst_map[inst]

        base_pointer = inst.word1 & 0x3FFFFFF
        key_table = inst.word2 & 0x3FFFFFF

        if key_table + 128 > len(self.rom_data):
            raise ValueError("Key table out of ROM bounds")

        split_list: list[int] = []
        index_list: list[int] = []
        prev_index = -1

        self.sf2.add_new_instrument("0x" + hex_str(base_pointer) + " key split")

        for key in range(128):
            index = self.rom_data[key_table + key]
            if prev_index != index:
                split_list.append(key)
                index_list.append(index)
                prev_index = index
        split_list.append(0x80)

        for i, sub_idx in enumerate(index_list):
            try:
                entry_off = base_pointer + 12 * sub_idx
                if entry_off + 12 > len(self.rom_data):
                    continue
                inst_type, _keynum, _unused, _panning, sample_pointer, adsr = struct.unpack_from(
                    "<BBBBII", self.rom_data, entry_off
                )
                no_scale = inst_type == 8
                sample_pointer &= 0x3FFFFFF

                if (inst_type & 0x07) != 0 or (sample_pointer | 3) >= len(self.rom_data):
                    continue
                loop_flag = self.rom_data[sample_pointer | 3] == 0x40
                sample_index = self.samples.build_sample(sample_pointer)

                self.sf2.add_new_inst_bag()
                if no_scale:
                    self.sf2.add_new_inst_generator(SFGenerator.scaleTuning, 0)
                self._generate_adsr_generators(adsr)
                self.sf2.add_new_inst_generator(SFGenerator.keyRange, split_list[i], split_list[i + 1] - 1)
                self.sf2.add_new_inst_generator(SFGenerator.sampleModes, 1 if loop_flag else 0)
                self.sf2.add_new_inst_generator(SFGenerator.sampleID, sample_index)
            except Exception:
                pass

        self.inst_map[inst] = self.cur_inst_index
        self.cur_inst_index += 1
        return self.cur_inst_index - 1

    def build_gb3_instrument(self, inst: InstData) -> int:
        if inst in self.inst_map:
            return self.inst_map[inst]

        sample_pointer = inst.word1 & 0x3FFFFFF
        if sample_pointer + 16 > len(self.rom_data):
            raise ValueError("GB3 waveform pointer out of bounds")

        sample = self.samples.build_gb3_samples(sample_pointer)
        self.sf2.add_new_instrument("GB3 @0x" + hex_str(sample_pointer))

        self.sf2.add_new_inst_bag()
        self._generate_psg_adsr_generators(inst.word2)

        for lo, hi, sid in ((0, 52, sample - 3), (53, 64, sample - 2), (65, 76, sample - 1), (77, 127, sample)):
            self.sf2.add_new_inst_bag()
            self.sf2.add_new_inst_generator(SFGenerator.keyRange, lo, hi)
            self.sf2.add_new_inst_generator(SFGenerator.sampleModes, 1)
            self.sf2.add_new_inst_generator(SFGenerator.sampleID, sid)

        self.inst_map[inst] = self.cur_inst_index
        self.cur_inst_index += 1
        return self.cur_inst_index - 1

    def build_pulse_instrument(self, inst: InstData) -> int:
        if inst in self.inst_map:
            return self.inst_map[inst]

        duty_cycle = 1 if inst.word1 == 3 else inst.word1
        if duty_cycle > 3:
            raise ValueError("Invalid pulse duty cycle")

        sample = self.samples.build_pulse_samples(duty_cycle)
        self.sf2.add_new_instrument(f"pulse {duty_cycle}")

        self.sf2.add_new_inst_bag()
        self._generate_psg_adsr_generators(inst.word2)

        ranges = (
            (0, 45, sample - 4),
            (46, 57, sample - 3),
            (58, 69, sample - 2),
            (70, 81, sample - 1),
            (82, 127, sample),
        )
        for lo, hi, sid in ranges:
            self.sf2.add_new_inst_bag()
            self.sf2.add_new_inst_generator(SFGenerator.keyRange, lo, hi)
            self.sf2.add_new_inst_generator(SFGenerator.sampleModes, 1)
            self.sf2.add_new_inst_generator(SFGenerator.sampleID, sid)

        self.inst_map[inst] = self.cur_inst_index
        self.cur_inst_index += 1
        return self.cur_inst_index - 1

    def build_noise_instrument(self, inst: InstData) -> int:
        if inst in self.inst_map:
            return self.inst_map[inst]

        if inst.word1 > 1:
            raise ValueError("Invalid noise mode")
        metallic = bool(inst.word1)

        self.sf2.add_new_instrument("GB metallic noise" if metallic else "GB noise")
        self.sf2.add_new_inst_bag()
        self._generate_psg_adsr_generators(inst.word2)

        self.sf2.add_new_inst_bag()
        sample42 = self.samples.build_noise_sample(metallic, 42)
        self.sf2.add_new_inst_generator(SFGenerator.keyRange, 0, 42)
        self.sf2.add_new_inst_generator(SFGenerator.sampleModes, 1)
        self.sf2.add_new_inst_generator(SFGenerator.sampleID, sample42)

        for key in range(43, 78):
            self.sf2.add_new_inst_bag()
            sample = self.samples.build_noise_sample(metallic, key)
            self.sf2.add_new_inst_generator(SFGenerator.keyRange, key, key)
            self.sf2.add_new_inst_generator(SFGenerator.sampleModes, 1)
            self.sf2.add_new_inst_generator(SFGenerator.sampleID, sample)

        self.sf2.add_new_inst_bag()
        sample78 = self.samples.build_noise_sample(metallic, 78)
        self.sf2.add_new_inst_generator(SFGenerator.keyRange, 78, 127)
        self.sf2.add_new_inst_generator(SFGenerator.sampleModes, 1)
        self.sf2.add_new_inst_generator(SFGenerator.scaleTuning, 0)
        self.sf2.add_new_inst_generator(SFGenerator.sampleID, sample78)

        self.inst_map[inst] = self.cur_inst_index
        self.cur_inst_index += 1
        return self.cur_inst_index - 1


# =============================================================================
#  SAPPY ENGINE DETECTOR
# =============================================================================


SR_LOOKUP: list[str] = [
    "invalid", "5734 Hz", "7884 Hz", "10512 Hz", "13379 Hz", "15768 Hz", "18157 Hz",
    "21024 Hz", "26758 Hz", "31536 Hz", "36314 Hz", "40137 Hz", "42048 Hz",
    "invalid", "invalid", "invalid",
]

SAMPLE_RATES: list[int] = [
    -1, 5734, 7884, 10512, 13379, 15768, 18157, 21024, 26758, 31536, 36314, 40137, 42048
]

M4A_BIN_SELECTSONG = bytes([
    0x00, 0xB5, 0x00, 0x04, 0x07, 0x4A, 0x08, 0x49,
    0x40, 0x0B, 0x40, 0x18, 0x83, 0x88, 0x59, 0x00,
    0xC9, 0x18, 0x89, 0x00, 0x89, 0x18, 0x0A, 0x68,
    0x01, 0x68, 0x10, 0x1C, 0x00, 0xF0,
])

M4A_BIN_SELECTSONG_NEW = bytes([
    0x00, 0xB5, 0x00, 0x04, 0x07, 0x4B, 0x08, 0x49,
    0x40, 0x0B, 0x40, 0x18, 0x82, 0x88, 0x51, 0x00,
    0x89, 0x18, 0x89, 0x00, 0xC9, 0x18, 0x0A, 0x68,
    0x01, 0x68, 0x10, 0x1C, 0x00, 0xF0,
])

M4A_BIN_MAIN = bytes([0x00, 0xB5])
M4A_OFFSET_SONGTABLE = 40


class SappyNotFound(Exception):
    """Raised when no (complete) Sappy sound engine can be located in a ROM."""


@dataclass
class SoundEngineParams:
    polyphony: int
    main_vol: int
    sampling_rate_index: int
    dac_bits: int


@dataclass
class SappyEngineInfo:
    m4a_offset: int          # offset of the m4a_main routine
    engine_offset: int       # offset of the sound-engine parameter block
    song_levels: int
    song_table_offset: int   # as reported by the detector (informational)
    params: SoundEngineParams
    sample_rate: int
    word0: int = 0
    word2: int = 0           # raw song-table pointer word


def _read_u32(data: bytes | bytearray | memoryview, offset: int) -> int:
    return struct.unpack_from("<I", data, offset)[0]


def _is_valid_offset(offset: int, romsize: int) -> bool:
    return 0 <= offset < romsize


def _is_gba_rom_address(address: int) -> bool:
    region = (address >> 24) & 0xFE
    return region in (8, 9)


def _gba_address_to_offset(address: int) -> int:
    return address & 0x01FFFFFF


def m4a_searchblock(gbarom: bytes) -> int:
    """Locate the m4a_main offset using loveemu's SelectSong signature search."""
    gbasize = len(gbarom)
    m4a_selectsong_offset = -1
    search_offset = 0

    while search_offset != -1:
        idx = gbarom.find(M4A_BIN_SELECTSONG, search_offset)
        if idx == -1:
            idx = gbarom.find(M4A_BIN_SELECTSONG_NEW, search_offset)
        m4a_selectsong_offset = idx

        if m4a_selectsong_offset != -1:
            if m4a_selectsong_offset + M4A_OFFSET_SONGTABLE + 4 > gbasize:
                search_offset = m4a_selectsong_offset + 1
                continue

            m4a_songtable_address = _read_u32(gbarom, m4a_selectsong_offset + M4A_OFFSET_SONGTABLE)
            if not _is_gba_rom_address(m4a_songtable_address):
                search_offset = m4a_selectsong_offset + 1
                continue

            m4a_songtable_offset_tmp = _gba_address_to_offset(m4a_songtable_address)
            if not _is_valid_offset(m4a_songtable_offset_tmp + 3, gbasize):
                search_offset = m4a_selectsong_offset + 1
                continue

            valid_song_count = 0
            song_index = 0
            while valid_song_count < 1:
                songaddroffset = m4a_songtable_offset_tmp + (song_index * 8)
                song_index += 1
                if not _is_valid_offset(songaddroffset + 3, gbasize):
                    break

                songaddr = _read_u32(gbarom, songaddroffset)
                if songaddr == 0:
                    continue

                if not _is_gba_rom_address(songaddr):
                    break
                if not _is_valid_offset(_gba_address_to_offset(songaddr) + 3, gbasize):
                    break
                valid_song_count += 1

            if valid_song_count < 1:
                search_offset = m4a_selectsong_offset + 1
                continue
            break
        else:
            search_offset = -1

    if m4a_selectsong_offset == -1:
        return -1

    m4a_main_offset = -1
    m4a_main_offset_tmp = m4a_selectsong_offset
    if not _is_valid_offset(m4a_main_offset_tmp + len(M4A_BIN_MAIN) - 1, gbasize):
        return -1

    lower_bound = max(0, m4a_selectsong_offset - 0x20)
    while m4a_main_offset_tmp > lower_bound:
        if gbarom[m4a_main_offset_tmp : m4a_main_offset_tmp + 2] == M4A_BIN_MAIN:
            m4a_main_offset = m4a_main_offset_tmp
        m4a_main_offset_tmp -= 1

    return m4a_main_offset


def parse_sound_engine_param(data: int) -> SoundEngineParams:
    return SoundEngineParams(
        polyphony=(data & 0x000F00) >> 8,
        main_vol=(data & 0x00F000) >> 12,
        sampling_rate_index=(data & 0x0F0000) >> 16,
        dac_bits=17 - ((data & 0xF00000) >> 20),
    )


def test_pointer_validity(rom: bytes, offset: int) -> bool:
    if offset < 0 or offset + 12 > len(rom):
        return False
    w0, w1, w2 = struct.unpack_from("<III", rom, offset)
    params = parse_sound_engine_param(w0)
    song_tbl_adr = (w2 & 0x3FFFFFF) + 12 * w1

    return (
        params.main_vol != 0
        and params.polyphony <= 12
        and 6 <= params.dac_bits <= 9
        and 1 <= params.sampling_rate_index <= 12
        and song_tbl_adr < len(rom)
        and w1 < 256
        and ((w0 & 0xFF000000) == 0)
    )


def detect_sappy(rom_data: bytes) -> SappyEngineInfo:
    """Detect the Sappy sound engine in a GBA ROM; raises SappyNotFound on failure."""
    m4a_offset = m4a_searchblock(rom_data)
    if m4a_offset < 0:
        raise SappyNotFound("No sound engine was found.")

    valid_m16 = test_pointer_validity(rom_data, m4a_offset - 16)
    valid_m32 = test_pointer_validity(rom_data, m4a_offset - 32)
    if not valid_m16 and not valid_m32:
        raise SappyNotFound("Only a partial sound engine was found (m4a_main located, parameters invalid).")

    offset = m4a_offset - (16 if valid_m16 else 32)
    w0, song_levels, w2 = struct.unpack_from("<III", rom_data, offset)
    song_tbl_adr = (w2 & 0x3FFFFFF) + 12 * song_levels
    params = parse_sound_engine_param(w0)

    return SappyEngineInfo(
        m4a_offset=m4a_offset,
        engine_offset=offset,
        song_levels=song_levels,
        song_table_offset=song_tbl_adr,
        params=params,
        sample_rate=SAMPLE_RATES[params.sampling_rate_index],
        word0=w0,
        word2=w2,
    )


# =============================================================================
#  SONG RIPPER  (Sappy sequence  ->  MIDI)
# =============================================================================


LEN_TBL: tuple[int, ...] = (
    0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15,
    16, 17, 18, 19, 20, 21, 22, 23, 24, 28, 30, 32, 36,
    40, 42, 44, 48, 52, 54, 56, 60, 64, 66, 68, 72, 76, 78,
    80, 84, 88, 90, 92, 96,
)


@dataclass
class SongResult:
    """Outcome of converting a single song."""

    tracks: int
    max_notes: int
    looped: bool
    size: int                 # bytes written
    instr_bank_address: int   # ROM offset of the song's instrument bank
    timed_out: bool = False


@dataclass
class _ActiveNote:
    chn: int
    counter: int
    key: int
    vel: int
    event_made: bool = False


class SongRipper:
    """Stateful Sappy sequence-to-MIDI converter."""

    def __init__(
        self,
        rom_data: bytes,
        *,
        bank_number: int = 0,
        bank_used: bool = False,
        rc: bool = False,
        gs: bool = False,
        xg: bool = False,
        lv: bool = False,
        sv: bool = False,
    ) -> None:
        self.rom = rom_data
        self.bank_number = bank_number
        self.bank_used = bank_used
        self.rc = rc
        self.gs = gs
        self.xg = xg
        self.lv = lv
        self.sv = sv

        self.midi = MIDI(24)
        self.track_ptr = [0] * 16
        self.last_cmd = [0] * 16
        self.last_key = [0] * 16
        self.last_vel = [0] * 16
        self.counter = [0] * 16
        self.return_ptr = [0] * 16
        self.key_shift = [0] * 16
        self.return_flag = [False] * 16
        self.track_completed = [False] * 16
        self.end_flag = False
        self.loop_flag = False
        self.loop_adr = 0

        self.lfo_delay_ctr = [0] * 16
        self.lfo_delay = [0] * 16
        self.lfo_depth = [0] * 16
        self.lfo_type = [0] * 16
        self.lfo_flag = [False] * 16
        self.lfo_hack = [False] * 16

        self.simultaneous_notes_ctr = 0
        self.simultaneous_notes_max = 0
        self.notes_playing: list[_ActiveNote] = []

    def _read_u8(self, offset: int) -> int:
        if offset < 0 or offset >= len(self.rom):
            raise IndexError(f"ROM read out of bounds at 0x{offset:x}")
        return self.rom[offset]

    def _read_gba_ptr(self, offset: int) -> int:
        if offset < 0 or offset + 4 > len(self.rom):
            raise IndexError(f"ROM pointer read out of bounds at 0x{offset:x}")
        return struct.unpack_from("<I", self.rom, offset)[0] & 0x3FFFFFF

    @staticmethod
    def _signed_i8(val: int) -> int:
        val &= 0xFF
        return val - 256 if val >= 128 else val

    def _add_simultaneous_note(self) -> None:
        self.simultaneous_notes_ctr += 1
        if self.simultaneous_notes_ctr > self.simultaneous_notes_max:
            self.simultaneous_notes_max = self.simultaneous_notes_ctr

    def _start_lfo(self, track: int) -> None:
        if self.sv and self.lfo_delay[track] != 0:
            self.lfo_delay_ctr[track] = self.lfo_delay[track]

    def _stop_lfo(self, track: int) -> None:
        if self.sv and self.lfo_flag[track]:
            if self.lfo_type[track] == 0:
                self.midi.add_controller(track, 1, 0)
            else:
                self.midi.add_chanaft(track, 0)
            self.lfo_flag[track] = False
        else:
            self.lfo_delay_ctr[track] = 0

    def _process_lfo(self, track: int) -> None:
        if self.sv and self.lfo_delay_ctr[track] != 0:
            self.lfo_delay_ctr[track] -= 1
            if self.lfo_delay_ctr[track] == 0:
                val = (self.lfo_depth[track] * 8) if self.lfo_depth[track] < 16 else 127
                if self.lfo_type[track] == 0:
                    self.midi.add_controller(track, 1, val)
                else:
                    self.midi.add_chanaft(track, val)
                self.lfo_flag[track] = True

    def _spawn_note(self, chn: int, length: int, key: int, vel: int) -> None:
        note = _ActiveNote(chn=chn, counter=length, key=key, vel=vel, event_made=False)
        self._start_lfo(chn)
        self._add_simultaneous_note()
        self.notes_playing.insert(0, note)

    def _tick(self, track_amnt: int) -> bool:
        remaining: list[_ActiveNote] = []
        for n in self.notes_playing:
            expired = False
            if n.counter > 0:
                n.counter -= 1
                if n.counter == 0:
                    self.midi.add_note_off(n.chn, n.key, n.vel)
                    self._stop_lfo(n.chn)
                    self.simultaneous_notes_ctr -= 1
                    expired = True
            if not expired and n.counter >= 0:
                remaining.append(n)
        self.notes_playing = remaining

        for track in range(track_amnt):
            self.counter[track] -= 1
            while self.track_ptr[track] != 0 and not self.end_flag and self.counter[track] <= 0:
                if (
                    track == 0
                    and self.loop_flag
                    and not self.return_flag[0]
                    and not self.track_completed[0]
                    and self.track_ptr[0] == self.loop_adr
                ):
                    self.midi.add_marker("loopStart")
                self._process_event(track)

        for track in range(track_amnt):
            self._process_lfo(track)

        if all(self.track_completed[:track_amnt]):
            return False

        for n in self.notes_playing:
            if not n.event_made:
                self.midi.add_note_on(n.chn, n.key, n.vel)
                n.event_made = True

        self.midi.clock()
        return True

    def _process_event(self, track: int) -> None:
        ptr = self.track_ptr[track]
        command = self._read_u8(ptr)
        ptr += 1
        self.track_ptr[track] = ptr

        if command < 0x80:
            arg1 = command
            command = self.last_cmd[track]
        elif command <= 0xB0:
            self.counter[track] = LEN_TBL[command - 0x80]
            return
        elif command == 0xB1:
            self.track_ptr[track] = 0
            self.track_completed[track] = True
            return
        elif command == 0xB2:
            self.track_ptr[track] = self._read_gba_ptr(ptr)
            self.track_completed[track] = True
            return
        elif command == 0xB3:
            addr = self._read_gba_ptr(ptr)
            self.return_ptr[track] = ptr + 4
            self.track_ptr[track] = addr
            self.return_flag[track] = True
            return
        elif command == 0xB4:
            if self.return_flag[track]:
                self.track_ptr[track] = self.return_ptr[track]
                self.return_flag[track] = False
            return
        elif command == 0xBB:
            tempo = 2 * self._read_u8(ptr)
            self.track_ptr[track] = ptr + 1
            if tempo > 0:
                self.midi.add_tempo(tempo)
            return
        else:
            self.last_cmd[track] = command
            arg1 = self._read_u8(ptr)
            self.track_ptr[track] = ptr + 1

        if command >= 0xD0:
            len_ofs = 0
            if arg1 < 0x80:
                key = arg1
                self.last_key[track] = key
                arg2 = self._read_u8(self.track_ptr[track])
                if arg2 < 0x80:
                    vel = arg2
                    self.last_vel[track] = vel
                    self.track_ptr[track] += 1
                    arg3 = self._read_u8(self.track_ptr[track])
                    if arg3 < 0x80:
                        len_ofs = arg3
                        self.track_ptr[track] += 1
                else:
                    vel = self.last_vel[track]
            else:
                key = self.last_key[track]
                vel = self.last_vel[track]
                self.track_ptr[track] -= 1

            if self.lv:
                vel = int(math.sqrt(127.0 * vel))

            note_len = LEN_TBL[command - 0xD0 + 1] + len_ofs
            self._spawn_note(track, note_len, key + self.key_shift[track], vel)
            return

        if command == 0xBC:
            self.key_shift[track] = self._signed_i8(arg1)
        elif command == 0xBD:
            if self.bank_used:
                if not self.xg:
                    self.midi.add_controller(track, 0, self.bank_number)
                else:
                    self.midi.add_controller(track, 0, self.bank_number >> 7)
                    self.midi.add_controller(track, 32, self.bank_number & 0x7F)
            self.midi.add_pchange(track, arg1)
        elif command == 0xBE:
            volume = int(math.sqrt(127.0 * arg1)) if self.lv else arg1
            self.midi.add_controller(track, 7, volume)
        elif command == 0xBF:
            self.midi.add_controller(track, 10, arg1)
        elif command == 0xC0:
            self.midi.add_pitch_bend(track, arg1, msb_only=True)
        elif command == 0xC1:
            if self.sv:
                self.midi.add_rpn(track, 0, arg1, msb_only=True)
            else:
                self.midi.add_controller(track, 20, arg1)
        elif command == 0xC2:
            if self.sv:
                self.midi.add_nrpn(track, 136, arg1, msb_only=True)
            else:
                self.midi.add_controller(track, 21, arg1)
        elif command == 0xC3:
            if self.sv:
                self.lfo_delay[track] = arg1
            else:
                self.midi.add_controller(track, 26, arg1)
        elif command == 0xC4:
            if self.sv:
                if self.lfo_delay[track] == 0 and self.lfo_hack[track]:
                    val = 127 if arg1 > 12 else 10 * arg1
                    if self.lfo_type[track] == 0:
                        self.midi.add_controller(track, 1, val)
                    else:
                        self.midi.add_chanaft(track, val)
                    self.lfo_flag[track] = True
                self.lfo_depth[track] = arg1
                self.lfo_hack[track] = True
            else:
                self.midi.add_controller(track, 1, arg1)
        elif command == 0xC5:
            if self.sv:
                self.lfo_type[track] = arg1
            else:
                self.midi.add_controller(track, 22, arg1)
        elif command == 0xC8:
            if self.sv:
                self.midi.add_rpn(track, 1, arg1, msb_only=True)
            else:
                self.midi.add_controller(track, 24, arg1)
        elif command == 0xCE:
            vel = 0
            if arg1 < 0x80:
                key = arg1
                self.last_key[track] = key
            else:
                key = self.last_key[track]
                vel = self.last_vel[track]
                self.track_ptr[track] -= 1
            self.midi.add_note_off(track, key + self.key_shift[track], vel)
            self._stop_lfo(track)
            self.simultaneous_notes_ctr -= 1
        elif command == 0xCF:
            if arg1 < 0x80:
                key = arg1
                self.last_key[track] = key
                arg2 = self._read_u8(self.track_ptr[track])
                if arg2 < 0x80:
                    vel = arg2
                    self.last_vel[track] = vel
                    self.track_ptr[track] += 1
                else:
                    vel = self.last_vel[track]
            else:
                key = self.last_key[track]
                vel = self.last_vel[track]
                self.track_ptr[track] -= 1

            if self.lv:
                vel = int(math.sqrt(127.0 * vel))
            self._spawn_note(track, -1, key + self.key_shift[track], vel)

    def rip(self, base_address: int, out_mid_path: str | Path) -> SongResult:
        if base_address < 0 or base_address + 8 > len(self.rom):
            raise ValueError(f"Can't seek to the base address 0x{base_address:x}.")

        track_amnt = self.rom[base_address]
        if track_amnt < 1 or track_amnt > 16:
            raise ValueError(f"Invalid amount of tracks {track_amnt}! (must be 1-16).")

        if self.rc:
            self.midi.chn_reorder[9] = 15
            for j in range(10, 16):
                self.midi.chn_reorder[j] = j - 1

        if self.gs:
            self.midi.add_sysex(bytes([0x41, 0x10, 0x42, 0x12, 0x40, 0x00, 0x7F, 0x00, 0x41]))
            self.midi.add_sysex(bytes([0x41, 0x10, 0x42, 0x12, 0x40, 0x10, 0x15, 0x00, 0x1B]))

        if self.xg:
            self.midi.add_sysex(bytes([0x43, 0x10, 0x4C, 0x00, 0x00, 0x7E, 0x00]))

        self.midi.add_marker("Converted by SequenceRipper 2.0")

        reverb = self._signed_i8(self.rom[base_address + 3])
        instr_bank_address = self._read_gba_ptr(base_address + 4)

        for i in range(track_amnt):
            self.track_ptr[i] = self._read_gba_ptr(base_address + 8 + i * 4)
            self.lfo_depth[i] = 0
            self.lfo_delay[i] = 0
            self.lfo_flag[i] = False

            if reverb < 0:
                rev_val = int(math.sqrt((reverb & 0x7F) * 127.0)) if self.lv else (reverb & 0x7F)
                self.midi.add_controller(i, 91, rev_val)

        scan_start = (self.track_ptr[1] - 9) if track_amnt > 1 else (base_address - 9)
        if scan_start >= 0:
            for i in range(5):
                if scan_start + i + 4 <= len(self.rom) and self.rom[scan_start + i] == 0xB2:
                    self.loop_flag = True
                    self.loop_adr = self._read_gba_ptr(scan_start + i + 1)
                    break

        timed_out = False
        timeout = 100_000
        while self._tick(track_amnt):
            timeout -= 1
            if timeout <= 0:
                timed_out = True
                break

        if self.loop_flag:
            self.midi.add_marker("loopEnd")

        size = self.midi.write(out_mid_path)
        return SongResult(
            tracks=track_amnt,
            max_notes=self.simultaneous_notes_max,
            looped=self.loop_flag,
            size=size,
            instr_bank_address=instr_bank_address,
            timed_out=timed_out,
        )


# =============================================================================
#  SOUNDFONT RIPPER  (Sappy voicegroups  ->  SF2)
# =============================================================================


GENERAL_MIDI_INSTR_NAMES: tuple[str, ...] = (
    "Acoustic Grand Piano", "Bright Acoustic Piano", "Electric Grand Piano", "Honky-tonk Piano",
    "Rhodes Piano", "Chorused Piano", "Harpsichord", "Clavinet", "Celesta", "Glockenspiel",
    "Music Box", "Vibraphone", "Marimba", "Xylophone", "Tubular Bells", "Dulcimer",
    "Hammond Organ", "Percussive Organ", "Rock Organ", "Church Organ", "Reed Organ", "Accordion",
    "Harmonica", "Tango Accordion", "Acoustic Guitar (nylon)", "Acoustic Guitar (steel)",
    "Electric Guitar (jazz)", "Electric Guitar (clean)", "Electric Guitar (muted)",
    "Overdriven Guitar", "Distortion Guitar", "Guitar Harmonics", "Acoustic Bass",
    "Electric Bass (finger)", "Electric Bass (pick)", "Fretless Bass", "Slap Bass 1",
    "Slap Bass 2", "Synth Bass 1", "Synth Bass 2", "Violin", "Viola", "Cello", "Contrabass",
    "Tremelo Strings", "Pizzicato Strings", "Orchestral Harp", "Timpani", "String Ensemble 1",
    "String Ensemble 2", "SynthStrings 1", "SynthStrings 2", "Choir Aahs", "Voice Oohs",
    "Synth Voice", "Orchestra Hit", "Trumpet", "Trombone", "Tuba", "Muted Trumpet",
    "French Horn", "Brass Section", "Synth Brass 1", "Synth Brass 2", "Soprano Sax", "Alto Sax",
    "Tenor Sax", "Baritone Sax", "Oboe", "English Horn", "Bassoon", "Clarinet", "Piccolo",
    "Flute", "Recorder", "Pan Flute", "Bottle Blow", "Shakuhachi", "Whistle", "Ocarina",
    "Lead 1 (square)", "Lead 2 (sawtooth)", "Lead 3 (calliope lead)", "Lead 4 (chiff lead)",
    "Lead 5 (charang)", "Lead 6 (voice)", "Lead 7 (fifths)", "Lead 8 (bass + lead)",
    "Pad 1 (new age)", "Pad 2 (warm)", "Pad 3 (polysynth)", "Pad 4 (choir)", "Pad 5 (bowed)",
    "Pad 6 (metallic)", "Pad 7 (halo)", "Pad 8 (sweep)", "FX 1 (rain)", "FX 2 (soundtrack)",
    "FX 3 (crystal)", "FX 4 (atmosphere)", "FX 5 (brightness)", "FX 6 (goblins)",
    "FX 7 (echoes)", "FX 8 (sci-fi)", "Sitar", "Banjo", "Shamisen", "Koto", "Kalimba",
    "Bagpipe", "Fiddle", "Shanai", "Tinkle Bell", "Agogo", "Steel Drums", "Woodblock",
    "Taiko Drum", "Melodic Tom", "Synth Drum", "Reverse Cymbal", "Guitar Fret Noise",
    "Breath Noise", "Seashore", "Bird Tweet", "Telephone Ring", "Helicopter", "Applause", "Gunshot",
)


@dataclass
class SoundFontStats:
    banks: int = 0
    slots: int = 0        # instrument slots scanned
    built: int = 0        # presets created
    unused: int = 0       # placeholder slots (empty)
    skipped: int = 0      # unsupported / failed instruments
    presets: int = 0
    instruments: int = 0  # SF2 instrument records
    samples: int = 0
    size: int = 0         # bytes of the .sf2 written

    def merge(self, other: "SoundFontStats") -> None:
        for f in ("banks", "slots", "built", "unused", "skipped", "presets", "instruments", "samples", "size"):
            setattr(self, f, getattr(self, f) + getattr(other, f))


_SAMPLED_TYPES = (0x00, 0x08, 0x10, 0x18, 0x20, 0x28, 0x30, 0x38)


class SoundFontRipper:
    """Extracts one or more Sappy voicegroups into a single SoundFont 2.1 (.sf2) file."""

    def __init__(
        self,
        rom_data: bytes,
        *,
        sample_rate: int = 22050,
        main_volume: int = 15,
        gm_preset_names: bool = False,
        dump: TextIO | None = None,
        psg_data: bytes | None = None,
        goldensun_synth: bytes | None = None,
    ) -> None:
        self.rom = rom_data
        self.sample_rate = sample_rate
        self.main_volume = main_volume
        self.gm_preset_names = gm_preset_names
        self.out_txt = dump  # optional text dump of every instrument (None = off)
        self.verbose = dump is not None
        self.psg_data = psg_data
        self.goldensun_synth = goldensun_synth
        self.stats = SoundFontStats()

        self.sf2 = SF2(sample_rate)
        self.instruments = GBAInstr(
            self.sf2,
            self.rom,
            psg_data=self.psg_data,
            goldensun_synth=self.goldensun_synth,
        )

    def _vprint(self, text: str) -> None:
        if self.out_txt is not None:
            self.out_txt.write(text)

    def _add_attenuation_preset(self) -> None:
        if self.main_volume < 15:
            attenuation = int(100.0 * math.log(15.0 / self.main_volume)) & 0xFFFF
            self.sf2.add_new_preset_generator(SFGenerator.initialAttenuation, attenuation)

    def _verbose_adsr(self, adsr: int) -> None:
        self.out_txt.write(
            f"      ADSR: {adsr & 0xFF}, {(adsr >> 8) & 0xFF}, {(adsr >> 16) & 0xFF}, {(adsr >> 24) & 0xFF}\n"
        )

    def _verbose_duty_cycle(self, duty: int) -> None:
        cycles = ("12.5%", "25%", "50%", "75%")
        self.out_txt.write(f"      Duty cycle: {cycles[duty & 3]}\n")

    def _verbose_instrument(self, inst: InstData, recursive: bool) -> None:
        if inst.word0 == 0x3C01 and inst.word1 == 0x02 and inst.word2 == 0x0F0000:
            return

        instr_type = inst.word0 & 0xFF
        self.out_txt.write(f"  Type: 0x{instr_type:x}  ")

        if instr_type in (0x00, 0x08, 0x10, 0x18, 0x20, 0x28, 0x30, 0x38):
            sadr = inst.word1 & 0x3FFFFFF
            self.out_txt.write(f"(sample @0x{sadr:x})\n")
            if sadr + 16 <= len(self.rom):
                loop, pitch, loop_pos, length = struct.unpack_from("<IIII", self.rom, sadr)
                self.out_txt.write(f"      Pitch: {pitch // 1024}\n")
                self.out_txt.write(f"      Length: {length}\n")
                if loop == 0:
                    self.out_txt.write("      Not looped\n")
                elif loop == 0x40000000:
                    self.out_txt.write(f"      Loop enabled at: {loop_pos}\n")
                elif loop == 0x1:
                    self.out_txt.write("      BDPCM compressed\n")
                else:
                    self.out_txt.write("      Unknown loop type\n")
                self._verbose_adsr(inst.word2)
            else:
                self.out_txt.write("Error: Invalid instrument\n")

        elif instr_type in (1, 9):
            self.out_txt.write("(GB pulse channel 1)")
            if (inst.word0 & 0xFF) != 8:
                self.out_txt.write(f"      Sweep: 0x{inst.word0 & 0xFF:x}\n")
            self._verbose_adsr(inst.word2)
            self._verbose_duty_cycle(inst.word1)

        elif instr_type in (2, 10, 18):
            self.out_txt.write("(GB pulse channel 2)")
            self._verbose_adsr(inst.word2)
            self._verbose_duty_cycle(inst.word1)

        elif instr_type in (3, 11):
            self.out_txt.write("(GB channel 3)")
            self._verbose_adsr(inst.word2)
            self.out_txt.write("      Waveform: ")
            waddr = inst.word1 & 0x3FFFFFF
            if waddr + 16 <= len(self.rom):
                waveform: list[int] = []
                for j in range(16):
                    a = self.rom[waddr + j]
                    waveform.append(a >> 4)
                    waveform.append(a & 0x0F)
                for j in range(7, -1, -1):
                    row = [
                        "_" if waveform[k] == 2 * j else ("-" if waveform[k] == 2 * j + 1 else " ")
                        for k in range(32)
                    ]
                    self.out_txt.write("".join(row) + "\n")
            else:
                self.out_txt.write("Error: Invalid instrument\n")

        elif instr_type in (4, 12):
            self.out_txt.write("(GB noise channel 4)")
            self._verbose_adsr(inst.word2)
            self.out_txt.write("      long random sequence\n" if inst.word1 == 0 else "      short random sequence\n")

        elif instr_type == 0x40:
            self.out_txt.write("Key-split instrument")
            if not recursive:
                key_tbl = inst.word2 & 0x3FFFFFF
                instr_table = inst.word1 & 0x3FFFFFF
                if key_tbl + 128 <= len(self.rom):
                    keys_used = [False] * 128
                    for k in range(128):
                        c = self.rom[key_tbl + k]
                        if not (c & 0x80):
                            keys_used[c] = True
                    for k in range(128):
                        if keys_used[k]:
                            sub_off = instr_table + 12 * k
                            if sub_off + 12 <= len(self.rom):
                                w0, w1, w2 = struct.unpack_from("<III", self.rom, sub_off)
                                self.out_txt.write(f"\n      Sub_intrument {k}")
                                self._verbose_instrument(InstData(w0, w1, w2), True)
                            else:
                                self.out_txt.write("Error: Invalid sub-instrument")
            else:
                self.out_txt.write("   Illegal double-recursive instrument!")

        elif instr_type == 0x80:
            self.out_txt.write("Every key split instrument")
            if not recursive:
                address = inst.word1 & 0x3FFFFFF
                for k in range(128):
                    sub_off = address + k * 12
                    if sub_off + 12 <= len(self.rom):
                        w0, w1, w2 = struct.unpack_from("<III", self.rom, sub_off)
                        self.out_txt.write(f"\n   Key {k}")
                        self._verbose_instrument(InstData(w0, w1, w2), True)
                    else:
                        self.out_txt.write("Error: Illegal sub-instrument")
            else:
                self.out_txt.write("   Illegal double-recursive instrument!")
        else:
            self.out_txt.write("Unknown instrument type")
            return

        if recursive:
            self.out_txt.write(f"      Key: {(inst.word1 >> 8) & 0xFF}, Pan: {inst.word1 >> 24}\n")

    def _build_instrument(
        self,
        inst: InstData,
        current_address: int,
        current_bank: int,
        current_instrument: int,
    ) -> bool:
        """Convert one instrument slot into an SF2 preset. Returns False if skipped."""
        instr_type = inst.word0 & 0xFF
        name = (
            GENERAL_MIDI_INSTR_NAMES[current_instrument % 128]
            if self.gm_preset_names
            else f"Type {instr_type} @0x{hex_str(current_address)}"
        )
        needs_psg = False
        attenuate = False

        if instr_type in _SAMPLED_TYPES:
            builder, attenuate = self.instruments.build_sampled_instrument, True
        elif instr_type in (0x01, 0x02, 0x09, 0x0A):
            builder, needs_psg = self.instruments.build_pulse_instrument, True
        elif instr_type in (0x03, 0x0B):
            builder = self.instruments.build_gb3_instrument
        elif instr_type in (0x04, 0x0C):
            builder, needs_psg = self.instruments.build_noise_instrument, True
        elif instr_type == 0x40:
            builder, attenuate = self.instruments.build_keysplit_instrument, True
        elif instr_type == 0x80:
            builder, attenuate = self.instruments.build_every_keysplit_instrument, True
        else:
            return False

        if needs_psg and self.psg_data is None:
            return False

        try:
            idx = builder(inst)
            self.sf2.add_new_preset(name, current_instrument, current_bank)
            self.sf2.add_new_preset_bag()
            if attenuate:
                self._add_attenuation_preset()
            self.sf2.add_new_preset_generator(SFGenerator.instrument, idx)
            return True
        except Exception:
            return False

    @staticmethod
    def layout(rom_size: int, bank_addresses: Iterable[int]) -> list[tuple[int, int]]:
        """Return [(address, instrument_count)] per bank, validating ROM bounds."""
        addrs = sorted(set(bank_addresses))
        result: list[tuple[int, int]] = []
        for i, base in enumerate(addrs):
            n = 128
            if i + 1 < len(addrs):
                gap = (addrs[i + 1] - base) // 12
                if gap < 128:
                    n = gap
            if base < 0 or base + n * 12 > rom_size:
                raise ValueError(f"Invalid position within input GBA file: 0x{base:x}")
            result.append((base, n))
        return result

    def build(
        self,
        bank_addresses: Iterable[int],
        on_instrument: Callable[[int, int], None] | None = None,
    ) -> SoundFontStats:
        """Convert the given banks. `on_instrument(bank, slot)` fires after every slot."""
        layout = self.layout(len(self.rom), bank_addresses)
        st = self.stats
        st.banks += len(layout)

        for current_bank, (base_addr, ninstr) in enumerate(layout):
            current_address = base_addr
            for current_instrument in range(ninstr):
                self._vprint(
                    f"\nBank: {current_bank}, Instrument: {current_instrument} @0x{hex_str(current_address)}"
                )
                w0, w1, w2 = struct.unpack_from("<III", self.rom, current_address)
                inst = InstData(w0, w1, w2)
                st.slots += 1

                if inst.word0 == 0x3C01 and inst.word1 == 0x02 and inst.word2 == 0x0F0000:
                    self._vprint(" (unused)")
                    st.unused += 1
                else:
                    if self.verbose:
                        self._verbose_instrument(inst, False)
                    if self._build_instrument(inst, current_address, current_bank, current_instrument):
                        st.built += 1
                    else:
                        st.skipped += 1

                current_address += 12
                if on_instrument is not None:
                    on_instrument(current_bank, current_instrument)

        st.presets = self.sf2.preset_count
        st.instruments = self.sf2.instrument_count
        st.samples = self.sf2.sample_count
        return st

    def save(self, out_sf2_path: str | Path) -> int:
        """Encode samples and write the .sf2; returns the file size in bytes."""
        out = Path(out_sf2_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        self.stats.size = self.sf2.write(out)
        return self.stats.size

    def rip(self, bank_addresses: Iterable[int], out_sf2_path: str | Path) -> SoundFontStats:
        self.build(bank_addresses)
        self.save(out_sf2_path)
        return self.stats


# =============================================================================
#  ORCHESTRATION  (what the commands actually do)
# =============================================================================


def load_rom(ui: UI, path: str | Path) -> bytes | None:
    p = Path(path)
    if not p.is_file():
        ui.error("ROM not found", f"No such file: {p}", "Check the path and try again.")
        return None
    try:
        data = p.read_bytes()
    except OSError as exc:
        ui.error("Can't read ROM", f"{p}\n{exc}")
        return None
    if len(data) < 0x100:
        ui.error("That doesn't look like a GBA ROM", f"{p.name} is only {len(data)} bytes long.")
        return None
    return data


def show_engine(ui: UI, info: SappyEngineInfo) -> None:
    p = info.params
    rows = [
        ("m4a_main", hx(info.m4a_offset)),
        ("Engine block", hx(info.engine_offset)),
        ("Song table", hx(info.song_table_offset)),
        ("Song levels", str(info.song_levels)),
        ("Main volume", f"{p.main_vol} [muted]/ 15[/]"),
        ("Polyphony", f"{p.polyphony} channels"),
        ("DAC", f"{17 - p.dac_bits} bits"),
        ("Sample rate", SR_LOOKUP[p.sampling_rate_index]),
    ]
    ui.panel(UI.kv(rows), "Sappy engine", "green")


@dataclass
class SongRecord:
    index: int
    bank: int = 0
    tracks: int = 0
    max_notes: int = 0
    looped: bool = False
    size: int = 0
    timed_out: bool = False
    error: str = ""


def _midi_mode(rc: bool, xg: bool) -> str:
    if rc:
        return "RC channel layout"
    return "Yamaha XG" if xg else "Roland GS"


def rip_rom(
    ui: UI,
    in_gba_path: str | Path,
    *,
    out_dir: str | Path | None = None,
    song_tbl_ptr: int = 0,
    gm: bool = False,
    xg: bool = False,
    rc: bool = False,
    sb: bool = False,
    raw: bool = False,
    verbose: bool = False,
) -> int:
    t_start = time.perf_counter()
    rom_path = Path(in_gba_path)
    rom_data = load_rom(ui, rom_path)
    if rom_data is None:
        return 1
    in_gba_size = len(rom_data)
    rom_stem = rom_path.stem
    out_path = Path(out_dir) if out_dir is not None else rom_path.parent

    # -- job summary -----------------------------------------------------------
    ui.panel(
        UI.kv(
            [
                ("ROM", f"{escape(rom_path.name)} [muted]({human_size(in_gba_size)})[/]"),
                ("Output", f"[path]{escape(str(out_path))}[/]"),
                ("MIDI", f"{_midi_mode(rc, xg)}  [muted]·[/]  {'raw values' if raw else 'volume & velocity curves'}"),
                (
                    "SoundFont",
                    ("one folder + .sf2 per sound bank" if sb else "single .sf2")
                    + f"  [muted]·[/]  {'General MIDI names' if gm else 'generic names'}",
                ),
            ]
        ),
        "Job",
        "magenta",
    )

    sample_rate = 0
    main_volume = 0

    # -- 1. engine -------------------------------------------------------------
    ui.stage(1, "Sound engine")
    if song_tbl_ptr == 0:
        try:
            with ui.spinner("Scanning ROM for the Sappy engine", "Sappy engine detected"):
                info = detect_sappy(rom_data)
        except SappyNotFound as exc:
            ui.error(
                str(exc).rstrip("."),
                "This ROM doesn't appear to use the Sappy (m4a) sound engine, or it is modified.",
                "If you know where the song table is, pass its address:\n  gba_mus_ripper.py rip game.gba 0x1A2B3C",
            )
            return 1
        show_engine(ui, info)
        sample_rate = SAMPLE_RATES[(info.word0 >> 16) & 0xF]
        main_volume = (info.word0 >> 12) & 0xF
        song_tbl_ptr = (info.word2 - 0x8000000) + 12 * info.song_levels
    else:
        ui.info(f"Using manual song table address {hx(song_tbl_ptr)} [muted](engine detection skipped)[/]")
        ui.hint("Sample rate defaults to 22050 Hz and main volume to 15.")

    out_path.mkdir(parents=True, exist_ok=True)

    if song_tbl_ptr < 0 or song_tbl_ptr >= in_gba_size:
        ui.error("Song table out of range", f"Song table at 0x{song_tbl_ptr:x} is past the end of the file.")
        return 1

    # -- 2. song table ---------------------------------------------------------
    ui.stage(2, "Song table")
    song_list: list[int] = []
    sound_bank_set: set[int] = set()

    pos = song_tbl_ptr
    while pos + 4 <= in_gba_size:
        if struct.unpack_from("<I", rom_data, pos)[0] != 0:
            break
        pos += 4
        song_tbl_ptr += 4

    entry_count = 0
    while pos + 8 <= in_gba_size:
        raw_ptr = struct.unpack_from("<I", rom_data, pos)[0]
        if raw_ptr < 0x8000000:
            break
        song_pointer = raw_ptr - 0x8000000
        if song_pointer == 0 or song_pointer >= in_gba_size:
            break
        song_list.append(song_pointer)
        entry_count += 1
        pos += 8

    song_tbl_end_ptr = 8 * entry_count + song_tbl_ptr

    song_banks: list[int | None] = [None] * len(song_list)
    for idx, s_ptr in enumerate(song_list):
        if s_ptr != song_tbl_end_ptr and s_ptr + 8 <= in_gba_size:
            bank_raw = struct.unpack_from("<I", rom_data, s_ptr + 4)[0]
            if bank_raw >= 0x8000000:
                bank_ptr = bank_raw - 0x8000000
                song_banks[idx] = bank_ptr
                sound_bank_set.add(bank_ptr)

    sorted_banks = sorted(sound_bank_set)
    bank_to_index = {addr: idx for idx, addr in enumerate(sorted_banks)}
    jobs = [
        (idx, s_ptr, song_banks[idx])
        for idx, s_ptr in enumerate(song_list)
        if s_ptr != song_tbl_end_ptr and song_banks[idx] is not None
    ]

    if not jobs:
        ui.error(
            "No songs found",
            f"The song table at 0x{song_tbl_ptr:x} contains no usable entries.",
            "Try a different table address:  gba_mus_ripper.py rip game.gba 0x...",
        )
        return 1

    ui.ok(
        f"[val]{len(jobs)}[/] songs  [muted]·[/]  [val]{len(sorted_banks)}[/] sound bank"
        f"{'' if len(sorted_banks) == 1 else 's'}  [muted]·[/]  table at {hx(song_tbl_ptr)}"
    )
    skipped_entries = len(song_list) - len(jobs)
    if skipped_entries:
        ui.hint(
            f"{skipped_entries} table entr{'y' if skipped_entries == 1 else 'ies'} without a valid bank "
            f"{'was' if skipped_entries == 1 else 'were'} ignored."
        )

    # -- 3. songs -> MIDI ------------------------------------------------------
    ui.stage(3, "Sequences  →  MIDI", f"{len(jobs)} songs")
    if sb:
        for idx in range(len(sorted_banks)):
            (out_path / f"soundbank_{_dec4(idx)}").mkdir(parents=True, exist_ok=True)

    records: list[SongRecord] = []
    with ui.make_progress() as prog:
        task = prog.add_task("", total=len(jobs))
        for idx, s_ptr, b_ptr in jobs:
            bank_index = bank_to_index[b_ptr]  # type: ignore[index]
            mid_path = (
                out_path / f"soundbank_{_dec4(bank_index)}" / f"song{_dec4(idx)}.mid"
                if sb
                else out_path / f"song{_dec4(idx)}.mid"
            )
            prog.update(task, description=f"[accent]song{_dec4(idx)}.mid[/]")
            rec = SongRecord(index=idx, bank=bank_index)
            ripper = SongRipper(
                rom_data,
                bank_number=bank_index,
                bank_used=(not sb),
                rc=rc,
                gs=(not rc and not xg),
                xg=(not rc and xg),
                lv=(not raw),
                sv=(not raw),
            )
            try:
                res = ripper.rip(s_ptr, mid_path)
                rec.tracks, rec.max_notes = res.tracks, res.max_notes
                rec.looped, rec.size, rec.timed_out = res.looped, res.size, res.timed_out
            except Exception as exc:  # keep going; report at the end
                rec.error = str(exc) or exc.__class__.__name__
            records.append(rec)
            prog.advance(task)
        prog.update(task, description="[ok]Sequences converted[/]")

    good = [r for r in records if not r.error]
    bad = [r for r in records if r.error]
    timed_out = [r for r in good if r.timed_out]
    midi_bytes = sum(r.size for r in good)

    if bad:
        ui.warn(f"{len(good)} converted, [err]{len(bad)} failed[/]")
        ft = Table(box=ui.box, border_style="red", header_style="bold", padding=(0, 1), expand=False)
        ft.add_column("Song", justify="right", style="accent")
        ft.add_column("Reason", style="muted", overflow="fold")
        for r in bad[:10]:
            ft.add_row(f"{r.index:04d}", escape(r.error))
        if len(bad) > 10:
            ft.add_row("…", f"and {len(bad) - 10} more")
        ui.console.print(Align(ft, pad=False), width=None)
    else:
        ui.ok(f"All [val]{len(good)}[/] songs converted  [muted]({human_size(midi_bytes)} of MIDI)[/]")
    if timed_out:
        ui.warn(f"{len(timed_out)} song(s) hit the length limit and were truncated.")

    if verbose and records:
        st = Table(box=ui.box, border_style="dim", header_style="bold", padding=(0, 1), title="Songs", title_style="bold")
        for col, just in (("#", "right"), ("Bank", "right"), ("Tracks", "right"), ("Max notes", "right"),
                          ("Loop", "center"), ("Size", "right"), ("Status", "left")):
            st.add_column(col, justify=just)  # type: ignore[arg-type]
        for r in records:
            if r.error:
                st.add_row(f"{r.index:04d}", str(r.bank), "-", "-", "-", "-", f"[err]{escape(r.error)}[/]")
            else:
                st.add_row(
                    f"{r.index:04d}", str(r.bank), str(r.tracks), str(r.max_notes),
                    "[ok]✔[/]" if r.looped else "[muted]·[/]", human_size(r.size),
                    "[warn]truncated[/]" if r.timed_out else "[ok]ok[/]",
                )
        ui.console.print(st)

    # -- 4. banks -> SoundFont -------------------------------------------------
    ui.stage(4, "Instruments  →  SoundFont", f"{len(sorted_banks)} bank{'' if len(sorted_banks) == 1 else 's'}")
    psg_file = find_psg_data()
    psg_data = psg_file.read_bytes() if psg_file else None
    if psg_data is None:
        ui.warn("[val]psg_data.raw[/] not found next to this script")
        ui.hint("Game Boy pulse / noise instruments will be skipped. Put psg_data.raw beside gba_mus_ripper.py.")
    goldensun_synth = load_goldensun_synth()

    eff_sr = sample_rate if sample_rate > 0 else 22050
    eff_mv = main_volume if main_volume > 0 else 15

    sf_jobs: list[tuple[str, list[int], Path]] = []
    if sb:
        for bank_index, bank_addr in enumerate(sorted_banks):
            folder = f"soundbank_{_dec4(bank_index)}"
            sf_jobs.append((folder, [bank_addr], out_path / folder / f"{folder}.sf2"))
    else:
        sf_jobs.append((rom_stem, sorted_banks, out_path / f"{rom_stem}.sf2"))

    try:
        total_slots = sum(n for _l, addrs, _p in sf_jobs for _a, n in SoundFontRipper.layout(in_gba_size, addrs))
    except ValueError as exc:
        ui.error("Invalid sound bank", str(exc))
        return 1

    sf_total = SoundFontStats()
    sf_files: list[tuple[str, int]] = []
    with ui.make_progress() as prog:
        task = prog.add_task("", total=total_slots)
        for label, addrs, sf2_out in sf_jobs:
            sf_ripper = SoundFontRipper(
                rom_data,
                sample_rate=eff_sr,
                main_volume=eff_mv,
                gm_preset_names=gm,
                psg_data=psg_data,
                goldensun_synth=goldensun_synth,
            )

            def _tick(bank: int, slot: int, _label: str = label) -> None:
                prog.update(task, advance=1, description=f"[accent]{escape(_label)}[/] [muted]slot {slot:03d}[/]")

            try:
                sf_ripper.build(addrs, on_instrument=_tick)
                prog.update(task, description=f"[accent]{escape(label)}[/] [muted]encoding samples…[/]")
                size = sf_ripper.save(sf2_out)
            except Exception as exc:
                ui.error("SoundFont failed", f"{label}: {exc}")
                return 1
            sf_total.merge(sf_ripper.stats)
            sf_files.append((label, size))
        prog.update(task, description="[ok]SoundFont ready[/]")

    ui.ok(
        f"[val]{sf_total.built}[/] presets  [muted]·[/]  [val]{sf_total.samples}[/] samples  [muted]·[/]  "
        f"[val]{human_size(sf_total.size)}[/] written"
    )
    if sf_total.skipped:
        ui.hint(f"{sf_total.skipped} instrument(s) were unsupported or invalid and skipped.")

    # -- report ----------------------------------------------------------------
    elapsed = time.perf_counter() - t_start
    rows: list[tuple[str, object]] = [
        ("Songs", f"[ok]{len(good)}[/] ripped" + (f"  [muted]·[/]  [err]{len(bad)}[/] failed" if bad else "")),
        ("MIDI size", human_size(midi_bytes)),
        ("Sound banks", str(len(sorted_banks))),
        (
            "Presets",
            f"{sf_total.built}"
            + (f"  [muted]({sf_total.unused} empty, {sf_total.skipped} skipped)[/]" if sf_total.unused or sf_total.skipped else ""),
        ),
        ("Samples", str(sf_total.samples)),
        ("SoundFont size", human_size(sf_total.size)),
        ("Warnings", f"[warn]{len(WARNINGS)}[/]" if WARNINGS else "[muted]none[/]"),
        ("Time", human_time(elapsed)),
    ]
    summary = UI.kv(rows)

    tree = Tree(f"[path]{escape(str(out_path))}[/]", guide_style="dim")
    if sb:
        per_bank: dict[int, int] = {}
        for r in good:
            per_bank[r.bank] = per_bank.get(r.bank, 0) + 1
        for (label, size), bank_index in list(zip(sf_files, range(len(sf_files))))[:6]:
            br = tree.add(f"[accent]{label}/[/]")
            br.add(f"{per_bank.get(bank_index, 0)} × song*.mid")
            br.add(f"{label}.sf2  [muted]{human_size(size)}[/]")
        if len(sf_files) > 6:
            tree.add(f"[muted]… and {len(sf_files) - 6} more banks[/]")
    else:
        tree.add(f"{len(good)} × song*.mid  [muted]{human_size(midi_bytes)}[/]")
        for label, size in sf_files:
            tree.add(f"{escape(label)}.sf2  [muted]{human_size(size)}[/]")

    ui.console.print()
    ui.console.print(
        Panel(
            Group(summary, Text(), tree),
            title=f"[ok]{ui.sym['ok']} Rip complete[/]",
            title_align="left",
            border_style="green",
            box=ui.box,
            padding=(0, 2),
            expand=False,
        )
    )
    if WARNINGS:
        for w in WARNINGS[:5]:
            ui.hint(f"{ui.sym['warn']} {escape(w)}")
        if len(WARNINGS) > 5:
            ui.hint(f"… and {len(WARNINGS) - 5} more warnings")
    ui.console.print()
    return 0


# ----------------------------------------------------------------------------


def cmd_detect(ui: UI, a: argparse.Namespace) -> int:
    rom = load_rom(ui, a.rom)
    if rom is None:
        return 1
    ui.ok(f"Loaded [val]{escape(Path(a.rom).name)}[/] [muted]({human_size(len(rom))})[/]")
    try:
        with ui.spinner("Scanning ROM for the Sappy engine", "Scan complete"):
            info = detect_sappy(rom)
    except SappyNotFound as exc:
        ui.error(str(exc).rstrip("."), "This ROM doesn't appear to use the Sappy (m4a) sound engine.")
        return 1
    show_engine(ui, info)
    tbl = (info.word2 - 0x8000000) + 12 * info.song_levels
    ui.hint(f"Song table at 0x{tbl:x}. Rip it all with:  {PROG} rip {escape(Path(a.rom).name)}")
    ui.console.print()
    return 0


def cmd_song(ui: UI, a: argparse.Namespace) -> int:
    rom = load_rom(ui, a.rom)
    if rom is None:
        return 1
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    ui.ok(f"Loaded [val]{escape(Path(a.rom).name)}[/] [muted]({human_size(len(rom))})[/]")

    ripper = SongRipper(
        rom,
        bank_number=a.bank if a.bank is not None else 0,
        bank_used=a.bank is not None,
        rc=a.rc, gs=a.gs, xg=a.xg, lv=a.lv, sv=a.sv,
    )
    try:
        with ui.spinner(f"Converting song at 0x{a.address:x}", "Song converted"):
            res = ripper.rip(a.address, out)
    except Exception as exc:
        ui.error("Conversion failed", str(exc), f"Song address given: 0x{a.address:x}")
        return 1

    flags = [n for n, v in (("RC", a.rc), ("GS", a.gs), ("XG", a.xg), ("vol curves", a.lv), ("synth vib/LFO", a.sv)) if v]
    ui.panel(
        UI.kv(
            [
                ("Output", f"[path]{escape(str(out))}[/]  [muted]({human_size(res.size)})[/]"),
                ("Tracks", str(res.tracks)),
                ("Max simultaneous notes", str(res.max_notes)),
                ("Loop", "[ok]yes[/]" if res.looped else "[muted]no[/]"),
                ("Instrument bank", hx(res.instr_bank_address)),
                ("Options", ", ".join(flags) if flags else "[muted]none[/]"),
            ]
        ),
        f"{ui.sym['ok']} Song converted",
        "green",
    )
    if res.timed_out:
        ui.warn("The song hit the length limit and was truncated.")
    ui.hint(f"Its instruments live at 0x{res.instr_bank_address:x}. Build the SoundFont with:")
    ui.hint(f"{PROG} soundfont {escape(Path(a.rom).name)} out.sf2 0x{res.instr_bank_address:x}")
    ui.console.print()
    return 0


def cmd_soundfont(ui: UI, a: argparse.Namespace) -> int:
    rom = load_rom(ui, a.rom)
    if rom is None:
        return 1
    out = Path(a.out if a.out.lower().endswith(".sf2") else a.out + ".sf2")
    ui.ok(f"Loaded [val]{escape(Path(a.rom).name)}[/] [muted]({human_size(len(rom))})[/]")

    psg_file = find_psg_data()
    psg_data = psg_file.read_bytes() if psg_file else None
    if psg_data is None:
        ui.warn("[val]psg_data.raw[/] not found next to this script — pulse / noise instruments will be skipped")

    try:
        layout = SoundFontRipper.layout(len(rom), a.addresses)
    except ValueError as exc:
        ui.error("Invalid sound bank", str(exc))
        return 1
    total = sum(n for _a, n in layout)

    dump_fh: TextIO | None = open(a.dump, "w", encoding="utf-8") if a.dump else None
    try:
        ripper = SoundFontRipper(
            rom,
            sample_rate=a.sample_rate,
            main_volume=a.mv,
            gm_preset_names=a.gm,
            dump=dump_fh,
            psg_data=psg_data,
            goldensun_synth=load_goldensun_synth(),
        )
        t0 = time.perf_counter()
        with ui.make_progress() as prog:
            task = prog.add_task("", total=total)

            def _tick(bank: int, slot: int) -> None:
                prog.update(task, advance=1, description=f"[accent]bank {bank}[/] [muted]slot {slot:03d}[/]")

            ripper.build(a.addresses, on_instrument=_tick)
            prog.update(task, description=f"[accent]{escape(out.name)}[/] [muted]encoding samples…[/]")
            size = ripper.save(out)
            prog.update(task, description="[ok]SoundFont ready[/]")
    except Exception as exc:
        ui.error("SoundFont failed", str(exc))
        return 1
    finally:
        if dump_fh is not None:
            dump_fh.write("\n\n EOF")
            dump_fh.close()

    st = ripper.stats
    rows: list[tuple[str, object]] = [
        ("Output", f"[path]{escape(str(out))}[/]  [muted]({human_size(size)})[/]"),
        ("Banks", f"{st.banks}  [muted]({', '.join(f'0x{addr:x}' for addr, _n in layout[:4])}{'…' if len(layout) > 4 else ''})[/]"),
        ("Presets", f"{st.built}  [muted]({st.unused} empty, {st.skipped} skipped)[/]"),
        ("Samples", str(st.samples)),
        ("Sample rate", f"{a.sample_rate} Hz"),
        ("Time", human_time(time.perf_counter() - t0)),
    ]
    if a.dump:
        rows.append(("Instrument dump", f"[path]{escape(a.dump)}[/]"))
    ui.panel(UI.kv(rows), f"{ui.sym['ok']} SoundFont written", "green")
    for w in WARNINGS[:5]:
        ui.hint(f"{ui.sym['warn']} {escape(w)}")
    ui.console.print()
    return 0


def cmd_rip(ui: UI, a: argparse.Namespace) -> int:
    return rip_rom(
        ui, a.rom,
        out_dir=a.out, song_tbl_ptr=a.address or 0,
        gm=a.gm, xg=a.xg, rc=a.rc, sb=a.sb, raw=a.raw, verbose=a.verbose,
    )


# =============================================================================
#  COMMAND LINE
# =============================================================================

PROG = "gba_mus_ripper.py"

COMMANDS: dict[str, tuple[str, str]] = {
    "rip": ("Rip a whole ROM: every song → MIDI, every sound bank → SoundFont", f"{PROG} [rip] ROM [ADDRESS] [options]"),
    "detect": ("Find the Sappy sound engine and show its parameters", f"{PROG} detect ROM"),
    "song": ("Convert one song to a MIDI file", f"{PROG} song ROM OUT.mid ADDRESS [options]"),
    "soundfont": ("Build a SoundFont from one or more instrument banks", f"{PROG} soundfont ROM OUT.sf2 ADDRESS [ADDRESS ...] [options]"),
}
ALIASES = {"sf2": "soundfont", "sf": "soundfont"}

EXAMPLES: dict[str, list[tuple[str, str]]] = {
    "rip": [
        (f"{PROG} game.gba", "rip everything"),
        (f"{PROG} game.gba -o out/ --sb --gm", "per-bank folders, GM names"),
        (f"{PROG} game.gba 0x1A2B3C -o out/", "use a known song table"),
    ],
    "detect": [(f"{PROG} detect game.gba", "")],
    "song": [
        (f"{PROG} song game.gba title.mid 0x6F4E10", "GS-flavoured MIDI"),
        (f"{PROG} song game.gba title.mid 0x6F4E10 -b 3 --lv --sv", "bank 3, volume curves, vibrato"),
    ],
    "soundfont": [
        (f"{PROG} soundfont game.gba game.sf2 0x6A0000", "one bank"),
        (f"{PROG} soundfont game.gba game.sf2 0x6A0000 0x6A5000 --gm", "several banks, GM names"),
    ],
}


def _hexint(s: str) -> int:
    try:
        return int(s, 0)
    except ValueError:
        raise argparse.ArgumentTypeError(f"'{s}' is not a number (use e.g. 0x1A2B3C or 1715004)")


class RipParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        UI().error("Invalid usage", message, f"Run  {self.prog} --help  to see the available options.")
        raise SystemExit(2)


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    common.add_argument("-q", "--quiet", action="store_true", help="Only print errors")
    common.add_argument("--no-color", action="store_true", help="Disable colors")
    common.add_argument("--debug", action="store_true", help="Show full tracebacks on errors")

    root = RipParser(prog=PROG, add_help=False, allow_abbrev=False)
    sub = root.add_subparsers(dest="command", parser_class=RipParser)

    def mk(name: str, aliases: Sequence[str] = ()) -> argparse.ArgumentParser:
        p = sub.add_parser(name, aliases=list(aliases), parents=[common], add_help=False, allow_abbrev=False,
                           prog=f"{PROG} {name}")
        return p

    # rip
    p = mk("rip")
    p.add_argument("rom", metavar="ROM", help="Input .gba file")
    p.add_argument("address", metavar="ADDRESS", nargs="?", type=_hexint,
                   help="Song table address (skips engine detection), e.g. 0x1A2B3C")
    p.add_argument("-o", "--out", metavar="DIR", help="Output directory  (default: next to the ROM)")
    p.add_argument("-gm", "--gm", action="store_true", help="Name SoundFont presets after General MIDI instruments")
    p.add_argument("-xg", "--xg", action="store_true", help="Emit Yamaha XG instead of Roland GS MIDI headers")
    p.add_argument("-rc", "--rc", action="store_true", help="RC channel layout (drums on channel 16, no GS/XG header)")
    p.add_argument("-sb", "--sb", action="store_true", help="One folder (songs + .sf2) per sound bank")
    p.add_argument("-raw", "--raw", action="store_true", help="Keep raw volume / velocity / LFO values (no curves)")
    p.add_argument("-v", "--verbose", action="store_true", help="Print a per-song table")

    # detect
    p = mk("detect")
    p.add_argument("rom", metavar="ROM", help="Input .gba file")

    # song
    p = mk("song")
    p.add_argument("rom", metavar="ROM", help="Input .gba file")
    p.add_argument("out", metavar="OUT.mid", help="Output MIDI file")
    p.add_argument("address", metavar="ADDRESS", type=_hexint, help="Song address in the ROM, e.g. 0x6F4E10")
    p.add_argument("-b", "--bank", metavar="N", type=int, help="Write bank-select events for sound bank N")
    p.add_argument("-rc", "--rc", action="store_true", help="RC channel layout")
    p.add_argument("-gs", "--gs", action="store_true", help="Add Roland GS reset header")
    p.add_argument("-xg", "--xg", action="store_true", help="Add Yamaha XG reset header")
    p.add_argument("-lv", "--lv", action="store_true", help="Apply volume / velocity curves")
    p.add_argument("-sv", "--sv", action="store_true", help="Emulate synth vibrato / LFO / pitch-bend range")

    # soundfont
    p = mk("soundfont", aliases=["sf2", "sf"])
    p.add_argument("rom", metavar="ROM", help="Input .gba file")
    p.add_argument("out", metavar="OUT.sf2", help="Output SoundFont file")
    p.add_argument("addresses", metavar="ADDRESS", nargs="+", type=_hexint, help="Instrument bank address(es)")
    p.add_argument("-s", "--sample-rate", metavar="HZ", type=int, default=22050, help="Engine sample rate  (default: 22050)")
    p.add_argument("--mv", metavar="N", type=int, default=15, help="Engine main volume 1–15  (default: 15)")
    p.add_argument("-gm", "--gm", action="store_true", help="Name presets after General MIDI instruments")
    p.add_argument("--dump", metavar="FILE", help="Also write a detailed text dump of every instrument")
    return root


def _option_label(a: argparse.Action) -> str:
    flags = ", ".join(a.option_strings)
    if a.nargs != 0:
        flags += f" {a.metavar or a.dest.upper()}"
    return flags


def print_help(ui: UI, command: str | None = None) -> None:
    c = ui.console
    ui.banner()
    c.print()

    if command is None:
        c.print("[bold]USAGE[/]")
        c.print(f"  [accent]{PROG}[/] [muted]<command> \\[options][/]")
        c.print(f"  [accent]{PROG}[/] [muted]ROM \\[options][/]   [muted]# shorthand for 'rip'[/]")
        c.print()
        c.print("[bold]COMMANDS[/]")
        t = Table.grid(padding=(0, 3))
        t.add_column(style="accent", no_wrap=True)
        t.add_column()
        for name, (desc, _u) in COMMANDS.items():
            t.add_row(f"  {name}", desc)
        c.print(t)
        c.print()
        c.print("[bold]GLOBAL OPTIONS[/]")
        g = Table.grid(padding=(0, 3))
        g.add_column(style="accent", no_wrap=True)
        g.add_column()
        g.add_row("  -q, --quiet", "Only print errors")
        g.add_row("  --no-color", "Disable colors")
        g.add_row("  --debug", "Show full tracebacks")
        g.add_row("  -h, --help", "Show help (also works after a command)")
        g.add_row("  --version", "Show version")
        c.print(g)
        c.print()
        c.print("[bold]EXAMPLES[/]")
        for cmd_examples in (EXAMPLES["rip"][:2], EXAMPLES["detect"], EXAMPLES["song"][:1]):
            for ex, note in cmd_examples:
                c.print(f"  [muted]$[/] {escape(ex)}" + (f"   [muted]# {note}[/]" if note else ""))
        c.print()
        c.print(f"  [muted]Run[/] [accent]{PROG} <command> --help[/] [muted]for the options of a command.[/]")
        c.print()
        return

    desc, usage = COMMANDS[command]
    parser = build_parser()._subparsers._group_actions[0].choices[command]  # type: ignore[union-attr]
    c.print(f"[bold]{command.upper()}[/]  [muted]{desc}[/]")
    c.print()
    c.print("[bold]USAGE[/]")
    c.print(f"  [accent]{escape(usage)}[/]")
    c.print()

    positionals = [a for a in parser._actions if not a.option_strings]
    shared = {"quiet", "no_color", "debug"}
    options = [a for a in parser._actions if a.option_strings]
    options.sort(key=lambda a: a.dest in shared)  # command-specific options first
    if positionals:
        c.print("[bold]ARGUMENTS[/]")
        t = Table.grid(padding=(0, 3))
        t.add_column(style="accent", no_wrap=True)
        t.add_column()
        for a in positionals:
            t.add_row(f"  {a.metavar or a.dest}", a.help or "")
        c.print(t)
        c.print()
    c.print("[bold]OPTIONS[/]")
    t = Table.grid(padding=(0, 3))
    t.add_column(style="accent", no_wrap=True)
    t.add_column()
    for a in options:
        t.add_row(f"  {_option_label(a)}", escape(a.help or ""))
    t.add_row("  -h, --help", "Show this help")
    c.print(t)
    c.print()
    c.print("[bold]EXAMPLES[/]")
    for ex, note in EXAMPLES.get(command, []):
        c.print(f"  [muted]$[/] {escape(ex)}" + (f"   [muted]# {note}[/]" if note else ""))
    c.print()


def _normalize_argv(argv: list[str]) -> list[str]:
    """Accept the legacy single-dash forms of the original tools (e.g. -mv15)."""
    out: list[str] = []
    for a in argv:
        m = re.fullmatch(r"-mv(\d+)", a)
        out.extend(["--mv", m.group(1)] if m else [a])
    return out


def main(argv: list[str] | None = None) -> int:
    args = _normalize_argv(list(sys.argv[1:] if argv is None else argv))
    quiet_ui = UI()

    if not args or args[0] in ("-h", "--help", "help"):
        print_help(quiet_ui)
        return 0
    if "--version" in args:
        quiet_ui.console.print(f"{APP_NAME} {__version__}")
        return 0

    if args[0] in ALIASES:
        args[0] = ALIASES[args[0]]
    if args[0] not in COMMANDS:
        args.insert(0, "rip")  # legacy / shorthand:  gba_mus_ripper.py game.gba [options]

    if "-h" in args or "--help" in args:
        print_help(quiet_ui, args[0])
        return 0

    parser = build_parser()
    a = parser.parse_args(args)
    if a.command in ALIASES:
        a.command = ALIASES[a.command]

    ui = UI(quiet=a.quiet, no_color=a.no_color)
    ui.banner()

    handlers = {"rip": cmd_rip, "detect": cmd_detect, "song": cmd_song, "soundfont": cmd_soundfont}
    try:
        return handlers[a.command](ui, a)
    except KeyboardInterrupt:
        ui.err.print("\n[warn]Interrupted.[/]")
        return 130
    except Exception as exc:  # last-resort safety net
        if a.debug:
            raise
        ui.error("Unexpected error", f"{exc.__class__.__name__}: {exc}", "Re-run with --debug for a full traceback.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
