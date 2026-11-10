"""Versioned, disk-based handoff for separate Pennsieve processors."""
import json
import os
import shutil
import sys
from pathlib import Path
from .core import Planner, Validator, digest, source_file, write_json
from .inspection import InspectionTools
from .model import make_model
from .prompts import MAPPING_SCHEMA
from jsonschema import validate

PREVIOUS = {'mapper': {'inspector'}, 'planner': {'mapper', 'recovery'},
            'executor': {'planner'}, 'validator': {'executor'},
            'manager': {'validator'}, 'recovery': {'validator'}}


def manifest(root):
    tools = InspectionTools(root)
    return {f['path']: digest(source_file(root, f['path'])) for f in tools.inventory()}


def rebuild_tools(root, state):
    tools = InspectionTools(root)
    for name in state['examined']:
        tools.inspect(name)
    if tools.facts != state['facts'] or tools.errors:
        raise ValueError('Inspection evidence changed or failed')
    return tools


def checked_plan(root, tools, proposal):
    validate(proposal, MAPPING_SCHEMA)
    if proposal['unresolved']:
        raise ValueError('Unresolved mappings: additional evidence required')
    for row in proposal['mappings']:
        refs = row['evidence_ids']
        if (not refs or not row['reason'].strip() or any(r not in tools.facts for r in refs)
                or not any(tools.facts[r]['file'] == row['source'] for r in refs)):
            raise ValueError('Missing source-specific mapping evidence')
    rows = [{k: v for k, v in row.items() if k in ('source','subject','session','run','suffix') and v is not None}
            for row in proposal['mappings']]
    plan = Planner().plan(root, rows)
    if plan['status'] != 'ready':
        raise ValueError('Plan is not ready: ' + json.dumps(plan['issues']))
    return plan


def check_candidate(candidate, plan):
    current = manifest(candidate)
    expected = {'dataset_description.json', 'README'}
    for action in plan['actions']:
        for src, dst, sha in [('source','target','sha256'), ('sidecar','target_sidecar','sidecar_sha256')]:
            if action[src] is not None:
                expected.add(action[dst])
                if current.get(action[dst]) != action[sha]:
                    raise ValueError('Candidate bytes do not match source plan')
    if set(current) != expected:
        raise ValueError('Unexpected candidate file set')


