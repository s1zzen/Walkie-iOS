import unittest
from audit import calculate, fixture
from pilot_dashboard import qa_dashboard


class AuditTests(unittest.TestCase):
    def test_totals(self):
        actual = calculate(fixture())
        for k,v in dict(records=207, issued=204, starts=92, R14='22/92', pro_shown=172,
                        pro_per_shown='28/172',pro_per_issued='28/204',charges=0,
                        I1=['27/69','39/69'], I2=['32/69','35/69'], I3=['4/17','3/16'],
                        G1=['18/35','17/34'], G3=['30/35','35/34'], G2=['2/9','1/7'],
                        checkout_separate='7/19',G1_pp=-1.80,G3_mean=.178).items():
            self.assertEqual(actual[k],v,k)
        for tab in ['project','route','together']:
            self.assertTrue(any(c['series'] for c in qa_dashboard(tab)['charts']))

    def test_duplicate(self):
        rows=fixture()
        rows[1]['invite__recipient_key']=rows[2]['invite__recipient_key']
        with self.assertRaises(ValueError):
            calculate(rows)
