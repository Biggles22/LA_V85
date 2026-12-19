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
        if source["status"] not in {"public_numeric_index", "public_ordered_ranking"}:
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
    confirmed_coupon = {"status": "missing", "note": "Bekräftad kupong för denna omgång saknas i repot."}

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
        f"Prioriterade skrällar gav {outsiders['hits']}/{outsiders['candidates']}, hela kvalificerade mängden {qualified['hits']}/{qualified['candidates']}. Urval och upptäckt följs separat.",
        f"Arbetsspikarna gav {spikes['hits']}/{spikes['candidates']}. Ekonomiskt utfall för spik och gardering redovisas per system.",
        "Modellernas tillskott utanför marknadens topp tre redovisas med race-ID och separat kumulativ statistik."
    ]
    save(output / "lessons.json", {"publishedAt": result["publishedAt"], "roundId": info["id"],
                                   "source": "verified frozen comparison and official ATG result", "observations": lessons,
                                   "followUp": ["Pröva prioritering och fullständig spikgranskning på kommande frysta omgångar.",
                                                "Behåll den redan beslutade skrällregelns utfall och nämnare synliga under fortsatt utvärdering.",
                                                "Registrera captureWindow.finishedAt efter sista externa hämtningen i framtida frysningar."]})

    render(output, info, data, index, models, manual, external, versions, result, lessons)
    index_path = ROOT / "efteranalys/index.html"
    page = index_path.read_text(encoding="utf-8")
    summary = f"Historik-CatBoost {ratio(metrics[HISTORY]['first'])} förstaval och {ratio(metrics[HISTORY]['top3'])} topp tre. Utökad modell {ratio(metrics[EXPANDED]['first'])} och {ratio(metrics[EXPANDED]['top3'])}. Marknaden {ratio(metrics[MARKET]['first'])} och {ratio(metrics[MARKET]['top3'])}. Arbetsspikar {spikes['hits']}/{spikes['candidates']}, prioriterade skrällar {outsiders['hits']}/{outsiders['candidates']}."
    panel = f'<section class="panel" aria-labelledby="next-title"><span class="badge">Resultatet verifierat</span><h2 id="next-title">{escape(data['track'])} · {day}</h2><p>{summary}</p><a href="./{day}/">Läs veckans efteranalys →</a></section>'
    page = re.sub(r'<section class="panel" aria-labelledby="next-title">.*?</section>', panel, page, count=1)
    if f'href="./{day}/">5 december' not in page:
        page = page.replace('<h2>Rapportarkiv</h2><ul>', f'<h2>Rapportarkiv</h2><ul><li><a href="./{day}/">{day} · {escape(data['track'])}</a> — verifierad efteranalys publicerad</li>', 1)
    index_path.write_text(page, encoding="utf-8")
    history_path = ROOT / "history/index.html"
    page = history_path.read_text(encoding="utf-8")
    article = f'<article class="round"><div class="round-date"><strong>{day}</strong>{escape(data['track'])}</div><div><span class="round-status">Efteranalys publicerad</span><h2>{escape(data['track'])} · V75</h2><p>{summary}</p><div class="round-actions"><a class="primary" href="../efteranalys/{day}/">Läs efteranalysen</a><a href="../uppdateringar/{day}/">Bevarad lördagsrapport</a><a href="../research/comparison/{day}/prestart-index.json">Fryst förhandsunderlag</a></div></div></article>'
    if f'href="../efteranalys/{day}/"' not in page:
        page = page.replace('<section class="rounds" aria-label="Avslutade V85-omgångar">', '<section class="rounds" aria-label="Avslutade V85-omgångar">' + article, 1)
    history_path.write_text(page, encoding="utf-8")
    homepage = ROOT / "index.html"
    page = homepage.read_text(encoding="utf-8")
    if f'href="./efteranalys/{day}/"' not in page:
        page = page.replace('<main id="main">', f'<main id="main"><p class="data-notice"><a href="./efteranalys/{day}/">Efteranalys publicerad — resultat, modelljämförelse och frysta system</a></p>', 1)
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
    def table(headers, rows):
        return '<div class="table-wrap"><table><tr>'+''.join('<th>'+escape(h)+'</th>' for h in headers)+'</tr>'+''.join('<tr>'+''.join('<td>'+escape(c)+'</td>' for c in row)+'</tr>' for row in rows)+'</table></div>'
    metrics=result['metrics']
    content=table(['Källa','Förstaval','Topp tre'],[(k,ratio(v['first']),ratio(v['top3'])) for k,v in metrics.items()])
    content+='<h2>Parade jämförelser med marknaden</h2>'+table(['Källa','Förstaval källa / marknad','Topp tre källa / marknad'],[(k,ratio(v['first']['left'])+' / '+ratio(v['first']['right']),ratio(v['top3']['left'])+' / '+ratio(v['top3']['right'])) for k,v in result['pairedAgainstMarket'].items()])
    content+='<h2>Vinnare och utdelning</h2>'+table(['Avd','Vinnare'],[(r['leg'],', '.join(str(w['number'])+' '+w['name'] for w in r['winners'])) for r in result['races']])
    content+='<p>'+escape(', '.join(k+' rätt '+money(v['amountSEK']) for k,v in result['payouts'].items()))+'</p>'
    for key,label in [('spikes','Arbetsspikar'),('prioritizedOutsiders','Prioriterade skrällar'),('qualifiedOutsiders','Alla kvalificerade skrällkandidater'),('traviaPublicHighlights','Travias publicerade höjdpunkter')]:
        v=result[key]
        content+=f"<h2>{label}</h2><p>{v['hits']}/{v['candidates']} vinnande kandidater i {v['representedLegs']} lopp.</p>"
        content+=table(['Avd','Häst','Utfall','Förhandsbedömning'],[(h['leg'],str(h['number'])+' '+h['name'],'Vann' if h['won'] else 'Förlorade',h.get('reason','Offentlig höjdpunkt')) for h in v['records']])
    content+='<h2>Teoretiska förhandssystem</h2>'+table(['Alternativ','Kostnad','Bästa rad','Utdelning','Netto'],[(k,money(v['costSEK']),v['maxCorrect'],money(v['grossPayoutSEK']),money(v['netSEK'])) for k,v in result['theoreticalSystems'].items()])
    content+='<p>'+escape(result['confirmedUserCoupon']['note'])+'</p>'
    content+='<h2>Modellernas tillskott utanför marknadens topp tre</h2><p>'+escape(str(result['modelWinnerAdditionsOutsideMarketTop3']))+'</p>'
    content+='<h2>Kumulativ uppföljning</h2>'+table(['Källa','Förstaval','Topp tre'],[(k,ratio(v['first']),ratio(v['top3'])) for k,v in result['cumulative']['metrics'].items()])
    content+='<h2>Lärdomar</h2><ul>'+''.join('<li>'+escape(x)+'</li>' for x in lessons)+'</ul>'
    content+='<h2>Källor och begränsningar</h2><p>Modellpoäng är inte kalibrerade vinstchanser. Historiska testmått avser V85. Oordnade grupper och olösta ties saknar jämförbar strikt topp tre. Döda lopp räknas en gång per avdelning.</p><p>'+escape(result['prestartTimingNote'])+'</p><ul>'+''.join('<li>'+escape(x['name']+' — '+x['status']+' — '+str(x.get('capturedAt','saknat')) )+'</li>' for x in external['sources'])+'</ul>'
    content+='<p><a href="./results.json">Fullständiga mätetal, källbevis, form, klass, spår och systemrättning</a> · <a href="./verification.json">Verifiering</a> · <a href="../../uppdateringar/'+data['date']+'/">Förhandsrapport</a></p>'
    page=f"""<!doctype html><html lang="sv"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{escape(data['track'])} {data['date']} — efteranalys</title><link rel="stylesheet" href="../../site-shell.css"><link rel="stylesheet" href="../../v75-brand.css"><link rel="stylesheet" href="../reports.css"><script src="../../site-navigation.js" defer></script></head><body class="review-page"><main style="overflow-wrap:anywhere"><a href="../">Alla efteranalyser</a><h1>{escape(data['track'])} {data['date']} — efteranalys</h1><p>Publicerad {escape(result['publishedAt'])}. ATG-källtid {escape(result['officialSourceAt'])}, hämtad {escape(result['officialEvidence']['capturedAt'])}. Primär förhandsbatch {index['primaryBatch']}. {manual['activeHorsesReviewed']} granskade hästar.</p>{content}</main></body></html>"""
    (output/'index.html').write_text(page)

if __name__ == "__main__":
    main()
