import unittest
from scripts.external_prestart import Tables

class TableEvidenceTests(unittest.TestCase):
    def test_cells_and_entities_are_retained_without_page_republication(self):
        parser=Tables();parser.feed('<h4>Avd 1</h4><table><tr><th>Nr</th><th>Tipper AI</th></tr><tr><td>2</td><td><b>77</b></td></tr></table>')
        self.assertEqual(parser.tables,[[['Nr','Tipper AI'],['2','77']]])
    def test_distinct_tables_do_not_mix_rows(self):
        parser=Tables();parser.feed('<table><tr><td>A</td></tr></table><table><tr><td>B</td></tr></table>')
        self.assertEqual(parser.tables,[[['A']],[['B']]])

if __name__=='__main__':unittest.main()
