"""Local MR DICOM normalization through a fixed dcm2niix command."""
from collections import defaultdict
from pathlib import Path
import shutil
import subprocess
import tempfile
import pydicom
from .core import source_file


class DicomAdapter:
    def convert(self, root, tools, destination):
        root = Path(root).resolve(strict=True)
        executable = shutil.which('dcm2niix')
        if not executable:
            raise ValueError('DICOM detected: install dcm2niix to enable local conversion')
        groups = defaultdict(list)
        for item in tools.inventory():
            if item['kind'] != 'dicom':
                continue
            dataset = pydicom.dcmread(source_file(root, item['path']), stop_before_pixels=True)
            if str(dataset.get('Modality', '')) != 'MR':
                raise ValueError('Only MR DICOM conversion is currently supported')
            identifiers = tuple(str(dataset.get(k, '')).strip() for k in (
                'PatientID', 'StudyInstanceUID', 'SeriesInstanceUID'))
            if not all(identifiers):
                raise ValueError('DICOM lacks identifiers needed for reliable subject/session/series grouping')
            subject = (str(dataset.get('IssuerOfPatientID', '')), identifiers[0])
            groups[(subject, identifiers[1], identifiers[2])].append(item['path'])
        if sum(item['bytes'] for item in tools.inventory()) > 10 * 1024**3:
            raise ValueError('Input exceeds the 10 GiB DICOM normalization budget')
        subjects = sorted({g[0] for g in groups})
        destination.mkdir()
        for number, ((subject, study, series), files) in enumerate(sorted(groups.items()), 1):
            subject_label = f'{subjects.index(subject) + 1:03}'
            studies = sorted({g[1] for g in groups if g[0] == subject})
            session_label = f'{studies.index(study) + 1:03}'
            target = destination / 'converted' / ('sub-' + subject_label) / ('ses-' + session_label) / f'series-{number:04}'
            target.mkdir(parents=True)
            with tempfile.TemporaryDirectory(prefix='.dicom-series-', dir=destination.parent) as tmp:
                series_input = Path(tmp)
                for index, file in enumerate(files):
                    shutil.copyfile(source_file(root, file), series_input / f'{index:06}.dcm')
                result = subprocess.run([executable, '-b', 'y', '-ba', 'y', '-z', 'y',
                                         '-f', 'scan_%s', '-o', str(target), str(series_input)],
                                        capture_output=True, text=True, timeout=300, check=False)
            if result.returncode != 0 or not list(target.glob('*.nii*')):
                raise ValueError(f'dcm2niix failed for series group {number}; no BIDS output promoted')
        for item in tools.inventory():
            if item['kind'] == 'dicom':
                continue
            target = destination / 'existing' / item['path']
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source_file(root, item['path']), target)
        return {'series_groups': len(groups), 'subjects': len(subjects),
                'tool': 'dcm2niix', 'subject_labels': 'Local enumerated pseudonyms; original identifiers not sent to model'}
