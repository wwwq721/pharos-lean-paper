"""One-shot legacy paper conversion into registered Blueprint documents.

This is a migration adapter, not a second mathematical parser. It preserves the
entire body, performs narrowly located TeX edits, then asks the real Blueprint
parser for nodes, proof targets and byte ranges. Ambiguities remain unresolved.
"""
from __future__ import annotations
import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile
from pharos.core._util import atomic_text
from pharos.blueprint import parse_document, register_document
from .paper_structure import ASSETS

ENV = re.compile(r'\\(begin|end)\s*\{([^{}]+)\}|\\label\s*\{([^{}]+)\}')
INPUT = re.compile(r'\\(?:input|include)\s*\{([^{}]+)\}')
FORMAL = {'theorem','lemma','proposition','corollary','definition','notation','setup','construction','conjecture','example','remark'}
LEGACY = {'mainstatement':'theorem', **{'local'+k:k for k in FORMAL}}


def sha(data): return hashlib.sha256(data).hexdigest()


def visible(text):
    # Retain offsets while hiding ordinary comments; conversion never interprets
    # mathematical prose or invents a dependency from similar words.
    return re.sub(r'(?<!\\)%[^\n]*', lambda m:' '*len(m[0]), text)


def argument(text, offset, opener='{', closer='}'):
    start=offset
    while start<len(text) and text[start].isspace(): start+=1
    if start>=len(text) or text[start]!=opener: return None
    depth=1;i=start+1
    while i<len(text) and depth:
        if text[i]=='\\': i+=2;continue
        if text[i]==opener: depth+=1
        elif text[i]==closer: depth-=1
        i+=1
    return (text[start+1:i-1],i) if depth==0 else None


def located(path, raw, text, start, end, **data):
    a=len(text[:start].encode('utf-8'));b=len(text[:end].encode('utf-8'))
    if raw.startswith(b'\xef\xbb\xbf'): a+=3;b+=3
    return {'path':path,'start':a,'end':b,'content_sha256':sha(raw[a:b]),**data}


def convert_body(text, origin):
    """Bind a proof to the unique preceding result in the same section.

    Explanatory prose is preserved; an intervening proof or section blocks
    this one-shot legacy convention and requires explicit human resolution.
    """
    clean=visible(text);stack=[];edits=[];unresolved=[];last=None;serial=0
    # Retire only known page furniture, retaining each exact edit in the ledger.
    for command in re.finditer(r'\\titleformat\b',clean):
        pos=command.end();head=argument(clean,pos)
        if head:
            _,pos=head
            optional=argument(clean,pos,'[',']')
            if optional: _,pos=optional
            valid=True
            for _ in range(4):
                value=argument(clean,pos)
                if value: _,pos=value
                else: valid=False;break
            if valid: edits.append((command.start(),pos,''))
    for command in re.finditer(r'\\renewcommand\s*\{\\sectionmark\}',clean):
        pos=command.end();optional=argument(clean,pos,'[',']')
        if optional: _,pos=optional
        body=argument(clean,pos)
        if body: edits.append((command.start(),body[1],''))
    for token in ENV.finditer(clean):
        if token.group(3):
            for item in reversed(stack):
                if item['kind'] in FORMAL:
                    item['label']=token.group(3).strip();break
            continue
        action,old=token.group(1),token.group(2).strip();kind=LEGACY.get(old,old)
        if action=='begin':
            end=token.end();label=None
            if old in LEGACY:
                arg=argument(clean,end)
                if not arg:
                    unresolved.append({'code':'legacy_environment_without_label','origin':origin,'offset':token.start()});continue
                label,end=arg
                edits.append((token.start(),end,r'\begin{'+kind+r'}\label{'+label+'}'))
            if kind in FORMAL:
                serial+=1
                # New labels identify a source node, never a new mathematical fact.
                if label is None:
                    title=argument(clean,end,'[',']')
                    if title: _,end=title
                    next_label=re.match(r'\s*\\label\s*\{([^{}]+)\}',clean[end:])
                    label=next_label[1] if next_label else 'migration:'+kind+':'+str(serial)
                    if not next_label: edits.append((end,end,r'\label{'+label+'}'))
            if old=='proof':
                gap=clean[last['end']:token.start()] if last else 'ambiguous'
                title=argument(clean,end,'[',']')
                explicit=re.findall(r'\\ref\s*\{([^{}]+)\}',title[0]) if title else []
                target=explicit[0] if len(set(explicit))==1 else None
                if target is None and (last and not re.search(r'\\(?:section|subsection|subsubsection|chapter|part)\*?\b',gap)
                        and last['kind'] in {'theorem','lemma','proposition','corollary'}):
                    target=last['label']
                if target is not None:
                    if title: _,end=title
                    replacement=r'\begin{pharosproof}{'+target+'}'
                    if title: replacement+=r'\textit{'+title[0]+r'}\par '
                    edits.append((token.start(),end,replacement))
                    kind='pharosproof';label=target
                else:
                    unresolved.append({'code':'proof_target_not_explicit_or_unique','origin':origin,'offset':token.start()})
            stack.append({'old':old,'kind':kind,'label':label,'start':token.start(),'converted_proof':old=='proof' and kind=='pharosproof'})
        else:
            if not stack or stack[-1]['old']!=old:
                # Unknown nested environments are retained exactly and reported.
                unresolved.append({'code':'environment_nesting_not_resolved','origin':origin,'offset':token.start(),'environment':old});continue
            item=stack.pop()
            if old in LEGACY: edits.append((token.start(),token.end(),r'\end{'+kind+'}'))
            if item['converted_proof']: edits.append((token.start(),token.end(),r'\end{pharosproof}'))
            if kind in FORMAL: last={**item,'end':token.end()}
            elif kind in {'proof','pharosproof'}: last=None
    for start,end,value in sorted(edits,reverse=True): text=text[:start]+value+text[end:]
    return text,unresolved,edits


