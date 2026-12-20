"""Published OMEN readings and their historical record."""

import datetime as dt
import json
import math
from collections import defaultdict
from pathlib import Path
from statistics import fmean

VERSION = "2026-12.1"
SIDES = ("bull", "bear")


def verdict(share: float | None, regime: str) -> str:
    if share is None:
        return "insufficient"
    if share <= 0.45:
        return "riskoff"
    if regime == "stressed":
        return "caution"
    if share < 0.55:
        return "mixed"
    return "riskon" if regime == "calm" else "constructive"


def pair(
    rows: list[dict], prices: dict, floor: int, group: str | None = None
) -> float | None:
    means = []
    for side in SIDES:
        groups = defaultdict(list)
        for m in rows:
            if m["side"] == side:
                groups[m.get(group, m["id"])].append(prices[m["id"]])
        if sum(map(len, groups.values())) < floor:
            return None
        means.append(fmean(map(fmean, groups.values())))
    return round(means[0] / sum(means), 12) if sum(means) else None


def evaluate(members: list[dict], prices: dict, gauge: dict, floor: int) -> dict:
    live = [
        m for m in members if m["side"] in SIDES and prices.get(m["id"]) is not None
    ]
    share = pair(live, prices, floor)
    levels = {s: ([prices[m["id"]] for m in live if m["side"] == s]) for s in SIDES}
    regime = gauge["regime"]
    call = verdict(share, regime)
    flips = []
    if share is not None:
        for m in live:
            rest = pair([x for x in live if x != m], prices, floor)
            if rest is not None and verdict(rest, regime) != call:
                flips.append(
                    {
                        "id": m["id"],
                        "question": m["label"],
                        "share": rest,
                        "verdict": verdict(rest, regime),
                    }
                )
        flips.sort(key=lambda x: abs(x["share"] - share), reverse=True)
    themes = defaultdict(list)
    for m in live:
        themes[m["theme"]].append(prices[m["id"]])
    return {
        "version": VERSION,
        "pair": {k: round(fmean(v), 8) if v else None for k, v in levels.items()},
        "share": share,
        "verdict": call,
        "gauge": gauge,
        "counts": {s: sum(m["side"] == s for m in live) for s in SIDES},
        "floor": floor,
        "flips": flips,
        "missing": [k for k, v in gauge["fam"].items() if v is None],
        "themes": {k: round(fmean(v), 6) for k, v in themes.items()},
        "alternatives": {
            key: pair(live, prices, floor, key) for key in ("theme", "group")
        },
    }


def write(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    )
    tmp.replace(path)


def iso() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def quote(row: dict, yes: float) -> dict:
    return {
        "yes": yes,
        "source": "https://polymarket.com/event/"
        + ((row.get("events") or [{}])[0].get("slug") or ""),
        "id": str(row["id"]),
        "end": row.get("endDate"),
        "asof": row.get("updatedAt"),
        "bid": row.get("bestBid"),
        "ask": row.get("bestAsk"),
        "liquidity": row.get("liquidityNum"),
        "volume": row.get("volumeNum"),
        "vol24": row.get("volume24hr"),
        "vol1wk": row.get("volume1wk"),
        "d1": row.get("oneDayPriceChange"),
        "d7": row.get("oneWeekPriceChange"),
        "slug": (row.get("events") or [{}])[0].get("slug"),
    }


def qualify(row: dict, today: str) -> str | None:
    if row.get("closed") or row.get("active") is False:
        return "closed"
    if row.get("endDate") and not isinstance(row["endDate"], str):
        return "invalid"
    if row.get("endDate") and row["endDate"][:10] <= today:
        return "expired"
    try:
        if (
            row.get("updatedAt")
            and (
                dt.date.fromisoformat(today)
                - dt.date.fromisoformat(row["updatedAt"][:10])
            ).days
            > 1
        ):
            return "stale"
        if (
            row.get("liquidityNum") is not None
            and not float(row["liquidityNum"]) >= 1000
        ):
            return "thin"
        if row.get("bestAsk") is not None and row.get("bestBid") is not None:
            spread = float(row["bestAsk"]) - float(row["bestBid"])
            if not 0 <= spread <= 0.15:
                return "spread"
    except (TypeError, ValueError):
        return "invalid"
    return None


