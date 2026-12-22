import importlib.util
import json
from pathlib import Path

import pytest

HERE = Path(__file__).parent
spec = importlib.util.spec_from_file_location("market", HERE / "update-market-data.py")
market = importlib.util.module_from_spec(spec)
spec.loader.exec_module(market)


def test_quotes_skip_expired_and_missing_without_poisoning_neighbors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = [
        {"id": "1", "outcomePrices": "invalid"},
        {"id": "2", "outcomePrices": "[0.95]", "bestBid": 0.4, "bestAsk": 0.46},
        {"id": "3", "endDate": "2026-12-01T00:00:00Z", "outcomePrices": "[1]"},
        {"id": "4", "outcomePrices": "[0]"},
        {"id": "5", "bestBid": 0, "bestAsk": 1},
        {"id": "6", "outcomePrices": "[1.2]"},
    ]
    monkeypatch.setattr(market, "get", lambda url: json.dumps(rows))
    prices, _ = market.poly_fetch([r["id"] for r in rows], asof="2026-12-20")
    assert prices == pytest.approx({"2": 0.43, "4": 0})


def test_handover_does_not_reuse_expired_markets() -> None:
    old = market.poly_ids_at("2026-12-10")
    new = market.poly_ids_at("2027-01-02")
    assert set(old["bear"]).isdisjoint(new["bear"])
    assert set(old["bull"]).intersection(new["bull"]) == {"2255930"}
    assert len(new["bull"]) >= 3
    assert len(new["bear"]) >= 3
    assert market.bubble_id_at("2027-01-02") != "691340"