def _math_preamble(prefix):
    # Preserve complete macro definitions, including their mathematical bodies.
    # Page furniture and theorem implementations are not carried as new rules.
    pieces=[];unresolved=[]
    commands=re.compile(r'\\(newcommand|providecommand|DeclareMathOperator|title|author|date)\*?\b')
    clean=visible(prefix)
    for match in commands.finditer(clean):
        i=match.end();head=argument(clean,i)
        if not head:
            unresolved.append({'code':'unbraced_preamble_command','offset':match.start()});continue
        name,i=head
        if match[1] in {'newcommand','providecommand','DeclareMathOperator'}:
            for _ in range(2):
                opt=argument(clean,i,'[',']')
                if opt: _,i=opt
            body=argument(clean,i)
            if not body:
                unresolved.append({'code':'preamble_macro_body_unresolved','offset':match.start()});continue
            _,i=body
        pieces.append(prefix[match.start():i])
    # TikZ is mathematical content. Keep its real package/library/color inputs
    # rather than treating them as the retired page style.
    if re.search(r'\\usepackage[^\n]*\{[^}]*\btikz\b',clean):
        pieces.insert(0,r'\usepackage{tikz,xcolor}')
    for command in re.finditer(r'\\(definecolor|usetikzlibrary)\b',clean):
        pos=command.end();valid=True
        for _ in range(3 if command[1]=='definecolor' else 1):
            value=argument(clean,pos)
            if value: _,pos=value
            else: valid=False;break
        if valid: pieces.append(prefix[command.start():pos])
    return '\n'.join(pieces)+'\n',unresolved


def _source_path(root,name):
    path=Path(str(name).replace('\\','/'))
    path=(path if path.is_absolute() else root/path).resolve()
    if not path.is_relative_to(root): raise ValueError('Paper source escapes source_root')
    return path



def _reference_candidates(root,document):
    """A citation is evidence to inspect, not automatically a dependency."""
    labels={node['label'] for node in document['nodes']};ranges=[]
    for node in document['nodes']:
        ranges.append((node['source'],node['label'],node.get('statement_uses',[]),'statement'))
        for proof in node['proofs']:
            ranges.append((proof['source'],node['label'],proof.get('uses',[]),'proof'))
    candidates=[]
    for source,label,existing,phase in ranges:
        raw=(root/source['path']).read_bytes();start,end=source['start'],source['end']
        own=bytearray(raw[start:end])
        for child,_,_,_ in ranges:
            if child['path']==source['path'] and start<child['start'] and child['end']<end:
                a,b=child['start']-start,child['end']-start;own[a:b]=b' '*(b-a)
        refs=re.findall(rb'\\(?:ref|eqref|autoref)\s*\{([^{}]+)\}',bytes(own))
        used=sorted({r.decode('utf-8') for r in refs}&labels-{label}-set(existing))
        if used:
            candidates.append({'source':source,'owner_label':label,'phase':phase,'reference_labels':used,
                'status':'unreviewed_as_dependency','scope':'Explicit references only; context/reminder citations are not silently promoted to uses'})
    return candidates


