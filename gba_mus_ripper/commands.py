"""Orchestration: what each CLI command actually does.

This module ties together ROM loading, Sappy detection, the song ripper and
the SoundFont ripper, and prints progress/results through the UI. The
``cli`` module calls straight into the four ``cmd_*`` functions here.
"""

from __future__ import annotations

import struct
import time
from dataclasses import dataclass
from pathlib import Path

from .sappy_detector import SAMPLE_RATES, SappyEngineInfo, SappyNotFound, SR_LOOKUP, detect_sappy
from .song_ripper import SongRipper
from .soundfont_ripper import SoundFontRipper, SoundFontStats
from .ui import UI, Align, Group, Panel, Table, Text, Tree, box, escape, hx
from .utils import WARNINGS, _dec4, find_psg_data, human_size, human_time, load_goldensun_synth

__all__ = [
    "load_rom", "show_engine", "SongRecord", "rip_rom",
    "cmd_detect", "cmd_song", "cmd_soundfont", "cmd_rip",
]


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


