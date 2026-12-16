"""SoundFont 2 enums and small value types used across the sf2/* modules."""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum

__all__ = [
    "SampleType", "RangesType", "SFSampleLink", "SFGenerator", "SFModulator", "SFTransform",
]


# =============================================================================
#  SOUNDFONT 2 TYPES
# =============================================================================

class SampleType(IntEnum):
    UNSIGNED_8 = 0
    SIGNED_8 = 1
    SIGNED_16 = 2
    GAMEBOY_CH3 = 3
    BDPCM = 4


@dataclass(frozen=True)
class RangesType:
    byLo: int
    byHi: int

    def to_u16(self) -> int:
        return (self.byLo & 0xFF) | ((self.byHi & 0xFF) << 8)


class SFSampleLink(IntEnum):
    monoSample = 1
    rightSample = 2
    leftSample = 4
    linkedSample = 8


class SFGenerator(IntEnum):
    _null = 0
    startAddrsOffset = 0
    endAddrsOffset = 1
    startloopAddrsOffset = 2
    endloopAddrsOffset = 3
    startAddrsCoarseOffset = 4
    modLfoToPitch = 5
    vibLfoToPitch = 6
    modEnvToPitch = 7
    initialFilterFc = 8
    initialFilterQ = 9
    modLfoToFilterFc = 10
    modEnvToFilterFc = 11
    endAddrsCoarseOffset = 12
    modLfoToVolume = 13
    chorusEffectsSend = 15
    reverbEffectsSend = 16
    pan = 17
    delayModLFO = 21
    freqModLFO = 22
    delayVibLFO = 23
    freqVibLFO = 24
    delayModEnv = 25
    attackModEnv = 26
    holdModEnv = 27
    decayModEnv = 28
    sustainModEnv = 29
    releaseModEnv = 30
    keynumToModEnvHold = 31
    keynumToModEnvDecay = 32
    delayVolEnv = 33
    attackVolEnv = 34
    holdVolEnv = 35
    decayVolEnv = 36
    sustainVolEnv = 37
    releaseVolEnv = 38
    keynumToVolEnvHold = 39
    keynumToVolEnvDecay = 40
    instrument = 41
    keyRange = 43
    velRange = 44
    startloopAddrsCoarseOffset = 45
    keynum = 46
    velocity = 47
    initialAttenuation = 48
    endloopAddrsCoarseOffset = 50
    coarseTune = 51
    fineTune = 52
    sampleID = 53
    sampleModes = 54
    scaleTuning = 56
    exclusiveClass = 57
    overridingRootKey = 58
    endOper = 60


class SFModulator(IntEnum):
    _null = 0
    none = 0
    noteOnVelocity = 1
    noteOnKey = 2
    polyPressure = 10
    chnPressure = 13
    pitchWheel = 14
    ptchWeelSensivity = 16


class SFTransform(IntEnum):
    _null = 0
    linear = 0
    concave = 1
    convex = 2


