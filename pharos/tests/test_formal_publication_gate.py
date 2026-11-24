"""Publication gating for formal readers, with small software receipts."""
import hashlib
import json
from pathlib import Path
import pytest
from pharos.integrations import formal, lean_evidence


def write_json(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_bytes(json.dumps(value,ensure_ascii=False,separators=(',',':')).encode('utf-8'))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sample(root, *, protocol=True):
    root=Path(root).resolve(); source=root/'lean/F.lean';source.parent.mkdir(parents=True,exist_ok=True)
    source.write_text('theorem A : True := True.intro',encoding='utf-8')
    receipt_path=root/'formal/receipts/f.json';sha=hashlib.sha256(source.read_bytes()).hexdigest()
    receipt={'status':'verified','schema_version':2,'source':str(source),'source_sha256':sha,
             'result':str(receipt_path),'theorem':'A','checked_at':'original',
             'dependencies':{'root':'A','complete':True,'nodes':[{'name':'A','module':'F','has_proof':True}], 'edges':[]}}
    if protocol: receipt['publication_protocol']={'version':1,'nonce':'a'*32}
    digest=write_json(receipt_path,receipt);gid=formal._graph_id(digest)
    locator={'schema_version':3,'origin':'lean_proof_term_export','graph_id':gid,'source':'lean/F.lean',
             'source_sha256':sha,'receipt_file':'formal/receipts/f.json','receipt_sha256':digest,
             'theorem':'A','checked_at':'fake-index-date'}
    return locator,receipt,receipt_path


def witness(path,receipt,digest,confirmed=True):
    nonce=receipt['publication_protocol']['nonce']
    rows=[{'nonce':nonce,'receipt_sha256':digest,'readable_seconds':1.0,'budget_seconds':3.0,'boot':'fixture-boot','monotonic_deadline':1e20}]
    if confirmed: rows.append({'nonce':nonce,'usable_seconds':2.0})
    target=lean_evidence.publication_witness_path(path,receipt['publication_protocol'])
    target.write_text(''.join(json.dumps(row)+'\n' for row in rows),encoding='utf-8')
    return target


def test_public_readers_require_permanent_publication_witness(tmp_path, monkeypatch):
    monkeypatch.setattr(lean_evidence, 'boot_identifier', lambda:'fixture-boot')
    loc,receipt,path=sample(tmp_path);gid=loc['graph_id']
    assert list(formal.snapshot_records(tmp_path,wanted=gid))==[]
    with pytest.raises(ValueError): formal.read_snapshot(tmp_path,gid,locator_hint=loc)
    witness(path,receipt,loc['receipt_sha256'],confirmed=False)
    assert list(formal.snapshot_records(tmp_path,wanted=gid))==[]
    with pytest.raises(ValueError): formal.read_snapshot(tmp_path,gid,locator_hint=loc)
    witness(path,receipt,loc['receipt_sha256'])
    assert next(formal.snapshot_records(tmp_path,wanted=gid))['graph_id']==gid
    read=formal.read_snapshot(tmp_path,gid,locator_hint=loc)
    assert read[2]==receipt and read[0]['checked_at']=='original'
    index=tmp_path/'fact_graph/lean_dependencies'/f'{gid}.json';write_json(index,loc)
    assert formal.read_snapshot(tmp_path,gid)[2]==receipt
    lean_evidence.publication_witness_path(path,receipt['publication_protocol']).unlink()
    assert list(formal.snapshot_records(tmp_path,wanted=gid))==[]
    with pytest.raises(ValueError): formal.read_snapshot(tmp_path,gid)
    with pytest.raises(ValueError): formal.read_snapshot(tmp_path,gid,locator_hint=loc)


def test_legacy_original_has_no_new_witness_requirement(tmp_path):
    loc,receipt,path=sample(tmp_path,protocol=False)
    assert formal.read_snapshot(tmp_path,loc['graph_id'])[2]==receipt


def test_archived_receipt_uses_actual_location_for_witness(tmp_path, monkeypatch):
    origin=tmp_path/'origin'; loc,receipt,path=sample(origin)
    original_raw=json.dumps(loc,separators=(',',':')).encode('utf-8')
    archive=tmp_path/'isolated';archived_receipt=archive/'formal/receipts/f.json';archived_receipt.parent.mkdir(parents=True)
    archived_receipt.write_bytes(path.read_bytes())
    archived_source=archive/'lean/F.lean';archived_source.parent.mkdir(parents=True);archived_source.write_bytes((origin/'lean/F.lean').read_bytes())
    record=archive/'formal/original-locator.json';record.parent.mkdir(exist_ok=True);record.write_bytes(original_raw)
    loc={**loc,'archive':{'origin_root':str(origin),'record_file':'formal/original-locator.json',
                          'record_sha256':hashlib.sha256(original_raw).hexdigest()}}
    index=archive/'fact_graph/lean_dependencies'/f"{loc['graph_id']}.json";write_json(index,loc)
    with pytest.raises(ValueError): formal.read_snapshot(archive,loc['graph_id'])
    witness(archived_receipt,receipt,loc['receipt_sha256'])
    loaded, original, actual, _ = formal.read_snapshot(archive,loc['graph_id'])
    assert actual==receipt
    called=[]
    monkeypatch.setattr(lean_evidence,'validate',lambda value,**kw:called.append(kw))
    assert formal._formal_status(archive,loaded,actual,original)['freshness']=='valid'
    assert called==[{'receipt_path':archived_receipt,'receipt_sha256':loc['receipt_sha256']}]
    assert not lean_evidence.publication_witness_path(path,receipt['publication_protocol']).exists()


def test_v2_requires_final_third_witness_line(tmp_path):
    loc,receipt,path=sample(tmp_path)
    receipt['publication_protocol']['version']=2
    loc['receipt_sha256']=write_json(path,receipt);loc['graph_id']=formal._graph_id(loc['receipt_sha256'])
    nonce=receipt['publication_protocol']['nonce']
    rows=[{'nonce':nonce,'receipt_sha256':loc['receipt_sha256'],'readable_seconds':1.0,'budget_seconds':3.0},
          {'nonce':nonce,'decision_seconds':1.5}, {'nonce':nonce,'usable_seconds':2.0}]
    commit=lean_evidence.publication_witness_path(path,receipt['publication_protocol'])
    for count in (1,2):
        commit.write_text(''.join(json.dumps(row)+'\n' for row in rows[:count]),encoding='utf-8')
        assert not list(formal.snapshot_records(tmp_path,wanted=loc['graph_id']))
        with pytest.raises(ValueError):formal.read_snapshot(tmp_path,loc['graph_id'],locator_hint=loc)
    commit.write_text(''.join(json.dumps(row)+'\n' for row in rows),encoding='utf-8')
    assert formal.read_snapshot(tmp_path,loc['graph_id'],locator_hint=loc)[2]==receipt


def test_blueprint_initial_acceptance_rejects_unconfirmed_receipt(tmp_path,monkeypatch):
    from pharos import blueprint
    from pharos.integrations import lean
    from pharos.request import CURRENT
    source=tmp_path/'first.lean';source.write_text('def Demo.n : Nat := 1',encoding='utf-8')
    node={'node_id':'bp/node','lean_candidates':[{'name':'Demo.n'}],'proofs':[]}
    view={'nodes':[node],'document_revision':'a'*64,'problems':[]}
    monkeypatch.setattr(blueprint,'parse_document',lambda *args,**kwargs:view)
    root={'name':'Demo.n','module':'M','kind':'definition','statement':'Nat'}
    def check(path,project,**kwargs):
        dest=kwargs['result_file']
        receipt={'status':'checked','mode':'declaration','proof_status':'not_checked','theorem':'Demo.n',
                 'checked_at':'now','source_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
                 'source':str(path),'result':str(dest),'root_declaration':root,
                 'dependencies':{'root':'Demo.n','complete':True,'nodes':[root]},
                 'publication_protocol':{'version':2,'nonce':'b'*32}}
        write_json(dest,receipt)
        return receipt
    monkeypatch.setattr(lean,'check_file',check)
    token=CURRENT.set({'config':{'lean_project':str(tmp_path)}})
    try:
        with pytest.raises(ValueError,match='witness'):
            formal.check_blueprint_node(tmp_path,document='source',node_id='bp/node',source='first.lean',
                                        theorem='Demo.n',mode='declaration')
        assert not list((tmp_path/'fact_graph/lean_dependencies').glob('*.json'))
    finally:
        CURRENT.reset(token)


def test_historical_association_reader_checks_witness_before_trusting_receipt(tmp_path):
    loc,receipt,path=sample(tmp_path)
    association={**loc,'status':'verified','checked_at':receipt['checked_at']}
    with pytest.raises(ValueError,match='witness'):
        formal._association(tmp_path,association)
    witness(path,receipt,loc['receipt_sha256'])
    assert formal._association(tmp_path,association)[3]==receipt
