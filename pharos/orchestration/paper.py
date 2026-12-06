"""Small TeX assembly and compilation helpers, without model execution.

Callers choose the template, ordered section files, output location, and TeX
engine. These helpers neither provision research sessions nor install tools.
"""

from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path


_QUAD_SLIP = re.compile(r"(?:^|[^\\A-Za-z])q?quad(?:[^A-Za-z]|$)")
_TEX_COMMENT = re.compile(r"(?<!\\)%")
_TEX_ESCAPES = {
    "\\": r"\textbackslash{}", "{": r"\{", "}": r"\}", "$": r"\$",
    "&": r"\&", "#": r"\#", "_": r"\_", "%": r"\%",
    "^": r"\textasciicircum{}", "~": r"\textasciitilde{}",
}

_PRESENTATION = Path('agents/resources/default-style')
_PRESENTATION_FILES = ('pharos-mathboxes.tex', 'pharos-mathboxes.css',
                       'native-templates/pharos.jinja2s')


def execution_identity() -> dict:
    """Describe this real process identity, never environment-variable labels."""
    import sys
    result = {'pid': os.getpid(), 'python': str(Path(sys.executable).resolve())}
    if os.name != 'nt':
        import pwd
        uid = os.geteuid()
        return {**result, 'source':'os.geteuid/pwd', 'uid':uid, 'account':pwd.getpwuid(uid).pw_name}
    import ctypes
    from ctypes import wintypes as w
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    security = ctypes.WinDLL('advapi32', use_last_error=True)
    kernel.GetCurrentProcess.restype = w.HANDLE
    kernel.CloseHandle.argtypes = [w.HANDLE]
    kernel.LocalFree.argtypes = [w.HLOCAL]
    kernel.ProcessIdToSessionId.argtypes = [w.DWORD, ctypes.POINTER(w.DWORD)]
    security.OpenProcessToken.argtypes = [w.HANDLE,w.DWORD,ctypes.POINTER(w.HANDLE)]
    security.GetTokenInformation.argtypes = [w.HANDLE,ctypes.c_int,w.LPVOID,w.DWORD,ctypes.POINTER(w.DWORD)]
    security.ConvertSidToStringSidW.argtypes = [w.LPVOID,ctypes.POINTER(w.LPWSTR)]
    security.LookupAccountSidW.argtypes = [w.LPCWSTR,w.LPVOID,w.LPWSTR,ctypes.POINTER(w.DWORD),w.LPWSTR,ctypes.POINTER(w.DWORD),ctypes.POINTER(w.DWORD)]
    token = w.HANDLE()
    if not security.OpenProcessToken(kernel.GetCurrentProcess(), 0x0008, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        needed = w.DWORD()
        security.GetTokenInformation(token,1,None,0,ctypes.byref(needed))
        data = ctypes.create_string_buffer(needed.value)
        if not security.GetTokenInformation(token,1,data,needed,ctypes.byref(needed)):
            raise ctypes.WinError(ctypes.get_last_error())
        # TOKEN_USER begins with SID_AND_ATTRIBUTES; its first field is a SID pointer.
        sid = ctypes.cast(data,ctypes.POINTER(w.LPVOID))[0]
        text = w.LPWSTR()
        if not security.ConvertSidToStringSidW(sid,ctypes.byref(text)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            sid_string = text.value
        finally:
            kernel.LocalFree(ctypes.cast(text,w.HLOCAL))
        name_size,domain_size,use = w.DWORD(),w.DWORD(),w.DWORD()
        security.LookupAccountSidW(None,sid,None,ctypes.byref(name_size),None,ctypes.byref(domain_size),ctypes.byref(use))
        name,domain = ctypes.create_unicode_buffer(name_size.value),ctypes.create_unicode_buffer(domain_size.value)
        if not security.LookupAccountSidW(None,sid,name,ctypes.byref(name_size),domain,ctypes.byref(domain_size),ctypes.byref(use)):
            raise ctypes.WinError(ctypes.get_last_error())
        elevation,session = w.DWORD(),w.DWORD()
        if not security.GetTokenInformation(token,20,ctypes.byref(elevation),ctypes.sizeof(elevation),ctypes.byref(needed)):
            raise ctypes.WinError(ctypes.get_last_error())
        if not kernel.ProcessIdToSessionId(os.getpid(),ctypes.byref(session)):
            raise ctypes.WinError(ctypes.get_last_error())
        return {**result,'source':'Windows process token (TokenUser/TokenElevation)',
                'account':(domain.value+'\\' if domain.value else '')+name.value,
                'sid':sid_string,'elevated':bool(elevation.value),'session_id':session.value}
    finally:
        kernel.CloseHandle(token)


def presentation_files() -> dict[str, str]:
    """Actual registered presentation bytes; separate from mathematical identity."""
    import hashlib
    root = Path(__file__).resolve().parents[2]
    return {(_PRESENTATION / name).as_posix(): hashlib.sha256(
        (root / _PRESENTATION / name).read_bytes()).hexdigest() for name in _PRESENTATION_FILES}


def annotate_proof_targets(staged: Path, document: dict, status_text: dict | None = None) -> None:
    """Label display targets from the already parsed proof records, not inference."""
    by_path = {}
    for node in document['nodes']:
        for proof in node['proofs']:
            status = status_text.get(proof.get('proof_id')) if status_text is not None else None
            by_path.setdefault(proof['source']['path'], []).append((proof['source']['start'], node['label'], status))
    pattern = re.compile(r'\\begin\{(?:proof|pharosalternateproof)\}')
    for name, rows in by_path.items():
        path = staged / name
        text = path.read_text(encoding='utf-8')
        matches = list(pattern.finditer(re.sub(r'(?<!\\)%[^\n]*', lambda m:' '*len(m[0]), text)))
        if len(matches) != len(rows):
            raise ValueError('Display target count differs from parsed proofs: '+name)
        for match, (_, label, status) in reversed(list(zip(matches, sorted(rows, key=lambda row: row[0])))):
            annotation = r'\pharosprooftarget{'+label+'}'
            if status:
                annotation += r'\pharosproofstatus{'+status+'}'
            text = text[:match.end()]+annotation+text[match.end():]
        path.write_text(text, encoding='utf-8', newline='\n')


def prepare_print_presentation(staged: Path, entry: Path, environments: list[str]) -> dict:
    """Add visual blocks inside existing proof shells in the isolated PDF copy.

    No semantic proof is ended/reopened. The original Blueprint projection and
    HTML are parsed before this step; recorder hashes bind these actual PDF inputs.
    """
    import hashlib
    root = Path(__file__).resolve().parents[2]
    resources = presentation_files()
    source = root / _PRESENTATION / 'pharos-mathboxes.tex'
    directory = Path(tempfile.mkdtemp(prefix='pharos-presentation-', dir=entry.parent))
    resource = directory / source.name
    shutil.copyfile(source, resource)
    changes = {}
    pattern = re.compile(r'\\(begin|end)\s*\{\s*(proof|pharosalternateproof|pharosexplanation)\s*\}')
    for path in sorted(staged.rglob('*.tex')):
        if path == resource:
            continue
        text = path.read_text(encoding='utf-8')
        # Keep offsets, including comments, exact. This is a display projection
        # of already validated explicit environments, not a second math parser.
        masked = re.sub(r'(?<!\\)%[^\n]*', lambda m:' '*len(m[0]), text)
        stack, edits = [], []
        for match in pattern.finditer(masked):
            action, name = match.groups()
            if name in ('proof', 'pharosalternateproof'):
                if action == 'begin':
                    if stack:
                        stack[-1]['segments'].append((stack[-1]['start'],match.start()))
                    stack.append({'name':name, 'start':match.end(), 'explanations':0, 'segments':[]})
                else:
                    if not stack or stack[-1]['name'] != name or stack[-1]['explanations']:
                        raise ValueError('Unbalanced projected proof display in '+str(path))
                    current = stack.pop()
                    current['segments'].append((current['start'], match.start()))
                    segments = [(start,end) for start,end in current['segments'] if
                        re.sub(r'\\(?:proves|pharosprooftarget|pharosproofstatus|uses)\s*\{[^{}]*\}', '', masked[start:end]).strip()]
                    target = re.search(r'\\pharosprooftarget\{([^{}]+)\}', text[current['segments'][0][0]:match.start()])
                    status = re.search(r'\\pharosproofstatus\{([^{}]+)\}', text[current['segments'][0][0]:match.start()])
                    terminal_nested = current.get('nested_end',-1) > max((end for _,end in segments),default=-1)
                    for index,(start,end) in enumerate(segments):
                        title = '证明' if name=='proof' else '证明（另一证明）'
                        if index: title += '（续）'
                        if target: title += r'：\ref{'+target[1]+'}'
                        if not index and status:
                            title += r'\quad{\mdseries\small '+status[1]+'}'
                        edits.append((start, '\n'+r'\begin{pharosproofblock}{'+title+'}\n'))
                        edits.append((end, '\n'+(r'\popQED' if index==len(segments)-1 and not terminal_nested else '')+r'\end{pharosproofblock}'+'\n'))
                    if not segments or terminal_nested:
                        # A semantic empty proof stays empty; do not invent a visible formal block.
                        edits.append((match.start(), r'\popQED'))
                    if stack:
                        stack[-1]['start']=match.end()
                        stack[-1]['nested_end']=match.end()
            elif stack:
                current = stack[-1]
                if action == 'begin':
                    if not current['explanations']:
                        current['segments'].append((current['start'], match.start()))
                    current['explanations'] += 1
                else:
                    current['explanations'] -= 1
                    if current['explanations'] < 0:
                        raise ValueError('Unbalanced projected explanation in '+str(path))
                    if not current['explanations']:
                        current['start'] = match.end()
        if stack:
            raise ValueError('Unclosed projected proof display in '+str(path))
        if edits:
            for offset, value in sorted(edits, reverse=True):
                text = text[:offset]+value+text[offset:]
            before = hashlib.sha256(path.read_bytes()).hexdigest()
            path.write_text(text, encoding='utf-8', newline='\n')
            changes[path.relative_to(staged).as_posix()] = {'before':before,
                'after':hashlib.sha256(path.read_bytes()).hexdigest()}
    text = entry.read_text(encoding='utf-8')
    marker = r'\begin{document}'
    if text.count(marker) != 1:
        raise ValueError('A unique print document start is required for presentation')
    names = sorted(set(environments))
    if any(not re.fullmatch(r'[A-Za-z][A-Za-z0-9_*:-]*', name) for name in names):
        raise ValueError('Unsupported TeX theorem environment name in presentation')
    setup = r'\input{'+resource.relative_to(entry.parent).as_posix()+'}\n'
    setup += ''.join(r'\pharosboxenvironment{'+name+'}\n' for name in names)
    entry.write_text(text.replace(marker, setup+marker, 1), encoding='utf-8', newline='\n')
    return {'scope':'display-only isolated print projection; original semantic proof shells retained',
            'resources':resources, 'proof_display_files':changes,
            'print_entry_sha256':hashlib.sha256(entry.read_bytes()).hexdigest(),
            'tex_resource':resource.relative_to(staged).as_posix()}


def _proof_display_parts(document, node, title, status=None):
    """Split rendering views, including a native paragraph around a block.

    Shallow wrapper views borrow children without append/reparent operations;
    the original parsed tree and dependency ownership stay intact.
    """
    import copy
    def fragment(children):
        result = document.createDocumentFragment()
        result.childNodes.extend(children)
        return result
    def split(children):
        result=[]
        def add(kind, values):
            if kind=='proof' and result and result[-1][0]=='proof':
                result[-1][1].extend(values)
            else:
                result.append((kind,list(values)))
        for child in children:
            name=getattr(child,'nodeName','')
            if name in ('proof','pharosalternateproof'):
                if str(getattr(child,'source','')).strip()!=r'\end{'+name+'}':
                    add('nested', [child])
            elif name=='pharosexplanation':
                add('explanation',child.childNodes)
            elif getattr(child,'getElementsByTagName',lambda _:[])(['pharosexplanation','proof','pharosalternateproof']):
                for kind,values in split(child.childNodes):
                    if kind in ('explanation','nested'):
                        add(kind,values)
                    else:
                        view=copy.copy(child)
                        view._dom_childNodes=list(values)
                        add(kind,[view])
            else:
                add('proof',[child])
        return result
    parts=[]
    for kind,children in split(node.childNodes):
        view=fragment(children)
        if kind in ('explanation','nested'):
            parts.append({'kind':kind,'fragment':view})
        elif view.textContent.strip() or any(getattr(c,'nodeName','') not in
                 ('par','proves','uses','pharosprooftarget','pharosproofstatus','#text') for c in children):
            parts.append({'kind':kind,'title':title,'fragment':view,'status':status})
            title='证明（续）'
            status=None
    return parts


def configure_blueprint_presentation(resources: Path | None = None):
    """Native HTML templates over the same DOM; no new proof or theorem nodes."""
    from plasTeX import Environment, Command
    from plasTeX.Base.LaTeX.Definitions import newenvironment
    from plasTeX.PackageResource import PackageCss, PackageTemplateDir
    import leanblueprint.Packages.blueprint as blueprint
    root = resources or Path(__file__).resolve().parents[2] / _PRESENTATION
    class pharosprooftarget(Command):
        args = 'label:str'
    class pharosproofstatus(Command):
        args = 'status:str'
    class pharosexplanation(Environment):
        blockType = True
    class pharosalternateproof(Environment):
        blockType = True
    original_environment = newenvironment.invoke
    def define_environment(node, tex):
        result = original_environment(node, tex)
        cls = {'pharosexplanation':pharosexplanation,
               'pharosalternateproof':pharosalternateproof}.get(node.attributes.get('name'))
        if cls is not None:
            node.ownerDocument.context.addGlobal(node.attributes['name'], cls)
        return result
    newenvironment.invoke = define_environment
    original = blueprint.ProcessOptions
    def options(values, document):
        original(values, document)
        document.context.addGlobal('pharosprooftarget', pharosprooftarget)
        document.context.addGlobal('pharosproofstatus', pharosproofstatus)
        document.addPackageResource(PackageTemplateDir(path=root/'native-templates'))
        document.addPackageResource(PackageCss(path=root/'pharos-mathboxes.css'))
        def prepare():
            for typ in document.userdata['dep_graph']['thm_types']:
                for node in document.getElementsByTagName(typ):
                    caption = getattr(getattr(node,'caption',None),'textContent','')
                    node.userdata['pharos_math_kind'] = ('definition' if
                        getattr(node,'thmName','') in {'definition','defn','def'} or
                        str(caption).strip() in {'定义','Definition'} else 'statement')
            for typ in ('proof','pharosalternateproof'):
                for node in document.getElementsByTagName(typ):
                    if node.source.strip() == r'\end{'+typ+'}':
                        node.userdata['pharos_display_parts'] = []; continue
                    title = '证明' if typ=='proof' else '证明（另一证明）'
                    targets = node.getElementsByTagName('pharosprooftarget')
                    node.userdata['pharos_display_target'] = (document.context.labels.get(targets[0].attributes['label']) if targets else None)
                    statuses = node.getElementsByTagName('pharosproofstatus')
                    status = statuses[0].attributes['status'] if statuses else None
                    node.userdata['pharos_display_parts'] = _proof_display_parts(document,node,title,status)
        document.addPostParseCallbacks(210, prepare)
    blueprint.ProcessOptions = options


def lint_section(path: Path) -> list[str]:
    """Report likely ``quad``/``qquad`` typos, ignoring TeX comments."""
    hits = []
    for no, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if _QUAD_SLIP.search(_TEX_COMMENT.split(line, 1)[0]):
            hits.append(f"{no}: {line.strip()}")
    return hits


def _section_input(section: Path, directory: Path) -> str:
    try:
        filename = Path(os.path.relpath(section, directory)).as_posix()
    except ValueError:
        # Windows cannot express a relative path across drives.
        filename = section.as_posix()
    if any(char in filename for char in "{}%\r\n\0"):
        raise ValueError(f"Section path cannot be represented safely in TeX: {section}")
    if any(char.isspace() or char in "#$&~^" for char in filename):
        filename = r"\detokenize{" + filename + "}"
    return r"\input{" + filename + "}"


def assemble_sections(template: Path, sections: list[Path], title: str, output: Path) -> Path:
    """Fill a TeX template with sections in the supplied order and a plain title.

    ``%%SECTIONS%%`` becomes ``\\input`` entries relative to the output file;
    ``%%TITLE%%`` becomes escaped TeX text. Existing comment-only template lines
    are preserved, except a line beginning with the ``%%SECTIONS%%`` marker.
    This function writes TeX only and never starts a TeX engine or a model.
    """
    template, output = Path(template), Path(output)
    if not isinstance(title, str):
        raise TypeError("title must be a string")
    source = template.read_text(encoding="utf-8")
    directory = output.parent.resolve()
    section_paths = [Path(section).resolve(strict=True) for section in sections]
    for section in section_paths:
        if not section.is_file():
            raise ValueError(f"Section must be a file: {section}")
        if section == output.resolve():
            raise ValueError("The assembled output must not overwrite a section file.")
    inputs = "\n".join(_section_input(section, directory) for section in section_paths)
    escaped_title = "".join(_TEX_ESCAPES.get(char, char) for char in title)
    lines = [
        line if line.lstrip().startswith("%") and not line.lstrip().startswith("%%SECTIONS%%")
        else line.replace("%%SECTIONS%%", inputs).replace("%%TITLE%%", escaped_title)
        for line in source.splitlines(keepends=True)
    ]
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="", dir=output.parent,
                                         prefix=f".{output.name}.", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write("".join(lines))
        os.replace(temporary, output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return output


def tex_engine() -> str | None:
    """Resolve an explicit engine, otherwise prefer the Chinese-capable XeLaTeX route."""
    override = os.environ.get("PHAROS_TEX_ENGINE")
    for candidate in ([override] if override else ["xelatex", "lualatex", "pdflatex", "tectonic"]):
        resolved = shutil.which(candidate)
        if resolved:
            return resolved
    return None


def _last_lines(*chunks: str | bytes | None) -> str:
    text = "\n".join(chunk.decode("utf-8", errors="replace") if isinstance(chunk, bytes)
                     else chunk or "" for chunk in chunks)
    return "\n".join(text.splitlines()[-20:])


def tex_compile(engine: str, cwd: Path, main: str, *, timeout: float = 180.0,
                source_directory: Path | None = None, recorder: bool = False) -> str | None:
    """Compile a source with a total time limit; return an error or ``None``.

    LaTeX engines receive two passes; other engines receive one. The limit covers
    both passes, so a slow engine cannot indefinitely block the caller.
    In an isolated job, cwd holds staged inputs and output. Native engines can
    read in the original source directory and direct all output to the job.
    """
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        return "TeX compile timeout must be a positive finite number."
    if not isinstance(main, str) or not main or main.startswith("-") or any(char in main for char in "\r\n\0"):
        return "TeX main must be a source filename."
    binary = Path(engine).stem.lower()
    is_latex = binary in {"pdflatex", "lualatex", "xelatex"}
    if recorder and not is_latex:
        return 'Formal Blueprint input auditing requires a recorder-capable LaTeX engine.'
    command = ([engine, "-interaction=nonstopmode", "-halt-on-error", "-no-shell-escape", main]
               if is_latex else [engine, main])
    if recorder:
        command.insert(1, '-recorder')
    run_directory = cwd
    environment = None
    if source_directory is not None:
        if is_latex or binary == "tectonic":
            output = str(Path(cwd).resolve())
            options = ["-output-directory=" + output] if is_latex else ["--outdir", output]
            command[1:1] = options
            run_directory = source_directory
        else:
            # Existing custom wrappers keep their single filename argument. TeX
            # can also find source-relative inputs beyond the literal snapshot.
            environment = os.environ.copy()
            environment["TEXINPUTS"] = os.pathsep.join((".", str(source_directory), environment.get("TEXINPUTS", "")))
    if is_latex and any(part.lower() == "miktex" for part in Path(engine).parts):
        command.insert(1, "--disable-installer")
    deadline = time.monotonic() + timeout
    for _ in range(2 if is_latex else 1):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return f"TeX compilation timed out after {timeout:g} seconds."
        try:
            process = subprocess.run(command, cwd=str(run_directory), env=environment, capture_output=True, text=True,
                                     encoding="utf-8", errors="replace", timeout=remaining)
        except subprocess.TimeoutExpired as exc:
            detail = _last_lines(exc.stdout, exc.stderr)
            return f"TeX compilation timed out after {timeout:g} seconds." + ("\n" + detail if detail else "")
        except OSError as exc:
            return f"Could not execute TeX engine: {exc}"
        if process.returncode != 0:
            return _last_lines(process.stdout, process.stderr) or f"TeX engine exited with code {process.returncode}."
    return None



def blueprint_web(web_entry: Path, output: Path, *, timeout: float = 180.0, graph_projection: dict | None = None) -> dict:
    """Run actual pinned Blueprint/plasTeX in its configured isolated Python.

    Graphviz's Windows wheel supplies layout/transitive reduction without
    modifying the global PATH. Only staged inputs may be passed here.
    """
    import json
    import sys
    python = os.environ.get('PHAROS_BLUEPRINT_PYTHON', sys.executable)
    code = r"""
import importlib.metadata as metadata
import json, sys
from pathlib import Path
from plasTeX.Config import defaultConfig
from plasTeX.client import collect_renderer_config
from plasTeX.Compile import run
versions={name: metadata.version(name) for name in ('leanblueprint','plasTeX','plastexdepgraph','pygraphviz')}
sys.path.insert(0,sys.argv[4])
from pharos.orchestration.paper import (configure_native_images, configure_blueprint_evidence,
    configure_blueprint_presentation, configure_static_dependency_page, execution_identity)
configure_native_images()
configure_blueprint_evidence()
configure_blueprint_presentation(Path(sys.argv[5]))
configure_static_dependency_page(Path(sys.argv[2]).parent)
external_audit=None
if sys.argv[3]:
    from pharos.orchestration.paper import configure_external_graph
    external_audit=configure_external_graph(Path(sys.argv[3]),Path(sys.argv[2]))
if versions['leanblueprint'] != '0.0.20':
    raise RuntimeError('Blueprint requires the pinned leanblueprint 0.0.20')
config=defaultConfig()
collect_renderer_config(config)
if Path('plastex.cfg').is_file():
    config.read('plastex.cfg')
config['general']['renderer']='HTML5'
config['general']['plugins']=['plastexdepgraph','leanblueprint']
config['files']['directory']=str(Path(sys.argv[2]).resolve())
import os
compiler_flags=' --disable-installer' if os.name=='nt' else ''
config['images']['vector-compiler']='latex'+compiler_flags+' -interaction=nonstopmode -halt-on-error -no-shell-escape'
config['images']['compiler']='pdflatex'+compiler_flags+' -interaction=nonstopmode -halt-on-error -no-shell-escape'
run(sys.argv[1],config)
if external_audit is not None:
    external_audit()
Path(sys.argv[2], 'build-environment.json').write_text(json.dumps(versions,sort_keys=True),encoding='utf-8')
Path(sys.argv[2], 'execution-identity.json').write_text(json.dumps(execution_identity(),ensure_ascii=False),encoding='utf-8')
"""
    output.mkdir(parents=True, exist_ok=True)
    frozen = Path(tempfile.mkdtemp(prefix='native-presentation-', dir=output.parent))
    frozen_hashes = presentation_files()
    program = Path(__file__).resolve().parents[2]
    for name in _PRESENTATION_FILES:
        target = frozen / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(program / _PRESENTATION / name, target)
    import hashlib
    if any(hashlib.sha256((frozen/name).read_bytes()).hexdigest()!=frozen_hashes[(_PRESENTATION/name).as_posix()]
           for name in _PRESENTATION_FILES):
        raise ValueError('Paper presentation changed while staging native resources')
    projection_path=None
    if graph_projection is not None:
        projection_path=output.parent/'external-graph-input.json'
        projection_path.write_bytes(json.dumps(graph_projection,ensure_ascii=False,sort_keys=True).encode('utf-8'))
    try:
        result = subprocess.run([python, '-X', 'utf8', '-c', code,
                                 Path(web_entry).name, str(output.resolve()),
                                 str(projection_path.resolve()) if projection_path else '',
                                 str(Path(__file__).resolve().parents[2]), str(frozen.resolve())],
                                cwd=Path(web_entry).parent, capture_output=True,
                                text=True, encoding='utf-8', errors='replace', timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError('Blueprint HTML build failed: ' + str(exc)) from exc
    if result.returncode:
        raise ValueError('Blueprint HTML build failed: ' + _last_lines(result.stdout, result.stderr))
    if not list(output.glob('*.html')) or not list(output.glob('dep_graph*.html')):
        raise ValueError('Blueprint did not produce actual HTML and a dependency graph')
    _annotate_evidence_pages(output)
    _verify_html_images(output)
    if frozen_hashes != presentation_files() or any(
            hashlib.sha256((frozen/name).read_bytes()).hexdigest()!=frozen_hashes[(_PRESENTATION/name).as_posix()]
            for name in _PRESENTATION_FILES):
        raise ValueError('Paper presentation changed during native rendering')
    return {'python': str(Path(python).resolve()),
            'renderer_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'presentation_resources':frozen_hashes,
            'native_execution_identity':json.loads((output/'execution-identity.json').read_text(encoding='utf-8')),
            'versions': json.loads((output / 'build-environment.json').read_text(encoding='utf-8')),
            'log': _last_lines(result.stdout, result.stderr),
            **({'external_graph':json.loads((output/'external-graph.json').read_text(encoding='utf-8'))}
               if graph_projection is not None else {})}



def _static_dependency_template(template):
    graph = '<div id="graph"></div>'
    script_start = '<script src="js/d3.min.js"></script>'
    script_end = "{% for js in config.html5.get('extra-js', []) %}"
    if any(template.count(part) != 1 for part in (graph, script_start, script_end)):
        raise ValueError('Dependency graph template lacks the native graph and script slots')
    template = template.replace(graph, '<div id="graph" style="overflow:auto">{{ graph.pharos_inline_svg(dot) }}</div>')
    template = template.replace(
        """<button class="dep-closebtn">{{ icon('cross') }}</button>""",
        '<button class="dep-closebtn" type="button" aria-label="关闭">×</button>')
    start, end = template.index(script_start), template.index(script_end)
    if start >= end:
        raise ValueError('Dependency graph template has invalid script order')
    return template[:start] + """
<script>
document.getElementById("graph").addEventListener("click", function (event) {
    const node = event.target.closest("g.node");
    const name = node && node.querySelector("title");
    const panel = name && document.getElementById(name.textContent.trim() + "_modal");
    if (!panel) return;
    event.preventDefault();
    document.querySelectorAll(".dep-modal-container").forEach(item => { item.style.display = "none"; });
    panel.style.display = "block";
    panel.querySelectorAll(".thm").forEach(item => { item.style.display = "block"; });
});
document.querySelectorAll(".dep-closebtn").forEach(button => {
    button.addEventListener("click", () => { button.closest(".dep-modal-container").style.display = "none"; });
});
document.getElementById("legend_title").addEventListener("click", function () {
    const list = document.querySelector("#Legend dl");
    list.hidden = !list.hidden;
});
</script>
""" + template[end:]


def configure_static_dependency_page(staging):
    """Lay out the native graph at build time so local files need no browser worker."""
    from hashlib import sha256
    import plastexdepgraph.Packages.depgraph as native
    from pygraphviz import AGraph

    def inline_svg(graph, dot):
        drawing = AGraph(string=dot)
        for node in graph.nodes:
            if drawing.has_node(node.id) and node.url:
                drawing.get_node(node.id).attr['URL'] = node.url
        svg = drawing.draw(format='svg', prog='dot').decode('utf-8')
        return svg[svg.index('<svg'):]

    native.DepGraph.pharos_inline_svg = inline_svg
    default = Path(native.__file__).parent.parent / 'templates/dep_graph.html'
    original = native.ProcessOptions

    def options(values, document):
        values = dict(values)
        source = Path(values.get('tpl', default))
        if not source.is_file():
            source = default
        template = _static_dependency_template(source.read_text(encoding='utf-8')).encode('utf-8')
        path = staging / ('dependency-template-' + sha256(template).hexdigest()[:16] + '.html')
        path.write_bytes(template)
        values['tpl'] = str(path)
        original(values, document)

    native.ProcessOptions = options


def _graph_digest(value):
    import hashlib,json
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode('utf-8')).hexdigest()


def external_graph_payload(snapshot,staged):
    """Pass only frozen data to the native renderer; no source-tree writes."""
    document=snapshot['blueprint'];projection=document['build_projection']
    if projection.get('unresolved_external'):
        raise ValueError('Unresolved external Blueprint targets cannot be rendered')
    if not projection.get('external_dependencies'): return None
    return {'schema_version':1,'document_id':document['document_id'],
        'document_revision':document['document_revision'],'staged_root':str(Path(staged).resolve()),
        'nodes':[{'node_id':n['node_id'],'label':n['label']} for n in document['nodes']],
        'primary_proof_ids':projection['primary_proof_ids'],
        'edges':projection['external_dependencies'],'targets':snapshot['external_targets']}


def configure_external_graph(payload_path,output):
    """Augment the real depgraph DOT, never the document's theorem tree."""
    import hashlib,html,json
    import plastexdepgraph.Packages.depgraph as native
    from urllib.parse import quote
    payload=json.loads(Path(payload_path).read_bytes());output=Path(output).resolve()
    if payload.get('schema_version')!=1: raise ValueError('Unsupported external graph projection')
    staged=Path(payload['staged_root']).resolve()
    targets={};card_nodes={}
    for item in payload['targets']:
        target=item['target'];ident=target['node_id'];key=hashlib.sha256(ident.encode('utf-8')).hexdigest()
        directory=output/'external'/key;directory.mkdir(parents=True,exist_ok=True)
        for source in item['files']:
            path=(staged/source['path']).resolve()
            if not path.is_relative_to(staged) or hashlib.sha256(path.read_bytes()).hexdigest()!=source['sha256']:
                raise ValueError('Frozen external source changed before HTML rendering')
            destination=directory/'sources'/source['path'];destination.parent.mkdir(parents=True,exist_ok=True)
            destination.write_bytes(path.read_bytes())
        title='外稿引用 · '+target['label']
        fields=''.join('<dt>'+html.escape(k)+'</dt><dd>'+html.escape(str(target[k]))+'</dd>'
            for k in ['document','document_id','document_revision','label','node_id'])
        source_link='sources/'+quote(item['source_file'],safe='/')
        page=('<!doctype html><html lang="zh"><meta charset="utf-8"><title>'+html.escape(title)+'</title>'
            '<style>body{max-width:65em;margin:2em auto;line-height:1.6}dd{overflow-wrap:anywhere}pre{white-space:pre-wrap}</style>'
            '<h1>'+html.escape(title)+'</h1><p>这是准确版本的外稿节点来源，不是本文新增定理，也不表示新的证明核验。这里只定位外稿节点，不展开外稿自己的依赖。</p>'
            '<dl>'+fields+'</dl><h2>冻结的节点原文</h2><pre>'+html.escape(item['source_tex'])+'</pre>'
            '<p><a href="'+source_link+'">查看冻结的完整源文件</a></p></html>')
        (directory/'index.html').write_bytes(page.encode('utf-8'))
        (directory/'node.json').write_bytes(json.dumps(item,ensure_ascii=False,sort_keys=True,indent=2).encode('utf-8'))
        graph_id='pharos_external_'+key;href='external/'+key+'/index.html'
        targets[ident]={'graph_id':graph_id,'href':href,'label':target['label'],
            'document_id':target['document_id'],'document_revision':target['document_revision']}
        card_nodes[ident]={'graph_id':graph_id,'href':href,'label':html.escape(target['label']),
            'document':html.escape(target['document']),'revision':target['document_revision']}
    labels={n['node_id']:n['label'] for n in payload['nodes']}
    expected={_graph_digest(edge) for edge in payload['edges']};seen=set();artifacts=[]
    upstream=Path(native.__file__).parent.parent/'templates/dep_graph.html'
    template=upstream.read_text(encoding='utf-8')
    anchor='<div id="statements">'
    if template.count(anchor)!=1: raise ValueError('Pinned native dependency template changed')
    fragment=r"""
{% for external in graph.pharos_external_nodes|default([]) %}
<div class="dep-modal-container" id="{{ external.graph_id }}_modal" data-reference-kind="external_reference"><div class="dep-modal-content">
<button class="dep-closebtn" type="button" aria-label="关闭">×</button><h2>外稿引用 · {{ external.label }}</h2>
<p>{{ external.document }} · {{ external.revision }}</p>
<a href="{{ external.href }}">打开冻结的外稿准确版本和原文</a>
</div></div>
{% endfor %}
"""
    template=template.replace(anchor,anchor+fragment)
    adapted=Path(payload_path).with_name('external-graph-template.html');adapted.write_bytes(template.encode('utf-8'))
    original_options=native.ProcessOptions
    def options(values,document):
        values=dict(values);values['tpl']=str(adapted);values['nonreducedgraph']=True
        original_options(values,document)
        document.userdata['dep_graph']['legend'].append(('Dashed boxes','准确版本的外稿引用；箭头标签区分陈述和证明阶段'))
    native.ProcessOptions=options
    original_dot=native.DepGraph.to_dot
    def to_dot(graph,shapes):
        dot=original_dot(graph,shapes);groups={};external_cards={}
        for edge in payload['edges']:
            if edge['source_node_id'] not in labels: raise ValueError('External edge has no source node')
            source=graph.document.context.labels.get(labels[edge['source_node_id']])
            if source not in graph.nodes: continue
            ident=edge['target']['node_id']
            if ident not in targets: raise ValueError('External edge target was not frozen')
            target=targets[ident];group=groups.setdefault((ident,source.id),[]);group.append(edge)
            external_cards[ident]=card_nodes[ident];seen.add(_graph_digest(edge))
        for (ident,source_id),edges in groups.items():
            target=targets[ident];external_id=target['graph_id']
            if external_id in {n.id for n in graph.nodes}:
                raise ValueError('External graph identity collides with a local node')
            dot.add_node(external_id,label='外稿: '+target['label']+'\n'+target['document_revision'][:12],
                shape='box',style='dashed',color='#506278',URL=target['href'],target='_self',
                pharos_kind='external_reference',pharos_target_node_id=ident)
            statements=sum(e['stage']=='statement' for e in edges);proofs=sum(e['stage']=='proof' for e in edges)
            caption=' / '.join(v for v in ['陈述' if statements else '',('证明('+str(proofs)+')') if proofs else ''] if v)
            dot.add_edge(external_id,source_id,label=caption,style='dashed' if not proofs else 'solid',
                tooltip=json.dumps(edges,ensure_ascii=False,sort_keys=True),
                pharos_stages=json.dumps([{'stage':e['stage'],'proof_id':e.get('proof_id')} for e in edges],sort_keys=True))
        graph.pharos_external_nodes=list(external_cards.values())
        key=hashlib.sha256(dot.to_string().encode('utf-8')).hexdigest()[:20]
        (output/('dependency-'+key+'.dot')).write_bytes(dot.to_string().encode('utf-8'))
        (output/('dependency-'+key+'.svg')).write_bytes(dot.draw(format='svg',prog='dot'))
        artifacts.append({'dot':'dependency-'+key+'.dot','svg':'dependency-'+key+'.svg'})
        return dot
    native.DepGraph.to_dot=to_dot
    def finish():
        if seen!=expected: raise ValueError('Native graph did not project every external dependency')
        report={'schema_version':1,'document_id':payload['document_id'],'document_revision':payload['document_revision'],
            'edges':payload['edges'],'targets':list(targets.values()),'artifacts':artifacts,
            'scope':'Real plastexdepgraph local DOT plus explicit external reference nodes; all external statement/proof phases retained; no fake local theorem.',
            'renderer_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'native_template_sha256':hashlib.sha256(upstream.read_bytes()).hexdigest(),
            'adapted_template_sha256':hashlib.sha256(_static_dependency_template(template).encode('utf-8')).hexdigest()}
        (output/'external-graph.json').write_bytes(json.dumps(report,ensure_ascii=False,sort_keys=True,indent=2).encode('utf-8'))
    return finish



def _verify_html_images(output):
    from html.parser import HTMLParser
    from urllib.parse import unquote,urlsplit
    class Images(HTMLParser):
        def handle_starttag(self,tag,attrs):
            if tag=='img': self.sources.extend(v for k,v in attrs if k=='src' and v)
    for page in Path(output).glob('*.html'):
        parser=Images();parser.sources=[];parser.feed(page.read_text(encoding='utf-8'))
        for source in parser.sources:
            url=urlsplit(source)
            if url.scheme or url.netloc: continue
            path=(page.parent/unquote(url.path)).resolve()
            if not path.is_relative_to(Path(output).resolve()) or not path.is_file() or not path.stat().st_size:
                raise ValueError('Native Blueprint HTML has a missing local image: '+source)



def configure_native_images():
    """Preserve native xcolor declarations in real TikZ image preambles."""
    from plasTeX.Imagers import Imager
    original=Imager.writePreamble
    def write_preamble(imager,document):
        original(imager,document)
        # plasTeX deliberately omits definecolor from source for MathJax.
        # Native TikZ compilation still needs those exact parsed definitions.
        for command in document.preamble.getElementsByTagName('definecolor'):
            a=command.attributes
            if all(k in a for k in ['name','model','color']):
                imager.source.write(r'\definecolor{'+str(a['name'])+'}{'+str(a['model'])+'}{'+str(a['color'])+'}\n')
    Imager.writePreamble=write_preamble



def configure_blueprint_evidence():
    """Keep upstream author colors, while removing invented evidence claims."""
    from jinja2 import Template
    import leanblueprint.Packages.blueprint as blueprint
    blueprint.CHECKMARK_TPL=Template("""
    {% if obj.userdata.leanok and ('proved_by' not in obj.userdata or obj.userdata.proved_by.userdata.leanok) %}
    <span class="pharos-author-mark" title="来源是作者在TeX中的leanok/mathlibok登记，不是Pharos保存的Lean核验记录">作者标记：完成</span>
    {% endif %}
    """)
    blueprint.LEAN_DECLS_TPL=Template("""
    {% if obj.userdata.leandecls %}
    <button class="modal lean">Lean 名称候选</button>
    {% call modal('作者登记的候选名称；尚未解析或核验') %}
      <p>下列名称来自原稿登记。链接仅作文档搜索，不保证名称存在、属于Mathlib或已有内核证明。</p>
      <ul class="uses">{% for lean,url in obj.userdata.lean_urls %}
      <li><a href="{{ url }}" class="lean_decl pharos-candidate-search" title="仅文档搜索；不是已解析声明或核验结果">候选搜索：{{ lean }}</a></li>
      {% endfor %}</ul>
    {% endcall %}
    {% endif %}
    """)
    blueprint.LEAN_LINKS_TPL=Template("""
    {% if thm.userdata['lean_urls'] %}
    <div class="pharos-candidate-links"><span>作者登记的 Lean 名称候选：</span>
    {% for name,url in thm.userdata['lean_urls'] %}
      <a class="lean_link lean_decl pharos-candidate-search" href="{{ url }}" title="仅文档搜索；尚未核对存在性、归属库或内核证据">候选搜索：{{ name }}</a>
    {% endfor %}</div>
    {% endif %}
    """)
    original=blueprint.ProcessOptions
    def options(values,document):
        original(values,document)
        def legend():
            data=document.userdata['dep_graph'];colors=data['colors']
            old_phrases=('formalized','this is in Mathlib','all prerequisites are done')
            data['legend']=[(key,value) for key,value in data['legend']
                            if not any(word in str(value) for word in old_phrases)]
            descriptions=[
                ('can_state','border','按作者登记汇总：陈述的前置标记齐备，可开始尝试形式化；没有核验前置结果'),
                ('not_ready','border','作者标记：此节点暂未准备好；不是内核判定'),
                ('can_state','background','按作者登记汇总：证明的前置标记齐备；不保证依赖已有真实证明'),
                ('stated','border','作者以 leanok 登记陈述完成；本页未据此解析或核验'),
                ('proved','background','作者为所选证明登记完成；不是 Lean 内核核验结果'),
                ('fully_proved','background','上游按作者标记汇总当前节点与祖先；不表示祖先已通过内核'),
                ('mathlib','border','作者以 mathlibok 登记“库中已有”；本页尚未核对存在性或归属库'),
            ]
            for key,part,description in descriptions:
                data['legend'].append((str(colors[key][1])+' '+part,description))
            document.userdata['pharos_evidence_display']={'author_marks':'source declarations and upstream summaries',
                'name_resolution':'not queried by renderer','kernel_verification':'no receipts consumed by renderer'}
        document.addPostParseCallbacks(170,legend)
    blueprint.ProcessOptions=options


def _annotate_evidence_pages(output):
    """Readers see the scope on every ordinary, graph, and external page."""
    banner=('<aside class="pharos-evidence-status" role="note" style="padding:.7em;border:1px solid #ccd3da;margin:.7em 0">'
        '<strong>状态来源</strong><br>作者登记：颜色和“完成”标记来自原稿及上游汇总。'
        '<br>名称解析（核对名称是否真实存在及归属）：此渲染器未查询；“候选搜索”不证明名称存在或属于 Mathlib。'
        '<br>Lean 内核（最终检查形式证明的程序）：此渲染器未读取真实核验回执，未报告内核通过。'
        '实际证据须按对应数学条目、版本和核验记录另行查阅。</aside>')
    for path in Path(output).rglob('*.html'):
        text=path.read_text(encoding='utf-8')
        if 'class="pharos-evidence-status"' in text: continue
        match=re.search(r'<body\b[^>]*>',text,re.I)
        if match: text=text[:match.end()]+banner+text[match.end():]
        else: text=banner+text
        path.write_bytes(text.encode('utf-8'))
