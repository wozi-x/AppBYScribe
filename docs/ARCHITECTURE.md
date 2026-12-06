# Architecture

`appbyscribe` reads a device-folder copy and writes `sessions.csv`, `nights.csv`, `minutes.csv`, `schema.json` and `manifest.json`.

The input is read-only. Symlinks and unknown layouts fail. Statistics use complete minutes. Nights are grouped noon-to-noon on the device clock. AHI is event_total / elapsed hours and reproduces the AHI shown on the device screen. Event subtype labels remain probable. A `d.bys` waveform file, when present, is checked and recorded as `has_waveform`; waveform samples are not exported.

Public source and synthetic tests live outside `private/`. No patient-specific constants or runtime network dependencies belong in the package.
