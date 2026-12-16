"""Standard MIDI File (Format 0) writer, driven by an internal tick counter."""

from __future__ import annotations

import struct
from enum import IntEnum
from pathlib import Path
from typing import BinaryIO

__all__ = ["MIDIEventType", "MIDI"]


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

