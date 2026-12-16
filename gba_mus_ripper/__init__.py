"""
GBA Mus Ripper
==============

Rips music from Game Boy Advance games that use the Nintendo "Sappy" (m4a /
MusicPlayer2000) sound engine:

    ROM  ──►  song sequences  ──►  Standard MIDI files   (.mid)
         └─►  instrument banks ─►  SoundFont 2 files      (.sf2)

This package is organized as:

    utils              small helpers, embedded/bundled binary data
    ui                 terminal output (rich-based)
    sf2_types          SoundFont 2 enums / value types
    midi               Standard MIDI File (format 0) writer
    sf2                SoundFont 2.1 file assembler
    gba_samples        ROM samples      -> SoundFont samples
    gba_instr          ROM voicegroups  -> SoundFont instruments
    sappy_detector     locates the Sappy sound engine inside a ROM
    song_ripper        Sappy sequence   -> MIDI
    soundfont_ripper   Sappy voicegroups -> SF2
    commands           orchestration: what each CLI command actually does
    cli                argument parsing / help text / entry point

Original tools (c) 2012-2015 Bregalad, loveemu.
"""

from __future__ import annotations

__version__ = "2.1"
APP_NAME = "GBA Mus Ripper"

__all__ = ["__version__", "APP_NAME"]
