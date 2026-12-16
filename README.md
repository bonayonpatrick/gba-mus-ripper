# GBA Mus Ripper

Rips music out of Game Boy Advance games that use the Nintendo **Sappy** sound engine (also called m4a / MusicPlayer2000, used by a large share of commercial GBA games).

```
ROM  ──►  every song          ──►  Standard MIDI files   (.mid)
     └─►  every instrument bank ──►  SoundFont 2 files      (.sf2)
```

Load the `.mid` files with the matching `.sf2` in any MIDI player or DAW (VLC with a soundfont, FluidSynth, VirtualMIDISynth, Reaper, etc.) and you get the game's music with the game's own instruments.

The whole tool is a single Python file with a colourful, progress-bar command-line interface.

---

## Requirements

- Python 3.9 or newer
- The `rich` package:

  ```
  pip install rich
  ```

- A GBA ROM dump you own (`.gba`)

## Files

| File | Required | Purpose |
|------|----------|---------|
| `main.py` | yes | The program |
| `psg_data.raw` | recommended | Game Boy pulse / noise samples. Keep it **in the same folder** as the script. Without it, those instruments are skipped (the program warns you). |

(The small Golden Sun synth data is built into the script.)

---

## Quick start

Rip everything from a ROM:

```
python main.py game.gba -o output
```

That's it. The program finds the sound engine, locates the song table, converts every song to MIDI, and builds the SoundFont. When it finishes you'll have:

```
output/
├── song0000.mid
├── song0001.mid
├── ...
└── game.sf2
```

Open any `.mid` with `game.sf2` as its soundfont.

> If you leave out `-o`, files are written **next to the ROM**.

---

## Commands

Run `python main.py` with no arguments, or add `-h` to any command, to see the built-in help.

### `rip` — whole ROM (default)

```
python main.py [rip] ROM [ADDRESS] [options]
```

`rip` is the default, so `python main.py game.gba` works.

