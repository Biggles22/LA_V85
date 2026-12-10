import unittest
from unittest.mock import patch
from scripts.external_prestart import Tables, capture

class TableEvidenceTests(unittest.TestCase):
    def test_cells_and_entities_are_retained_without_page_republication(self):
        parser=Tables();parser.feed('<h4>Avd 1</h4><table><tr><th>Nr</th><th>Tipper AI</th></tr><tr><td>2</td><td><b>77</b></td></tr></table>')
        self.assertEqual(parser.tables,[[['Nr','Tipper AI'],['2','77']]])
    def test_distinct_tables_do_not_mix_rows(self):
        parser=Tables();parser.feed('<table><tr><td>A</td></tr></table><table><tr><td>B</td></tr></table>')
        self.assertEqual(parser.tables,[[['A']],[['B']]])

    def test_travia_highlights_follow_current_active_horses(self):
        page='Åby 5 december 2026 Uppdaterad 03:43 SPIK V75-2 65 % spelad 3 Prince Harry SKRÄLL V75-6 2 % spelad 4 O.M.Lewis ÖVERSPELAD V75-5 25 % spelad 2 Five Billion'
        class Response:
            def __enter__(self): return self
            def __exit__(self,*args): return False
            def read(self): return page.encode()
        races=[]
        for leg in range(1,8):
            starts=[]
            if leg==2:starts=[{'number':3,'name':'Prince Harry','scratched':False}]
            if leg==5:starts=[{'number':2,'name':'Five Billion','scratched':False}]
            if leg==6:starts=[{'number':4,'name':'O.M.Lewis','scratched':False}]
            races.append({'leg':leg,'raceId':f'r{leg}','starts':starts})
        data={'roundId':'2026-12-05-aby','date':'2026-12-05','track':'Åby','legs':7,'gameId':'g','races':races}
        with patch('urllib.request.urlopen',return_value=Response()):
            source=capture(data)['sources'][0]
        self.assertEqual(source['status'],'public_partial_unordered')
        self.assertEqual([(h['type'],h['leg'],h['number']) for h in source['highlights']],
                         [('spike',2,3),('outsider',6,4),('overplayed',5,2)])

if __name__=='__main__':unittest.main()
