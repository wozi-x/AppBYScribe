#!/usr/bin/env python3
"""ET525A SD-card export to machine-readable CSV/JSON.

Usage: appbyscribe <export_dir> --out <dir>

Python >= 3.10, standard library only. Read-only on the input; unknown layouts fail.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import platform
import re
import sys
from collections import Counter, namedtuple
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median

from . import __version__

MODEL_RE = re.compile(rb"ET525A-[A-Za-z0-9]{9}")
SESSION_RE = re.compile(r"\d{7}")
SUMMARY_MAGIC = b"\x31\x02"
SUMMARY_BASE = 62
SETTINGS_REC = 36
MINUTE_HDR = 8
MINUTE_REC = 22
DETAIL_REC = 1201
SPO2_RANGE = (70, 100)
PULSE_RANGE = (40, 150)

OUTPUT_FILES = (
    "sessions.csv",
    "nights.csv",
    "minutes.csv",
    "schema.json",
    "manifest.json",
    "index.html",
)


class ExtractError(Exception):
    pass


class LayoutError(ExtractError):
    pass


Col = namedtuple("Col", "name type unit source confidence")

# ---------------------------------------------------------------- schema

MINUTE_COLS = [
    Col("session_id", "string", "", "session folder name", "decoded"),
    Col("minute_index", "int", "index", "derived: record position in m.bys", "decoded"),
    Col(
        "minute_start",
        "datetime",
        "iso8601_device_clock",
        "derived: s.bys start + index minutes",
        "decoded",
    ),
    Col(
        "complete_minute",
        "bool01",
        "",
        "derived: 1 if the 60 s bin ends on or before the session end",
        "decoded",
    ),
    Col("source_offset", "int", "byte", "m.bys byte offset of the 22-byte record", "decoded"),
    Col("ipap_cmh2o", "float", "cmH2O", "m.bys record+0 u16le / 10", "probable"),
    Col("epap_cmh2o", "float", "cmH2O", "m.bys record+2 u16le / 10", "probable"),
    Col("ps_cmh2o", "float", "cmH2O", "derived: (record+0 - record+2) u16le / 10", "probable"),
    Col("leak_lpm", "float", "L/min", "m.bys record+12 u16le / 10", "probable"),
    Col("resp_rate_per_min", "int", "breaths/min", "m.bys record+18 u8", "probable"),
    Col("tidal_volume_ml", "int", "mL", "m.bys record+14 u16le", "probable"),
    Col("minute_vent_lpm", "int", "L/min", "m.bys record+16 u8", "probable"),
    Col("ie_ratio_pct", "int", "percent", "m.bys record+17 u8", "probable"),
    Col("oa_count", "int", "count", "m.bys record+5 u8", "probable"),
    Col("ca_count", "int", "count", "m.bys record+6 u8", "probable"),
    Col("h_count", "int", "count", "m.bys record+7 u8", "probable"),
    Col("spo2_pct", "int", "percent", "m.bys record+19 u8; empty unless 70-100", "probable"),
    Col("pulse_bpm", "int", "beats/min", "m.bys record+20 u8; empty unless 40-150", "probable"),
    Col("spo2_slot_raw", "int", "raw_byte", "m.bys record+19 u8", "decoded"),
    Col("pulse_slot_raw", "int", "raw_byte", "m.bys record+20 u8", "decoded"),
    Col("unknown_b04", "int", "raw_byte", "m.bys record+4 u8", "unknown"),
    Col("unknown_b08", "int", "raw_byte", "m.bys record+8 u8; session sum = s.bys+22", "unknown"),
    Col("unknown_b09", "int", "raw_byte", "m.bys record+9 u8; session sum = s.bys+24", "unknown"),
    Col("unknown_b10", "int", "raw_byte", "m.bys record+10 u8", "unknown"),
    Col("unknown_b11", "int", "raw_byte", "m.bys record+11 u8", "unknown"),
]

# (column prefix, unit suffix, minutes.csv column)
METRICS = [
    ("ipap", "cmh2o", "ipap_cmh2o"),
    ("epap", "cmh2o", "epap_cmh2o"),
    ("ps", "cmh2o", "ps_cmh2o"),
    ("leak", "lpm", "leak_lpm"),
    ("resp_rate", "per_min", "resp_rate_per_min"),
    ("tidal_volume", "ml", "tidal_volume_ml"),
    ("minute_vent", "lpm", "minute_vent_lpm"),
]
UNIT_LABEL = {"cmh2o": "cmH2O", "lpm": "L/min", "per_min": "breaths/min", "ml": "mL"}
STATS = ("mean", "median", "p90", "max")


def _stat_cols() -> list[Col]:
    cols = []
    for prefix, unit, src in METRICS:
        for stat in STATS:
            how = {
                "mean": "arithmetic mean",
                "median": "nearest-rank median",
                "p90": "nearest-rank 90th percentile",
                "max": "maximum",
            }[stat]
            cols.append(
                Col(
                    f"{prefix}_{stat}_{unit}",
                    "float",
                    UNIT_LABEL[unit],
                    f"derived: {how} of minutes.csv {src} over complete minutes",
                    "probable",
                )
            )
    return cols


def _oximetry_cols(prefix_source: str) -> list[Col]:
    return [
        Col(
            "spo2_valid_min",
            "int",
            "min",
            f"derived: {prefix_source} minutes with spo2_pct in 70-100",
            "probable",
        ),
        Col("spo2_min_pct", "int", "percent", "derived: minimum of valid spo2_pct", "probable"),
        Col("spo2_mean_pct", "float", "percent", "derived: mean of valid spo2_pct", "probable"),
        Col(
            "spo2_below_90_min",
            "int",
            "min",
            "derived: valid minutes with spo2_pct < 90",
            "probable",
        ),
        Col(
            "odi3",
            "float",
            "events/h",
            "derived: 3-point drops below trailing 5-minute median of valid minutes, per valid hour; minute resolution",
            "probable",
        ),
        Col("pulse_min_bpm", "int", "beats/min", "derived: minimum of valid pulse_bpm", "probable"),
        Col("pulse_mean_bpm", "float", "beats/min", "derived: mean of valid pulse_bpm", "probable"),
        Col("pulse_max_bpm", "int", "beats/min", "derived: maximum of valid pulse_bpm", "probable"),
    ]


EVENT_COLS = [
    Col("oa_count", "int", "count", "s.bys+16 u16le (= sum of m.bys record+5)", "probable"),
    Col("ca_count", "int", "count", "s.bys+18 u16le (= sum of m.bys record+6)", "probable"),
    Col("h_count", "int", "count", "s.bys+20 u16le (= sum of m.bys record+7)", "probable"),
    Col("event_total", "int", "count", "s.bys+14 u16le (= oa+ca+h)", "probable"),
]
AHI_COL = Col(
    "ahi",
    "float",
    "events/h",
    "derived: event_total / (elapsed_min / 60); reproduces the AHI shown on the device screen",
    "confirmed",
)

SESSION_COLS = (
    [
        Col("session_id", "string", "", "session folder name", "decoded"),
        Col(
            "start_time",
            "datetime",
            "iso8601_device_clock",
            "s.bys+2 six calendar bytes",
            "decoded",
        ),
        Col(
            "end_time", "datetime", "iso8601_device_clock", "s.bys+8 six calendar bytes", "decoded"
        ),
        Col("elapsed_min", "float", "min", "derived: (end_time - start_time) / 60 s", "decoded"),
        Col("duration_field_42_min", "int", "min", "s.bys+42 u16le; meaning unknown", "unknown"),
        Col("minutes_decoded", "int", "count", "m.bys header+6 u16le", "decoded"),
        Col(
            "minutes_complete",
            "int",
            "count",
            "derived: minute records whose bin ends on or before end_time",
            "decoded",
        ),
    ]
    + _stat_cols()
    + EVENT_COLS
    + [AHI_COL]
    + _oximetry_cols("session")
    + [
        Col("has_oximetry", "bool01", "", "derived: spo2_valid_min > 0", "probable"),
        Col("has_waveform", "bool01", "", "derived: session has a d.bys file", "decoded"),
    ]
)

NIGHT_COLS = (
    [
        Col(
            "night_date",
            "date",
            "iso8601_device_clock",
            "derived: date the night starts; sessions grouped noon-to-noon by start_time",
            "decoded",
        ),
        Col("usage_min", "float", "min", "derived: sum of session elapsed_min", "decoded"),
        Col("session_count", "int", "count", "derived", "decoded"),
        Col(
            "session_ids",
            "string",
            "",
            "derived: session ids joined with ';' in start order",
            "decoded",
        ),
    ]
    + [
        Col(
            f"{p}_mean_{u}",
            "float",
            UNIT_LABEL[u],
            f"derived: time-weighted mean of minutes.csv {src} over complete minutes of the night",
            "probable",
        )
        for p, u, src in METRICS
        if p in ("ipap", "epap", "ps", "leak")
    ]
    + EVENT_COLS
    + [Col("ahi", "float", "events/h", "derived: event_total / (usage_min / 60)", "confirmed")]
    + _oximetry_cols("night")
    + [
        Col("has_oximetry", "bool01", "", "derived: spo2_valid_min > 0", "probable"),
        Col(
            "has_waveform",
            "bool01",
            "",
            "derived: any session of the night has a d.bys file",
            "decoded",
        ),
    ]
)

# ---------------------------------------------------------------- decoding


def u16(data: bytes, offset: int) -> int:
    return data[offset] | (data[offset + 1] << 8)


def device_time(data: bytes, where: str) -> datetime:
    if len(data) != 6 or data[0] > 99:
        raise LayoutError(f"{where}: not a six-byte calendar stamp: {data.hex()}")
    try:
        return datetime(2000 + data[0], *data[1:])
    except ValueError as exc:
        raise LayoutError(f"{where}: invalid calendar bytes {data.hex()}") from exc


def parse_summary(data: bytes, where: str) -> dict:
    if len(data) < SUMMARY_BASE or data[:2] != SUMMARY_MAGIC:
        raise LayoutError(f"{where}: unknown summary layout (need 31 02 magic and >= 62 bytes)")
    if not MODEL_RE.fullmatch(data[44:60]):
        raise LayoutError(f"{where}: model identifier is not ET525A-<9 alphanumerics>")
    start = device_time(data[2:8], where)
    end = device_time(data[8:14], where)
    if end <= start:
        raise LayoutError(f"{where}: session end is not after start")
    n_settings = u16(data, 60)
    if len(data) != SUMMARY_BASE + SETTINGS_REC * n_settings:
        raise LayoutError(f"{where}: length {len(data)} != 62 + 36*{n_settings}")
    prev = None
    for i in range(n_settings):
        off = SUMMARY_BASE + SETTINGS_REC * i
        blk = data[off : off + SETTINGS_REC]
        if blk[-1] != 0xA5:
            raise LayoutError(f"{where}: settings block {i} lacks 0xA5 terminator")
        stamp = device_time(blk[:6], where)
        if not start <= stamp <= end or (prev and stamp < prev):
            raise LayoutError(
                f"{where}: settings block {i} timestamp out of order or outside session"
            )
        prev = stamp
    if n_settings and device_time(data[SUMMARY_BASE : SUMMARY_BASE + 6], where) != start:
        raise LayoutError(f"{where}: first settings timestamp differs from session start")
    oa, ca, h, total = u16(data, 16), u16(data, 18), u16(data, 20), u16(data, 14)
    if total != oa + ca + h:
        raise LayoutError(f"{where}: event total {total} != {oa}+{ca}+{h}")
    return {
        "start": start,
        "end": end,
        "record_count": u16(data, 40),
        "word42": u16(data, 42),
        "oa": oa,
        "ca": ca,
        "h": h,
        "total": total,
        "unk22": u16(data, 22),
        "unk24": u16(data, 24),
        "base": data[:SUMMARY_BASE],
    }


def parse_minutes(data: bytes, summary: dict, where: str) -> list[dict]:
    if len(data) < MINUTE_HDR:
        raise LayoutError(f"{where}: truncated header")
    start = device_time(data[:6], where)
    count = u16(data, 6)
    if len(data) != MINUTE_HDR + MINUTE_REC * count:
        raise LayoutError(f"{where}: length {len(data)} != 8 + 22*{count}")
    if start != summary["start"]:
        raise LayoutError(f"{where}: start {start} differs from summary start {summary['start']}")
    if count != summary["record_count"]:
        raise LayoutError(
            f"{where}: {count} records but summary declares {summary['record_count']}"
        )
    rows = []
    for i in range(count):
        off = MINUTE_HDR + MINUTE_REC * i
        r = data[off : off + MINUTE_REC]
        if r[21] != 0xFE:
            raise LayoutError(f"{where}: record {i} lacks 0xFE marker")
        stamp = start + timedelta(minutes=i)
        ipap_raw, epap_raw = u16(r, 0), u16(r, 2)
        spo2, pulse = r[19], r[20]
        rows.append(
            {
                "minute_index": i,
                "minute_start": stamp,
                "complete_minute": int(stamp + timedelta(minutes=1) <= summary["end"]),
                "source_offset": off,
                "ipap_cmh2o": ipap_raw / 10,
                "epap_cmh2o": epap_raw / 10,
                "ps_cmh2o": (ipap_raw - epap_raw) / 10,
                "leak_lpm": u16(r, 12) / 10,
                "resp_rate_per_min": r[18],
                "tidal_volume_ml": u16(r, 14),
                "minute_vent_lpm": r[16],
                "ie_ratio_pct": r[17],
                "oa_count": r[5],
                "ca_count": r[6],
                "h_count": r[7],
                "spo2_pct": spo2 if SPO2_RANGE[0] <= spo2 <= SPO2_RANGE[1] else None,
                "pulse_bpm": pulse if PULSE_RANGE[0] <= pulse <= PULSE_RANGE[1] else None,
                "spo2_slot_raw": spo2,
                "pulse_slot_raw": pulse,
                "unknown_b04": r[4],
                "unknown_b08": r[8],
                "unknown_b09": r[9],
                "unknown_b10": r[10],
                "unknown_b11": r[11],
            }
        )
    for key, field in (
        ("oa", "oa_count"),
        ("ca", "ca_count"),
        ("h", "h_count"),
        ("unk22", "unknown_b08"),
        ("unk24", "unknown_b09"),
    ):
        if sum(row[field] for row in rows) != summary[key]:
            raise LayoutError(f"{where}: minute sums of {field} differ from the summary counter")
    return rows


def check_detail(data: bytes, summary: dict, where: str) -> int:
    if len(data) < MINUTE_HDR:
        raise LayoutError(f"{where}: truncated header")
    start = device_time(data[:6], where)
    count = u16(data, 6)
    if len(data) != MINUTE_HDR + DETAIL_REC * count:
        raise LayoutError(f"{where}: length {len(data)} != 8 + 1201*{count}")
    if start != summary["start"] or count != summary["record_count"]:
        raise LayoutError(f"{where}: header does not match the summary")
    if any(data[MINUTE_HDR + DETAIL_REC * (i + 1) - 1] != 0xFE for i in range(count)):
        raise LayoutError(f"{where}: block lacks 0xFE marker")
    return count


# ---------------------------------------------------------------- statistics


def describe(values: list) -> dict:
    if not values:
        return {"mean": None, "median": None, "p90": None, "max": None}
    s = sorted(values)
    n = len(s)
    return {
        "mean": sum(values) / n,
        "median": s[(n + 1) // 2 - 1],
        "p90": s[(9 * n + 9) // 10 - 1],
        "max": s[-1],
    }


def odi_events(seq: list) -> int:
    """3-point drops below the median of the preceding five minutes; zero/invalid minutes break an event."""
    events, in_event = 0, False
    for i, v in enumerate(seq):
        if v is None:
            in_event = False
            continue
        window = [x for x in seq[max(0, i - 5) : i] if x is not None]
        if len(window) < 3:
            in_event = False
            continue
        base = median(window)
        if v <= base - 3:
            if not in_event:
                events += 1
                in_event = True
        elif v >= base - 1:
            in_event = False
    return events


def oximetry_of(minutes: list[dict]) -> dict:
    seq = [m["spo2_pct"] for m in minutes]
    spo2 = [v for v in seq if v is not None]
    pulse = [m["pulse_bpm"] for m in minutes if m["pulse_bpm"] is not None]
    return {"spo2": spo2, "pulse": pulse, "events": odi_events(seq)}


def oximetry_fields(spo2: list, pulse: list, events: int) -> dict:
    out = {
        "spo2_valid_min": len(spo2),
        "spo2_min_pct": None,
        "spo2_mean_pct": None,
        "spo2_below_90_min": None,
        "odi3": None,
        "pulse_min_bpm": None,
        "pulse_mean_bpm": None,
        "pulse_max_bpm": None,
        "has_oximetry": int(len(spo2) > 0),
    }
    if spo2:
        out.update(
            spo2_min_pct=min(spo2),
            spo2_mean_pct=sum(spo2) / len(spo2),
            spo2_below_90_min=sum(1 for v in spo2 if v < 90),
            odi3=events / (len(spo2) / 60),
        )
    if pulse:
        out.update(
            pulse_min_bpm=min(pulse),
            pulse_mean_bpm=sum(pulse) / len(pulse),
            pulse_max_bpm=max(pulse),
        )
    return out


# ---------------------------------------------------------------- layout / hashing


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def hash_tree(root: Path) -> list[dict]:
    files = []
    for p in sorted(root.rglob("*")):
        if p.is_symlink():
            raise LayoutError(f"{p}: symlinks are not followed")
        if p.is_file():
            files.append(
                {
                    "path": p.relative_to(root).as_posix(),
                    "size": p.stat().st_size,
                    "sha256": sha256_file(p),
                }
            )
    return files


def scan_layout(root: Path) -> tuple[list[tuple[str, Path]], Path | None, list[str]]:
    sessions, summer, ignored = [], None, []
    for entry in sorted(root.iterdir()):
        if entry.name.startswith("."):
            ignored.append(entry.name)
        elif entry.is_file() and entry.name == "summer.bys":
            summer = entry
        elif entry.is_dir() and SESSION_RE.fullmatch(entry.name):
            sessions.append((entry.name, entry))
        else:
            raise LayoutError(f"{entry.name}: unexpected entry in export directory")
    if not sessions:
        raise LayoutError("no session folders found")
    return sessions, summer, ignored


def session_files(sid: str, sdir: Path) -> dict[str, Path]:
    found = {}
    for entry in sorted(sdir.iterdir()):
        if entry.name.startswith("."):
            continue
        kind = {f"{sid}s.bys": "s", f"{sid}m.bys": "m", f"{sid}d.bys": "d"}.get(entry.name)
        if kind is None or not entry.is_file():
            raise LayoutError(f"{sid}/{entry.name}: unexpected file in session folder")
        found[kind] = entry
    for need in ("s", "m"):
        if need not in found:
            raise LayoutError(f"{sid}: missing {need}.bys")
    return found


def decode_session(sid: str, sdir: Path) -> dict:
    files = session_files(sid, sdir)
    summary = parse_summary(files["s"].read_bytes(), f"{sid}/{sid}s.bys")
    minutes = parse_minutes(files["m"].read_bytes(), summary, f"{sid}/{sid}m.bys")
    has_waveform = "d" in files
    if has_waveform:
        check_detail(files["d"].read_bytes(), summary, f"{sid}/{sid}d.bys")
    complete = [m for m in minutes if m["complete_minute"]]
    return {
        "session_id": sid,
        "summary": summary,
        "minutes": minutes,
        "complete": complete,
        "has_waveform": has_waveform,
    }


# ---------------------------------------------------------------- tables


def session_row(s: dict) -> dict:
    sm = s["summary"]
    elapsed = (sm["end"] - sm["start"]).total_seconds() / 60
    row = {
        "session_id": s["session_id"],
        "start_time": sm["start"].isoformat(),
        "end_time": sm["end"].isoformat(),
        "elapsed_min": elapsed,
        "duration_field_42_min": sm["word42"],
        "minutes_decoded": len(s["minutes"]),
        "minutes_complete": len(s["complete"]),
    }
    for prefix, unit, src in METRICS:
        stats = describe([m[src] for m in s["complete"]])
        for stat in STATS:
            row[f"{prefix}_{stat}_{unit}"] = stats[stat]
    row.update(
        oa_count=sm["oa"],
        ca_count=sm["ca"],
        h_count=sm["h"],
        event_total=sm["total"],
        ahi=sm["total"] / (elapsed / 60),
    )
    ox = oximetry_of(s["complete"])
    s["_ox"] = ox
    row.update(oximetry_fields(ox["spo2"], ox["pulse"], ox["events"]))
    row["has_waveform"] = int(s["has_waveform"])
    return row


def night_date_of(start: datetime) -> str:
    return (start.date() if start.hour >= 12 else start.date() - timedelta(days=1)).isoformat()


def night_rows(sessions: list[dict], srows: dict[str, dict]) -> list[dict]:
    groups: dict[str, list[dict]] = {}
    for s in sessions:
        groups.setdefault(night_date_of(s["summary"]["start"]), []).append(s)
    rows = []
    for date in sorted(groups):
        group = groups[date]
        usage = sum(srows[s["session_id"]]["elapsed_min"] for s in group)
        row = {
            "night_date": date,
            "usage_min": usage,
            "session_count": len(group),
            "session_ids": ";".join(s["session_id"] for s in group),
        }
        minutes = [m for s in group for m in s["complete"]]
        for prefix, unit, src in METRICS:
            if prefix in ("ipap", "epap", "ps", "leak"):
                row[f"{prefix}_mean_{unit}"] = (
                    sum(m[src] for m in minutes) / len(minutes) if minutes else None
                )
        totals = {k: sum(s["summary"][k] for s in group) for k in ("oa", "ca", "h", "total")}
        row.update(
            oa_count=totals["oa"],
            ca_count=totals["ca"],
            h_count=totals["h"],
            event_total=totals["total"],
            ahi=totals["total"] / (usage / 60),
        )
        row.update(
            oximetry_fields(
                [v for s in group for v in s["_ox"]["spo2"]],
                [v for s in group for v in s["_ox"]["pulse"]],
                sum(s["_ox"]["events"] for s in group),
            )
        )
        row["has_waveform"] = int(any(s["has_waveform"] for s in group))
        rows.append(row)
    return rows


def minute_rows(sessions: list[dict]):
    for s in sessions:
        for m in s["minutes"]:
            yield {"session_id": s["session_id"], **m}


# ---------------------------------------------------------------- output


def fmt(value):
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def write_csv(path: Path, cols: list[Col], rows) -> int:
    tmp = path.with_name(path.name + ".tmp")
    n = 0
    with open(tmp, "x", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow([c.name for c in cols])
        for row in rows:
            w.writerow([fmt(row.get(c.name)) for c in cols])
            n += 1
    os.replace(tmp, path)
    return n


def write_json(path: Path, obj) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, sort_keys=False) + "\n")
    os.replace(tmp, path)


def schema_doc() -> dict:
    def block(cols):
        return {"columns": [c._asdict() for c in cols]}

    return {
        "extractor_version": __version__,
        "missing_value": "empty cell",
        "confidence_levels": ["confirmed", "decoded", "probable", "unknown"],
        "time_basis": "device clock, no timezone",
        "files": {
            "sessions.csv": block(SESSION_COLS),
            "nights.csv": block(NIGHT_COLS),
            "minutes.csv": block(MINUTE_COLS),
        },
    }


def session_hashes(files):
    return {
        item["path"]: item["sha256"]
        for item in files
        if re.fullmatch(r"[0-9]{7}/[0-9]{7}[msd]\.bys", item["path"])
    }


def check_history(out, files):
    """The card-wide summer.bys changes on append. Compare individual recordings."""
    path = out / "manifest.json"
    current = session_hashes(files)
    prior = {}
    if path.exists():
        try:
            previous = json.loads(path.read_text())
            prior = session_hashes(previous["input_files"])
            if not prior or len({p.split("/")[0] for p in prior}) != previous["counts"]["sessions"]:
                raise ValueError("incomplete session history")
        except (ValueError, KeyError, TypeError) as exc:
            raise ExtractError(f"Cannot verify previous export in {path}: {exc}") from exc
    elif any(
        (out / name).exists() for name in ("daily", "sessions.csv", "minutes.csv", "nights.csv")
    ):
        raise ExtractError("Previous export has no manifest.json. Use a separate output folder.")
    missing = sorted(prior.keys() - current.keys())
    changed = sorted(p for p in prior.keys() & current.keys() if prior[p] != current[p])
    if missing or changed:
        raise ExtractError(
            f"History mismatch. Missing files: {missing}. Changed files: {changed}. "
            "Previous output preserved. Inspect the card in a separate output folder."
        )
    old_ids = {p.split("/")[0] for p in prior}
    ids = {p.split("/")[0] for p in current}
    return {
        "baseline_found": path.exists(),
        "verified_sessions": len(old_ids),
        "verified_files": len(prior),
        "new_session_ids": sorted(ids - old_ids),
        "additional_files_for_existing_sessions": sorted(
            p for p in current.keys() - prior.keys() if p.split("/")[0] in old_ids
        ),
    }


def write_daily(out, nights, sessions, srows):
    by_id = {s["session_id"]: s for s in sessions}
    rows = []
    for night in nights:
        date = night["night_date"]
        folder = out / "daily" / date
        folder.mkdir(parents=True, exist_ok=True)
        ids = night["session_ids"].split(";")
        group = [by_id[sid] for sid in ids]
        write_csv(folder / "summary.csv", NIGHT_COLS, [night])
        write_csv(folder / "sessions.csv", SESSION_COLS, [srows[sid] for sid in ids])
        write_csv(folder / "minutes.csv", MINUTE_COLS, minute_rows(group))
        hours, minutes = divmod(round(night["usage_min"]), 60)
        leak = night["leak_mean_lpm"]
        leak_text = "—" if leak is None else f"{leak:.2f}"
        valid = night["spo2_valid_min"]
        oxygen = f"{valid} / {sum(len(s['minutes']) for s in group)}" if valid else "—"
        rows.append(
            f'<tr><th><a href="daily/{date}/summary.csv">{date}</a></th>'
            f"<td>{hours}h {minutes:02}m</td><td>{night['ahi']:.2f}</td>"
            f"<td>{leak_text}</td><td>{oxygen}</td>"
            f'<td><a href="daily/{date}/sessions.csv">Sessions ({len(ids)})</a> · '
            f'<a href="daily/{date}/minutes.csv">Minutes</a></td></tr>'
        )
    page = """<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>ET525A nightly records</title>
