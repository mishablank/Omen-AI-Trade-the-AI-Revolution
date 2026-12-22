"""Research-only feeds, collected once and shared across detail views."""

import datetime as dt
import json
import re
from collections.abc import Callable
from urllib.parse import quote

import reading

GAMMA = "https://gamma-api.polymarket.com"
QUESTIONS = [
    "What will NVIDIA (NVDA) hit",
    "GPU rental prices (H100) end of",
    "GPU rental prices (B200) end of",
    "Largest Company end of",
    "Will OpenAI's valuation hit __ by December 31",
    "Will Anthropic's valuation hit __ by June 30",
    "US GDP growth in Q",
    "Chinese company best AI model",
]
BUBBLE_QUERIES = ("AI bubble burst", "AI industry downturn")
SEARCH = [
    *BUBBLE_QUERIES,
    "Chinese company top AI model",
    "China GDP growth",
    "AI credit event",
    "OpenAI IPO",
    "AGI",
    "OpenAI acquired",
    "data center moratorium",
    "AI safety",
    "Anthropic acquisition",
    "AI model ban",
]
MATCH = {
    "AI bubble burst": r"\b(?:ai|artificial intelligence)\b.*\bbubble\b|\bbubble\b.*\bai\b",
    "AI industry downturn": r"\b(?:ai|artificial intelligence)\b.*\b(?:downturn|bubble|bust|crash)\b",
    "Chinese company top AI model": r"\bChinese company\b.*\btop[ -]?(?:3|three)\b.*\bAI models?\b",
    "China GDP growth": r"\bChina.*\b2027\b.*\bGDP\b|\bChina.*\bGDP\b.*\b2027\b",
    "AI credit event": r"(?=.*\b(?:default|bankruptcy|credit event)\b)(?=.*\b(?:ai|coreweave|oracle|openai|anthropic|nebius)\b)",
    "OpenAI IPO": r"(?=.*\bopenai\b)(?=.*\b(?:ipo|public)\b)",
    "AGI": r"\bagi\b|artificial general intelligence",
    "OpenAI acquired": r"(?=.*\bopenai\b)(?=.*\b(?:acquired|acquisition)\b)",
    "Anthropic acquisition": r"(?=.*\banthropic\b)(?=.*\b(?:acquired|acquisition)\b)",
    "data center moratorium": r"(?=.*\bdata ?cent(?:er|re)s?\b)(?=.*\b(?:moratorium|ban|pause)\b)",
    "AI safety": r"(?=.*\bai\b)(?=.*\b(?:safety|regulation)\b)",
    "AI model ban": r"(?=.*\b(?:ai|model)\b)(?=.*\b(?:ban|access|restrict)\b)",
}
IDS = ["1243588", "2745579"]


def selected(obj: dict, fields: str) -> dict:
    return {k: obj[k] for k in fields.split() if k in obj}


def slim(row: dict, today: str) -> dict | None:
    if row.get("acceptingOrders") is False:
        return None
    if reading.qualify(row, today) in ("closed", "stale", "expired", "invalid"):
        return None
    try:
        p = float(json.loads(row["outcomePrices"])[0])
        if not 0 <= p <= 1:
            return None
    except (ValueError, TypeError, IndexError, KeyError):
        return None
    return selected(
        row,
        "id groupItemTitle question slug outcomePrices endDate bestBid bestAsk volumeNum liquidityNum oneDayPriceChange updatedAt",
    )


