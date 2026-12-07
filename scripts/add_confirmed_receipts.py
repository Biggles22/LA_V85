"""Add the two V75 receipts confirmed by the user on 7 December 2026."""
import datetime as dt
import gzip
import hashlib
import html
import itertools
import json
import math
import re
import time
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
NOW = dt.datetime.now(ZoneInfo("Europe/Stockholm")).isoformat()
RECEIPTS = [
    {"date": "2026-12-05", "track": "Åby", "slug": "aby", "gameId": "V75_2026-12-05_6_5",
     "submittedAt": "2026-12-05 13:08", "costSEK": 921.6,
     "selections": [[1, 2, 5, 6], [3], [1, 2, 9, 10], [1, 5, 8, 9, 11, 12], [1, 2, 5, 9], [6], [3, 6, 8, 12]],
     "reserves": [[11, 3], [11, 1], [7, 3], [2, 15], [10, 11], [5, 11], [2, 14]]},
    {"date": "2026-11-28", "track": "Solvalla", "slug": "solvalla", "gameId": "V75_2026-11-28_5_5",
     "submittedAt": "2026-11-28 11:54", "costSEK": 1200,
     "selections": [[5], [2, 3, 4, 5, 8], [2, 3, 6, 10], [1, 4, 5, 6, 11], [1, 5, 6, 7], [7], [1, 4, 5, 6, 11]],
     "reserves": [[8, 11], [7, 10], [5, 9], [2, 9], [8, 12], [1, 4], [2, 10]]},
]


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def number(value):
    text = f"{abs(value):,.2f}".replace(",", " ").replace(".", ",")
    text = text.removesuffix(",00")
    return ("−" if value < 0 else "") + text


def fetch(game_id):
    url = "https://www.atg.se/services/racinginfo/v1/api/games/" + game_id
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=40) as response:
                raw = response.read()
            return url, raw, dt.datetime.now(ZoneInfo("Europe/Stockholm")).isoformat()
        except urllib.error.HTTPError as error:
            if error.code not in (429, 502, 503, 504) or attempt == 2:
                raise
            time.sleep(2 * (attempt + 1))


def build_round(receipt):
    url, raw, captured = fetch(receipt["gameId"])
    game = json.loads(raw)
    assert game["id"] == receipt["gameId"] and game["status"] == "results"
    assert len(game["races"]) == len(receipt["selections"]) == 7
    assert all(r["date"] == receipt["date"] and r["track"]["name"] == receipt["track"] and r["status"] == "results" for r in game["races"])
    rows = math.prod(map(len, receipt["selections"]))
    assert round(rows * .6, 2) == receipt["costSEK"]
    legs = []
    for leg, (race, selections, reserves) in enumerate(zip(game["races"], receipt["selections"], receipt["reserves"]), 1):
        horses = {h["number"]: h for h in race["starts"]}
        winners = race["pools"]["V75"]["result"]["winners"]
        assert all(n in horses for n in selections + reserves)
        assert all(horses[n].get("result", {}).get("place") == 1 for n in winners)
        scratched = [n for n in selections if horses[n].get("scratched")]
        assert not scratched, "A selected scratching requires explicit reserve settlement"
        legs.append({"leg": leg, "selected": [{"number": n, "name": horses[n]["horse"]["name"]} for n in selections],
                     "reserves": reserves, "winners": [{"number": n, "name": horses[n]["horse"]["name"]} for n in winners],
                     "hit": bool(set(selections).intersection(winners)), "scratchedSelected": scratched})
    counts = Counter(sum(n in {h["number"] for h in leg["winners"]} for n, leg in zip(row, legs))
                     for row in itertools.product(*receipt["selections"]))
    pool = game["pools"]["V75"]
    payouts = {k: {"amountSEK": v.get("payout", 0) / 100, "jackpot": v.get("jackpot", False)}
               for k, v in pool["result"]["payouts"].items()}
    assert set(payouts) == {"5", "6", "7"}
    prize = round(sum(counts.get(int(k), 0) * v["amountSEK"] for k, v in payouts.items()), 2)
    evidence_path = ROOT / "resultat/evidence" / (receipt["date"] + "-official-game.json.gz")
    evidence_path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(evidence_path, "wb") as stream:
        stream.write(raw)
    receipt_path = ROOT / "resultat/kvitton" / (receipt["date"] + ".png")
    return {"date": receipt["date"], "track": receipt["track"], "gameType": "V75", "gameId": game["id"],
            "submittedAt": receipt["submittedAt"], "costSEK": receipt["costSEK"], "stakeFraction": 1,
            "rowPriceSEK": .6, "rows": rows, "legs": legs, "payouts": payouts,
            "hits": sum(leg["hit"] for leg in legs), "winningRows": {str(k): counts.get(k, 0) for k in range(5, 8)},
            "prizeSEK": prize, "netSEK": round(prize - receipt["costSEK"], 2),
            "reviewUrl": "../efteranalys/" + receipt["date"] + "/", "sourceUrl": url,
            "sourceSha256": hashlib.sha256(raw).hexdigest(), "sourceTimestamp": pool["timestamp"],
            "sourceCapturedAt": captured, "sourceEvidencePath": str(evidence_path.relative_to(ROOT)),
            "resultUrl": f"https://www.atg.se/spel/{receipt['date']}/V75/{receipt['slug']}/resultat",
            "receiptSource": "Användarens inlämningskvitto, bekräftat 7 december 2026.",
            "receiptEvidence": {"path": str(receipt_path.relative_to(ROOT)), "sha256": digest(receipt_path), "confirmedAt": NOW},
            "stakeEvidence": "Full insats och radpris 0,60 kr verifieras av radantalet och kvittots kostnad."}


