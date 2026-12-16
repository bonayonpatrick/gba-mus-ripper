"""ROM samples -> SoundFont samples."""

from __future__ import annotations

import math
import struct

from .sf2 import SF2
from .sf2_types import SampleType
from .utils import WARNINGS, hex_str

__all__ = ["GBASamples"]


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

