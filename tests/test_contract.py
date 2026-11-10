import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from bids_shared.model import PennsieveModel, ModelError, make_model
from bids_shared.runtime import main
import agent

class ContractTests(unittest.TestCase):
    def test_managed_adapter_validates_and_records_provenance(self):
        class Client:
            def preflight(self): return {'reasoning': 'test-model'}
        calls=[]
        def call(client, **kwargs):
            calls.append(kwargs)
            return {'ok': True}
        model=PennsieveModel('unit-test', client=Client(), call_json=call)
        schema={'type':'object','properties':{'ok':{'type':'boolean'}},'required':['ok'],'additionalProperties':False}
        self.assertEqual(model.decide('role','rules',{},schema), {'ok': True})
        self.assertEqual(calls[0]['model'], 'reasoning')
        self.assertFalse(model.calls[0]['simulated'])
        with self.assertRaises(ModelError):
            model.decide('role','rules',{}, {'type':'array'})

    def test_test_mode_requires_explicit_opt_in(self):
        with patch.dict(os.environ, {'BIDS_TEST_DECISIONS_FILE':'missing.json'}, clear=True):
            with self.assertRaises(ModelError): make_model('test')

    def test_overlapping_directories_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {'INPUT_DIR':tmp,'OUTPUT_DIR':str(Path(tmp)/'output')}, clear=True):
                self.assertEqual(main('inspector', agent), 1)

if __name__ == '__main__': unittest.main()
