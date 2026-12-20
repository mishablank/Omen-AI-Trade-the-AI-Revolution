#!/usr/bin/env python3
"""Fetch the non-Polymarket data feeds for the AI Crash dashboard into market-data.json.

Sources (all free / unauthenticated unless noted):
  - Equity closes (Yahoo chart): NVDA, SOXX, AI-capex basket, SPY benchmark
  - Volatility complex (Yahoo chart): ^VXN, ^VIX, ^VIX3M, ^SKEW, ^VVIX
  - Options skew + IV term structure (Nasdaq OPRA-composite chains): NVDA, SOXX
  - LEAPS-implied 1y tail probabilities (same chains, Breeden-Litzenberger): NVDA, SOXX
  - Credit proxies (Yahoo chart): HYG, LQD, JNK
  - Credit spreads (FRED, keyless CSV): HY OAS, CCC OAS, NFCI
  - Hyperscaler capex fundamentals (SEC XBRL companyconcept): MSFT, GOOGL, AMZN, META, ORCL
  - Contracted backlog / RPO (same API, instant facts): MSFT, GOOGL, ORCL, CRWV
  - Cross-venue (Kalshi public API + Manifold public API + Metaculus, token optional)
  - Insider activity (SEC EDGAR Form 4): NVDA, AVGO, ORCL, CRWV
  - Realized GPU spot rent (vast.ai public bundles API): H100 SXM $/GPU-hr
  - NVDA trailing-P/E percentile (SEC XBRL diluted EPS x Yahoo monthly closes):
    the "decade-low multiple" claim as an auditable 10-year percentile
  - Kalshi GPU compute markets (H100/H200/B200/A100, monthly-average ladders): second venue on the same
    rents, settled on the Ornn index — the cross-venue basis check for vast.ai

Optional env: METACULUS_TOKEN enables the Metaculus forecaster-crowd panel
(create a free account at metaculus.com, token from the profile page).

Also:
  --snapshot   append a chain-linkable snapshot (2 Polymarket indexes + gauge) to snapshots.csv
  --alert      compute the crash-pressure gauge server-side and push a Telegram/ntfy
               notification when the regime escalates (state kept in alert-state.json)
  --watch N    refresh every N seconds

Env for --alert (all optional): TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID, and/or NTFY_TOPIC.

No third-party dependencies. Run it from the folder that serves the dashboard.
"""
import urllib.request, urllib.error, urllib.parse, json, datetime, re, sys, os, time, math, gzip
import xml.etree.ElementTree as ET

from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Lock, BoundedSemaphore
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import reading
OUT = os.path.join(HERE, "market-data.json")
SNAP = os.path.join(HERE, "snapshots.csv")
BUNDLE = os.path.join(HERE, "market-data.js")
ALERT_STATE = os.path.join(HERE, "alert-state.json")
UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"}
SEC_UA = {"User-Agent": "Mikhail Blank blank.mikhail@gmail.com"}

CORE = ["NVDA", "SOXX", "CRWV", "ORCL"]
# breadth basket: hyperscalers, semis, networking, power, neoclouds
BASKET = ["NVDA", "MSFT", "GOOGL", "AMZN", "META", "AVGO", "MU", "ANET",
          "VST", "CEG", "NBIS", "IREN", "CRWV", "ORCL", "SMCI"]
BENCH = ["SPY"]
EQUITY = sorted(set(CORE + BASKET + BENCH))
VOL = {"^VXN": "VXN", "^VIX": "VIX", "^VIX3M": "VIX3M", "^SKEW": "SKEW", "^VVIX": "VVIX"}
# HYG/LQD/JNK are the leveraged-credit proxies; BIZD (VanEck BDC ETF) is the
# private-credit / direct-lending channel Kedrosky flags — where pensions and
# insurers hold AI-data-center / neocloud debt that never touches the HY index.
CREDIT = ["HYG", "LQD", "JNK", "BIZD"]
# most debt-dependent AI-infra names (neoclouds + capex-heavy power/DB); their
# equity is the market's read on financing risk before it shows in credit spreads.
LEVERED_AI = ["CRWV", "ORCL", "NBIS", "IREN"]
# power/electricity: XLU proxies data-center power-demand pull (kept OUT of the
# breadth basket so it never moves that signal); ELEC_CPI is residents' bills.
POWER_PROXY = ["XLU"]
FRED = {"BAMLH0A0HYM2": "HY_OAS", "BAMLH0A3HYC": "CCC_OAS", "NFCI": "NFCI",
        "GDP": "GDP", "CUSR0000SEHF01": "ELEC_CPI",
        # claims-watch tape (singularity claims panel): core goods CPI (deflation claim),
        # unemployment + prime-age LFPR (displacement claim), realized real GDP growth SAAR
        "CUSR0000SACL1E": "CORE_GOODS_CPI", "UNRATE": "UNRATE",
        "LNS11300060": "LFPR_PRIME", "A191RL1Q225SBEA": "GDP_GROWTH"}
SKEW_SYMS = ["NVDA", "SOXX"]
# LEAPS tail: drawdown levels per symbol; the last one is the bubble-market trigger level
TAIL_LEVELS = {"NVDA": [-30, -50], "SOXX": [-25, -40]}
TAIL_RATE = 0.04          # risk-free rate for discounting / implied-vol inversion
TAIL_MIN_DTE = 250        # only expiries at least this far out qualify as "1y"
TAIL_MIN_SPREAD = 5.0     # absolute floor for the put-spread half-width; see digital_put
TAIL_SPREAD_FRAC = 0.04   # ...and the same as a fraction of spot, whichever is larger
# Expiry windows (days from today) requested per symbol: one near-dated for the 25d skew
# and the IV term ratio, one ~1y out for the LEAPS tail. Two small calls beat pulling
# every expiry, and Nasdaq's endpoint takes a date range directly.
SKEW_WINDOW = (20, 130)
TAIL_WINDOW = (TAIL_MIN_DTE, 430)
INSIDER_TICKERS = ["NVDA", "AVGO", "ORCL", "CRWV"]
# hyperscaler / AI-capex fundamentals via SEC XBRL (calendar-quarter aggregation)
FUND_CIKS = {"MSFT": "0000789019", "GOOGL": "0001652044", "AMZN": "0001018724",
             "META": "0001326801", "ORCL": "0001341439"}
FUND_TAGS = {"capex": ["PaymentsToAcquirePropertyPlantAndEquipment",
                       "PaymentsToAcquireProductiveAssets"],       # AMZN's tag since 2017
             "ocf": ["NetCashProvidedByUsedInOperatingActivities",
                     "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"],
             # D&A cash-flow addback; firms use different tags, sec_concept merges them.
             # Depreciation lagging capex = cost recognition trailing the cash spend,
             # the accounting tell of the fast-obsolescing GPU buildout.
             "dep": ["DepreciationDepletionAndAmortization",
                     "DepreciationAmortizationAndAccretionNet",
                     "DepreciationAmortizationAndImpairment",
                     "DepreciationAndAmortization", "Depreciation"]}
# Remaining performance obligation: contracted revenue not yet recognised — the
# backlog the capex is being built against. Only the filers below report it
# non-dimensionally via the XBRL API: AMZN stopped after 2020-06-30 and META has
# never tagged it, so both are absent by design, not by oversight. CRWV is here
# though it is not a capex filer — neocloud backlog concentration is the point.
# Financing-channel proceeds for the same filers plus CoreWeave — theses i and iii of
# the AI CapEx page in audited numbers instead of press tallies. sec_concept() merges
# candidate tags in order and the LAST one wins a contested quarter, so the more
# specific tag goes last (ORCL files both, and its Senior line is the benchmark-bond
# figure; the generic tag on that filer stops at 2011 plus two near-zero stubs).
ISSUANCE_CIKS = {"MSFT": "0000789019", "GOOGL": "0001652044", "AMZN": "0001018724",
                 "META": "0001326801", "ORCL": "0001341439", "CRWV": "0001769628"}
ISSUANCE_TAGS = {"debt": ["ProceedsFromNotesPayable",
                          "ProceedsFromIssuanceOfUnsecuredDebt",
                          "ProceedsFromIssuanceOfLongTermDebt",
                          "ProceedsFromIssuanceOfSeniorLongTermDebt"],
                 "equity": ["ProceedsFromIssuanceOrSaleOfEquity",
                            "ProceedsFromIssuanceOfCommonStock"]}
RPO_TAG = "RevenueRemainingPerformanceObligation"
RPO_CIKS = {"MSFT": "0000789019", "GOOGL": "0001652044",
            "ORCL": "0001341439", "CRWV": "0001769628"}
METACULUS_TERMS = ["AI bubble", "AI winter", "artificial general intelligence"]
KALSHI_SERIES = {
    "KXACQUIREMISTRAL": "AI lab acquisition (Mistral)",
    "KXRECSSNBER": "US recession (macro backdrop)",
    "KXBIGTECHLAYOFF": "Big tech layoffs",
    "KXOAIANTH": "OpenAI vs Anthropic",
    "KXUSOPENAIANTH": "US stake in OpenAI & Anthropic",
}
MANIFOLD_TERMS = ["AI bubble", "NVIDIA crash", "AI winter"]
# Kalshi GPU compute markets: the second venue pricing the same GPU rents Polymarket
# brackets do, settled on the Ornn index rather than vast.ai's ask tape - so the two
# venues disagree partly on basis, not just view.
#
# Kalshi relisted the whole family in Sep-Oct 2026. The series this fetcher was written
# against (*W weekly "price to beat", *MON month-end ladder) stopped listing after
# 2026-09-04 / 2026-08-31, and kalshi_gpu came back empty from then on. What is live now:
#   *MS  monthly - "monthly AVERAGE price above $X in <month>": one event per month, out
#                  roughly ten months. A forward on the month's average, not a month-end
#                  print. Settled events publish the realized Ornn average as
#                  expiration_value, which is the reference print this fetcher reads.
#   *WS  weekly  - the weekly relisting; its settled events publish the Ornn weekly print.
#                  Listed through 2026-10-09 and not since. Read for its settled value only.
#   *MAX yearly  - resolves "above $X BY Dec 31" (running max, upward-biased).
#                  Deliberately NOT fetched: it is not comparable to a forward on a level.
KALSHI_GPU = {
    "H100": {"label": "H100 SXM", "monthly": "KXH100MS", "weekly": "KXH100WS"},
    "H200": {"label": "H200", "monthly": "KXH200MS", "weekly": "KXH200WS"},
    "B200": {"label": "B200", "monthly": "KXB200MS", "weekly": "KXB200WS"},
    "A100": {"label": "A100 SXM4", "monthly": "KXA100MS", "weekly": "KXA100WS"},
}
# how many listed months, front first, are searched for one whose book can price a median.
# Beyond the front few the ladders are mostly bid-0 / ask-1 (checked 2026-10-29).
KALSHI_GPU_HORIZON = 4
# a ladder strike wider than this is a quote, not a price
KALSHI_MAX_SPREAD = 0.15
# CFTC Commitments of Traders (legacy futures-only, weekly: Tuesday positions,
# Friday release). Non-commercial = large speculators; their net (long minus
# short) as a share of open interest is the positioning/crowding read the rest of
# the site lacks — it prices leverage, not just level or vol. VIX net-short is the
# crowded short-vol trade whose forced unwind is the mechanical accelerant that
# turns a vol spike into a crash. Filtered by the stable contract-market code, not
# the display name (which the CFTC has renamed before).
COT_URL = "https://publicreporting.cftc.gov/resource/6dca-aqww.json"
COT_WEEKS = 156          # ~3y window for the positioning percentile / z-score
COT_CONTRACTS = {
    "ndx": {"code": "209742", "label": "E-mini Nasdaq-100", "venue": "CME"},
    "spx": {"code": "13874A", "label": "E-mini S&P 500", "venue": "CME"},
    "vix": {"code": "1170E1", "label": "VIX futures", "venue": "CFE"},
}
# FINRA consolidated short interest (bi-monthly settlement: mid-month and month-end),
# the single-name companion to the index-level COT above. FINRA's own distribution
# (cdn.finra.org) and Nasdaq Trader are both WAF-blocked to a stdlib client, but
# api.nasdaq.com — the host the caps card already uses — redistributes the same
# FINRA-collected figures for Nasdaq-listed names (NYSE-listed ORCL/VST are not
# covered here). Focus is the levered AI-infra / neocloud names, where a rising short
# and a lengthening days-to-cover is the financing-risk bet expressed in cash equity.
SHORT_INTEREST = ["NVDA", "CRWV", "NBIS", "IREN", "SMCI"]
NASDAQ_SI_URL = "https://api.nasdaq.com/api/quote/{sym}/short-interest?assetClass=stocks"
# ---------- constituents (constituents.js, dated vintages) ----------
# The Bull / Bear basket used to be typed here as POLY_IDS and again, by hand, in four
# pages. constituents.js is now the one list: a JSON literal every page loads as a script
# and this file parses with json.loads. Each market carries the day it joined (`from`) and,
# once it is gone, the day it left (`to`); `proposed` rows are written-down successors that
# are not members yet. The module-level POLY_IDS / BEAR_SLEEVES / BUBBLE_ID below are
# today's vintage, so everything downstream (gauge, regime, snapshot, alert) reads exactly
# the basket the pages render.
#
# Bear (OMN-X) is the short side: the union of two sleeves, priced as one flat equal-weight
# basket. The sleeves are series-identical to the indexes Bear replaced – MKT to the old
# AI-Crash, GOV to the old AI-Regulation – which is what lets the crash-pressure gauge and
# the lead-lag study keep reading MKT unchanged.
CONSTITUENTS_FILE = os.path.join(HERE, "constituents.js")


def load_constituents(path=CONSTITUENTS_FILE):
    """The JSON object after `window.OMEN_CONSTITUENTS =`. The file is a script so the
    pages can load it under file://; the comment header is skipped by taking the first
    brace after the assignment and the last brace in the file."""
    txt = open(path, encoding="utf-8").read()
    start = txt.index("{", txt.index("OMEN_CONSTITUENTS"))
    return json.loads(txt[start:txt.rindex("}") + 1])


CONSTITUENTS_DOC = load_constituents()
# the pair the verdict reads, and the monitor's side-indexes the watchdog also covers
VERDICT_SIDES = ("bull", "bear")
SIDE_INDEXES = ("china", "macro")
ROLL_FLOOR = int(CONSTITUENTS_DOC.get("roll_floor", 3))
COVERAGE_HORIZON_DAYS = int(CONSTITUENTS_DOC.get("horizon_days", 30))


