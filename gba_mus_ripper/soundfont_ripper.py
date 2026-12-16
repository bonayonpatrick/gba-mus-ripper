"""Sappy voicegroups -> SoundFont 2 (.sf2).

Extracts one or more instrument banks ("voicegroups") from a ROM into a
single SoundFont file, with optional per-instrument text dump and progress
callback for the CLI's progress bar.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, TextIO

from .gba_instr import GBAInstr, InstData
from .sf2 import SF2
from .sf2_types import SFGenerator
from .utils import hex_str

__all__ = ["GENERAL_MIDI_INSTR_NAMES", "SoundFontStats", "SoundFontRipper"]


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

