"""Deterministic tool boundaries shared by the AI agents and manual baseline.

No metadata or acquisition parameters are invented. Proposals are checked locally.
"""
from pathlib import Path
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile

BIDS_VERSION = '1.10.0'


def write_json(path, value):
    Path(path).write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def source_file(root, relative):
    p = Path(relative)
    if p.is_absolute() or '..' in p.parts:
        raise ValueError('Source must be a relative path without traversal')
    current = root
    for part in p.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError('Symlink inputs are not supported')
    if not current.is_file() or not current.resolve().is_relative_to(root):
        raise ValueError('Source is missing or outside input root')
    return current


# This is a narrow identifier guard, not a de-identification algorithm.
_IDENTIFIER_KEYS = frozenset({'patientname', 'patientid', 'patientbirthdate', 'accessionnumber'})
_EMPTY_IDENTIFIER_MARKERS = frozenset({
    '', 'anonymous', 'anonymized', 'anonymised', 'deidentified',
    'de-identified', 'redacted', 'removed'
})


def _identifier_is_placeholder(value):
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip().casefold() in _EMPTY_IDENTIFIER_MARKERS
    if isinstance(value, list):
        return all(_identifier_is_placeholder(item) for item in value)
    # Unknown structures, numeric values and booleans are not assumed safe.
    return False


def contains_identifier(value):
    if isinstance(value, dict):
        for key, item in value.items():
            normalized = re.sub(r'[^a-z0-9]', '', key.casefold())
            if normalized in _IDENTIFIER_KEYS and not _identifier_is_placeholder(item):
                return True
            if contains_identifier(item):
                return True
    elif isinstance(value, list):
        return any(contains_identifier(item) for item in value)
    return False


class Inspector:
    def inspect(self, root):
        return sorted(p.relative_to(root).as_posix() for p in root.rglob('*')
                      if p.is_file() and (p.name.endswith('.nii') or p.name.endswith('.nii.gz')))


class Mapper:
    def map(self, root, row):
        if set(row) - {'source', 'subject', 'session', 'run', 'suffix'}:
            raise ValueError('Unknown mapping fields')
        for field in ('subject', 'session'):
            value = row.get(field)
            if (field == 'subject' or value is not None) and (
                not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9]+', value)
            ):
                raise ValueError(f'{field} must be an alphanumeric string')
        if row.get('suffix') not in ('T1w', 'T2w', 'FLAIR'):
            raise ValueError('Supported anatomical suffixes: T1w, T2w, FLAIR')
        if 'run' in row and (not isinstance(row['run'], str) or not re.fullmatch(r'[0-9]+', row['run'])):
            raise ValueError('run must be a string of digits')
        src = source_file(root, row['source'])
        extension = '.nii.gz' if src.name.endswith('.nii.gz') else '.nii'
        if not src.name.endswith(extension):
            raise ValueError('Expected NIfTI input')
        sidecar_path = root / (row['source'][:-len(extension)] + '.json')
        sidecar = source_file(root, sidecar_path.relative_to(root)) if (sidecar_path.exists() or sidecar_path.is_symlink()) else None
        metadata = json.loads(sidecar.read_text()) if sidecar else {}
        if not isinstance(metadata, dict):
            raise ValueError('Sidecar must be a JSON object')
        if contains_identifier(metadata):
            raise ValueError('Potential identifying metadata requires review')
        prefix = 'sub-' + row['subject']
        directory = Path(prefix)
        if row.get('session'):
            session = 'ses-' + row['session']
            directory /= session
            prefix += '_' + session
        if row.get('run'):
            prefix += '_run-' + row['run']
        target = directory / 'anat' / (prefix + '_' + row['suffix'])
        return {'source': row['source'], 'sidecar': sidecar.relative_to(root).as_posix() if sidecar else None,
                'target': str(target) + extension, 'target_sidecar': str(target) + '.json',
                'sha256': digest(src), 'sidecar_sha256': digest(sidecar) if sidecar else None,
                'evidence': 'Explicit user mapping; confidence is not probabilistically calibrated'}


class Planner:
    def plan(self, root, mapping):
        root = Path(root).resolve(strict=True)
        if not root.is_dir() or not isinstance(mapping, list):
            raise ValueError('Expected an input directory and a mapping list')
        inventory = Inspector().inspect(root)
        actions, issues, seen, destinations = [], [], set(), set()
        for index, row in enumerate(mapping):
            try:
                action = Mapper().map(root, row)
                if action['source'] in seen or action['target'] in destinations:
                    raise ValueError('Duplicate source or destination collision')
                seen.add(action['source'])
                destinations.add(action['target'])
                actions.append(action)
            except (ValueError, KeyError, TypeError, OSError) as exc:
                issues.append({'mapping_index': index, 'reason': str(exc)})
        for source in sorted(set(inventory) - seen):
            issues.append({'source': source, 'reason': 'Unmapped NIfTI: additional evidence required'})
        if not inventory:
            issues.append({'reason': 'No NIfTI inputs found'})
        return {'status': 'needs_review' if issues else 'ready', 'actions': actions,
                'issues': issues, 'inventory_count': len(inventory)}