def card(round_):
    esc = html.escape
    date, track = round_["date"], round_["track"]
    rows = []
    for leg in round_["legs"]:
        win = {h["number"] for h in leg["winners"]}
        horses = "".join(f'<span class="horse {"winner" if h["number"] in win else ""}" title="{esc(h["name"], quote=True)}">{h["number"]}</span>' for h in leg["selected"])
        winner = " / ".join(str(h["number"]) + " " + h["name"] for h in leg["winners"])
        rows.append(f'<tr><th scope="row">{leg["leg"]}</th><td><div class="horses">{horses}</div></td><td class="reserves">{", ".join(map(str,leg["reserves"]))}</td><td><b>{esc(winner)}</b></td><td><span class="hit {"yes" if leg["hit"] else "no"}">{"✓ Rätt" if leg["hit"] else "– Miss"}</span></td></tr>')
    payout_rows = "".join(f'<tr><th scope="row">{key} rätt</th><td>{round_["winningRows"][key]}</td><td>{number(value["amountSEK"])} kr{" · jackpot" if value["jackpot"] else ""}</td><td>{number(round_["winningRows"][key] * value["amountSEK"] * round_["stakeFraction"])} kr</td></tr>' for key,value in sorted(round_["payouts"].items(),reverse=True))
    spikes = [leg for leg in round_["legs"] if len(leg["selected"]) == 1]
    return f'''<article class="round-card" id="omgang-{date}" data-net="{'plus' if round_['netSEK']>0 else 'minus'}"><header class="round-top"><div class="round-identity"><span class="track-icon" aria-hidden="true">{track[0]}</span><div><p class="overline">V75 · {date}</p><h2>{track}</h2></div></div><div class="round-score"><strong>{round_['hits']}<span> / 7</span></strong><small>rätt på systemet</small></div></header><div class="round-finance"><div><span>Insats</span><b>{number(round_['costSEK'])} kr</b></div><div><span>Beräknad utdelning</span><b>{number(round_['prizeSEK'])} kr</b></div><div class="negative"><span>Netto</span><b>{number(round_['netSEK'])} kr</b></div><div><span>Spikar som vann</span><b>{sum(leg['hit'] for leg in spikes)} av {len(spikes)}</b></div></div><details><summary><span>Visa kupong &amp; rättning</span><span class="detail-hint">{number(round_['rows'])} rader · 100 % insats</span><span class="chevron" aria-hidden="true">⌄</span></summary><div class="coupon"><p class="coupon-caption">Inlämnad {round_['submittedAt']} · Grönt nummer = vinnare på vår kupong · <a href="kvitton/{date}.png">Se inlämningskvittot</a></p><div class="table-wrap" tabindex="0" role="region" aria-label="Kupong {track}"><table class="coupon-table"><thead><tr><th>Avd</th><th>Våra hästar</th><th>Reserver</th><th>Vinnare</th><th>Utfall</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div><div class="settlement"><div><p class="overline">SÅ RÄKNAS UTDELNINGEN</p><h3>Varje vinnande rad räknas.</h3><p>Radpris 0,60 kr, insatsandel 100 %. Ingen vald häst var struken och inga reserver aktiverades. Ordinarie utdelning utan Boost.</p><a href="{round_['resultUrl']}">Resultat hos ATG ↗</a></div><div class="table-wrap"><table class="payout-table"><thead><tr><th>Nivå</th><th>Våra rader</th><th>Per hel rad</th><th>Vår utdelning</th></tr></thead><tbody>{payout_rows}</tbody><tfoot><tr><th colspan="3">Beräknad utdelning</th><td>{number(round_['prizeSEK'])} kr</td></tr></tfoot></table></div></div><div class="coupon-footer"><span>ATG:s slutdata {round_['sourceTimestamp']}</span><a href="{round_['reviewUrl']}">Läs omgångens efteranalys →</a></div></div></details></article>'''


