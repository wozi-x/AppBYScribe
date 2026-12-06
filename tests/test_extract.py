import csv
import hashlib
import json
from datetime import datetime, timedelta

import pytest

from appbyscribe import extract
from appbyscribe.workflow import main as workflow_main
from extract_fixtures import minute_rec, write_session


def read_csv(path):
    with open(path, newline="") as handle:
        return list(csv.DictReader(handle))


def sessions_by_id(out):
    return {row["session_id"]: row for row in read_csv(out / "sessions.csv")}


@pytest.fixture
def export(tmp_path):
    root = tmp_path / "export"
    out = tmp_path / "out"
    root.mkdir()
    return root, out, datetime(2026, 1, 1, 22, 0, 0)


def test_ahi_formula_and_one_decimal_rounding(export):
    root, out, start = export
    recs = [minute_rec(h=1)] * 5 + [minute_rec()] * 85
    write_session(root, "0000001", start, recs)
    extract.run(root, out)
    row = sessions_by_id(out)["0000001"]
    expected = 5 / (90 / 60)
    assert float(row["ahi"]) == expected
    assert round(expected, 1) == 3.3
    assert row["event_total"] == "5"


def test_noon_to_noon_night_grouping(export):
    root, out, start = export
    write_session(root, "0000001", start, [minute_rec(oa=1)] + [minute_rec(h=2)] * 59)
    write_session(root, "0000002", datetime(2026, 1, 2, 3, 0, 0), [minute_rec(ca=1)] * 60)
    write_session(root, "0000003", datetime(2026, 1, 2, 12, 0, 0), [minute_rec()] * 30)
    extract.run(root, out)
    nights = {row["night_date"]: row for row in read_csv(out / "nights.csv")}
    assert sorted(nights) == ["2026-01-01", "2026-01-02"]
    night = nights["2026-01-01"]
    assert (
        night["session_ids"],
        night["session_count"],
        night["usage_min"],
        night["event_total"],
    ) == (
        "0000001;0000002",
        "2",
        "120.0",
        "179",
    )
    assert float(night["ahi"]) == pytest.approx(179 / 2)
    assert float(sessions_by_id(out)["0000001"]["ahi"]) == pytest.approx(119.0)


def test_oximetry_and_odi(export):
    root, out, start = export
    recs = (
        [minute_rec(spo2=97, pulse=60)] * 10
        + [minute_rec(spo2=93, pulse=70)] * 3
        + [minute_rec(spo2=97, pulse=60)] * 10
        + [minute_rec(spo2=0, pulse=0)] * 2
    )
    write_session(root, "0000001", start, recs)
    extract.run(root, out)
    row = sessions_by_id(out)["0000001"]
    assert (row["spo2_valid_min"], row["spo2_min_pct"], row["spo2_below_90_min"]) == (
        "23",
        "93",
        "0",
    )
    assert float(row["odi3"]) == pytest.approx(1 / (23 / 60))
    assert row["has_oximetry"] == "1"


def test_sentinel_zero_oximetry_is_empty_not_zero(export):
    root, out, start = export
    write_session(
        root,
        "0000001",
        start,
        [minute_rec(spo2=0, pulse=0)] * 4 + [minute_rec(spo2=127, pulse=255)],
    )
    extract.run(root, out)
    row = sessions_by_id(out)["0000001"]
    assert (
        row["has_oximetry"],
        row["spo2_valid_min"],
        row["spo2_min_pct"],
        row["odi3"],
        row["pulse_mean_bpm"],
    ) == (
        "0",
        "0",
        "",
        "",
        "",
    )
    minutes = read_csv(out / "minutes.csv")
    for minute in minutes:
        assert (minute["spo2_pct"], minute["pulse_bpm"]) == ("", "")
    assert minutes[-1]["spo2_slot_raw"] == "127"


def test_truncated_last_minute(export):
    root, out, start = export
    recs = [minute_rec(ipap=60)] * 9 + [minute_rec(ipap=120)]
    write_session(root, "0000001", start, recs, end=start + timedelta(minutes=9, seconds=59))
    extract.run(root, out)
    row = sessions_by_id(out)["0000001"]
    assert (row["minutes_decoded"], row["minutes_complete"]) == ("10", "9")
    assert float(row["elapsed_min"]) == pytest.approx(599 / 60)
    assert float(row["ipap_max_cmh2o"]) == 6.0
    minutes = read_csv(out / "minutes.csv")
    assert (len(minutes), minutes[-1]["complete_minute"], minutes[-1]["ipap_cmh2o"]) == (
        10,
        "0",
        "12.0",
    )