class Validator:
    def validate(self, dataset):
        executable = shutil.which('bids-validator-deno')
        if not executable:
            local = Path(sys.executable).parent / 'bids-validator-deno'
            executable = str(local) if local.is_file() else None
        if not executable:
            return {'status': 'unavailable', 'reason': 'Install bids-validator-deno'}
        try:
            result = subprocess.run([executable, str(dataset), '--format', 'json'],
                                    capture_output=True, text=True, timeout=120, check=False)
            try:
                parsed = json.loads(result.stdout)
                issues = parsed['issues']['issues']
                if not isinstance(issues, list) or not isinstance(parsed['summary'], dict):
                    raise ValueError('Unrecognized validator output')
                errors = sum(i.get('severity') == 'error' for i in issues)
                warnings = sum(i.get('severity') == 'warning' for i in issues)
            except (ValueError, KeyError, TypeError, AttributeError):
                return {'status': 'tool_error', 'reason': 'Validator did not return recognized JSON',
                        'returncode': result.returncode, 'stdout': result.stdout, 'stderr': result.stderr}
            return {'status': 'passed' if result.returncode == 0 and errors == 0 else 'failed',
                    'returncode': result.returncode, 'error_count': errors, 'warning_count': warnings,
                    'issues': issues, 'summary': parsed['summary'],
                    'stdout': result.stdout, 'stderr': result.stderr}
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {'status': 'tool_error', 'reason': type(exc).__name__}


class Executor:
    """Allowlisted, source-preserving executor. Model text is never shell code."""
    def execute(self, root, plan, stage, name):
        stage.mkdir()
        write_json(stage / 'dataset_description.json',
                   {'Name': name, 'BIDSVersion': BIDS_VERSION, 'DatasetType': 'raw'})
        (stage / 'README').write_text(
            'Anatomical MRI organized by the BIDS orchestration workflow.\n'
            'Image bytes are preserved from the source dataset. Subject, session, and scan-type\n'
            'assignments are recorded in the orchestration report outside this dataset.\n'
            'Acquisition metadata is copied when available and is never fabricated.\n'
            'See the associated run report for source provenance and validation warnings.\n')
        for action in plan['actions']:
            for source_key, target_key, hash_key in (
                ('source', 'target', 'sha256'), ('sidecar', 'target_sidecar', 'sidecar_sha256')
            ):
                if action[source_key] is None:
                    continue
                source = source_file(root, action[source_key])
                target = stage / action[target_key]
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
                if digest(target) != action[hash_key]:
                    raise ValueError('Input changed after planning; rerun inspection')


class Coordinator:
    def run(self, root, mapping, output, name, execute=False, validator=None):
        root, output = Path(root).resolve(strict=True), Path(output).resolve()
        if output == root or output.is_relative_to(root) or root.is_relative_to(output):
            raise ValueError('Input and output must be separate, non-nested directories')
        if output.exists():
            raise ValueError('Output already exists; choose a new directory')
        plan = Planner().plan(root, mapping)
        report = {'status': plan['status'], 'plan': plan, 'trace': [
            {'role': 'inspector', 'files': plan['inventory_count']},
            {'role': 'planner', 'status': plan['status']}],
            'validation': {'status': 'not_run'}}
        if plan['status'] != 'ready' or not execute:
            return report
        if not isinstance(name, str) or not name.strip():
            raise ValueError('Dataset name is required')
        output.parent.mkdir(parents=True, exist_ok=True)
        # Build in a disposable staging area. Failed validation remains inspectable.
        with tempfile.TemporaryDirectory(prefix='.bids-stage-', dir=output.parent) as temp:
            stage = Path(temp) / 'dataset'
            Executor().execute(root, plan, stage, name)
            report['trace'].append({'role': 'executor', 'copied_scans': len(plan['actions'])})
            report['validation'] = (validator or Validator()).validate(stage)
            state = report['validation']['status']
            report['status'] = 'complete' if state == 'passed' else (
                'needs_review' if state == 'failed' else 'unvalidated')
            report['trace'].append({'role': 'validator', 'status': state})
            # mkdir reserves destination and refuses existing directories, including races.
            output.mkdir()
            try:
                shutil.copytree(stage, output / 'dataset')
                write_json(output / 'report.json', report)
            except Exception:
                shutil.rmtree(output)
                raise
        return report