def run(stage, agent):
    raw_input = Path(os.environ['INPUT_DIR']).expanduser()
    raw_output = Path(os.environ['OUTPUT_DIR']).expanduser()
    if raw_input.is_symlink() or raw_output.is_symlink():
        raise ValueError('Input/output root symlinks are unsupported')
    incoming, output = raw_input.resolve(strict=True), raw_output.resolve()
    if incoming == output or incoming in output.parents or output in incoming.parents:
        raise ValueError('Input and output must be disjoint directories')
    if output.exists() and any(output.iterdir()):
        raise ValueError('Output directory must be empty')
    output.mkdir(parents=True, exist_ok=True)
    output = output / 'bundle'
    output.mkdir()
    model = None
    state = {'schema_version': 1, 'history': [], 'model_calls': [], 'trace': [], 'status': 'running'}
    def emit(role, event):
        state['trace'].append({'role': role, 'event': event})
    try:
        manifest(incoming)  # Reject links before any recursive copy.
        # Older workflow nodes pass the whole prior OUTPUT_DIR, newer port links
        # pass just its named bundle. Accept exactly these two documented layouts.
        if stage != 'inspector' and not (incoming / 'bids-state.json').exists():
            if (incoming / 'bundle' / 'bids-state.json').is_file():
                incoming = incoming / 'bundle'
        if stage == 'inspector':
            source = output / 'source'
            shutil.copytree(incoming, source)
            tools = InspectionTools(source)
            inventory = tools.inventory()
            if not any(f['kind'] == 'nifti' for f in inventory):
                raise ValueError('No supported NIfTI scans found')
            if any(f['kind'] in ('dicom', 'unsupported_imaging') for f in inventory):
                raise ValueError('This initial workflow accepts 3D anatomical NIfTI only; unsupported imaging detected')
            state['source_manifest'] = manifest(source)
            model = make_model(stage)
            state['inspection_summary'] = agent.InspectionAgent().run(model, tools, emit)
            if tools.errors:
                raise ValueError('Inspection tools reported errors')
            state.update(facts=tools.facts, examined=sorted(tools.examined), inventory=inventory)
        else:
            state_file = incoming / 'bids-state.json'
            if state_file.stat().st_size > 10_000_000:
                raise ValueError('State exceeds size limit')
            state = json.loads(state_file.read_text())
            if state['schema_version'] != 1 or state['stage'] not in PREVIOUS[stage]:
                raise ValueError('Incompatible handoff or stage ordering')
            allowed = {'handoff', 'needs_recovery'} if stage == 'recovery' else {'handoff'}
            if state['status'] not in allowed:
                raise ValueError('Prior stage did not authorize a handoff')
            state['status'] = 'running'
            source = output / 'source'
            if manifest(incoming / 'source') != state['source_manifest']:
                raise ValueError('Source manifest mismatch')
            shutil.copytree(incoming / 'source', source)
            tools = rebuild_tools(source, state)
            if stage in ('mapper', 'recovery'):
                if stage == 'recovery' and state.get('validation', {}).get('status') != 'failed':
                    raise ValueError('Recovery requires a completed validator failure')
                model = make_model(stage)
                cls = agent.MappingAgent if stage == 'mapper' else agent.RecoveryAgent
                state['proposal'] = cls().propose(model, {'inventory': tools.inventory(), 'facts': tools.facts,
                    'previous_proposal': state.get('proposal'), 'validator_feedback': state.get('validation')})
                state.pop('plan', None)
                state.pop('candidate_manifest', None)
            elif stage == 'planner':
                state['plan'] = agent.PlanningAgent().build(source, tools, state['proposal'])
                if state['plan'] != checked_plan(source, tools, state['proposal']):
                    raise ValueError('Planner failed independent consistency check')
            else:
                plan = checked_plan(source, tools, state['proposal'])
                if plan != state['plan']:
                    raise ValueError('Serialized plan does not match independently reconstructed plan')
                candidate = output / 'candidate'
                if stage == 'executor':
                    agent.ExecutionAgent().run(source, plan, candidate, os.environ.get('BIDS_DATASET_NAME', 'Pennsieve anatomical MRI'))
                    check_candidate(candidate, plan)
                    state['candidate_manifest'] = manifest(candidate)
                else:
                    if manifest(incoming / 'candidate') != state['candidate_manifest']:
                        raise ValueError('Candidate changed between stages')
                    shutil.copytree(incoming / 'candidate', candidate)
                    check_candidate(candidate, plan)
                    if stage == 'validator':
                        state['validation'] = agent.ValidationAgent().run(candidate)
                        result = state['validation']
                        if result['status'] != 'passed':
                            if result['status'] == 'failed' and os.environ.get('BIDS_CONTINUE_ON_INVALID') == '1':
                                state['status'] = 'needs_recovery'
                            else:
                                raise ValueError('BIDS validation did not pass: ' + result['status'])
                    else:
                        # Rerun official validator: a stored success flag is not sufficient.
                        state['validation'] = Validator().validate(candidate)
                        model = make_model(stage)
                        manager = agent.ManagerAgent(model, emit)
                        manager.inspection(tools)
                        assessment = manager.planning(plan, tools, state['source_manifest'], 1)
                        role = 'recovery_agent' if 'recovery' in state['history'] else 'mapping_agent'
                        manager.mapping(tools, state['proposal'], assessment, role, 1, [])
                        manager.execution(candidate, plan, source, state['source_manifest'], 1)
                        manager.validation(state['validation'], 1)
                        final = manager.finish({'status': 'complete'}, source, state['source_manifest'])
                        state['supervision'] = manager.export()
                        (output / 'confidence-report.md').write_text(agent.confidence_markdown(state['supervision']))
                        if not final['allowed']:
                            raise ValueError('Manager blocked final release; inspect confidence report')
        if manifest(source) != state['source_manifest']:
            raise ValueError('Source changed during stage')
        if state['status'] != 'needs_recovery':
            state['status'] = 'handoff'
        finalize = stage == 'manager' or (stage == 'validator' and os.environ.get('BIDS_FINALIZE_OUTPUT', '1') == '1')
        if finalize and state['status'] != 'needs_recovery':
            (output / 'candidate').rename(output / 'dataset')
            shutil.rmtree(source)  # Only our copied intermediate source, never INPUT_DIR.
            state['status'] = 'complete'
        state['stage'] = stage
        state['history'].append(stage)
        if model:
            state['model_calls'].extend(model.calls)
        state['model_decisions_simulated'] = any(c.get('simulated') for c in state['model_calls'])
        write_json(output / 'bids-state.json', state)
        print(json.dumps({'stage': stage, 'status': state['status'], 'simulated': state['model_decisions_simulated']}))
        return 0
    except Exception as exc:
        if model:
            state['model_calls'].extend(model.calls)
        state.update(stage=stage, status='blocked', error=str(exc))
        write_json(output / 'bids-state.json', state)
        print(json.dumps({'stage': stage, 'status': 'blocked', 'error': str(exc)}), file=sys.stderr)
        return 1


def main(stage, agent):
    try:
        return run(stage, agent)
    except (KeyError, ValueError, OSError) as exc:
        print('Configuration/input error: ' + str(exc), file=sys.stderr)
        return 1
