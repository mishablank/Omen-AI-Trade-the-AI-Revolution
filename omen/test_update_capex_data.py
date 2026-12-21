import datetime
import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "ucd", Path(__file__).parent / "update-capex-data.py")
ucd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ucd)


def test_roc_ym_converts_republic_calendar():
    assert ucd.roc_ym("11506") == "2026-06"
    assert ucd.roc_ym("9912") == "2010-12"
    assert ucd.roc_ym("bogus") is None
    assert ucd.roc_ym("") is None


TSMC_ROWS = [
    {"公司代號": "2317", "資料年月": "11506", "營業收入-當月營收": "1"},
    {"公司代號": "2330", "資料年月": "11506",
     "營業收入-當月營收": "442679969",
     "營業收入-上月比較增減(%)": "6.164589232380731",
     "營業收入-去年同月增減(%)": "67.86685548491262",
     "累計營業收入-前期比較增減(%)": "35.613194655616326",
     "備註": "因先進製程產品需求增加所致。"},
]


def test_parse_tsmc_rows_picks_2330_and_scales_to_billions():
    out = ucd.parse_tsmc_rows(TSMC_ROWS)
    assert out["asof"] == "2026-06"
    # 442,679,969 thousand NTD -> 442.7B NTD
    assert out["rev_ntd_b"] == 442.7
    assert out["mom_pct"] == 6.2
    assert out["yoy_pct"] == 67.9
    assert out["ytd_yoy_pct"] == 35.6
    assert "先進製程" in out["note"]


def test_parse_tsmc_rows_missing_symbol_is_none():
    assert ucd.parse_tsmc_rows([{"公司代號": "2317", "資料年月": "11506"}]) is None
    assert ucd.parse_tsmc_rows([]) is None


def test_efts_windows_are_contiguous_and_iso():
    cur, prev = ucd.efts_windows(datetime.date(2026, 7, 19), days=90)
    assert cur == ("2026-04-21", "2026-07-19")
    assert prev == ("2026-01-21", "2026-04-20")
    # contiguous: prev ends the day before cur starts
    assert (datetime.date.fromisoformat(cur[0])
            - datetime.date.fromisoformat(prev[1])).days == 1


def test_parse_efts_total_reads_hit_count():
    assert ucd.parse_efts_total({"hits": {"total": {"value": 17}}}) == 17
    assert ucd.parse_efts_total({"hits": {}}) is None
    assert ucd.parse_efts_total({}) is None


RAMP_CSV = """date_month,series,adoption_rate_pct,mom_change_pp,yoy_change_pp
2026-04-01,Ramp AI Index,53.10,0.60,13.00
2026-04-01,U.S. Census BTOS estimate,19.80,0.30,
2026-05-01,Ramp AI Index,54.17,1.07,12.80
2026-05-01,U.S. Census BTOS estimate,20.05,0.25,
2026-06-01,Ramp AI Index,54.95,0.78,12.23
2026-06-01,U.S. Census BTOS estimate,20.6,0.55,
"""


def test_parse_ramp_csv_headline_and_contrast_series():
    out = ucd.parse_ramp_csv(RAMP_CSV)
    assert out["asof"] == "2026-06"
    assert out["adoption_pct"] == 55.0
    assert out["mom_pp"] == 0.8
    assert out["yoy_pp"] == 12.2
    assert out["btos_pct"] == 20.6
    assert out["btos_asof"] == "2026-06"
    assert out["series"][-1] == ["2026-06", 55.0]
    assert [ym for ym, _ in out["series"]] == ["2026-04", "2026-05", "2026-06"]


def test_parse_ramp_csv_series_tail_capped():
    rows = ["date_month,series,adoption_rate_pct,mom_change_pp,yoy_change_pp"]
    for m in range(1, 13):
        rows.append(f"2025-{m:02d}-01,Ramp AI Index,{40 + m}.0,0.5,10.0")
    out = ucd.parse_ramp_csv("\n".join(rows), keep=6)
    assert len(out["series"]) == 6
    assert out["series"][-1] == ["2025-12", 52.0]
    assert out["btos_pct"] is None


def test_parse_ramp_csv_garbage_is_none():
    assert ucd.parse_ramp_csv("not,a,ramp\n1,2,3\n") is None
    assert ucd.parse_ramp_csv("") is None


AEI_META = {
    "lastModified": "2026-06-26T23:21:00.000Z",
    "siblings": [
        {"rfilename": "README.md"},
        {"rfilename": "release_2025_02_10/automation_vs_augmentation.csv"},
        {"rfilename": "release_2025_09_15/data.csv"},
        {"rfilename": "release_2025_03_27/README.md"},
    ],
}


def test_parse_aei_latest_release_and_modified():
    out = ucd.parse_aei(AEI_META)
    assert out["latest_release"] == "2025-09-15"
    assert out["last_modified"] == "2026-06-26"


def test_parse_aei_no_releases():
    out = ucd.parse_aei({"lastModified": "2026-06-26T23:21:00.000Z", "siblings": []})
    assert out["latest_release"] is None


def test_snapshot_row_flattens_payload():
    payload = {
        "updated": "2026-07-19T12:00:00Z",
        "tsmc": {"asof": "2026-06", "rev_ntd_b": 442.7, "yoy_pct": 67.9},
        "ramp": {"asof": "2026-06", "adoption_pct": 55.0},
        "issuance": {"cur": {"debt": 9, "s1_ai": 4, "formd_ai": 8}},
    }
    row = ucd.snapshot_row(payload)
    assert row == ["2026-07-19T12:00:00Z", 442.7, 67.9, 55.0, 9, 4, 8]