def test_missing_detail_file(export):
    root, out, start = export
    write_session(root, "0000001", start, [minute_rec()] * 5)
    write_session(root, "0000002", datetime(2026, 1, 2, 22), [minute_rec()] * 5, detail=True)
    extract.run(root, out)
    rows = sessions_by_id(out)
    assert (rows["0000001"]["has_waveform"], rows["0000002"]["has_waveform"]) == ("0", "1")


def test_unknown_layouts_fail(export):
    root, out, start = export
    write_session(root, "0000001", start, [minute_rec()] * 3)
    (root / "notes.txt").write_text("x")
    with pytest.raises(extract.LayoutError):
        extract.run(root, out)
    (root / "notes.txt").unlink()
    summary = root / "0000001" / "0000001s.bys"
    good = summary.read_bytes()
    summary.write_bytes(b"\x99\x99" + good[2:])
    with pytest.raises(extract.LayoutError):
        extract.run(root, out)
    summary.write_bytes(good)
    minutes = root / "0000001" / "0000001m.bys"
    minutes.write_bytes(minutes.read_bytes()[:-3])
    with pytest.raises(extract.LayoutError):
        extract.run(root, out)


def test_counter_mismatch_fails(export):
    root, out, start = export
    write_session(root, "0000001", start, [minute_rec(oa=1)] * 3)
    path = root / "0000001" / "0000001m.bys"
    data = bytearray(path.read_bytes())
    data[8 + 5] = 0
    path.write_bytes(bytes(data))
    with pytest.raises(extract.LayoutError):
        extract.run(root, out)


def test_dotfiles_ignored_and_cli_exit_codes(export):
    root, out, start = export
    write_session(root, "0000001", start, [minute_rec()] * 3)
    (root / ".DS_Store").write_bytes(b"junk")
    assert extract.main([str(root), "--out", str(out)]) == 0
    assert json.loads((out / "manifest.json").read_text())["ignored_entries"] == [".DS_Store"]
    (root / "bad").mkdir()
    assert extract.main([str(root), "--out", str(out)]) == 2


def test_output_must_not_overlap_input(export):
    root, out, start = export
    write_session(root, "0000001", start, [minute_rec()] * 3)
    with pytest.raises(extract.ExtractError):
        extract.run(root, root / "out")


def test_schema_headers_and_ahi_confidence(export):
    root, out, start = export
    write_session(root, "0000001", start, [minute_rec()] * 3)
    extract.run(root, out)
    schema = json.loads((out / "schema.json").read_text())
    for name, spec in schema["files"].items():
        with open(out / name, newline="") as handle:
            assert next(csv.reader(handle)) == [col["name"] for col in spec["columns"]]
        for col in spec["columns"]:
            assert col["confidence"] in schema["confidence_levels"]
            assert "probable_" not in col["name"]
    ahi = {col["name"]: col for col in schema["files"]["sessions.csv"]["columns"]}["ahi"]
    assert ahi["confidence"] == "confirmed"
    assert "device screen" in ahi["source"]


def test_input_untouched_and_rerun_identical(export):
    root, out, start = export
    write_session(root, "0000001", start, [minute_rec()] * 3)
    before = {
        path: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*")
        if path.is_file()
    }
    extract.run(root, out)
    extract.run(root, out)
    out2 = out.parent / "out2"
    extract.run(root, out2)
    for name in ("sessions.csv", "nights.csv", "minutes.csv", "schema.json"):
        assert (out / name).read_bytes() == (out2 / name).read_bytes()
    after = {
        path: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*")
        if path.is_file()
    }
    assert before == after


def test_workflow_dispatches_extract_subcommand(export, monkeypatch):
    root, out, start = export
    write_session(root, "0000001", start, [minute_rec()] * 3)
    monkeypatch.setattr("sys.argv", ["appbyscribe", "extract", str(root), "--out", str(out)])
    with pytest.raises(SystemExit) as exited:
        workflow_main()
    assert exited.value.code == 0
    assert (out / "sessions.csv").is_file()
    assert json.loads((out / "schema.json").read_text())["files"]["sessions.csv"]
