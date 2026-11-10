"""Pennsieve-managed LLM adapter. No personal API key is required or read."""
import json
import os
from jsonschema import validate


class ModelError(RuntimeError):
    pass


class ScriptedModel:
    kind = 'scripted_test_double'
    model = 'NOT_A_REAL_MODEL'

    def __init__(self, decisions):
        self.decisions = iter(decisions)
        self.calls = []

    def decide(self, role, instructions, context, schema):
        try:
            value = next(self.decisions)
        except StopIteration:
            raise ModelError('Scripted test decisions exhausted') from None
        validate(value, schema)
        self.calls.append({'role': role, 'simulated': True})
        return value


class PennsieveModel:
    kind = 'pennsieve_governor'
    model = 'managed-role:reasoning'

    def __init__(self, stage, client=None, call_json=None):
        if os.environ.get('PENNSIEVE_LLM_MOCK') == '1':
            raise ModelError('SDK mock mode is not accepted as a live model run; use explicit scripted test mode')
        if client is None:
            if not os.environ.get('LLM_GOVERNOR_FUNCTION_NAME'):
                raise ModelError('Select an AI-enabled Pennsieve compute node: LLM_GOVERNOR_FUNCTION_NAME is missing')
            from pennsieve_ai_utils.llm import LLMClient
            from pennsieve_ai_utils.agents import call_json as sdk_call_json
            client = LLMClient(stage=stage, roles=('reasoning',))
            call_json = sdk_call_json
        self.client, self.call_json = client, call_json
        self.assignments = None
        self.calls = []
        self.run_id = os.environ.get('EXECUTION_RUN_ID') or os.environ.get('WORKFLOW_INSTANCE_ID', 'local-dev')

    def decide(self, role, instructions, context, schema):
        payload = json.dumps(context, allow_nan=False)
        if len(payload.encode()) > 500_000:
            raise ModelError('Model context exceeds limit')
        try:
            if self.assignments is None:
                self.assignments = self.client.preflight()
            # The published helper parses JSON. Local validation enforces our full schema.
            decision = self.call_json(self.client, agent=role,
                system=instructions + '\nReturn exactly one JSON object matching this schema:\n' + json.dumps(schema),
                user=payload, run_id=self.run_id, model='reasoning', max_tokens=6000)
            validate(decision, schema)
        except Exception as exc:
            self.calls.append({'role': role, 'simulated': False, 'status': 'failed',
                               'error_type': type(exc).__name__})
            raise ModelError('Managed model call failed: ' + type(exc).__name__) from None
        self.calls.append({'role': role, 'simulated': False, 'status': 'completed',
                           'assignments': self.assignments})
        return decision


def make_model(stage):
    fixture = os.environ.get('BIDS_TEST_DECISIONS_FILE')
    if fixture:
        if os.environ.get('BIDS_ENABLE_TEST_MODE') != '1':
            raise ModelError('Scripted model requires explicit BIDS_ENABLE_TEST_MODE=1')
        with open(fixture) as stream:
            return ScriptedModel(json.load(stream))
    return PennsieveModel(stage)
