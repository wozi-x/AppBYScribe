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
