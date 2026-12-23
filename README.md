# AppBYScribe

Read Yuwell ET525A therapy recordings locally and write machine-readable tables.

**Scope:** the observed ET525A format on Python 3.10+, macOS or Linux. BYS is vendor-specific and varies by model. This independent research tool is not clinically validated; Windows is not supported.

## Usage

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
appbyscribe "private/card-copies/YYYY-MM-DD/DEVICE_FOLDER" --out private/extract
```

Use a complete, stable copy of the device folder. The input is read-only. Unknown layouts fail with exit code 2. `appbyscribe extract …` is accepted as an alias.

Outputs (regenerated on every run):

| File | Content |
|---|---|
| `sessions.csv` | one row per session |
| `nights.csv` | sessions grouped noon-to-noon on the device clock |
| `minutes.csv` | one row per minute record |
| `schema.json` | per column: type, unit, source file/offset, confidence |
| `manifest.json` | extractor version, run time, input SHA-256s, counts |

Missing values are empty cells. Times are device clock, ISO 8601, no timezone.

The `ahi` column is event_total / elapsed hours; it reproduces the AHI shown on the device screen. Column meanings and confidence levels are in `schema.json`. No runtime network requests or third-party runtime dependencies are used.

## Files and documentation

| Location | Purpose |
|---|---|
| `src/appbyscribe/` | Extractor |
| `tests/` | Synthetic fixtures and tests |
| `docs/FORMAT.md` | Byte layouts, confidence and limits |
| `docs/ARCHITECTURE.md` | Extract pipeline |
| `docs/RESEARCH.md` | Research sources and evidence policy |
| `scripts/`, `.githooks/`, `.github/` | Privacy audit and development checks |
| `private/` | Ignored card copies, photos and local outputs |

**Keep personal data in `private/`.** Ignore rules do not protect already tracked files. Never publish a ZIP of the working directory; use `git archive HEAD` for a source-only archive.

For checks and contribution rules, see [CONTRIBUTING.md](CONTRIBUTING.md). [Security and privacy](SECURITY.md) · [MIT license](LICENSE).

## Nightly exports and history checks


Open private/extract/index.html for the newest night first. Each daily/YYYY-MM-DD/
contains summary.csv, sessions.csv and minutes.csv. The date is the start
of the device-clock noon-to-noon window containing each session start.
An overnight session stays together. Missing dates have no recorded sessions.
Oxygen coverage counts valid readings over all minute records, including partial records.

Reuse the same --out directory for every refresh. On first use the manifest
establishes a baseline. Subsequent runs compare SHA-256 hashes for every
previous session file, including waveforms. The changing card-wide summer.bys
is checked separately against current summaries. Missing or changed session
files stop the export before writing. Keep the original export and use a
separate empty output folder to inspect a partial or conflicting card.
New sessions, including older dates, are grouped again from the entire card.
The manifest history lists new IDs, verified counts and added detail files.
Generated CSVs are rebuilt, so keep personal notes outside these files.
