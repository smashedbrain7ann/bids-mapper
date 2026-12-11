"""Versioned review manifest contract. Schema validity is not BIDS certification."""
import hashlib
import json
import re
from pathlib import Path, PurePosixPath
from jsonschema import Draft202012Validator
from .manifest_replay import replay, input_view
from .core import digest, source_file

PATH = {'type':'string','minLength':1,'maxLength':4096}
def obj(properties, required):
    return {'type':'object','properties':properties,'required':required,'additionalProperties':False}
def operation(name, extra, required):
    return obj({'op':{'const':name},'path':PATH,**extra},['op','path',*required])
SCHEMA = obj({
    'version':{'const':1}, 'at':{'type':'string'}, 'notes':{'type':'string','maxLength':20000},
    'view':obj({'id':{'type':'string','minLength':1},'version':{'type':'integer','minimum':1}},['id','version']),
    'operations':{'type':'array','maxItems':10000,'items':{'oneOf':[
        operation('create_folder',{},[]),
        operation('rename',{'kind':{'enum':['file','folder']},'name':PATH},['name']),
        operation('move',{'kind':{'enum':['file','folder']},'to':{'type':'string','maxLength':4096}},['to'])]}},
    'files':{'type':'array','minItems':1,'maxItems':10000,'items':obj({
        'from':PATH,'to':PATH,'size':{'type':'integer','minimum':0}},['from','to','size'])},
}, ['version','operations','files'])
SCHEMA['$schema']='https://json-schema.org/draft/2020-12/schema'
CONTEXT_SCHEMA=obj({
 'version':{'const':2},'stage':{'enum':['reviewed']},
 'files':{'type':'array','minItems':1,'items':obj({'path':PATH,'size':{'type':'integer','minimum':0},'sha256':{'type':'string','pattern':'^[0-9a-f]{64}$'}},['path','size','sha256'])},
 'proposal':SCHEMA,'approved_sha256':{'type':'string','pattern':'^[0-9a-f]{64}$'},
 'model_decisions_simulated':{'type':'boolean'},'history':{'type':'array','items':{'type':'string'}},
 'source_view':{'anyOf':[{'type':'null'},SCHEMA['properties']['view']]},
},['version','stage','files','proposal','approved_sha256','model_decisions_simulated','history','source_view'])