def _one(source_root,target_root,requested):
    source=_source_path(source_root,requested);selection=[]
    project=source.parent.parent if source.parent.name=='src' else source.parent
    delivery=project/'交付清单.json'
    if delivery.is_file():
        data=json.loads(delivery.read_text(encoding='utf-8-sig'))
        if data.get('editable_tex'):
            chosen=_source_path(source_root,data['editable_tex'])
            if chosen.is_file():
                selection.append({'path':delivery.relative_to(source_root).as_posix(),'sha256':sha(delivery.read_bytes()),'field':'editable_tex','selected':chosen.relative_to(source_root).as_posix()})
                source=chosen
    task_links=[]
    task_entry=project/'任务入口.json'
    if task_entry.is_file():
        def task_values(value,key=''):
            if isinstance(value,dict):
                for k,v in value.items(): task_values(v,k)
            elif isinstance(value,list):
                for v in value: task_values(v,key)
            elif isinstance(value,str) and 'task' in key and re.fullmatch(r'[a-f0-9]{24}',value): task_links.append(value)
        task_values(json.loads(task_entry.read_text(encoding='utf-8-sig')))
        selection.append({'path':task_entry.relative_to(source_root).as_posix(),'sha256':sha(task_entry.read_bytes()),'field':'explicit task IDs'})
    relative=source.relative_to(source_root).as_posix()
    slug=sha(relative.encode('utf-8'))[:16]
    directory=target_root/'blueprint/papers'/slug/'src';directory.mkdir(parents=True,exist_ok=True)
    origin_dir=directory.parent/'origin';origin_dir.mkdir(exist_ok=True)
    origins={};unresolved=[];changes=[];base=source.parent
    def read(path,chain=()):
        path=path.resolve()
        if not path.is_relative_to(source_root):
            unresolved.append({'code':'external_source_input','path':str(path)});return ''
        rel=path.relative_to(source_root).as_posix()
        if path in chain:
            unresolved.append({'code':'cyclic_source_input','path':rel});return ''
        raw=path.read_bytes();text=raw.decode('utf-8-sig');origins[rel]=sha(raw)
        copy=origin_dir/rel;copy.parent.mkdir(parents=True,exist_ok=True);copy.write_bytes(raw)
        def expand(match):
            name=match[1].strip()
            if any(c in name for c in '\\#$'):
                unresolved.append({'code':'dynamic_source_input','path':rel,'offset':match.start()});return match[0]
            child=(base/name)
            if not child.suffix: child=child.with_suffix('.tex')
            if not child.is_file():
                unresolved.append({'code':'missing_source_input','path':rel,'input':name});return match[0]
            return '\n% Migrated from '+child.relative_to(source_root).as_posix()+'\n'+read(child,(*chain,path))+'\n'
        # Only body includes are expanded. Preamble companions are preserved as
        # origins, never loaded as a second active writing protocol.
        return INPUT.sub(expand,text)
    raw=source.read_bytes();text=raw.decode('utf-8-sig');origins[relative]=sha(raw)
    copy=origin_dir/relative;copy.parent.mkdir(parents=True,exist_ok=True);copy.write_bytes(raw)
    begin=re.search(r'\\begin\s*\{document\}',visible(text));end=list(re.finditer(r'\\end\s*\{document\}',visible(text)))
    if not begin or not end:
        unresolved.append({'code':'missing_document_boundaries','path':relative})
        prefix='';body=text
    else:
        prefix=text[:begin.start()];body=text[begin.end():end[-1].start()]
    # Freeze every preamble input as evidence without activating it.
    for match in INPUT.finditer(visible(prefix)):
        child=base/match[1]
        if not child.suffix: child=child.with_suffix('.tex')
        if child.is_file(): read(child)
    def expand_body(match):
        child=base/match[1]
        if not child.suffix: child=child.with_suffix('.tex')
        if not child.is_file():
            unresolved.append({'code':'missing_body_input','path':relative,'input':match[1]});return match[0]
        return '\n% Migrated source '+child.relative_to(source_root).as_posix()+'\n'+read(child)+'\n'
    body=INPUT.sub(expand_body,body)
    expanded_origin=origin_dir/'expanded-body.tex'
    expanded_origin.write_bytes(body.encode('utf-8'))
    origin_location=expanded_origin.relative_to(target_root).as_posix()
    converted,problems,edits=convert_body(body,origin_location)
    for problem in problems:
        pos=problem.pop('offset',0)
        problem['source']=located(origin_location,body.encode('utf-8'),body,pos,min(pos+1,len(body)))
    unresolved.extend(problems)
    macros,problems=_math_preamble(prefix)
    for problem in problems:
        pos=problem.pop('offset',0)
        problem['source']=located((origin_dir/relative).relative_to(target_root).as_posix(),raw,prefix,pos,min(pos+1,len(prefix)))
    unresolved.extend(problems)
    common=(ASSETS/'macros/common.tex').read_text(encoding='utf-8')
    for env,title in [('notation','记号'),('setup','设定'),('construction','构造'),('conjecture','猜想'),('example','例'),('remark','注')]:
        common+=r'\newtheorem{'+env+r'}[theorem]{'+title+'}'+chr(10)
    (directory/'macros').mkdir(exist_ok=True)
    (directory/'macros/common.tex').write_bytes((common+macros).encode('utf-8'))
    shutil.copyfile(ASSETS/'macros/print.tex',directory/'macros/print.tex')
    (directory/'macros/web.tex').write_text('% Migrated mathematical macros are in common.tex.\n',encoding='utf-8')
    for name in ['web.tex','print.tex','plastex.cfg','blueprint.sty']:
        value=(ASSETS/name).read_text(encoding='utf-8')
        if name=='web.tex':
            value=value.replace(r'\usepackage{blueprint}',r'\usepackage[thms='+ '+'.join(sorted(FORMAL))+r']{blueprint}')
        (directory/name).write_text(value,encoding='utf-8')
    entry=directory/'content.tex';entry.write_bytes(converted.encode('utf-8'))
    manifest=register_document(target_root,entry)
    manifest_path=entry.with_suffix('.tex.blueprint.json')
    manifest['migration_origin']={'requested_source':str(requested),'source':relative,'sources':origins,'selection_evidence':selection,'prior_evidence_status':'historical-only; no new acceptance'}
    atomic_text(manifest_path,json.dumps(manifest,ensure_ascii=False,indent=2)+'\n')
    reference_candidates=[];conversion_unresolved=list(unresolved);parser_problems=[];parser_unresolved=[]
    try:
        document=parse_document(target_root,manifest_path)
        reference_candidates=_reference_candidates(target_root,document)
        parser_problems=document.get('problems',[])
        parser_unresolved=document.get('unresolved',[])
        nodes=document['nodes']
    except Exception as exc:
        document=None;nodes=[];parser_problems.append({'code':'native_blueprint_parse_unresolved','path':relative,'reason':str(exc)})
    # The preserved body is never shortened to obtain a graph or PDF. Unsupported
    # packages/figures are explicit pending work, not dropped mathematics.
    unsupported=sorted(set(re.findall(r'\\(?:begin\{(?:tikzpicture|Verbatim|longtable)\}|titleformat|draw|pgfplotsset)\b',visible(converted))))
    rendering_required=([{'feature':'native_tex_graphics','path':relative,'commands':unsupported,'status':'requires_actual_build_and_page_review'}] if unsupported else [])
    unresolved=conversion_unresolved+parser_problems+parser_unresolved
    result={'requested_source':str(requested),'source':relative,'manifest':manifest_path.relative_to(target_root).as_posix(),'document_id':manifest['document_id'],
        'document_revision':document['document_revision'] if document else None,'entry':entry.relative_to(target_root).as_posix(),
        'status':'unresolved' if unresolved else 'converted_pending_independent_review','nodes':nodes,'unresolved':unresolved,'conversion_unresolved':conversion_unresolved,'parser_problems':parser_problems,'parser_unresolved':parser_unresolved,
        'origin_evidence':[{'path':name,'sha256':value,'frozen_path':(origin_dir/name).relative_to(target_root).as_posix()} for name,value in origins.items()],
        'selection_evidence':selection,'rendering_required':rendering_required,'task_ids':sorted(set(task_links)),'conversion':{'body_characters_before':len(body),'body_characters_after':len(converted),'structural_edits':[{'origin':origin_location,'start':len(body[:a].encode('utf-8')),'end':len(body[:b].encode('utf-8')),'replaced_sha256':sha(body[a:b].encode('utf-8')),'replacement':value} for a,b,value in edits],'reference_candidates':reference_candidates,'math_rewrite':False,'new_acceptance':False}}
    index=directory.parent/'migration.json';atomic_text(index,json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    result['converted_files']=[{'path':p.relative_to(target_root).as_posix(),'sha256':sha(p.read_bytes())} for p in directory.parent.rglob('*') if p.is_file()]
    return result


def migrate_paper_sources(source_root,target_root,*,sources=None,task_ids=None,dry_run=False):
    """Write only isolated target; frozen task inputs and old approvals never change."""
    source_root=Path(source_root).resolve();target_root=Path(target_root).resolve()
    if target_root==source_root or target_root.is_relative_to(source_root):
        raise ValueError('Paper migration requires a separate isolated target_root')
    if sources is None: sources=[]
    if dry_run:
        with tempfile.TemporaryDirectory(prefix='pharos-paper-migration-') as temp:
            return migrate_paper_sources(source_root,Path(temp),sources=sources,task_ids=task_ids,dry_run=False)|{'dry_run':True,'target_written':False}
    target_root.mkdir(parents=True,exist_ok=True)
    documents=[];unresolved=[];origin_evidence=[];converted_files=[];task_updates=[]
    for source in dict.fromkeys(str(x).replace('\\','/') for x in sources):
        try:
            item=_one(source_root,target_root,source);documents.append(item)
            unresolved.extend(item['unresolved']);origin_evidence.extend(item['origin_evidence']);converted_files.extend(item['converted_files'])
        except Exception as exc:
            location={'path':source}
            try:
                path=_source_path(source_root,source)
                if path.is_file(): location['sha256']=sha(path.read_bytes())
            except ValueError: pass
            unresolved.append({'code':'paper_source_conversion_unresolved','source':location,'reason':str(exc)})
    tasks=list(task_ids) if task_ids is not None else [p.parent.name for p in (source_root/'tasks').glob('*/task.json') if json.loads(p.read_text(encoding='utf-8')).get('input',{}).get('kind')=='paper']
    for task_id in tasks:
        original=source_root/'tasks'/task_id/'task.json'
        if not original.is_file():
            unresolved.append({'code':'missing_paper_task','task_id':task_id});continue
        task=json.loads(original.read_text(encoding='utf-8'));references=[]
        for material in task.get('input',{}).get('materials',[]):
            if material.get('path'): references.append(material['path'].replace('\\','/'))
        for build in (original.parent/'paper/builds').glob('*.json'):
            old=json.loads(build.read_text(encoding='utf-8'))
            if old.get('source'): references.append(old['source'].replace('\\','/'))
            origin_evidence.append({'path':build.relative_to(source_root).as_posix(),'sha256':sha(build.read_bytes()),'scope':'old-build-only; no new acceptance'})
            if old.get('pdf'):
                try:
                    pdf=_source_path(source_root,old['pdf'])
                    if pdf.is_file(): origin_evidence.append({'path':pdf.relative_to(source_root).as_posix(),'sha256':sha(pdf.read_bytes()),'scope':'original PDF only; no new Blueprint acceptance'})
                    else: unresolved.append({'code':'missing_original_paper_pdf','task_id':task_id,'path':old['pdf']})
                except ValueError:
                    unresolved.append({'code':'external_original_paper_pdf','task_id':task_id,'path':old['pdf']})
        for acceptance in (original.parent/'paper/acceptances').glob('*.json'):
            old_acceptance=json.loads(acceptance.read_text(encoding='utf-8'))
            origin_evidence.append({'path':acceptance.relative_to(source_root).as_posix(),'sha256':sha(acceptance.read_bytes()),'scope':'original approval only; not Blueprint acceptance'})
            for key in ('review_task_id','pdf_review_task_id'):
                if old_acceptance.get(key):
                    evidence=source_root/'tasks'/old_acceptance[key]/'task.json'
                    if evidence.is_file(): origin_evidence.append({'path':evidence.relative_to(source_root).as_posix(),'sha256':sha(evidence.read_bytes()),'scope':'original review only'})
        matched=[d for d in documents if d['source'] in references or d['requested_source'].replace('\\','/') in references or task_id in d.get('task_ids',[])]
        if not matched:
            unresolved.append({'code':'paper_task_source_not_unambiguously_located','task_id':task_id,'references':references})
        update={'task_id':task_id,'documents':[{'document_id':d['document_id'],'manifest':d['manifest'],'status':d['status']} for d in matched],
            'status':'converted_pending_new_review' if matched else 'unresolved','historical_input_sha256':task.get('input_sha256'),'historical_approval_preserved':True}
        target=target_root/'tasks'/task_id/'task.json'
        if target.is_file():
            current=json.loads(target.read_text(encoding='utf-8'))
            if current.get('input_sha256')!=task.get('input_sha256'): raise ValueError('Target paper task differs from frozen source input')
            current['paper_migration']=update;atomic_text(target,json.dumps(current,ensure_ascii=False,indent=2)+'\n')
        task_updates.append(update)
    return {'schema_version':1,'documents':documents,'converted_files':converted_files,'unresolved':unresolved,'origin_evidence':origin_evidence,'task_updates':task_updates,'dry_run':False,'target_written':True,'new_acceptance':False}