def source(
    part: str, sym: str, value: dict | list | None, stamp: str, prev: dict, ok: bool
) -> dict:
    old = prev.get("quality", {}).get(f"{part}.{sym}", {})
    period = None
    if value:
        if part == "fred":
            period = value.get("last_date")
        elif part == "skew":
            period = value.get("date")
        else:
            period = (value["series"] if part == "vol" else value)[-1]["d"]
    last = stamp if ok else old.get("success", prev.get("updated"))
    now = dt.datetime.fromisoformat(stamp)
    weekend = now.weekday() >= 5
    # Session-based sources may retain Friday's close through a long weekend.
    limit = 7 if part == "fred" else 4
    if not period or not last:
        state = "missing"
    elif (now.date() - dt.date.fromisoformat(period)).days > limit or (
        now - dt.datetime.fromisoformat(last)
    ) > dt.timedelta(hours=96 if weekend or part == "fred" else 24):
        state = "expired"
    elif not ok:
        state = "carried"
    else:
        state = "closed" if weekend and part != "fred" else "current"
    origin = {
        "fred": "https://fred.stlouisfed.org/",
        "skew": "https://www.nasdaq.com/",
    }.get(part, "https://finance.yahoo.com/")
    if part == "fred":
        origin += "series/" + {"HY_OAS": "BAMLH0A0HYM2", "CCC_OAS": "BAMLH0A3HYC"}.get(
            sym, sym
        )
    elif part == "skew":
        origin += "market-activity/stocks/" + sym.lower() + "/option-chain"
    else:
        origin += "quote/" + sym + "/"
    return {
        "period": period,
        "success": last,
        "attempt": stamp,
        "state": state,
        "source": origin,
        "max_days": limit,
    }


def legacy_days(csv_text: str, before: str) -> dict:
    import csv

    days = {}
    for row in csv.DictReader(csv_text.splitlines()):
        day = row["date"]
        if day >= before or not row["gauge"]:
            continue
        b, x = (float(row[k]) if row[k] else None for k in SIDES)
        share = b / (b + x) if b is not None and x is not None and b + x else None
        if any(int(row[s + "_n"] or 0) < 3 for s in SIDES):
            share = None
        score = float(row["gauge"])
        crash = float(row.get("crash") or 0)
        regime = (
            "stressed"
            if score >= 55 or crash >= 40
            else "elevated"
            if score >= 35 or crash >= 25
            else "calm"
        )
        bc, xc = (float(row.get(k + "_chain") or 0) for k in SIDES)
        days[day] = {
            "share": round(share, 5) if share is not None else None,
            "score": score,
            "regime": regime,
            "verdict": verdict(share, regime),
            "reconstructed": True,
            "chain": round(bc / (bc + xc), 5) if bc + xc else None,
        }
    return days


def components(data: dict) -> dict:
    inputs = {
        "credit": ["credit.HYG", "credit.LQD", "fred.HY_OAS", "fred.CCC_OAS"],
        "vol": ["vol.VIX", "vol.VIX3M", "vol.VXN", "vol.SKEW", "vol.VVIX"],
        "opt": ["skew.NVDA", "skew.SOXX"],
        "equity": ["equity.NVDA", "equity.SOXX"],
    }
    quality = data.get("quality", {})
    active = {
        k
        for k, entry in quality.items()
        if entry["state"] in ("current", "carried", "closed")
    }
    return {
        family: [s for s in fields if s in active] for family, fields in inputs.items()
    }


