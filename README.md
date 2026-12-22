<div align="center">

# OMEN

### Is the AI capex cycle priced to keep running — or priced to break?

**One gauge. One verdict. Every threshold published so you can argue with a number instead of a black box.**

[**→ See today's verdict**](https://aititsup.com) · [The monitor](https://aititsup.com/polymarket-ai-index) · [Methodology](https://aititsup.com/methodology.html)

[![Tests](https://github.com/mishablank/omen-ai/actions/workflows/test.yml/badge.svg)](https://github.com/mishablank/omen-ai/actions/workflows/test.yml)
[![Refresh market data](https://github.com/mishablank/omen-ai/actions/workflows/refresh.yml/badge.svg)](https://github.com/mishablank/omen-ai/actions/workflows/refresh.yml)
[![License: BSL-1.0](https://img.shields.io/badge/license-BSL--1.0-blue.svg)](LICENSE)

</div>

---

Every AI-bubble take you've read is somebody's opinion. OMEN is a price.

It blends what prediction markets *think* will happen with what options, credit, volatility and equity markets are *actually charging* for protection — plus the one non-market anchor that matters, hyperscaler capex against operating cash flow, straight out of SEC XBRL. Out comes a single 0–100 crash-pressure gauge, a stated regime, and one of five verdicts.

No database. No framework. No build step. No server-side rendering. Static HTML, a handful of stdlib-only Python fetchers, and a small Cloudflare Worker — the whole thing is about 11,000 lines, and every number on it comes from a free, mostly keyless endpoint.

**Not investment advice.** This is a measurement instrument, not a recommendation.

---

## 🎯 The verdict rule

The collector publishes a versioned call. All pages and alert messages use the same reading. Direction requires at least three priced Bull and three priced Bear markets. With less coverage the site displays “Too few active markets to judge direction.” Stress stays visible.

|                          | 🟢 **Calm**  | 🟡 **Elevated**      | 🔴 **Stressed** |
| ------------------------ | ------------ | -------------------- | --------------- |
| **Bullish** · share ≥ 55% | Risk-on      | Constructive · hedged | Caution         |
| **Mixed** · 45% < share < 55%        | No edge      | No edge              | Caution         |
| **Bearish** · share ≤ 45% | Risk-off     | Risk-off             | Risk-off        |

Read the bottom row carefully: **stress cannot soften a bearish read.** If the market has already picked the bear side, a quiet gauge doesn't get to talk it back down.

The [published rule](omen/reading.py) and [browser helpers](omen/omen-common.js) are covered by [publication tests](omen/test_reading.py) and [verdict tests](omen/test-verdict.mjs).

## 📊 The crash-pressure gauge

Up to five families receive equal weight. Each is normalized from 0 to 100 against a fixed range. With four available, each contributes 25%.

| | Family | What it reads |
| --- | --- | --- |
| **Leading**<br>*priced before the fact* | `PRED` | Polymarket bubble-burst odds |
| | `OPT` | 25Δ risk reversals, NVDA + SOXX (Nasdaq OPRA composite) |
| | `CREDIT` | HY OAS, CCC OAS, HYG drawdown, HYG/LQD ratio |
| **Confirming**<br>*moves with or after prices* | `VOL` | VIX/VIX3M term structure, VXN, SKEW, VVIX |
| | `EQUITY` | NVDA and SOXX drawdown from the running high |

**Only the leading side can warn.** That split is the entire point: a gauge that goes red because equities already fell is a thermometer, not a warning.

The homepage, Trades, monitor and escalation alert share a single published rule. The broader comparison appears in the monitor’s Prediction markets view. A delayed reading keeps its date and an explicit warning.

### Regime bands

```
STRESSED   blended gauge ≥ 55   OR   crash basket ≥ 40
ELEVATED   blended gauge ≥ 35   OR   crash basket ≥ 25   OR   any single market ≥ 15%
CALM       everything else
```

A single market — the bubble-burst market included — can raise **Elevated** but can *never* trip red on its own. That rule exists because it used to: one distress market at 35% would paint the whole board red while the blended gauge sat perfectly calm. The monitor layers two extra Stressed/Elevated triggers on top for a crash basket climbing unusually fast (z ≥ 2 with level ≥ 25, and z ≥ 1.5).

The regime chip always states *which threshold fired*, in plain English, with the live number interpolated — no pre-baked strings. That explainer has its own 13-scenario test suite.

## 🗺️ The pages

| Page | What it's for |
| --- | --- |
| [**index.html**](omen/index.html) | **The verdict.** The whole read in one viewport: pair price, gauge, regime, verdict, reasoning. |
| [**polymarket-ai-index.html**](omen/polymarket-ai-index.html) | **The monitor** — the big one, ~2,700 lines. One document, five views at `/polymarket-ai-index/<view>`: `today`, `markets`, `gpu`, `prediction-markets`, `methodology`. Includes the LEAPS tail panel: risk-neutral P(NVDA −50% / SOXX −40% in ~1y) as a put-spread digital (Breeden–Litzenberger) off long-dated puts — a deep-market cross-check on the thin Polymarket bubble book. |
| [**gauge.html**](omen/gauge.html) | **The gauge.** Family-by-family breakdown, leading vs confirming, 90-day reconstruction with regime bands. |
| [**indexes.html**](omen/indexes.html) | **The indexes.** Bull and Bear as one two-sided market that always sums to 1. Bull splits TECH vs CAP; Bear splits MKT vs GOV — because technology progress can survive a financial unwind, and a regulatory clampdown is not a crash. |
| [**ai-capex.html**](omen/ai-capex.html) | **AI capex.** Eight fundamentals theses — debt saturation, credit stress, equity raises, capex vs GDP, stranded >1 GW projects, the dark-fiber overcapacity analogy, FCF erosion, reflexive treasury vehicles — plus a live tape. |
| [**trades.html**](omen/trades.html) | **Trades.** Ten positions against the verdict — tokenized stocks, on-chain perps, prediction markets, tokenized T-bills — each wired to the live readings it leans on, with a published ON / WATCH / OFF rule and a kill switch. A worked example, not advice. |
| [**china-ai-monitor.html**](omen/china-ai-monitor.html) | **China substitution.** Demand for Chinese LLMs (DeepSeek, Qwen, GLM, Kimi, MiniMax, MiMo) as a leading indicator of substitution pressure on US AI equities. |
| [**methodology.html**](omen/methodology.html) | **Methodology** — including the honesty section on what none of this can prove. |

## 🔌 Where the numbers come from

All free. All keyless unless marked.

| Panel | Source |
| --- | --- |
| Prediction markets and quoted spreads | Polymarket Gamma, daily history from OMEN |
| Equity / vol / credit proxies | Yahoo Finance chart API |
| 25Δ risk reversal, IV term structure | Nasdaq option chains (OPRA composite); IV + delta computed locally |
| LEAPS 1y tail — put-spread digital (Breeden–Litzenberger) | Nasdaq option chains (same windows) |
| HY OAS, CCC OAS, NFCI | FRED public observation tables with CSV fallback |
| Hyperscaler capex / OCF, contracted backlog | SEC XBRL `companyconcept` *(honest UA)* |
| Insider net-selling | SEC EDGAR Form 4 (open-market S/P only) |
| Realized H100 spot rent | vast.ai public bundles API |
| Speculator positioning | CFTC Commitments of Traders (Socrata) |
| Short interest · market caps | FINRA via api.nasdaq.com · Nasdaq screener |
| Cross-venue | Kalshi, Manifold *(Metaculus: free token)* |
| TSMC monthly revenue · issuance velocity · paid adoption | TWSE OpenAPI · EDGAR full-text search · Ramp AI Index CSV |
| Generator pipeline | EIA-860M monthly workbook |
| Chinese-model demand | OpenRouter, HuggingFace, GitHub, LMArena, Vercel AI Gateway, Ollama, PyPI, Play/App Store |

A handful of fields have no free machine-readable source and are **labelled as hand-updated** rather than quietly faked: Korea 20-day semiconductor exports, PJM capacity auction clears, LBNL interconnection-queue totals, per-CUSIP TRACE spreads.

## 🗂️ Repository layout

<!-- layout-tree: every path named here is asserted to exist by omen/test_docs_truth.py -->

```
omen-ai/
├── worker.js ..................... Cloudflare Worker: static assets +
│                                   live R2 streaming for the data paths
├── wrangler.jsonc ................ Worker config, assets + R2 bindings
├── ci-branch-guard.mjs ........... vetoes a Workers Builds deploy of any branch but main
├── ruff.toml ..................... Python lint rules, and why each one is on
├── BACKLOG.md .................... open work, with acceptance criteria
├── docs/updates/ ................. dated change notes
│
├── .github/workflows/
│   ├── clock.yml ................. hourly wait timer and dispatch
│   ├── core.yml .................. publication and public verification
│   ├── refresh.yml ............... research and recovery copies
│   ├── test.yml .................. CI gate on push + pull request
│   └── deploy.yml ................ production deploy, main only, behind test.yml
│
└── omen/
    │  ── pages ──
    ├── index.html                  the verdict
    ├── polymarket-ai-index.html    the monitor (5 views, 1 document)
    ├── gauge.html                  family-by-family gauge breakdown
    ├── indexes.html                Bull/Bear as one two-sided market
    ├── ai-capex.html               capex theses + the live tape
    ├── trades.html                 ten positions against the verdict, rule per card
    ├── china-ai-monitor.html       Chinese-model substitution demand
    ├── methodology.html            method, and what none of it can prove
    │
    │  ── shared front end ──
    ├── omen-common.js ............. $ · esc · safeUrl · Polymarket shapes ·
    │                                REGIME thresholds · GAUGE_REFS · index math ·
    │                                constituent vintages · roll state · coverage
    ├── constituents.js ............ THE constituent list: every Bull/Bear (and China,
    │                                Macro) market in dated vintages, read by the
    │                                fetcher and every page
    ├── omen.css ................... the design tokens
    ├── omen-nav.js ................ the shared nav
    │
    │  ── fetchers (stdlib only) ──
    ├── pipeline.py ................ publication, bootstrap and verification
    ├── reading.py ................. verdicts, input quality, history and outcomes
    ├── fred_data.py ............... shared FRED table and CSV reader
    ├── feeds.py ................... detail feeds and candidate report
    ├── update-market-data.py ...... collection, gauge, regime and alerts
    ├── update-china-data.py ....... China substitution monitor
    ├── update-capex-data.py ....... AI capex live tape
    ├── app-charts-serpapi.mjs ..... keyed Play-charts fallback (SERPAPI_KEY, no deps)
    ├── update-app-charts.mjs ...... Play charts (the only Node dep)
    ├── aa_data.py ................. the one Artificial Analysis request per run,
    │                                shared by the China and capex updaters
    │
    │  ── guards ──
    ├── deploy-guard.py ............ refuses a hand-run deploy from a dirty tree
    ├── seed-market-data.py ........ R2 baseline adoption rules
    │
    │  ── tests: python3 -m pytest omen/ ──
    ├── test_update_market_data.py . parsers, gauge, retry, carry-forward
    ├── test_update_china_data.py
    ├── test_update_capex_data.py
    ├── test_aa_data.py ............ AA cache, endpoint fallback, one request per run
    ├── test_gauge_parity.py ....... server gauge vs the shared fixture
    ├── test_gauge_refs.py ......... the Python range mirror vs OMEN.GAUGE_REFS
    ├── test_docs_truth.py ......... this tree, and no unverifiable doc claims
    ├── test_constituents.py  test_reading.py ....... the one list, its vintages vs history, the watchdog
    ├── test_deploy_guard.py, test_seed_market_data.py
    ├── test_documented_secrets.py, test_mobile_nav.py
    ├── test_regime_explainer.py ... runs every Node suite under pytest
    ├── test-omen-common.mjs ....... the shared module, incl. safeUrl XSS
    ├── test-regime-explainer.mjs .. 13 regime scenarios, prose assertions
    ├── test-gauge-parity.mjs ...... the monitor's gauge vs the same fixture
    ├── test-worker.mjs ............ routing, R2-first, etag/304, fallbacks
    ├── test-verdict.mjs ........... all nine verdict cells
    ├── test-a11y.mjs .............. chart text alternatives, keyboard sorting
    ├── test-pure-helpers.mjs, test-china-helpers.mjs, test-ci-branch-guard.mjs
    ├── test-app-charts.mjs ........ the SerpApi fallback's quota gate and schema
    ├── test-constituents.mjs ...... vintages, roll state, coverage, chained snapshots
    ├── test-trades.mjs ............ the ten stance rules, every cell, the signal reader
    │
    │  ── data (committed; see below) ──
    ├── summary.json ............... compact homepage and active R2 slot
    ├── history.json ............... UTC closes and warning record
    ├── market-data.json ........... full state and R2 recovery seed
    ├── snapshots.csv .............. append-only history, every run
    ├── fixtures/gauge-parity.json . the one fixture both gauge suites read
    └── alert-state.json ........... alert dedup
```

## ⚡ Run it locally

Use Python 3.12 or later. The checked-in files support an offline preview. Run the commands from the repository root.

```bash
python3 omen/pipeline.py bootstrap
python3 -m http.server 8844 --bind 127.0.0.1 --directory omen
```

Open [the homepage](http://127.0.0.1:8844/) or [the monitor](http://127.0.0.1:8844/polymarket-ai-index.html). The Worker handles clean URLs for deep links. Use Wrangler to test those routes. To collect new data in a separate terminal, run the following commands as needed.

```bash
python3 omen/pipeline.py core
python3 omen/update-china-data.py
python3 omen/update-capex-data.py
python3 omen/pipeline.py research
python3 omen/pipeline.py core
```

Local runs write local files. The optional research pass can take several minutes. The legacy market script remains available for raw collector diagnostics. Use the pipeline to create the matching homepage summary, history and dated edition.

## ✅ Tests

```bash
python3 -m pytest omen/
```

One command, both languages. `test_regime_explainer.py` shells out to the Node suites, so the browser JS is covered by the same invocation as the Python fetchers. There's no bundler, so those suites slice the functions they test out of the HTML by comment marker — and **fail loudly if a marker moves**, rather than silently testing nothing.

```bash
cd omen && npm test        # the Node suites alone; same list as the pytest bridge
```

CI runs the pytest command on every push and pull request, plus `ruff check .` over the Python (rules and rationale in [`ruff.toml`](ruff.toml)) and `node --check` over the Worker and every `.mjs` file.

What's covered: FRED and Form 4 parsing, the server-side gauge and regime, the fetch retry policy and its sleep budget, the carry-forward policy, COT and short-interest reducers, the verdict matrix, the regime explainer's prose across 13 scenarios, the Worker's routing and R2/304 behaviour, and the shared module — including `safeUrl`'s rejection of `javascript:`, `data:`, and control-character scheme smuggling.

Two things are pinned by contract rather than by assertion, because they are the places this repo has actually drifted: `fixtures/gauge-parity.json` holds one input set that both gauge implementations are scored against, with the intended divergences written down as numbers; and `test_gauge_refs.py` parses `OMEN.GAUGE_REFS` out of `omen-common.js` to check the Python mirror of the reference ranges.

> This section deliberately quotes no test count. The two manuals used to claim 141 and 135 while the suite collected 289; a number in prose that nothing checks is a number that goes stale. `test_docs_truth.py` now fails the build if one reappears.

## 🚀 How it stays fresh

**Hourly setup.** In GitHub Actions, create the `omen-hourly` environment with a [58-minute wait timer](https://docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments#wait-timer) and allow only the `main` branch. No environment secrets are needed. Start [clock.yml](.github/workflows/clock.yml) once on main. Each wake-up queues its successor and dispatches [core.yml](.github/workflows/core.yml) on the current main. The two spare minutes allow for runner startup and collection. The timer uses the job's built-in GitHub token with Actions write permission and checks out no code. It stops if released in under 55 minutes. Disable the timer workflow to stop the chain.

**Optional faster dispatch.** The Cloudflare Worker can also dispatch every 15 minutes with a repository-scoped `OMEN_DISPATCH_TOKEN` with Actions write access. Keep this token in the Worker. Configure `NTFY_TOPIC` in the Worker for missed-publication alerts.

1. The hourly Actions cron remains a backup. It restarts a stopped timer, and skips collection if the current edition is under 55 minutes old and has a matching public verification receipt. Publications share a single concurrency group. GitHub delays or outages can still affect both paths.
2. The Python collector starts independent symbol requests in a bounded pool, limits each host and shares a retry budget. Every quote, stress reading, alert and historical close uses the same collection. A failed market request or fewer than two stress inputs aborts publication. A valid but thin pair still publishes stress with direction withheld.
   FRED observations come from the public tables, including rows after the first thousand. The collector checks the series ID and final date and tries the CSV export if the table is incomplete or unavailable. A failed credit read preserves the last good observation within its original expiry window.
3. The writer verifies the previous summary and reads its active R2 slot. It stages market data, CSV and history under the other slot. It saves the dated edition, checks for stale writes and switches the public summary last. Failed writes leave the previous slot readable. A second step checks the public URL against R2 and records a timestamp in `receipts/<id>.json`. A verification failure reports an error without silently overwriting a newer reading.
4. A live reading is current for one hour from collection. At 60 minutes the pages flag it as delayed and suppress browser notifications until a fresh reading arrives. Saved editions keep their original date and label. The Worker separately checks R2 seven minutes after each quarter hour and alerts the operator after 90 minutes on the hourly schedule or 45 minutes with optional 15-minute dispatch. The homepage shows the median and 95th percentile of collection intervals over the last 28 days.
5. [refresh.yml](.github/workflows/refresh.yml) runs at 02:27, 10:27 and 18:27 UTC. It saves a recovery copy, refreshes Android and China before CapEx so both share the Artificial Analysis response, then updates company data and research feeds. The core job reads the last completed research file. It never waits for scraping or filing collection to finish. Action artifacts retain failed core attempts for 14 days. The daily Git backup is a fallback for the last verified set.
6. Test the first publication with a manual core dispatch on main. Compare `/summary.json`, `/market-data.json` and `/history.json` timestamps, confirm `x-omen-source: r2`, and open the dated edition. Run the research workflow once to populate `/feeds.json`. On a fresh deployment a missing detail feed should leave the headline available.

### Interpreting a reading

- The rule uses the unrounded raw Bull and Bear means. A valid two-sided book contributes its midpoint. Otherwise a valid last observation can be used. Exclude crossed books, spreads over 15 cents, reported liquidity below $1,000, stale provider dates and expired contracts. Never fill an unavailable quote with zero.
- The handover starts on 24 December 2026. For eight UTC dates the main calculation includes the overlapping vintages. The summary also evaluates outgoing and incoming baskets separately. Three qualifying markets per side are required. Single-state moratorium contracts retain their own labels. Correlated questions and themes get separate sensitivity checks without changing the published weights.
- The December 22 quote replay priced 7 Bull and 7 Bear markets before the overlap, 11 and 12 during it, and 5 and 5 after it. The changing mix can move raw Bull share even with prices held fixed. The chain-linked levels use only markets priced in both readings. These counts are a rehearsal, subject to live quotes.
- China adds Text Arena 1500 and NVIDIA shipments on December 24. On January 1 a Chinese model ranking first globally replaces the 2026 first-place contract. The top-three signal stays empty while its books are too thin. Macro then tracks US recession and zero or exactly three Fed cuts. The 2027 Fed market counts announcements of decreases of any size. No 2027 China GDP contract qualified.
- The daily candidate report groups by normalized question, settlement text and horizon. It requires two-sided quotes, at least $1,000 reported liquidity and at most a five-cent spread. A person reviews the rules before changing [constituents.js](omen/constituents.js). The [2026 and June 2027 bubble contracts](https://polymarket.com/event/ai-bubble-burst-by) both closed on December 16. The [daily report](https://aititsup.com/feeds.json) also searches for AI industry downturns, global top-three models and China GDP. Keep the bubble input missing until a live contract and a suitable reference range are reviewed.
- Prices, groups, missing inputs, source periods and carry status are included in the edition. Session-based sources expire after four calendar days at most. FRED observations have a seven-day ceiling. Weekly CFTC data gets twelve days and quarterly accounts get 160. See [reading.py](omen/reading.py) for the collection-age limits. A close over a weekend and a failed fetch are separate states.
- SEC Form 4 documents are cached by accession in the private R2 key `private/filings.json`. The 90-day window includes all returned accessions. Failed documents remain retryable. Amendments replace a unique matching original by owner, filing date and reporting period when transaction amounts are available. Unresolved amendments remain separate. Company-wide investment and operating cash flow use matched reporting firms for year-over-year comparisons.

### Editions and follow-up

The last observation before midnight UTC closes the day. A later formula or membership change leaves earlier daily calls intact. Reconstruction from legacy snapshots uses raw levels and the recorded stress and crash series. These dates cannot establish the exact call a user saw. Blank dates stay blank. The linked comparison uses the common-member moves between vintages.

The outcome test starts at the first stressed reading of a consecutive run of warning days. It checks the minimum of the next 20 SPY session closes relative to the last available close, with a 5% decline threshold. For intraday US readings before 16:00 New York time it uses the prior session. An observation window with insufficient history stays unscored. Baseline windows use distinct eligible starting sessions. Consecutive baseline hits form one decline episode. A miss has no successful warning in the preceding 20 starting sessions including that start. Intervals use the Wilson approximation. Overlapping windows limit statistical interpretation.

Topic preferences stay in browser storage. Daily and weekly digests are elapsed-time comparisons, delivered on the next fresh visible reading with notification permission. Significant-change alerts use cumulative moves. A notification opens its saved edition. Operator regime alerts use the configured Telegram or ntfy destination independently of the reader’s browser.


## 🔑 Configuration

Local previews use the bundled data. Remote publishing requires Cloudflare account and bucket credentials. Additional keys enable the following services.

| Secret | Unlocks |
| --- | --- |
| `OMEN_DISPATCH_TOKEN` | Worker dispatch to the GitHub core workflow |
| `CLOUDFLARE_API_TOKEN` + `CLOUDFLARE_ACCOUNT_ID` | R2 upload (an R2-Edit token) |
| `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID` | Regime-escalation alerts |
| `NTFY_TOPIC` | …or ntfy.sh instead |
| `METACULUS_TOKEN` | Forecaster-crowd panel (free account) |
| `ARTIFICIAL_ANALYSIS_API_KEY` | AA scores on the China monitor |
| `CF_RADAR_TOKEN` | Cloudflare Radar panel |
| `SERPAPI_KEY` | Android app-chart fallback when the Play scraper breaks (free tier) |

Secrets are scoped to the individual workflow steps that need them — the step that runs third-party scraper code deliberately runs with **none** in scope.

## 🧠 Design rules that earned their place

Each of these is here because the alternative already cost something.

- **One price read per run.** The gauge in `market-data.json`, the row appended to `snapshots.csv`, and the regime an alert fires on all come from a *single* Polymarket fetch. Three separate fetches meant three tapes and three answers that could disagree.
- **Keep the last verified publication.** Individual inputs have expiry limits. Fatal core collection errors leave the previous publication intact.
- **Escaping is not URL safety.** `esc()` makes a string safe *inside* an attribute; it does nothing about the scheme, and an escaped `javascript:…` is still a live URL. Every `href` built from remote data goes through `OMEN.safeUrl`, which allowlists http/https.
- **The pages share code.** `omen-common.js` and `omen.css` exist because one page's `esc()` had quietly lost its null guard and threw where every other page degraded cleanly.
- **Bear weights.** Each live Bear contract has equal weight. Financial distress and policy restrictions have separate diagnostic averages.
- **The gauge reads MKT, not the Bear composite.** Regime bands are calibrated to priced *crash* risk. Reading the composite would let regulatory odds trip a crash regime.

## 🕳️ Known gaps

Tracked with acceptance criteria in [BACKLOG.md](BACKLOG.md). Stated here because a dashboard that hides its holes is worse than one that doesn't:

- China monitor "community mentions" (w=10) is hardcoded `null` — Reddit and X have no public, key-free, CORS-accessible API for it.
- Android chart presence rides a reverse-engineered scrape that breaks every year or two; a SerpApi fallback is specced.
- Some fundamentals fields are hand-updated, and the capex aggregate sums whichever hyperscalers reported in a given quarter — so a 4-filer quarter can sit next to a 5-filer quarter.
- The replacement bubble role remains open. Inspect the daily report before changing membership. Future liquidity and the 28-day publication cadence need live observation.

## 📚 More

- [**BACKLOG.md**](BACKLOG.md) — open work with acceptance criteria.
- [**docs/updates/**](docs/updates) — dated change notes.
- [**readme.txt**](readme.txt) — the ASCII banner, and a pointer back here. It used to be a second full manual; two hand-maintained copies of one document drift, and these had.

## License

[Boost Software License 1.0](LICENSE).

---

<div align="center">

**Not investment advice.**

*This is a measurement instrument, not a recommendation.*<br>
*Every threshold is published so you can disagree with a number rather than with a black box.*

</div>
