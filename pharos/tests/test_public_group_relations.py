"""Public service protocol, using explicit software receipt/review fixtures."""
from pharos.service import ResearchService
from pharos.tests.test_blueprint_knowledge import group_fixture, reviewed


def test_public_group_member_node_and_exact_relation_pagination(tmp_path, monkeypatch):
    import pharos.blueprint
    fid, record = group_fixture(tmp_path, monkeypatch)
    document_id='00000000-0000-0000-0000-000000000001'
    node='bp/'+document_id+'/'+'1'*64+'/A'
    record['source_scopes']=[{'document':'draft.json','node_id':node,'stage':'statement'}]
    record['source_documents']=[{'document':'draft.json','document_id':document_id,
                                 'document_revision':'1'*64,'files':[]}]
    monkeypatch.setattr(pharos.blueprint,'parse_document',lambda *a,**kw:{'nodes':[{'node_id':node}]})
    old=reviewed(tmp_path,record,True);new=reviewed(tmp_path,record,False)
    service=ResearchService(tmp_path)
    call=lambda name,args:service.call(name,args,role='reader',author='fixture',caller='fixture')
    schema=next(x for x in service.describe_tools('reader') if x['name']=='relation_list')
    assert {'group_id','module','name','revision','node_id'} <= set(schema['parameters']['properties'])
    selector={'relation_type':'lean_correspondence','group_id':record['group_id']}
    first=call('relation_list',{**selector,'limit':1})
    assert len(first['results'])==1 and first['next_offset']==1 and len(first['results'][0]['targets'])==2
    second=call('relation_list',{**selector,'offset':1,'limit':1})
    assert len(second['results'])==1 and second['next_offset'] is None
    assert {first['results'][0]['record_revision'],second['results'][0]['record_revision']}=={old,new}
    member=record['members'][0]
    member_page=call('relation_list',{'relation_type':'lean_correspondence','module':member['module'],
                     'name':member['name'],'revision':member['revision'],'node_id':node})
    assert len(member_page['results'])==2 and all(len(row['targets'])==2 for row in member_page['results'])
    wrong=call('relation_list',{'relation_type':'lean_correspondence','module':member['module'],
               'name':member['name'],'revision':'f'*64})
    assert wrong['results']==[]
    assert call('relation_list',{'relation_type':'lean_correspondence','node_id':node+'-different'})['results']==[]
    exact=call('relation_get',{'relation_id':first['results'][0]['relation_id']})
    assert exact['relation_id']==first['results'][0]['relation_id'] and len(exact['targets'])==2
    evidence=call('relation_get',{'relation_id':exact['relation_id'],'evidence':'correspondence_review','detail':'raw','limit':30})
    assert len(evidence['targets'])==2 and evidence['evidence']['next_offset']==30
    continued=call('relation_get',{'relation_id':exact['relation_id'],'evidence':'correspondence_review','detail':'raw','limit':30,'offset':30})
    assert continued['relation_id']==exact['relation_id'] and len(continued['targets'])==2
    assert 'requires module and name' in call('relation_list',{'relation_type':'lean_correspondence','revision':member['revision']})['error']
    assert 'cannot be empty' in call('relation_list',{'relation_type':'lean_correspondence','group_id':''})['error']
    assert 'require lean_correspondence' in call('relation_list',{'fact_id':fid,'relation_type':'declared_predecessor','group_id':record['group_id']})['error']
    assert 'require lean_correspondence' in call('relation_list',{'relation_type':'blueprint_uses','group_id':record['group_id']})['error']

