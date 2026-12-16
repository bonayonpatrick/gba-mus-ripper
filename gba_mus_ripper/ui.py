"""Terminal user interface: all console output goes through the UI class.

Built on top of ``rich``; this module has no dependency on the rest of the
package other than the standard library.
"""

from __future__ import annotations

import sys
from contextlib import contextmanager
from typing import Iterable, Iterator

from . import __version__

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

__all__ = ["UI", "THEME", "gradient_text", "hx", "escape", "Align", "Group", "Panel", "Table", "Text", "Tree", "box"]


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

