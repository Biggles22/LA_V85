import copy,unittest
from scripts.preview_changes import compare
class ComparisonTests(unittest.TestCase):
 def fixtures(self):
  d={'gameId':'V75_2026-12-12_33_5','date':'2026-12-12','snapshotId':'old','sourceAt':'2026-12-10T20:00:00+01:00','turnoverSEK':10,'races':[{'leg':1,'raceId':'r1','starts':[{'number':2,'name':'Horse','scratched':False,'driver':'A','pct':5,'odds':8}]}]}
  m={'gameId':d['gameId'],'races':[{'leg':1,'horses':[{'number':2,'name':'Horse','equipment':{'front_shoe':None}}]}]}
  return d,m
 def test_matching_round_changes_and_unknown_equipment(self):
  d,m=self.fixtures();n=copy.deepcopy(d);q=copy.deepcopy(m);n['snapshotId']='new';n['races'][0]['starts'][0].update(scratched=True,driver='B',pct=6);q['races'][0]['horses'][0]['equipment']['front_shoe']=1
  x=compare(d,n,m,q);self.assertEqual({h['field'] for h in x['changes']},{'scratched','driver','pct','equipment.front_shoe'});self.assertEqual(x['changes'][-1]['interpretation'],'reporting_coverage_change')
 def test_reject_other_game(self):
  d,m=self.fixtures();n=copy.deepcopy(d);n['gameId']='other'
  with self.assertRaises(ValueError):compare(d,n,m,m)
 def test_reject_renamed_horse(self):
  d,m=self.fixtures();n=copy.deepcopy(d);n['races'][0]['starts'][0]['name']='Another'
  with self.assertRaises(ValueError):compare(d,n,m,m)
