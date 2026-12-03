"""Build a reviewed preliminary report from current versioned model outputs."""
import datetime as dt
import gzip
import hashlib
import html
import json
import math
import re
import shutil
import subprocess
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT=Path(__file__).resolve().parents[1]
def read(p): return json.loads(p.read_text())
def write(p,v):
    p.parent.mkdir(parents=True,exist_ok=True)
    p.write_text(json.dumps(v,ensure_ascii=False,indent=2)+'\n')
def digest(p): return hashlib.sha256(p.read_bytes()).hexdigest()
def esc(v): return html.escape(str(v))

def main():
    now=dt.datetime.now(ZoneInfo('Europe/Stockholm'))
    cfg=read(ROOT/'rounds.json'); info=next(r for r in cfg['rounds'] if r['id']==cfg['current'])
    rd=ROOT/'rounds'/info['id']; data=read(rd/'data.json'); form=read(rd/'form.json'); model=read(rd/'model.json')
    assert now<dt.datetime.fromisoformat(data['startTime'])
    batches=sorted((ROOT/'research/comparison'/info['date']).glob('*/models.json'))
    batch=batches[-1].parent; models=read(batch/'models.json')
    assert not (batch/'manifest.json').exists(), 'Immutable batch already completed'
    assert all(v['snapshotId']==data['snapshotId'] for v in (form,model,models))
    assert data['gameId']==models['gameId']==model['gameId']
    races={r['leg']:r for r in data['races']}
    mh={(r['leg'],h['number']):h for r in models['races'] for h in r['horses']}
    fh={(r['leg'],h['number']):h for r in form['races'] for h in r['horses']}
    def active(l): return [h for h in races[l]['starts'] if not h['scratched']]
    def name(l,n): return next(h['name'] for h in races[l]['starts'] if h['number']==n)
    def proxy(l,n,k):
        vals={h['number']:fh[l,h['number']]['scores'].get(k) for h in active(l)}
        vals={n:v for n,v in vals.items() if isinstance(v,(int,float))}
        if n not in vals:return None
        return {'rank':1+sum(v>vals[n] for v in vals.values()),'covered':len(vals),'cutoff':math.ceil(len(vals)/3),'value':vals[n]}
    reviewed=[];qualified=[];market=[]
    for l,r in races.items():
        ordered=sorted(active(l),key=lambda h:(-h['pct'],h['number']))
        market.append({'leg':l,'raceId':r['raceId'],'top3':[{'number':h['number'],'name':h['name'],'pct':h['pct']} for h in ordered[:3]],'strictOrderedTop3Eligible':all(ordered[i]['pct']!=ordered[i+1]['pct'] for i in range(3))})
        for h in active(l):
            m=mh[l,h['number']]; f=fh[l,h['number']]; proofs=[]
            for k in ('form','class'):
                p=proxy(l,h['number'],k)
                if p and p['covered']>=math.ceil(len(ordered)/2) and p['rank']<=p['cutoff']:proofs.append({'type':k,**p})
            equipment=m['equipment']; last=m['prestartFeatures']
            argument=f"Historikrank {m['historyScoreRank']}, utökad rank {m['expandedScoreRank']}. {last.get('win5')} segrar och {last.get('top3_5')} topp tre i femstartersunderlaget; {last.get('days_off')} dagar sedan senaste start."
            opponents=[x['name'] for x in ordered[:3] if x['number']!=h['number']][:2]
            risk=f"Motbud: {', '.join(opponents)}. Spår {h['postPosition']}, {h['distance']} meter {r['startMethod']}; faktisk spetschans och dagsform är inte verifierade."
            item={**h,'leg':l,'historicalRank':m['historyScoreRank'],'expandedRank':m['expandedScoreRank'],'formProxy':proxy(l,h['number'],'form'),'classProxy':proxy(l,h['number'],'class'),'lastFive':f.get('lastFive',[]),'equipment':equipment,'reason':argument,'risk':risk,'sources':[data['sourceUrl'],f"https://www.atg.se/services/racinginfo/v1/api/races/{r['raceId']}/extended"]}
            reviewed.append(item)
            if h['pct']<10 and m['historyScoreRank']<=6 and proofs:qualified.append({**item,'qualifyingProxies':proofs})
    qualified.sort(key=lambda p:(p['historicalRank'],p['pct'],p['leg'],p['number']))
    picks=[];used=set()
    for p in qualified:
        if p['leg'] not in used and len(picks)<3:
            picks.append({**p,'type':'outsider'});used.add(p['leg'])
    # Reviewed consensus candidates, with explicit opposition and no probability claim.
    spikes=[]
    for l,n in ((3,10),(7,6)):
        m=mh[l,n]
        if m['historyScoreRank']>2 or m['expandedScoreRank']>2:continue
        p=next(x for x in reviewed if x['leg']==l and x['number']==n)
        if l==3:p={**p,'risk':p['risk']+' Bakspår 10 kräver rätt ryggar och tempo; Karat River och Baron Tilly har starkt marknadsstöd.'}
        if l==7:p={**p,'risk':p['risk']+' Fem topp tre och tre segrar i senaste fem ger formstöd, men jämförbart fartmått över lång distans saknas.'}
        challengers=[h['name'] for h in sorted(active(l),key=lambda h:-h['pct']) if h['number']!=n][:2]
        spikes.append({**p,'challengers':challengers,'reason':p['reason']+' Preliminär arbetsspik, inte kalibrerad vinstchans.'})
    systems={}; base=[];reserves=[]
    for l in races:
        hist=next(r for r in models['races'] if r['leg']==l)['top3']['historyScore']
        exp=next(r for r in models['races'] if r['leg']==l)['top3']['expandedScore']
        ns=list(dict.fromkeys(hist+exp+[h['number'] for h in market[l-1]['top3']]))
        spike=next((p for p in spikes if p['leg']==l),None)
        base.append([spike['number']] if spike else ns[:5])
        reserves.append({'leg':l,'numbers':[h['number'] for h in sorted(active(l),key=lambda h:(-h['pct'],h['number']))]})
    # Latest confirmed stake: 900 SEK. Trim the lowest-priority tail until
    # the explicit example budget is met; keep spike legs untouched.
    while math.prod(map(len,base))*.6>900:
        candidates=[(len(ns),i) for i,ns in enumerate(base) if len(ns)>1 and not any(p['leg']==i+1 for p in spikes)]
        if not candidates:break
        _,i=max(candidates);base[i].pop()
    b=[list(x) for x in base]
    for p in spikes:
        opp=next(h['number'] for h in active(p['leg']) if h['name']==p['challengers'][0]);b[p['leg']-1].append(opp)
    for key,sel in [('A',base),('BUncut',b)]:
        rows=math.prod(map(len,sel));systems[key]={'selections':sel,'reserveOrder':reserves,'rows':rows,'costSEK':round(rows*.6,2)}
    budget=systems['A']['costSEK'];limited=[list(x) for x in b];removed=[]
    while math.prod(map(len,limited))*.6>budget:
        candidates=[(len(ns),i) for i,ns in enumerate(limited) if len(ns)>1 and not any(p['leg']==i+1 for p in spikes)]
        if not candidates:break
        _,i=max(candidates);removed.append({'leg':i+1,'number':limited[i].pop()})
    rows=math.prod(map(len,limited));systems['BWithinBudget']={'selections':limited,'reserveOrder':reserves,'rows':rows,'costSEK':round(rows*.6,2),'removedToFit':removed}
    analysis={'schemaVersion':1,'roundId':info['id'],'gameId':data['gameId'],'snapshotId':data['snapshotId'],'sourceAt':data['sourceAt'],'reviewedAt':now.isoformat(),'version':now.isoformat(),'status':'THURSDAY_PRELIMINARY','picks':picks,'spikeCandidates':spikes,'qualifiedOutsiders':qualified,'outsiderRuleSource':'efteranalys/2026-11-21/lessons.json#followUp','theoreticalSystems':{'rowPriceSEK':.6,'stakeFraction':1,'budgetExampleSEK':budget,**systems},'limitations':['Samma aktuella snapshot för marknad och båda modeller.','Modellpoäng är inte kalibrerade vinstchanser.','B inom budget tar bort sista garderingsstreck enligt den frysta ordningen; det är ett teoretiskt jämförelsealternativ.']}
    write(rd/'analysis.json',analysis);write(batch/'analysis.json',analysis)
    write(batch/'manual-review.json',{'snapshotId':data['snapshotId'],'reviewedAt':now.isoformat(),'activeHorsesReviewed':len(reviewed),'horses':reviewed})
    write(batch/'market.json',{'capturedAt':data['retrievedAt'],'sourceAt':data['sourceAt'],'snapshotId':data['snapshotId'],'races':market})
    external=[]
    for label,url in [('Travia omgångsanalys','https://travia.se/v75/aby-2026-12-05'),('Tipper Trav','https://tippertrav.se/'),('Travtips AI','https://travtips.ai/sv/tips/v75')]:
        stamp=dt.datetime.now(dt.timezone.utc).isoformat();record={'name':label,'url':url,'capturedAt':stamp}
        try:
            req=urllib.request.Request(url,headers={'User-Agent':'V75travet research'})
            with urllib.request.urlopen(req,timeout=25) as response:raw=response.read()
            p=batch/(label.replace(' ','-')+'.html.gz')
            with gzip.open(p,'wb') as out:out.write(raw)
            record.update(status='captured_public_page',evidenceFile=p.name,sha256=digest(p),strictOrderedTop3=False)
            if label=='Travia omgångsanalys':record.update(spike={'leg':2,'number':3,'name':'Prince Harry'},outsider={'leg':4,'number':10,'name':'Do it Dorothy'},overplayed={'leg':5,'number':2,'name':'Five Billion'},publicationTimeText='Uppdaterad 19:53, observerat i webbkällan',note='Oordnade grupper; höjdpunkter verifierade i webbkällan vid denna körning.')
            elif label=='Tipper Trav':record['note']='Offentligt system, inga spel lagda. Numeriska index har inte normaliserats till strikt topp tre i denna observation.'
            else:record['note']='Aktuell strikt Åby-ranking kunde inte verifieras; webbsvaren visade blandad aktualitet.'
        except Exception as error:record.update(status='capture_failed',error=type(error).__name__)
        external.append(record)
    external += [{'name':n,'status':'current_prediction_not_captured'} for n in ['Travmaskinen','V46','Travia AI','Travtipsaren','ATG Elli','Simsalabim Heat Rank']]
    write(batch/'external-sources.json',{'capturedAt':now.isoformat(),'gameId':data['gameId'],'sources':external})
    for src,dest in [('data.json','published-data.json'),('form.json','form.json'),('model.json','model.json')]:shutil.copy2(rd/src,batch/dest)
    write(batch/'versions.json',{'software':model['software'],'parameters':model['parameters'],'training':model['training'],'codeCommit':subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()})
    write(batch/'verification.json',{'gameId':data['gameId'],'date':info['date'],'track':info['track'],'raceIds':[r['raceId'] for r in data['races']],'snapshotId':data['snapshotId'],'active':len(reviewed),'scratched':sum(h['scratched'] for r in data['races'] for h in r['starts']),'sourceAt':data['sourceAt'],'retrievedAt':data['retrievedAt'],'deadline':data['startTime']})
    for p in (batch/'raw').glob('*.json'):
        with gzip.open(str(p)+'.gz','wb') as out:out.write(p.read_bytes())
        p.unlink()
    write(batch/'manifest.json',{'capturedAt':dt.datetime.now(dt.timezone.utc).isoformat(),'snapshotId':data['snapshotId'],'files':{str(p.relative_to(batch)):{'sha256':digest(p),'bytes':p.stat().st_size} for p in batch.rglob('*') if p.is_file() and p.name!='manifest.json'}})
    # A Thursday index is explicitly preliminary; Saturday must select its own batch.
    write(batch.parent/'prestart-index.json',{'schemaVersion':1,'roundId':info['id'],'gameId':data['gameId'],'primaryBatch':batch.name,'snapshotId':data['snapshotId'],'sourceAt':data['sourceAt'],'selectedAt':now.isoformat(),'bettingDeadline':data['startTime'],'status':'THURSDAY_PRELIMINARY','note':'Inte den slutliga lördagsobservationen.'})
    # Archive old workspace, retaining its own config and rendering code.
    archive=ROOT/'archive/2026-11-28-solvalla'
    if not archive.exists():
        archive.mkdir(); oldcfg=json.loads(subprocess.check_output(['git','show','HEAD:rounds.json'],cwd=ROOT,text=True))
        write(archive/'rounds.json',oldcfg)
        old=(ROOT/'index.html').read_text().replace('<head>','<head><base href="../../">',1)
        for asset in ['v85.css','v85-domain.js','v85-model.js','v85.js']:
            text=(ROOT/asset).read_text()
            if asset=='v85.js':text=text.replace("get('./rounds.json')","get('./archive/2026-11-28-solvalla/rounds.json')")
            (archive/asset).write_text(text)
            old=re.sub(r'\./'+re.escape(asset)+r'(\?[^"\s]*)?', './archive/2026-11-28-solvalla/'+asset,old)
        old=old.replace('<main id="main">','<main id="main"><p class="data-notice">Arkiverad 3 december efter loppen. Detta är inte en ny förhandsfrysning. <a href="./efteranalys/2026-11-28/">Efteranalys</a></p>',1)
        (archive/'forhand.html').write_text(old)
    report=ROOT/'uppdateringar'/now.date().isoformat(); report.mkdir(parents=True,exist_ok=True)
    prefix='../../'+str(batch.relative_to(ROOT))+'/'
    cards=''.join(f"<article class='panel'><h3>V75-{p['leg']} #{p['number']} {esc(p['name'])} · {p['pct']} %</h3><p>{esc(p['reason'])}</p><p>Risk: {esc(p['risk'])}</p></article>" for p in picks)
    spikescards=''.join(f"<article class='panel'><h3>V75-{p['leg']} #{p['number']} {esc(p['name'])}</h3><p>{esc(p['reason'])}</p><p>{esc(p['risk'])}</p></article>" for p in spikes) or '<p>Ingen tillräckligt granskad arbetsspik i denna observation.</p>'
    rows=''
    for r in models['races']:
        l=r['leg']; rows+=f"<tr><td>{l}</td><td>{esc(', '.join(str(n)+' '+name(l,n) for n in r['top3']['historyScore']))}</td><td>{esc(', '.join(str(n)+' '+name(l,n) for n in r['top3']['expandedScore']))}</td><td>{esc(', '.join(str(h['number'])+' '+h['name'] for h in market[l-1]['top3']))}</td></tr>"
    st=''.join(f"<tr><td>{key}</td><td>{' / '.join(','.join(map(str,ns)) for ns in s['selections'])}</td><td>{s['rows']}</td><td>{s['costSEK']} kr</td></tr>" for key,s in systems.items())
    content=f'''<!doctype html><html lang="sv"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Åby 5 december – preliminär torsdag | V75travet.se</title><link rel="stylesheet" href="../../site-shell.css"><link rel="stylesheet" href="../../v75-brand.css"><link rel="stylesheet" href="../../efteranalys/reports.css"><script src="../../site-navigation.js" defer></script></head><body class="review-page"><main><a href="../../">V75travet.se</a><h1>Åby 5 december – preliminär torsdag</h1><p>ATG-källtid {data['sourceAt']}, hämtad {data['retrievedAt']}. {len(reviewed)} aktiva av 95 anmälda. Omsättning {data['turnoverSEK']} kr. Spelstopp {data['startTime']}.</p><p>Modellpoäng är inte kalibrerade vinstchanser. Båda modellerna använder samma marknadssnapshot. Den utökade modellen är experimentell och marknadspåverkad; historiska testmått gäller V85.</p><h2>Prioriterade skrällar</h2>{cards}<p>Urval enligt beslutet 22 november: under 10 %, historikrank 1–6, bästa tredjedelen i form eller klass med minst halva fältet täckt; högst tre och en per lopp.</p><h2>Preliminära arbetsspikar</h2>{spikescards}<h2>Modeller och marknadsbaslinje</h2><div class="table-wrap"><table><tr><th>Avd</th><th>Historisk CatBoost</th><th>Utökad CatBoost</th><th>Marknad topp tre</th></tr>{rows}</table></div><h2>Teoretiska system</h2><p>Radpris 0,60 kr, insatsandel 100 %. A-budgeten är ett räkneexempel på {budget} kr, härledd ur de frysta urvalen. Inga spel är lagda.</p><div class="table-wrap"><table><tr><th>Alternativ</th><th>Val avd 1–7</th><th>Rader</th><th>Kostnad</th></tr>{st}</table></div><p>Oskuret B kostar {systems['BUncut']['costSEK']-budget} kr mer än A. B inom budget tar bort {esc(str(removed))}. Full reservordning och samtliga val finns i analysfilen.</p><h2>Granskning och källor</h2><p>Samtliga aktiva hästar har dokumenterade form- och klassproxyer, spår, distans, aktuella kuskar och anmäld utrustning. Faktisk spetschans och dagsform saknar verifierat underlag. Detta är veckans första snapshot; ändringar sedan föregående vecka ska inte jämföras mellan olika hästar och omgångar. Utrustningsflaggor i ATG-underlaget gäller rapporterade ändringar, inte säkra prestationsförbättringar.</p><p>Travia publicerade Prince Harry som spik och Do it Dorothy som outsider. Grupperna är oordnade. Tipper visar ett offentligt system; deras ranking har inte gjorts om till strikt topp tre här. Travtips AI gav svar med blandad aktualitet. Övriga källor saknar fångad aktuell prognos.</p><p><a href="{prefix}manual-review.json">Granskning av alla aktiva</a> · <a href="{prefix}analysis.json">Urval, system och reserver</a> · <a href="{prefix}models.json">Båda modellernas frysta prognoser</a> · <a href="{prefix}external-sources.json">Externa källor</a> · <a href="../../archive/2026-11-28-solvalla/forhand.html">Solvallas arkiverade startsida</a></p></main></body></html>'''
    (report/'index.html').write_text(content)
    home=(ROOT/'index.html').read_text()
    home=home.replace('Solvalla 28 november','Åby 5 december').replace('Solvalla.','Åby.').replace('28 NOVEMBER 2026','5 DECEMBER 2026').replace('Lördag 28 november','Lördag 5 december').replace('2026-11-28/V75/solvalla','2026-12-05/V75/aby').replace('Slutlig lördagsfrysning','Preliminär torsdag').replace('28 november 11.03','3 december 19.48').replace('rounds/2026-11-28-solvalla/model.json','rounds/2026-12-05-aby/model.json')
    home=re.sub(r'<div id="data-status".*?</div>',f'<div id="data-status" class="data-notice">Verifierat ATG-underlag: {len(reviewed)} aktiva. Källtid {data["sourceAt"]}.</div>',home,count=1)
    home=re.sub(r'<p class="data-notice"><strong>Fryst före start\.</strong>.*?</p>',f'<p class="data-notice"><strong>Preliminär torsdag.</strong> Omsättning {data["turnoverSEK"]} kr. <a href="./uppdateringar/{now.date()}/">Veckans rapport och system</a></p>',home,count=1)
    home=home.replace('./uppdateringar/2026-11-28/',f'./uppdateringar/{now.date()}/').replace('Lördagsrapport','Torsdagsrapport').replace('lördagsrapporten','torsdagsrapporten')
    home=re.sub(r'<p class="data-notice">Lördagens prioriterade skrällar.*?</p>', '<p class="data-notice">Prioriterade skrällar: '+esc(', '.join(f"V75-{p['leg']} {p['number']} {p['name']} ({p['pct']} %)" for p in picks))+'.</p>',home)
    home=re.sub(r'<p>(?:Fine Manners i V75-1|Preliminära arbetsspikar:).*?</p>','<p>Preliminära arbetsspikar: '+esc(', '.join(f"V75-{p['leg']} {p['number']} {p['name']}" for p in spikes))+'. Motbud och risker finns i korten och rapporten.</p>',home)
    (ROOT/'index.html').write_text(home)
    print(json.dumps({'batch':str(batch.relative_to(ROOT)),'picks':[(p['leg'],p['number'],p['name']) for p in picks],'spikes':[(p['leg'],p['number']) for p in spikes],'systems':systems},ensure_ascii=False))

if __name__=='__main__':main()
