"""Sappy sequence -> MIDI.

Stateful, per-song converter: feed it a ROM and a song address, get back a
Standard MIDI file plus a small :class:`SongResult` summary.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass
from pathlib import Path

from .midi import MIDI

__all__ = ["LEN_TBL", "SongResult", "SongRipper"]


# =============================================================================
#  SONG RIPPER  (Sappy sequence  ->  MIDI)
# =============================================================================

LEN_TBL: tuple[int, ...] = (
    0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15,
    16, 17, 18, 19, 20, 21, 22, 23, 24, 28, 30, 32, 36,
    40, 42, 44, 48, 52, 54, 56, 60, 64, 66, 68, 72, 76, 78,
    80, 84, 88, 90, 92, 96,
)


@dataclass
class SongResult:
    """Outcome of converting a single song."""

    tracks: int
    max_notes: int
    looped: bool
    size: int                 # bytes written
    instr_bank_address: int   # ROM offset of the song's instrument bank
    timed_out: bool = False


@dataclass
class _ActiveNote:
    chn: int
    counter: int
    key: int
    vel: int
    event_made: bool = False


class SongRipper:
    """Stateful Sappy sequence-to-MIDI converter."""

    def __init__(
        self,
        rom_data: bytes,
        *,
        bank_number: int = 0,
        bank_used: bool = False,
        rc: bool = False,
        gs: bool = False,
        xg: bool = False,
        lv: bool = False,
        sv: bool = False,
    ) -> None:
        self.rom = rom_data
        self.bank_number = bank_number
        self.bank_used = bank_used
        self.rc = rc
        self.gs = gs
        self.xg = xg
        self.lv = lv
        self.sv = sv

        self.midi = MIDI(24)
        self.track_ptr = [0] * 16
        self.last_cmd = [0] * 16
        self.last_key = [0] * 16
        self.last_vel = [0] * 16
        self.counter = [0] * 16
        self.return_ptr = [0] * 16
        self.key_shift = [0] * 16
        self.return_flag = [False] * 16
        self.track_completed = [False] * 16
        self.end_flag = False
        self.loop_flag = False
        self.loop_adr = 0

        self.lfo_delay_ctr = [0] * 16
        self.lfo_delay = [0] * 16
        self.lfo_depth = [0] * 16
        self.lfo_type = [0] * 16
        self.lfo_flag = [False] * 16
        self.lfo_hack = [False] * 16

        self.simultaneous_notes_ctr = 0
        self.simultaneous_notes_max = 0
        self.notes_playing: list[_ActiveNote] = []

    def _read_u8(self, offset: int) -> int:
        if offset < 0 or offset >= len(self.rom):
            raise IndexError(f"ROM read out of bounds at 0x{offset:x}")
        return self.rom[offset]

    def _read_gba_ptr(self, offset: int) -> int:
        if offset < 0 or offset + 4 > len(self.rom):
            raise IndexError(f"ROM pointer read out of bounds at 0x{offset:x}")
        return struct.unpack_from("<I", self.rom, offset)[0] & 0x3FFFFFF

    @staticmethod
    def _signed_i8(val: int) -> int:
        val &= 0xFF
        return val - 256 if val >= 128 else val

    def _add_simultaneous_note(self) -> None:
        self.simultaneous_notes_ctr += 1
        if self.simultaneous_notes_ctr > self.simultaneous_notes_max:
            self.simultaneous_notes_max = self.simultaneous_notes_ctr

    def _start_lfo(self, track: int) -> None:
        if self.sv and self.lfo_delay[track] != 0:
            self.lfo_delay_ctr[track] = self.lfo_delay[track]

    def _stop_lfo(self, track: int) -> None:
        if self.sv and self.lfo_flag[track]:
            if self.lfo_type[track] == 0:
                self.midi.add_controller(track, 1, 0)
            else:
                self.midi.add_chanaft(track, 0)
            self.lfo_flag[track] = False
        else:
            self.lfo_delay_ctr[track] = 0

    def _process_lfo(self, track: int) -> None:
        if self.sv and self.lfo_delay_ctr[track] != 0:
            self.lfo_delay_ctr[track] -= 1
            if self.lfo_delay_ctr[track] == 0:
                val = (self.lfo_depth[track] * 8) if self.lfo_depth[track] < 16 else 127
                if self.lfo_type[track] == 0:
                    self.midi.add_controller(track, 1, val)
                else:
                    self.midi.add_chanaft(track, val)
                self.lfo_flag[track] = True

    def _spawn_note(self, chn: int, length: int, key: int, vel: int) -> None:
        note = _ActiveNote(chn=chn, counter=length, key=key, vel=vel, event_made=False)
        self._start_lfo(chn)
        self._add_simultaneous_note()
        self.notes_playing.insert(0, note)

    def _tick(self, track_amnt: int) -> bool:
        remaining: list[_ActiveNote] = []
        for n in self.notes_playing:
            expired = False
            if n.counter > 0:
                n.counter -= 1
                if n.counter == 0:
                    self.midi.add_note_off(n.chn, n.key, n.vel)
                    self._stop_lfo(n.chn)
                    self.simultaneous_notes_ctr -= 1
                    expired = True
            if not expired and n.counter >= 0:
                remaining.append(n)
        self.notes_playing = remaining

        for track in range(track_amnt):
            self.counter[track] -= 1
            while self.track_ptr[track] != 0 and not self.end_flag and self.counter[track] <= 0:
                if (
                    track == 0
                    and self.loop_flag
                    and not self.return_flag[0]
                    and not self.track_completed[0]
                    and self.track_ptr[0] == self.loop_adr
                ):
                    self.midi.add_marker("loopStart")
                self._process_event(track)

        for track in range(track_amnt):
            self._process_lfo(track)

        if all(self.track_completed[:track_amnt]):
            return False

        for n in self.notes_playing:
            if not n.event_made:
                self.midi.add_note_on(n.chn, n.key, n.vel)
                n.event_made = True

        self.midi.clock()
        return True

    def _process_event(self, track: int) -> None:
        ptr = self.track_ptr[track]
        command = self._read_u8(ptr)
        ptr += 1
        self.track_ptr[track] = ptr

        if command < 0x80:
            arg1 = command
            command = self.last_cmd[track]
        elif command <= 0xB0:
            self.counter[track] = LEN_TBL[command - 0x80]
            return
        elif command == 0xB1:
            self.track_ptr[track] = 0
            self.track_completed[track] = True
            return
        elif command == 0xB2:
            self.track_ptr[track] = self._read_gba_ptr(ptr)
            self.track_completed[track] = True
            return
        elif command == 0xB3:
            addr = self._read_gba_ptr(ptr)
            self.return_ptr[track] = ptr + 4
            self.track_ptr[track] = addr
            self.return_flag[track] = True
            return
        elif command == 0xB4:
            if self.return_flag[track]:
                self.track_ptr[track] = self.return_ptr[track]
                self.return_flag[track] = False
            return
        elif command == 0xBB:
            tempo = 2 * self._read_u8(ptr)
            self.track_ptr[track] = ptr + 1
            if tempo > 0:
                self.midi.add_tempo(tempo)
            return
        else:
            self.last_cmd[track] = command
            arg1 = self._read_u8(ptr)
            self.track_ptr[track] = ptr + 1

        if command >= 0xD0:
            len_ofs = 0
            if arg1 < 0x80:
                key = arg1
                self.last_key[track] = key
                arg2 = self._read_u8(self.track_ptr[track])
                if arg2 < 0x80:
                    vel = arg2
                    self.last_vel[track] = vel
                    self.track_ptr[track] += 1
                    arg3 = self._read_u8(self.track_ptr[track])
                    if arg3 < 0x80:
                        len_ofs = arg3
                        self.track_ptr[track] += 1
                else:
                    vel = self.last_vel[track]
            else:
                key = self.last_key[track]
                vel = self.last_vel[track]
                self.track_ptr[track] -= 1

            if self.lv:
                vel = int(math.sqrt(127.0 * vel))

            note_len = LEN_TBL[command - 0xD0 + 1] + len_ofs
            self._spawn_note(track, note_len, key + self.key_shift[track], vel)
            return

        if command == 0xBC:
            self.key_shift[track] = self._signed_i8(arg1)
        elif command == 0xBD:
            if self.bank_used:
                if not self.xg:
                    self.midi.add_controller(track, 0, self.bank_number)
                else:
                    self.midi.add_controller(track, 0, self.bank_number >> 7)
                    self.midi.add_controller(track, 32, self.bank_number & 0x7F)
            self.midi.add_pchange(track, arg1)
        elif command == 0xBE:
            volume = int(math.sqrt(127.0 * arg1)) if self.lv else arg1
            self.midi.add_controller(track, 7, volume)
        elif command == 0xBF:
            self.midi.add_controller(track, 10, arg1)
        elif command == 0xC0:
            self.midi.add_pitch_bend(track, arg1, msb_only=True)
        elif command == 0xC1:
            if self.sv:
                self.midi.add_rpn(track, 0, arg1, msb_only=True)
            else:
                self.midi.add_controller(track, 20, arg1)
        elif command == 0xC2:
            if self.sv:
                self.midi.add_nrpn(track, 136, arg1, msb_only=True)
            else:
                self.midi.add_controller(track, 21, arg1)
        elif command == 0xC3:
            if self.sv:
                self.lfo_delay[track] = arg1
            else:
                self.midi.add_controller(track, 26, arg1)
        elif command == 0xC4:
            if self.sv:
                if self.lfo_delay[track] == 0 and self.lfo_hack[track]:
                    val = 127 if arg1 > 12 else 10 * arg1
                    if self.lfo_type[track] == 0:
                        self.midi.add_controller(track, 1, val)
                    else:
                        self.midi.add_chanaft(track, val)
                    self.lfo_flag[track] = True
                self.lfo_depth[track] = arg1
                self.lfo_hack[track] = True
            else:
                self.midi.add_controller(track, 1, arg1)
        elif command == 0xC5:
            if self.sv:
                self.lfo_type[track] = arg1
            else:
                self.midi.add_controller(track, 22, arg1)
        elif command == 0xC8:
            if self.sv:
                self.midi.add_rpn(track, 1, arg1, msb_only=True)
            else:
                self.midi.add_controller(track, 24, arg1)
        elif command == 0xCE:
            vel = 0
            if arg1 < 0x80:
                key = arg1
                self.last_key[track] = key
            else:
                key = self.last_key[track]
                vel = self.last_vel[track]
                self.track_ptr[track] -= 1
            self.midi.add_note_off(track, key + self.key_shift[track], vel)
            self._stop_lfo(track)
            self.simultaneous_notes_ctr -= 1
        elif command == 0xCF:
            if arg1 < 0x80:
                key = arg1
                self.last_key[track] = key
                arg2 = self._read_u8(self.track_ptr[track])
                if arg2 < 0x80:
                    vel = arg2
                    self.last_vel[track] = vel
                    self.track_ptr[track] += 1
                else:
                    vel = self.last_vel[track]
            else:
                key = self.last_key[track]
                vel = self.last_vel[track]
                self.track_ptr[track] -= 1

            if self.lv:
                vel = int(math.sqrt(127.0 * vel))
            self._spawn_note(track, -1, key + self.key_shift[track], vel)

    def rip(self, base_address: int, out_mid_path: str | Path) -> SongResult:
        if base_address < 0 or base_address + 8 > len(self.rom):
            raise ValueError(f"Can't seek to the base address 0x{base_address:x}.")

        track_amnt = self.rom[base_address]
        if track_amnt < 1 or track_amnt > 16:
            raise ValueError(f"Invalid amount of tracks {track_amnt}! (must be 1-16).")

        if self.rc:
            self.midi.chn_reorder[9] = 15
            for j in range(10, 16):
                self.midi.chn_reorder[j] = j - 1

        if self.gs:
            self.midi.add_sysex(bytes([0x41, 0x10, 0x42, 0x12, 0x40, 0x00, 0x7F, 0x00, 0x41]))
            self.midi.add_sysex(bytes([0x41, 0x10, 0x42, 0x12, 0x40, 0x10, 0x15, 0x00, 0x1B]))

        if self.xg:
            self.midi.add_sysex(bytes([0x43, 0x10, 0x4C, 0x00, 0x00, 0x7E, 0x00]))

        self.midi.add_marker("Converted by SequenceRipper 2.0")

        reverb = self._signed_i8(self.rom[base_address + 3])
        instr_bank_address = self._read_gba_ptr(base_address + 4)

        for i in range(track_amnt):
            self.track_ptr[i] = self._read_gba_ptr(base_address + 8 + i * 4)
            self.lfo_depth[i] = 0
            self.lfo_delay[i] = 0
            self.lfo_flag[i] = False

            if reverb < 0:
                rev_val = int(math.sqrt((reverb & 0x7F) * 127.0)) if self.lv else (reverb & 0x7F)
                self.midi.add_controller(i, 91, rev_val)

        scan_start = (self.track_ptr[1] - 9) if track_amnt > 1 else (base_address - 9)
        if scan_start >= 0:
            for i in range(5):
                if scan_start + i + 4 <= len(self.rom) and self.rom[scan_start + i] == 0xB2:
                    self.loop_flag = True
                    self.loop_adr = self._read_gba_ptr(scan_start + i + 1)
                    break

        timed_out = False
        timeout = 100_000
        while self._tick(track_amnt):
            timeout -= 1
            if timeout <= 0:
                timed_out = True
                break

        if self.loop_flag:
            self.midi.add_marker("loopEnd")

        size = self.midi.write(out_mid_path)
        return SongResult(
            tracks=track_amnt,
            max_notes=self.simultaneous_notes_max,
            looped=self.loop_flag,
            size=size,
            instr_bank_address=instr_bank_address,
            timed_out=timed_out,
        )

