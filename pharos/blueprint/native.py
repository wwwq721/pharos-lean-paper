"""Run the installed leanblueprint/plasTeX parser in a separate process.

The callback runs after depgraph resolves labels (10), but before blueprint
merges proof dependencies into statement dependencies (150).
"""
from __future__ import annotations
import json
import hashlib
import os
import re
import sys
from pathlib import Path


def main():
    from plasTeX.Config import defaultConfig
    from plasTeX.Compile import parse
    import leanblueprint.Packages.blueprint as blueprint
    from importlib.metadata import version
    for distribution, expected in [('leanblueprint', '0.0.20'), ('plasTeX', '3.1'), ('plastexdepgraph', '0.0.5')]:
        if version(distribution) != expected:
            raise RuntimeError('unexpected ' + distribution + ' version: ' + version(distribution))
    from plasTeX import Command
    from plasTeX.TeX import TeX
    discover = len(sys.argv) > 1 and sys.argv[1] == '--discover'
    staged_parse = len(sys.argv) > 1 and sys.argv[1] == '--parse'
    used_files = set()
    input_digests = {}
    unresolved_inputs = set()
    if discover:
        origin_root = Path(sys.argv[2]).resolve()
        stage_root = Path(sys.argv[3]).resolve()
        real_entry = (origin_root / sys.argv[4]).resolve()
        if not real_entry.is_relative_to(origin_root):
            raise ValueError('Blueprint entry escapes its data root')
        native_kpsewhich = TeX.kpsewhich
        total = [0]
        def comparison_bytes(data):
            # Lean/graph annotations are deliberately invisible in the printed
            # output. Remove only literal annotation commands in this semantic
            # comparison pass; actual nodes use a second unmodified native parse.
            text = data.decode('utf-8-sig')
            text = re.sub(r'\\(?:lean|uses|proves|discussion)\s*\{[^{}]*\}', '', text)
            return text.encode('utf-8')
        def locate(tex, name):
            requested = Path(name)
            if requested.is_absolute():
                candidate = requested.resolve()
                if candidate.is_relative_to(stage_root) and candidate.is_file():
                    return str(candidate)
                raise ValueError('Absolute Blueprint input is not supported')
            try:
                current = Path(tex.filename).resolve()
            except (AttributeError, TypeError):
                current = stage_root / sys.argv[4]
            parents = []
            if current.is_relative_to(stage_root):
                parents.append((origin_root / current.relative_to(stage_root)).parent)
            parents.append(real_entry.parent)
            for parent in dict.fromkeys(parents):
                source = (parent / requested).resolve()
                if not source.is_relative_to(origin_root):
                    raise ValueError('Blueprint input escapes its data root: ' + name)
                if source.is_file():
                    relative = source.relative_to(origin_root)
                    target = stage_root / relative
                    if relative.as_posix() not in used_files:
                        data = source.read_bytes()
                        total[0] += len(data)
                        if len(data) > 16 * 1024 * 1024 or total[0] > 128 * 1024 * 1024 or len(used_files) >= 4096:
                            raise ValueError('Blueprint input discovery budget exceeded')
                        target.parent.mkdir(parents=True, exist_ok=True)
                        input_digests[relative.as_posix()] = hashlib.sha256(data).hexdigest()
                        target.write_bytes(comparison_bytes(data) if source.suffix.lower() in {'.tex','.sty','.cls'} else data)
                        used_files.add(relative.as_posix())
                    return str(target)
            if requested.suffix.lower() in {'.tex', ''}:
                if requested.suffix.lower() == '.tex':
                    unresolved_inputs.add(name)
                raise FileNotFoundError(name)
            if requested.suffix.lower() in {'.png','.jpg','.jpeg','.gif','.pdf','.eps','.ps','.bib'}:
                raise FileNotFoundError(name)
            return native_kpsewhich(tex, name)
        TeX.kpsewhich = locate
        # Context.loadPackage is invoked only for TeX package/class commands
        # actually executed by plasTeX, including ones shadowed by Python plugins.
        # Freeze a project-local companion before native package dispatch.
        from plasTeX.Context import Context
        original_load_package = Context.loadPackage
        package_errors = []
        def load_package(context, tex, filename, options=None):
            requested = Path(filename)
            if requested.suffix.lower() in {'.sty', '.cls'} and not requested.is_absolute():
                try:
                    try:
                        current = Path(tex.filename).resolve()
                    except (AttributeError, TypeError):
                        current = stage_root / sys.argv[4]
                    parents = []
                    if current.is_relative_to(stage_root):
                        parents.append((origin_root / current.relative_to(stage_root)).parent)
                    parents.append(real_entry.parent)
                    for parent in dict.fromkeys(parents):
                        source = (parent / requested).resolve()
                        if not source.is_relative_to(origin_root):
                            raise ValueError('Blueprint package escapes its data root: ' + filename)
                        if source.is_file():
                            locate(tex, filename)
                            break
                except Exception as exc:
                    # PackageLoader catches exceptions; retain them for a fail-closed result.
                    package_errors.append(str(exc))
            elif requested.is_absolute():
                package_errors.append('Absolute Blueprint package is not supported: ' + filename)
            return original_load_package(context, tex, filename, options)
        Context.loadPackage = load_package
    elif staged_parse:
        stage_root = Path(sys.argv[2]).resolve()
        entry_for_lookup = (stage_root / sys.argv[3]).resolve()
        if not entry_for_lookup.is_relative_to(stage_root):
            raise ValueError('Blueprint entry escapes its staging root')
        native_kpsewhich = TeX.kpsewhich
        def locate_staged(tex, name):
            requested = Path(name)
            if requested.is_absolute():
                raise ValueError('Absolute staged input is not permitted')
            try:
                current = Path(tex.filename).resolve()
            except (AttributeError, TypeError):
                current = entry_for_lookup
            for parent in dict.fromkeys((current.parent, entry_for_lookup.parent)):
                candidate = (parent / requested).resolve()
                if not candidate.is_relative_to(stage_root):
                    raise ValueError('Blueprint input escapes staging root')
                if candidate.is_file():
                    return str(candidate)
            if requested.suffix.lower() in {'.tex', ''}:
                if requested.suffix.lower() == '.tex':
                    unresolved_inputs.add(name)
                raise FileNotFoundError(name)
            return native_kpsewhich(tex, name)
        TeX.kpsewhich = locate_staged
    if discover and len(sys.argv) > 5 and sys.argv[5] == 'print':
        from plasTeX import Macro
        from plasTeX.Base.LaTeX.Document import document as document_environment
        original_document_invoke = document_environment.invoke
        class invisible_argument(Command):
            args = 'value:nox'
        class invisible_flag(Command):
            pass
        def print_document_invoke(node, tex):
            result = original_document_invoke(node, tex)
            if node.macroMode == Macro.MODE_BEGIN:
                for name in ('lean', 'uses', 'proves', 'discussion'):
                    node.ownerDocument.context.addGlobal(name, invisible_argument)
                for name in ('leanok', 'mathlibok', 'notready'):
                    node.ownerDocument.context.addGlobal(name, invisible_flag)
            return result
        document_environment.invoke = print_document_invoke
    class pharosproofid(Command):
        args = 'identifier:str'
        def digest(self, tokens):
            Command.digest(self, tokens)
            self.parentNode.userdata['pharos_proof_id'] = self.attributes['identifier']
    original = blueprint.ProcessOptions
    result = {}

    def process(options, document):
        original(options, document)
        result['blueprint_loaded'] = True
        document.context.addGlobal('pharosproofid', pharosproofid)

        def capture():
            labels = document.context.labels
            by_object = {}
            for label, value in labels.items():
                by_object.setdefault(id(value), []).append(label)
            inverse = {key: values[0] for key, values in by_object.items()}
            def item(node):
                def belongs(command):
                    parent = command.parentNode
                    while parent is not None and parent is not node:
                        if getattr(parent, 'nodeName', '') == 'proof' or getattr(parent, 'thmName', None):
                            return False
                        parent = parent.parentNode
                    return parent is node
                uses = []
                for command in node.getElementsByTagName('uses'):
                    if belongs(command):
                        uses.extend(str(x).strip() for x in command.attributes.get('labels', []))
                candidates = []
                for command in node.getElementsByTagName('lean'):
                    if belongs(command):
                        command_index = len({item['command_index'] for item in candidates})
                        for item_index, name in enumerate(command.attributes.get('decls', [])):
                            candidates.append({'name':str(name).strip(), 'command_source':command.source,
                                               'command_index':command_index, 'item_index':item_index,
                                               'occurrence':len(candidates)})
                marks = {key:any(belongs(c) for c in node.getElementsByTagName(key))
                         for key in ('leanok', 'mathlibok', 'notready')}
                effective = {key:bool(node.userdata.get(key)) for key in ('leanok', 'mathlibok', 'notready')}
                return {'label': inverse.get(id(node)), 'aliases': by_object.get(id(node), [])[1:],
                        'type': getattr(node, 'thmName', node.nodeName),
                        'uses': uses, 'lean_candidates': candidates,
                        'author_marks': marks, 'effective_marks':effective,
                        'native_source': node.source, 'pharos_proof_id': node.userdata.get('pharos_proof_id')}
            nodes = []
            for typ in document.userdata['dep_graph']['thm_types']:
                nodes.extend(document.getElementsByTagName(typ))
            result['labels'] = list(labels)
            result['references'] = []
            for kind in ('ref', 'pageref', 'eqref', 'autoref', 'cref', 'Cref'):
                for ref in document.getElementsByTagName(kind):
                    result['references'].append({'command':kind, 'label':str(ref.attributes.get('label')),
                                                 'native_source':ref.source})
            result['nodes'] = [item(n) for n in nodes]
            result['proofs'] = []
            for proof in document.getElementsByTagName('proof'):
                parsed = item(proof)
                # plasTeX may expose an extra end-only environment element for
                # nested proofs. It is a closing token, not another proof.
                if not parsed['pharos_proof_id'] and parsed['native_source'].strip() == r'\end{proof}':
                    continue
                result['proofs'].append({**parsed, 'target': inverse.get(id(proof.userdata.get('proves')))})
        document.addPostParseCallbacks(20, capture)
    blueprint.ProcessOptions = process
    entry = ((stage_root / sys.argv[4]) if discover else entry_for_lookup if staged_parse else Path(sys.argv[1])).resolve()
    if discover:
        entry_name = Path(sys.argv[4]).as_posix()
        entry_bytes = entry.read_bytes()
        if len(entry_bytes) > 16 * 1024 * 1024:
            raise ValueError('Blueprint entry exceeds the input discovery budget')
        input_digests[entry_name] = hashlib.sha256(entry_bytes).hexdigest()
        entry.write_bytes(comparison_bytes(entry_bytes))
        used_files.add(entry_name)
    os.chdir(entry.parent)
    config = defaultConfig()
    from plasTeX.client import collect_renderer_config
    collect_renderer_config(config)
    if Path('plastex.cfg').is_file():
        config.read('plastex.cfg')
    config['general']['renderer'] = 'HTML5'
    if discover and len(sys.argv) > 5 and sys.argv[5] == 'print':
        config['general']['load-tex-packages'] = False
    config['general']['plugins'] = ['plastexdepgraph', 'leanblueprint']
    config['files']['directory'] = '.'
    parsed = parse(entry.name if discover or staged_parse else str(entry), config)
    if discover:
        if package_errors:
            raise ValueError('Blueprint package discovery failed: ' + '; '.join(package_errors))
        bodies = parsed.ownerDocument.getElementsByTagName('document')
        body = bodies[0] if bodies else parsed.ownerDocument
        ref_names = {'ref','pageref','eqref','autoref','cref','Cref'}
        cite_names = {'cite','citep','citet','parencite','textcite','nocite'}
        math_names = {'math','displaymath','equation','align'}
        stream = []
        def emit(kind, value):
            if kind == 'text' and stream and stream[-1][0] == 'text':
                stream[-1][1] += value
            else:
                stream.append([kind, value])
        def walk(node):
            kind = getattr(node, 'nodeName', '')
            if getattr(node, 'nodeType', None) == 3:
                emit('text', str(node.data))
            elif kind in ref_names:
                emit('reference', str(node.attributes.get('label')))
            elif kind in cite_names:
                keys = node.attributes.get('bibkeys') or node.attributes.get('keys')
                emit('citation', str(keys) if keys is not None else node.source)
            elif kind in math_names:
                emit('math', ' '.join(node.source.split()))
            elif kind == 'includegraphics':
                emit('image', ' '.join(node.source.split()))
            else:
                for child in getattr(node, 'childNodes', ()):
                    walk(child)
        walk(body)
        result['body_semantics'] = [[kind, ' '.join(value.split()) if kind == 'text' else value]
                                    for kind, value in stream
                                    if kind != 'text' or value.strip()]
        missing = []
        for graphic in body.getElementsByTagName('includegraphics'):
            if not getattr(graphic, 'imageoverride', None):
                missing.append({'command':'includegraphics', 'source':graphic.source})
        for bib in body.getElementsByTagName('bibliography'):
            for name in str(bib.attributes.get('files') or '').split(','):
                if name.strip():
                    try:
                        locate(parsed, name.strip() if name.strip().endswith('.bib') else name.strip()+'.bib')
                    except (OSError, ValueError):
                        missing.append({'command':'bibliography', 'source':name.strip()})
        result['unresolved_resources'] = missing
    elif not result:
        raise ValueError('entry did not load the native blueprint package')
    if staged_parse and unresolved_inputs:
        raise ValueError('Unstaged input discovered during native parse: ' + ', '.join(sorted(unresolved_inputs)))
    if discover:
        result['input_files'] = sorted(used_files)
        result['input_sha256'] = {name:input_digests[name] for name in sorted(used_files)}
        result['unresolved_inputs'] = sorted(unresolved_inputs)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
