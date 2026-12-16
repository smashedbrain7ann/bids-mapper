import json
import tempfile
import unittest
from pathlib import Path
from bids_shared.core import Mapper, Planner, contains_identifier


class PrivacyGuardTests(unittest.TestCase):
    def test_empty_openneuro_accession(self):
        self.assertFalse(contains_identifier({'global': {'const': {'AccessionNumber': ''}}}))

    def test_empty_and_anonymized_values(self):
        for value in (None, '', '  ', 'ANONYMOUS', 'anonymized', 'redacted',
                      'de-identified', [], [None, '']):
            with self.subTest(value=value):
                self.assertFalse(contains_identifier({'PatientID': value}))

    def test_nonempty_identifiers_are_blocked(self):
        for value in ('Example Person', '12345', '2000-01-01', 0, False,
                      {}, ['anonymous', '12345'], 'anonymous-12345'):
            with self.subTest(value=value):
                self.assertTrue(contains_identifier({'PatientID': value}))

    def test_nested_and_normalized_keys(self):
        self.assertTrue(contains_identifier({'outer': [{'Patient_Name': 'Example Person'}]}))
        self.assertTrue(contains_identifier({'patient birth date': '2000-01-01'}))
        self.assertTrue(contains_identifier({'ACCESSIONNUMBER': '12345'}))
        self.assertFalse(contains_identifier({'EchoTime': 0.00164}))

    def test_planner_accepts_empty_accession_and_preserves_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'scan.nii.gz').write_bytes(b'synthetic planner fixture')
            sidecar = root / 'scan.json'
            sidecar.write_text(json.dumps({'global': {'const': {'AccessionNumber': ''}}}))
            before = sidecar.read_bytes()
            row = {'source': 'scan.nii.gz', 'subject': 'pixar001', 'suffix': 'T1w'}
            plan = Planner().plan(root, [row])
            self.assertEqual(plan['status'], 'ready')
            self.assertEqual(plan['actions'][0]['target'], 'sub-pixar001/anat/sub-pixar001_T1w.nii.gz')
            self.assertEqual(sidecar.read_bytes(), before)

    def test_planner_blocks_real_identifier(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'scan.nii.gz').write_bytes(b'synthetic planner fixture')
            (root / 'scan.json').write_text(json.dumps({'PatientID': '12345'}))
            row = {'source': 'scan.nii.gz', 'subject': '01', 'suffix': 'T1w'}
            plan = Planner().plan(root, [row])
            self.assertEqual(plan['status'], 'needs_review')
            self.assertEqual(plan['actions'], [])
            self.assertIn('Potential identifying metadata', plan['issues'][0]['reason'])
            self.assertNotIn('12345', json.dumps(plan['issues']))


if __name__ == '__main__':
    unittest.main()