def test_december_rollover_through_publication(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from urllib.parse import parse_qs, urlsplit

    monkeypatch.setattr(market, "OUT", str(tmp_path / "market-data.json"))
    for name in ("POLY_IDS", "BEAR_SLEEVES", "BUBBLE_ID"):
        monkeypatch.setattr(market, name, getattr(market, name))

    def quotes(url: str) -> str:
        bids = {"7360579": 0.4, "7360584": 0.3, "3957123": 0.6, "7177977": 0.1}
        return json.dumps(
            [
                {
                    "id": mid,
                    "bestBid": bids.get(mid, 0.2),
                    "bestAsk": bids.get(mid, 0.2) + 0.02,
                    "endDate": "2028-01-01",
                    "liquidityNum": 2000,
                }
                for mid in parse_qs(urlsplit(url).query)["id"]
                if mid not in missing
            ]
        )

    def collect(tasks: dict) -> dict:
        read, day = tasks["poly", "gamma"]
        return {
            ("poly", "gamma"): read(day),
            ("vol", "VXN"): [{"d": day, "c": 20}],
            ("equity", "NVDA"): [{"d": day, "c": 100}],
        }

    monkeypatch.setattr(market, "get", quotes)
    monkeypatch.setattr(market, "parallel", collect)
    missing = set()
    history = {}
    for day, counts in [
        ("2026-12-23", (7, 7, 2, 4)),
        ("2026-12-24", (11, 12, 4, 4)),
        ("2026-12-31", (11, 12, 4, 4)),
        ("2027-01-01", (5, 5, 3, 3)),
    ]:
        monkeypatch.setattr(market.reading, "iso", lambda day=day: day + "T00:00:00Z")
        data, prices = market.build(core=True)
        history = market.reading.archive(data, history, "")
        brief = market.reading.summary(data, history)
        sides = data["coverage"]["sides"]
        assert (
            tuple(sides[k]["live"] for k in ("bull", "bear", "china", "macro"))
            == counts
        )
        assert len(prices) == sum(counts[:2])
        assert brief["gauge"]["bubble"] is None and "pred" in brief["missing"]
        if day in ("2026-12-24", "2026-12-31"):
            old, new = brief["handover"]["outgoing"], brief["handover"]["incoming"]
            assert old["counts"] == {"bull": 7, "bear": 7}
            assert new["counts"] == {"bull": 5, "bear": 5}
            assert old["share"] == 0.5 and new["share"] > 0.55
        else:
            assert "handover" not in brief
    assert brief["share"] == new["share"]
    assert data["coverage"]["warnings"] == []
    missing.add("7177977")
    assert market.build(core=True)[0]["reading"]["counts"]["bull"] == 4
    missing.update(["7360579", "7360584"])
    thin = market.build(core=True)[0]["reading"]
    assert thin["rolling"] == ["bull"] and thin["share"] is None


def test_frozen_moratorium_flip_and_missing_family() -> None:
    doc = market.constituents_at("2026-12-19")
    prices = dict(
        zip(
            "653788 676837 1087074 656312 656313 676804 2255930 676827 676846 2787889 2787891 2787890 676842 2839991".split(),
            [
                0.038,
                0.0135,
                0.28,
                0.0025,
                0.0055,
                0.0115,
                0.255,
                0.0005,
                0.0045,
                0.09,
                0.042,
                0.0305,
                0.021,
                0.8305,
            ],
        )
    )
    gauge = {
        "score": 48.7,
        "regime": "elevated",
        "fam": {"pred": None, "credit": 61.5, "opt": 24.1, "equity": 80.8, "vol": 28.3},
    }
    r = market.reading.evaluate(doc, prices, gauge, 3)
    assert r["verdict"] == "riskoff"
    assert r["share"] == pytest.approx(0.372923, abs=0.00001)
    assert [x["id"] for x in r["flips"]] == ["2839991"]
    assert r["flips"][0]["share"] == pytest.approx(0.73373, abs=0.00001)
    assert r["missing"] == ["pred"]
    assert r["themes"]["mkt"] == pytest.approx(0.0025)
    assert market.reading.evaluate(doc, {}, gauge, 3)["verdict"] == "insufficient"
    assert market.reading.verdict(0.45, "calm") == "riskoff"
    assert market.reading.verdict(0.55, "elevated") == "constructive"


def test_core_collection_requires_no_slow_feeds_and_keeps_last_good(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    out = tmp_path / "market-data.json"
    monkeypatch.setattr(market, "OUT", str(out))

    monkeypatch.setattr(market.reading, "iso", lambda: "2026-12-20T12:00:00Z")

    def source(url: str, **kwargs) -> str:
        if "gamma-api" in url:
            return json.dumps(
                [
                    {"id": m["id"], "bestBid": 0.2, "bestAsk": 0.22}
                    for m in market.constituents_at("2026-12-20")
                ]
            )
        raise TimeoutError

    monkeypatch.setattr(market, "get", source)
    monkeypatch.setattr(market, "nasdaq_options", lambda *args: (0, []))
    stamp = market.reading.iso()
    data = {
        "updated": stamp,
        "equity": {k: [{"d": stamp[:10], "c": 100}] for k in ("NVDA", "SOXX")},
        "vol": {"VXN": {"last": 30, "series": [{"d": stamp[:10], "c": 30}]}},
        "credit": {"HYG": [{"d": stamp[:10], "c": 100}]},
    }
    out.write_text(json.dumps(data))
    fresh, prices = market.build(core=True)
    assert fresh["reading"]["share"] == 0.5
    assert fresh["reading"]["at"] == fresh["server_gauge"]["at"]
    assert fresh["reading"]["verdict"] in ("mixed", "caution")
    assert fresh["quality"]["equity.NVDA"]["state"] == "carried"
    original_read = market.poly_read
    closed = [
        {"id": m["id"], "closed": True} for m in market.constituents_at("2026-12-20")
    ]
    monkeypatch.setattr(
        market, "poly_read", lambda day: ({}, {}, {m["id"]: m for m in closed})
    )
    thin, _ = market.build(core=True)
    assert (
        thin["reading"]["verdict"] == "insufficient"
        and thin["server_gauge"]["score"] is not None
    )
    monkeypatch.setattr(market, "poly_read", original_read)
    saved = out.read_bytes()
    monkeypatch.setattr(market, "get", lambda url, **kwargs: "[]")
    with pytest.raises(RuntimeError):
        market.build(core=True)
    assert out.read_bytes() == saved


def test_publication_keeps_final_calls_and_marks_gaps() -> None:
    d = {
        "updated": "2026-12-19T15:00:00Z",
        "poly": {"price": {}},
        "reading": {
            "version": "1",
            "verdict": "riskoff",
            "share": 0.35,
            "at": "2026-12-19T15:00:00Z",
            "gauge": {"score": 48.8, "regime": "elevated", "fam": {}},
        },
    }
    h = market.reading.archive(d, {}, (HERE / "snapshots.csv").read_text())
    assert h["days"]["2026-12-18"]["reconstructed"]
    assert "2026-09-14" not in h["days"]
    assert h["days"]["2026-12-19"]["verdict"] == "riskoff"
    d["reading"].update(at="2026-12-20T02:00:00Z", verdict="mixed")
    result = market.reading.archive(d, h, "")
    assert result["days"]["2026-12-19"]["verdict"] == "riskoff"
    assert result["days"]["2026-12-20"]["verdict"] == "mixed"
    with pytest.raises(ValueError):
        market.reading.archive(d, result, "")


def test_publication_failure_never_switches_the_pointer() -> None:
    import pipeline

    sent = []

    def store(key: str, body: bytes) -> None:
        sent.append(key)
        if key.endswith("history.json"):
            raise OSError("bucket unavailable")

    with pytest.raises(OSError):
        pipeline.publish({"id": "20261219T153000Z", "slot": "a"}, {}, {}, b"", store)
    assert "summary.json" not in sent
    sent.clear()
    pipeline.publish(
        {"id": "20261219T153000Z", "slot": "a"},
        {},
        {},
        b"",
        lambda k, b: sent.append(k),
    )
    assert sent[-1] == "summary.json"
    assert "editions/20261219T153000Z.json" in sent


def test_full_window_amendments_and_cache(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(market, "INSIDER_TICKERS", ["NVDA"])
    today = market.reading.iso()[:10]
    calls = []

    def fake(url: str, **kwargs) -> str:
        if "tickers" in url:
            return '{"0":{"ticker":"NVDA","cik_str":1}}'
        if "submissions" in url:
            return json.dumps(
                {
                    "filings": {
                        "recent": {
                            "form": ["4"] * 17 + ["4/A"],
                            "filingDate": [today] * 18,
                            "accessionNumber": list(map(str, range(18))),
                        }
                    }
                }
            )
        calls.append(url)
        if url.endswith("index.json"):
            return '{"directory":{"item":[{"name":"test.xml"}]}}'
        return "<ownershipDocument><periodOfReport>2026-12-01</periodOfReport></ownershipDocument>"

    monkeypatch.setattr(market, "get", fake)
    monkeypatch.setattr(market.time, "sleep", lambda n: None)
    path = tmp_path / "filings.json"
    rows = market.edgar_insiders(cache_path=path)
    assert rows["NVDA"]["n_parsed"] == 17
    assert rows["NVDA"]["unresolved_amendments"] == ["17"]
    assert len(calls) == 36
    assert market.edgar_insiders(cache_path=path) == rows
    assert len(calls) == 36


def test_scoreboard_separates_research_and_live() -> None:
    import datetime as dt

    start = dt.date(2026, 10, 1)
    sessions = [
        (start + dt.timedelta(days=i)).isoformat()
        for i in range(50)
        if (start + dt.timedelta(days=i)).weekday() < 5
    ]
    prices = dict.fromkeys(sessions, 100.0)
    prices[sessions[20]] = 94.0
    days = {
        d: {
            "regime": "stressed" if i in (0, 1, 3, 30) else "calm",
            "at": d + "T22:00:00Z",
        }
        for i, d in enumerate(sessions)
    }
    days[sessions[0]]["reconstructed"] = True
    result = market.reading.scorecard(days, prices)
    assert result["research"]["warnings"] == 1
    live = result["recorded"]
    assert live["warnings"] == 3 and live["pending"] == 1 and live["hits"] == 2
    assert live["episodes"][0]["drawdown"] == pytest.approx(-6)
    assert live["baseline_n"] == len(sessions) - 21


def test_expiry_and_small_brief() -> None:
    import gzip

    d = json.loads((HERE / "market-data.json").read_text())
    r = market.reading.evaluate(
        market.constituents_at(d["updated"][:10]),
        d["poly"]["price"],
        d["server_gauge"],
        3,
    )
    d["reading"] = {**r, "at": d["updated"]}
    h = market.reading.archive(d, {}, (HERE / "snapshots.csv").read_text())
    brief = market.reading.summary(d, h)
    assert len(gzip.compress(json.dumps(brief).encode(), 6)) < 3072
    s = market.reading.source(
        "fred", "HY_OAS", {"last_date": "2026-12-01"}, "2026-12-20T00:00:00Z", d, False
    )
    assert s["state"] == "expired"
    f = {
        "names": ["A", "B"],
        "n_firms": [2, 2],
        "quarters": ["2025Q3", "2026Q3"],
        "capex_b": [105.77, 230.42],
        "ocf_b": [168, 198.6],
    }
    assert market.reading.funding(f)["ratio"] == 1.16
    f["members"] = {"2025Q3": ["B", "C"]}
    assert market.reading.funding(f)["prior"] is None


def test_browser_fetches_only_published_files() -> None:
    import re

    for f in HERE.glob("*.html"):
        found = re.findall(
            r'(?:fetch|jget)\(\s*["\'\x60]?(https?://|\$?\{?(?:GAMMA|CLOB))',
            f.read_text(),
        )
        assert not found, f.name


def test_cadence_excludes_reconstructed_readings_and_keeps_live_ticks() -> None:
    seed = "2026-12-19T01:07:36Z"
    first = "2026-12-20T15:25:32Z"
    second = "2026-12-20T15:29:02Z"
    r = {
        "at": seed,
        "bootstrap": True,
        "version": "1",
        "verdict": "riskoff",
        "share": 0.35,
        "gauge": {"score": 48.7, "regime": "elevated", "fam": {}},
    }
    data = {"reading": r, "poly": {"price": {}}}
    history = market.reading.archive(data, {}, "")
    assert history["cadence"]["ticks"] == []

    r.pop("bootstrap")
    r["at"] = first
    history = market.reading.archive(data, history, "")
    assert history["cadence"]["ticks"] == [first]

    # Existing archives can already include the reconstructed timestamp.
    history["cadence"]["ticks"].insert(0, seed)
    r["at"] = second
    history = market.reading.archive(data, history, "")
    assert history["days"][seed[:10]]["reconstructed"]
    assert history["cadence"] == {
        "ticks": [first, second],
        "count": 2,
        "median": 3.5,
        "p95": 3.5,
    }


def test_cadence_counts_gaps_and_rolls_off_old_data() -> None:
    tick = market.reading.cadence(
        [
            "2026-11-01T10:00:00Z",
            "2026-12-18T10:00:00Z",
            "2026-12-18T10:15:00Z",
            "2026-12-18T10:30:00Z",
        ],
        "2026-12-18T11:30:00Z",
    )
    assert tick["count"] == 4 and tick["median"] == 15 and tick["p95"] == 60


def test_candidate_report_keeps_settlement_rules_separate() -> None:
    import feeds

    row = {
        "id": "1",
        "question": "Will an AI bubble burst?",
        "description": "Rule A",
        "endDate": "2027-06-30",
        "bestBid": 0.2,
        "bestAsk": 0.22,
        "liquidityNum": 3000,
    }
    rows = [
        row,
        dict(row, id="2", liquidityNum=4000),
        dict(row, id="3", description="Rule B"),
        dict(row, id="4", bestAsk=0.5),
        dict(row, id="5", liquidityNum=10),
        dict(row, id="6", question="Will SpaceX go public?"),
        dict(row, id="7", acceptingOrders=False),
        dict(row, id="8", closed=True),
    ]
    found = feeds.candidates(
        {feeds.SEARCH[0]: [{"slug": "bubble", "markets": rows}]}, "2026-12-20", set()
    )
    assert [x["id"] for x in found] == ["2", "3"]
    events = {
        "AI industry downturn": [
            {
                "slug": "downturn",
                "markets": [
                    dict(
                        row,
                        id="9",
                        question="AI industry downturn by December 31, 2027?",
                    ),
                    dict(row, id="10", question="Will CoreWeave default before 2028?"),
                    dict(row, id="11", question="Will the US have a downturn in 2027?"),
                ],
            }
        ]
    }
    hits = feeds.candidates(events, "2026-12-22", set())
    assert [x["id"] for x in hits] == ["9"]


def test_expanded_candidate_search_runs_once_on_deployment_day() -> None:
    import feeds

    class Provider:
        searches = []

        @classmethod
        def parallel(cls, tasks: dict) -> dict:
            cls.searches.append(set(tasks).intersection(feeds.SEARCH))
            return {k: [] for k in tasks}

        @staticmethod
        def constituents_at(day: str) -> list:
            return []

    stamp = "2026-12-22T05:00:00Z"
    previous = {"report": {"at": stamp, "items": []}}
    first = feeds.collect(Provider, previous, {}, stamp)
    feeds.collect(Provider, first, {}, stamp)
    assert Provider.searches == [set(feeds.SEARCH), set()]
    assert "AI industry downturn" in first["report"]["queries"]


def test_invalid_quotes_and_no_false_sensitivity() -> None:
    assert market.reading.qualify({"updatedAt": "2026-12-14"}, "2026-12-19") == "stale"
    assert market.reading.qualify({"liquidityNum": 500}, "2026-12-19") == "thin"
    assert (
        market.reading.qualify({"bestBid": 0.1, "bestAsk": 0.7}, "2026-12-19")
        == "spread"
    )
    assert market.reading.verdict(0.45001, "calm") == "mixed"
    assert market.reading.verdict(0.54999, "calm") == "mixed"
    for day in ["2026-12-23", "2026-12-30", "2027-01-01", "2027-01-05"]:
        members = market.constituents_at(day)
        fixture = {m["id"]: 0.2 for m in members}
        call = market.reading.evaluate(
            members, fixture, {"regime": "calm", "fam": {}}, 3
        )
        assert call["verdict"] == "mixed" and not call["flips"]
        assert min(call["counts"].values()) >= 3


def test_weekly_report_and_expired_gpu() -> None:
    data = {
        "cot": {"contracts": [{"date": "2026-12-15"}]},
        "gpu": {"date": "2026-12-01"},
    }
    market.reading.research_quality(data, {}, "2026-12-20T10:00:00Z")
    assert data["research_quality"]["cot"]["state"] == "current"
    assert data["research_quality"]["gpu"]["state"] == "expired"
    assert "gpu" not in data


def test_public_verification_rejects_bundled_or_wrong_edition() -> None:
    import io
    import pipeline

    date = "2026-12-22T12:00:00Z"

    def source(req: pipeline.urllib.request.Request, timeout: int) -> io.BytesIO:
        assert req.full_url.startswith("https://aititsup.com/summary.json?check=")
        assert req.get_header("User-agent").startswith("OMEN-Publication-Check/")
        assert req.get_header("Accept") == "application/json"
        assert req.get_header("Authorization") is None
        value = io.BytesIO(json.dumps({"at": date}).encode())
        value.headers = {"x-omen-source": origin}
        return value

    origin = "bundle"
    with pytest.raises(RuntimeError):
        pipeline.confirm(date, source)
    origin = "r2"
    with pytest.raises(RuntimeError):
        pipeline.confirm("2026-12-22T11:00:00Z", source)
    assert pipeline.confirm(date, source)["at"] == date


def test_intraday_warning_survives_a_calm_close() -> None:
    a = market.reading
    d = {
        "updated": "2026-12-19T15:00:00Z",
        "poly": {"price": {}},
        "reading": {
            "version": "1",
            "verdict": "riskoff",
            "share": 0.35,
            "at": "2026-12-19T15:00:00Z",
            "gauge": {"score": 58.8, "regime": "stressed", "fam": {}},
        },
    }
    history = a.archive(d, {}, "")
    d["reading"].update(
        at="2026-12-19T22:00:00Z", gauge={"score": 20, "regime": "calm", "fam": {}}
    )
    history = a.archive(d, history, "")
    d["reading"]["at"] = "2026-12-20T00:15:00Z"
    result = a.archive(d, history, "")
    assert result["days"]["2026-12-19"]["score"] == 20
    assert result["record"]["recorded"]["episodes"][0]["at"] == "2026-12-19T15:00:00Z"


def test_remote_replay_switches_slots_and_retains_editions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pipeline

    monkeypatch.setattr(pipeline, "HERE", tmp_path)
    store = {}

    def memory(key: str, body: bytes | None = None) -> bytes | None:
        if body is not None:
            store[key] = body
        return store.get(key)

    monkeypatch.setattr(pipeline, "bucket", memory)
    for key, file in [
        ("SNAP", "snapshots.csv"),
        ("OUT", "market-data.json"),
        ("ALERT_STATE", "alert-state.json"),
    ]:
        monkeypatch.setattr(pipeline.market, key, str(tmp_path / file))
    (tmp_path / "snapshots.csv").write_text("")
    (tmp_path / "market-data.json").write_text('{"updated":"2026-12-17T00:00:00Z"}')
    ticks = iter(["2026-12-20T15:00:00Z", "2026-12-20T15:15:00Z"])

    def collect(core: bool) -> tuple[dict, dict]:
        assert core
        stamp = next(ticks)
        gauge = {
            "score": 42,
            "regime": "elevated",
            "fam": {"pred": None, "equity": 42},
            "at": stamp,
        }
        r = market.reading.evaluate([], {}, gauge, 3)
        return {
            "reading": {**r, "at": stamp},
            "updated": stamp,
            "poly": {"price": {}},
            "server_gauge": gauge,
        }, {}

    monkeypatch.setattr(pipeline.market, "build", collect)
    monkeypatch.setattr(pipeline.market, "append_snapshot", lambda *args: None)
    monkeypatch.setattr(pipeline.market, "check_alert", lambda *args: None)
    pipeline.run("core", True)
    first = json.loads(store["summary.json"])
    evidence = store["editions/" + first["id"] + ".json"]
    pipeline.run("core", True)
    second = json.loads(store["summary.json"])
    assert first["slot"] == "a" and second["slot"] == "b"
    assert store["editions/" + first["id"] + ".json"] == evidence
    assert second["cadence"]["median"] == 15
    pipeline.run("backup", True)
    assert json.loads((tmp_path / "history.json").read_text())["at"] == second["at"]


def run_clock_step(
    workflow: str, name: str, response: str, fail_renewal: bool = False
) -> tuple[int, list[str]]:
    import os
    import subprocess
    import textwrap

    yaml = (HERE.parent / ".github" / "workflows" / workflow).read_text()
    block = yaml.split(f"- name: {name}\n")[1].split("run: |\n")[1]
    script = textwrap.dedent(block.split("\n\n")[0])
    stub = """
    gh() {
      if [[ "$*" == *"POST"* ]]; then
        echo "$*"
        if [[ "$FAIL" == 1 && "$*" == *"clock.yml/dispatches"* ]]; then return 1; fi
      else
        echo "$RESPONSE"
      fi
    }
    """
    result = subprocess.run(
        ["bash", "-euc", stub + script],
        env={
            **os.environ,
            "RESPONSE": response,
            "FAIL": str(int(fail_renewal)),
            "GITHUB_REPOSITORY": "owner/repo",
            "GITHUB_RUN_ID": "123",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode, [s for s in result.stdout.splitlines() if "POST" in s]


def test_hourly_timer_arms_successor_and_starts_publisher() -> None:
    import time

    status, calls = run_clock_step(
        "clock.yml", "Renew timer and publish", str(int(time.time()) - 3480)
    )
    assert status == 0 and len(calls) == 2
    assert "/clock.yml/dispatches" in calls[0]
    assert "/core.yml/dispatches" in calls[1]
    assert all("ref=main" in call for call in calls)
    assert "inputs[scheduled]" in calls[1]


def test_failed_timer_renewal_still_publishes_this_reading() -> None:
    import time

    status, calls = run_clock_step(
        "clock.yml", "Renew timer and publish", str(int(time.time()) - 3480), True
    )
    assert status != 0 and len(calls) == 2
    assert "/core.yml/dispatches" in calls[1]


def test_hourly_timer_stops_if_wait_rule_missing() -> None:
    import time

    for created in (str(int(time.time()) - 20), "", "null"):
        status, calls = run_clock_step("clock.yml", "Renew timer and publish", created)
        assert status != 0 and not calls


def test_hourly_timer_recovery_does_not_fork_a_running_clock() -> None:
    status, calls = run_clock_step("core.yml", "Recover stopped timer", "1")
    assert status == 0 and not calls
    status, calls = run_clock_step("core.yml", "Recover stopped timer", "0")
    assert status == 0 and len(calls) == 1 and "/clock.yml/dispatches" in calls[0]


def test_scheduled_backstop_only_skips_recent_verified_publications(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pipeline

    stamp = "2026-12-21T05:00:00Z"
    previous = {"at": stamp, "id": "20261221T050000Z"}
    receipt = {"at": stamp, "verified": "2026-12-21T05:00:15Z"}
    monkeypatch.setattr(pipeline, "bucket", lambda key: json.dumps(receipt).encode())
    assert pipeline.recent_publication(previous, "2026-12-21T05:48:00Z")
    assert not pipeline.recent_publication(previous, "2026-12-21T06:00:00Z")
    assert not pipeline.recent_publication(previous, "2026-12-21T04:59:00Z")
    receipt["at"] = "2026-12-21T04:00:00Z"
    assert not pipeline.recent_publication(previous, "2026-12-21T05:48:00Z")
    monkeypatch.setattr(pipeline, "bucket", lambda key: None)
    assert not pipeline.recent_publication(previous, "2026-12-21T05:48:00Z")


def test_redundant_schedule_preserves_original_receipt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pipeline

    path = tmp_path / "output"
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    monkeypatch.setenv("GITHUB_OUTPUT", str(path))
    monkeypatch.setattr(pipeline, "seed", lambda local: ({"at": "now"}, {}))
    monkeypatch.setattr(pipeline, "recent_publication", lambda previous, now: True)
    pipeline.run("core", True)
    assert path.read_text() == "skipped=true\n"
