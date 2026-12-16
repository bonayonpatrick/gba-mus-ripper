"""Locates the Sappy (m4a / MusicPlayer2000) sound engine inside a GBA ROM."""

from __future__ import annotations

import struct
from dataclasses import dataclass

__all__ = [
    "SR_LOOKUP", "SAMPLE_RATES", "SappyNotFound", "SoundEngineParams", "SappyEngineInfo",
    "m4a_searchblock", "parse_sound_engine_param", "test_pointer_validity", "detect_sappy",
]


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


