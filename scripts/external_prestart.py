"""Capture normalized public evidence; never redistribute third-party pages."""
import datetime as dt
import hashlib
import re
import urllib.request
from html.parser import HTMLParser

class Tables(HTMLParser):
    def __init__(self):
        super().__init__();self.tables=[];self.rows=None;self.row=None;self.cell=None;self.text=[]
    def handle_starttag(self,tag,attrs):
        if tag=='table':self.rows=[]
        if tag=='tr':self.row=[]
        if tag in ('td','th'):self.cell=[]
    def handle_data(self,value):
        self.text.append(value)
        if self.cell is not None:self.cell.append(value)
    def handle_endtag(self,tag):
        if tag in ('td','th') and self.cell is not None:
            if self.row is not None:self.row.append(' '.join(' '.join(self.cell).split()))
            self.cell=None
        if tag=='tr' and self.rows is not None and self.row is not None:self.rows.append(self.row);self.row=None
        if tag=='table' and self.rows is not None:self.tables.append(self.rows);self.rows=None

def capture(data):
    sources=[]
    for label,url in [('Travia omgångsanalys','https://travia.se/'+data.get('gameType','V75').lower()+'/'+data['roundId'].split('-',3)[3]+'-'+data['date']),('Tipper Trav','https://tippertrav.se/'),('Travtips AI','https://travtips.ai/sv/tips/v75')]:
        record={'name':label,'url':url,'capturedAt':dt.datetime.now(dt.timezone.utc).isoformat()}
        try:
            with urllib.request.urlopen(urllib.request.Request(url,headers={'User-Agent':'V75travet research'}),timeout=25) as response:raw=response.read()
            parser=Tables();parser.feed(raw.decode('utf-8'));text=' '.join(' '.join(parser.text).split())
            record.update(capturedAt=dt.datetime.now(dt.timezone.utc).isoformat(),responseSha256=hashlib.sha256(raw).hexdigest(),status='public_page_captured',publishedAt=None)
            if label=='Tipper Trav':
                tables=[rows for rows in parser.tables if rows and any('Tipper AI' in c for c in rows[0])]
                records=[]
                if len(tables)==data['legs'] and data['date'] in text and data['track'] in text:
                    for leg,rows in enumerate(tables,1):
                        column=next(i for i,c in enumerate(rows[0]) if 'Tipper AI' in c)
                        known={h['number']:h for h in data['races'][leg-1]['starts'] if not h['scratched']}
                        indices=[]
                        for row in rows[1:]:
                            if len(row)<=column:continue
                            n=re.match(r'\d+',row[0]);v=re.fullmatch(r'\d+(?:[,.]\d+)?',row[column])
                            if n and v and int(n[0]) in known:
                                if len(row)<2 or row[1].strip().casefold()!=known[int(n[0])]['name'].strip().casefold():raise ValueError('External horse name/number mismatch')
                                indices.append((int(n[0]),float(v[0].replace(',','.'))))
                        indices.sort(key=lambda p:(-p[1],p[0]))
                        if len({n for n,v in indices})!=len(indices):raise ValueError('Duplicate index runner')
                        if len(indices)<4:continue
                        first=[indices[0][0]] if indices[0][1]>indices[1][1] else None
                        strict=all(indices[i][1]>indices[i+1][1] for i in range(3))
                        records.append({'leg':leg,'raceId':data['races'][leg-1]['raceId'],'firstChoice':first[0] if first else None,'top3':[n for n,v in indices[:3]] if strict else None,'indices':[{'number':n,'index':v} for n,v in indices],'strictOrderedTop3Eligible':strict})
                record.update(status='public_numeric_index' if records else 'current_ranking_not_normalized',races=records,note='Olösta ties ger ingen strikt topp tre; numeriskt index är inte kalibrerad vinstchans.')
            elif label=='Travia omgångsanalys':
                picks=[]
                kinds={'SPIK':'spike','SKRÄLL':'outsider','ÖVERSPELAD':'overplayed'}
                pattern=r'\b(SPIK|SKRÄLL|ÖVERSPELAD)\s+V75-(\d)\s+(?:\d+(?:[,.]\d+)?\s*%\s+spelad\s+)?(\d+)\s+(?=(.{1,120}))'
                for raw_kind,raw_leg,raw_number,following_text in re.findall(pattern,text):
                    leg,number=int(raw_leg),int(raw_number)
                    if not (1<=leg<=data['legs']):continue
                    h=next((h for h in data['races'][leg-1]['starts'] if h['number']==number and not h['scratched']),None)
                    item={'type':kinds[raw_kind],'leg':leg,'number':number,'name':h['name']} if h and (following_text.casefold()+' ').startswith(h['name'].casefold()+' ') else None
                    if item and item not in picks:picks.append(item)
                stamp=re.search(r'Uppdaterad\s+(\d\d:\d\d)',text)
                current_date=dt.date.fromisoformat(data['date'])
                date_text=f'{current_date.day} december {current_date.year}'
                status='public_partial_unordered' if picks and date_text in text and data['track'] in text else 'current_prediction_not_verified'
                record.update(status=status,highlights=picks if status=='public_partial_unordered' else [],publicationTimeText=stamp[0] if stamp else None,strictOrderedTop3=False,note='Offentliga höjdpunkter verifierade i webbkällan under körningen; A/B/C-grupper förblir oordnade.' if status=='public_partial_unordered' else 'Rätt aktuell omgång eller aktiva höjdpunkter kunde inte verifieras.')
            else:record.update(status='current_prediction_not_verified',note='Aktuell strikt omgångsranking kunde inte verifieras; inga äldre förstaval återanvänds.')
        except Exception as error:record.update(status='capture_failed',error=type(error).__name__)
        sources.append(record)
    sources += [{'name':n,'status':'current_prediction_not_captured'} for n in ['Travmaskinen','V46','Travia AI','Travtipsaren','ATG Elli','Simsalabim Heat Rank']]
    return {'gameId':data['gameId'],'sources':sources}
