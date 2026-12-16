"""ROM voicegroups -> SoundFont instruments."""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass

from .gba_samples import GBASamples
from .sf2 import SF2
from .sf2_types import SFGenerator
from .utils import hex_str

__all__ = ["InstData", "GBAInstr"]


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