| Option | What it does |
|--------|--------------|
| `-o, --out DIR` | Output folder (default: next to the ROM) |
| `ADDRESS` | Song table address, e.g. `0x1A2B3C`. Skips engine detection (see [Troubleshooting](#troubleshooting)) |
| `-gm, --gm` | Name SoundFont presets after General MIDI instruments (Piano, Violin…) instead of `Type 0 @0x...` |
| `-xg, --xg` | Use Yamaha XG instead of Roland GS MIDI headers |
| `-rc, --rc` | RC channel layout (drums on channel 16, no GS/XG header) |
| `-sb, --sb` | One folder per sound bank, each with its own songs and `.sf2` |
| `-raw, --raw` | Keep raw volume / velocity / LFO values (no curve conversion) |
| `-v, --verbose` | Print a per-song table (tracks, max notes, loop, size) |

### `detect` — inspect the sound engine

```
python main.py detect game.gba
```

Shows where the engine lives and its settings (sample rate, polyphony, main volume, song table address). Useful to check whether a ROM is compatible before ripping.

### `song` — convert one song

```
python main.py song ROM OUT.mid ADDRESS [options]
```

| Option | What it does |
|--------|--------------|
| `-b, --bank N` | Write bank-select events for sound bank `N` |
| `-gs, --gs` | Add a Roland GS reset header |
| `-xg, --xg` | Add a Yamaha XG reset header |
| `-rc, --rc` | RC channel layout |
| `-lv, --lv` | Apply volume / velocity curves |
| `-sv, --sv` | Emulate synth vibrato / LFO / pitch-bend range |

The result panel prints the song's **instrument bank address**, which you can feed straight into the `soundfont` command.

### `soundfont` — build a SoundFont

```
python main.py soundfont ROM OUT.sf2 ADDRESS [ADDRESS ...] [options]
```

(`sf2` and `sf` also work as the command name.)

| Option | What it does |
|--------|--------------|
| `-s, --sample-rate HZ` | Engine sample rate (default `22050`) |
| `--mv N` | Engine main volume, 1–15 (default `15`) |
| `-gm, --gm` | General MIDI preset names |
| `--dump FILE` | Also write a detailed text dump of every instrument |

### Options available on every command

| Option | What it does |
|--------|--------------|
| `-q, --quiet` | Print only errors |
| `--no-color` | Disable colours |
| `--debug` | Show full Python tracebacks on errors |
| `-h, --help` | Show help |
| `--version` | Show the version |

---

## Output layouts

### Default (single SoundFont)

```
output/
├── song0000.mid … songNNNN.mid
└── <romname>.sf2
```

All sound banks are packed into one `.sf2`. Each MIDI contains bank-select events so it picks the right bank automatically. Best for everyday listening.

### Per-bank (`--sb`)

```
output/
├── soundbank_0000/
│   ├── song0000.mid …
│   └── soundbank_0000.sf2
├── soundbank_0001/
│   └── …
```

Each folder is self-contained: its songs go with its own `.sf2`. Handy when you want to edit one bank's instruments or keep games with many banks tidy.

---

## Examples

```bash
# Everything, General MIDI preset names, into ./music
python main.py game.gba -o music --gm

# One folder per sound bank, with a per-song table
python main.py game.gba -o music --sb -v

# Check a ROM first
python main.py detect game.gba

# Use a song table address you found yourself
python main.py game.gba 0x1A2B3C -o music

# A single song, then its SoundFont
python main.py song game.gba title.mid 0x6F4E10 -b 0 --lv --sv
python main.py soundfont game.gba title.sf2 0x6A0000

# Quiet mode for scripts (only errors are printed)
python main.py game.gba -o music -q
```

Older single-dash spellings from the original tools still work, for example `-sb`, `-gm`, `-b0`, `-s22050` and `-mv15`.

---

## Reading the output

While running you'll see four stages:

1. **Sound engine** — detection result (or the manual address you gave).
2. **Song table** — how many songs and sound banks were found.
3. **Sequences → MIDI** — progress bar; any song that fails is listed with the reason, and the rip continues.
4. **Instruments → SoundFont** — progress bar, then a summary of presets and samples.

The final panel shows counts, sizes, time taken and a tree of the files written. Notes:

- **"empty" presets** are unused instrument slots, which is normal.
- **"skipped"** instruments were unsupported or invalid.
- **"truncated"** songs hit a safety length limit.

---

## Troubleshooting

**"No sound engine was found" / "Only a partial sound engine was found"**
The ROM probably doesn't use Sappy, or the engine was modified. If you know where the song table is (from a hex editor or another tool), pass its address: `python main.py game.gba 0x...`. In that mode the sample rate defaults to 22050 Hz and main volume to 15.

**"psg_data.raw not found"**
Put `psg_data.raw` in the same folder as `main.py` (or run the script from the folder that contains it). Otherwise Game Boy pulse and noise instruments are silent.

**Some songs failed**
Table entries can point at junk or at non-song data. Failures are listed with a reason; the other songs are unaffected.

**Music sounds too quiet or too loud**
Try `--raw` to skip the volume/velocity curves, or drop the `-raw` flag if you used it. For `soundfont`, adjust `--mv`.

**Drums sound wrong in my player**
Try `--xg` (for XG-capable synths) or `--rc` (drums on channel 16) instead of the default GS layout.

**Wrong pitch or speed of samples**
For `soundfont`, make sure `-s` matches the engine's sample rate (the `detect` command shows it).

**`ModuleNotFoundError: rich`**
Run `pip install rich`.

---

## Credits

This tool builds on the original **GBA Mus Ripper** by **berg8793**:
<https://github.com/berg8793/gba-mus-ripper>

That project is itself based on the GBA ROM sequence and sound font rippers by **Bregalad**, and the Sappy engine detector by **Bregalad and loveemu**. This version is a Python port merged into a single file with a reworked command-line interface.

Only rip music from games you own, and respect the copyright of the original composers and publishers.