def archive(data: dict, previous: dict, csv_text: str) -> dict:
    r = data["reading"]
    at = r["at"]
    day = at[:10]
    if previous.get("at", "") >= at:
        raise ValueError("Refusing older or duplicate publication")
    days = dict(previous["days"]) if previous else legacy_days(csv_text, day)
    levels = data["poly"].get("chain") or {}
    b, x = (levels.get(k) for k in SIDES)
    g = r["gauge"]
    days[day] = {
        "at": at,
        "verdict": r["verdict"],
        "version": r["version"],
        "share": r["share"],
        "score": g["score"],
        "fam": g["fam"],
        "regime": g["regime"],
        "prices": data["poly"].get("all", data["poly"]["price"]),
        "chain": round(b / (b + x), 6)
        if b is not None and x is not None and b + x
        else None,
    }
    closes = dict(previous.get("closes", {}))
    for row in data.get("equity", {}).get("SPY", []):
        if row["d"] < day and row["c"] > 0:
            closes.setdefault(row["d"], row["c"])
    days[day]["components"] = components(data)
    days[day]["topics"] = topic_values(data)
    if r.get("bootstrap"):
        days[day]["reconstructed"] = True
    if g["regime"] == "stressed" and not r.get("bootstrap"):
        days[day]["warning"] = previous.get("days", {}).get(day, {}).get("warning", at)
    elif previous.get("days", {}).get(day, {}).get("warning"):
        days[day]["warning"] = previous["days"][day]["warning"]
    reconstructed = {
        row["at"]
        for row in previous.get("days", {}).values()
        if row.get("reconstructed") and row.get("at")
    }
    ticks = previous.get("cadence", {}).get("ticks", [])
    live_ticks = [t for t in ticks if t not in reconstructed]
    return {
        "at": at,
        "days": days,
        "closes": closes,
        "cadence": cadence(live_ticks, at, published=not r.get("bootstrap")),
        "record": scorecard({k: v for k, v in days.items() if k < day}, closes),
    }


def edition_id(at: str) -> str:
    return at.replace("-", "").replace(":", "")


def summary(data: dict, history: dict) -> dict:
    r = data["reading"]
    g = r["gauge"]
    today = dt.date.fromisoformat(r["at"][:10])
    series = []
    for n in range(29, -1, -1):
        day = (today - dt.timedelta(days=n)).isoformat()
        row = history["days"].get(day, {})
        series.append(
            [
                day,
                row.get("score"),
                row.get("verdict"),
                row.get("share"),
                bool(row.get("reconstructed")),
            ]
        )
    prev = history["days"].get(series[-2][0], {})
    common = [
        k
        for k, v in g["fam"].items()
        if v is not None and prev.get("fam", {}).get(k) is not None
    ]
    keys = components(data)
    common = [
        k
        for k in common
        if prev.get("components", {}).get(k) == keys.get(k)
        and prev.get("version") == r["version"]
        and not prev.get("reconstructed")
    ]
    change = (
        round(fmean(g["fam"][k] - prev["fam"][k] for k in common), 1)
        if common
        else None
    )
    active = {k: v for k, v in g["fam"].items() if v is not None}
    quality = data.get("quality", {})
    quality = {**quality, **data.get("research_quality", {})}
    signals = {
        key: quality[key]["state"]
        for key in quality
        if quality[key]["state"] not in ("current", "closed")
    }
    top = sorted(active, key=active.get, reverse=True)[:2]
    return {
        **r,
        "id": edition_id(r["at"]),
        "flips": r["flips"][:1],
        "flipCount": len(r["flips"]),
        "series": series,
        "week": [row[3] for row in series[-7:]],
        "previous": prev.get("score"),
        "delta": change,
        "common": len(common),
        "top": top,
        "issues": signals,
        "closed": any(s["state"] == "closed" for s in quality.values()),
        "cadence": {
            k: v for k, v in history.get("cadence", {}).items() if k != "ticks"
        },
        "oldest": min(
            (
                s["period"]
                for s in data.get("quality", {}).values()
                if s["state"] in ("current", "closed", "carried") and s.get("period")
            ),
            default=None,
        ),
        "topics": topic_values(data),
        "funding": funding(data.get("fundamentals") or {}),
        "adoption": data.get("adoption"),
        "chip": chip_move(data),
        "chain": history["days"][today.isoformat()]["chain"],
    }


def chip_move(data: dict) -> dict:
    rows = data.get("equity", {}).get("SOXX") or []
    if len(rows) < 6 or not rows[-6]["c"]:
        return {}
    return {
        "change": round(100 * (rows[-1]["c"] / rows[-6]["c"] - 1), 1),
        "day": rows[-1]["d"],
    }