def update_review(round_):
    directory = ROOT / "efteranalys" / round_["date"]
    path = directory / "results.json"
    result = load(path)
    previous = result["confirmedUserCoupon"]
    confirmed = {"status": "verified", "receiptCheckedAt": NOW, "dataPath": "resultat/data.json",
                 "receiptEvidence": round_["receiptEvidence"],
                 **{key: round_[key] for key in ("submittedAt", "rows", "rowPriceSEK", "stakeFraction", "costSEK", "hits", "winningRows", "prizeSEK", "netSEK")}}
    result["confirmedUserCoupon"] = confirmed
    result["correctedAt"] = NOW
    result.setdefault("corrections", []).append({"at": NOW, "reason": "Inlämningskvitto tillagt efter användarens bekräftelse 7 december 2026.", "previousConfirmedUserCoupon": previous})
    save(path, result)
    verification_path = directory / "verification.json"
    verification = load(verification_path)
    verification.update(confirmedUserCoupon=True, receiptCorrectedAt=NOW)
    save(verification_path, verification)
    html_path = directory / "index.html"
    text = html_path.read_text(encoding="utf-8")
    if round_["date"] == "2026-11-28":
        text = text.replace("Ingen bekräftad Solvalla-bong finns i repot, därför görs ingen ekonomisk rättning av ett faktiskt spel.", "Den bekräftade kupongen har kompletterats den 7 december och rättas nedan.")
    else:
        text = text.replace("Ingen uttryckligen bekräftad Åby-bong för 5 december finns i repot. Senaste sparade kvittot gäller 21 november. Den senaste bekräftade kupongen hör till en tidigare omgång och finns i resultatarkivet.", "Den bekräftade kupongen har kompletterats den 7 december och rättas nedan.")
    addition = f'''<section class="panel" id="bekraftad-kupong"><h2>Bekräftad inlämnad kupong</h2><p>Kompletterad 7 december 2026 efter mottaget inlämningskvitto. Inlämnad {round_['submittedAt']}. {round_['rows']} rader med radpris 0,60 kr och 100 % insats gav {round_['hits']} av 7 rätt. Kostnad {number(round_['costSEK'])} kr, beräknad ordinarie utdelning {number(round_['prizeSEK'])} kr och netto {number(round_['netSEK'])} kr.</p><p><a href="../../resultat/#omgang-{round_['date']}">Hela kupongen, reserver och rättning</a> · <a href="../../resultat/kvitton/{round_['date']}.png">Inlämningskvittot</a></p></section>'''
    text = text.replace("<footer>", addition + "<footer>", 1)
    html_path.write_text(text, encoding="utf-8")
    manifest_path = directory / "manifest.json"
    manifest = load(manifest_path)
    manifest["correctedAt"] = NOW
    for name in ("index.html", "results.json", "verification.json"):
        p = directory / name
        manifest["files"][name] = {"sha256": digest(p), "bytes": p.stat().st_size}
    save(manifest_path, manifest)


