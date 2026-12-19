#!/usr/bin/env python3
"""Freeze and publish the current Saturday prestart observation."""
from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import html
import itertools
import json
import math
import re
import shutil
import subprocess
from pathlib import Path
from zoneinfo import ZoneInfo

from external_prestart import capture as capture_external
from preview_changes import compare

ROOT = Path(__file__).resolve().parents[1]
TZ = ZoneInfo("Europe/Stockholm")


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def dump(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def digest(path: Path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def esc(value):
    return html.escape(str(value))


def main():
    now = dt.datetime.now(TZ)
    if now.weekday() != 5:
        raise SystemExit("Saturday publisher may only run on Saturday")
    cfg = load(ROOT / "rounds.json")
    info = next(r for r in cfg["rounds"] if r["id"] == cfg["current"])
    round_dir = ROOT / "rounds" / info["id"]
    data = load(round_dir / "data.json")
    form = load(round_dir / "form.json")
    historical = load(round_dir / "model.json")
    deadline = dt.datetime.fromisoformat(data["startTime"])
    if now >= deadline:
        raise SystemExit("Betting deadline has passed; refusing a new prestart forecast")
    if data["date"] != now.date().isoformat() or data["track"] != info["track"]:
        raise SystemExit("Current round is not today's configured Swedish Saturday round")

    comparison_dir = ROOT / "research" / "comparison" / data["date"]
    candidates = sorted(p.parent for p in comparison_dir.glob("*/models.json") if not (p.parent / "manifest.json").exists())
    if len(candidates) != 1:
        raise SystemExit(f"Expected one unpublished model batch, found {len(candidates)}")
    batch = candidates[0]
    models = load(batch / "models.json")
    for doc, label in ((form, "form"), (historical, "historical model"), (models, "model comparison")):
        if doc["snapshotId"] != data["snapshotId"]:
            raise SystemExit(f"{label} is not bound to the current snapshot")
    if not (data["gameId"] == historical["gameId"] == models["gameId"]):
        raise SystemExit("gameId mismatch")

    # Use only genuinely published, immutable preceding observations.
    # A missing Thursday/Friday run must not block a verified Saturday capture.
    previous_batches = {}
    for previous in sorted(comparison_dir.glob("*/manifest.json")):
        folder = previous.parent
        old_data = load(folder / "published-data.json")
        old_models = load(folder / "models.json")
        old_analysis = load(folder / "analysis.json")
        if old_data["gameId"] != data["gameId"] or old_models["snapshotId"] != old_data["snapshotId"]:
            continue
        old_time = dt.datetime.fromisoformat(old_data["retrievedAt"]).astimezone(TZ)
        if old_time >= dt.datetime.fromisoformat(data["retrievedAt"]) or old_time >= deadline:
            continue
        day_label = {3: "torsdag", 4: "fredag", 5: "tidigare-lordag"}.get(old_time.weekday())
        if day_label:
            for relative, expected in load(previous)["files"].items():
                assert digest(folder / relative) == expected["sha256"]
            previous_batches[day_label] = (folder, old_data, old_models, old_analysis)
    comparisons = {}
    for day, (folder, old_data, old_models, _) in previous_batches.items():
        comparisons[day] = compare(old_data, data, old_models, models)
        comparisons[day]["previousBatch"] = folder.name
        dump(batch / f"changes-from-{day}.json", comparisons[day])
    baseline = previous_batches.get("fredag") or previous_batches.get("torsdag") or previous_batches.get("tidigare-lordag")
    friday_data = baseline[1] if baseline else {"races": [], "snapshotId": None, "turnoverSEK": None}
    friday_models = baseline[2] if baseline else {"races": []}
    friday_analysis = baseline[3] if baseline else {"spikeCandidates": []}
    friday_report = (dt.datetime.fromisoformat(friday_data["retrievedAt"]).astimezone(TZ).date().isoformat()
                     if baseline else None)
    comparison_note = ("Torsdags- och fredagsunderlag saknas i aktuell main; inga förändringar från dessa dagar kan verifieras."
                       if not any(k in comparisons for k in ("torsdag", "fredag")) else
                       "Jämförelser visas endast där en verklig tidigare frysning finns.")
    comparison_html = "<p>" + esc(comparison_note) + "</p>"
    for missing_day in ("torsdag", "fredag"):
        if missing_day not in comparisons:
            comparison_html += f"<p>{missing_day.capitalize()}: verifierat förhandsunderlag saknas.</p>"
    for day, result in comparisons.items():
        comparison_html += (f"<p>{esc(day)}: {result['previousSourceAt']}. Omsättning "
                            f"{result['previousTurnoverSEK']:,.0f} → {data['turnoverSEK']:,.0f} kr. "
                            f"<a href='{{PREFIX}}changes-from-{day}.json'>Fullständiga ändringar</a>.</p>")
    latest_coupon = max(load(ROOT / "resultat/data.json")["rounds"], key=lambda r: r["date"])
    budget_limit = latest_coupon["costSEK"]
    # Official ATG pricing for the relaunched V75, used only for the theoretical calculation.
    row_price = .6
    price_url = "https://atg-extern.kb.kundo.se/guide/v75-ar-tillbaka-28-november-2026?category=hast"
    if data["gameType"] != "V75":
        raise SystemExit("Verify the current game type's row price before pricing systems")

    races = {r["leg"]: r for r in data["races"]}
    form_horses = {(r["leg"], h["number"]): h for r in form["races"] for h in r["horses"]}
    model_horses = {(r["leg"], h["number"]): h for r in models["races"] for h in r["horses"]}
    friday_starts = {(r["leg"], h["number"]): h for r in friday_data["races"] for h in r["starts"]}
    friday_model_horses = {(r["leg"], h["number"]): h for r in friday_models["races"] for h in r["horses"]}

    def active(leg):
        return [h for h in races[leg]["starts"] if not h["scratched"]]

    def horse(leg, number):
        return next(h for h in races[leg]["starts"] if h["number"] == number)

    def name(leg, number):
        return horse(leg, number)["name"]

    def proxy(leg, number, key):
        values = {h["number"]: form_horses[(leg, h["number"])]["scores"].get(key) for h in active(leg)}
        values = {n: v for n, v in values.items() if isinstance(v, (int, float))}
        if number not in values:
            return None
        return {"rank": 1 + sum(v > values[number] for v in values.values()), "covered": len(values),
                "cutoff": math.ceil(len(values) / 3), "value": values[number]}

    market_races, reserves, reviewed, qualified = [], [], [], []
    for leg in range(1, data["legs"] + 1):
        ordered = sorted(active(leg), key=lambda h: (-h["pct"], h["number"]))
        market_races.append({"leg": leg, "raceId": races[leg]["raceId"],
                             "top3": [{"number": h["number"], "name": h["name"], "pct": h["pct"]} for h in ordered[:3]],
                             "strictOrderedTop3Eligible": len(ordered) > 3 and all(ordered[i]["pct"] > ordered[i+1]["pct"] for i in range(3))})
        reserves.append({"leg": leg, "numbers": [h["number"] for h in ordered],
                         "basis": "ATG streckandel fallande; startnummer bryter lika värde"})
        field = len(ordered)
        for h in ordered:
            m = model_horses[(leg, h["number"])]
            f = form_horses[(leg, h["number"])]
            form_proxy, class_proxy = proxy(leg, h["number"], "form"), proxy(leg, h["number"], "class")
            opponents = [x["name"] for x in ordered if x["number"] != h["number"]][:2]
            reason = (f"Historikrank {m['historyScoreRank']}, utökad rank {m['expandedScoreRank']}; "
                      f"{m['prestartFeatures'].get('win5')} segrar och {m['prestartFeatures'].get('top3_5')} topp tre i femstartersunderlaget.")
            if form_proxy:
                reason += f" Formproxy {form_proxy['rank']}/{form_proxy['covered']}."
            if class_proxy:
                reason += f" Klassproxy {class_proxy['rank']}/{class_proxy['covered']}."
            reason += f" Kusk: {h['driver']}."
            equipment = m.get("equipment") or {}
            for key, label in (("front_shoe", "fram"), ("back_shoe", "bak")):
                value = equipment.get(key)
                reason += " Anmält " + ("skor " if value == 1 else "barfota " if value == 0 else "okänt ") + label + "."
            if m["prestartFeatures"].get("days_off") is not None:
                reason += f" {m['prestartFeatures']['days_off']} dagar sedan senaste start."
            risk = (f"Motbud: {', '.join(opponents)}. Spår {h['postPosition']}, {h['distance']} meter "
                    f"{races[leg]['startMethod']}; faktisk spetschans och dagsform är inte verifierade.")
            if h["distance"] > races[leg]["distance"]:
                risk += f" Tillägg {h['distance'] - races[leg]['distance']} meter från grunddistansen."
            if races[leg]["startMethod"] == "auto" and h["postPosition"] >= 9:
                risk += " Bakspår bakom bilen ökar beroendet av ryggar och tempo."
            if races[leg]["startMethod"] == "auto" and 6 <= h["postPosition"] <= 8:
                risk += " Yttre spår kan ge en krävande väg in i första sväng."
            if h.get("oddsCapped"):
                risk += " ATG:s vinnarodds är censurerat vid 99,99."
            if m["expandedScoreRank"] > 6:
                risk += " Den utökade modellen ger svagt stöd."
            item = {**h, "leg": leg, "historicalRank": m["historyScoreRank"],
                    "expandedRank": m["expandedScoreRank"], "formProxy": form_proxy,
                    "classProxy": class_proxy, "lastFive": f.get("lastFive", []),
                    "equipment": m.get("equipment"), "reason": reason, "risk": risk,
                    "sources": [data["sourceUrl"], f"https://www.atg.se/services/racinginfo/v1/api/races/{races[leg]['raceId']}/extended"]}
            reviewed.append(item)
            proofs = []
            for kind, value in (("form", form_proxy), ("class", class_proxy)):
                if value and value["covered"] >= math.ceil(field / 2) and value["rank"] <= value["cutoff"]:
                    proofs.append({"type": kind, **value})
            if h["pct"] < 10 and m["historyScoreRank"] <= 6 and proofs:
                qualified.append({**item, "qualifyingProxies": proofs})

    qualified.sort(key=lambda h: (h["historicalRank"], h["pct"], h["leg"], h["number"]))
    picks, used_legs = [], set()
    for item in qualified:
        if item["leg"] not in used_legs and len(picks) < 3:
            picks.append({**item, "type": "outsider"})
            used_legs.add(item["leg"])

    previous_spikes = {(s["leg"], s["number"]) for s in friday_analysis.get("spikeCandidates", [])}
    if not baseline:
        # Same consensus rule as the weekly preview, but on today's real snapshot.
        consensus = [(r["leg"], r["top3"]["historyScore"][0]) for r in models["races"]
                     if r["top3"]["historyScore"][0] == r["top3"]["expandedScore"][0]]
        consensus.sort(key=lambda pair: (-horse(*pair)["pct"], pair[0]))
        previous_spikes = set(consensus[:2])
    spikes = []
    for leg, number in sorted(previous_spikes):
        if horse(leg, number)["scratched"]:
            continue
        race_models = next(r for r in models["races"] if r["leg"] == leg)
        if race_models["top3"]["historyScore"][0] != number or race_models["top3"]["expandedScore"][0] != number:
            continue
        if any(sum(h[key] == model_horses[(leg, number)][key] for h in race_models["horses"]) > 1
               for key in ("historyScore", "expandedScore")):
            continue
        ordered = sorted(active(leg), key=lambda h: (-h["pct"], h["number"]))
        opponents = [h for h in ordered if h["number"] != number][:2]
        item = next(h for h in reviewed if h["leg"] == leg and h["number"] == number)
        lead = model_horses[(leg, number)]["prestartFeatures"]
        extra = " Positionen efter voltstarten avgör hur mycket mark hästen behöver ta in." if races[leg]["startMethod"] == "volte" else " Positionen in i första sväng kan avgöra. Det främsta motbudet tas med i system B."
        if lead.get("days_off") is not None:
            extra += f" {lead['days_off']} dagar sedan senaste start."
        spikes.append({**item, "type": "spike", "challengers": [h["name"] for h in opponents],
                       "opponents": [{"number": h["number"], "name": h["name"], "pct": h["pct"]} for h in opponents],
                       "reason": item["reason"] + " Förstaval i båda modellerna i lördagens snapshot.",
                       "risk": item["risk"] + extra})

    spike_by_leg = {s["leg"]: s for s in spikes}
    selections = []
    for leg in range(1, data["legs"] + 1):
        race_models = next(r for r in models["races"] if r["leg"] == leg)
        ordered_market = [h["number"] for h in sorted(active(leg), key=lambda h: (-h["pct"], h["number"]))[:3]]
        combined = list(dict.fromkeys(race_models["top3"]["historyScore"] + race_models["top3"]["expandedScore"] + ordered_market))
        selections.append([spike_by_leg[leg]["number"]] if leg in spike_by_leg else combined[:5])
    while math.prod(map(len, selections)) * row_price > budget_limit:
        choices = [(len(nums), i) for i, nums in enumerate(selections) if len(nums) > 1 and i + 1 not in spike_by_leg]
        if not choices:
            raise SystemExit("Cannot fit theoretical A system within the latest confirmed coupon budget")
        _, index = max(choices)
        selections[index].pop()

    system_a = [list(nums) for nums in selections]
    system_b = [list(nums) for nums in selections]
    for spike in spikes:
        opponent = spike["opponents"][0]["number"]
        if opponent not in system_b[spike["leg"] - 1]:
            system_b[spike["leg"] - 1].append(opponent)

    a_rows = math.prod(map(len, system_a))
    mutable_legs = [i for i in range(data["legs"]) if i + 1 not in spike_by_leg]
    best = None
    for counts in itertools.product(*(range(1, len(system_b[i]) + 1) for i in mutable_legs)):
        trial = [list(nums) for nums in system_b]
        for i, count in zip(mutable_legs, counts):
            trial[i] = trial[i][:count]
        rows = math.prod(map(len, trial))
        if rows > a_rows:
            continue
        ratios = [count / len(system_b[i]) for i, count in zip(mutable_legs, counts)]
        score = (rows, min(ratios), sum(counts))
        if best is None or score > best[0]:
            best = (score, trial)
    if best is None:
        raise SystemExit("No within-budget B system could be constructed")
    system_budget = best[1]
    removed = [{"leg": leg, "number": number, "name": name(leg, number)}
               for leg, (full, kept) in enumerate(zip(system_b, system_budget), 1) for number in full[len(kept):]]

    def system(label, values):
        rows = math.prod(map(len, values))
        return {"label": label, "selections": values, "reserveOrder": [{**r, "numbers": [n for n in r["numbers"] if n not in values[r["leg"]-1]]} for r in reserves], "rows": rows,
                "costSEK": round(rows * row_price, 2)}

    systems = {"rowPriceSEK": row_price, "rowPriceSource": price_url, "stakeFraction": 1.0, "budgetExampleSEK": round(a_rows * row_price, 2),
               "budgetSource": f"Senast bekräftad kupong {latest_coupon['date']}: {budget_limit:.2f} kr. Kostnaden för A jämförs med B.",
               "A": system(f"{len(spikes)} arbetsspikar", system_a),
               "BUncut": system("Spikmotbud tillagda; övriga streck kvar", system_b),
               "BWithinBudget": {**system("Spikmotbud tillagda inom A:s kostnad", system_budget), "removedToFit": removed}}

    analysis = {"schemaVersion": 1, "version": f"{data['date']}-saturday-final", "roundId": data["roundId"],
                "gameId": data["gameId"], "snapshotId": data["snapshotId"], "sourceAt": data["sourceAt"],
                "reviewedAt": now.isoformat(), "status": "SATURDAY_FINAL_PRESTART", "picks": picks,
                "spikeCandidates": spikes, "qualifiedOutsiders": qualified,
                "outsiderRuleSource": "efteranalys/2026-11-21/lessons.json#followUp",
                "theoreticalSystems": systems,
                "limitations": ["Modellpoäng är inte kalibrerade vinstchanser.",
                                "Den utökade modellen är experimentell och marknadspåverkad.",
                                "Vinnarodds, streck och omsättning kan ändras efter snapshoten."]}
    dump(round_dir / "analysis.json", analysis)
    dump(batch / "analysis.json", analysis)
    dump(batch / "manual-review.json", {"snapshotId": data["snapshotId"], "reviewedAt": now.isoformat(),
                                        "activeHorsesReviewed": len(reviewed), "horses": reviewed})
    market = {"capturedAt": data["retrievedAt"], "sourceAt": data["sourceAt"],
              "snapshotId": data["snapshotId"], "races": market_races}
    dump(batch / "market.json", market)
    external = capture_external(data)
    finished = dt.datetime.now(TZ)
    if finished >= deadline:
        raise SystemExit("Source capture finished after the deadline")
    if any(source.get("capturedAt") and dt.datetime.fromisoformat(source["capturedAt"]) >= deadline
           for source in external["sources"]):
        raise SystemExit("External source capture is late")
    external["schemaVersion"] = 1
    external["roundId"] = data["roundId"]
    dump(batch / "external-sources.json", external)

    changes, new_scratches = [], []
    for leg in range(1, data["legs"] + 1):
        for current in races[leg]["starts"]:
            before = friday_starts.get((leg, current["number"]))
            if not before:
                continue
            if current["scratched"] and not before["scratched"]:
                new_scratches.append({"leg": leg, "number": current["number"], "name": current["name"]})
            if not current["scratched"] and abs(current["pct"] - before["pct"]) >= 1:
                changes.append({"leg": leg, "number": current["number"], "name": current["name"],
                                "type": "marketPct", "before": before["pct"], "after": current["pct"]})
            if current.get("driver") != before.get("driver"):
                changes.append({"leg": leg, "number": current["number"], "name": current["name"],
                                "type": "driver", "before": before.get("driver"), "after": current.get("driver")})
            old_model = friday_model_horses.get((leg, current["number"]))
            new_model = model_horses.get((leg, current["number"]))
            if old_model and new_model and old_model.get("equipment") != new_model.get("equipment"):
                changes.append({"leg": leg, "number": current["number"], "name": current["name"],
                                "type": "equipment", "before": old_model.get("equipment"),
                                "after": new_model.get("equipment")})
    verification = {"verifiedAt": now.isoformat(), "sourceAt": data["sourceAt"], "retrievedAt": data["retrievedAt"],
                    "gameId": data["gameId"], "snapshotId": data["snapshotId"], "date": data["date"],
                    "track": data["track"], "raceIds": [races[l]["raceId"] for l in races],
                    "active": len(reviewed), "scratched": sum(h["scratched"] for r in races.values() for h in r["starts"]),
                    "deadline": data["startTime"], "turnoverSEK": data["turnoverSEK"],
                    "changesSinceFriday": changes if "fredag" in previous_batches else None, "newScratchesSinceFriday": new_scratches if "fredag" in previous_batches else None,
                    "fridaySnapshotId": previous_batches["fredag"][1]["snapshotId"] if "fredag" in previous_batches else None, "priorComparisonStatus": comparison_note}
    dump(batch / "verification.json", verification)
    if "fredag" in previous_batches:
        dump(batch / "changes-since-friday.json", {"comparedAt": now.isoformat(), "previousTurnoverSEK": previous_batches["fredag"][1]["turnoverSEK"],
                                                  "turnoverSEK": data["turnoverSEK"], "changes": changes,
                                                  "newScratches": new_scratches})
    versions = {"capturedAt": now.isoformat(), "software": historical["software"],
                "parameters": historical["parameters"], "training": historical["training"],
                "codeCommitAtRunStart": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
                "scriptSha256": {n: digest(ROOT / "scripts" / n) for n in
                                 ("publish_saturday_prestart.py", "preview_changes.py", "external_prestart.py", "rank_current_catboost.py", "compare_current_models.py")},
                "validationScope": "V85_ONLY; V75 application prospective"}
    for filename in versions["scriptSha256"]:
        shutil.copy2(ROOT / "scripts" / filename, batch / "raw" / filename)
    versions["dependencyLock"] = (ROOT / "scripts/requirements-current-model.txt").read_text().splitlines()
    dump(batch / "versions.json", versions)
    for source, destination in ((round_dir / "data.json", batch / "published-data.json"),
                                (round_dir / "form.json", batch / "form.json"),
                                (round_dir / "model.json", batch / "model.json")):
        shutil.copy2(source, destination)
    for path in (batch / "raw").glob("*.json"):
        with path.open("rb") as source, gzip.open(str(path) + ".gz", "wb") as destination:
            shutil.copyfileobj(source, destination)
        path.unlink()

    batch_id = batch.name
    dump(comparison_dir / "prestart-index.json", {
        "schemaVersion": 1, "roundId": data["roundId"], "gameId": data["gameId"],
        "bettingDeadline": data["startTime"], "primaryBatch": batch_id, "selectedAt": now.isoformat(),
        "snapshotId": data["snapshotId"], "observedAt": models["observedAt"], "sourceAt": data["sourceAt"],
        "status": "SATURDAY_FINAL_PRESTART", "captureWindow": {"startedAt": min((models["runStartedAt"], data["retrievedAt"]), key=dt.datetime.fromisoformat), "finishedAt": finished.isoformat()},
        "files": {key: f"{batch_id}/{value}" for key, value in {
            "manifest": "manifest.json", "analysis": "analysis.json", "manualReview": "manual-review.json",
            "market": "market.json", "models": "models.json", "externalSources": "external-sources.json",
            "verification": "verification.json", "versions": "versions.json"}.items()},
        "note": "Primär lördagsobservation före verifierat spelstopp. Bedömningarna är preliminära och tidigare frysningar överskrivs inte."
    })

    def model_names(leg, key):
        numbers = next(r for r in models["races"] if r["leg"] == leg)["top3"][key]
        return ", ".join(f"{number} {name(leg, number)}" for number in numbers)

    model_rows, race_reviews = [], []
    for leg in range(1, data["legs"] + 1):
        market_text = ", ".join(f"{h['number']} {h['name']} ({h['pct']:.2f} %)" for h in market_races[leg - 1]["top3"])
        model_rows.append(f"<tr><td>{leg}</td><td>{esc(model_names(leg, 'historyScore'))}</td><td>{esc(model_names(leg, 'expandedScore'))}</td><td>{esc(market_text)}</td></tr>")
        favorite = market_races[leg - 1]["top3"][0]
        fm = model_horses[(leg, favorite["number"])]
        race_reviews.append(f"<article class='panel'><h3>V75-{leg} · {races[leg]['distance']} meter {esc(races[leg]['startMethod'])}</h3><p>Favorit: {favorite['number']} {esc(favorite['name'])} ({favorite['pct']:.2f} %), historikrank {fm['historyScoreRank']}, utökad rank {fm['expandedScoreRank']}.</p><p>Historiketta: {esc(model_names(leg, 'historyScore').split(', ')[0])}. Faktisk spetschans och dagsform är inte verifierade.</p></article>")
    def system_text(values):
        return " / ".join(",".join(map(str, nums)) for nums in values)
    system_rows = "".join(f"<tr><td>{key}</td><td>{system_text(value['selections'])}</td><td>{value['rows']}</td><td>{value['costSEK']:.2f} kr</td></tr>"
                          for key, value in systems.items() if isinstance(value, dict) and "selections" in value)
    pick_cards = "".join(f"<article class='panel'><h3>V75-{p['leg']} #{p['number']} {esc(p['name'])} · {p['pct']:.2f} %</h3><p>{esc(p['reason'])}</p><p><strong>Risk:</strong> {esc(p['risk'])}</p></article>" for p in picks)
    spike_cards = "".join(f"<article class='panel'><h3>V75-{s['leg']} #{s['number']} {esc(s['name'])} · {s['pct']:.2f} %</h3><p>{esc(s['reason'])}</p><p><strong>Motbud:</strong> {esc(', '.join(str(o['number']) + ' ' + o['name'] for o in s['opponents']))}. <strong>Risk:</strong> {esc(s['risk'])}</p></article>" for s in spikes)
    scratch_text = ", ".join(f"V75-{s['leg']} #{s['number']} {s['name']}" for s in new_scratches) or "inga nya"
    change_items = "".join(f"<li>V75-{c['leg']} #{c['number']} {esc(c['name'])}: {esc(c['type'])} {esc(c['before'])} → {esc(c['after'])}</li>" for c in changes[:20])
    removed_text = ", ".join(f"V75-{r['leg']} #{r['number']} {r['name']}" for r in removed)
    source_lines = []
    for source in external["sources"]:
        detail = source["status"]
        if source.get("highlights"):
            detail += ": " + ", ".join(f"{h['type']} V75-{h['leg']} #{h['number']} {h['name']}" for h in source["highlights"])
        if source.get("races"):
            comparable = sum(bool(r.get("strictOrderedTop3Eligible") and r.get("top3")) for r in source["races"])
            detail += f"; strikt topp tre i {comparable}/{data['legs']} avdelningar"
        source_lines.append(f"<li><strong>{esc(source['name'])}:</strong> {esc(detail)}</li>")

    report_dir = ROOT / "uppdateringar" / data["date"]
    report_dir.mkdir(parents=True, exist_ok=True)
    prefix = f"../../research/comparison/{data['date']}/{batch_id}/"
    total = sum(len(r["starts"]) for r in races.values())
    comparison_html = comparison_html.replace("{PREFIX}", prefix)
    if baseline:
        comparison_html += "<ul>" + change_items + "</ul>"
    else:
        comparison_html += "<p>Ingen tidigare verifierad observation finns för dagens omgång.</p>"
    scratches = [f"V75-{r['leg']} #{h['number']} {h['name']}" for r in races.values() for h in r["starts"] if h["scratched"]]
    all_horses = "".join(f"<details><summary>V75-{p['leg']} #{p['number']} {esc(p['name'])} · {p['pct']:.2f} % · odds {p['odds'] if p['odds'] is not None else 'saknas/censurerat'}</summary><p>{esc(p['reason'])}</p><p>{esc(p['risk'])}</p><p><a href='{esc(p['sources'][1])}'>ATG form- och identitetskälla</a></p></details>" for p in reviewed)
    report = f'''<!doctype html><html lang="sv"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{esc(data['track'])} {data['date']} – lördagsobservation | V75travet.se</title><link rel="stylesheet" href="../../site-shell.css"><link rel="stylesheet" href="../../v75-brand.css"><link rel="stylesheet" href="../../efteranalys/reports.css"><script src="../../site-navigation.js" defer></script></head><body class="review-page"><main style="overflow-wrap:anywhere"><a href="../../">V75travet.se</a><h1>{esc(data['track'])} {data['date']} – lördagsobservation</h1><p>ATG-källtid {data['sourceAt']}, hämtad {data['retrievedAt']}. {len(reviewed)} aktiva av {total} anmälda, {total-len(reviewed)} strukna. Omsättning {data['turnoverSEK']:,.0f} kr. Spelstopp {data['startTime']}. Preliminära bedömningar före spelstopp; inga spel är lagda.</p><p>Snapshot {data['snapshotId']}. Modellpoäng är inte kalibrerade vinstchanser. Den utökade CatBoost-modellen är experimentell och marknadspåverkad; publicerade testmått gäller V85.</p><h2>Strykningar och förändringar</h2><p>Strukna: {esc(", ".join(scratches) or "inga")}.</p>{comparison_html}<h2>Prioriterade skrällar</h2>{pick_cards}<p>Urvalet följer den frysta regeln: högst tre, högst en per lopp, under 10 %, historikrank 1–6 och bästa tredjedelen i form eller klass med minst halva fältet täckt.</p><h2>Arbetsspikar och motbud</h2>{spike_cards}<p>Arbetsspik är ett systemval och ingen kalibrerad vinstchans över 50 procent.</p><h2>Modeller och marknadsbaslinje</h2><div class="table-wrap"><table><tr><th>Avd</th><th>Historisk CatBoost</th><th>Experimentell utökad CatBoost</th><th>ATG-marknad topp tre</th></tr>{''.join(model_rows)}</table></div><h2>Fullständiga teoretiska system</h2><p>Radpris {row_price:.2f} kr enligt <a href="{price_url}">ATG:s V75-regler</a>. Insatsandel 100 %. Budgettak {budget_limit:.2f} kr utifrån senast bekräftad kupong. Systemen är teoretiska.</p><div class="table-wrap"><table><tr><th>Alternativ</th><th>Val avd 1–7</th><th>Rader</th><th>Kostnad</th></tr>{system_rows}</table></div><p>Oskuret B kostar {systems['BUncut']['costSEK']-systems['A']['costSEK']:.2f} kr mer än A. För B inom A:s kostnad tas följande bort: {esc(removed_text)}. Full reservordning är fryst i analysfilen.</p><h2>Granskning av favoriter och lopp</h2>{''.join(race_reviews)}<h2>Samtliga aktiva hästar</h2><p>Historiska form- och klassproxyer, distans, spår, kusk, anmäld utrustning och risk; faktisk loppbild och dagsform kan inte verifieras i förväg.</p>{all_horses}<h2>Externa källor</h2><ul>{''.join(source_lines)}</ul><p>Oordnade grupper och olösta ties har inte gjorts om till strikt topp tre. Saknade och ej verifierade källor redovisas som sådana.</p><p><a href="{prefix}manual-review.json">Granskning av alla aktiva</a> · <a href="{prefix}analysis.json">Urval, system och reserver</a> · <a href="{prefix}models.json">Båda modellernas prognoser</a> · <a href="{prefix}market.json">Marknadsbaslinje</a> · <a href="{prefix}external-sources.json">Externa källor</a> · <a href="../../research/comparison/{data['date']}/prestart-index.json">Primärt prestart-index</a></p></main></body></html>'''
    (report_dir / "index.html").write_text(report, encoding="utf-8")

    info["overview"] = f"uppdateringar/{data['date']}/"
    dump(ROOT / "rounds.json", cfg)
    home_path = ROOT / "index.html"
    home = home_path.read_text(encoding="utf-8")
    month = ("januari", "februari", "mars", "april", "maj", "juni", "juli", "augusti", "september", "oktober", "november", "december")[now.month-1]
    date_label = f"{now.day} {month}"
    home = re.sub(r"<title>.*?</title>", f"<title>{esc(data['track'])} {date_label} · V75 skrällar &amp; spikar | V75travet.se</title>", home, count=1)
    home = re.sub(r'<meta name="description" content="[^"]*">', f'<meta name="description" content="Förhandsunderlag inför V75 på {esc(data["track"])} {data["date"]}.">', home, count=1)
    def replace_by_id(markup, tag, ident, value):
        return re.sub(r'(<'+tag+r'[^>]*id="'+ident+r'"[^>]*>).*?(</'+tag+r'>)', lambda m: m[1]+esc(value)+m[2], markup, count=1)
    for tag, ident, value in (("span","hero-date",f"{date_label.upper()} {now.year}"),("span","round-track",data["track"]+"."),("dd","round-date","Lördag "+date_label),("span","round-phase","Lördagsobservation"),("dd","source-time",data["sourceAt"])):
        home = replace_by_id(home, tag, ident, value)
    home = re.sub(r'(<a id="official-link" href=")[^"]*',lambda m:m[1]+esc(info["sourceUrl"]),home,count=1)
    home = re.sub(r'<div id="data-status".*?</div>', f'<div id="data-status" class="data-notice">Verifierat ATG-underlag: {len(reviewed)} aktiva. Källtid {data["sourceAt"]}.</div>', home, count=1)
    home = re.sub(r'<p class="data-notice"><strong>.*?</p>', f'<p class="data-notice"><strong>Lördagsobservation, preliminära bedömningar.</strong> Omsättning {data["turnoverSEK"]:.0f} kr. <a href="./uppdateringar/{data["date"]}/">Lördagsrapport, system och marknadsbaslinje</a></p>', home, count=1)
    home = re.sub(r'<p class="data-notice"><a href="\./uppdateringar/[^"]+">.*?</p>', f'<p class="data-notice"><a href="./uppdateringar/{data["date"]}/">Lördagsrapport med modeller, reservordning och prissatta system →</a></p>', home, count=1)
    home = re.sub(r'<p class="data-notice">Prioriterade skrällar:.*?</p>', '<p class="data-notice">Prioriterade skrällar: ' + esc(", ".join(f"V75-{p['leg']} {p['number']} {p['name']} ({p['pct']:.2f} %)" for p in picks) or "inga enligt urvalsregeln") + '.</p>', home)
    home = re.sub(r'<p>(?:Slutliga|Preliminära) arbetsspikar:.*?</p>', '<p>Preliminära arbetsspikar: ' + esc(", ".join(f"V75-{s['leg']} {s['number']} {s['name']}" for s in spikes) or "inga enligt urvalsregeln") + '. Motbud och risker finns i korten och rapporten.</p>', home)
    home = re.sub(r'(<a href=")\./uppdateringar/[^"]+/(">lördagsrapporten)',lambda m:m[1]+f'./uppdateringar/{data["date"]}/'+m[2],home)
    home = re.sub(r'\./rounds/[^"]+/model.json',f'./rounds/{info["id"]}/model.json',home)
    home = re.sub(r'verifierade [^<]+-snapshoten',f'verifierade {esc(data["track"])}-snapshoten',home)
    previous_round = next((r for r in cfg["rounds"] if r["id"] != info["id"] and r.get("status") == "completed"), None)
    if previous_round and previous_round.get("overview", "").startswith("archive/"):
        home = re.sub(r'<p class="fine-print"><a href="\./archive/[^"]+">[^<]+ tidigare startsida är sparad i historiken</a>.</p>', f'<p class="fine-print"><a href="./{previous_round["overview"]}">{esc(previous_round["track"])}s tidigare startsida är sparad i historiken</a>.</p>', home, count=1)
    home_path.write_text(home, encoding="utf-8")

    site_path = ROOT / "SITE_STRUCTURE.md"
    site = site_path.read_text(encoding="utf-8")
    start = site.index("Aktuell arbetsyta är ")
    end = site.index("\n", start)
    summary = (f"Aktuell arbetsyta är V75 {data['track']} {data['date']}: {data['legs']} lopp, {total} anmälda och {len(reviewed)} aktiva "
               f"är identitetskontrollerade mot ATG:s lördagssnapshot med källtid {data['sourceAt']}. Startlista, form, "
               f"historisk CatBoost, experimentell utökad CatBoost och marknadsbaslinje är bundna till samma snapshot. Lördagsrapport med preliminära bedömningar "
               f"finns under `uppdateringar/{data['date']}/` och primär oföränderlig frysning under `research/comparison/{data['date']}/{batch_id}/`. "
               "Historikmodellens publicerade testmått avser V85 och ska inte presenteras som separat V75-validering. Tidigare frysningar och arkiv är oförändrade.")
    site_path.write_text(site[:start] + summary + site[end:], encoding="utf-8")

    shutil.copy2(report_dir / "index.html", batch / "raw" / "report.html")
    files = {}
    for path in sorted(batch.rglob("*")):
        if path.is_file() and path.name != "manifest.json":
            files[str(path.relative_to(batch))] = {"sha256": digest(path), "bytes": path.stat().st_size}
    dump(batch / "manifest.json", {"schemaVersion": 1, "batchId": batch_id, "roundId": data["roundId"],
                                   "gameId": data["gameId"], "snapshotId": data["snapshotId"],
                                   "capturedAt": finished.isoformat(), "immutable": True, "files": files})
    if dt.datetime.now(TZ) >= deadline:
        raise SystemExit("Report generation crossed the deadline")
    print(json.dumps({"batch": batch_id, "snapshotId": data["snapshotId"], "sourceAt": data["sourceAt"],
                      "active": len(reviewed), "newScratches": new_scratches,
                      "picks": [(p["leg"], p["number"], p["name"], p["pct"]) for p in picks],
                      "spikes": [(s["leg"], s["number"], s["name"]) for s in spikes],
                      "systems": {k: (v["rows"], v["costSEK"]) for k, v in systems.items() if isinstance(v, dict) and "rows" in v}}, ensure_ascii=False))


if __name__ == "__main__":
    main()