def topic_values(data: dict) -> dict:
    result = {}
    for name in ("NVDA", "SOXX"):
        rows = data.get("equity", {}).get(name) or []
        if rows:
            result[name] = [rows[-1]["c"], rows[-1]["d"]]
    gpu = data.get("gpu") or {}
    if gpu.get("median_dph") is not None:
        result["GPU"] = [gpu["median_dph"], gpu["date"]]
    for name, mid in (("OpenAI", "3957123"), ("Anthropic", "7177977")):
        if mid in data["poly"]["price"]:
            result[name] = [
                round(100 * data["poly"]["price"][mid], 2),
                data["updated"][:10],
            ]
    f = funding(data.get("fundamentals") or {})
    if f.get("ratio") is not None:
        result["Spending"] = [f["ratio"], f["period"]]
    if data.get("china"):
        result["China"] = data["china"]
    if data.get("adoption"):
        result["Adoption"] = data["adoption"]
    return result


def funding(f: dict) -> dict:
    periods = f.get("quarters", [])
    if not periods:
        return {}
    q = periods[-1]
    prior = str(int(q[:4]) - 1) + q[4:]
    members = f.get("members", {})

    def entry(period: str) -> tuple:
        i = periods.index(period)
        names = members.get(
            period, f["names"] if len(f["names"]) == f["n_firms"][i] else []
        )
        cost, cash = f["capex_b"][i], f["ocf_b"][i]
        return (
            names,
            cost,
            cash,
            round(cost / cash, 2) if cash and cash > 0 and cost is not None else None,
        )

    names, cost, cash, ratio = entry(q)
    prior_ratio = None
    if prior in periods and names:
        old, _, _, val = entry(prior)
        if set(old) == set(names):
            prior_ratio = val
    return {
        "period": q,
        "firms": names,
        "cost": cost,
        "cash": cash,
        "ratio": ratio,
        "prior": prior_ratio,
        "missing": f.get("missing", {}).get(q, []),
    }


def scorecard(days: dict, closes: dict) -> dict:
    """One observation per warning episode. Use only completed US trading sessions."""
    from bisect import bisect_right
    from zoneinfo import ZoneInfo

    sessions = sorted(closes)

    def loss(start: int) -> float | None:
        if start < 0 or start + 20 >= len(sessions):
            return None
        rows = sessions[start : start + 21]
        if any(
            (dt.date.fromisoformat(b) - dt.date.fromisoformat(a)).days > 4
            for a, b in zip(rows, rows[1:])
        ):
            return None
        return round(100 * (min(closes[t] for t in rows) / closes[rows[0]] - 1), 3)

    result = {}
    for label in ("research", "recorded"):
        episodes = []
        baseline = {}
        last = None
        for day in sorted(days):
            row = days[day]
            if row.get("warning"):
                row = {**row, "at": row["warning"], "regime": "stressed"}
            if bool(row.get("reconstructed")) != (label == "research"):
                continue
            i = bisect_right(sessions, day) - 1
            if row.get("at") and i >= 0 and sessions[i] == day:
                local = dt.datetime.fromisoformat(row["at"]).astimezone(
                    ZoneInfo("America/New_York")
                )
                if local.date().isoformat() != day or local.hour < 16:
                    i -= 1
            value = loss(i)
            if value is not None:
                baseline[i] = value
            if row["regime"] != "stressed":
                last = None
                continue
            today = dt.date.fromisoformat(day)
            if not last or (today - last).days > 1:
                episodes.append(
                    {"start": day, "at": row.get("at"), "drawdown": value, "index": i}
                )
            episodes[-1]["end"] = day
            last = today
        hits = sum(e["drawdown"] is not None and e["drawdown"] <= -5 for e in episodes)
        n = sum(e["drawdown"] is not None for e in episodes)
        bad = [i for i, d in baseline.items() if d <= -5]
        starts = [i for i in bad if i - 1 not in bad]
        missed = sum(
            not any(
                e["index"] <= i <= e["index"] + 19
                and e["drawdown"] is not None
                and e["drawdown"] <= -5
                for e in episodes
            )
            for i in starts
        )
        interval = None
        if n:
            rate = hits / n
            half = 1.96 * math.sqrt(rate * (1 - rate) / n + 1.96**2 / (4 * n * n))
            interval = [
                round(
                    100 * (rate + 1.96**2 / (2 * n) + side * half) / (1 + 1.96**2 / n),
                    1,
                )
                for side in (-1, 1)
            ]
        result[label] = {
            "episodes": episodes,
            "warnings": len(episodes),
            "hits": hits,
            "false": n - hits,
            "pending": len(episodes) - n,
            "baseline_n": len(baseline),
            "baseline_hits": len(bad),
            "interval": interval,
            "missed": missed,
            "events": len(starts),
        }
    return result