<style>body{font:16px/1.5 system-ui;color:#173349;margin:4vh auto;padding:0 16px;max-width:960px}
table{width:100%;border-spacing:0;font-variant-numeric:tabular-nums}
td,th{padding:10px;text-align:right;white-space:nowrap;border-bottom:1px solid #dde6e8}
th:first-child{text-align:left}thead th{position:sticky;top:0;background:#18374a;color:white}
tr:hover,tbody tr:first-child{background:#e2f6ee}a{color:#00695c}div{overflow:auto;max-height:75vh}
</style><h1>ET525A nightly records</h1>
<p>Choose a date for its summary. Sessions starting before noon count toward the previous night.
Only recorded nights appear. Times use the device clock.</p>
<p>AHI counts device events per hour of use. Oxygen coverage shows valid readings out of all
minute records. A dash means no data.</p>
<div><table><thead><tr><th>Night</th><th>Use</th><th>AHI</th><th>Leak (L/min)</th>
<th>Oxygen coverage</th><th>Details</th></tr></thead><tbody>"""
    temp = out / "index.html.tmp"
    with temp.open("x", encoding="utf-8") as handle:
        handle.write(page + "\n".join(reversed(rows)) + "</tbody></table></div></html>")
    os.replace(temp, out / "index.html")


def run(export_dir: Path, out_dir: Path) -> dict:
    root, out = Path(export_dir).resolve(), Path(out_dir).resolve()
    if not root.is_dir():
        raise ExtractError(f"{root}: not a directory")
    if out == root or root in out.parents or out in root.parents:
        raise ExtractError("output directory must not contain or sit inside the input directory")
    layout, summer, ignored = scan_layout(root)
    hashes_before = hash_tree(root)
    sessions = [decode_session(sid, sdir) for sid, sdir in layout]
    sessions.sort(key=lambda s: (s["summary"]["start"], s["session_id"]))
    overlaps = sum(
        1
        for i, a in enumerate(sessions)
        for b in sessions[:i]
        if a["summary"]["start"] < b["summary"]["end"]
        and b["summary"]["start"] < a["summary"]["end"]
    )
    summer_match = None
    if summer is not None:
        blob = summer.read_bytes()
        if len(blob) % SUMMARY_BASE:
            raise LayoutError(f"summer.bys: length {len(blob)} is not a multiple of 62")
        chunks = [blob[i : i + SUMMARY_BASE] for i in range(0, len(blob), SUMMARY_BASE)]
        summer_match = Counter(chunks) == Counter(s["summary"]["base"] for s in sessions)

    srows = {}
    for s in sessions:
        srows[s["session_id"]] = session_row(s)
    session_table = [srows[s["session_id"]] for s in sessions]
    night_table = night_rows(sessions, srows)

    daily = out / "daily"
    if daily.is_symlink() or any((daily / row["night_date"]).is_symlink() for row in night_table):
        raise ExtractError("Daily output directories must not be symlinks")
    history = check_history(out, hashes_before)
    if hash_tree(root) != hashes_before:
        raise ExtractError("input files changed while the extractor was running")
    out.mkdir(parents=True, exist_ok=True)
    stale = out / "waveform.csv"
    if stale.exists():
        stale.unlink()
    n_sessions = write_csv(out / "sessions.csv", SESSION_COLS, session_table)
    n_nights = write_csv(out / "nights.csv", NIGHT_COLS, night_table)
    n_minutes = write_csv(out / "minutes.csv", MINUTE_COLS, minute_rows(sessions))
    write_json(out / "schema.json", schema_doc())

    write_daily(out, night_table, sessions, srows)
    manifest = {
        "extractor_version": __version__,
        "run_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "python": platform.python_version(),
        "input_dir": str(root),
        "input_files": hashes_before,
        "history": history,
        "daily_folders": [f"daily/{n['night_date']}" for n in night_table],
        "ignored_entries": ignored,
        "counts": {
            "input_files": len(hashes_before),
            "sessions": n_sessions,
            "nights": n_nights,
            "minutes": n_minutes,
            "minutes_complete": sum(len(s["complete"]) for s in sessions),
            "sessions_with_waveform": sum(1 for s in sessions if s["has_waveform"]),
            "sessions_with_oximetry": sum(1 for r in session_table if r["has_oximetry"]),
            "oximetry_valid_minutes": sum(r["spo2_valid_min"] for r in session_table),
        },
        "checks": {
            "input_unchanged_after_run": True,
            "overlapping_session_pairs": overlaps,
            "summer_bys_present": summer is not None,
            "summer_bys_matches_sessions": summer_match,
            "first_start": session_table[0]["start_time"],
            "last_end": max(r["end_time"] for r in session_table),
        },
        "outputs": {"sessions.csv": n_sessions, "nights.csv": n_nights, "minutes.csv": n_minutes},
    }
    write_json(out / "manifest.json", manifest)
    return manifest


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "extract":
        argv = argv[1:]
    ap = argparse.ArgumentParser(
        prog="appbyscribe",
        description="ET525A SD-card export to CSV/JSON (read-only on input).",
    )
    ap.add_argument("export_dir", type=Path, help="device folder or card export directory")
    ap.add_argument(
        "--out", required=True, type=Path, help="output directory (regenerated on every run)"
    )
    args = ap.parse_args(argv)
    try:
        manifest = run(args.export_dir, args.out)
    except ExtractError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({**manifest["counts"], "history": manifest["history"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