def main():
    path = ROOT / "resultat/data.json"
    data = load(path)
    dates = {r["date"] for r in data["rounds"]}
    assert all(receipt["date"] not in dates for receipt in RECEIPTS), "Receipts already added"
    new_rounds = [build_round(receipt) for receipt in RECEIPTS]
    for date in ("2026-11-14", "2026-11-21"):
        record = next(r for r in data["rounds"] if r["date"] == date)
        receipt_path = ROOT / "resultat/kvitton" / (date + ".png")
        record["receiptEvidence"] = {"path": str(receipt_path.relative_to(ROOT)), "sha256": digest(receipt_path), "confirmedAt": NOW}
    data["rounds"] = sorted(data["rounds"] + new_rounds, key=lambda r: r["date"], reverse=True)
    data.update(checkedAt=NOW, systemSource="Tio inlämningskvitton från 3 oktober till 5 december 2026. V85-kupongerna har 50 % insats och V75-kupongerna 100 % insats.")
    save(path, data)
    page_path = ROOT / "resultat/index.html"
    page = page_path.read_text(encoding="utf-8")
    marker = '<article class="round-card"'
    position = page.index(marker)
    page = page[:position] + "".join(card(r) for r in new_rounds) + page[position:]
    total_cost = round(sum(r["costSEK"] for r in data["rounds"]), 2)
    total_prize = round(sum(r["prizeSEK"] for r in data["rounds"]), 2)
    total_net = round(total_prize - total_cost, 2)
    return_rate = f"{total_prize / total_cost * 100:.1f}".replace(".", ",")
    metrics = f'<section class="metrics" aria-label="Sammanlagt för tio kuponger"><article><span>Total insats</span><strong>{number(total_cost)}<small> kr</small></strong></article><article><span>Beräknad utdelning</span><strong>{number(total_prize)}<small> kr</small></strong></article><article class="net-total"><span>Sammanlagt netto</span><strong>{number(total_net)}<small> kr</small></strong></article><article><span>Återbetalning</span><strong>{return_rate}<small> %</small></strong></article><article><span>Omgångar med plus</span><strong>2<small> av 10</small></strong></article></section>'
    page = re.sub(r'<section class="metrics".*?</section>', metrics, page, count=1)
    page = re.sub(r'<aside class="hero-feature">.*?</aside>', '<aside class="hero-feature"><span class="feature-dot">SENASTE OMGÅNGEN</span><h2>Åby <span>5 december</span></h2><strong>4<span> av 7 rätt</span></strong><div><span>Beräknat netto</span><b>−921,60 kr</b></div></aside>', page, count=1)
    page = page.replace("Åtta inlämnade V85-system i oktober–november 2026.", "Tio inlämnade V75- och V85-system från oktober till december 2026.")
    page = page.replace("OKTOBER–NOVEMBER 2026", "OKTOBER–DECEMBER 2026").replace("Från Boden till Jägersro.", "Från Boden till Åby.").replace("Se alla åtta omgångar", "Se alla tio omgångar").replace("ÅTTA LÖRDAGAR · ÅTTA KUPONGER", "TIO LÖRDAGAR · TIO KUPONGER")
    page = page.replace("Samtliga åtta system spelades med 50 % insats.", "Åtta V85-system spelades med 50 % insats. De två V75-systemen spelades med 100 % insats.")
    page = page.replace("de åtta uppladdade inlämningskvittona", "de tio uppladdade inlämningskvittona")
    page = page.replace("och 22 november 2026 (Jägersro).", "och 22 november 2026 (Jägersro). Solvalla 28 november och Åby 5 december kontrollerades den 7 december 2026.")
    page_path.write_text(page, encoding="utf-8")
    for round_ in new_rounds:
        update_review(round_)
    history_path = ROOT / "history/index.html"
    history = history_path.read_text(encoding="utf-8").replace("ingen bekräftad bong finns.", "Den bekräftade kupongen kostade 1 200 kr och gav 230 kr i utdelning, netto −970 kr.", 1)
    history = history.replace("utdelning; Den bekräftade", "utdelning. Den bekräftade")
    history = history.replace("Ingen bekräftad bong finns för ekonomisk rättning.", "Den bekräftade kupongen fick 4 av 8 rätt. Kostnad 900 kr, utdelning 0 kr och netto −900 kr.")
    history_path.write_text(history, encoding="utf-8")
    print(json.dumps({"added": [{k: r[k] for k in ("date", "rows", "costSEK", "hits", "prizeSEK", "netSEK")} for r in new_rounds],
                      "totals": {"costSEK": total_cost, "prizeSEK": total_prize, "netSEK": total_net, "returnRate": return_rate}}, ensure_ascii=False))


if __name__ == "__main__":
    main()
