"""Standalone mapper agent for a Pennsieve app."""
from bids_shared.prompts import COMMON, INSPECT_SCHEMA, MAPPING_SCHEMA
from bids_shared.core import Planner, Executor, Validator

class MappingAgent:
    role = 'mapping_agent'

    def propose(self, model, context):
        return model.decide(self.role, COMMON + '''
Return a complete mapping for every supported NIfTI scan, based on inspected paths,
acquisition metadata, and headers. Each mapping requires source-specific evidence_ids and a
concise reason. Subject/session labels can be preserved from explicit labels in source paths.
For nonstandard naming, infer only if the available facts justify the interpretation. Do not
classify a generic 3D volume as T1w from shape alone. Do not assume subject identity from a
single file's presence. Use null for absent session/run. Use alphanumeric subject/session
labels and a digits-only run. Never put filesystem paths into subject/session fields.
Use unresolved for scans lacking sufficient evidence; first consider all available facts.
If this is a recovery attempt, revise the complete mapping in response to the supplied
planning/validator feedback. Changes must still be supported by source evidence. Never
discard a scan, ignore validator errors, or invent sidecar values to get a passing result.
''', context, MAPPING_SCHEMA)
