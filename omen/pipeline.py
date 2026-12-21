"""Single-writer publication of core readings with independent research inputs."""

import argparse
import datetime as dt
import gzip
import importlib.util
import json
import os
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

import feeds
import reading

HERE = Path(__file__).parent
spec = importlib.util.spec_from_file_location("market", HERE / "update-market-data.py")
market = importlib.util.module_from_spec(spec)
spec.loader.exec_module(market)


def encode(data: dict) -> bytes:
    return json.dumps(
        data, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode()


def bucket(key: str, body: bytes | None = None) -> bytes | None:
    account = os.environ["CLOUDFLARE_ACCOUNT_ID"]
    url = f"https://api.cloudflare.com/client/v4/accounts/{account}/r2/buckets/omen-data/objects/{key}"
    headers = {
        "Authorization": "Bearer " + os.environ["CLOUDFLARE_API_TOKEN"],
        "Content-Type": "text/csv" if key.endswith(".csv") else "application/json",
    }
    request = urllib.request.Request(
        url, data=body, method="PUT" if body is not None else "GET", headers=headers
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.read()
    except urllib.error.HTTPError as error:
        if body is None and error.code == 404:
            return None
        raise


def publish(
    summary: dict, data: dict, history: dict, snapshots: bytes, put: Callable
) -> None:
    prefix = "core/" + summary["slot"] + "/"
    put(prefix + "market-data.json", encode(data))
    put(prefix + "history.json", encode(history))
    put(prefix + "snapshots.csv", snapshots)
    edition = {
        **summary,
        "research_quality": data.get("research_quality"),
        "prices": data.get("poly", {}),
        "coverage": data.get("coverage"),
        "quality": data.get("quality"),
        "flips": data.get("reading", {}).get("flips", []),
    }
    put("editions/" + summary["id"] + ".json", encode(edition))
    summary["published"] = reading.iso()
    put("summary.json", encode(summary))


def seed(local: bool) -> tuple[dict, dict]:
    if local:
        return {}, {}
    current = json.loads(bucket("summary.json") or b"{}")
    if current:
        if current.get("slot") not in ("a", "b"):
            raise ValueError("Invalid publication pointer")
        prefix = "core/" + current["slot"] + "/"
        history = json.loads(bucket(prefix + "history.json"))
        body = bucket(prefix + "market-data.json")
        if (
            history["at"] != current["at"]
            or json.loads(body)["updated"] != current["at"]
        ):
            raise ValueError("Publication mismatch")
        Path(market.SNAP).write_bytes(bucket(prefix + "snapshots.csv"))
        Path(market.OUT).write_bytes(body)
        return current, history
    body = bucket("market-data.json")
    if (
        body
        and json.loads(body)["updated"]
        > json.loads(Path(market.OUT).read_text())["updated"]
    ):
        Path(market.OUT).write_bytes(body)
    fallback = HERE / "history.json"
    hist = json.loads(fallback.read_text()) if fallback.exists() else {}
    return {}, hist


def local_panels(data: dict) -> None:
    def panel(key: str) -> dict:
        return json.loads((HERE / key).read_text())

    for key, field in (
        ("capex-data.json", "ramp"),
        ("china-data.json", "openrouter_week"),
    ):
        try:
            src = panel(key).get(field) or {}
            if field == "ramp" and src.get("adoption_pct") is not None:
                data["adoption"] = [src["adoption_pct"], src["asof"]]
            if field == "openrouter_week" and src.get("cn_share") is not None:
                data["china"] = [round(src["cn_share"] * 100, 2), src["week"]]
        except (ValueError, OSError) as error:
            print(key, "unavailable", error)


def confirm(stamp: str, request: Callable = urllib.request.urlopen) -> dict:
    url = "https://aititsup.com/summary.json?check=" + reading.edition_id(stamp)
    probe = urllib.request.Request(
        url,
        headers={
            "User-Agent": "OMEN-Publication-Check/1.0 (+https://aititsup.com/)",
            "Accept": "application/json",
            "Cache-Control": "no-cache",
        },
    )
    with request(probe, timeout=15) as response:
        public = json.loads(response.read())
        if response.headers.get("x-omen-source") != "r2" or public.get("at") != stamp:
            raise RuntimeError("Public reading does not match the published slot")
    return {
        "at": stamp,
        "published": public.get("published"),
        "verified": reading.iso(),
    }


def recent_publication(previous: dict, now: str) -> bool:
    if not previous:
        return False
    age = dt.datetime.fromisoformat(now) - dt.datetime.fromisoformat(previous["at"])
    if not dt.timedelta() <= age < dt.timedelta(minutes=55):
        return False
    receipt = json.loads(bucket("receipts/" + previous["id"] + ".json") or b"{}")
    return receipt.get("at") == previous["at"] and bool(receipt.get("verified"))


def run(mode: str, remote: bool) -> None:
    if mode == "verify":
        if not remote:
            raise ValueError("verify requires --remote")
        current = json.loads(bucket("summary.json"))
        receipt = confirm(current["at"])
        bucket("receipts/" + current["id"] + ".json", encode(receipt))
        print("Public reading verified", receipt)
        return
    previous, hist = seed(not remote or mode == "research")
    if (
        remote
        and mode == "core"
        and os.getenv("GITHUB_EVENT_NAME") == "schedule"
        and recent_publication(previous, reading.iso())
    ):
        print("Hourly backstop found a recent verified publication", previous["at"])
        if output := os.getenv("GITHUB_OUTPUT"):
            with Path(output).open("a") as file:
                print("skipped=true", file=file)
        return
    path = Path(market.OUT)
    data = json.loads(path.read_text())
    if mode == "backup":
        if previous:
            state = bucket("core/alert-state.json")
            if state:
                Path(market.ALERT_STATE).write_bytes(state)
            reading.write(HERE / "summary.json", previous)
            reading.write(HERE / "history.json", hist)
        return
    if mode == "research":
        cache = HERE / "filings.json"
        old = HERE / "feeds.json"
        if remote:
            cache.write_bytes(bucket("private/filings.json") or b"{}")
            before = json.loads(bucket("feeds.json") or b"{}")
        else:
            before = json.loads(old.read_text()) if old.exists() else {}
        extra = market.research(data)
        local_panels(extra)
        reading.research_quality(extra, data, reading.iso())
        if remote and cache.exists():
            bucket("private/filings.json", encode(json.loads(cache.read_text())))
        china = json.loads((HERE / "china-data.json").read_text())
        detail = feeds.collect(market, before, china, reading.iso())
        if remote:
            bucket("feeds.json", encode(detail))
        else:
            reading.write(old, detail)
        if remote:
            bucket("research.json", encode(extra))
        else:
            reading.write(HERE / "research.json", extra)
        return
    if mode == "bootstrap":
        stamp = data["updated"]
        if "reading" not in data:
            r = reading.evaluate(
                market.constituents_at(stamp[:10]),
                data["poly"]["price"],
                data["server_gauge"],
                market.ROLL_FLOOR,
            )
            data["reading"] = {
                **r,
                "at": stamp,
                "cliff": data["coverage"]["next_cliff"],
                "bootstrap": True,
            }
        files = [HERE / (name + ".json") for name in ("history", "summary")]
        if all(f.exists() and json.loads(f.read_text())["at"] >= stamp for f in files):
            return
        if files[0].exists():
            hist = json.loads(files[0].read_text())
            if hist["at"] > stamp:
                raise ValueError("Bootstrap would overwrite newer history")
    else:
        if remote:
            extra = bucket("research.json")
            if extra:
                market.merge_research(data, json.loads(extra))
                reading.write(path, data)
        else:
            if (HERE / "research.json").exists():
                market.merge_research(
                    data, json.loads((HERE / "research.json").read_text())
                )
                reading.write(path, data)
            for name in ("summary", "history"):
                file = HERE / (name + ".json")
                if file.exists():
                    if name == "summary":
                        previous = json.loads(file.read_text())
                    else:
                        hist = json.loads(file.read_text())
        data, prices = market.build(core=True)
        market.append_snapshot(data, prices)
    csv = Path(market.SNAP).read_text()
    if not remote:
        local_panels(data)
        reading.research_quality(data, {}, data["updated"])
    history = (
        hist
        if mode == "bootstrap" and hist.get("at") == data["updated"]
        else reading.archive(data, hist, csv)
    )
    brief = reading.summary(data, history)
    if remote:
        brief["slot"] = "b" if previous.get("slot") == "a" else "a"
        live = json.loads(bucket("summary.json") or b"{}")
        if live.get("at") != previous.get("at") or live.get("at", "") >= brief["at"]:
            raise ValueError("Concurrent or out-of-order publication")
        if bucket("editions/" + brief["id"] + ".json") is not None:
            raise ValueError("Edition already exists")
        publish(brief, data, history, csv.encode(), bucket)
        state = bucket("core/alert-state.json")
        if state:
            Path(market.ALERT_STATE).write_bytes(state)
        if not state and not Path(market.ALERT_STATE).exists():
            reading.write(
                Path(market.ALERT_STATE), {"regime": data["server_gauge"]["regime"]}
            )
        market.check_alert(data, prices)
        bucket("core/alert-state.json", Path(market.ALERT_STATE).read_bytes())
    else:
        reading.write(HERE / "history.json", history)
        reading.write(HERE / "summary.json", brief)
        if mode != "bootstrap":
            folder = HERE / "editions"
            folder.mkdir(exist_ok=True)
            with (folder / (brief["id"] + ".json")).open("xb") as f:
                f.write(
                    encode(
                        {
                            **brief,
                            "prices": data["poly"],
                            "quality": data.get("quality"),
                            "research_quality": data.get("research_quality"),
                            "flips": data["reading"]["flips"],
                            "coverage": data["coverage"],
                        }
                    )
                )
    print(
        "Published summary",
        brief["at"],
        len(gzip.compress(encode(brief))),
        "bytes compressed",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "mode", choices=["core", "research", "backup", "bootstrap", "verify"]
    )
    parser.add_argument("--remote", action="store_true")
    args = parser.parse_args()
    if args.remote and args.mode == "bootstrap":
        parser.error("bootstrap is local only")
    run(args.mode, args.remote)