def cadence(ticks: list[str], stamp: str, *, published: bool = True) -> dict:
    import statistics

    now = dt.datetime.fromisoformat(stamp)
    times = [
        t
        for t in ticks
        if now - dt.timedelta(days=28) <= dt.datetime.fromisoformat(t) < now
    ]
    if published:
        times.append(stamp)
    gaps = sorted(
        (dt.datetime.fromisoformat(b) - dt.datetime.fromisoformat(a)).total_seconds()
        / 60
        for a, b in zip(times, times[1:])
    )
    return {
        "ticks": times,
        "count": len(times),
        "median": round(statistics.median(gaps), 1) if gaps else None,
        "p95": round(gaps[math.ceil(0.95 * len(gaps)) - 1], 1) if gaps else None,
    }


def research_quality(data: dict, prev: dict, stamp: str) -> None:
    providers = {
        "cot": (
            12,
            "https://www.cftc.gov/MarketReports/CommitmentsofTraders/index.htm",
        ),
        "gpu": (3, "https://vast.ai/"),
        "short_interest": (
            30,
            "https://www.finra.org/finra-data/browse-catalog/equity-short-interest",
        ),
        "fundamentals": (160, "https://www.sec.gov/edgar/search/"),
        "insiders": (5, "https://www.sec.gov/edgar/search/"),
        "adoption": (100, "https://ramp.com/data/ai-index"),
        "china": (16, "https://openrouter.ai/rankings"),
    }
    today = dt.date.fromisoformat(stamp[:10])
    quality = data.setdefault("research_quality", {})
    for name, (limit, origin) in providers.items():
        row = data.get(name)
        if not row:
            continue
        if name == "cot":
            period = min((r["date"] for r in row["contracts"]), default=None)
        elif name in ("adoption", "china"):
            period = row[1]
        elif name == "fundamentals":
            period = row["quarters"][-1]
        elif name == "insiders":
            prior = (
                prev.get("research_quality", {}).get(name, {})
                if row is prev.get(name)
                else {}
            )
            period = (
                (
                    prior.get("period")
                    or prev.get("research_at")
                    or prev.get("updated")
                    or stamp
                )[:10]
                if row is prev.get(name)
                else stamp[:10]
            )
        else:
            period = row.get("date") or row.get("asof")
        if not period:
            continue
        try:
            if "Q" in period:
                year, q = map(int, period.split("Q"))
                end = dt.date(year + (q == 4), 3 * q % 12 + 1, 1) - dt.timedelta(days=1)
            elif "/" in period:
                month, day, year = map(int, period.split("/"))
                end = dt.date(year, month, day)
                period = end.isoformat()
            else:
                end = dt.date.fromisoformat(
                    period + "-01" if len(period) == 7 else period[:10]
                )
        except (ValueError, TypeError):
            quality[name] = {
                "period": None,
                "state": "invalid",
                "attempt": stamp,
                "source": origin,
            }
            data.pop(name, None)
            continue
        existing = quality.get(name, {})
        carried = row is prev.get(name) and not existing
        last = existing.get("success") or (
            (prev.get("research_quality") or {})
            .get(name, {})
            .get("success", prev.get("updated"))
            if carried
            else data.get("research_at", stamp)
        )
        state = "carried" if carried else existing.get("state", "current")
        if (today - end).days > limit:
            state = "expired"
            data.pop(name, None)
        quality[name] = {
            "period": period,
            "state": state,
            "success": last,
            "attempt": existing.get("attempt", stamp),
            "max_days": limit,
            "source": origin,
        }
