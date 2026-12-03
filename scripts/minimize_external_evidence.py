"""Minimize unpublished external capture evidence before public distribution."""
import hashlib
import json
from pathlib import Path
root=Path(__file__).resolve().parents[1]
b=root/'research/comparison/2026-12-05/20261203T190244Z'
sources=json.loads((b/'external-sources.json').read_text())
evidence=[]
for source in sources['sources']:
    if source.get('evidenceFile'):
        evidence.append({k:source[k] for k in ('name','url','capturedAt','sha256','note') if k in source})
        source['originalResponseSha256']=source.pop('sha256')
        source['evidenceFile']='source-evidence.json'
(b/'source-evidence.json').write_text(json.dumps({'sources':evidence,'note':'Normalized attributable evidence only; full third-party pages are not redistributed.'},ensure_ascii=False,indent=2)+'\n')
(b/'external-sources.json').write_text(json.dumps(sources,ensure_ascii=False,indent=2)+'\n')
m=json.loads((b/'manifest.json').read_text())
m['files']={str(p.relative_to(b)):{'sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'bytes':p.stat().st_size} for p in b.rglob('*') if p.is_file() and p.name!='manifest.json' and not p.name.endswith('.html.gz')}
(b/'manifest.json').write_text(json.dumps(m,ensure_ascii=False,indent=2)+'\n')
