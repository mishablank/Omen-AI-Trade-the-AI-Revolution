"""Read dated observations from FRED's public tables and CSV exports."""

import csv
import datetime as dt
import math
import re
from collections.abc import Callable, Iterable
from http.client import HTTPException

BASE = "https://fred.stlouisfed.org"
HEADERS = {"User-Agent": "OMEN/1.0 (+https://aititsup.com/)"}


def observations(rows: Iterable, keep: int, end: str = "") -> list[dict]:
    records = []
    previous = ""
    today = dt.datetime.now(dt.UTC).date().isoformat()
    for day, raw in rows:
        day = dt.date.fromisoformat(day.strip()).isoformat()
        if day <= previous or day > today:
            raise ValueError("invalid observation order or future date")
        previous = day
        if raw.strip() in ("", "."):
            continue
        value = float(raw)
        if not math.isfinite(value):
            raise ValueError("nonfinite observation")
        records.append({"d": day, "c": value})
    if end and previous != end:
        raise ValueError("incomplete observation table")
    return records[-keep:]


def parse_csv(text: str, keep: int = 140, series_id: str = "") -> list[dict]:
    rows = csv.reader(text.lstrip("\ufeff").splitlines())
    header = next(rows, [])
    if len(header) != 2 or (series_id and header[1] != series_id):
        raise ValueError("unexpected CSV header")
    return observations(rows, keep)


def parse_table(text: str, series_id: str) -> list[dict]:
    meta = dict(
        re.findall(
            r"<th\b[^>]*>(Series ID|Date Range)</th>\s*<td[^>]*>([^<]+)</td>", text
        )
    )
    if meta.get("Series ID") != series_id or "Date Range" not in meta:
        raise ValueError("unexpected table metadata")
    end = dt.date.fromisoformat(
        meta["Date Range"].strip().rpartition(" ")[2]
    ).isoformat()
    table = re.search(
        r'<table\b[^>]*id="data-table-observations"[^>]*>(.*?)</table>', text, re.S
    )
    if not table:
        raise ValueError("missing observations table")
    rows = re.findall(
        r"<th\b[^>]*>(\d{4}-\d\d-\d\d)</th>\s*<td[^>]*>([^<]*)</td>", table[1]
    )
    # Long series include the rest of the observations outside the first 1,000 rows.
    extra = re.search(r'<div id="extra-rows">(.*?)</div>', text, re.S)
    if extra:
        rows.extend(re.findall(r"#(\d{4}-\d\d-\d\d)\|([^#\r\n]*)", extra[1]))
    return observations(rows, 140, end)


def fetch(series_id: str, get: Callable, previous: str = "") -> list[dict]:
    errors = []
    for kind, path in (("table", "/data/"), ("csv", "/graph/fredgraph.csv?id=")):
        try:
            text = get(BASE + path + series_id, timeout=8, headers=HEADERS)
            rows = (
                parse_table(text, series_id)
                if kind == "table"
                else parse_csv(text, series_id=series_id)
            )
            if not rows or rows[-1]["d"] < previous:
                raise ValueError("empty or older than previous observation")
            print(f"FRED {series_id} via {kind}, last observation {rows[-1]['d']}")
            return rows
        except (OSError, HTTPException, ValueError, csv.Error) as exc:
            errors.append(f"{kind} {exc}")
    raise ValueError(f"FRED {series_id} unavailable ({', '.join(errors)})")