def checksum(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()

def safe_path(value, empty=False):
    if empty and value=='':return
    if not isinstance(value,str) or not value or len(value)>4096 or '\\' in value or any(ord(c)<32 for c in value):
        raise ValueError('Invalid relative path')
    if value.startswith('/') or any(p in ('','.', '..') for p in value.split('/')) or value.split('/')[0]=='.pennsieve':
        raise ValueError('Unsafe or reserved path: '+value)

def check_paths(manifest):
    for row in manifest['files']:
        safe_path(row['from']);safe_path(row['to'])
    for op in manifest['operations']:
        safe_path(op['path'])
        if 'to' in op:safe_path(op['to'],empty=True)
        if 'name' in op:
            safe_path(op['name'])
            if '/' in op['name']:raise ValueError('Rename needs a plain name')

def verify_manifest(manifest, files):
    Draft202012Validator(SCHEMA).validate(manifest);check_paths(manifest)
    expected={f['path']:f['size'] for f in files}
    if len(expected)!=len(files):raise ValueError('Duplicate original files')
    rows=manifest['files']
    if len({f['from'] for f in rows})!=len(rows) or {f['from']:f['size'] for f in rows}!=expected:
        raise ValueError('Manifest must cover every original file exactly once with its original size')
    layout, _, error=replay(files,manifest['operations'])
    if error:raise ValueError(error)
    if layout!={f['from']:f['to'] for f in rows}:raise ValueError('Operations disagree with final file mapping')
    destinations=list(layout.values())
    if len(set(x.casefold() for x in destinations))!=len(destinations):raise ValueError('Destination collision')
    return layout

def check_anatomical(layout):
    pattern=r'sub-([A-Za-z0-9]+)/(?:ses-([A-Za-z0-9]+)/)?anat/(sub-[A-Za-z0-9]+(?:_ses-[A-Za-z0-9]+)?(?:_run-[0-9]+)?_(?:T1w|T2w|FLAIR))'
    for src,dst in layout.items():
        ext=next((x for x in ('.nii.gz','.nii') if src.endswith(x)),None)
        if not ext:continue
        if not dst.endswith(ext):raise ValueError('Image extension changed')
        m=re.fullmatch(pattern+re.escape(ext),dst)
        if not m:raise ValueError('Unsupported anatomical image destination: '+dst)
        prefix='sub-'+m[1]+('_ses-'+m[2] if m[2] else '')
        if not m[3].startswith(prefix+'_') or (not m[2] and '_ses-' in m[3]):raise ValueError('Subject/session path mismatch')
        sidecar=src[:-len(ext)]+'.json'
        if sidecar in layout and layout[sidecar]!=dst[:-len(ext)]+'.json':raise ValueError('Image and sidecar destinations disagree')

def build_proposal(source,state):
    files=[]
    for path,sha in state['source_manifest'].items():
        if path.startswith('.pennsieve/'):continue
        safe_path(path);p=source_file(source,path)
        if digest(p)!=sha:raise ValueError('Source changed')
        files.append({'path':path,'size':p.stat().st_size})
    targets={f['path']:f['path'] for f in files}
    for action in state['plan']['actions']:
        targets[action['source']]=action['target']
        if action['sidecar']:targets[action['sidecar']]=action['target_sidecar']
    folders=set()
    for f in files:
        folders.update(str(p) for p in PurePosixPath(f['path']).parents if str(p)!='.')
    ops=[]
    for src,dst in targets.items():
        if src==dst:continue
        directory=str(PurePosixPath(dst).parent);directory='' if directory=='.' else directory
        parents=list(reversed(PurePosixPath(directory).parents))+[PurePosixPath(directory)] if directory else []
        for p in parents:
            name=str(p)
            if name!='.' and name not in folders:ops.append({'op':'create_folder','path':name});folders.add(name)
        current=src
        srcdir=str(PurePosixPath(src).parent);srcdir='' if srcdir=='.' else srcdir
        if srcdir!=directory:
            ops.append({'op':'move','kind':'file','path':src,'to':directory})
            current=(directory+'/' if directory else '')+PurePosixPath(src).name
        if current!=dst:ops.append({'op':'rename','kind':'file','path':current,'name':PurePosixPath(dst).name})
    proposal={'version':1,'operations':ops,'files':[{'from':f['path'],'to':targets[f['path']],'size':f['size']} for f in files]}
    view=input_view(source)
    if view:proposal['view']=view
    check_anatomical(verify_manifest(proposal,files))
    return proposal

def validate_review(manifest,context):
    Draft202012Validator(CONTEXT_SCHEMA).validate(context)
    if checksum(manifest)!=context['approved_sha256']:raise ValueError('Reviewed manifest changed after approval')
    if manifest.get('view')!=context['source_view']:raise ValueError('Dataset view changed')
    layout=verify_manifest(manifest,context['files']);check_anatomical(layout)
    verify_manifest(context['proposal'],context['files'])
    return {'status':'passed','kind':'manifest_schema_and_operation_checks','manifest_sha256':checksum(manifest),
        'context_sha256':checksum(context),'file_count':len(layout),'operation_count':len(manifest['operations']),
        'human_changed_proposal':layout!={f['from']:f['to'] for f in context['proposal']['files']},
        'bids_compliance':'not_assessed','model_decisions_simulated':context['model_decisions_simulated']}

def load_one(root,name):
    root=Path(root).resolve(strict=True)
    for p in root.rglob('*'):
        if p.is_symlink():raise ValueError('Symlink input rejected')
    paths=list(root.rglob(name))
    if len(paths)!=1 or paths[0].stat().st_size>10000000:raise ValueError('Expected one bounded '+name)
    return json.loads(paths[0].read_text())

def output_root(incoming,out):
    a,b=Path(incoming).resolve(strict=True),Path(out).resolve()
    if a==b or a in b.parents or b in a.parents:raise ValueError('Input/output overlap')
    if Path(out).is_symlink() or (b.exists() and any(b.iterdir())):raise ValueError('Output must be empty and not a link')
    b.mkdir(parents=True,exist_ok=True);return b
