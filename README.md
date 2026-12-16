# GBA Mus Ripper

Rips music out of Game Boy Advance games that use the Nintendo **Sappy** sound engine (also called m4a / MusicPlayer2000, used by a large share of commercial GBA games).

```
ROM  ──►  every song          ──►  Standard MIDI files   (.mid)
     └─►  every instrument bank ──►  SoundFont 2 files      (.sf2)
```

Load the `.mid` files with the matching `.sf2` in any MIDI player or DAW (VLC with a soundfont, FluidSynth, VirtualMIDISynth, Reaper, etc.) and you get the game's music with the game's own instruments.

The tool is a small Python package (`gba_mus_ripper/`) with a colourful, progress-bar command-line interface.

---

## Project layout

```
gba-mus-ripper/
├── pyproject.toml
├── requirements.txt
├── LICENSE
├── README.md
└── gba_mus_ripper/
    ├── __init__.py         version + package docstring
    ├── __main__.py         lets you run `python -m gba_mus_ripper`
    ├── cli.py               argument parsing, help text, main()
    ├── commands.py          orchestration — what each CLI command does
    ├── sappy_detector.py    locates the Sappy sound engine in a ROM
    ├── song_ripper.py       Sappy sequence      -> MIDI
    ├── soundfont_ripper.py  Sappy voicegroups   -> SF2
    ├── gba_instr.py         ROM voicegroups     -> SF2 instruments
    ├── gba_samples.py       ROM samples         -> SF2 samples
    ├── sf2.py                SoundFont 2.1 file assembler
    ├── sf2_types.py          SoundFont 2 enums / value types
    ├── midi.py               Standard MIDI File (format 0) writer
    ├── ui.py                 terminal UI (rich-based)
    ├── utils.py              small helpers + embedded/bundled binary data
    └── data/
        └── psg_data.raw      Game Boy pulse / noise samples (bundled)
```

Each module is focused on one stage of the pipeline, and the dependency
graph only ever points "downward" (e.g. `song_ripper` depends on `midi`,
never the other way round) — see the docstring at the top of each file for
what it does and what it imports.

`psg_data.raw` now ships **inside the package** (`gba_mus_ripper/data/`), so
you no longer need to keep a loose copy next to a script. The Golden Sun
synth data is still tiny enough to stay embedded directly in `utils.py`.

---

## Installing

### Option A — editable install (recommended for development)

```bash
pip install -e .
```

This installs the `rich` dependency, registers the package, and adds a
`gba-mus-ripper` command to your PATH.

### Option B — just install dependencies and run in place

```bash
pip install -r requirements.txt
python -m gba_mus_ripper game.gba -o output
```

Either way you need:

- Python 3.9 or newer
- The `rich` package (installed automatically by either option above)
- A GBA ROM dump you own (`.gba`)

---

## Quick start

Rip everything from a ROM:

```bash
gba-mus-ripper game.gba -o output
# or, without installing:
python -m gba_mus_ripper game.gba -o output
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

Run `gba-mus-ripper` with no arguments, or add `-h` to any command, to see the built-in help.

### `rip` — whole ROM (default)

```
gba-mus-ripper [rip] ROM [ADDRESS] [options]
```

`rip` is the default, so `gba-mus-ripper game.gba` works.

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
gba-mus-ripper detect game.gba
```

Shows where the engine lives and its settings (sample rate, polyphony, main volume, song table address). Useful to check whether a ROM is compatible before ripping.

### `song` — convert one song

```
gba-mus-ripper song ROM OUT.mid ADDRESS [options]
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
gba-mus-ripper soundfont ROM OUT.sf2 ADDRESS [ADDRESS ...] [options]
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
gba-mus-ripper game.gba -o music --gm

# One folder per sound bank, with a per-song table
gba-mus-ripper game.gba -o music --sb -v

# Check a ROM first
gba-mus-ripper detect game.gba

# Use a song table address you found yourself
gba-mus-ripper game.gba 0x1A2B3C -o music

# A single song, then its SoundFont
gba-mus-ripper song game.gba title.mid 0x6F4E10 -b 0 --lv --sv
gba-mus-ripper soundfont game.gba title.sf2 0x6A0000

# Quiet mode for scripts (only errors are printed)
gba-mus-ripper game.gba -o music -q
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
The ROM probably doesn't use Sappy, or the engine was modified. If you know where the song table is (from a hex editor or another tool), pass its address: `gba-mus-ripper game.gba 0x...`. In that mode the sample rate defaults to 22050 Hz and main volume to 15.

**"psg_data.raw not found"**
This ships inside the package (`gba_mus_ripper/data/psg_data.raw`), so it should always be found for a normal install. If you're running from a partial checkout or a custom build, drop your own copy in the current working directory as a fallback. Otherwise Game Boy pulse and noise instruments are silent (the program warns you).

**Some songs failed**
Table entries can point at junk or at non-song data. Failures are listed with a reason; the other songs are unaffected.

**Music sounds too quiet or too loud**
Try `--raw` to skip the volume/velocity curves, or drop the `-raw` flag if you used it. For `soundfont`, adjust `--mv`.

**Drums sound wrong in my player**
Try `--xg` (for XG-capable synths) or `--rc` (drums on channel 16) instead of the default GS layout.

**Wrong pitch or speed of samples**
For `soundfont`, make sure `-s` matches the engine's sample rate (the `detect` command shows it).

**`ModuleNotFoundError: rich`**
Run `pip install rich` (or `pip install -e .` / `pip install -r requirements.txt`).

---

## Development

The package has no circular imports — each module only imports from
modules "below" it in the list in [Project layout](#project-layout). A
quick sanity check after editing:

```bash
python -m py_compile gba_mus_ripper/*.py
python -m gba_mus_ripper --help
```

---

## Credits

This tool builds on the original **GBA Mus Ripper** by **berg8793**:
<https://github.com/berg8793/gba-mus-ripper>

That project is itself based on the GBA ROM sequence and sound font rippers by **Bregalad**, and the Sappy engine detector by **Bregalad and loveemu**. This version is a Python port, split into a maintainable package with a reworked command-line interface.

Only rip music from games you own, and respect the copyright of the original composers and publishers.
