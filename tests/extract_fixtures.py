"""Builders for synthetic ET525A exports (no patient data)."""

import struct
from datetime import datetime, timedelta
from pathlib import Path

MODEL = b"ET525A-TEST00001"


def dt6(stamp: datetime) -> bytes:
    return bytes(
        [stamp.year - 2000, stamp.month, stamp.day, stamp.hour, stamp.minute, stamp.second]
    )


def minute_rec(
    ipap=60,
    epap=40,
    oa=0,
    ca=0,
    h=0,
    leak=0,
    tv=500,
    mv=6,
    ie=20,
    rr=12,
    spo2=0,
    pulse=0,
    b9=0,
):
    rec = bytearray(22)
    rec[0:2] = struct.pack("<H", ipap)
    rec[2:4] = struct.pack("<H", epap)
    rec[5], rec[6], rec[7], rec[9] = oa, ca, h, b9
    rec[12:14] = struct.pack("<H", leak)
    rec[14:16] = struct.pack("<H", tv)
    rec[16], rec[17], rec[18], rec[19], rec[20], rec[21] = mv, ie, rr, spo2, pulse, 0xFE
    return bytes(rec)


def summary_bytes(start, end, recs, magic=b"\x31\x02", word42=None):
    oa = sum(rec[5] for rec in recs)
    ca = sum(rec[6] for rec in recs)
    hyp = sum(rec[7] for rec in recs)
    base = bytearray(62)
    base[0:2] = magic
    base[2:8], base[8:14] = dt6(start), dt6(end)
    base[14:16] = struct.pack("<H", oa + ca + hyp)
    base[16:18], base[18:20], base[20:22] = (
        struct.pack("<H", oa),
        struct.pack("<H", ca),
        struct.pack("<H", hyp),
    )
    base[24:26] = struct.pack("<H", sum(rec[9] for rec in recs))
    base[40:42] = struct.pack("<H", len(recs))
    base[42:44] = struct.pack("<H", len(recs) if word42 is None else word42)
    base[44:60] = MODEL
    base[60:62] = struct.pack("<H", 1)
    return bytes(base) + dt6(start) + bytes(29) + b"\xa5"


def write_session(root: Path, sid: str, start: datetime, recs, end=None, detail=False, **kwargs):
    end = end or start + timedelta(minutes=len(recs))
    folder = root / sid
    folder.mkdir(parents=True, exist_ok=True)
    summary = summary_bytes(start, end, recs, **kwargs)
    (folder / f"{sid}s.bys").write_bytes(summary)
    (folder / f"{sid}m.bys").write_bytes(dt6(start) + struct.pack("<H", len(recs)) + b"".join(recs))
    if detail:
        block = bytes(1200) + b"\xfe"
        (folder / f"{sid}d.bys").write_bytes(
            dt6(start) + struct.pack("<H", len(recs)) + block * len(recs)
        )
    return summary
