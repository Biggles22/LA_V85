"""Verify receipt transcription, row settlement and the published results page."""
import itertools
import json
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


class ResultsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = json.loads((ROOT / 'resultat/data.json').read_text())
        cls.html = (ROOT / 'resultat/index.html').read_text()

    def test_receipt_costs_and_independent_row_enumeration(self):
        expected = {'2026-10-03': (486, 6, 595.5), '2026-10-10': (720, 5, 56),
                    '2026-10-17': (540, 2, 0), '2026-10-24': (486, 5, 108),
                    '2026-10-31': (648, 8, 1338), '2026-11-07': (1000, 7, 12.5),
                    '2026-11-14': (960, 6, 238.5), '2026-11-21': (900, 4, 0),
                    '2026-11-28': (1200, 6, 230), '2026-12-05': (921.6, 4, 0), '2026-12-12': (960, 5, 88)}
        for round_ in self.data['rounds']:
            with self.subTest(track=round_['track']):
                choices = [[h['number'] for h in leg['selected']] for leg in round_['legs']]
                winners = [{h['number'] for h in leg['winners']} for leg in round_['legs']]
                counts = {str(k): 0 for k in range(5, len(choices) + 1)}
                rows = list(itertools.product(*choices))
                for row in rows:
                    correct = sum(n in valid for n, valid in zip(row, winners))
                    if correct >= 5:
                        counts[str(correct)] += 1
                self.assertEqual(counts, round_['winningRows'])
                self.assertEqual(round(len(rows) * round_.get('rowPriceSEK', .5) * round_['stakeFraction'], 2), round_['costSEK'])
                prize = sum(counts[k] * p['amountSEK'] * round_['stakeFraction'] for k, p in round_['payouts'].items())
                self.assertEqual(prize, round_['prizeSEK'])
                self.assertEqual((round_['costSEK'], round_['hits'], prize), expected[round_['date']])
                self.assertIn('omgang-' + round_['date'], self.html)

    def test_bergsaker_receipt_and_unused_reserve(self):
        r = next(r for r in self.data['rounds'] if r['date'] == '2026-11-07')
        self.assertEqual([[h['number'] for h in leg['selected']] for leg in r['legs']],
                         [[1,5,6,9], [1,2,3,4,5], [1,6,7,8,9], [6], [1,4,12,14], [5,6], [6], [5,6,8,9,14]])
        self.assertEqual([leg['reserves'] for leg in r['legs']],
                         [[2,4], [10,11], [11,5], [1,8], [10,6], [1,2], [7,4], [1,2]])
        self.assertEqual(r['submittedAt'], '2026-11-07 13:22')
        self.assertEqual(r['rows'], 4000)
        self.assertEqual(r['winningRows'], {'5':147, '6':19, '7':1, '8':0})
        self.assertFalse(r['legs'][3]['hit'])
        self.assertFalse(any(leg['scratchedSelected'] for leg in r['legs']))
        self.assertIn('13:22', self.html)
        self.assertIn('−987,50 kr', self.html)

    def test_totals_and_home_navigation(self):
        rounds = self.data['rounds']
        self.assertAlmostEqual(sum(r['costSEK'] for r in rounds), 8821.6)
        self.assertEqual(sum(r['prizeSEK'] for r in rounds), 2666.5)
        self.assertAlmostEqual(sum(r['netSEK'] for r in rounds), -6155.1)
        self.assertEqual(sum(r['netSEK'] > 0 for r in rounds), 2)
        for value in ['8 821,60', '2 666,50', '−6 155,10', '30,2']:
            self.assertIn(value, self.html)
        self.assertIn('href="./resultat/"', (ROOT / 'index.html').read_text())
        self.assertIn("url('resultat/')", (ROOT / 'site-navigation.js').read_text())

    def test_ostersund_settled_receipt(self):
        import gzip
        import hashlib
        r = self.data['rounds'][0]
        self.assertEqual(r['date'], '2026-12-12')
        self.assertEqual(r['submittedAt'], '2026-12-12 13:11')
        self.assertEqual(r['gameId'], 'V75_2026-12-12_33_5')
        self.assertEqual([[h['number'] for h in leg['selected']] for leg in r['legs']],
                         [[2,3,8,9],[2,5,6,8,9],[9],[3,4,6,14,15],[4],[2,5,7,10],[1,7,12,15]])
        self.assertEqual(r['rows'], 1600)
        self.assertEqual(r['winningRows'], {'5':4,'6':0,'7':0})
        self.assertEqual(r['paidOutSEK'], 88)
        self.assertEqual(r['netSEK'], -872)
        self.assertTrue(all(leg['reserves'] is None for leg in r['legs']))
        self.assertIsNone(r['reserveActivation'])
        evidence = ROOT / r['sourceEvidencePath']
        self.assertEqual(hashlib.sha256(gzip.decompress(evidence.read_bytes())).hexdigest(), r['sourceSha256'])
        receipt = ROOT / r['receiptEvidence']['path']
        self.assertEqual(hashlib.sha256(receipt.read_bytes()).hexdigest(), r['receiptEvidence']['sha256'])
        report = json.loads((ROOT / 'efteranalys/2026-12-12/results.json').read_text())
        self.assertEqual(report['confirmedUserCoupon']['paidOutSEK'], 88)
        self.assertEqual(report['confirmedUserCoupon']['status'], 'verified')
        self.assertIn('Ej visade', self.html)
        self.assertIn('−872 kr', self.html)

    def test_dead_heats_and_jackpot(self):
        jagersro = next(r for r in self.data['rounds'] if r['date'] == '2026-10-24')
        self.assertEqual([w['number'] for w in jagersro['legs'][2]['winners']], [2, 9])
        self.assertEqual([w['number'] for w in jagersro['legs'][6]['winners']], [5, 6])
        bjerke = next(r for r in self.data['rounds'] if r['track'] == 'Bjerke')
        self.assertEqual(bjerke['winningRows']['7'], 15)
        self.assertTrue(bjerke['payouts']['6']['jackpot'])
        self.assertEqual(bjerke['payouts']['6']['amountSEK'], 0)

    def test_new_v75_receipts_keep_full_stake_and_reserves(self):
        self.assertEqual(len({r['date'] for r in self.data['rounds']}), 11)
        aby = next(r for r in self.data['rounds'] if r['date'] == '2026-12-05')
        self.assertEqual(aby['rows'], 1536)
        self.assertEqual(aby['stakeFraction'], 1)
        self.assertEqual(aby['submittedAt'], '2026-12-05 13:08')
        self.assertEqual([[h['number'] for h in leg['selected']] for leg in aby['legs']],
                         [[1,2,5,6],[3],[1,2,9,10],[1,5,8,9,11,12],[1,2,5,9],[6],[3,6,8,12]])
        self.assertEqual([leg['reserves'] for leg in aby['legs']],
                         [[11,3],[11,1],[7,3],[2,15],[10,11],[5,11],[2,14]])
        solvalla = next(r for r in self.data['rounds'] if r['date'] == '2026-11-28')
        self.assertEqual(solvalla['rows'], 2000)
        self.assertEqual(solvalla['stakeFraction'], 1)
        self.assertEqual(solvalla['submittedAt'], '2026-11-28 11:54')
        self.assertEqual(solvalla['winningRows']['6'], 5)
        self.assertEqual(solvalla['winningRows']['5'], 70)
        self.assertIn('100 % insats', self.html)


if __name__ == '__main__':
    unittest.main()

