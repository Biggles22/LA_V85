"""Publish the Åby 2026-12-05 review from its immutable prestart batch."""
from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import html
import itertools
import json
import math
import re
import subprocess
import time
import urllib.error
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from zoneinfo import ZoneInfo

from scripts.score_frozen_comparison import paired, score

ROOT = Path(__file__).resolve().parents[1]
TZ = ZoneInfo("Europe/Stockholm")
API = "https://www.atg.se/services/racinginfo/v1/api"
HISTORY = "Historik-CatBoost"
EXPANDED = "Utökad CatBoost (experimentell)"
MARKET = "Marknaden vid frysning"


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def escape(value):
    return html.escape(str(value))


def money(value):
    return f"{value:,.2f}".replace(",", " ").replace(".", ",") + " kr"


def ratio(metric):
    return f"{metric['hits']}/{metric['races']}" if metric["races"] else "Saknat"


def fetch(path):
    request = urllib.request.Request(API + path, headers={"User-Agent": "V75travet verified postrace review"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=40) as response:
                raw = response.read()
            return {"sourceUrl": API + path, "capturedAt": dt.datetime.now(TZ).isoformat(),
                    "sha256": sha256(raw), "raw": raw, "payload": json.loads(raw)}
        except urllib.error.HTTPError as error:
            if error.code not in (429, 502, 503, 504) or attempt == 2:
                raise
            time.sleep(2 * (attempt + 1))


def settle(system, pricing, races, winners, payouts):
    selections = [list(numbers) for numbers in system["selections"]]
    assert len(selections) == len(races)
    assert all(numbers and len(set(numbers)) == len(numbers) for numbers in selections)
    rows = math.prod(map(len, selections))
    cost = round(rows * pricing["rowPriceSEK"] * pricing["stakeFraction"], 2)
    assert rows == system["rows"] and cost == system["costSEK"]
    replacements = []
    for leg, (numbers, race) in enumerate(zip(selections, races), 1):
        scratched = {h["number"] for h in race["starts"] if h.get("scratched")}
        order = next(r["numbers"] for r in system["reserveOrder"] if r["leg"] == leg)
        for index, number in enumerate(numbers):
            if number in scratched:
                replacement = next(n for n in order if n not in scratched and n not in numbers)
                numbers[index] = replacement
                replacements.append({"leg": leg, "from": number, "to": replacement})
    counts = Counter(sum(number in winners[race["id"]] for number, race in zip(row, races))
                     for row in itertools.product(*selections))
    gross = round(sum(counts.get(int(correct), 0) * payout["amountSEK"] * pricing["stakeFraction"]
                      for correct, payout in payouts.items()), 2)
    missed = [leg for leg, (numbers, race) in enumerate(zip(selections, races), 1)
              if not set(numbers).intersection(winners[race["id"]])]
    return {"label": system["label"], "selections": system["selections"], "settledSelections": selections,
            "reserveOrder": system["reserveOrder"], "rows": rows, "rowPriceSEK": pricing["rowPriceSEK"],
            "stakeFraction": pricing["stakeFraction"], "costSEK": cost,
            "correctRows": {str(k): v for k, v in sorted(counts.items())}, "maxCorrect": max(counts),
            "grossPayoutSEK": gross, "netSEK": round(gross - cost, 2),
            "reserveActivated": bool(replacements), "replacements": replacements, "missedLegs": missed}


def main():
    now = dt.datetime.now(TZ)
    config = load(ROOT / "rounds.json")
    info = next(r for r in config["rounds"] if r["id"] == config["current"])
    day = now.date().isoformat()
    if info["id"] != "2026-12-05-aby":
        raise SystemExit("The editorial review in this script belongs to Åby 2026-12-05")
    if info["date"] != day or now.weekday() != 5:
        raise SystemExit("The configured round must be today's Saturday round")
    comparison = ROOT / "research/comparison" / day
    index = load(comparison / "prestart-index.json")
    batch = comparison / index["primaryBatch"]
    manifest = load(batch / "manifest.json")
    for relative, expected in manifest["files"].items():
        raw = (batch / relative).read_bytes()
        assert sha256(raw) == expected["sha256"] and len(raw) == expected["bytes"], relative
    data = load(batch / "published-data.json")
    analysis = load(batch / "analysis.json")
    models = load(batch / "models.json")
    historical = load(batch / "model.json")
    market = load(batch / "market.json")
    manual = load(batch / "manual-review.json")
    external = load(batch / "external-sources.json")
    versions = load(batch / "versions.json")
    for document in (data, analysis, models, historical, market, manual):
        assert document["snapshotId"] == index["snapshotId"]
    assert index["status"] == "SATURDAY_FINAL_PRESTART"
    deadline = dt.datetime.fromisoformat(index["bettingDeadline"])
    capture_times = [data["retrievedAt"], models["observedAt"], analysis["reviewedAt"]]
    capture_times += [s["capturedAt"] for s in external["sources"] if s.get("capturedAt")]
    assert all(dt.datetime.fromisoformat(value) < deadline for value in capture_times)
    first_commit = subprocess.check_output(
        ["git", "log", "--diff-filter=A", "--format=%H %cI", "--", str(batch.relative_to(ROOT) / "manifest.json")],
        cwd=ROOT, text=True).strip().splitlines()[-1]
    first_sha, first_at = first_commit.split(" ", 1)
    assert dt.datetime.fromisoformat(first_at) < deadline

    evidence = fetch("/games/" + index["gameId"])
    game = evidence["payload"]
    assert game["id"] == index["gameId"] and len(game["races"]) == data["legs"]
    pool = game["pools"][data["gameType"]]
    complete = game["status"] == "results" and pool["status"] == "results"
    complete = complete and all(r["status"] == "results" for r in game["races"])
    if not complete or not pool.get("result", {}).get("payouts"):
        raise SystemExit("Official results or payouts are pending; no settled report produced")
    race_evidence = list(ThreadPoolExecutor(max_workers=3).map(
        lambda r: fetch("/races/" + r["id"] + "/extended"), game["races"]))
    official = {r["id"]: r for r in game["races"]}
    frozen = {r["raceId"]: r for r in data["races"]}
    winners, race_results, late_scratches = {}, [], []
    for leg, (race, extra) in enumerate(zip(game["races"], race_evidence), 1):
        rid = race["id"]
        extended = extra["payload"]
        assert rid == extended["id"] == data["races"][leg - 1]["raceId"]
        assert race["date"] == day and race["track"]["name"] == data["track"]
        assert race["track"]["countryCode"] == "SE"
        starts = {h["number"]: h for h in race["starts"]}
        before = {h["number"]: h for h in frozen[rid]["starts"]}
        assert set(starts) == set(before)
        assert all(h["horse"]["name"] == before[n]["name"] for n, h in starts.items())
        win = race["pools"][data["gameType"]]["result"]["winners"]
        extended_winners = {h["number"] for h in extended["starts"] if h.get("result", {}).get("place") == 1}
        assert set(win) == extended_winners and win
        winners[rid] = win
        details = []
        for number in win:
            runner = starts[number]
            assert runner["result"]["place"] == 1 and not runner.get("scratched")
            details.append({"number": number, "name": runner["horse"]["name"],
                            "prestartPct": before[number]["pct"], "prestartWinOdds": before[number].get("odds"),
                            "finalOdds": runner["result"].get("finalOdds"), "result": runner["result"]})
        for number, runner in starts.items():
            if runner.get("scratched") and not before[number]["scratched"]:
                late_scratches.append({"leg": leg, "number": number})
        race_results.append({"leg": leg, "raceId": rid, "status": "verified", "deadHeat": len(win) > 1, "winners": details})
    payouts = {key: {"amountSEK": value["payout"] / 100, "systems": value.get("systems"),
                     "jackpot": value.get("jackpot", False)} for key, value in pool["result"]["payouts"].items()}
    assert set(payouts) == {str(n) for n in range(5, data["legs"] + 1)}
    output = ROOT / "efteranalys" / day
    output.mkdir(parents=True, exist_ok=True)
    for item, name in [(evidence, "official-game.json.gz")] + [(e, "official-" + e["payload"]["id"] + ".json.gz") for e in race_evidence]:
        with gzip.open(output / name, "wb") as stream:
            stream.write(item["raw"])
        item["savedAs"] = name

    rankings = {}
    for label, key in ((HISTORY, "historyScore"), (EXPANDED, "expandedScore")):
        rankings[label] = {"first": {}, "top3": {}}
        for race in models["races"]:
            rid = data["races"][race["leg"] - 1]["raceId"]
            ordered = sorted(race["horses"], key=lambda h: (-h[key], h["number"]))
            if ordered[0][key] > ordered[1][key]:
                rankings[label]["first"][rid] = [ordered[0]["number"]]
            if all(ordered[i][key] > ordered[i + 1][key] for i in range(3)):
                rankings[label]["top3"][rid] = [h["number"] for h in ordered[:3]]
            assert [h["number"] for h in ordered[:3]] == race["top3"][key]
    rankings[MARKET] = {"first": {}, "top3": {}}
    for race in market["races"]:
        ordered = sorted([h for h in frozen[race["raceId"]]["starts"] if not h["scratched"]], key=lambda h: (-h["pct"], h["number"]))
        if ordered[0]["pct"] > ordered[1]["pct"]:
            rankings[MARKET]["first"][race["raceId"]] = [ordered[0]["number"]]
        if all(ordered[i]["pct"] > ordered[i + 1]["pct"] for i in range(3)):
            rankings[MARKET]["top3"][race["raceId"]] = [h["number"] for h in ordered[:3]]
    for source in external["sources"]:
        label = source["name"]
        rankings[label] = {"first": {}, "top3": {}}
        if source["status"] != "public_numeric_index":
            continue
        for race in source.get("races", []):
            rid = race["raceId"]
            assert rid in official
            if race.get("firstChoice") is not None:
                rankings[label]["first"][rid] = [race["firstChoice"]]
            if race.get("strictOrderedTop3Eligible") and race.get("top3"):
                rankings[label]["top3"][rid] = race["top3"]
    metrics = {label: score(value["first"], value["top3"], winners) for label, value in rankings.items()}
    paired_metrics = {label: paired(value, rankings[MARKET], winners) for label, value in rankings.items() if label != MARKET}
    additions = {label: sorted(set(metrics[label]["top3"]["hitRaceIds"]) - set(metrics[MARKET]["top3"]["hitRaceIds"]))
                 for label in (HISTORY, EXPANDED)}

    def outcomes(items):
        records = []
        for item in items:
            rid = data["races"][item["leg"] - 1]["raceId"]
            runner = next(h for h in official[rid]["starts"] if h["number"] == item["number"])
            assert item["name"] == runner["horse"]["name"]
            records.append({**item, "won": item["number"] in winners[rid], "result": runner.get("result", {})})
        return {"hits": sum(h["won"] for h in records), "candidates": len(records),
                "representedLegs": len({h["leg"] for h in records}), "records": records}

    spikes = outcomes(analysis["spikeCandidates"])
    outsiders = outcomes(analysis["picks"])
    qualified = outcomes(analysis["qualifiedOutsiders"])
    highlights = [h for source in external["sources"] for h in source.get("highlights", []) if h["type"] in ("spike", "outsider")]
    travia = outcomes(highlights)
    warnings = outcomes([h for source in external["sources"] for h in source.get("highlights", []) if h["type"] == "overplayed"])
    systems = {key: settle(value, analysis["theoreticalSystems"], game["races"], winners, payouts)
               for key, value in analysis["theoreticalSystems"].items() if isinstance(value, dict) and "selections" in value}
    coupons = load(ROOT / "resultat/data.json")["rounds"]
    current_coupon = [r for r in coupons if r["date"] == day]
    assert not current_coupon, "A confirmed coupon needs explicit receipt review before publication"
    confirmed_coupon = {"status": "missing", "note": "Ingen uttryckligen bekräftad Åby-bong för 5 december finns i repot. Senaste sparade kvittot gäller 21 november."}

    prior = []
    for path in sorted((ROOT / "efteranalys").glob("*/results.json")):
        if path.parent.name < day:
            document = load(path)
            if document.get("manifestVerified") and document.get("status") == "verified_results":
                prior.append((path.parent.name, document))
    cumulative = {}
    cumulative_additions = {label: {"hits": 0, "roundsCovered": 0, "records": []} for label in (HISTORY, EXPANDED)}
    for date, document in prior + [(day, {"metrics": metrics, "races": race_results})]:
        previous_metrics = document["metrics"]
        normalized = {}
        for label, values in previous_metrics.items():
            canonical_label = MARKET if label.startswith("Marknaden") else label
            if date == "2026-11-07" and label == "Simsalabim Heat Rank":
                canonical_label = "Simsalabim redaktionell förhandsanalys"
            normalized[canonical_label] = values
        for label, values in normalized.items():
            total = cumulative.setdefault(label, {"first": {"hits": 0, "races": 0}, "top3": {"hits": 0, "races": 0}})
            for kind in ("first", "top3"):
                for count in ("hits", "races"):
                    total[kind][count] += values[kind][count]
        for label in (HISTORY, EXPANDED):
            left = normalized[label]["top3"]
            right = normalized[MARKET]["top3"]
            if "hitRaceIds" in left and "hitRaceIds" in right:
                extra_races = set(left["hitRaceIds"]) - set(right["hitRaceIds"])
                cumulative_additions[label]["hits"] += len(extra_races)
                cumulative_additions[label]["roundsCovered"] += 1
                for race_id in sorted(extra_races):
                    race = next(r for r in document["races"] if r["raceId"] == race_id)
                    cumulative_additions[label]["records"].append({"date": date, "raceId": race_id, "winners": race["winners"]})
            elif right["hits"] == right["races"] and set(left.get("legs", [])) <= set(right.get("legs", [])):
                cumulative_additions[label]["roundsCovered"] += 1
    rule_history = [document for _, document in prior if "prioritizedOutsiders" in document]
    rule_totals = {"rounds": len(rule_history) + 1,
                   "hits": sum(d["prioritizedOutsiders"]["hits"] for d in rule_history) + outsiders["hits"],
                   "candidates": sum(d["prioritizedOutsiders"]["candidates"] for d in rule_history) + outsiders["candidates"]}
    timing_end = max(capture_times, key=dt.datetime.fromisoformat)
    timing_note = ("Indexets captureWindow.finishedAt sattes före de sista externa hämtningarna. Verklig sista fångsttid var "
                   + timing_end + ". Samtliga källor och den publicerade committen föregår spelstopp.")
    result = {"publishedAt": dt.datetime.now(TZ).isoformat(), "status": "verified_results", "gameId": game["id"],
              "batchPath": str(batch.relative_to(ROOT)) + "/", "manifestVerified": True,
              "prestartSnapshotId": index["snapshotId"], "observationWindow": {"startedAt": data["retrievedAt"], "finishedAt": timing_end},
              "prestartPublishedCommit": {"sha": first_sha, "committedAt": first_at}, "prestartTimingNote": timing_note,
              "officialEvidence": {k: v for k, v in evidence.items() if k not in ("raw", "payload")},
              "officialSourceAt": pool["timestamp"], "winners": winners, "races": race_results,
              "turnoverSEK": pool["turnover"] / 100, "payouts": payouts, "lateScratches": late_scratches,
              "metrics": metrics, "pairedAgainstMarket": paired_metrics,
              "modelWinnerAdditionsOutsideMarketTop3": additions,
              "spikes": spikes, "prioritizedOutsiders": outsiders, "qualifiedOutsiders": qualified,
              "traviaPublicHighlights": travia, "externalOverplayedWarnings": warnings,
              "theoreticalSystems": systems, "confirmedUserCoupon": confirmed_coupon,
              "cumulative": {"roundDates": [date for date, _ in prior] + [day], "metrics": cumulative,
                             "modelWinnerAdditionsOutsideMarketTop3": cumulative_additions,
                             "prioritizedOutsidersNewRule": rule_totals,
                             "note": "Skilda veckoversioner och källtäckning. Kumulativ uppföljning av publicerade primärfrysningar."}}
    save(output / "results.json", result)
    save(output / "verification.json", {"verifiedAt": result["publishedAt"], "status": "verified", "gameId": game["id"],
                                         "roundId": info["id"], "prestartIndex": str((comparison / "prestart-index.json").relative_to(ROOT)),
                                         "primaryBatch": batch.name, "manifestVerified": True, "manifestFiles": len(manifest["files"]),
                                         "officialSha256": evidence["sha256"], "officialSourceAt": pool["timestamp"],
                                         "racesVerified": len(race_results), "payoutComplete": True,
                                         "deadHeats": sum(r["deadHeat"] for r in race_results), "lateScratchCount": len(late_scratches),
                                         "independentRaceEvidence": [{k: v for k, v in e.items() if k not in ("raw", "payload")} for e in race_evidence],
                                         "prestartTimingNote": timing_note})
    lessons = [
        "De tre vinnarna Twelve O’Clock, Popup Pellini och Hobart fanns bland 19 kvalificerade lågprocentare men föll bort i prioriteringen. Högst tre-regeln gav 0/3, medan hela kvalificerade mängden gav 3/19. Nästa prövning behöver skilja kandidatupptäckt från prioritering.",
        "Spikgarderingarna Karat River och Godfather gav ingen extra vinnare. Alla tre system missade avdelning 2, 4 och 7 och stannade på fyra rätt.",
        "Båda modellerna fångade Pauhunri Boko utanför marknadens topp tre. Han var över 10 procent vid lördagsfrysningen och räknas därför som utmanare i denna observation.",
        "Spikgranskningen utgick från fredagens två arbetsspikar. Neil Jung var rankad 2/1 med formproxy 1/11 och vann. Alla aktiva kandidater behöver prövas före nästa systemval.",
        "Den utökade modellens Rokka Tiger M.G. var trea med censurerat odds och svagt stöd från historikmodellen. Databrister och marknadsberoende måste granskas före systemurval.",
        "Indexets slut på observationsfönstret var tidigare än externa källors sista fångst. Efteranalysen redovisar den verkliga sluttiden utan att ändra förhandsindexet."
    ]
    save(output / "lessons.json", {"publishedAt": result["publishedAt"], "roundId": info["id"],
                                   "source": "verified frozen comparison and official ATG result", "observations": lessons,
                                   "followUp": ["Pröva prioritering och fullständig spikgranskning på kommande frysta omgångar.",
                                                "Behåll den redan beslutade skrällregelns utfall och nämnare synliga under fortsatt utvärdering.",
                                                "Registrera captureWindow.finishedAt efter sista externa hämtningen i framtida frysningar."]})

    render(output, info, data, index, models, manual, external, versions, result, lessons)
    index_path = ROOT / "efteranalys/index.html"
    page = index_path.read_text(encoding="utf-8")
    summary = f"Historik-CatBoost {ratio(metrics[HISTORY]['first'])} förstaval och {ratio(metrics[HISTORY]['top3'])} topp tre. Utökad modell {ratio(metrics[EXPANDED]['first'])} och {ratio(metrics[EXPANDED]['top3'])}. Marknaden {ratio(metrics[MARKET]['first'])} och {ratio(metrics[MARKET]['top3'])}. Arbetsspikar 1/2, prioriterade skrällar 0/3."
    panel = f'<section class="panel" aria-labelledby="next-title"><span class="badge">Resultatet verifierat</span><h2 id="next-title">Åby · 5 december 2026</h2><p>{summary}</p><a href="./{day}/">Läs veckans efteranalys →</a></section>'
    page = re.sub(r'<section class="panel" aria-labelledby="next-title">.*?</section>', panel, page, count=1)
    if f'href="./{day}/">5 december' not in page:
        page = page.replace('<h2>Rapportarkiv</h2><ul>', f'<h2>Rapportarkiv</h2><ul><li><a href="./{day}/">5 december 2026 · Åby</a> — verifierad efteranalys publicerad</li>', 1)
    index_path.write_text(page, encoding="utf-8")
    history_path = ROOT / "history/index.html"
    page = history_path.read_text(encoding="utf-8")
    article = f'<article class="round"><div class="round-date"><strong>5 december</strong>2026 · Åby</div><div><span class="round-status">Efteranalys publicerad</span><h2>Åby · V75</h2><p>{summary} Samtliga teoretiska system stannade på fyra rätt och gav 0 kr i utdelning.</p><div class="round-actions"><a class="primary" href="../efteranalys/{day}/">Läs efteranalysen</a><a href="../uppdateringar/{day}/">Bevarad lördagsrapport</a><a href="../research/comparison/{day}/prestart-index.json">Fryst förhandsunderlag</a></div></div></article>'
    if f'href="../efteranalys/{day}/"' not in page:
        page = page.replace('<section class="rounds" aria-label="Avslutade V85-omgångar">', '<section class="rounds" aria-label="Avslutade V85-omgångar">' + article, 1)
    history_path.write_text(page, encoding="utf-8")
    homepage = ROOT / "index.html"
    page = homepage.read_text(encoding="utf-8")
    if f'href="./efteranalys/{day}/"' not in page:
        page = page.replace('<main id="main">', f'<main id="main"><p class="data-notice"><a href="./efteranalys/{day}/">Efteranalys för Åby publicerad — resultat, modelljämförelse och frysta system</a></p>', 1)
    homepage.write_text(page, encoding="utf-8")
    info["review"] = f"efteranalys/{day}/"
    info["status"] = "completed"
    save(ROOT / "rounds.json", config)
    save(output / "manifest.json", {"publishedAt": result["publishedAt"], "files": {
        p.name: {"sha256": sha256(p.read_bytes()), "bytes": p.stat().st_size}
        for p in sorted(output.iterdir()) if p.is_file() and p.name != "manifest.json"}})
    print(json.dumps({"date": day, "sourceAt": pool["timestamp"], "metrics": metrics,
                      "systems": {k: {field: value[field] for field in ("costSEK", "maxCorrect", "grossPayoutSEK", "netSEK")} for k, value in systems.items()},
                      "spikes": (spikes["hits"], spikes["candidates"]), "outsiders": (outsiders["hits"], outsiders["candidates"])}, ensure_ascii=False))


def render(output, info, data, index, models, manual, external, versions, result, lessons):
    day = data["date"]
    metrics = result["metrics"]
    frozen_horses = {(r["leg"], h["number"]): h for r in data["races"] for h in r["starts"]}
    reviewed = {(h["leg"], h["number"]): h for h in manual["horses"]}
    def names(leg, numbers):
        return ", ".join(f"{n} {frozen_horses[(leg, n)]['name']}" for n in numbers)
    rows = []
    for race in result["races"]:
        leg = race["leg"]
        win = race["winners"][0]
        history = names(leg, next(r for r in models["races"] if r["leg"] == leg)["top3"]["historyScore"])
        expanded = names(leg, next(r for r in models["races"] if r["leg"] == leg)["top3"]["expandedScore"])
        rows.append(f"<tr><td>{leg}</td><td>{win['number']} {escape(win['name'])}<br>{win['prestartPct']:.2f} % vid frysning</td><td>{escape(history)}</td><td>{escape(expanded)}</td></tr>")
    metric_rows = "".join(f"<tr><td>{escape(label)}</td><td>{ratio(value['first'])}</td><td>{ratio(value['top3'])}</td></tr>" for label, value in metrics.items())
    paired_rows = "".join(f"<tr><td>{escape(label)}</td><td>{ratio(value['first']['left'])} / {ratio(value['first']['right'])}</td><td>{ratio(value['top3']['left'])} / {ratio(value['top3']['right'])}</td></tr>"
                          for label, value in result["pairedAgainstMarket"].items() if value["first"]["left"]["races"] or value["top3"]["left"]["races"])
    def outcome_cards(group):
        return "".join(f"<li>V75-{p['leg']} #{p['number']} {escape(p['name'])} — {'vann' if p['won'] else 'förlorade'}, målordning {p['result'].get('finishOrder', 'saknas')}.</li>" for p in group["records"])
    systems = "".join(f"<tr><td>{key}</td><td>{s['rows']}</td><td>{money(s['costSEK'])}</td><td>{s['maxCorrect']}</td><td>{money(s['grossPayoutSEK'])}</td><td>{money(s['netSEK'])}</td></tr>" for key, s in result["theoreticalSystems"].items())
    qualified_rows = ""
    for p in result["qualifiedOutsiders"]["records"]:
        form = p.get("formProxy")
        klass = p.get("classProxy")
        qualified_rows += f"<tr><td>V75-{p['leg']} #{p['number']} {escape(p['name'])}</td><td>{p['pct']:.2f}</td><td>{p['historicalRank']} / {p['expandedRank']}</td><td>{str(form['rank'])+'/'+str(form['covered']) if form else 'saknas'}</td><td>{str(klass['rank'])+'/'+str(klass['covered']) if klass else 'saknas'}</td><td>{p['postPosition']} / {p['distance']} m</td><td>{'Vann' if p['won'] else 'Förlorade'}</td></tr>"
    missed_cards = ""
    for race in result["races"]:
        leg = race["leg"]
        win = race["winners"][0]
        h = reviewed[(leg, win["number"])]
        if leg in (2, 4, 7):
            form = h["formProxy"]
            missed_cards += f"<article><h3>V75-{leg} {escape(win['name'])}</h3><p>{win['prestartPct']:.2f} % vid frysning, historikrank {h['historicalRank']} och utökad rank {h['expandedRank']}. Formproxy {form['rank']}/{form['covered']}, spår {h['postPosition']} över {h['distance']} meter. Hästen fanns bland de kvalificerade kandidaterna men nådde inte det prioriterade urvalet. Systemen saknade hästen.</p></article>"
    cum = result["cumulative"]["metrics"]
    cumulative_rows = "".join(f"<tr><td>{escape(label)}</td><td>{ratio(value['first'])}</td><td>{ratio(value['top3'])}</td></tr>" for label, value in cum.items() if value["first"]["races"] or value["top3"]["races"])
    addition_details = []
    for label, value in result["cumulative"]["modelWinnerAdditionsOutsideMarketTop3"].items():
        winning_names = ", ".join(winner["name"] + " " + record["date"] for record in value["records"] for winner in record["winners"])
        addition_details.append(f"{label} tillförde {value['hits']} vinnare utanför marknadens topp tre under {value['roundsCovered']} omgångar, {winning_names}.")
    cumulative_detail = " ".join(addition_details)
    sources = "".join(f"<li>{escape(s['name'])} — {escape(s['status'])}. Fångad {escape(s.get('capturedAt', 'saknad fångsttid'))}. {escape(s.get('publicationTimeText', '') or '')}</li>" for s in external["sources"])
    payout_text = ", ".join(f"{correct} rätt {money(value['amountSEK'])}" for correct, value in sorted(result["payouts"].items(), reverse=True))
    report = f'''<!doctype html>
<html lang="sv"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="theme-color" content="#123654"><title>Åby 5 december 2026 · Efteranalys | V75travet.se</title><link rel="stylesheet" href="../../site-shell.css"><link rel="stylesheet" href="../../v75-brand.css"><link rel="stylesheet" href="../reports.css"><script src="../../site-navigation.js" defer></script></head>
<body class="review-page"><a class="skip-link" href="#main">Till innehållet</a><header class="sidebar"><a class="brand" href="../../">V75travet.se</a><nav><a href="../../">Startsidan</a><a href="../../history/">Historik</a><a href="../">Efteranalys</a></nav></header><main id="main"><p class="eyebrow">Verifierade resultat · Publicerad {escape(result['publishedAt'])}</p><h1>Åby · 5 december 2026</h1><p class="intro">Historikmodellen hittade {ratio(metrics[HISTORY]['first'])} vinnare som förstaval och {ratio(metrics[HISTORY]['top3'])} inom topp tre. Utökad CatBoost nådde {ratio(metrics[EXPANDED]['first'])} och {ratio(metrics[EXPANDED]['top3'])}. En av två arbetsspikar vann, och de tre prioriterade skrällarna gav noll vinnare. Samtliga teoretiska system stannade på fyra rätt.</p>
<section class="panel"><h2>Officiellt resultat och utdelning</h2><p>{escape(payout_text)}. Omsättning {money(result['turnoverSEK'])}. ATG:s källtid {escape(result['officialSourceAt'])}, hämtad {escape(result['officialEvidence']['capturedAt'])}. Alla sju vinnare och hästidentiteter har kontrollerats även mot respektive utökade ATG-lopp. Antal döda lopp {sum(r['deadHeat'] for r in result['races'])}.</p><div class="table-wrap"><table><thead><tr><th>Avd</th><th>Vinnare</th><th>Historisk topp tre</th><th>Utökad topp tre</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div></section>
<section class="panel"><h2>Frysta prognoser och datatäckning</h2><p>Primärbatch {escape(index['primaryBatch'])}. ATG-marknaden frystes med källtid {escape(data['sourceAt'])}. {manual['activeHorsesReviewed']} aktiva hästar granskades. Båda modellerna och marknaden avser sju gemensamma lopp. Historikmodellen tränades på {versions['training']['starts']} starter till och med {versions['training']['until']}, med CatBoost {escape(versions['software']['catboost'])}. Modellpoäng är inte kalibrerade vinstchanser. Den utökade modellen använder marknad och utrustning, och publicerade historiska testmått gäller V85.</p><p>{escape(result['prestartTimingNote'])} Förhandscommit {result['prestartPublishedCommit']['sha'][:7]} publicerades {escape(result['prestartPublishedCommit']['committedAt'])}.</p><div class="table-wrap"><table><thead><tr><th>Källa</th><th>Förstaval</th><th>Strikt topp tre</th></tr></thead><tbody>{metric_rows}</tbody></table></div><p>Tipper har sju förstaval och fem strikta trior. Ties i avdelning 4 och 5 lämnas utan strikt topp tre. Travias uttryckliga spik och outsider följs nedan. Oordnade grupper saknar jämförbar strikt ranking.</p></section>
<section class="panel"><h2>Parade jämförelser med marknaden</h2><p>Varje cell visar källans träffar följt av marknadens träffar på exakt samma lopp.</p><div class="table-wrap"><table><thead><tr><th>Källa</th><th>Förstaval, källa / marknad</th><th>Topp tre, källa / marknad</th></tr></thead><tbody>{paired_rows}</tbody></table></div><p>Båda modellerna tillförde Pauhunri Boko i V75-5 utanför marknadens topp tre. Han stod på 11,90 % vid lördagsfrysningen och ingick i systemen som utmanare.</p></section>
<section class="panel"><h2>Arbetsspikar och prioriterade skrällar</h2><p>Arbetsspikar {result['spikes']['hits']}/{result['spikes']['candidates']}. Prioriterade skrällar {result['prioritizedOutsiders']['hits']}/{result['prioritizedOutsiders']['candidates']} i tre representerade lopp.</p><ul>{outcome_cards(result['spikes'])}{outcome_cards(result['prioritizedOutsiders'])}</ul><p>Travia hade Prince Harry som spik och O.M.Lewis som outsider. Båda förlorade, vilket ger 0/2 uttryckliga vinnarbud. Five Billion, som de varnade för som överspelad, förlorade också. Varningen hålls utanför vinnarbudens träffmått.</p><p>Prince Harry slutade {next(h['result']['finishOrder'] for h in result['traviaPublicHighlights']['records'] if h['type']=='spike')}. Neil Jung vann som historikmodellens tvåa och den utökade modellens etta. Han fanns som ordinarie streck i alla tre systemen. Spiklistans urvalsprocess prövade bara fredagens kandidater och behöver breddas inför nästa omgång.</p></section>
<section class="panel"><h2>De tre avgörande missarna</h2>{missed_cards}<p>Den fullständiga kvalificerade mängden gav {result['qualifiedOutsiders']['hits']}/{result['qualifiedOutsiders']['candidates']} vinnande kandidater. Prioriteringen valde lägst historikrank först, sedan lägst streck, och högst en per lopp. Spirit of Love prioriterades före Twelve O’Clock i avdelning 2 och Good Guessing före Popup Pellini i avdelning 4. Dancer Brodde tog den tredje platsen före Hobart.</p><details><summary>Samtliga kvalificerade kandidater med form, klass och utgångsläge</summary><div class="table-wrap"><table><thead><tr><th>Häst</th><th>Streck %</th><th>Historik / utökad rank</th><th>Formrank</th><th>Klassrank</th><th>Spår / distans</th><th>Utfall</th></tr></thead><tbody>{qualified_rows}</tbody></table></div></details></section>
<section class="panel"><h2>Rättning av fullständiga förhandssystem</h2><p>Radpris 0,60 kr och insatsandel 100 %. Alla tre alternativen är teoretiska system som frystes före start. Inga sena strykningar tillkom efter lördagsfrysningen och inga reserver aktiverades.</p><div class="table-wrap"><table><thead><tr><th>System</th><th>Rader</th><th>Kostnad</th><th>Bästa rad</th><th>Utdelning</th><th>Netto</th></tr></thead><tbody>{systems}</tbody></table></div><p>Alla alternativen saknade vinnarna i avdelning 2, 4 och 7. Spikmotbuden Karat River och Godfather gav ingen extra vinnare. B inom budget tog bort M.T.Tomorrows Hope, Nikki Lane, Tactical och Eugenius Face. Ingen av dem vann. Oskuret B kostade 2 160 kr mer än A. System med olika kostnad redovisas med egen insats och eget netto.</p><p>{escape(result['confirmedUserCoupon']['note'])} Den senaste bekräftade kupongen hör till en tidigare omgång och finns i resultatarkivet.</p></section>
<section class="panel"><h2>Kumulativ statistik</h2><p>Fem primärfrysningar från 7 november till 5 december, sammanlagt 38 lopp för huvudjämförelsen. Veckoversioner och källtäckning varierar. Tabellen sammanställer publicerade utfall. Simsalabim-raden avser den redaktionella förhandstexten från 7 november. Fryst verifierad Heat Rank saknas.</p><div class="table-wrap"><table><thead><tr><th>Källa</th><th>Förstaval</th><th>Topp tre</th></tr></thead><tbody>{cumulative_rows}</tbody></table></div><p>Den nya prioriterade skrällregeln har nu {result['cumulative']['prioritizedOutsidersNewRule']['hits']}/{result['cumulative']['prioritizedOutsidersNewRule']['candidates']} vinnare i två omgångar.</p><p>{escape(cumulative_detail)}</p></section>
<section class="panel"><h2>Lärdomar inför nästa omgång</h2><ul>{''.join('<li>'+escape(value)+'</li>' for value in lessons)}</ul></section>
<section class="panel"><h2>Källor och begränsningar</h2><ul>{sources}</ul><p>Förhandsmanifestets {len(load(ROOT/result['batchPath']/'manifest.json')['files'])} filer är hashkontrollerade. Officiella ATG-svar är sparade med verkliga hämtningstider och kontrollsummor. Förhandsunderlag som saknas redovisas som saknat.</p><p><a href="https://www.atg.se/spel/{day}/V75/aby">ATG:s omgång</a> · <a href="./results.json">Resultat och mätetal</a> · <a href="./verification.json">Verifiering</a> · <a href="./lessons.json">Lärdomar</a> · <a href="../../research/comparison/{day}/prestart-index.json">Primärt förhandsindex</a> · <a href="../../uppdateringar/{day}/">Bevarad lördagsrapport</a> · <a href="../../resultat/">Bekräftade kuponger</a></p></section><footer>V75travet.se · <a href="../">Alla efteranalyser</a> · <a href="../../history/">Historik</a></footer></main></body></html>'''
    (output / "index.html").write_text(report, encoding="utf-8")


if __name__ == "__main__":
    main()