def test_snapshot_row_tolerates_missing_blocks():
    row = ucd.snapshot_row({"updated": "2026-07-19T12:00:00Z"})
    assert row[0] == "2026-07-19T12:00:00Z"
    assert row[1:] == ["", "", "", "", "", ""]


def test_append_snapshot_creates_header_then_appends(tmp_path, monkeypatch):
    monkeypatch.setattr(ucd, "SNAP", tmp_path / "capex-snapshots.csv")
    payload = {"updated": "2026-07-19T12:00:00Z",
               "tsmc": {"rev_ntd_b": 442.7, "yoy_pct": 67.9},
               "ramp": {"adoption_pct": 55.0},
               "issuance": {"cur": {"debt": 29, "s1_ai": 391, "formd_ai": 8}}}
    ucd.append_snapshot(payload)
    ucd.append_snapshot(payload)
    lines = (tmp_path / "capex-snapshots.csv").read_text().splitlines()
    assert lines[0] == ("updated,tsmc_rev_ntd_b,tsmc_yoy_pct,"
                       "ramp_adoption_pct,debt_90d,s1_ai_90d,formd_ai_90d")
    assert len(lines) == 3 and lines[1] == lines[2]
    assert lines[1] == "2026-07-19T12:00:00Z,442.7,67.9,55.0,29,391,8"


def test_refresh_survives_failing_fetchers_and_writes_json(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ucd, "OUT", tmp_path / "capex-data.json")
    monkeypatch.setattr(ucd, "SNAP", tmp_path / "capex-snapshots.csv")
    monkeypatch.setattr(ucd, "fetch_tsmc", lambda: {"asof": "2026-06", "rev_ntd_b": 442.7})
    monkeypatch.setattr(ucd, "fetch_issuance", lambda: (_ for _ in ()).throw(OSError("down")))
    monkeypatch.setattr(ucd, "fetch_ramp", lambda: None)
    monkeypatch.setattr(ucd, "fetch_aei", lambda: {"latest_release": "2026-06-26"})
    monkeypatch.setattr(ucd, "fetch_860m", lambda: None)
    monkeypatch.setattr(ucd, "fetch_capex_gdp", lambda: None)
    monkeypatch.setattr(ucd, "fetch_agents", lambda prev=None: None)
    monkeypatch.setattr(ucd, "fetch_token_prices", lambda: None)
    ucd.refresh()
    import json
    d = json.loads((tmp_path / "capex-data.json").read_text())
    assert d["tsmc"]["rev_ntd_b"] == 442.7
    assert d["issuance"] is None          # failed fetcher -> null, not a crash
    assert d["eia"] is None
    assert d["manual"] == ucd.MANUAL  # structural — MANUAL values are hand-refreshed
    assert "issuance: FAILED down" in capsys.readouterr().err
    assert (tmp_path / "capex-snapshots.csv").exists()


def test_parse_ramp_csv_unordered_rows_pick_latest_month():
    text = ("date_month,series,adoption_rate_pct,mom_change_pp,yoy_change_pp\n"
            "2026-06-01,Ramp AI Index,55.0,0.8,12.2\n"
            "2026-06-01,U.S. Census BTOS estimate,20.6,0.55,\n"
            "2026-05-01,Ramp AI Index,54.2,1.1,12.8\n"
            "2026-05-01,U.S. Census BTOS estimate,20.0,0.25,\n")
    out = ucd.parse_ramp_csv(text)
    assert out["asof"] == "2026-06"
    assert out["btos_asof"] == "2026-06"
    assert out["btos_pct"] == 20.6


def test_parse_tsmc_rows_malformed_revenue_is_none():
    rows = [{"公司代號": "2330", "資料年月": "11506", "營業收入-當月營收": ""}]
    assert ucd.parse_tsmc_rows(rows) is None
    rows[0]["營業收入-當月營收"] = "N/A"
    assert ucd.parse_tsmc_rows(rows) is None


def test_fetch_issuance_carries_none_counts_without_crashing(monkeypatch):
    monkeypatch.setattr(ucd, "efts_count", lambda *a, **k: None)
    out = ucd.fetch_issuance(datetime.date(2026, 7, 19))
    assert out["cur"]["debt"] is None and out["prev"]["s1_ai"] is None


def test_refresh_eia_failure_is_null_not_a_crash(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ucd, "OUT", tmp_path / "capex-data.json")
    monkeypatch.setattr(ucd, "SNAP", tmp_path / "capex-snapshots.csv")
    for n in ("fetch_tsmc", "fetch_issuance", "fetch_ramp", "fetch_aei",
              "fetch_capex_gdp"):
        monkeypatch.setattr(ucd, n, lambda: None)
    monkeypatch.setattr(ucd, "fetch_agents", lambda prev=None: None)
    monkeypatch.setattr(ucd, "fetch_token_prices", lambda: None)
    monkeypatch.setattr(ucd, "fetch_860m", lambda: (_ for _ in ()).throw(OSError("down")))
    ucd.refresh()
    import json
    assert json.loads((tmp_path / "capex-data.json").read_text())["eia"] is None
    assert "eia: FAILED down" in capsys.readouterr().err


