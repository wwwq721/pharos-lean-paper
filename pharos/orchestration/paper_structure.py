"""Blueprint-backed document snapshots and structural validation.

Parsing and proof projection belong solely to pharos.blueprint. This module
never approximates a TeX tree with regular expressions.
"""
from __future__ import annotations
import hashlib
from pathlib import Path
from pharos.tasks import digest
ASSETS = Path(__file__).resolve().parents[2] / 'agents/resources/default-style'


def raw_hash(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def source_set(root: Path, source: Path, outline=None) -> dict:
    if outline is not None:
        raise ValueError('outline is retired; provide the Blueprint source entry')
    from pharos.blueprint import parse_document
    root = Path(root).resolve()
    document = parse_document(root, source)
    external_targets,external_files = _external_snapshots(root,document)
    files = []
    merged={item['path']:item for item in document['files']}
    for item in external_files:
        if item['path'] in merged and merged[item['path']].get('sha256') != item['sha256']:
            raise ValueError('Cross-document source versions conflict: '+item['path'])
        merged[item['path']]=item
    for item in merged.values():
        path = (root / item['path']).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError('Blueprint input outside root or missing: ' + str(path))
        raw = path.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        declared = item.get('raw_sha256', item.get('sha256'))
        if declared != sha:
            raise ValueError('Blueprint input changed while parsing: ' + item['path'])
        try:
            text_sha = digest(raw.decode('utf-8').replace('\r\n', '\n').replace('\r', '\n'))
        except UnicodeDecodeError:
            text_sha = None
        files.append({'path': path.relative_to(root).as_posix(),
                      'raw_sha256': sha, 'text_sha256': text_sha})
    files.sort(key=lambda row: row['path'])
    identity = {'files': files, 'document_id': document['document_id'],
                'document_revision': document['document_revision'],
                'external_targets':external_targets}
    return {**identity, 'source_fingerprint': digest(identity),
            'blueprint': document, 'external_targets':external_targets, 'problems': document.get('problems', []),
            'used_sources': [row['path'] for row in files]}



def _external_snapshots(root,document):
    """Freeze exact external versions; external cards never become local nodes."""
    from pharos.blueprint import parse_document
    targets={};files={};documents={}
    for edge in document['build_projection'].get('external_dependencies',[]):
        target=edge['target'];ident=target['node_id']
        if ident in targets: continue
        if target.get('status')=='historical_snapshot':
            # Ordinary sources and live external references use Blueprint alone.
            # Resolving an archived target requires the knowledge-side snapshot.
            from pharos.knowledge.blueprint import read_node
            node=read_node(root,document=target['document'],node_id=ident)
            location=node['source'];path=(root/location['snapshot_path']).resolve()
            if not path.is_relative_to(root): raise ValueError('Historical external source escapes root')
            frozen=node.get('document_snapshot')
            if not isinstance(frozen,dict) or not all(k in frozen for k in ['files','manifest','parser']):
                raise ValueError('Historical external document lacks its full frozen source context')
            old_files=[]
            for item in frozen['files']:
                original=(root/item['snapshot_path']).resolve()
                if not original.is_relative_to(root): raise ValueError('Historical source snapshot escapes root')
                raw=original.read_bytes()
                if hashlib.sha256(raw).hexdigest()!=item['sha256']:
                    raise ValueError('Historical external document source changed')
                name=original.relative_to(root).as_posix()
                row={'path':name,'sha256':item['sha256']};files[name]=row;old_files.append(row)
            data=path.read_bytes();source=data[location['start']:location['end']]
            if hashlib.sha256(source).hexdigest()!=location['content_sha256']:
                raise ValueError('Historical external source range changed')
            snapshot={'target':target,'node':node,'files':old_files,
                      'manifest':frozen['manifest'],'parser':frozen['parser'],
                      'source_tex':source.decode('utf-8'),'source_file':path.relative_to(root).as_posix()}
        else:
            name=target['document']
            if name not in documents: documents[name]=parse_document(root,name)
            other=documents[name]
            if (other['document_id']!=target['document_id'] or
                    other['document_revision']!=target['document_revision'] or other.get('problems')):
                raise ValueError('External Blueprint document version changed: '+name)
            matches=[n for n in other['nodes'] if n['node_id']==ident]
            if len(matches)!=1: raise ValueError('Exact external node is unavailable')
            node=matches[0];location=node['source'];path=(root/location['path']).resolve()
            if not path.is_relative_to(root): raise ValueError('External source escapes root')
            data=path.read_bytes();source=data[location['start']:location['end']]
            if hashlib.sha256(source).hexdigest()!=location['content_sha256']:
                raise ValueError('External node source range changed')
            for item in other['files']:
                if item['path'] in files and files[item['path']]['sha256']!=item['sha256']:
                    raise ValueError('Conflicting external source snapshots')
                files[item['path']]=item
            snapshot={'target':target,'node':node,'files':other['files'],
                      'manifest':other['manifest'],'source_tex':source.decode('utf-8'),
                      'source_file':location['path']}
        targets[ident]=snapshot
    return [targets[key] for key in sorted(targets)],[files[key] for key in sorted(files)]


def check_structure(snapshot: dict, outline_text=None) -> dict:
    if outline_text is not None:
        raise ValueError('outline validation is retired; use Blueprint nodes')
    doc = snapshot['blueprint']
    issues = list(doc.get('problems', []))
    if doc['build_projection'].get('unresolved_external'):
        issues.append('Unresolved cross-document dependencies cannot be published')
    nodes = doc.get('nodes', [])
    if isinstance(nodes, dict):
        nodes = list(nodes.values())
    ids = [n['node_id'] for n in nodes]
    if len(ids) != len(set(ids)):
        issues.append('Duplicate Blueprint node identity')
    # Unknown Lean candidates remain unresolved. They do not block writing.
    return {'schema_version': 2, 'status': 'fail' if issues else 'pass',
            'issues': issues, 'document_id': doc['document_id'],
            'document_revision': doc['document_revision'],
            'nodes': nodes, 'unresolved': doc.get('unresolved', []),
            'scope': 'real Blueprint parse, references, phase dependencies and explicit proof targets; not mathematical or Lean verification'}
