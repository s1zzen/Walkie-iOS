import unittest
from pathlib import Path
from pilot_dashboard import pilot_dashboard

CSV = Path(__file__).resolve().parent / 'pilot' / 'walkie_207.csv'


@unittest.skipUnless(CSV.exists(), "Local snapshot only")
class PilotTests(unittest.TestCase):
    def test_pilot_snapshot(self):
        for tab in ['project', 'route', 'together']:
            d = pilot_dashboard(tab, CSV)
            self.assertEqual(d['sample_kind'], 'pilot')
            self.assertEqual(d['run_id'], 'pilot-207')
            s = {c['chart_id']: [(i['value'], i['total']) for i in c['series']] for c in d['charts']}
            self.assertEqual(s['ОБ-1'], [(207, None), (69, None), (138, None)])
            if tab == 'project':
                self.assertEqual(s['В-02'], [(204, 207)])
                self.assertEqual(s['В-03'], [(204, 207), (92, 207), (77, 207)])
                self.assertEqual(s['В-11'][1], (28, 204))
                self.assertEqual(s['В-12'], [(9, 92), (22, 92)])
            elif tab == 'route':
                self.assertEqual(s['И1-1'], [(27, 69), (39, 69)])
                self.assertEqual(s['И2-1'], [(32, 69), (35, 69)])
                self.assertEqual(s['И3-2'][:4], [(17, 17), (4, 17), (3, 17), (0, 17)])
            else:
                self.assertEqual(s['Г1-2'], [(18, 35), (17, 34)])
                self.assertEqual(s['Г2-2'], [(3, 16), (2, 9), (1, 7), (7, 19), (5, 19)])
                self.assertEqual(s['Г3-1'][-1], (65, 138))

    def test_paid_phase_is_not_launched(self):
        d = pilot_dashboard('together', CSV)
        states = {c['chart_id']: c['state'] for c in d['charts']}
        self.assertEqual(states['Г2-3'], 'disabled')
        self.assertEqual(states['Г2-4'], 'disabled')


if __name__ == '__main__':
    unittest.main()