def test_refresh_carries_forward_prev_on_failure(tmp_path, monkeypatch):
    out = tmp_path / "capex-data.json"
    import json
    out.write_text(json.dumps({
        "tsmc": {"asof": "2026-05", "rev_ntd_b": 400.0},
        "ramp": {"asof": "2026-05", "adoption_pct": 54.0},
        "issuance": {"cur": {"debt": 20}}, "aei": {"latest_release": "old"},
    }))
    monkeypatch.setattr(ucd, "OUT", out)
    monkeypatch.setattr(ucd, "SNAP", tmp_path / "capex-snapshots.csv")
    monkeypatch.setattr(ucd, "fetch_tsmc", lambda: {"asof": "2026-06", "rev_ntd_b": 442.7})
    monkeypatch.setattr(ucd, "fetch_issuance", lambda: (_ for _ in ()).throw(OSError("down")))
    monkeypatch.setattr(ucd, "fetch_ramp", lambda: None)
    monkeypatch.setattr(ucd, "fetch_aei", lambda: None)
    monkeypatch.setattr(ucd, "fetch_860m", lambda: None)
    monkeypatch.setattr(ucd, "fetch_capex_gdp", lambda: None)
    monkeypatch.setattr(ucd, "fetch_agents", lambda prev=None: None)
    monkeypatch.setattr(ucd, "fetch_token_prices", lambda: None)
    ucd.refresh()
    d = json.loads(out.read_text())
    assert d["tsmc"]["rev_ntd_b"] == 442.7          # live value wins
    assert d["issuance"]["cur"]["debt"] == 20        # failed -> last good carried
    assert d["ramp"]["adoption_pct"] == 54.0         # None -> last good carried
    assert d["aei"]["latest_release"] == "old"


def test_refresh_skips_snapshot_when_all_feeds_down(tmp_path, monkeypatch):
    monkeypatch.setattr(ucd, "OUT", tmp_path / "capex-data.json")
    monkeypatch.setattr(ucd, "SNAP", tmp_path / "capex-snapshots.csv")
    for n in ("fetch_tsmc", "fetch_issuance", "fetch_ramp", "fetch_aei",
              "fetch_860m", "fetch_capex_gdp"):
        monkeypatch.setattr(ucd, n, lambda: None)
    monkeypatch.setattr(ucd, "fetch_agents", lambda prev=None: None)
    monkeypatch.setattr(ucd, "fetch_token_prices", lambda: None)
    ucd.refresh()
    assert not (tmp_path / "capex-snapshots.csv").exists()  # no blank history row


def test_every_worker_data_path_is_run_worker_first():
    """Guard the class of bug the red team caught: a DATA_FILES path missing from
    wrangler run_worker_first serves the stale bundled asset, not the live R2 copy."""
    import json
    import re
    root = Path(__file__).resolve().parents[1]
    worker = (root / "worker.js").read_text()
    block = re.search(r"const DATA_FILES\s*=\s*\{(.*?)\};", worker, re.S).group(1)
    data_paths = set(re.findall(r'"(/[^"]+)":', block))
    wrangler_raw = (root / "wrangler.jsonc").read_text()
    wrangler = json.loads(re.sub(r"//[^\n]*", "", wrangler_raw))
    rwf = set(wrangler["assets"]["run_worker_first"])
    missing = data_paths - rwf
    assert not missing, f"DATA_FILES paths absent from run_worker_first: {missing}"


def test_every_worker_data_path_is_uploaded_to_r2():
    """The third list. run_worker_first only routes the request; if refresh.yml never
    puts the file in the bucket, every request misses R2 and falls back to the bundled
    asset, which is the same freeze in a different disguise."""
    import re
    root = Path(__file__).resolve().parents[1]
    worker = (root / "worker.js").read_text()
    block = re.search(r"const DATA_FILES\s*=\s*\{(.*?)\};", worker, re.S).group(1)
    keys = set(re.findall(r'key:\s*"([^"]+)"', block))
    workflow = (root / ".github/workflows/refresh.yml").read_text()
    uploaded = set(re.findall(r'^\s*put\s+(\S+)\s', workflow, re.M))
    pipeline = (root / "omen/pipeline.py").read_text()
    assert "pipeline.py research --remote" in workflow
    assert "pipeline.py core --remote" in (root / ".github/workflows/core.yml").read_text()
    uploaded.update(re.findall(r'(?:put|bucket)\((?:prefix\+)?"([^"]+)"\s*,', pipeline.replace(" ", "")))
    missing = keys - uploaded
    assert not missing, f"DATA_FILES keys never uploaded to R2 by refresh.yml: {missing}"


def test_every_page_fetched_data_file_is_live_served():
    """Any same-origin data file a page fetches at runtime has to come off the R2 path,
    or the panel silently freezes at whatever was bundled on the last deploy. This is
    how china-data.json served 6-day-old Vercel/Ollama numbers while the batch job was
    refreshing it on time every 30 minutes."""
    import re
    root = Path(__file__).resolve().parents[1]
    worker = (root / "worker.js").read_text()
    block = re.search(r"const DATA_FILES\s*=\s*\{(.*?)\};", worker, re.S).group(1)
    keys = set(re.findall(r'key:\s*"([^"]+)"', block))
    fetched = set()
    for page in (root / "omen").glob("*.html"):
        fetched |= set(re.findall(
            r'(?:fetch|jget)\(\s*"([a-z0-9-]+\.(?:json|csv))"', page.read_text()))
    missing = fetched - keys
    assert not missing, f"pages fetch data files that are not live-served: {missing}"


def _cron_covered_hours(crons):
    """(day-of-week, hour) pairs that at least one cron expression fires in."""
    def expand(field, lo, hi):
        out = set()
        for part in field.split(","):
            step = 1
            if "/" in part:
                part, raw = part.split("/")
                step = int(raw)
            if part == "*":
                start, end = lo, hi
            elif "-" in part:
                start, end = (int(x) for x in part.split("-"))
            else:
                start = end = int(part)
            out |= set(range(start, end + 1, step))
        return out

    covered = set()
    for cron in crons:
        _minute, hour, _dom, _month, dow = cron.split()
        for d in expand(dow, 0, 6):
            for h in expand(hour, 0, 23):
                covered.add((d % 7, h))
    return covered