def candidates(events: dict, day: str, active: set) -> list:
    groups = {}
    for query in SEARCH:
        for event in events.get(query, []):
            for row in event.get("markets", []):
                if str(row["id"]) in active or reading.qualify(row, day):
                    continue
                if (
                    row.get("acceptingOrders") is False
                    or not row.get("endDate")
                    or not row.get("liquidityNum")
                    or not row.get("description")
                ):
                    continue
                if row.get("bestAsk") is None or row.get("bestBid") is None:
                    continue
                spread = round(float(row["bestAsk"]) - float(row["bestBid"]), 4)
                if (
                    spread > 0.05
                    or not 0 < float(row["bestBid"]) <= float(row["bestAsk"]) < 1
                ):
                    continue
                title = row.get("question", "")
                if not re.search(MATCH[query], title, re.IGNORECASE):
                    continue
                key = (
                    re.sub(r"\W+", " ", title.lower()).strip(),
                    " ".join(row["description"].split()),
                    row["endDate"][:10],
                )
                if key in groups and groups[key]["liquidity"] >= float(
                    row["liquidityNum"]
                ):
                    continue
                groups[key] = {
                    "label": query,
                    "title": title,
                    "slug": event["slug"],
                    "id": str(row["id"]),
                    "rule": key[1],
                    "end": key[2],
                    "spread": spread,
                    "liquidity": float(row["liquidityNum"]),
                }
    return sorted(
        groups.values(),
        key=lambda x: (x["label"] not in BUBBLE_QUERIES, -x["liquidity"]),
    )


def collect(market, prev: dict, china: dict, stamp: str) -> dict:
    day = stamp[:10]

    def fetch(url: str, transform: Callable) -> object:
        return transform(json.loads(market.get(url, timeout=15, retries=1)))

    tasks = {}

    def search(query: str) -> list:
        data = json.loads(
            market.get(
                GAMMA
                + "/public-search?events_status=active&limit_per_type="
                + ("50" if query in BUBBLE_QUERIES else "10")
                + "&q="
                + quote(query),
                timeout=12,
                retries=1,
            )
        )
        events = []
        for event in data["events"]:
            ev = selected(event, "title slug endDate id")
            if not ev.get("slug"):
                continue
            ev["markets"] = []
            for row in event.get("markets", []):
                m = slim(row, day)
                if m:
                    if query in SEARCH:
                        m["description"] = row.get("description")
                    ev["markets"].append(m)
            if ev["markets"]:
                events.append(ev)
        return events

    tasks.update({q: (search, q) for q in QUESTIONS})
    report = prev.get("report", {})
    if report.get("at", "")[:10] != day or report.get("queries") != SEARCH:
        tasks.update({q: (search, q) for q in SEARCH})

    def seed(rows: list) -> list:
        return [
            dict(
                m,
                events=[{"slug": row["events"][0]["slug"]}]
                if row.get("events")
                else [],
            )
            for row in rows
            if (m := slim(row, day))
        ]

    tasks["seed"] = (
        fetch,
        GAMMA + "/markets?" + "&".join("id=" + i for i in IDS),
        seed,
    )
    base = "https://openrouter.ai/api/"
    tasks["week"] = (
        fetch,
        base + "frontend/v1/rankings/models?view=week",
        lambda d: {
            "data": [
                selected(
                    m,
                    "model_permaslug variant_permaslug total_prompt_tokens total_completion_tokens",
                )
                for m in d["data"]
            ]
        },
    )
    tasks["prices"] = (
        fetch,
        base + "v1/models",
        lambda d: {"data": [selected(m, "id pricing created") for m in d["data"]]},
    )
    tasks["share"] = (
        fetch,
        base + "frontend/v1/rankings/market-share",
        lambda d: {"data": d["data"][-110:]},
    )
    for repo in (china.get("github") or {}).get("repos", []):
        if re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
            tasks[repo] = (
                fetch,
                "https://api.github.com/repos/" + repo,
                lambda d: selected(d, "stargazers_count forks_count"),
            )
    results = dict(market.parallel(tasks))
    if SEARCH[0] in results:
        available = {q: v for q, v in results.items() if q in SEARCH and v is not None}
        if available:
            report = {
                "at": stamp,
                "queries": SEARCH,
                "missing": [q for q in SEARCH if q not in available],
                "items": candidates(
                    available, day, {m["id"] for m in market.constituents_at(day)}
                ),
            }
    out = {"at": stamp, "report": report, "success": {}}
    for k, v in results.items():
        if k in SEARCH:
            continue
        if v is not None:
            out[k] = v
            out["success"][k] = stamp
        elif k in prev and k in prev.get("success", {}):
            last = prev["success"][k]
            if (
                dt.date.fromisoformat(day) - dt.date.fromisoformat(last[:10])
            ).days <= 1:
                out[k] = prev[k]
                out["success"][k] = last
    return out
