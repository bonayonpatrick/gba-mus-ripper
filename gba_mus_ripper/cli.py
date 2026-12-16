"""Argument parsing, help text and the ``main()`` entry point."""

from __future__ import annotations

import argparse
import re
import sys
from typing import NoReturn, Sequence

from . import APP_NAME, __version__
from .commands import cmd_detect, cmd_rip, cmd_song, cmd_soundfont
from .ui import UI, Table, escape

__all__ = [
    "PROG", "COMMANDS", "ALIASES", "EXAMPLES",
    "build_parser", "print_help", "main",
]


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
