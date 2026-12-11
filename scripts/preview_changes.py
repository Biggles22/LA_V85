"""Compare only matching prestart meetings; never use another round as baseline."""
def compare(previous, current, previous_models, current_models):
    if previous['gameId'] != current['gameId'] or previous['date'] != current['date']:
        raise ValueError('Different game/date cannot be compared')
    def horses(doc):
        return {(r['raceId'],h['number']):h for r in doc['races'] for h in r['starts']}
    old,new=horses(previous),horses(current)
    if set(old)!=set(new):raise ValueError('Race/start identities changed')
    for key in old:
        if old[key]['name']!=new[key]['name']:raise ValueError('Horse identity changed')
    def equipment(doc):
        if doc['gameId']!=current['gameId']:raise ValueError('Wrong model meeting')
        return {(r['leg'],h['number'],h['name']):h['equipment'] for r in doc['races'] for h in r['horses']}
    pe,ce=equipment(previous_models),equipment(current_models)
    changes=[]
    for r in current['races']:
        for h in r['starts']:
            p=old[r['raceId'],h['number']]
            for k in ('scratched','driver','postPosition','distance','pct','odds','oddsCapped'):
                if p.get(k)!=h.get(k):changes.append({'leg':r['leg'],'raceId':r['raceId'],'number':h['number'],'name':h['name'],'field':k,'before':p.get(k),'after':h.get(k)})
            key=(r['leg'],h['number'],h['name'])
            if key in pe and key in ce:
                for field in ce[key]:
                    if pe[key].get(field)!=ce[key][field]:
                        changes.append({'leg':r['leg'],'raceId':r['raceId'],'number':h['number'],'name':h['name'],'field':'equipment.'+field,'before':pe[key].get(field),'after':ce[key][field],'interpretation':'reported_value_change' if pe[key].get(field) is not None and ce[key][field] is not None else 'reporting_coverage_change'})
    return {'gameId':current['gameId'],'previousSnapshotId':previous['snapshotId'],'snapshotId':current['snapshotId'],'previousSourceAt':previous['sourceAt'],'sourceAt':current['sourceAt'],'previousTurnoverSEK':previous['turnoverSEK'],'turnoverSEK':current['turnoverSEK'],'changes':changes,'note':'Utrustning jämförs mellan två anmälningar, inte som verifierad ändring sedan hästens tidigare lopp. Null är okänt.'}
