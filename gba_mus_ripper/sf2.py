"""SoundFont 2.1 file assembler.

Builds up the preset/instrument/sample headers in memory and serializes a
complete RIFF ``.sf2`` payload with :meth:`SF2.write`.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from .sf2_types import RangesType, SampleType, SFGenerator, SFModulator, SFSampleLink, SFTransform

__all__ = ["SF2"]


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