def constituents_at(asof=None, side=None, doc=None):
    """Members on a day: from <= day < to, never a proposed row. Same rule as
    OMEN.constituentsAt in omen-common.js."""
    doc = doc or CONSTITUENTS_DOC
    d = asof or datetime.date.today().isoformat()
    return [m for m in doc["markets"]
            if not m.get("proposed") and m["from"] <= d and (not m.get("to") or d < m["to"])
            and (side is None or m["side"] == side)]


def poly_ids_at(asof=None, doc=None):
    return {s: [m["id"] for m in constituents_at(asof, s, doc)] for s in ("bull", "bear")}


def bear_sleeves_at(asof=None, doc=None):
    bear = constituents_at(asof, "bear", doc)
    return {"mkt": [m["id"] for m in bear if m.get("theme") == "mkt"],
            "gov": [m["id"] for m in bear if m.get("theme") == "gov"]}


def role_id_at(role, asof=None, doc=None):
    """The market doing a named job (constituents.js `role`) on a day: the live member
    with that role, newest `from` winning. Same rule as OMEN.roleIdAt."""
    c = sorted((m for m in constituents_at(asof, None, doc) if m.get("role") == role),
               key=lambda m: m["from"], reverse=True)
    return c[0]["id"] if c else None


def bubble_id_at(asof=None, doc=None):
    """The gauge's bubble market."""
    return role_id_at("bubble", asof, doc)


BEAR_SLEEVES = bear_sleeves_at()
POLY_IDS = poly_ids_at()
BUBBLE_ID = bubble_id_at()


def index_level(price, side):
    """100 x the equal-weight mean of the constituents we have a live price for."""
    vals = [price[i] for i in POLY_IDS[side] if i in price]
    return sum(vals) / len(vals) * 100 if vals else None


def sleeve_level(price, sleeve):
    vals = [price[i] for i in BEAR_SLEEVES[sleeve] if i in price]
    return sum(vals) / len(vals) * 100 if vals else None


# ---------- fetching ----------
# Transient-failure policy for every outbound request. A single dropped fetch does not
# just blank one panel: compute_gauge reads the equity/vol/skew/credit/fred keys directly,
# so a lost request can remove a whole family from the blended score and flip the regime an
# alert fires on. Retry what is worth retrying — network blips, 429s, 5xx — and fail fast on
# a 4xx, which is a real answer that will not change on a second ask.
RETRY_STATUS = {408, 425, 429, 500, 502, 503, 504}
RETRIES = 2               # total attempts = RETRIES + 1
RETRY_BACKOFF = 1.5       # seconds before the first retry, doubled each attempt
RETRY_AFTER_CAP = 30.0    # never honour a Retry-After longer than this
# Whole-process ceiling on time spent sleeping between retries. Retrying is the right
# answer for the one flaky endpoint this is built for, but the run touches ~40 URLs: if
# the network is down wholesale, per-request retries would add minutes of pure sleep to a
# job that runs every 30 minutes. Once the budget is gone the fetcher degrades to
# single-attempt behaviour and the carry-forward policy in build() takes over — which is
# the correct response to a broad outage anyway.
RETRY_BUDGET = 60.0
_retry_spent = 0.0
_retry_lock = Lock()
_hosts = defaultdict(lambda: BoundedSemaphore(3))
_fast = False


def retry_budget_left():
    return max(0.0, RETRY_BUDGET - _retry_spent)


def reset_retry_budget():
    """--watch runs many refreshes in one process; each gets its own budget."""
    global _retry_spent
    _retry_spent = 0.0


def retryable(e):
    """Is this exception worth another attempt? HTTPError first — it subclasses URLError."""
    if isinstance(e, urllib.error.HTTPError):
        return e.code in RETRY_STATUS
    return isinstance(e, (urllib.error.URLError, TimeoutError, ConnectionError))


def retry_wait(e, attempt):
    """Exponential backoff, widened to the server's Retry-After when it sends one."""
    wait = RETRY_BACKOFF * (2 ** attempt)
    if isinstance(e, urllib.error.HTTPError):
        try:
            wait = max(wait, min(RETRY_AFTER_CAP, float(e.headers.get("Retry-After") or 0)))
        except (TypeError, ValueError):
            pass
    return wait


def get_bytes(url, timeout=25, headers=None, data=None, retries=RETRIES):
    """Fetch a URL as bytes, retrying transient failures and decompressing gzip.

    Several hosts (api.nasdaq.com in particular) gzip by default, so the decode is done
    here once rather than in each caller.
    """
    if _fast:
        timeout, retries = min(timeout, 6), min(retries, 1)
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers=headers or UA,
                                     data=data.encode() if isinstance(data, str) else data)
        try:
            with _hosts[urllib.parse.urlsplit(url).hostname], urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip" or raw[:2] == b"\x1f\x8b":
                    raw = gzip.decompress(raw)
                return raw
        except Exception as e:
            global _retry_spent
            if attempt == retries or not retryable(e):
                raise
            with _retry_lock:
                wait = min(retry_wait(e, attempt), retry_budget_left(), 2 if _fast else RETRY_AFTER_CAP)
                if wait <= 0:
                    raise
                _retry_spent += wait
            print(f"  retry {attempt + 1}/{retries} in {wait:.1f}s: {url.split('?')[0]} ({e})")
            time.sleep(wait)


def get(url, timeout=25, headers=None, data=None, retries=RETRIES):
    return get_bytes(url, timeout=timeout, headers=headers, data=data, retries=retries).decode()


def nasdaq_get(url, timeout=30):
    """GET api.nasdaq.com JSON. The endpoint gzips by default; get_bytes handles that."""
    return json.loads(get_bytes(url, timeout=timeout,
                                headers={**UA, "Accept": "application/json",
                                         "Accept-Encoding": "gzip"}))


def nasdaq_caps(symbols):
    """Live market caps for the stack-comparison card, one keyless request.

    Nasdaq's screener endpoint returns every US-listed common stock (NYSE +
    Nasdaq, incl. foreign private issuers like IREN/NBIS that SEC XBRL covers
    only annually) with marketCap and last sale. Yahoo's quote endpoint would
    be the obvious source but is crumb-gated; this one is not.
    """
    url = "https://api.nasdaq.com/api/screener/stocks?tableonly=true&limit=25&download=true"
    rows = nasdaq_get(url, timeout=40)["data"]["rows"]
    want = set(symbols)
    out = {}
    for row in rows:
        sym = row.get("symbol")
        if sym not in want:
            continue
        try:
            cap = float(row["marketCap"].replace(",", ""))
            px = float(row["lastsale"].replace("$", "").replace(",", ""))
        except (KeyError, ValueError, AttributeError):
            continue
        if cap > 0:
            out[sym] = {"cap": cap, "px": px}
    return out


