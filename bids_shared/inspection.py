"""Local, read-only tools. Only selected metadata is exposed to the model."""
from pathlib import Path
import json
import math
import os
import nibabel as nib
import pydicom
from .core import source_file, digest

METADATA_KEYS = {'SeriesDescription', 'ProtocolName', 'Modality', 'ImageType',
                 'RepetitionTime', 'EchoTime', 'InversionTime', 'FlipAngle',
                 'MagneticFieldStrength', 'Manufacturer', 'TaskName'}
SUPPORTED = ('T1w', 'T2w', 'FLAIR')


class InspectionTools:
    def __init__(self, root, max_files=2000):
        self.root = Path(root).resolve(strict=True)
        self.files = {}
        self.facts = {}
        self.errors = []
        self.examined = set()
        for directory, folders, files in os.walk(self.root, followlinks=False):
            for name in folders + files:
                if (Path(directory) / name).is_symlink():
                    raise ValueError('Symlink inputs are unsupported')
            for name in sorted(files):
                path = Path(directory) / name
                relative = path.relative_to(self.root).as_posix()
                if len(self.files) >= max_files:
                    raise ValueError('Input exceeds the configured file limit')
                self.files[relative] = {'path': relative, 'bytes': path.stat().st_size,
                                        'kind': self.classify(path)}
        self.files = dict(sorted(self.files.items()))

    @staticmethod
    def classify(path):
        if path.name.endswith(('.nii', '.nii.gz')):
            return 'nifti'
        if path.suffix.lower() in ('.dcm', '.ima'):
            return 'dicom'
        if path.suffix.lower() in ('.edf', '.bdf', '.vhdr', '.eeg', '.fif', '.set', '.mgh', '.mgz'):
            return 'unsupported_imaging'
        if path.suffix.lower() == '.json':
            return 'json'
        with path.open('rb') as stream:
            stream.seek(128)
            if stream.read(4) == b'DICM':
                return 'dicom'
        return 'other'

    def inventory(self):
        return list(self.files.values())

    def fact(self, file_id, field, value):
        identity = file_id + '::' + field
        self.facts[identity] = {'file': file_id, 'field': field, 'value': value}

    def inspect(self, file_id):
        if file_id not in self.files:
            raise ValueError('Agent requested a file outside the inventory')
        file = self.files[file_id]
        path = source_file(self.root, file_id)
        self.fact(file_id, 'path', file_id)
        try:
            if file['kind'] == 'nifti':
                image = nib.load(path)
                shape = list(image.shape)
                zooms = [float(v) for v in image.header.get_zooms()]
                if len(shape) != 3 or any(v <= 0 for v in shape) or any(not math.isfinite(v) or v <= 0 for v in zooms):
                    raise ValueError('Current anatomical executor requires a 3D image with positive voxel sizes')
                self.fact(file_id, 'shape', shape)
                self.fact(file_id, 'voxel_sizes', zooms)
                self.fact(file_id, 'sha256', digest(path))
                name = file_id[:-7] if file_id.endswith('.nii.gz') else file_id[:-4]
                sidecar = name + '.json'
                if sidecar in self.files:
                    metadata = self.read_metadata(sidecar)
                    for key, value in metadata.items():
                        self.fact(file_id, 'metadata.' + key, value)
                self.fact(file_id, 'paired_sidecar', sidecar if sidecar in self.files else None)
            elif file['kind'] == 'json':
                for key, value in self.read_metadata(file_id).items():
                    self.fact(file_id, 'metadata.' + key, value)
            elif file['kind'] == 'dicom':
                data = pydicom.dcmread(path, stop_before_pixels=True)
                self.fact(file_id, 'Modality', str(data.get('Modality', '')))
            self.examined.add(file_id)
        except Exception as exc:
            self.examined.add(file_id)
            self.errors.append({'file': file_id, 'reason': str(exc)[:300]})
        return {key: value for key, value in self.facts.items() if value['file'] == file_id}

    def read_metadata(self, file_id):
        path = source_file(self.root, file_id)
        if path.stat().st_size > 1_000_000:
            raise ValueError('Metadata exceeds size limit')
        data = json.loads(path.read_text())
        if not isinstance(data, dict):
            raise ValueError('Metadata must be a JSON object')
        selected = {key: value for key, value in data.items() if key in METADATA_KEYS}
        if len(json.dumps(selected, allow_nan=False)) > 16_000:
            raise ValueError('Selected metadata exceeds context limit')
        return selected
