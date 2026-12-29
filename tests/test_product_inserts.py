import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from product_inserts import compile_plan, digest


class InsertTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        folder = self.root/'key'
        folder.mkdir()
        self.file = folder/'scene.webm'
        self.file.write_bytes(b'not video; test timing metadata only')
        event = dict(id='a', start=.2, action=.5, settled=1.1, op='click', feedback=[0, 1, 2, 3], result='ok')
        self.receipt = folder/'capture.json'
        self.receipt.write_text(json.dumps(dict(schema='offline-demo/1', status='pending-review',
            file=self.file.name, key='key', version='v1', sha256=digest(self.file), events=[event],
            viewport={'width': 960, 'height': 540}, seconds=6, approximateLead=.5)))
        self.shot = dict(id='demo', kind='proof', purpose='result', duration=4, events=['a'],
                         reviewedLead=.4, receipt='key/capture.json')
        self.intro = dict(id='intro', kind='illustration', purpose='question', duration=2)

    def plan(self, **change):
        return compile_plan(dict(fps=25, version='v1', shots=[self.intro, dict(self.shot, **change)]), self.root)

    def test_handoff(self):
        result = self.plan(holdAt=2)
        self.assertEqual((result['owner'], result['status'], result['frames']), ('editor','pending-review',150))
        s = result['shots'][1]
        self.assertEqual((s['frame'], s['holdAt'], s['trim']), (50, 50, 10))

    def test_reject_lost_feedback(self):
        for change in [dict(holdAt=1), {'in': 2}, dict(events=['missing']), dict(duration=1.2),
                       dict(duration=7), dict(receipt='../capture.json')]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.plan(**change)
        del self.shot['reviewedLead']
        with self.assertRaises(ValueError):
            self.plan()

    def test_old_media(self):
        self.file.write_bytes(b'changed')
        with self.assertRaises(ValueError):
            self.plan()

    def test_rejected_and_old(self):
        data = json.loads(self.receipt.read_text())
        for change in [dict(status='rejected'), dict(version='v0')]:
            self.receipt.write_text(json.dumps(dict(data, **change)))
            with self.assertRaises(ValueError):
                self.plan()

    def test_no_fake_evidence(self):
        self.intro['events'] = ['a']
        with self.assertRaises(ValueError):
            self.plan()


if __name__ == '__main__':
    unittest.main()