def yahoo_series(sym, rng="6mo"):
    j = json.loads(get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range={rng}&interval=1d"))
    res = j["chart"]["result"][0]
    ts, cl = res["timestamp"], res["indicators"]["quote"][0]["close"]
    # Yahoo's timestamps are epoch seconds; read them as UTC explicitly. utcfromtimestamp()
    # is deprecated in 3.12 (the CI interpreter) and returns a naive datetime that claims
    # nothing about its zone. strftime output is unchanged.
    return [{"d": datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%d"),
             "c": round(c, 2)}
            for t, c in zip(ts, cl) if c is not None]


def yahoo_monthly(sym, rng="10y"):
    """Monthly closes as [(YYYY-MM, close)] – the long-horizon leg of the P/E percentile.
    Yahoo appends a same-month row for the latest trading day next to the partial month;
    the dict dedupe keeps the newest print per month."""
    j = json.loads(get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range={rng}&interval=1mo"))
    res = j["chart"]["result"][0]
    ts, cl = res["timestamp"], res["indicators"]["quote"][0]["close"]
    months = {datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m"): round(c, 2)
              for t, c in zip(ts, cl) if c is not None}
    return sorted(months.items())


# ---------- NVDA trailing-P/E percentile ----------
# Baker's "lowest multiple in a decade" claim, rebuilt from primary sources. Trailing
# (not forward) on purpose – consensus forward EPS has no free public API, and a trailing
# series is auditable end to end. The EPS proxy is TTM net income over TODAY's diluted
# share count, not as-reported EPS: XBRL EPS facts are never split-restated while Yahoo
# closes are split-adjusted, so raw EPS vs adjusted price breaks across NVDA's 2021 and
# 2024 splits (and its EPS frames stop printing in 2020 anyway). Net income is
# split-invariant, and a fixed share count keeps the series consistent with adjusted
# prices – at the cost of ignoring buyback/dilution drift, which the srcline owns.
NVDA_CIK = "0001045810"


def ni_ttm_series(quarters):
    """sec_concept() quarters ({'YYYYQn': net_income}) -> [(YYYY-MM, ttm)] ascending,
    dated to the calendar quarter's end month. A gap in the quarter history breaks the
    4-quarter window rather than summing across it."""
    def qnum(q):
        y, n = q.split("Q")
        return int(y) * 4 + int(n) - 1
    qs = sorted(quarters or {})
    out = []
    for i in range(3, len(qs)):
        w = qs[i - 3:i + 1]
        if qnum(w[-1]) - qnum(w[0]) == 3:
            y, n = w[-1].split("Q")
            out.append((f"{y}-{int(n) * 3:02d}", sum(quarters[q] for q in w)))
    return out


def latest_share_count(entries):
    """Newest diluted weighted-average share count from a companyconcept 'shares' unit
    list – the fixed denominator of the EPS proxy."""
    best = None
    for e in entries or []:
        if e.get("val") and e.get("end") and (best is None or e["end"] > best[0]):
            best = (e["end"], e["val"])
    return best[1] if best else None


def pe_series(monthly_close, ttm_eps):
    """Trailing P/E per month: each close over the newest TTM EPS known by then.
    Months before the first TTM window, and months where TTM EPS <= 0, are skipped."""
    out = []
    for ym, c in monthly_close or []:
        eps = None
        for end, v in ttm_eps or []:
            if end[:7] <= ym:
                eps = v
            else:
                break
        if eps and eps > 0 and c:
            out.append([ym, round(c / eps, 1)])
    return out


def percentile_of_last(vals, min_n=12):
    """Share of the series at or below the latest value, 0-100. None until the series
    is a year long – a percentile of six points is noise wearing a suit."""
    if not vals or len(vals) < min_n:
        return None
    cur = vals[-1]
    return round(100.0 * sum(1 for v in vals if v <= cur) / len(vals), 1)


def nvda_valuation():
    ttm_ni = ni_ttm_series(sec_concept(NVDA_CIK, ["NetIncomeLoss"]))
    j = json.loads(get(f"https://data.sec.gov/api/xbrl/companyconcept/CIK{NVDA_CIK}"
                       "/us-gaap/WeightedAverageNumberOfDilutedSharesOutstanding.json",
                       headers=SEC_UA))
    shares = latest_share_count((j.get("units") or {}).get("shares"))
    if not ttm_ni or not shares:
        return None
    ttm_eps = [(ym, ni / shares) for ym, ni in ttm_ni]
    series = pe_series(yahoo_monthly("NVDA"), ttm_eps)
    if not series:
        return None
    vals = [p for _, p in series]
    return {"sym": "NVDA", "pe_ttm": vals[-1], "asof": series[-1][0],
            "pct_10y": percentile_of_last(vals),
            "lo_10y": min(vals), "hi_10y": max(vals),
            "eps_ttm": round(ttm_eps[-1][1], 2), "eps_asof": ttm_eps[-1][0],
            "shares_b": round(shares / 1e9, 3),
            "n_months": len(vals), "series": series[-121:]}


# ---------- FRED (keyless CSV endpoint) ----------
def parse_fred_csv(text, keep=140):
    """fredgraph.csv -> [{'d': iso date, 'c': float}], skipping missing ('.') observations."""
    out = []
    for line in text.strip().split("\n")[1:]:
        parts = line.split(",")
        if len(parts) != 2 or parts[1] in (".", ""):
            continue
        try:
            out.append({"d": parts[0], "c": float(parts[1])})
        except ValueError:
            continue
    return out[-keep:]


def fred_series(series_id):
    # FRED tarpits browser-spoofing UAs on this endpoint; an honest UA responds instantly
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
    return parse_fred_csv(get(url, headers={"User-Agent": "ai-crash-monitor/1.0 (blank.mikhail@gmail.com)"}))


# ---------- Nasdaq: OPRA-composite option chains (keyless) ----------
# Replaces Cboe's cdn.cboe.com delayed_quotes JSON. That endpoint carries an explicit
# notice forbidding automated download and threatening to block the IP of anyone doing
# it, which is exactly what this cron was doing every 30 minutes. Nasdaq's quote API is
# the same OPRA composite tape - its own filter list labels excode "oprac" as
# "Composite" - and returns identical bid/ask/open-interest for the same contracts
# (verified on the 2027-06-17 NVDA puts: $100 strike 1.68/1.88 OI 18,730 on both).
#
# What Nasdaq does not return is implied vol or greeks, so both are computed below.
# That is an improvement rather than a cost: the old code fed Cboe's `iv` (which Cboe
# derives off the session close) and Cboe's `current_price` (an intraday quote, 198.98
# against a 200.75 close) into the same formula. Inverting 2,416 contracts showed the
# published IVs reproduce to 0.26 vol points off the close and only 1.34 off
# current_price. Everything here is now priced off one spot.

NASDAQ_ASSETCLASS = {"SOXX": "etf"}       # everything else is "stocks"
NASDAQ_CHAIN = ("https://api.nasdaq.com/api/quote/{sym}/option-chain?assetclass={ac}"
                "&limit=1000&fromdate={frm}&todate={to}&excode=oprac&callput=&money=all&type=all")


def _num(x):
    """Nasdaq renders absent values as '--' or ''; everything is a string."""
    if x in (None, "", "--"):
        return None
    try:
        return float(str(x).replace(",", ""))
    except ValueError:
        return None


def nasdaq_options(sym, days_from, days_to):
    """OPRA-composite chain rows for expiries in [today+days_from, today+days_to].

    Returns (spot, rows) where each row is one strike carrying both sides:
    {exp, dte, strike, c_bid, c_ask, p_bid, p_ask, c_oi, p_oi}.

    Nasdaq groups the table by expiry: a header row carries `expirygroup` and the
    strike rows that follow carry an empty one, so the current group is tracked while
    walking the table in order.
    """
    today = datetime.date.today()
    url = NASDAQ_CHAIN.format(sym=sym, ac=NASDAQ_ASSETCLASS.get(sym, "stocks"),
                              frm=(today + datetime.timedelta(days=days_from)).isoformat(),
                              to=(today + datetime.timedelta(days=days_to)).isoformat())
    j = nasdaq_get(url)
    if (j.get("status") or {}).get("rCode") != 200:
        raise RuntimeError(f"nasdaq option-chain {sym}: {(j.get('status') or {}).get('bCodeMessage')}")
    d = j["data"] or {}

    # "LAST TRADE: $200.75 (AS OF JUL 30, 2026)" - the only spot the endpoint gives.
    spot = None
    m = re.search(r"\$\s*([\d,]+\.?\d*)", d.get("lastTrade") or "")
    if m:
        spot = _num(m.group(1))

    rows, group = [], None
    for r in (d.get("table") or {}).get("rows") or []:
        if r.get("expirygroup"):
            group = r["expirygroup"]
            continue
        if not r.get("strike") or not group:
            continue
        try:
            # noqa DTZ007: this is a calendar expiry ("June 17, 2027"), not an instant —
            # it is reduced to a date on the same line and never compared across zones.
            exp = datetime.datetime.strptime(group, "%B %d, %Y").date()  # noqa: DTZ007
        except ValueError:
            continue
        strike = _num(r.get("strike"))
        if not strike:
            continue
        rows.append({"exp": exp, "dte": (exp - today).days, "strike": strike,
                     "c_bid": _num(r.get("c_Bid")), "c_ask": _num(r.get("c_Ask")),
                     "p_bid": _num(r.get("p_Bid")), "p_ask": _num(r.get("p_Ask")),
                     "c_oi": _num(r.get("c_Openinterest")), "p_oi": _num(r.get("p_Openinterest"))})
    return spot, rows


# ---------- Black-Scholes: implied vol and delta, computed here rather than vendored ----------
def norm_cdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def bs_price(spot, strike, iv, t, typ, r=TAIL_RATE):
    if not (spot and strike and iv and iv > 0 and t > 0):
        return None
    d1 = (math.log(spot / strike) + (r + iv * iv / 2) * t) / (iv * math.sqrt(t))
    d2 = d1 - iv * math.sqrt(t)
    if typ == "C":
        return spot * norm_cdf(d1) - strike * math.exp(-r * t) * norm_cdf(d2)
    return strike * math.exp(-r * t) * norm_cdf(-d2) - spot * norm_cdf(-d1)


def implied_vol(price, spot, strike, t, typ, r=TAIL_RATE):
    """Invert Black-Scholes by bisection. None when the quote is below intrinsic or
    outside the bracket - a wide deep-OTM quote is often both."""
    if price is None or price <= 0 or not (spot and strike and t > 0):
        return None
    intrinsic = max(0.0, (spot - strike) if typ == "C" else (strike - spot)) * math.exp(-r * t)
    if price < intrinsic - 1e-6:
        return None
    lo, hi = 1e-4, 5.0
    if (bs_price(spot, strike, hi, t, typ, r) or 0) < price:
        return None
    for _ in range(100):
        mid = (lo + hi) / 2
        if (bs_price(spot, strike, mid, t, typ, r) or 0) < price:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def bs_delta(spot, strike, iv, t, typ, r=TAIL_RATE):
    if not (spot and strike and iv and iv > 0 and t > 0):
        return None
    d1 = (math.log(spot / strike) + (r + iv * iv / 2) * t) / (iv * math.sqrt(t))
    return norm_cdf(d1) if typ == "C" else norm_cdf(d1) - 1.0


def _mid(row, typ):
    b, a = (row["c_bid"], row["c_ask"]) if typ == "C" else (row["p_bid"], row["p_ask"])
    if b is None or a is None or a <= 0:
        return None
    return (b + a) / 2


def _quotes(rows, dte, typ, spot):
    """[(strike, iv, delta)] for one expiry and side, priced off the bid-ask midpoint."""
    t = dte / 365.0
    out = []
    for r in rows:
        if r["dte"] != dte:
            continue
        px = _mid(r, typ)
        iv = implied_vol(px, spot, r["strike"], t, typ)
        if iv is None:
            continue
        dl = bs_delta(spot, r["strike"], iv, t, typ)
        if dl is None:
            continue
        out.append((r["strike"], iv, dl))
    return out


def iv_at(quotes, target):
    """IV interpolated to |delta| == target along one expiry's smile."""
    pts = sorted((abs(dl), iv) for _, iv, dl in quotes)
    for i in range(len(pts) - 1):
        (d0, v0), (d1, v1) = pts[i], pts[i + 1]
        if d0 <= target <= d1 and d1 != d0:
            return v0 + (v1 - v0) * (target - d0) / (d1 - d0)
    return None


def skew_and_term(sym, spot, rows):
    """25-delta risk reversal on the front expiry, plus the front/back ATM IV ratio."""
    today = datetime.date.today().isoformat()
    dtes = sorted(set(r["dte"] for r in rows if r["dte"] >= 25))
    if not dtes or not spot:
        return None, None
    front = dtes[0]
    fp, fc = _quotes(rows, front, "P", spot), _quotes(rows, front, "C", spot)
    p25, c25, atm_f = iv_at(fp, 0.25), iv_at(fc, 0.25), iv_at(fp, 0.50)
    skew = {"spot": spot, "dte": front,
            "put25": round(p25, 4) if p25 else None,
            "call25": round(c25, 4) if c25 else None,
            "atm": round(atm_f, 4) if atm_f else None,
            "rr": round(p25 - c25, 4) if (p25 and c25) else None,
            "date": today}
    term = None
    backs = [d for d in dtes if d >= 80]
    if backs and atm_f:
        back = backs[0]
        atm_b = iv_at(_quotes(rows, back, "P", spot), 0.50)
        if atm_b:
            term = {"front_dte": front, "back_dte": back,
                    "iv_front": round(atm_f, 4), "iv_back": round(atm_b, 4),
                    "ratio": round(atm_f / atm_b, 4), "date": today}
    return skew, term


# ---------- LEAPS-implied tail probabilities (Breeden-Litzenberger) ----------
def digital_put(puts_by_strike, strike, dte, spot=None, min_h=None, r=TAIL_RATE):
    """Risk-neutral P(S_T < K) as a put-spread digital: e^{rT} * dPut/dK.

    The old code used N(-d2) with the single strike's own implied vol. That ignores the
    slope of the volatility smile, and the identity it omits is
        Q(S_T <= K) = N(-d2) + e^{rT} * vega * dSigma/dK
    With equity downside skew dSigma/dK is negative, so N(-d2) runs *high* - measured at
    10.1% against ~7% for the 2027-06-17 NVDA $100 put, and ~2.1-2.4x too high in the
    deep tail of the Dec-2026 chain. A centred difference over listed strikes is
    model-free and prices the smile in automatically.

    The half-width is deliberately not the adjacent strike: ~47% of $1-wide butterflies
    on this chain violate convexity, which yields negative densities. It also has to
    scale with the underlying, not be a flat dollar amount. SOXX trades near $505 with
    $5 strikes, and a $5 floor there gave P(-25%) = 17.6% against P(-40%) = 16.6% - a
    CDF running backwards, because a $10 window on a $505 name is pure quote noise (its
    319d put mids are not even monotone: 270 -> 12.95 but 275 -> 12.85). At 4% of spot
    both names are stable across a 2.5%-12.5% sweep: SOXX 32-34% / 18.5-21%, NVDA
    21% / 6-7%.
    """
    if min_h is None:
        min_h = max(TAIL_MIN_SPREAD, TAIL_SPREAD_FRAC * (spot or 0))
    ks = sorted(puts_by_strike)
    lo = [k for k in ks if k <= strike - min_h]
    hi = [k for k in ks if k >= strike + min_h]
    if not lo or not hi:
        return None
    k_lo, k_hi = lo[-1], hi[0]
    p_lo, p_hi = puts_by_strike[k_lo], puts_by_strike[k_hi]
    if p_lo is None or p_hi is None or k_hi <= k_lo:
        return None
    p = math.exp(r * dte / 365.0) * (p_hi - p_lo) / (k_hi - k_lo)
    return min(1.0, max(0.0, p))


def options_tail(sym, spot, rows, prev):
    """1y-ish LEAPS-implied probability of finishing below each drawdown level."""
    if not spot:
        return None
    dtes = sorted(set(r["dte"] for r in rows if r["dte"] >= TAIL_MIN_DTE))
    if not dtes:
        return None
    dte = min(dtes, key=lambda d: abs(d - 365))
    puts = {r["strike"]: _mid(r, "P") for r in rows if r["dte"] == dte and _mid(r, "P") is not None}
    if len(puts) < 3:
        return None
    today = datetime.date.today().isoformat()
    t = dte / 365.0
    levels = []
    for pct in TAIL_LEVELS.get(sym, [-30, -50]):
        target = spot * (1 + pct / 100.0)
        listed = sorted(puts, key=lambda k: abs(k - target))
        best = listed[0] if listed else None
        if best is None or abs(best - target) > 0.12 * target:
            levels.append({"pct": pct, "strike": None, "iv": None, "p": None})
            continue
        p = digital_put(puts, best, dte, spot)
        iv = implied_vol(puts[best], spot, best, t, "P")
        levels.append({"pct": pct, "strike": best,
                       "iv": round(iv, 4) if iv is not None else None,
                       "p": round(p, 4) if p is not None else None})
    trig = levels[-1]["p"] if levels else None
    hist = [h for h in ((prev or {}).get("history") or []) if h["date"] != today]
    if trig is not None:
        hist.append({"date": today, "p_trig": trig})
    return {"date": today, "dte": dte, "spot": spot, "levels": levels,
            "trigger_pct": TAIL_LEVELS.get(sym, [-30, -50])[-1], "history": hist[-365:]}


# ---------- SEC XBRL fundamentals (hyperscaler capex vs operating cash flow) ----------
def quarterlize(entries):
    """XBRL cash-flow entries are cumulative from fiscal-year start (Q1, 6mo, 9mo, FY).
    Return {calendar 'YYYYQn' of the period END: single-quarter value} by differencing
    successive cumulatives within each fiscal-year group."""
    ded = {}
    for e in entries:
        if e.get("start") and e.get("end") and e.get("val") is not None:
            ded[(e["start"], e["end"])] = e["val"]     # later filings overwrite earlier
    groups = {}
    for (start, end), val in ded.items():
        groups.setdefault(start, []).append((end, val))
    out = {}
    for start, evs in groups.items():
        evs.sort()
        d0 = datetime.date.fromisoformat(start)
        prev_end, prev_val = None, 0.0
        for end, val in evs:
            d1 = datetime.date.fromisoformat(end)
            span = (d1 - (datetime.date.fromisoformat(prev_end) if prev_end else d0)).days
            if 75 <= span <= 105:                      # a clean single quarter
                q = f"{d1.year}Q{(d1.month - 1) // 3 + 1}"
                out[q] = val - prev_val
            prev_end, prev_val = end, val
    return out


def instantize(entries):
    """Instant (point-in-time) XBRL facts -> {calendar 'YYYYQn' of the instant: value}.

    RPO is a *balance*, not a flow, so it must never go through quarterlize()'s
    cumulative differencing — that would subtract one quarter's backlog from the
    next and report growth as if it were the level. Instant facts carry an `end`
    and no `start`; anything with a `start` is a duration fact and is skipped.
    Restatements of the same instant resolve to the latest-filed value."""
    best = {}
    for e in entries:
        if e.get("start") or e.get("end") is None or e.get("val") is None:
            continue
        try:
            d = datetime.date.fromisoformat(e["end"])
        except ValueError:
            continue
        q = f"{d.year}Q{(d.month - 1) // 3 + 1}"
        filed = e.get("filed") or ""
        if q not in best or filed >= best[q][0]:
            best[q] = (filed, e["val"])
    return {q: v for q, (_, v) in best.items()}


def sec_instant(cik, tags):
    """instantize() counterpart to sec_concept, for point-in-time concepts."""
    out = {}
    for tag in tags:
        try:
            j = json.loads(get(f"https://data.sec.gov/api/xbrl/companyconcept/CIK{cik}/us-gaap/{tag}.json",
                               headers=SEC_UA))
            entries = j.get("units", {}).get("USD", [])
            if entries:
                out.update(instantize(entries))
        except Exception:
            continue
    return out


def backlog():
    """Remaining performance obligation (contracted, not-yet-recognised revenue) for
    the filers that disclose it. RPO is the bull case in one number: it is the demand
    the capex is being built against. Capex accelerating while RPO flattens is the
    thesis breaking; the panel exists to catch that divergence early.

    Reported per firm, never summed into an aligned series — fiscal calendars differ
    (ORCL's quarters end Feb/May/Aug/Nov), so a combined per-quarter total would be
    lumpy fiction. The headline is an explicit sum of each firm's latest report."""
    per, names = {}, []
    for sym, cik in RPO_CIKS.items():
        vals = sec_instant(cik, [RPO_TAG])
        time.sleep(0.15)
        if not vals:
            continue
        quarters = sorted(vals)
        last = quarters[-1]
        yr, qn = int(last[:4]), last[-1]
        prior = f"{yr - 1}Q{qn}"
        base = vals.get(prior)
        per[sym] = {
            "series": [[q, round(vals[q] / 1e9, 2)] for q in quarters[-12:]],
            "latest_q": last,
            "latest_b": round(vals[last] / 1e9, 2),
            "yoy_pct": round((vals[last] / base - 1) * 100, 1) if base else None,
        }
        names.append(sym)
        print(f"backlog {sym}: {len(quarters)} quarters, latest {last} "
              f"${per[sym]['latest_b']:.1f}B")
    if not per:
        return None
    return {"names": names, "per": per,
            "total_latest_b": round(sum(p["latest_b"] for p in per.values()), 2),
            "asof": datetime.date.today().isoformat()}


def sec_concept(cik: str, tags: list, links: dict | None = None) -> dict:
    """Merge quarterly values across candidate tags (companies switch tags over time,
    e.g. AMZN moved capex to PaymentsToAcquireProductiveAssets in 2017)."""
    out = {}
    for tag in tags:
        try:
            j = json.loads(get(f"https://data.sec.gov/api/xbrl/companyconcept/CIK{cik}/us-gaap/{tag}.json",
                               headers=SEC_UA))
            entries = j.get("units", {}).get("USD", [])
            if entries:
                quarters=quarterlize(entries)
                out.update(quarters)
                if links is not None:
                    for e in entries:
                        if not e.get("end") or not e.get("accn") or not e.get("start"): continue
                        q=quarter_of(e["end"])
                        if q in quarters:
                            acc=e["accn"]
                            links[q]={"end":e["end"],"filed":e.get("filed"),"accession":acc,
                                "url":f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-','')}/{acc}-index.html"}
        except Exception:
            continue
    return out


def fundamentals():
    """Aggregate quarterly capex and operating cash flow across the AI-capex filers.
    Capex/OCF is the classic capex-bubble fundamental (dot-com telecoms ran >100%)."""
    per = {}
    links={}
    for sym, cik in FUND_CIKS.items():
        links[sym]={"capex":{},"ocf":{}}
        capex = sec_concept(cik, FUND_TAGS["capex"], links[sym]["capex"])
        ocf = sec_concept(cik, FUND_TAGS["ocf"], links[sym]["ocf"])
        dep = sec_concept(cik, FUND_TAGS["dep"])
        if capex:
            per[sym] = {"capex": capex, "ocf": ocf, "dep": dep}
            print(f"fundamentals {sym}: {len(capex)} quarters (dep {len(dep)})")
        time.sleep(0.15)
    if not per:
        return None
    allq = sorted(set(q for v in per.values() for q in v["capex"]))[-10:]
    quarters, capex, ocf, dep, count = [], [], [], [], []
    members={}
    contributions={}
    for q in allq:
        syms = [s for s in per if q in per[s]["capex"]]
        if len(syms) < len(per) - 1:     # allow one laggard (off-cycle fiscal years)
            continue
        members[q]=syms
        contributions[q]={s:{"cost":round(per[s]["capex"][q]/1e9,2),
            "cash":round(per[s]["ocf"][q]/1e9,2) if q in per[s]["ocf"] else None,
            "sources":{k:links[s][k].get(q) for k in ("capex","ocf")}} for s in syms}
        quarters.append(q)
        capex.append(round(sum(per[s]["capex"][q] for s in syms) / 1e9, 2))
        o = [per[s]["ocf"].get(q) for s in syms if per[s]["ocf"].get(q) is not None]
        ocf.append(round(sum(o) / 1e9, 2) if len(o) == len(syms) else None)
        # depreciation aggregated over the same firms present for capex this quarter;
        # None unless every one of them reported a D&A line (so dep/capex is comparable)
        d = [per[s]["dep"].get(q) for s in syms if per[s]["dep"].get(q) is not None]
        dep.append(round(sum(d) / 1e9, 2) if len(d) == len(syms) else None)
        count.append(len(syms))
    if not quarters:
        return None
    return {"names": list(per.keys()), "quarters": quarters, "capex_b": capex,
            "ocf_b": ocf, "dep_b": dep, "n_firms": count,
            "members":members,"contributions":contributions,
            "missing":{q:sorted(set(FUND_CIKS)-{s for s in members[q] if q in per[s]["ocf"]}) for q in quarters},
            "per_filer": filer_ttm(per),
            "asof": datetime.date.today().isoformat()}


TTM_QUARTERS = 4


def filer_ttm(per, n=TTM_QUARTERS):
    """Per-filer trailing-{n}-quarter capex, OCF, capex/OCF and free cash flow.

    Each filer's window is its own last n quarters, never a window shared across
    filers: ORCL's fiscal quarters end Feb/May/Aug/Nov and META reports a quarter
    behind the rest, so one aligned window would compare different 12-month periods
    and present it as a like-for-like ranking. The window is returned per filer so
    the page can label what it is showing.

    Only quarters carrying *both* capex and OCF count. Taking a capex quarter whose
    OCF is missing would silently understate that filer's cash generation and push
    capex/OCF up — the exact direction the page's thesis is arguing, so it has to be
    the case that cannot happen by accident."""
    out = {}
    for sym, v in per.items():
        both = sorted(set(v["capex"]) & set(v.get("ocf") or {}))
        if len(both) < n:
            continue
        window = both[-n:]
        capex = sum(v["capex"][q] for q in window) / 1e9
        ocf = sum(v["ocf"][q] for q in window) / 1e9
        out[sym] = {"quarters": window,
                    "capex_ttm_b": round(capex, 1),
                    "ocf_ttm_b": round(ocf, 1),
                    "capex_over_ocf": round(capex / ocf, 2) if ocf else None,
                    "fcf_ttm_b": round(ocf - capex, 1)}
    if not out:
        return None
    capex_t = sum(v["capex_ttm_b"] for v in out.values())
    ocf_t = sum(v["ocf_ttm_b"] for v in out.values())
    return {"per": out,
            "totals": {"capex_ttm_b": round(capex_t, 1),
                       "ocf_ttm_b": round(ocf_t, 1),
                       "fcf_ttm_b": round(ocf_t - capex_t, 1),
                       "n_fcf_negative": sum(1 for v in out.values() if v["fcf_ttm_b"] < 0),
                       "n_filers": len(out)}}


FULL_YEAR_DAYS = 330       # a cumulative window this long is a year for these purposes
MAX_PERIOD_DAYS = 400      # anything longer is multi-year, not a period figure


def latest_period_fact(entries):
    """Most recent duration fact of at most a year, latest restatement wins.

    The fallback for filers that never tag a clean quarter. Multi-year spans are
    excluded: some filers carry a since-inception cumulative under the same concept,
    and counting it as a period figure would report years of history as this year's
    raise."""
    ded = {}
    for e in entries:
        if not e.get("start") or not e.get("end") or e.get("val") is None:
            continue
        try:
            days = (datetime.date.fromisoformat(e["end"])
                    - datetime.date.fromisoformat(e["start"])).days
        except ValueError:
            continue
        if not 0 < days <= MAX_PERIOD_DAYS:
            continue
        key = (e["start"], e["end"])
        if key not in ded or (e.get("filed") or "") >= ded[key][0]:
            ded[key] = (e.get("filed") or "", e["val"], days)
    if not ded:
        return None
    (start, end), (_filed, val, days) = max(ded.items(), key=lambda kv: (kv[0][1], kv[1][2]))
    return {"val": val, "start": start, "end": end, "days": days}


def quarter_window(end_q, n):
    """The n calendar quarters ending at end_q, e.g. ('2026Q2', 4) -> 2025Q3..2026Q2."""
    year, qn = int(end_q[:4]), int(end_q[-1])
    out = []
    for back in range(n - 1, -1, -1):
        i = (year * 4 + qn - 1) - back
        out.append(f"{i // 4}Q{i % 4 + 1}")
    return out


FALLBACK_MAX_STALE_Q = 5   # a cumulative fact older than this is history, not a raise


def issuance_ttm(per, n=TTM_QUARTERS, asof_q=None):
    """Debt and equity proceeds per filer, from XBRL cash flows.

    The window is a CALENDAR one — the n quarters ending at the most recent quarter in
    the data — not "the last n quarters this filer happened to tag". These concepts are
    tagged sparsely, only in periods with an issuance, so summing the last four tagged
    quarters produced windows like META's 2023Q4–2025Q4: four real numbers spanning two
    years, added together and labelled a trailing twelve months.

    A filer that tagged nothing inside the window falls back to its latest cumulative
    fact, if that fact is recent — Alphabet tags common-stock proceeds only as a
    fiscal-year-to-date cumulative, and quarterising alone drops the one number thesis
    iii exists to show. Stale facts are discarded rather than presented as current.

    Totals sum full-year windows only. A six-month figure added to twelve-month figures
    is not a TTM total, so partial filers are named separately instead.

    A channel with nothing to report stays None rather than 0.0 — "Alphabet raised no
    secondary equity for a decade" and "Alphabet does not tag the concept" are
    different claims, and only the first is evidence."""
    seen = sorted({q for chans in per.values() for c in chans.values()
                   for q in (c.get("quarters") or {})})
    if asof_q is None:
        ends = [c["fact"]["end"] for chans in per.values() for c in chans.values()
                if c.get("fact")]
        if seen:
            asof_q = seen[-1]
        elif ends:
            d = max(ends)
            asof_q = f"{d[:4]}Q{(int(d[5:7]) - 1) // 3 + 1}"
        else:
            return None
    window = quarter_window(asof_q, n)
    oldest_ok = quarter_window(asof_q, FALLBACK_MAX_STALE_Q)[0]
    out = {}
    for sym, chans in per.items():
        row = {}
        for chan in ("debt", "equity"):
            c = chans.get(chan) or {}
            qs = c.get("quarters") or {}
            inside = [q for q in window if q in qs]
            fact = c.get("fact")
            if fact and f"{fact['end'][:4]}Q{(int(fact['end'][5:7]) - 1) // 3 + 1}" < oldest_ok:
                fact = None
            if inside:
                row[f"{chan}_ttm_b"] = round(sum(qs[q] for q in inside) / 1e9, 1)
                row[f"{chan}_window"] = f"{window[0]}–{window[-1]}"
                row[f"{chan}_full_year"] = True
            elif fact:
                row[f"{chan}_ttm_b"] = round(fact["val"] / 1e9, 1)
                row[f"{chan}_window"] = f"{fact['start']}→{fact['end']}"
                row[f"{chan}_full_year"] = fact["days"] >= FULL_YEAR_DAYS
            else:
                row[f"{chan}_ttm_b"] = None
                row[f"{chan}_window"] = None
                row[f"{chan}_full_year"] = False
        if row["debt_ttm_b"] is not None or row["equity_ttm_b"] is not None:
            out[sym] = row
    if not out:
        return None
    totals = {}
    for chan in ("debt", "equity"):
        full = [v[f"{chan}_ttm_b"] for v in out.values()
                if v[f"{chan}_ttm_b"] is not None and v[f"{chan}_full_year"]]
        totals[f"{chan}_ttm_b"] = round(sum(full), 1) if full else None
        totals[f"{chan}_partial"] = [s for s, v in out.items()
                                     if v[f"{chan}_ttm_b"] is not None
                                     and not v[f"{chan}_full_year"]]
    return {"names": list(out), "per": out, "totals": totals}


def sec_channel(cik, tags):
    """Quarterised series plus the raw cumulative fallback for one concept family."""
    quarters, entries = {}, []
    for tag in tags:
        try:
            j = json.loads(get(f"https://data.sec.gov/api/xbrl/companyconcept/CIK{cik}/us-gaap/{tag}.json",
                               headers=SEC_UA))
            rows = j.get("units", {}).get("USD", [])
            if rows:
                quarters.update(quarterlize(rows))
                entries += rows
        except Exception:
            continue
    return {"quarters": quarters, "fact": latest_period_fact(entries)}


def issuance():
    """Debt and equity proceeds per AI-capex filer (theses i and iii).

    Deliberately one-sided: the page's "hyperscalers passed the banks" comparison is
    NOT computed here. JPM and WFC tag no debt-issuance concept the XBRL API exposes,
    so a big-6 bank total would silently omit two of six and flatter the very claim it
    is meant to test. The bank figure stays curated and labelled as such."""
    per = {}
    for sym, cik in ISSUANCE_CIKS.items():
        chans = {chan: sec_channel(cik, tags) for chan, tags in ISSUANCE_TAGS.items()}
        if any(c["quarters"] or c["fact"] for c in chans.values()):
            per[sym] = chans
            print(f"issuance {sym}: debt {len(chans['debt']['quarters'])}q "
                  f"equity {len(chans['equity']['quarters'])}q")
        time.sleep(0.15)
    out = issuance_ttm(per)
    if out:
        out["asof"] = datetime.date.today().isoformat()
    return out


def quarter_of(iso_date):
    """Map a FRED quarterly observation date (quarter START, e.g. 2025-04-01)
    to a calendar quarter label matching the fundamentals panel ('2025Q2')."""
    d = datetime.date.fromisoformat(iso_date)
    return f"{d.year}Q{(d.month - 1) // 3 + 1}"


def macro_capex_gdp(fund, gdp_series):
    """Combined AI-capex as a share of the economy and of GDP growth (Kedrosky's
    scale argument). fund['capex_b'] is single-quarter capex ($B); FRED GDP is a
    seasonally-adjusted ANNUAL rate, so capex is annualized (x4) before the ratio."""
    if not fund or not fund.get("quarters") or not gdp_series:
        return None
    gdp = {quarter_of(p["d"]): p["c"] for p in gdp_series if p.get("c")}
    quarters, capex_ann, gdp_b, pct = [], [], [], []
    for q, cq in zip(fund["quarters"], fund["capex_b"]):
        if q not in gdp:
            continue
        ann = round(cq * 4, 2)
        quarters.append(q)
        capex_ann.append(ann)
        gdp_b.append(gdp[q])
        pct.append(round(ann / gdp[q] * 100, 3))
    if not quarters:
        return None
    growth = [None]
    for i in range(1, len(quarters)):
        dg = gdp_b[i] - gdp_b[i - 1]
        dc = capex_ann[i] - capex_ann[i - 1]
        growth.append(round(dc / dg * 100, 1) if dg > 0 else None)
    return {"quarters": quarters, "capex_ann_b": capex_ann, "gdp_b": gdp_b,
            "pct_gdp": pct, "growth_share": growth,
            "asof": datetime.date.today().isoformat()}


# ---------- Metaculus (optional token; forecaster crowd, no capital at risk) ----------
def metaculus():
    tok = os.environ.get("METACULUS_TOKEN")
    if not tok:
        return {"enabled": False, "note": "Set METACULUS_TOKEN (free account) to enable the forecaster-crowd panel.", "questions": []}
    seen, out = set(), []
    for term in METACULUS_TERMS:
        try:
            j = json.loads(get("https://www.metaculus.com/api/posts/?"
                               + urllib.parse.urlencode({"search": term, "limit": 6,
                                                         "statuses": "open", "forecast_type": "binary"}),
                               headers={"User-Agent": "omen-ai/1.0", "Authorization": f"Token {tok}"}))
        except Exception as e:
            print(f"metaculus '{term}': FAIL {e}")
            continue
        for post in j.get("results", []):
            pid = post.get("id")
            if pid in seen:
                continue
            q = post.get("question") or {}
            prob = None
            try:
                agg = (q.get("aggregations") or {}).get("recency_weighted") or {}
                latest = agg.get("latest") or {}
                centers = latest.get("centers") or []
                prob = centers[0] if centers else latest.get("means", [None])[0]
            except Exception:
                prob = None
            if prob is None:
                prob = q.get("community_prediction") if isinstance(q.get("community_prediction"), (int, float)) else None
            n = post.get("nr_forecasters") or q.get("nr_forecasters")
            if prob is None:
                continue
            seen.add(pid)
            out.append({"theme": term, "title": post.get("title") or q.get("title"),
                        "url": f"https://www.metaculus.com/questions/{pid}/",
                        "prob": round(float(prob), 3), "forecasters": n})
    out.sort(key=lambda x: -(x["forecasters"] or 0))
    return {"enabled": True, "questions": out[:8]}


# ---------- Kalshi ----------
KALSHI_B = "https://api.elections.kalshi.com/trade-api/v2"


def _fnum(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def kalshi_mid(m):
    """(mid, spread) in probability from a Kalshi market, or (None, None).

    Kalshi's quote fields are *_dollars and already denominated in dollars
    (0.23 = 23c), not cents. A book quoted at the bounds (bid 0 / ask 1) is
    empty, not a coin flip, so it yields no price.
    """
    b, a = _fnum(m.get("yes_bid_dollars")), _fnum(m.get("yes_ask_dollars"))
    if b is None or a is None or b <= 0.0 or a >= 1.0 or a < b:
        return None, None
    return (b + a) / 2, a - b


def kalshi_price(m):
    """Mid where the book is two-sided, else the last print. Display only."""
    mid, _ = kalshi_mid(m)
    if mid is not None:
        return mid
    last = _fnum(m.get("last_price_dollars"))
    return last if last else None


def kalshi_ladder(markets, max_spread=KALSHI_MAX_SPREAD):
    """Strike ladder as a survival curve P(value > strike), cleaned.

    Drops one-sided and wide books, then enforces monotonicity: survival cannot
    increase with strike, so a higher print is a stale/thin quote, not news.
    """
    rows = []
    for m in markets:
        k = _fnum(m.get("floor_strike"))
        mid, spread = kalshi_mid(m)
        if k is None or mid is None or spread > max_spread:
            continue
        rows.append({"k": k, "p": mid, "spread": round(spread, 4)})
    rows.sort(key=lambda r: r["k"])
    last = 1.0
    for r in rows:
        r["p"] = round(min(r["p"], last), 4)
        last = r["p"]
    return rows


def implied_median(rows):
    """Strike where the survival curve crosses 50%, linearly interpolated.

    None when the crossing lies outside the quoted strikes — the median is then
    simply unknown, and inventing one from the edge of the ladder is the exact
    artifact this guards against.
    """
    for i in range(len(rows) - 1):
        k1, p1 = rows[i]["k"], rows[i]["p"]
        k2, p2 = rows[i + 1]["k"], rows[i + 1]["p"]
        if p1 >= 0.5 >= p2 and p1 != p2:
            return k1 + (p1 - 0.5) * (k2 - k1) / (p1 - p2)
    return None


def kalshi_markets(series_ticker):
    j = json.loads(get(KALSHI_B + f"/markets?series_ticker={series_ticker}&status=open&limit=200",
                       timeout=20))
    return j.get("markets") or []


def kalshi_events(series_ticker, status, limit=20):
    """Events of one series with their markets nested, one request."""
    j = json.loads(get(KALSHI_B + f"/events?series_ticker={series_ticker}&status={status}"
                       f"&with_nested_markets=true&limit={limit}", timeout=20))
    return j.get("events") or []


def _event_close(e):
    """An event's close timestamp (ISO string), from its latest-closing market."""
    return max(((m.get("close_time") or "") for m in (e.get("markets") or [])), default="")


def settled_print(events, kind):
    """The newest realized Ornn value among settled events, or None.

    A settled Kalshi GPU event carries the index value it resolved on as each market's
    expiration_value (a string: "2.83"). Every market of an event shares it. Some older
    events carry "No" or nothing there - those are skipped, never parsed as zero."""
    best = None
    for e in events:
        val = None
        for m in e.get("markets") or []:
            val = _fnum(m.get("expiration_value"))
            if val is not None:
                break
        close = _event_close(e)
        if val is None or not close:
            continue
        if best is None or close > best["close"]:
            best = {"value": val, "close": close, "kind": kind,
                    "period": e.get("sub_title") or e.get("title") or ""}
    return best


_MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"], start=1)}


def _event_month(e):
    """ISO month of a monthly event ("2026-11"), from its sub_title ("November 2026"),
    falling back to the month its markets close in, minus a day (they close on the 1st)."""
    # an explicit table, not strptime("%B"): month names there follow the runner's locale
    parts = (e.get("sub_title") or "").strip().split()
    if len(parts) == 2 and parts[0].lower() in _MONTHS and parts[1].isdigit():
        return f"{parts[1]}-{_MONTHS[parts[0].lower()]:02d}"
    try:
        close = _event_close(e)[:10]
        if not close:
            return None
        d = datetime.date.fromisoformat(close) - datetime.timedelta(days=1)
        return d.strftime("%Y-%m")
    except ValueError:
        return None


def forward_curve(events, horizon=KALSHI_GPU_HORIZON):
    """The front `horizon` monthly-average events, each priced where its ladder can carry
    a median. Ordered by close. A month whose book is one-sided or too wide keeps its row
    with implied None and the reason, so the panel can say which months were thin."""
    out = []
    for e in sorted(events, key=_event_close)[:horizon]:
        lad = kalshi_ladder(e.get("markets") or [])
        imp = implied_median(lad)
        out.append({"month": _event_month(e), "label": e.get("sub_title") or "",
                    "close": _event_close(e)[:10] or None, "strikes": len(lad),
                    "implied": round(imp, 4) if imp is not None else None,
                    "note": None if imp is not None else (
                        "book too thin to imply a median" if len(lad) < 3
                        else "median sits outside the quoted strikes")})
    return out


def kalshi_gpu(today=None):
    """GPU compute prices from Kalshi, the second venue on the same underlying.

    Per chip: the newest realized Ornn print Kalshi has settled on (a monthly average or
    a weekly print, dated and labelled - a reference, never a live spot), the nearest
    listed month whose monthly-average ladder can carry a median, and the front months
    of that curve. Each request is independent: a failed one leaves its field empty."""
    today = today or datetime.date.today()
    out = {"source": "Kalshi public API (settles on Ornn index)", "chips": []}
    for chip, cfg in KALSHI_GPU.items():
        row = {"chip": chip, "label": cfg["label"], "ref": None, "ref_date": None,
               "ref_kind": None, "ref_period": None, "ref_age_days": None,
               "implied": None, "implied_month": None, "implied_label": None,
               "strikes": 0, "expiry": None, "curve": [],
               "url": f"https://kalshi.com/markets/{cfg['monthly'].lower()}", "note": None}
        prints = []
        for series, kind in ((cfg["monthly"], "monthly average"), (cfg["weekly"], "weekly print")):
            try:
                p = settled_print(kalshi_events(series, "settled", limit=6), kind)
            except Exception:
                p = None
            if p:
                prints.append(p)
        if prints:
            p = max(prints, key=lambda x: x["close"])
            row.update({"ref": p["value"], "ref_date": p["close"][:10], "ref_kind": p["kind"],
                        "ref_period": p["period"]})
            try:
                row["ref_age_days"] = (today - datetime.date.fromisoformat(p["close"][:10])).days
            except ValueError:
                pass
        try:
            curve = forward_curve(kalshi_events(cfg["monthly"], "open", limit=24))
        except Exception:
            curve = []
        row["curve"] = curve
        priced = [c for c in curve if c["implied"] is not None]
        pick = priced[0] if priced else (curve[0] if curve else None)
        if pick:
            row["expiry"] = pick["close"]
            row["strikes"] = pick["strikes"]
            row["implied_month"], row["implied_label"] = pick["month"], pick["label"]
        if priced:
            row["implied"] = pick["implied"]
        elif curve:
            row["note"] = (f"no month in the next {len(curve)} has a book tight enough "
                           f"to imply a median")
        out["chips"].append(row)
    return out


def kalshi():
    out = {"authed": False, "note": "", "markets": []}
    for st, theme in KALSHI_SERIES.items():
        try:
            j = json.loads(get(KALSHI_B + f"/events?with_nested_markets=true&series_ticker={st}",
                               timeout=20))
        except Exception:
            continue
        for e in j.get("events", []):
            title = e.get("title", "")
            for m in e.get("markets", [])[:1]:
                out["markets"].append({
                    "theme": theme, "ticker": m.get("ticker"), "title": title,
                    "subtitle": m.get("yes_sub_title") or m.get("subtitle") or "",
                    "price": kalshi_price(m),
                    "volume": _fnum(m.get("volume_fp")),
                    "url": f"https://kalshi.com/markets/{st.lower()}",
                })
            break
    if any(x["price"] is not None for x in out["markets"]):
        out["authed"] = True
    else:
        out["note"] = "No live quotes on the tracked Kalshi series right now."
    return out


# ---------- Manifold ----------
def manifold():
    seen, out = set(), []
    for term in MANIFOLD_TERMS:
        try:
            j = json.loads(get("https://api.manifold.markets/v0/search-markets?"
                               + urllib.parse.urlencode({"term": term, "limit": 8, "sort": "liquidity"})))
        except Exception:
            continue
        for m in j:
            if (m.get("isResolved") or m.get("outcomeType") != "BINARY"
                    or m.get("token") != "MANA" or m["id"] in seen):
                continue
            if (m.get("uniqueBettorCount") or 0) < 15:
                continue
            seen.add(m["id"])
            out.append({"theme": term, "title": m["question"], "url": m["url"],
                        "price": round(m["probability"], 3),
                        "bettors": m.get("uniqueBettorCount"),
                        "closeTime": m.get("closeTime")})
    out.sort(key=lambda x: -(x["bettors"] or 0))
    return out[:8]


# ---------- SEC EDGAR Form 4 insider activity ----------
def parse_form4_xml(xml_text):
    """Return (sells_usd, buys_usd) for open-market S/P transactions in one Form 4."""
    sells = buys = 0.0
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return 0.0, 0.0
    for tx in root.iter("nonDerivativeTransaction"):
        code = tx.findtext("./transactionCoding/transactionCode")
        if code not in ("S", "P"):
            continue
        sh = tx.findtext("./transactionAmounts/transactionShares/value")
        px = tx.findtext("./transactionAmounts/transactionPricePerShare/value")
        try:
            usd = float(sh) * float(px)
        except (TypeError, ValueError):
            continue
        if code == "S":
            sells += usd
        else:
            buys += usd
    return sells, buys


def edgar_insiders(
    days: int = 90, cache_path: Path = Path(HERE) / "filings.json"
) -> dict:
    cache = json.loads(cache_path.read_text()) if cache_path.exists() else {}

    try:
        tickers = json.loads(
            get("https://www.sec.gov/files/company_tickers.json", headers=SEC_UA)
        )
    except Exception as e:
        print("edgar tickers: FAIL", e)
        return {}
    cik = {v["ticker"]: f"{v['cik_str']:010d}" for v in tickers.values()}
    cutoff = (datetime.date.today() - datetime.timedelta(days=days)).isoformat()
    out = {}
    for sym in INSIDER_TICKERS:
        if sym not in cik:
            continue
        try:
            sub = json.loads(
                get(
                    f"https://data.sec.gov/submissions/CIK{cik[sym]}.json",
                    headers=SEC_UA,
                )
            )
            r = sub["filings"]["recent"]
            accs = [
                (r["accessionNumber"][i], r["filingDate"][i], f)
                for i, f in enumerate(r["form"])
                if f in ("4", "4/A") and r["filingDate"][i] >= cutoff
            ]
            missing = []
            parsed = {}
            for acc, filed, form in accs:
                if acc in cache:
                    parsed[acc] = cache[acc]
                    continue
                acc_nodash = acc.replace("-", "")
                base = f"https://www.sec.gov/Archives/edgar/data/{int(cik[sym])}/{acc_nodash}"
                try:
                    idx = json.loads(
                        get(f"{base}/index.json", headers=SEC_UA, timeout=15)
                    )
                    xml_name = next(
                        (
                            it["name"]
                            for it in idx["directory"]["item"]
                            if it["name"].endswith(".xml")
                            and not it["name"].startswith("primary_doc")
                        ),
                        None,
                    ) or next(
                        (
                            it["name"]
                            for it in idx["directory"]["item"]
                            if it["name"].endswith(".xml")
                        ),
                        None,
                    )
                    if not xml_name:
                        raise ValueError("No Form 4 document")
                    time.sleep(0.15)
                    xml = get(f"{base}/{xml_name}", headers=SEC_UA, timeout=15)
                    root = ET.fromstring(xml)
                    if root.tag != "ownershipDocument":
                        raise ValueError("Invalid ownership document")
                    sells, buys = parse_form4_xml(xml)
                    record = {
                        "sells": sells,
                        "buys": buys,
                        "form": form,
                        "date": filed,
                        "owner": root.findtext(".//rptOwnerCik"),
                        "period": root.findtext("periodOfReport"),
                        "original": root.findtext("dateOfOriginalSubmission"),
                        "url": f"{base}/{xml_name}",
                    }
                    parsed[acc] = cache[acc] = record
                except Exception:
                    missing.append(acc)
                time.sleep(0.15)
            entries = {a: v for a, v in parsed.items() if v["form"] == "4"}
            unresolved = []
            for a, v in sorted(parsed.items(), key=lambda pair: pair[1]["date"]):
                if v["form"] != "4/A":
                    continue
                matches = [
                    key
                    for key, x in entries.items()
                    if v["owner"]
                    and v["period"]
                    and (x["date"], x["owner"], x["period"])
                    == (v["original"], v["owner"], v["period"])
                ]
                if len(matches) == 1 and v["sells"] + v["buys"] > 0:
                    entries[matches[0]] = dict(v, date=v["original"])
                else:
                    unresolved.append(a)
            sells = sum(v["sells"] for v in entries.values())
            buys = sum(v["buys"] for v in entries.values())
            out[sym] = {
                "window_days": days,
                "since": cutoff,
                "n_filings": len(accs),
                "n_parsed": len(entries),
                "missing": missing,
                "unresolved_amendments": unresolved,
                "sources": [v["url"] for v in entries.values()],
                "sells_usd": round(sells),
                "buys_usd": round(buys),
                "net_usd": round(buys - sells),
            }
            print(f"insiders {sym}: {len(accs)} filings, net ${out[sym]['net_usd']:,}")
        except Exception as e:
            print(f"insiders {sym}: FAIL {e}")
    reading.write(cache_path,{k:v for k,v in cache.items() if v["date"]>=cutoff})
    return out


# ---------- vast.ai realized H100 spot rent ----------
def gpu_spot(prev):
    q = json.dumps({"gpu_name": {"eq": "H100 SXM"}, "rentable": {"eq": True},
                    "type": "ask", "limit": 200, "order": [["dph_total", "asc"]]})
    j = json.loads(get("https://console.vast.ai/api/v0/bundles", data=q,
                       headers={**UA, "Content-Type": "application/json"}))
    per_gpu = sorted(o["dph_total"] / o["num_gpus"] for o in j.get("offers", [])
                     if o.get("num_gpus") and o.get("dph_total"))
    if not per_gpu:
        return None
    n = len(per_gpu)
    med = per_gpu[n // 2] if n % 2 else (per_gpu[n // 2 - 1] + per_gpu[n // 2]) / 2
    today = datetime.date.today().isoformat()
    hist = [h for h in (prev or {}).get("history", []) if h["date"] != today]
    hist.append({"date": today, "median": round(med, 3), "p10": round(per_gpu[n // 10], 3)})
    return {"source": "vast.ai H100 SXM asks", "date": today, "n_offers": n,
            "median_dph": round(med, 3), "min_dph": round(per_gpu[0], 3),
            "p10_dph": round(per_gpu[n // 10], 3), "history": hist[-365:]}


# ---------- server-side gauge (mirrors the dashboard; pred family = bubble only) ----------
# The calm→stress range every component is normalized against. This is a mirror of the
# `server: true` rows of GAUGE_REFS in omen/omen-common.js, which the two browser
# implementations (the monitor's live gauge and its 90-day reconstruction) and the
# published reference-range prose all read. test_gauge_refs.py parses that file and fails
# if a number here disagrees, or if either side gains or loses a component — so the ranges
# can be edited in one place and the copy is checked, never trusted.
GAUGE_REFS = {
    "pred_bubble": (0, 40),
    "opt_nvda_rr": (1, 10),
    "opt_soxx_rr": (4, 15),
    "vol_term": (0.82, 1.05),
    "vol_vxn": (18, 40),
    "vol_skew": (115, 160),
    "vol_vvix": (90, 130),
    "credit_hyg_dd": (0, 8),
    "credit_hyig_dd": (0, 6),
    "credit_hy_oas": (2.5, 5),
    "credit_ccc_oas": (8.5, 14),
    "equity_nvda_dd": (0, 50),
    "equity_soxx_dd": (0, 40),
}


def sc(x, ref):
    """Normalize x onto 0-100 against the named GAUGE_REFS range."""
    lo, hi = GAUGE_REFS[ref]
    if x is None:
        return None
    return max(0.0, min(100.0, (x - lo) / (hi - lo) * 100))


def drawdown(series):
    if not series:
        return None
    hi = max(p["c"] for p in series)
    return (series[-1]["c"] / hi - 1) * 100


def mean_or_none(vals):
    vals = [v for v in vals if v is not None]
    return sum(vals) / len(vals) if vals else None


def yes_quote(row: dict) -> float | None:
    bid, ask = _fnum(row.get("bestBid")), _fnum(row.get("bestAsk"))
    if bid is not None and ask is not None and 0 < bid <= ask < 1 and ask - bid <= 0.15:
        return (bid + ask) / 2
    try:
        last = float(json.loads(row.get("outcomePrices") or "[]")[0])
    except (ValueError, TypeError, IndexError, KeyError):
        return None
    return last if 0 <= last <= 1 else None


def poly_fetch(ids=None, asof=None):
    """One Gamma read for the configured basket. Returns (price, rows): `price` is
    {id: YES} for the open markets – the map every gauge, snapshot and alert function
    consumes – and `rows` is {id: Gamma row} for everything Gamma returned, which the
    coverage block reads end dates from. A market Gamma does not return at all is simply
    absent from both (delisted, or an id typo): coverage reports it as "missing"."""
    allids = ids or [i for v in POLY_IDS.values() for i in v]
    qs = "&".join("id=" + i for i in allids)
    arr = json.loads(get(f"https://gamma-api.polymarket.com/markets?{qs}&limit={len(allids)}"))
    rows, price = {}, {}
    today = asof or datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    for m in arr:
        mid = str(m["id"])
        rows[mid] = m
        if reading.qualify(m,today):
            continue
        value = yes_quote(m)
        if value is not None and mid in allids:
            price[mid] = value
    return price, rows


def poly_prices():
    return poly_fetch()[0]


def poly_read(asof=None):
    """The run's single Gamma read: the pair plus the side-indexes, in one request.

    Returns (price, price_all, rows). `price` is the pair only - the map the gauge, the
    regime, the snapshot (whose `comp` column records the pair's live members) and the
    alert consume, unchanged. `price_all` and `rows` add the China and Macro members, for
    the coverage watchdog alone. Fetching only the pair (as poly_fetch() alone did) made
    every side-index market read as "missing" and the watchdog warn on two healthy
    indexes (run of 2026-10-29 08:4x UTC)."""
    pair = [i for v in POLY_IDS.values() for i in v]
    side = [m["id"] for s in SIDE_INDEXES for m in constituents_at(asof, s)]
    price_all, rows = poly_fetch(pair + [i for i in side if i not in set(pair)], asof=asof)
    keep = set(pair)
    return {i: p for i, p in price_all.items() if i in keep}, price_all, rows


# ---------- basket coverage: the expiry watchdog ----------
def build_coverage(rows, price, asof=None, doc=None, floor=None, horizon_days=None):
    """What the pair is actually standing on today. Per side: configured members of the
    vintage, how many are live, how many end inside the horizon, and whether the side is
    below the roll floor. Plus the cliff – the end date the most live markets share – and
    the vintage that is written down to follow. Warnings are prose, one per condition, so
    the run log, the alert and the page can all say the same sentence."""
    doc = doc or CONSTITUENTS_DOC
    today = asof or datetime.date.today().isoformat()
    floor = ROLL_FLOOR if floor is None else floor
    horizon_days = COVERAGE_HORIZON_DAYS if horizon_days is None else horizon_days
    d0 = datetime.date.fromisoformat(today)
    out = {"asof": today, "floor": floor, "horizon_days": horizon_days,
           "sides": {}, "markets": [], "next_cliff": None, "upcoming": [], "proposed": 0,
           "warnings": []}
    by_end = {}
    for side in VERDICT_SIDES + SIDE_INDEXES:
        members = constituents_at(today, side, doc)
        live = expiring = 0
        side_end = {}
        for m in members:
            g = rows.get(m["id"])
            status = "missing" if g is None else ("live" if m["id"] in price else "closed")
            if status=="closed" and not g.get("closed"):
                status=reading.qualify(g,today) or "invalid"
            end = ((g or {}).get("endDate") or "")[:10] or None
            days = None
            if end:
                try:
                    days = (datetime.date.fromisoformat(end) - d0).days
                except ValueError:
                    end, days = None, None
            out["markets"].append({"id": m["id"], "label": m["label"], "side": side,
                                   "theme": m.get("theme"), "status": status,
                                   "end": end, "days_left": days})
            if status == "live":
                live += 1
                if end:
                    side_end[end] = side_end.get(end, 0) + 1
                    if side in VERDICT_SIDES:
                        by_end[end] = by_end.get(end, 0) + 1
                if days is not None and days <= horizon_days:
                    expiring += 1
        out["sides"][side] = {"configured": len(members), "live": live,
                              "expiring": expiring, "rolling": live < floor,
                              "cliff": _cliff(side_end, d0)}
    # the headline cliff is the verdict pair's; each side carries its own as well
    out["next_cliff"] = _cliff(by_end, d0)
    out["upcoming"] = [{"id": m["id"], "label": m["label"], "side": m["side"], "from": m["from"]}
                       for m in doc["markets"]
                       if not m.get("proposed") and m["from"] > today and m["side"] in ("bull", "bear")]
    out["proposed"] = sum(1 for m in doc["markets"] if m.get("proposed"))
    out["warnings"] = coverage_warnings(out)
    return out


def _cliff(by_end, d0):
    """The end date the most live markets share (earliest on ties), or None."""
    if not by_end:
        return None
    cliff = max(sorted(by_end), key=lambda e: by_end[e])
    return {"date": cliff, "count": by_end[cliff],
            "days_left": (datetime.date.fromisoformat(cliff) - d0).days}


def coverage_warnings(cov):
    """The two conditions worth a human's attention, as sentences. Rolling (a side under
    the floor) is the louder one; half a side expiring inside the horizon is the earlier
    one. A side with nothing live at all is rolling, not merely expiring."""
    w = []
    for side, s in cov["sides"].items():
        cliff = s.get("cliff") or {}
        if s["rolling"]:
            consequence = ("the verdict's direction axis is rolling" if side in VERDICT_SIDES
                           else f"the {side} side-index is reading too few markets to be an index")
            w.append(f"{side}: {s['live']} live market(s), below the floor of {cov['floor']} "
                     f"- {consequence}")
        elif s["live"] and 2 * s["expiring"] >= s["live"]:
            tail = f" (cliff {cliff['date']}, {cliff['days_left']}d)" if cliff else ""
            w.append(f"{side}: {s['expiring']} of {s['live']} live markets expire within "
                     f"{cov['horizon_days']} days{tail}")
    return w


def chain_levels(prev_chain, prev_price, price, ids_by_side=None):
    """Chain-linked Bull / Bear levels, carried run to run in market-data.json.

    The raw level is the equal-weight mean of whatever is live, so it jumps whenever the
    membership changes - a resolution, a delisting, and above all the vintage roll. The
    chained level moves only by the markets BOTH runs priced: L = L_prev + (mean over the
    common set now - mean over the common set then), anchored to raw on the first run
    (or after a gap with no previous prices). With no overlap at all it falls back to the
    raw move, as the monitor's chainedSeries does. Units are the raw level's (0-100)."""
    ids_by_side = ids_by_side or POLY_IDS
    out = {}
    for side, ids in ids_by_side.items():
        now = [price[i] for i in ids if i in price]
        raw = sum(now) / len(now) * 100 if now else None
        prev_level = (prev_chain or {}).get(side)
        if raw is None or prev_level is None or not prev_price:
            out[side] = round(raw, 4) if raw is not None else None
            continue
        common = [i for i in ids if i in price and i in prev_price]
        if common:
            step = (sum(price[i] for i in common) - sum(prev_price[i] for i in common)) / len(common) * 100
        else:
            was = [prev_price[i] for i in ids if i in prev_price]
            step = raw - sum(was) / len(was) * 100 if was else 0.0
        out[side] = round(prev_level + step, 4)
    return out


def compute_gauge(data, price):
    bubble = price.get(BUBBLE_ID)
    nrr = (data.get("skew", {}).get("NVDA") or {}).get("rr")
    srr = (data.get("skew", {}).get("SOXX") or {}).get("rr")
    fam = {
        "pred": mean_or_none([sc(bubble * 100 if bubble is not None else None, "pred_bubble")]),
        "opt": mean_or_none([sc(nrr * 100 if nrr is not None else None, "opt_nvda_rr"),
                             sc(srr * 100 if srr is not None else None, "opt_soxx_rr")]),
    }
    V = data.get("vol", {})
    ts = (V["VIX"]["last"] / V["VIX3M"]["last"]) if V.get("VIX") and V.get("VIX3M") else None
    fam["vol"] = mean_or_none([sc(ts, "vol_term"),
                               sc((V.get("VXN") or {}).get("last"), "vol_vxn"),
                               sc((V.get("SKEW") or {}).get("last"), "vol_skew"),
                               sc((V.get("VVIX") or {}).get("last"), "vol_vvix")])
    C, F = data.get("credit", {}), data.get("fred", {})
    hyig = None
    if C.get("HYG") and C.get("LQD"):
        # Join on the trading date, not on array position. Both series are carried forward
        # independently when a fetch fails, so one can be a session (or a whole run) behind
        # the other; zip() then paired Monday's HYG against Friday's LQD and read the step
        # as a move in the HY/IG ratio. Extra dates on either side are dropped, not guessed.
        lqd = {q["d"]: q["c"] for q in C["LQD"]}
        r = [p["c"] / lqd[p["d"]] for p in C["HYG"] if p["d"] in lqd and lqd[p["d"]]]
        if r:
            hyig = (r[-1] / max(r) - 1) * 100
    hyg_dd = drawdown(C.get("HYG"))
    oas = (F.get("HY_OAS") or {}).get("last")
    ccc = (F.get("CCC_OAS") or {}).get("last")
    fam["credit"] = mean_or_none([sc(-hyg_dd if hyg_dd is not None else None, "credit_hyg_dd"),
                                  sc(-hyig if hyig is not None else None, "credit_hyig_dd"),
                                  sc(oas, "credit_hy_oas"), sc(ccc, "credit_ccc_oas")])
    E = data.get("equity", {})
    ndd = drawdown(E.get("NVDA")) if E.get("NVDA") else None
    sdd = drawdown(E.get("SOXX")) if E.get("SOXX") else None
    fam["equity"] = mean_or_none([sc(-ndd if ndd is not None else None, "equity_nvda_dd"),
                                  sc(-sdd if sdd is not None else None, "equity_soxx_dd")])
    score = mean_or_none(list(fam.values()))
    return score, fam


def gauge_groups(fam):
    """Split the five families into ex-ante vs coincident sub-scores.
    Leading = priced before the fact (prediction markets, options skew, credit);
    Confirming = moves with or after prices (vol complex, equity drawdown)."""
    lead = mean_or_none([fam.get("pred"), fam.get("opt"), fam.get("credit")])
    conf = mean_or_none([fam.get("vol"), fam.get("equity")])
    return lead, conf


def compute_regime(gauge, price):
    bubble = (price.get(BUBBLE_ID) or 0) * 100
    # deliberately the MKT sleeve, not the Bear composite: these bands are calibrated to
    # priced *crash* risk, and MKT is the old crash basket unchanged. Reading the
    # composite here would let regulatory odds trip a crash regime.
    level = sleeve_level(price, "mkt") or 0
    # Stressed requires a broad or confirmed metric — the blended gauge (mean of all
    # families) or the crash basket average. A single market (the bubble-burst market
    # included) can raise Elevated but never trips red on its own, so an escalation alert
    # can't fire on one market spiking. Matches the two pages' regime rules.
    if (gauge is not None and gauge >= 55) or level >= 40:
        return "stressed"
    if (gauge is not None and gauge >= 35) or level >= 25 or bubble >= 15:
        return "elevated"
    return "calm"


# ---------- snapshots ----------
# `crash`/`reg` are kept past the Bear merge: they are exactly the MKT/GOV sleeve reads,
# so the stored series stays comparable across the merge date and `bear` can be
# backfilled from them for the rows that predate the column.
# `bull_chain` / `bear_chain` are the chain-linked levels (chain_levels above), written
# from 2026-10-22; earlier rows carry an empty cell and the pages fall back to the raw
# pair share for them. `comp` stays last: it is an unquoted comma list, and the reader
# splits each line on at most len(header)-1 commas.
SNAP_HEADER = ["date", "bull", "bull_n", "bear", "bear_n", "crash", "crash_n", "reg", "reg_n",
               "gauge", "lead", "conf", "bull_chain", "bear_chain", "comp"]


def snapshot_row(price):
    """One snapshot row: Bear as the flat 9-market union, sleeves alongside it."""
    row = {"date": reading.iso()[:10]}
    for side, ids in POLY_IDS.items():
        lvl = index_level(price, side)
        row[side] = round(lvl, 2) if lvl is not None else ""
        row[side + "_n"] = len([i for i in ids if i in price])
    for sleeve, col in (("mkt", "crash"), ("gov", "reg")):
        lvl = sleeve_level(price, sleeve)
        row[col] = round(lvl, 2) if lvl is not None else ""
        row[col + "_n"] = len([i for i in BEAR_SLEEVES[sleeve] if i in price])
    return row


def backfill_bear(d):
    """Bear for a pre-merge row: the flat union rebuilt from the two sleeve levels.
    Counts are the live membership at that timestamp, so this is the same equal-weight
    mean the composite computes now – the merge introduces no splice step."""
    if d.get("bear") or not (d.get("crash") and d.get("reg")):
        return d.get("bear", "")
    try:
        cn, rn = int(d["crash_n"]), int(d["reg_n"])
        if cn + rn == 0:
            return ""
        return round((cn * float(d["crash"]) + rn * float(d["reg"])) / (cn + rn), 2)
    except (ValueError, KeyError):
        return ""


def append_snapshot(data=None, price=None):
    """Append today's snapshot row. `price` is the run's single Polymarket read, threaded in
    from build() so the stored gauge matches the one embedded in market-data.json; it is
    fetched here only when called standalone."""
    if price is None:
        try:
            price = poly_prices()
        except Exception as e:
            print("  snapshot skipped:", e)
            return
    row = snapshot_row(price)
    if data and data.get("updated"):
        row["date"]=data["updated"][:10]
    gauge = lead = conf = ""
    if data:
        g, fam = compute_gauge(data, price)
        gauge = round(g, 1) if g is not None else ""
        gl, gc = gauge_groups(fam)
        lead = round(gl, 1) if gl is not None else ""
        conf = round(gc, 1) if gc is not None else ""
    row["gauge"] = gauge
    row["lead"] = lead
    row["conf"] = conf
    chain = ((data or {}).get("poly") or {}).get("chain") or {}
    row["bull_chain"] = chain.get("bull") if chain.get("bull") is not None else ""
    row["bear_chain"] = chain.get("bear") if chain.get("bear") is not None else ""
    row["comp"] = ",".join(sorted(price.keys()))
    existing = {}
    if os.path.exists(SNAP):
        with open(SNAP) as f:
            lines = f.read().strip().split("\n")
        old_header = lines[0].split(",") if lines else []
        for line in lines[1:]:
            parts = line.split(",", len(old_header) - 1)
            if parts and parts[0]:
                d = dict(zip(old_header, parts))
                d["bear"] = backfill_bear(d)
                if d["bear"] != "" and not d.get("bear_n"):
                    d["bear_n"] = int(d.get("crash_n") or 0) + int(d.get("reg_n") or 0)
                existing[parts[0]] = ",".join(str(d.get(h, "")) for h in SNAP_HEADER)
    existing[row["date"]] = ",".join(str(row[h]) for h in SNAP_HEADER)
    with open(SNAP, "w") as f:
        f.write(",".join(SNAP_HEADER) + "\n")
        for d in sorted(existing):
            f.write(existing[d] + "\n")
    print(f"  snapshot: bull {row['bull']} bear {row['bear']} "
          f"(mkt {row['crash']} · gov {row['reg']}) gauge {gauge} -> {SNAP}")


# ---------- CFTC Commitments of Traders (speculator positioning) ----------
def _inty(x):
    """Socrata returns numbers as strings (sometimes decimals); coerce or None."""
    try:
        return int(float(x))
    except (TypeError, ValueError):
        return None


def pctile_rank(vals, x):
    """Percentile of x within vals, 0..100, counting values <= x (ties as below)."""
    if not vals:
        return None
    return round(100.0 * sum(v <= x for v in vals) / len(vals), 1)


def zscore(vals, x):
    """Standard score of x against the sample. None below 2 points; 0 at zero
    variance (a flat series has no scale, not an infinite one)."""
    n = len(vals)
    if n < 2:
        return None
    m = sum(vals) / n
    sd = math.sqrt(sum((v - m) ** 2 for v in vals) / n)
    return 0.0 if sd == 0 else round((x - m) / sd, 2)


def cot_reduce(label, venue, rows):
    """Socrata COT rows (any order) -> non-commercial net positioning + percentile.

    net = noncomm long - noncomm short, reported as a share of open interest so
    contracts of different size compare on one axis. Percentile and z-score locate
    the latest week's net%OI inside the returned ~3y window. Rows missing a leg or
    with zero open interest are dropped rather than guessed."""
    hist = []
    for r in rows:
        oi = _inty(r.get("open_interest_all"))
        lng = _inty(r.get("noncomm_positions_long_all"))
        sht = _inty(r.get("noncomm_positions_short_all"))
        date = (r.get("report_date_as_yyyy_mm_dd") or "")[:10]
        if not date or oi is None or lng is None or sht is None or oi <= 0:
            continue
        net = lng - sht
        hist.append({"date": date, "net": net, "net_pct_oi": round(100.0 * net / oi, 2)})
    if not hist:
        return None
    hist.sort(key=lambda h: h["date"])            # oldest -> newest
    latest = hist[-1]
    vals = [h["net_pct_oi"] for h in hist]
    return {"label": label, "venue": venue, "date": latest["date"],
            "net": latest["net"], "net_pct_oi": latest["net_pct_oi"],
            "pctile": pctile_rank(vals, latest["net_pct_oi"]),
            "z": zscore(vals, latest["net_pct_oi"]), "n_weeks": len(hist),
            "history": [{"d": h["date"], "v": h["net_pct_oi"]} for h in hist[-104:]]}


def cot_fetch(code, weeks=COT_WEEKS):
    q = urllib.parse.urlencode({
        "$select": "report_date_as_yyyy_mm_dd,open_interest_all,"
                   "noncomm_positions_long_all,noncomm_positions_short_all",
        "$where": f"cftc_contract_market_code='{code}'",
        "$order": "report_date_as_yyyy_mm_dd DESC", "$limit": str(weeks)})
    return json.loads(get(COT_URL + "?" + q, timeout=30))


def cot():
    out = {"source": "CFTC Commitments of Traders — legacy futures-only, weekly "
                     "(Tue positions, Fri release)", "contracts": []}
    for key, cfg in COT_CONTRACTS.items():
        try:
            red = cot_reduce(cfg["label"], cfg["venue"], cot_fetch(cfg["code"]))
        except Exception as e:
            print(f"  cot {key}: FAIL {e}")
            continue
        if red:
            red["key"] = key
            out["contracts"].append(red)
    return out if out["contracts"] else None


# ---------- FINRA short interest (single-name short crowding, via api.nasdaq.com) ----------
def si_num(x):
    """'80,963,200' / '$12.30' -> float; None on junk or empty."""
    if x is None:
        return None
    try:
        return float(str(x).replace(",", "").replace("$", ""))
    except ValueError:
        return None


def short_interest_reduce(sym, rows):
    """api.nasdaq.com short-interest rows (newest settlement first) -> latest short
    interest and days-to-cover, the change since the prior settlement, and a short
    trend history. Days-to-cover = shares short / avg daily volume: how many normal
    sessions it would take to buy the short back — squeeze fuel and the depth of
    bearish conviction in one number. Rows without a date or a level are dropped."""
    hist = []
    for r in rows:
        si = si_num(r.get("interest"))
        date = r.get("settlementDate")
        if si is None or not date:
            continue
        hist.append({"date": date, "si": si, "dtc": si_num(r.get("daysToCover"))})
    if not hist:
        return None
    latest, prev = hist[0], (hist[1] if len(hist) > 1 else None)
    chg = (latest["si"] / prev["si"] - 1) * 100 if prev and prev["si"] else None
    return {"sym": sym, "date": latest["date"], "si": latest["si"], "dtc": latest["dtc"],
            "chg_pct": round(chg, 1) if chg is not None else None,
            "history": [{"d": h["date"], "si": h["si"], "dtc": h["dtc"]} for h in hist[:13]][::-1]}


def short_interest():
    out = {"source": "FINRA consolidated short interest (bi-monthly), via api.nasdaq.com",
           "names": []}
    for sym in SHORT_INTEREST:
        try:
            j = nasdaq_get(NASDAQ_SI_URL.format(sym=sym))
            rows = ((j.get("data") or {}).get("shortInterestTable") or {}).get("rows") or []
            red = short_interest_reduce(sym, rows)
        except Exception as e:
            print(f"  short_interest {sym}: FAIL {e}")
            continue
        if red:
            out["names"].append(red)
    if not out["names"]:
        return None
    out["asof"] = out["names"][0]["date"]     # settlements align across names
    return out


# ---------- alerting ----------
def send_alert(title, body):
    tok, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    sent = False
    if tok and chat:
        try:
            # retries=0: this is a POST, and a timeout after delivery would double-send.
            # A genuinely failed push is reported below rather than retried blind.
            get(f"https://api.telegram.org/bot{tok}/sendMessage",
                data=urllib.parse.urlencode({"chat_id": chat, "text": f"{title}\n{body}"}),
                retries=0)
            sent = True
        except Exception as e:
            print("telegram alert failed:", e)
    topic = os.environ.get("NTFY_TOPIC")
    if topic:
        try:
            req = urllib.request.Request(f"https://ntfy.sh/{topic}", data=body.encode(),
                                         headers={"Title": title, "Priority": "high"})
            urllib.request.urlopen(req, timeout=15).read()
            sent = True
        except Exception as e:
            print("ntfy alert failed:", e)
    if not sent:
        print("alert (no channel configured):", title, "|", body)


def check_alert(data, price=None):
    """Escalation check on the same prices the stored gauge was built from (see build())."""
    if price is None:
        try:
            price = poly_prices()
        except Exception as e:
            print("alert skipped:", e)
            return
    sg=data["server_gauge"]
    gauge,regime=sg["score"],sg["regime"]
    prev = {}
    if os.path.exists(ALERT_STATE):
        try:
            prev = json.load(open(ALERT_STATE))
        except Exception:
            prev = {}
    rank = {"calm": 0, "elevated": 1, "stressed": 2}
    if rank[regime] > rank.get(prev.get("regime", "calm"), 0):
        gtxt = f"{gauge:.0f}" if gauge is not None else "?"
        key=sg["at"].replace("-","").replace(":","")
        send_alert(f"AI Crash Monitor: regime -> {regime.upper()}",
                   f"Gauge {gtxt}/100 · {data['reading']['verdict']} · "
                   f"https://aititsup.com/?edition={key}")
    # Basket coverage: alert when the warning set changes, not on every run that repeats
    # it - a cliff is a standing condition, and a 30-minute cron would otherwise page 48
    # times a day. Clearing (the set becomes empty) is not alerted; the next run's silence
    # is the all-clear.
    warnings = (data.get("coverage") or {}).get("warnings") or []
    if warnings and warnings != prev.get("coverage_warnings"):
        send_alert("AI Crash Monitor: basket coverage", "\n".join(warnings))
    # The stamp is written as naive-UTC + "Z", the format alert-state.json has always used
    # and the pages parse. now(timezone.utc) is the non-deprecated read; dropping tzinfo
    # again before isoformat() keeps the trailing "Z" rather than emitting "+00:00".
    at = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None).isoformat() + "Z"
    json.dump({"regime": regime, "gauge": gauge, "at": at, "coverage_warnings": warnings},
              open(ALERT_STATE, "w"))
    print(f"regime: {regime} (gauge {gauge and round(gauge, 1)})")


# ---------- build ----------
# One failure policy for every panel. These used to differ: caps/cot/short_interest fell back
# to the previous run, everything else silently dropped its key. That is not cosmetic —
# compute_gauge reads data["equity"], ["vol"], ["skew"], ["credit"] and ["fred"] directly, so a
# dropped key removes a whole family from the blended mean, moves the headline score, and can
# escalate or suppress an alert on nothing worse than a transient Yahoo blip. Carrying the last
# good value keeps the gauge on a constant basis until the source recovers, and the staleness
# stays visible because every panel carries its own asof/date.
def carry(data, prev, key, e):
    """Log a panel failure, then fall back to the previous run's value. True if carried."""
    print(f"{key}: FAIL {e}")
    old = prev.get(key)
    if old is None:
        return False
    data[key] = old
    print(f"{key}: carried previous value")
    return True


def carry_sub(data, prev, section, key, e=None):
    """Same, for the per-symbol sections (equity/vol/credit/fred/skew/term/tail)."""
    if e is not None:
        print(f"{section} {key}: FAIL {e}")
    old = (prev.get(section) or {}).get(key)
    if old is None:
        return False
    data[section][key] = old
    print(f"{section} {key}: carried previous value")
    return True


def research(prev: dict) -> dict:
    stamp=reading.iso()
    data={"updated":stamp, "tail":{}, "equity":{}, "credit":{}, "fred":{}}
    tasks = {("equity",s):(yahoo_series,s) for s in EQUITY+POWER_PROXY if s not in SKEW_SYMS+BENCH}
    tasks.update({("credit",s):(yahoo_series,s) for s in CREDIT[2:]})
    tasks.update({("fred",name):(fred_series,sid) for sid,name in FRED.items() if name not in ("HY_OAS","CCC_OAS")})
    for (part,sym),result in parallel(tasks):
        if not result:
            carry_sub(data,prev,part,sym)
        else:
            data[part][sym]=fred_payload(result) if part=="fred" else result
    for sym in SKEW_SYMS:
        try:
            spot,far=nasdaq_options(sym,*TAIL_WINDOW)
            tail=options_tail(sym,spot,far,prev.get("tail",{}).get(sym))
            if not tail:
                raise ValueError("no option tail")
            data["tail"][sym]=tail
        except Exception as e:
            carry_sub(data,prev,"tail",sym,e)

    # market caps for the stack-comparison card (ETFs have no cap; skip the benchmarks)
    cap_syms = [s for s in EQUITY if s not in ("SOXX", "SPY")]
    try:
        caps = nasdaq_caps(cap_syms)
        data["caps"] = {"asof": data["updated"], "by": caps}
        print(f"caps: {len(caps)}/{len(cap_syms)} names (NVDA ${caps.get('NVDA', {}).get('cap', 0) / 1e12:.2f}T)")
        missing = sorted(set(cap_syms) - set(caps))
        if missing:
            print(f"caps missing: {missing}")
    except Exception as e:
        carry(data, prev, "caps", e)   # last good snapshot, original asof intact

    try:
        data["kalshi"] = kalshi()
        print(f"kalshi: {len(data['kalshi']['markets'])} markets, authed={data['kalshi']['authed']}")
    except Exception as e:
        if not carry(data, prev, "kalshi", e):
            data["kalshi"] = {"authed": False, "markets": [], "note": str(e)}

    try:
        data["kalshi_gpu"] = kalshi_gpu()
        for c in data["kalshi_gpu"]["chips"]:
            imp = f"${c['implied']:.2f}" if c["implied"] is not None else "n/a"
            print(f"kalshi_gpu {c['chip']}: ref ${c['ref']} ({c['ref_kind']}, {c['ref_date']}) "
                  f"{c['implied_label'] or 'front month'} avg {imp}, {c['strikes']} usable strikes"
                  + (f" - {c['note']}" if c["note"] else ""))
    except Exception as e:
        carry(data, prev, "kalshi_gpu", e)

    try:
        data["manifold"] = manifold()
        print(f"manifold: {len(data['manifold'])} markets")
    except Exception as e:
        carry(data, prev, "manifold", e)

    try:
        data["metaculus"] = metaculus()
        print(f"metaculus: {len(data['metaculus']['questions'])} questions, enabled={data['metaculus']['enabled']}")
    except Exception as e:
        carry(data, prev, "metaculus", e)

    try:
        data["fundamentals"] = fundamentals()
        if data["fundamentals"]:
            f = data["fundamentals"]
            print(f"fundamentals: {len(f['quarters'])} quarters, latest capex ${f['capex_b'][-1]}B")
    except Exception as e:
        carry(data, prev, "fundamentals", e)

    try:
        data["issuance"] = issuance()
        if data["issuance"]:
            t = data["issuance"]["totals"]
            print(f"issuance: debt ${t['debt_ttm_b']}B, equity ${t['equity_ttm_b']}B TTM")
    except Exception as e:
        carry(data, prev, "issuance", e)

    try:
        data["backlog"] = backlog()
        if data["backlog"]:
            b = data["backlog"]
            print(f"backlog: {len(b['names'])} filers, ${b['total_latest_b']:.0f}B combined")
    except Exception as e:
        carry(data, prev, "backlog", e)

    try:
        gdp = (data["fred"].get("GDP") or {}).get("series")
        data["macro"] = macro_capex_gdp(data.get("fundamentals"), gdp)
        if data["macro"]:
            m = data["macro"]
            print(f"macro: capex {m['pct_gdp'][-1]}% of GDP, {m['growth_share'][-1]}% of GDP growth ({m['quarters'][-1]})")
    except Exception as e:
        carry(data, prev, "macro", e)

    try:
        data["gpu"] = gpu_spot(prev.get("gpu"))
        if data["gpu"]:
            print(f"gpu: H100 median ${data['gpu']['median_dph']}/hr ({data['gpu']['n_offers']} offers)")
    except Exception as e:
        carry(data, prev, "gpu", e)

    try:
        data["valuation"] = nvda_valuation() or prev.get("valuation")
        if data.get("valuation"):
            v = data["valuation"]
            print(f"valuation: NVDA trailing P/E {v['pe_ttm']} = p{v['pct_10y']} "
                  f"of 10y ({v['n_months']} months, EPS ttm {v['eps_ttm']})")
    except Exception as e:
        carry(data, prev, "valuation", e)

    try:
        data["insiders"] = edgar_insiders()
        data["missing_filings"]=sorted(set(INSIDER_TICKERS)-set(data["insiders"]))
    except Exception as e:
        carry(data, prev, "insiders", e)

    try:
        data["cot"] = cot() or prev.get("cot")
        if data.get("cot"):
            for c in data["cot"]["contracts"]:
                print(f"cot {c['key']}: net {c['net']:+d} ({c['net_pct_oi']:+.1f}% OI) "
                      f"pctile {c['pctile']} z {c['z']} [{c['n_weeks']}w]")
    except Exception as e:
        carry(data, prev, "cot", e)

    try:
        data["short_interest"] = short_interest() or prev.get("short_interest")
        if data.get("short_interest"):
            for n in data["short_interest"]["names"]:
                print(f"short_interest {n['sym']}: {n['si'] / 1e6:.0f}M sh "
                      f"dtc {n['dtc']} chg {n['chg_pct']}% ({n['date']})")
    except Exception as e:
        carry(data, prev, "short_interest", e)

    for key in ("gpu","fundamentals","cot","short_interest","insiders"):
        if not data.get(key) and prev.get(key): data[key]=prev[key]
    data["research_at"]=data.pop("updated")
    reading.research_quality(data,prev,stamp)
    return data


def parallel(tasks: dict):
    with ThreadPoolExecutor(max_workers=10) as pool:
        pending = {pool.submit(fn, *args): k for k, (fn, *args) in tasks.items()}
        for future in as_completed(pending):
            k = pending[future]
            try:
                value = future.result()
            except Exception as error:
                print(k, "unavailable", error)
                value = None
            yield k, value


def fred_payload(s: list[dict]) -> dict:
    return {"last": s[-1]["c"], "last_date": s[-1]["d"], "series": s}


def near_options(sym: str) -> tuple:
    return skew_and_term(sym, *nasdaq_options(sym, *SKEW_WINDOW))


def merge_research(data: dict, extra: dict) -> None:
    for name, meta in extra.get("research_quality", {}).items():
        if meta["state"] == "expired":
            data.pop(name, None)
    for name, value in extra.items():
        if name in ("equity", "credit", "fred"):
            data.setdefault(name, {}).update(value)
        elif name not in (
            "updated",
            "reading",
            "server_gauge",
            "poly",
            "quality",
            "coverage",
        ):
            data[name] = value


def build(core: bool = False) -> tuple[dict, dict]:
    global _fast, POLY_IDS, BEAR_SLEEVES, BUBBLE_ID
    prev = json.loads(Path(OUT).read_text()) if Path(OUT).exists() else {}
    stamp = reading.iso()
    day = stamp[:10]
    POLY_IDS, BEAR_SLEEVES, BUBBLE_ID = (
        poly_ids_at(day),
        bear_sleeves_at(day),
        bubble_id_at(day),
    )
    data = {
        **prev,
        "updated": stamp,
        "updated_date": day,
        "basket": BASKET,
        "bench": "SPY",
        "quality": {},
    }
    data["research_quality"] = dict(prev.get("research_quality", {}))
    for k in ("equity", "vol", "credit", "fred", "term", "skew"):
        data[k] = dict(prev.get(k, {}))
    if not core:
        merge_research(data, research(prev))
    tasks = {("equity", s): (yahoo_series, s) for s in SKEW_SYMS + BENCH}
    tasks.update({("vol", k): (yahoo_series, s, "3mo") for s, k in VOL.items()})
    tasks.update({("credit", s): (yahoo_series, s) for s in CREDIT[:2]})
    tasks.update(
        {
            ("fred", k): (fred_series, s)
            for s, k in FRED.items()
            if k in ("HY_OAS", "CCC_OAS")
        }
    )
    tasks.update({("skew", s): (near_options, s) for s in SKEW_SYMS})
    tasks["poly", "gamma"] = (poly_read, day)
    _fast = core
    try:
        results = dict(parallel(tasks))
    finally:
        _fast = False
    poly = results.pop(("poly", "gamma"))
    expected = {mid for side in POLY_IDS.values() for mid in side}
    confirmed_closure = bool(poly and expected) and all(
        mid in poly[2] and reading.qualify(poly[2][mid], day) in ("closed", "expired")
        for mid in expected
    )
    if not poly or (not poly[0] and not confirmed_closure):
        raise RuntimeError(
            "No usable prediction-market quotes, preserving prior publication"
        )
    price, all_prices, rows = poly
    for (part, sym), value in results.items():
        if part == "skew":
            sk, term = value or (None, None)
            for kind, entry, keys in (
                ("skew", sk, ("rr", "atm")),
                ("term", term, ("ratio",)),
            ):
                if entry:
                    hist = (prev.get(kind, {}).get(sym) or {}).get("history", [])
                    entry["history"] = (
                        [h for h in hist if h["date"] != entry["date"]]
                        + [{k: entry[k] for k in ("date", *keys)}]
                    )[-120:]
                    data[kind][sym] = entry
            value = sk
        elif value:
            if part == "vol":
                value = {"last": value[-1]["c"], "series": value}
            if part == "fred":
                value = fred_payload(value)
            data[part][sym] = value
        key = f"{part}.{sym}"
        meta = reading.source(part, sym, data[part].get(sym), stamp, prev, bool(value))
        data["quality"][key] = meta
        if meta["state"] in ("expired", "missing"):
            data[part].pop(sym, None)
            if part == "skew":
                data["term"].pop(sym, None)
    completed = reading.iso()
    data["coverage"] = build_coverage(rows, all_prices, asof=day)
    for warning in data["coverage"]["warnings"]:
        print("::warning title=OMEN basket coverage::" + warning)
    old = prev.get("poly") or {}
    data["poly"] = {
        "at": completed,
        "price": price,
        "all": all_prices,
        "chain": chain_levels(old.get("chain"), old.get("price"), price),
        "quotes": {
            mid: reading.quote(row, all_prices[mid])
            for mid, row in rows.items()
            if mid in all_prices
        },
    }
    score, fam = compute_gauge(data, price)
    if score is None or sum(x is not None for x in fam.values()) < 2:
        raise RuntimeError("Insufficient stress coverage, preserving prior publication")
    lead, conf = gauge_groups(fam)
    rnd = lambda v: round(v, 1) if v is not None else None
    gauge = {
        "score": rnd(score),
        "lead": rnd(lead),
        "conf": rnd(conf),
        "fam": {k: rnd(v) for k, v in fam.items()},
        "regime": compute_regime(rnd(score), price),
        "bubble": price.get(BUBBLE_ID),
        "crash_level": sleeve_level(price, "mkt"),
        "at": completed,
    }
    data["server_gauge"] = gauge
    result = reading.evaluate(constituents_at(day), price, gauge, ROLL_FLOOR)
    result.update(
        at=completed,
        started=stamp,
        cliff=data["coverage"]["next_cliff"],
        scheduled=os.environ.get("OMEN_SCHEDULED") or stamp,
    )
    result["oldestQuote"] = min(
        (
            q["asof"]
            for q in data["poly"]["quotes"].values()
            if q["asof"] and q["id"] in price
        ),
        default=None,
    )
    result["reasons"] = [
        key for key, value in fam.items() if value is not None and value >= 55
    ]
    result["regimeTriggers"] = [
        name
        for name, value, limit in (
            ("stress", gauge["score"], 55 if gauge["regime"] == "stressed" else 35),
            (
                "distress",
                gauge["crash_level"],
                40 if gauge["regime"] == "stressed" else 25,
            ),
            ("bubble", gauge["bubble"], 0.15),
        )
        if value is not None and value >= limit
    ]
    result["rolling"] = [k for k, n in result["counts"].items() if n < ROLL_FLOOR]
    data["poly"]["excluded"] = {
        mid: reading.qualify(row, day) or "invalid"
        for mid, row in rows.items()
        if mid not in all_prices
    }
    if "2026-12-24" <= day < "2027-01-01":
        result["handover"] = {}
        for label, vintage in (("outgoing", "2026-12-23"), ("incoming", "2027-01-01")):
            members = constituents_at(vintage)
            stress = dict(gauge)
            crash = [
                price[m["id"]]
                for m in members
                if m.get("theme") == "mkt" and m["id"] in price
            ]
            level = 100 * sum(crash) / len(crash) if crash else 0
            stress["regime"] = (
                "stressed"
                if stress["score"] >= 55 or level >= 40
                else "elevated"
                if stress["score"] >= 35 or level >= 25
                else "calm"
            )
            test = reading.evaluate(members, price, stress, ROLL_FLOOR)
            result["handover"][label] = {
                k: test[k] for k in ("counts", "share", "verdict")
            }
    reading.research_quality(data, prev, completed)
    data["reading"] = result
    data["updated"] = completed
    reading.write(Path(OUT), data)
    return data, price


def write_bundle():
    """Emit market-data.js so the dashboard works when opened directly via file://.
    Browsers block fetch() of sibling files under file://, but a <script src> tag loads
    fine; the page falls back to these globals when fetch fails."""
    try:
        data_txt = open(OUT).read()
    except OSError:
        return
    try:
        snap_txt = open(SNAP).read()
    except OSError:
        snap_txt = ""
    with open(BUNDLE, "w") as f:
        f.write("window.__MARKET_DATA__=" + data_txt + ";\n")
        f.write("window.__SNAPSHOTS_CSV__=" + json.dumps(snap_txt) + ";\n")
    print("written:", BUNDLE)


def main():
    args = sys.argv[1:]
    do_snap = "--snapshot" in args
    do_alert = "--alert" in args
    watch = None
    if "--watch" in args:
        i = args.index("--watch")
        watch = int(args[i + 1]) if i + 1 < len(args) and args[i + 1].isdigit() else 600
    while True:
        reset_retry_budget()
        try:
            data, price = build(core="--core" in args)
            if do_snap:
                append_snapshot(data, price)
            if do_alert:
                check_alert(data, price)
        except Exception as e:
            if not watch:
                raise
            print("build error:", e)
            time.sleep(watch)
            continue
        write_bundle()
        if not watch:
            break
        print(f"sleeping {watch}s (Ctrl-C to stop)…")
        time.sleep(watch)


if __name__ == "__main__":
    main()
