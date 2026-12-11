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
    weekday='fredag' if now.weekday()==4 else 'torsdag'
    phase='FRIDAY_PRELIMINARY' if now.weekday()==4 else 'THURSDAY_PRELIMINARY'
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
            for category in ('form','class'):
                rating=proxy(l,h['number'],category)
                if rating:argument+=f" {category}-proxy rank {rating['rank']}/{rating['covered']}."
            opponents=[x['name'] for x in ordered[:3] if x['number']!=h['number']][:2]
            risk=f"Motbud: {', '.join(opponents)}. Spår {h['postPosition']}, {h['distance']} meter {r['startMethod']}; faktisk spetschans och dagsform är inte verifierade."
            if h.get('oddsCapped'):risk+=' ATG:s odds är censurerat vid 99,99; inget exakt vinnarodds kan anges.'
            if m['expandedScoreRank']>6:risk+=' Den utökade modellen ger svagt stöd; modellernas bedömning skiljer sig tydligt.'
            gear=[]
            for key,label in [('front_shoe','fram'),('back_shoe','bak')]:
                gear.append(('skor ' if equipment.get(key)==1 else 'barfota ' if equipment.get(key)==0 else 'okänt ')+label)
            argument+=' Anmält: '+', '.join(gear)+'. Kusk: '+h['driver']+'.'
            if r['startMethod']=='volte':risk+=' Voltstart: startmomentet är osäkert; bakspår eller tillägg kan kräva extra mark. '
            if h['distance']>r['distance']:risk+=f" Hästen står {h['distance']-r['distance']} meter bakom grunddistansen."
            if r['distance']>=2600:risk+=' Ingen individuell uthållighetsbedömning kan säkerställas av enbart femstartsproxyer.'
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
    for l,n in [(r['leg'], r['top3']['historyScore'][0]) for r in models['races'] if r['top3']['historyScore'][0]==r['top3']['expandedScore'][0]]:
        m=mh[l,n]
        if m['historyScoreRank']>2 or m['expandedScoreRank']>2:continue
        p=next(x for x in reviewed if x['leg']==l and x['number']==n)
        challengers=[h['name'] for h in sorted(active(l),key=lambda h:-h['pct']) if h['number']!=n][:2]
        spikes.append({**p,'type':'spike','challengers':challengers,'reason':p['reason']+' Preliminär arbetsspik, inte kalibrerad vinstchans.'})
    spikes=sorted(spikes,key=lambda p:(-p['pct'],p['leg']))[:2]
    latest=sorted(read(ROOT/'resultat/data.json')['rounds'],key=lambda r:r['date'])[-1]
    budget_limit=latest['costSEK']
    systems={}; base=[];reserves=[]
    for l in races:
        hist=next(r for r in models['races'] if r['leg']==l)['top3']['historyScore']
        exp=next(r for r in models['races'] if r['leg']==l)['top3']['expandedScore']
        ns=list(dict.fromkeys(hist+exp+[h['number'] for h in market[l-1]['top3']]))
        spike=next((p for p in spikes if p['leg']==l),None)
        base.append([spike['number']] if spike else ns[:5])
        reserves.append({'leg':l,'numbers':[h['number'] for h in sorted(active(l),key=lambda h:(-h['pct'],h['number']))]})
    # Trim the lowest-priority tail to the latest confirmed stake example;
    # the explicit example budget is met; keep spike legs untouched.
    while math.prod(map(len,base))*.6>budget_limit:
        candidates=[(len(ns),i) for i,ns in enumerate(base) if len(ns)>1 and not any(p['leg']==i+1 for p in spikes)]
        if not candidates:break
        _,i=max(candidates);base[i].pop()
    b=[list(x) for x in base]
    for p in spikes:
        opp=next(h['number'] for h in active(p['leg']) if h['name']==p['challengers'][0]);b[p['leg']-1].append(opp)
    for key,sel in [('A',base),('BUncut',b)]:
        rows=math.prod(map(len,sel));systems[key]={'selections':sel,'reserveOrder':[{'leg':r['leg'],'numbers':[n for n in r['numbers'] if n not in sel[r['leg']-1]]} for r in reserves],'rows':rows,'costSEK':round(rows*.6,2)}
    budget=systems['A']['costSEK'];limited=[list(x) for x in b];removed=[]
    while math.prod(map(len,limited))*.6>budget:
        candidates=[(len(ns),i) for i,ns in enumerate(limited) if len(ns)>1 and not any(p['leg']==i+1 for p in spikes)]
        if not candidates:break
        _,i=max(candidates);removed.append({'leg':i+1,'number':limited[i].pop()})
    rows=math.prod(map(len,limited));systems['BWithinBudget']={'selections':limited,'reserveOrder':[{'leg':r['leg'],'numbers':[n for n in r['numbers'] if n not in limited[r['leg']-1]]} for r in reserves],'rows':rows,'costSEK':round(rows*.6,2),'removedToFit':removed}
    removed_text=', '.join(f"V75-{p['leg']} #{p['number']} {name(p['leg'],p['number'])}" for p in removed)
    analysis={'schemaVersion':1,'roundId':info['id'],'gameId':data['gameId'],'snapshotId':data['snapshotId'],'sourceAt':data['sourceAt'],'reviewedAt':now.isoformat(),'version':now.isoformat(),'status':phase,'picks':picks+spikes,'spikeCandidates':spikes,'qualifiedOutsiders':qualified,'outsiderRuleSource':'efteranalys/2026-11-21/lessons.json#followUp','theoreticalSystems':{'rowPriceSEK':.6,'pricingBasis':'Räkneantagande från senast bekräftade V75-kvitto; aktuell omgång har inget verifierat radpris i importerad ATG-data.','stakeFraction':1,'budgetExampleSEK':budget,'budgetLimitSEK':budget_limit,'budgetSource':f"Senast bekräftad kupong {latest['date']}: {budget_limit} kr.",**systems},'limitations':['Samma aktuella snapshot för marknad och båda modeller.','Modellpoäng är inte kalibrerade vinstchanser.','B inom budget tar bort sista garderingsstreck enligt den frysta ordningen; det är ett teoretiskt jämförelsealternativ.']}
    write(rd/'analysis.json',analysis);write(batch/'analysis.json',analysis)
    write(batch/'manual-review.json',{'snapshotId':data['snapshotId'],'reviewedAt':now.isoformat(),'activeHorsesReviewed':len(reviewed),'horses':reviewed})
    write(batch/'market.json',{'capturedAt':data['retrievedAt'],'sourceAt':data['sourceAt'],'snapshotId':data['snapshotId'],'races':market})
    from external_prestart import capture
    write(batch/'external-sources.json',capture(data))
    for src,dest in [('data.json','published-data.json'),('form.json','form.json'),('model.json','model.json')]:shutil.copy2(rd/src,batch/dest)
    prior_batches=[p for p in batches if p.parent != batch and (p.parent/'manifest.json').exists()]
    changes=None
    if prior_batches:
        from preview_changes import compare
        previous_batch=prior_batches[-1].parent
        changes=compare(read(previous_batch/'published-data.json'),data,read(previous_batch/'models.json'),models)
        changes['previousBatch']=previous_batch.name
        changes['comparedAt']=dt.datetime.now(dt.timezone.utc).isoformat()
        write(batch/'changes-since-previous.json',changes)
    for filename in ['publish_weekly_preview.py','preview_changes.py','external_prestart.py','rank_current_catboost.py','compare_current_models.py']:
        shutil.copy2(ROOT/'scripts'/filename,batch/'raw'/filename)
    write(batch/'versions.json',{'software':model['software'],'parameters':model['parameters'],'training':model['training'],'baseCodeCommit':subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip(),'scriptSha256':{n:digest(ROOT/'scripts'/n) for n in ['publish_weekly_preview.py','preview_changes.py','external_prestart.py','rank_current_catboost.py','compare_current_models.py']}})
    write(batch/'verification.json',{'gameId':data['gameId'],'date':info['date'],'track':info['track'],'raceIds':[r['raceId'] for r in data['races']],'snapshotId':data['snapshotId'],'active':len(reviewed),'scratched':sum(h['scratched'] for r in data['races'] for h in r['starts']),'sourceAt':data['sourceAt'],'retrievedAt':data['retrievedAt'],'deadline':data['startTime']})
    for p in (batch/'raw').glob('*.json'):
        with gzip.open(str(p)+'.gz','wb') as out:out.write(p.read_bytes())
        p.unlink()
    write(batch/'manifest.json',{'capturedAt':dt.datetime.now(dt.timezone.utc).isoformat(),'snapshotId':data['snapshotId'],'files':{str(p.relative_to(batch)):{'sha256':digest(p),'bytes':p.stat().st_size} for p in batch.rglob('*') if p.is_file() and p.name!='manifest.json'}})
    # A Thursday index is explicitly preliminary; Saturday must select its own batch.
    write(batch.parent/'prestart-index.json',{'schemaVersion':1,'roundId':info['id'],'gameId':data['gameId'],'primaryBatch':batch.name,'snapshotId':data['snapshotId'],'sourceAt':data['sourceAt'],'selectedAt':dt.datetime.now(dt.timezone.utc).isoformat(),'observedAt':models['observedAt'],'captureWindow':{'startedAt':models['runStartedAt'],'finishedAt':dt.datetime.now(dt.timezone.utc).isoformat()},'files':{k:batch.name+'/'+v for k,v in {'manifest':'manifest.json','models':'models.json','market':'market.json','analysis':'analysis.json','manualReview':'manual-review.json','externalSources':'external-sources.json','verification':'verification.json','versions':'versions.json'}.items()},'bettingDeadline':data['startTime'],'status':phase,'note':'Inte den slutliga lördagsobservationen.'})
    info['overview']='uppdateringar/'+now.date().isoformat()+'/'
    write(ROOT/'rounds.json',cfg)
    title=f"{data['track']} {data['date']} — preliminär {weekday}"
    prefix='../../'+str(batch.relative_to(ROOT))+'/'
    def names(l,ns):return ', '.join(str(n)+' '+name(l,n) for n in ns)
    def cards(items):
        return ''.join(f"<article class='panel'><h3>{data['gameType']}-{p['leg']} #{p['number']} {esc(p['name'])} · {p['pct']} %</h3><p>{esc(p['reason'])}</p><p><strong>Risk:</strong> {esc(p['risk'])}</p></article>" for p in items) or '<p>Inga kandidater klarar granskningen i denna observation.</p>'
    comparison=''.join(f"<tr><td>{r['leg']}</td><td>{esc(names(r['leg'],r['top3']['historyScore']))}</td><td>{esc(names(r['leg'],r['top3']['expandedScore']))}</td><td>{esc(names(r['leg'],[h['number'] for h in market[r['leg']-1]['top3']]))}</td></tr>" for r in models['races'])
    system_rows=''.join(f"<tr><td>{key}</td><td>{' / '.join(','.join(map(str,ns)) for ns in s['selections'])}</td><td>{s['rows']}</td><td>{s['costSEK']:.2f} kr</td></tr>" for key,s in systems.items())
    field=''
    for r in data['races']:
        l=r['leg'];field+=f"<h3>{data['gameType']}-{l} · {r['distance']} m {esc(r['startMethod'])}</h3>"
        for p in (h for h in reviewed if h['leg']==l):
            category='favorit' if p['number']==market[l-1]['top3'][0]['number'] else 'lågprocentare' if p['pct']<10 else 'utmanare'
            field+=f"<details><summary>#{p['number']} {esc(p['name'])} · {category} · {p['pct']} % · odds {p['odds'] if p['odds'] else 'saknas/censurerat'}</summary><p>{esc(p['reason'])}</p><p>{esc(p['risk'])}</p><p><a href='{esc(p['sources'][1])}'>ATG form- och identitetskälla</a></p></details>"
    external=read(batch/'external-sources.json')
    external_text=''.join('<li>'+esc(s['name'])+': '+esc(s['status'])+'</li>' for s in external['sources'])
    total=sum(len(r['starts']) for r in data['races']); scratched=total-len(reviewed)
    report=ROOT/'uppdateringar'/now.date().isoformat();report.mkdir(parents=True,exist_ok=True)
    change_html='<h2>Förändringar sedan föregående observation</h2>'
    if changes:
        change_html+=f"<p>Jämförelse med {changes['previousSourceAt']}. Omsättning {changes['previousTurnoverSEK']:.2f} → {changes['turnoverSEK']:.2f} kr. <a href='{prefix}changes-since-previous.json'>Fullständig jämförelse</a> · <a href='../2026-12-10/'>Bevarad torsdagsrapport</a>.</p>"
        change_html+='<ul>'+''.join('<li>V75-'+str(c['leg'])+' #'+str(c['number'])+' '+esc(c['name'])+': '+esc(c['field'])+' '+esc(c['before'])+' → '+esc(c['after'])+'</li>' for c in changes['changes'] if c['field']!='pct' or abs(c['after']-c['before'])>=1)+'</ul>'
        if not any(c['field'] in ('scratched','driver') or c['field'].startswith('equipment.') for c in changes['changes']):change_html+='<p>Inga ändrade strykningar, kuskar eller anmälda utrustningsvärden jämfört med föregående observation.</p>'
    else:change_html+='<p>Ingen tidigare jämförbar observation finns.</p>'
    content=f'''<!doctype html><html lang="sv"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{esc(title)} | V75travet.se</title><link rel="stylesheet" href="../../site-shell.css"><link rel="stylesheet" href="../../v75-brand.css"><link rel="stylesheet" href="../../efteranalys/reports.css"><script src="../../site-navigation.js" defer></script></head><body class="review-page"><main><a href="../../">V75travet.se</a><h1>{esc(title)}</h1><p>ATG-källtid {data['sourceAt']}. Hämtad {data['retrievedAt']}. {len(reviewed)} aktiva av {total} anmälda, {scratched} strukna. Omsättning {data['turnoverSEK']:.2f} kr. Verifierat spelstopp {data['startTime']}.</p><p>GameId {data['gameId']}. Snapshot {data['snapshotId']}. Preliminärt underlag som kan ändras före start. Inga spel är lagda.</p><h2>Prioriterade skrällar</h2>{cards(picks)}<p>Urval enligt beslutet 22 november: under 10 %, historikrank 1–6 och bästa tredjedelen i form eller klass med minst halva fältet täckt. Högst tre totalt och en per avdelning. Detta är en oprövad urvalsregel.</p><h2>Preliminära arbetsspikar</h2>{cards(spikes)}<p>Arbetsspik är ett redaktionellt systemval. Ingen kalibrerad vinstchans över 50 % har fastställts. Motbuden ingår i alternativ B.</p><h2>Båda modellerna och marknadsbaslinjen</h2><p>Modellpoäng är inte kalibrerade vinstchanser. Historisk CatBoost är historikbaserad; utökad CatBoost är experimentell och marknadspåverkad. Historiska testmått gäller V85, inte separat V75-validering. Tidiga odds med låg omsättning och censurerade 99,99-odds kräver försiktighet.</p><div class="table-wrap"><table><tr><th>Avd</th><th>Historisk CatBoost</th><th>Utökad CatBoost</th><th>Marknad topp tre</th></tr>{comparison}</table></div><h2>Teoretiska jämförelsesystem</h2><p>Räkneantagande: radpris 0,60 kr från senast bekräftade V75-kvitto och insatsandel 100 %. ATG-importen saknar verifierat radpris för den aktuella omgången; kostnaderna är därför preliminära. Räkneexemplets budgettak {budget_limit:.2f} kr kommer från senast bekräftad kupong {latest['date']}. A:s faktiska kostnad {budget:.2f} kr används för den parade jämförelsen.</p><div class="table-wrap"><table><tr><th>Alternativ</th><th>Val avd 1–{data['legs']}</th><th>Rader</th><th>Kostnad</th></tr>{system_rows}</table></div><p>Oskuret B kostar {systems['BUncut']['costSEK']-budget:.2f} kr mer än A. B inom budget tar bort: {esc(removed_text) or 'inga streck'}. Full reservordning finns i <a href="{prefix}analysis.json">analysfilen</a>.</p>{change_html}<h2>Samtliga aktiva hästar</h2><p>Form, klass och distans bedöms genom dokumenterade historiska proxyer. Spår och startmetod visas, men faktisk spetschans och dagsform är inte verifierade. Anmäld utrustning är en aktuell uppgift, inte ett påstående om ändring från tidigare start. Förändringar i kusk och anmäld utrustning jämförs endast med tidigare observation för samma omgång i avsnittet ovan. En okänd utrustningsuppgift som nu rapporterats är ingen verifierad balansändring från hästens tidigare lopp.</p>{field}<h2>Externa källor och begränsningar</h2><ul>{external_text}</ul><p>Olösta ties och oordnade grupper blir inte strikt topp tre. Saknade eller låsta prognoser har inte återskapats.</p><p><a href="{prefix}manual-review.json">Full granskning</a> · <a href="{prefix}models.json">Båda modellernas frysta prognoser</a> · <a href="{prefix}market.json">Marknadsbaslinje</a> · <a href="{prefix}external-sources.json">Externa källbevis och capture-tider</a> · <a href="{prefix}manifest.json">Manifest</a> · <a href="../../archive/2026-12-05-aby/forhand.html">Åbys arkiverade startsida</a></p></main></body></html>'''
    (report/'index.html').write_text(content)
    home=(ROOT/'index.html').read_text()
    home=home.replace('Åby 5 december','Östersund 12 december').replace('Åby.','Östersund.').replace('5 DECEMBER 2026','12 DECEMBER 2026').replace('Lördag 5 december','Lördag 12 december').replace('2026-12-05/V75/aby','2026-12-12/V75/ostersund').replace('Slutlig lördagsfrysning','Preliminär '+weekday).replace('Preliminär torsdag','Preliminär '+weekday).replace('rounds/2026-12-05-aby/model.json',f"rounds/{info['id']}/model.json").replace('verifierade Åby-snapshoten','verifierade Östersund-snapshoten')
    home=re.sub(r'<div id="data-status".*?</div>',f'<div id="data-status" class="data-notice">Verifierat ATG-underlag: {len(reviewed)} aktiva. Källtid {data["sourceAt"]}.</div>',home,count=1)
    home=re.sub(r'<p class="data-notice"><strong>.*?</p>',f'<p class="data-notice"><strong>Preliminär {weekday}.</strong> Omsättning {data["turnoverSEK"]} kr. <a href="./uppdateringar/{now.date()}/">Veckans rapport, system och marknadsbaslinje</a></p>',home,count=1)
    home=home.replace('./uppdateringar/2026-12-10/',f'./uppdateringar/{now.date()}/')
    home=home.replace('./uppdateringar/2026-12-05/',f'./uppdateringar/{now.date()}/').replace('Slutlig lördagsrapport','Preliminär veckorapport').replace('lördagsrapporten','veckorapporten')
    home=re.sub(r'<p class="data-notice">Prioriterade skrällar:.*?</p>','<p class="data-notice">Prioriterade skrällar: '+esc(', '.join(f"V75-{p['leg']} #{p['number']} {p['name']} ({p['pct']} %)" for p in picks))+'.</p>',home)
    home=re.sub(r'<p>(?:Slutliga|Preliminära) arbetsspikar:.*?</p>','<p>Preliminära arbetsspikar: '+esc(', '.join(f"V75-{p['leg']} #{p['number']} {p['name']}" for p in spikes))+'. Motbud och risker finns i korten och rapporten.</p>',home)
    home=re.sub(r'(<dd id="source-time">).*?(</dd>)',lambda m:m[1]+esc(data['sourceAt'])+m[2],home)
    (ROOT/'index.html').write_text(home)
    structure=ROOT/'SITE_STRUCTURE.md';text=structure.read_text();start=text.index('`rounds.json` väljer');end=text.index('\n\nHuvudmenyn',start)
    text=text[:start]+f"`rounds.json` väljer aktuell omgång. Aktuell arbetsyta är V75 Östersund 12 december 2026 med sju avdelningar. ATG-källtid {data['sourceAt']}; {len(reviewed)} aktiva av {total} anmälda. Båda modellvarianterna, formrapporten och marknadsbaslinjen är bundna till snapshot {data['snapshotId']}. Veckans preliminära rapport finns under `uppdateringar/{now.date()}/`. Åbys tidigare startsida är bevarad under `archive/2026-12-05-aby/forhand.html`; arkivering efter loppen är inte en ny förhandsfrysning."+text[end:];structure.write_text(text)
    print(json.dumps({'batch':str(batch.relative_to(ROOT)),'picks':[(p['leg'],p['number'],p['name']) for p in picks],'spikes':[(p['leg'],p['number'],p['name']) for p in spikes],'systems':systems},ensure_ascii=False))

if __name__=='__main__':main()