def test_core_fallback_has_no_uncovered_hours():
    import re
    root = Path(__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/core.yml").read_text()
    crons = re.findall(r'^\s*- cron:\s*"([^"]+)"', workflow, re.M)
    assert crons, "no cron schedule found in core.yml"
    gaps = {(d, h) for d in range(7) for h in range(24)} - _cron_covered_hours(crons)
    assert not gaps, f"hours with no refresh trigger (dow, hour UTC): {sorted(gaps)}"


# ---------- US vs CN platform capex asymmetry ----------

# refresh() runs every fetcher. No test in this file may reach EDGAR or FRED - including
# refresh tests other changes add later, which cannot know to stub this one - so the
# network entry point is stubbed file-wide. Nothing here tests it directly; the pure
# pieces (parse_annual_cny, last_four_quarters, capex_asymmetry) are tested below.
ucd.fetch_capex_asymmetry = lambda: None

def test_parse_annual_cny_takes_the_latest_full_year_latest_filing():
    j = {"units": {"CNY": [
        {"start": "2024-01-01", "end": "2024-12-31", "val": 8134000000, "filed": "2025-03-28"},
        {"start": "2025-01-01", "end": "2025-06-30", "val": 5000000000, "filed": "2025-08-20"},
        {"start": "2025-01-01", "end": "2025-12-31", "val": 12000000000, "filed": "2026-03-01"},
        {"start": "2025-01-01", "end": "2025-12-31", "val": 12073000000, "filed": "2026-03-17"},
    ], "USD": [{"start": "2025-01-01", "end": "2025-12-31", "val": 1, "filed": "2026-03-17"}]}}
    assert ucd.parse_annual_cny(j) == {"fy_end": "2025-12-31", "cny_b": 12.073}
    assert ucd.parse_annual_cny({"units": {}}) is None


def test_last_four_quarters_requires_four_consecutive():
    q = {"2025Q2": 1.0, "2025Q3": 2.0, "2025Q4": 3.0, "2026Q1": 4.0, "2026Q2": 5.0}
    assert ucd.last_four_quarters(q) == (["2025Q3", "2025Q4", "2026Q1", "2026Q2"], 14.0)
    assert ucd.last_four_quarters({"2025Q3": 1, "2025Q4": 1, "2026Q2": 1, "2026Q3": 1}) is None
    assert ucd.last_four_quarters({"2026Q1": 1, "2026Q2": 1}) is None


US_FUND = {"asof": "2026-09-07", "per_filer": {
    "per": {"MSFT": {"quarters": ["2025Q3", "2025Q4", "2026Q1", "2026Q2"]},
            "ORCL": {"quarters": ["2025Q3", "2025Q4", "2026Q1", "2026Q2"]}},
    "totals": {"capex_ttm_b": 500.0}}}
CN_MANUAL = {"BABA": {"quarters": {"2025Q3": 30, "2025Q4": 30, "2026Q1": 30, "2026Q2": 70},
                      "asof": "2026-08"},
             "TCEHY": {"quarters": {"2026Q1": 30, "2026Q2": 50}, "asof": "2026-08"}}


def test_capex_asymmetry_converts_cn_at_fred_rate_and_states_each_basis():
    out = ucd.capex_asymmetry(US_FUND, CN_MANUAL, {"fy_end": "2025-12-31", "cny_b": 40.0},
                              {"d": "2026-09-18", "v": 8.0})
    assert out["cn_ttm_cny_b"] == 200.0 and out["cn_ttm_usd_b"] == 25.0
    assert out["ratio"] == 20.0 and out["us_windows"] == ["2025Q3–2026Q2"]
    syms = {c["sym"]: c for c in out["cn"]}
    assert set(syms) == {"BABA", "BIDU"}          # TCEHY has only two quarters keyed: left out
    assert syms["BIDU"]["basis"].startswith("latest fiscal year")


def test_capex_asymmetry_none_without_us_side_or_fx():
    fx = {"d": "2026-09-18", "v": 7.0}
    assert ucd.capex_asymmetry(None, CN_MANUAL, None, fx) is None
    assert ucd.capex_asymmetry(US_FUND, CN_MANUAL, None, None) is None
    assert ucd.capex_asymmetry(US_FUND, {}, None, fx) is None


def test_cn_capex_manual_entries_are_dated_and_sourced():
    for sym, rec in ucd.MANUAL["cn_capex"].items():
        assert rec["asof"] and rec["src"].startswith("https://"), sym
        assert ucd.last_four_quarters(rec["quarters"]), f"{sym}: no four consecutive quarters"


# ---------- EIA-860M monthly workbook (keyless) ----------

def _xlsx(sheets):
    """Minimal .xlsx blob: {sheet name: [[cell, ...], ...]}. Strings go through a real
    sharedStrings table so the fixture exercises the same path as EIA's workbook."""
    import io
    import zipfile
    from xml.sax.saxutils import escape

    shared, index = [], {}
    def sid(s):
        if s not in index:
            index[s] = len(shared)
            shared.append(s)
        return index[s]

    def col(n):
        name = ""
        while n >= 0:
            name = chr(ord("A") + n % 26) + name
            n = n // 26 - 1
        return name

    parts = {}
    names = list(sheets)
    for i, name in enumerate(names, start=1):
        xml = ['<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>']
        for r, row in enumerate(sheets[name], start=1):
            xml.append(f'<row r="{r}">')
            for c, val in enumerate(row):
                if val is None:
                    continue                      # a genuinely absent cell, as Excel writes it
                ref = f"{col(c)}{r}"
                if isinstance(val, (int, float)):
                    xml.append(f'<c r="{ref}"><v>{val}</v></c>')
                else:
                    xml.append(f'<c r="{ref}" t="s"><v>{sid(val)}</v></c>')
            xml.append("</row>")
        xml.append("</sheetData></worksheet>")
        parts[f"xl/worksheets/sheet{i}.xml"] = "".join(xml)

    wb = ['<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
          'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>']
    rels = ['<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">']
    for i, name in enumerate(names, start=1):
        wb.append(f'<sheet name="{escape(name)}" sheetId="{i}" r:id="rId{i}"/>')
        rels.append(f'<Relationship Id="rId{i}" Target="worksheets/sheet{i}.xml" '
                    'Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                    'relationships/worksheet"/>')
    wb.append("</sheets></workbook>")
    rels.append("</Relationships>")

    ss = ['<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">']
    ss += [f"<si><t>{escape(s)}</t></si>" for s in shared]
    ss.append("</sst>")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/workbook.xml", "".join(wb))
        z.writestr("xl/_rels/workbook.xml.rels", "".join(rels))
        z.writestr("xl/sharedStrings.xml", "".join(ss))
        for path, xml in parts.items():
            z.writestr(path, xml)
    return buf.getvalue()


_860M_HDR = ["Entity ID", "Plant Name", "Nameplate Capacity (MW)", "Status"]


def _860m_blob():
    return _xlsx({
        "Operating": [
            ["Inventory of Operating Generators as of April 2026"], [],
            _860M_HDR,
            ["1", "Alpha", "1000", "(OP) Operating"],
            ["2", "Beta", "500", "(OP) Operating"],
            ["3", "Gamma", "250", "(SB) Standby"],
        ],
        "Planned": [
            ["Inventory of Planned Generators as of April 2026"], [],
            _860M_HDR,
            ["4", "Delta", "300", "(P) Planned for installation, but regulatory approvals not initiated"],
            ["5", "Epsilon", "200", "(L) Regulatory approvals pending"],
            ["6", "Zeta", "120", "(U) Under construction, less than or equal to 50 percent complete"],
            ["7", "Eta", "80", "(V) Under construction, more than 50 percent complete"],
        ],
        "Canceled or Postponed": [
            ["Inventory of Canceled or Indefinitely Postponed Projects as of April 2026"], [],
            _860M_HDR,
            ["8", "Theta", "400", ""],
        ],
    })


def test_parse_860m_groups_nameplate_by_status_across_sheets():
    out = ucd.parse_860m(_860m_blob())
    assert out["asof"] == "2026-04"
    assert out["operating_gw"] == 1.5      # standby is not operating capacity
    assert out["planned_gw"] == 0.5
    assert out["under_construction_gw"] == 0.2
    assert out["canceled_gw"] == 0.4


def test_parse_860m_canceled_sheet_is_the_stranded_pipeline():
    """The 'Canceled or Postponed' sheet is thesis v's own metric in federal data and
    has no equivalent in the API route this replaced — announced capacity that stopped."""
    out = ucd.parse_860m(_860m_blob())
    assert out["canceled_gw"] == 0.4


def test_parse_860m_absent_status_group_is_none_not_zero():
    blob = _xlsx({"Operating": [
        ["Inventory of Operating Generators as of April 2026"], [],
        _860M_HDR, ["1", "Alpha", "1000", "(OP) Operating"]]})
    out = ucd.parse_860m(blob)
    assert out["operating_gw"] == 1.0
    assert out["planned_gw"] is None
    assert out["under_construction_gw"] is None
    assert out["canceled_gw"] is None


def test_parse_860m_tolerates_absent_cells_in_a_row():
    """Excel omits empty cells entirely, so column position has to come from the cell
    reference, not from counting siblings — otherwise Status shifts left and every
    row lands in the wrong bucket."""
    blob = _xlsx({"Planned": [
        ["Inventory of Planned Generators as of April 2026"], [],
        _860M_HDR,
        ["9", None, "1500", "(V) Under construction, more than 50 percent complete"]]})
    assert ucd.parse_860m(blob)["under_construction_gw"] == 1.5


def test_parse_860m_no_recognisable_sheet_is_none():
    assert ucd.parse_860m(_xlsx({"Notes": [["nothing here"]]})) is None


def test_status_code_extracts_parenthesised_code():
    assert ucd.status_code("(V) Under construction, more than 50 percent complete") == "V"
    assert ucd.status_code("(OP) Operating") == "OP"
    assert ucd.status_code("") is None
    assert ucd.status_code(None) is None


def test_sheet_asof_reads_the_title_row():
    assert ucd.sheet_asof("Inventory of Planned Generators as of April 2026") == "2026-04"
    assert ucd.sheet_asof("Inventory of Operating Generators as of December 2025") == "2025-12"
    assert ucd.sheet_asof("something else") is None


def test_eia_860m_urls_walk_back_from_current_month():
    urls = ucd.eia_860m_urls(datetime.date(2026, 8, 2))
    assert urls[0].endswith("/xls/august_generator2026.xlsx")
    assert "/xls/july_generator2026.xlsx" in urls[1]
    assert any("/archive/xls/" in u for u in urls)
    # the release rolls over a year boundary without asking for month 0
    jan = ucd.eia_860m_urls(datetime.date(2026, 1, 5))
    assert "/xls/december_generator2025.xlsx" in jan[1]


def test_fetch_860m_skips_html_redirect_pages(monkeypatch):
    """A missing month redirects to an HTML page that answers 200. Taking the first
    200 would parse a web page as a workbook and blank the panel."""
    blob = _860m_blob()
    seen = []
    def fake(url, **kw):
        seen.append(url)
        return b"<!DOCTYPE html><html>404</html>" if len(seen) < 3 else blob
    monkeypatch.setattr(ucd, "get_bytes", fake)
    out = ucd.fetch_860m(ref=datetime.date(2026, 8, 2))
    assert out["operating_gw"] == 1.5
    assert len(seen) == 3


def test_fetch_860m_all_candidates_missing_is_none(monkeypatch):
    monkeypatch.setattr(ucd, "get_bytes", lambda url, **kw: b"<html>nope</html>")
    assert ucd.fetch_860m(ref=datetime.date(2026, 8, 2)) is None


# ---------- memory pulse ----------

# refresh() runs every fetcher. No test in this file may reach TrendForce - including
# refresh tests other changes add later - so the scan is stubbed file-wide; memory_pulse
# then runs offline on the MANUAL seed. Tests that exercise the scan gate re-patch it.
ucd.scan_trendforce = lambda: None

TF_BODY = ("<h1>AI Server Demand Continues to Support Memory Prices in 3Q26</h1><p>TrendForce "
           "Conventional DRAM contract prices are forecast to rise 13&ndash;18% QoQ in 3Q26, while "
           "NAND Flash contract prices are expected to increase 10&ndash;15%</p>")


def test_tf_contract_reads_the_release_sentence_not_the_headline():
    got = ucd.tf_contract(TF_BODY, "/presscenter/news/20260703-13134.html")
    assert got == {"quarter": "3Q26", "direction": "rise", "lo": 13, "hi": 18,
                   "published": "2026-07-03", "source": "trendforce-press",
                   "url": "https://www.trendforce.com/presscenter/news/20260703-13134.html"}


def test_tf_contract_directions_and_single_figures():
    down = ucd.tf_contract("Conventional DRAM contract prices are expected to decline 5% QoQ in 1Q27")
    assert (down["direction"], down["lo"], down["hi"], down["quarter"]) == ("fall", 5, 5, "1Q27")
    flat = ucd.tf_contract("Conventional DRAM contract prices are projected to remain flat in 2Q27")
    assert flat["direction"] == "flat" and flat["hi"] is None
    assert ucd.tf_contract("NAND Flash contract prices are forecast to rise 10% QoQ in 3Q26") is None


def test_tf_list_parses_press_center_links_once():
    page = ('<a href="/presscenter/news/20260922-13249.html">DRAM Module Revenue Surges</a>'
            '<a href="/presscenter/news/20260922-13249.html"><img/></a>'
            '<a href="/presscenter/news/20260921-13247.html"> Panel <b>Fab</b> Utilization </a>')
    assert ucd.tf_list(page) == [("/presscenter/news/20260922-13249.html", "DRAM Module Revenue Surges"),
                                 ("/presscenter/news/20260921-13247.html", "Panel Fab Utilization")]


def test_pick_contract_prefers_fresh_then_the_newer_quarter():
    seed = {"quarter": "3Q26", "published": "2026-07-03", "source": "manual"}
    carried = {"quarter": "4Q26", "published": "2026-10-02", "source": "trendforce-press"}
    fresh = {"quarter": "4Q26", "published": "2026-10-20", "source": "trendforce-press"}
    assert ucd.pick_contract(fresh, carried, seed) is fresh
    assert ucd.pick_contract(None, carried, seed) is carried     # scan quiet: keep the newer
    assert ucd.pick_contract(None, None, seed) is seed
    assert ucd.newest_quarter([{"quarter": "4Q26"}, {"quarter": "1Q27"}])["quarter"] == "1Q27"


def test_korea_pulse_enforces_the_asof():
    k = {"chip_exports_yoy_pct": 259.0, "chip_exports_usd_b": 34.1, "window": "Sep 1-20",
         "asof": "2026-09-21"}
    assert ucd.korea_pulse(k, datetime.date(2026, 9, 26))["stale"] is False
    late = ucd.korea_pulse(k, datetime.date(2026, 10, 15))
    assert late["stale"] is True and late["age_days"] == 24
    assert ucd.korea_pulse({"chip_exports_yoy_pct": None, "asof": None}, datetime.date(2026, 9, 26)) is None


def test_memory_pulse_scans_at_most_once_per_window(monkeypatch):
    calls = []
    monkeypatch.setattr(ucd, "scan_trendforce", lambda: calls.append(1) or None)
    now = datetime.datetime(2026, 9, 26, 12, tzinfo=datetime.timezone.utc)
    out = ucd.memory_pulse({}, now)
    assert calls == [1] and out["checked"] == "2026-09-26T12:00:00Z"
    assert out["dram_contract"]["quarter"] == ucd.MANUAL["memory"]["dram_contract"]["quarter"]
    again = ucd.memory_pulse(out, now + datetime.timedelta(hours=3))
    assert calls == [1] and again["checked"] == out["checked"]    # inside the window: no scan
    ucd.memory_pulse(out, now + datetime.timedelta(hours=ucd.TF_SCAN_HOURS + 1))
    assert calls == [1, 1]


def test_memory_pulse_survives_a_failed_scan(monkeypatch):
    monkeypatch.setattr(ucd, "scan_trendforce", lambda: (_ for _ in ()).throw(OSError("down")))
    out = ucd.memory_pulse({"dram_contract": {"quarter": "4Q26", "published": "2026-10-02"}})
    assert out["dram_contract"]["quarter"] == "4Q26" and out["checked"] is None


# ---------- Census C30 data-center construction + capex/GDP ----------

def _c30_blob():
    return _xlsx({"Sheet1": [
        ["Value of Private Construction Put in Place - Seasonally Adjusted Annual Rate"],
        [], [], [], [],
        ["Type of Construction:", "May\n2026p", "Apr\n2026r", "Mar\n2026r",
         "Feb\n2026r", "Jan\n2026r", "May\n2025r"],
        ["        Office", "107558", "107334", "107164", "106772", "105913", "102760"],
        ["            Data center", "59307", "58977", "58121", "57361", "56211", "48210"],
        ["            Financial", "9000", "8900", "8800", "8700", "8600", "8500"],
    ]})


def test_parse_c30_reads_the_data_center_line():
    out = ucd.parse_c30(_c30_blob())
    assert out["asof"] == "2026-05"
    assert out["dc_saar_musd"] == 59307.0
    assert out["yoy_pct"] == 23.0          # computed from the year-ago column, not the rounded one


def test_parse_c30_ignores_the_office_parent_row():
    """'Data center' is nested under 'Office'; matching loosely would pick the parent
    and overstate the series by ~1.8x."""
    assert ucd.parse_c30(_c30_blob())["dc_saar_musd"] == 59307.0


def test_parse_c30_without_year_ago_column_has_no_yoy():
    blob = _xlsx({"Sheet1": [
        ["Value of Private Construction Put in Place"], [], [], [], [],
        ["Type of Construction:", "May\n2026p"],
        ["            Data center", "59307"]]})
    out = ucd.parse_c30(blob)
    assert out["dc_saar_musd"] == 59307.0
    assert out["yoy_pct"] is None


def test_parse_c30_missing_row_is_none():
    blob = _xlsx({"Sheet1": [["x"], [], [], [], [],
                             ["Type of Construction:", "May\n2026p"],
                             ["            Financial", "9000"]]})
    assert ucd.parse_c30(blob) is None


def test_c30_month_parses_the_stacked_header():
    assert ucd.c30_month("May\n2026p") == "2026-05"
    assert ucd.c30_month("Apr\n2026r") == "2026-04"
    assert ucd.c30_month("Dec\n2025") == "2025-12"
    assert ucd.c30_month("Type of Construction:") is None


def test_capex_gdp_pct_uses_the_definition_the_page_states():
    """Data-center construction (SAAR, $M) plus computer & peripheral equipment
    investment (SAAR, $B), over nominal GDP (SAAR, $B)."""
    assert ucd.capex_gdp_pct(59307.0, 406.4, 32475.2) == 1.43


def test_capex_gdp_pct_missing_input_is_none():
    assert ucd.capex_gdp_pct(None, 406.4, 32475.2) is None
    assert ucd.capex_gdp_pct(59307.0, None, 32475.2) is None
    assert ucd.capex_gdp_pct(59307.0, 406.4, 0) is None


def test_fred_last_takes_the_final_observation(monkeypatch: pytest.MonkeyPatch) -> None:
    csv = "observation_date,GDP\n2026-01-01,31865.721\n2026-04-01,32475.210\n"
    monkeypatch.setattr(ucd, "get", lambda *args, **kwargs: csv)
    assert ucd.fred_last("GDP") == {"d": "2026-04-01", "v": 32475.21}


def test_fred_last_skips_missing_observations(monkeypatch: pytest.MonkeyPatch) -> None:
    csv = "observation_date,X\n2026-01-01,1.0\n2026-04-01,.\n"
    monkeypatch.setattr(ucd, "get", lambda *args, **kwargs: csv)
    assert ucd.fred_last("X") == {"d": "2026-01-01", "v": 1.0}


def test_fred_last_rejects_empty_response(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ucd, "get", lambda *a, **k: "observation_date,X\n")
    with pytest.raises(ValueError, match="empty"):
        ucd.fred_last("X")


# ---------- agent-stack installs ----------

def test_parse_npm_point_reads_downloads():
    assert ucd.parse_npm_point({"downloads": 412345, "package": "x"}) == 412345
    assert ucd.parse_npm_point({"downloads": "9"}) == 9
    assert ucd.parse_npm_point({"downloads": -1}) is None
    assert ucd.parse_npm_point({"error": "not found"}) is None
    assert ucd.parse_npm_point(None) is None


def test_parse_pypi_recent_reads_last_week():
    assert ucd.parse_pypi_recent({"data": {"last_week": 71234}}) == 71234
    assert ucd.parse_pypi_recent({"data": {}}) is None
    assert ucd.parse_pypi_recent({}) is None
    assert ucd.parse_pypi_recent(None) is None


def test_merge_agent_series_dedupes_same_day_and_caps():
    prev = [["2026-08-01", 100], ["2026-08-02", 110]]
    out = ucd.merge_agent_series(prev, "2026-08-02", 115)
    assert out == [["2026-08-01", 100], ["2026-08-02", 115]]  # same-day point replaced
    out = ucd.merge_agent_series(prev, "2026-08-03", 120, cap=2)
    assert out == [["2026-08-02", 110], ["2026-08-03", 120]]  # capped, oldest dropped
    assert ucd.merge_agent_series(None, "2026-08-03", 120) == [["2026-08-03", 120]]
    # malformed rows in a hand-edited file are dropped, not crashed on
    assert ucd.merge_agent_series([["2026-08-01"], "junk", ["2026-08-02", 5]],
                                  "2026-08-03", 6) == [["2026-08-02", 5], ["2026-08-03", 6]]


def test_fetch_agents_none_when_npm_is_down(monkeypatch):
    monkeypatch.setattr(ucd, "jget", lambda url, *a, **k: (_ for _ in ()).throw(OSError("down")))
    assert ucd.fetch_agents({"series": [["2026-08-01", 100]]}) is None


def test_fetch_agents_totals_npm_and_extends_series(monkeypatch):
    def fake_jget(url, *a, **k):
        if url.startswith(ucd.NPM_POINT):
            return {"downloads": 100}
        return {"data": {"last_week": 7}}
    monkeypatch.setattr(ucd, "jget", fake_jget)
    out = ucd.fetch_agents({"series": [["2000-01-01", 1]]})
    assert out["npm_total_wk"] == 100 * len(ucd.NPM_AGENT_PKGS)
    assert all(v == 7 for v in out["pypi"].values())
    assert out["series"][0] == ["2000-01-01", 1]           # prior history kept
    assert out["series"][-1][1] == out["npm_total_wk"]     # today appended


# ---------- token-price deflation (AA, thesis #1) ----------

def aa_m(name, creator, idx, d, usd):
    return {"name": name, "model_creator": {"name": creator},
            "evaluations": {"artificial_analysis_intelligence_index": idx},
            "release_date": d, "pricing": {"price_1m_blended_3_to_1": usd}}


TOKEN_FIXTURE = [
    aa_m("old-frontier", "OpenAI", 61, "2025-01-10", 10.0),
    aa_m("mid-a", "Anthropic", 52, "2025-03-01", 6.0),
    aa_m("cheap-mid", "Mistral", 51, "2025-09-01", 1.5),      # neither US nor CN: counts
    aa_m("new-frontier", "Google", 63, "2026-02-01", 4.0),
    aa_m("free-promo", "DeepSeek", 62, "2026-03-01", 0),       # zero price: excluded
    aa_m("cn-cheap", "DeepSeek", 60, "2026-04-01", 2.5),
]


def test_token_price_bands_cheapest_per_band_and_yoy():
    out = ucd.token_price_bands(TOKEN_FIXTURE, today="2026-04", bands=(60, 50))
    b60, b50 = out["bands"]
    assert b60["min_idx"] == 60 and b60["now"] == {"name": "cn-cheap", "idx": 60.0, "usd": 2.5}
    assert b60["yr_ago_usd"] == 10.0                 # 2025-04: only old-frontier
    assert b60["yoy_pct"] == -75.0 and b60["tokens_per_coupon"] == 4.0
    assert b50["now"]["name"] == "cheap-mid"         # the Mistral model sets the floor
    assert b50["yr_ago_usd"] == 6.0 and b50["yoy_pct"] == -75.0


def test_token_price_bands_series_never_rises_on_a_current_catalogue():
    # a reconstruction from today's catalogue can only add cheaper options over time -
    # which is exactly the survivorship caveat the page states
    for b in ucd.token_price_bands(TOKEN_FIXTURE, today="2026-04")["bands"]:
        prices = [v for _, v in b["series"]]
        assert prices == sorted(prices, reverse=True)
        assert all(v > 0 for v in prices)


def test_token_price_bands_without_a_year_of_history_has_no_yoy():
    out = ucd.token_price_bands([aa_m("x", "OpenAI", 65, "2026-01-01", 3.0)], today="2026-04")
    b = out["bands"][0]
    assert b["yoy_pct"] is None and b["tokens_per_coupon"] is None
    assert [r["min_idx"] for r in out["bands"]] == [60, 50, 40]


def test_token_price_bands_none_when_nothing_is_priced():
    assert ucd.token_price_bands([aa_m("x", "OpenAI", 65, "2026-01-01", 0)]) is None


def test_fetch_token_prices_reads_the_cache_and_never_the_network(monkeypatch):
    seen = {}
    def fake(key=None, **kw):
        seen["key"] = key
        return TOKEN_FIXTURE, "https://aa/endpoint"
    monkeypatch.setattr(ucd.aa_data, "fetch_models", fake)
    out = ucd.fetch_token_prices()
    assert seen["key"] == ""                      # cache only, even if a key is set
    assert out["endpoint"] == "https://aa/endpoint" and out["bands"]
    monkeypatch.setattr(ucd.aa_data, "fetch_models", lambda key=None, **kw: None)
    assert ucd.fetch_token_prices() is None       # -> refresh() carries the previous value


def test_refresh_carries_token_prices_forward_without_the_cache(tmp_path, monkeypatch):
    import json
    out = tmp_path / "capex-data.json"
    out.write_text(json.dumps({"token_prices": {"asof": "2026-09-01", "bands": [1]}}))
    monkeypatch.setattr(ucd, "OUT", out)
    monkeypatch.setattr(ucd, "SNAP", tmp_path / "capex-snapshots.csv")
    for n in ("fetch_tsmc", "fetch_issuance", "fetch_ramp", "fetch_aei",
              "fetch_860m", "fetch_capex_gdp", "fetch_token_prices"):
        monkeypatch.setattr(ucd, n, lambda: None)
    monkeypatch.setattr(ucd, "fetch_agents", lambda prev=None: None)
    ucd.refresh()
    assert json.loads(out.read_text())["token_prices"]["asof"] == "2026-09-01"


def test_fred_capex_uses_table_when_csv_forbidden(monkeypatch: pytest.MonkeyPatch) -> None:
    def read(url: str, **kwargs: object) -> str:
        if "/data/" not in url:
            raise PermissionError("Forbidden")
        return """<th>Series ID</th><td>GDP</td>
        <th>Date Range</th><td>2026-04-01 to 2026-07-01</td>
        <table id="data-table-observations">
        <tr><th>2026-04-01</th><td>32563.030</td></tr>
        <tr><th>2026-07-01</th><td>33056.203</td></tr></table>"""

    monkeypatch.setattr(ucd, "get", read)
    assert ucd.fred_last("GDP") == {"d": "2026-07-01", "v": 33056.203}
