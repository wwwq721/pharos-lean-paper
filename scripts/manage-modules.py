"""Inspect and replace Pharos program modules offline. No research API calls."""
from __future__ import annotations

import argparse
import ast
from contextlib import contextmanager, nullcontext
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import tempfile


CONTROL = ".pharos-modules"
MANAGER = "manage-modules.py"
MANAGER_PROTOCOL = 1
GUIDE_FILES = {"skill.md", "modify.md", "AGENTS.md", "OPERATOR.md", "README.md", ".agents/skills/initialize/SKILL.md",
               ".agents/skills/operate/SKILL.md"}
PLATFORM_SCRIPTS = {"scripts/install-windows.py", "scripts/publish-data.py"}
BLUEPRINT_RESOURCES = {"agents/resources/default-style/plastex.cfg",
                       "agents/resources/default-style/blueprint.sty",
                       "agents/resources/default-style/pharos-mathboxes.css",
                       "agents/resources/default-style/native-templates/pharos.jinja2s",
                       "agents/resources/writing-blueprint/Writing-the-blueprint.html"}
TREES = ("pharos", "agents", "docs", ".agents/skills")
ID = re.compile(r"[a-z][a-z0-9_]*\Z")
HASH = re.compile(r"[a-f0-9]{64}\Z")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                       allow_nan=False) + "\n").encode("utf-8")


def read_json(path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Duplicate JSON key: {key}")
            result[key] = value
        return result
    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)


def no_link(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f"Refusing a link or reparse point: {path}")


def inside(root, relative):
    # Also reject Windows alternate streams, device names and ambiguous aliases.
    parts = relative.split("/")
    for part in parts:
        if (not part or part in (".", "..") or part.endswith((" ", ".")) or
            re.search(r'[<>:"|?*\\\x00-\x1f]', part) or
            re.fullmatch(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", part)):
            raise ValueError(f"Invalid relative file: {relative!r}")
    path = root
    for part in parts:
        path = path / part
        no_link(path)
    return path


def human_guide(name):
    return name in GUIDE_FILES or bool(re.fullmatch(r"docs/[^/]+\.md", name))


def managed(name):
    p = PurePosixPath(name)
    protected = {"tests", "__pycache__", ".pytest_cache", ".git", "runtime", "history", "credentials", "secrets"}
    if any(part.casefold() in protected for part in p.parts):
        return False
    if name in PLATFORM_SCRIPTS or human_guide(name) or name in BLUEPRINT_RESOURCES:
        return True
    if p.parts[0] == "pharos":
        return (p.suffix in {".py", ".lean", ".css"} and p.name != "conftest.py" or
                name.startswith("pharos/knowledge/definitions/") and p.suffix == ".json")
    return (len(p.parts) > 2 and p.parts[0] == "agents" and p.parts[1] in {"skills", "contracts", "resources"}
            and p.suffix in {"", ".md", ".tex"})


def inventory(root):
    files = {}
    def add(path):
        relative = path.relative_to(root).as_posix()
        if not managed(relative):
            raise ValueError(f"Unrecognized file in a program directory: {relative}")
        inside(root, relative)
        if not path.is_file():
            raise ValueError(f"Expected a regular program file: {relative}")
        files[relative] = digest(path.read_bytes())
    for name in sorted(GUIDE_FILES | PLATFORM_SCRIPTS):
        path = inside(root, name)
        if path.exists():
            add(path)
    for name in TREES:
        base = inside(root, name)
        if not base.exists():
            continue
        def walk_error(exc):
            raise exc
        for directory, children, names in os.walk(base, onerror=walk_error):
            current = Path(directory)
            children[:] = [n for n in children if n not in {"tests", "__pycache__", ".pytest_cache"}]
            if current == root / "docs":
                children[:] = [n for n in children if n != "assets"]
            for child in children:
                no_link(current / child)
            for item in names:
                if item in {"conftest.py", ".publish.lock"}:
                    continue
                add(current / item)
    return files


def file_map(modules):
    result = {}
    for name, module in modules.items():
        for path, sha in module["files"].items():
            if path in result:
                raise ValueError(f"Overlapping file ownership: {name}, {path}")
            result[path] = sha
    return result


def module_record(spec, files, known):
    return {"spec": spec, "files": files, "known": known,
            "version": digest(encoded({"known": known, "spec": spec, "files": files}))}


def changes(before, after):
    return [{"path": path, "before": before.get(path), "after": after.get(path)}
            for path in sorted(before.keys() | after.keys()) if before.get(path) != after.get(path)]


def catalog(source):
    document = read_json(inside(source, "modules.json"))
    if document.get("schema") != 1 or not isinstance(document.get("modules"), dict):
        raise ValueError("Expected modules.json schema 1")
    specs = document["modules"]
    observed = inventory(source)
    result, owners = {}, {}
    for name, spec in specs.items():
        if not ID.fullmatch(name) or type(spec.get("interface")) is not int or spec["interface"] < 1:
            raise ValueError(f"Invalid module name or interface: {name}")
        if not isinstance(spec.get("files"), list) or not spec["files"]:
            raise ValueError(f"Missing files declaration: {name}")
        for key in ("requires", "optional_requires"):
            requirements = spec.get(key, {})
            if not isinstance(requirements, dict) or any(
                    not ID.fullmatch(dep) or type(v) is not int or v < 1 for dep, v in requirements.items()):
                raise ValueError(f"Invalid {key}: {name}")
        if not isinstance(spec.get("imports"), list) or any(
                not isinstance(n, str) or not all(p.isidentifier() for p in n.split("."))
                for n in spec["imports"]):
            raise ValueError(f"Invalid import probes: {name}")
        files = {}
        for path in spec["files"]:
            inside(source, path)
            if not managed(path) or path.casefold() in owners:
                raise ValueError(f"Disallowed or duplicate ownership: {name}, {path}")
            if path not in observed:
                raise ValueError(f"Source file missing: {name}, {path}")
            owners[path.casefold()] = name
            files[path] = observed[path]
        result[name] = module_record(spec, files, True)
    extra = sorted(observed.keys() - file_map(result).keys())
    if extra:
        raise ValueError(f"Program files without an owner: {extra}")
    validate_dependencies(result, allow_legacy=False)
    return result


def validate_dependencies(modules, *, allow_legacy):
    issues = []
    for name, record in modules.items():
        if not record["known"]:
            if not allow_legacy:
                issues.append(f"{name}: unclassified legacy module must be migrated")
            continue
        spec = record["spec"]
        for kind in ("requires", "optional_requires"):
            for dependency, expected in spec.get(kind, {}).items():
                other = modules.get(dependency)
                if other is None and kind == "optional_requires":
                    continue
                if allow_legacy and other is not None and not other["known"]:
                    continue
                if other is None or not other["known"] or other["spec"]["interface"] != expected:
                    issues.append(f"{name} {kind} {dependency} interface {expected}")
    if issues:
        raise ValueError("Incompatible module combination: " + ", ".join(issues))


def install_root(path):
    no_link(path)
    root = path.resolve(strict=True)
    if not inside(root, "pharos/__init__.py").is_file():
        raise ValueError("Target is not an existing Pharos installation")
    config = inside(root, "config/pharos.json")
    if config.is_file():
        values = read_json(config)
        for key in ("data_root", "runtime_root", "output_root", "projects_root"):
            if not values.get(key):
                continue
            protected = (root / values[key]).resolve()
            for relative in (*TREES, *GUIDE_FILES, CONTROL):
                place = (root / relative).resolve()
                if place.is_relative_to(protected) or protected.is_relative_to(place):
                    raise ValueError(f"Configured {key} overlaps a program directory")
    return root


def python_for(root):
    name = "runtime/venv/Scripts/python.exe" if os.name == "nt" else "runtime/venv/bin/python"
    python = root / name
    if not python.is_file():
        raise ValueError("The target's runtime/venv interpreter is missing")
    return python


PROBE = """
import importlib, importlib.metadata as meta, importlib.util, json, pathlib, sys
sys._pharos_readonly_release_probe = True
root = pathlib.Path(sys.argv[1])
specs = json.load(sys.stdin)
sys._pharos_release_probe_specs = specs
names = sorted({n for s in specs.values() for n in s['imports']})
try:
    if pathlib.Path(sys.prefix).resolve() != (root / 'runtime/venv').resolve():
        raise ValueError('incorrect virtual environment')
    distributions = meta.packages_distributions()
    found = {}
    for name in dict.fromkeys(['pharos', *names]):
        # Initial adoption only locates the previously unknown package; never
        # execute an unreviewed old __init__ merely to produce a read-only audit.
        path = (importlib.util.find_spec(name).origin if not specs else
                getattr(importlib.import_module(name), '__file__', None))
        origin = pathlib.Path(path).resolve() if path else None
        top = name.split('.')[0]
        if top == 'pharos':
            base = root.joinpath(*name.split('.'))
            if origin not in (base.with_suffix('.py'), base / '__init__.py'):
                raise ValueError('Pharos import resolved outside the selected installation: ' + name)
        found[name] = {'origin': str(origin) if origin else None,
                       'distributions': {d: meta.version(d) for d in distributions.get(top, [])}}
    contracts = {}
    if 'pharos/resources.py' in specs.get('platform', {}).get('files', ()):
        from pharos.resources import validate_release
        name = 'pharos.resources.validate_release'
        contracts = validate_release(root, specs)
    smoke = []
    if {'service', 'fact_store', 'knowledge_query', 'knowledge_rules'} <= specs.keys():
        from pharos.service import ResearchService
        from pharos.core import FactGraph
        name = 'ResearchService: isolated fact round-trip'
        scratch = (pathlib.Path.cwd() / 'probe-data').resolve()
        service = ResearchService(scratch, config={'data_root': str(scratch), 'model_api': {}})
        caps = service.capabilities()
        if caps['api_version'] != '2' or pathlib.Path(caps['data_root']).resolve() != scratch:
            raise ValueError('Incorrect API or data root')
        fid = FactGraph(scratch).add(author='installation probe', statement='Isolated installation fixture',
                                     proof='Software fixture for field and version readback')
        value = service.call('fact_get', {'fact_id': fid, 'fields': ['statement', 'proof']}, role='reader')
        if value != {'statement': 'Isolated installation fixture', 'proof': 'Software fixture for field and version readback'}:
            raise ValueError('Fixture fact readback failed')
        smoke = ['API v2/data_root', 'fact_store.add → reader fact_get(statement,proof)']
    print(json.dumps({'python': sys.executable, 'imports': found, 'contracts': contracts, 'smoke': smoke}, ensure_ascii=True))
except Exception as error:
    print(json.dumps({'failure': type(error).__name__, 'module': locals().get('name', 'pharos'),
                      'missing': getattr(error, 'name', None),
                      'reason': str(error) if locals().get('name') == 'pharos.resources.validate_release'
                                          and isinstance(error, ValueError) else None}, ensure_ascii=True))
    sys.exit(1)
"""


def probe(root, modules=None):
    specs = {name: m["spec"] for name, m in (modules or {}).items() if m["known"]}
    with tempfile.TemporaryDirectory() as scratch:
        proc = subprocess.run([str(python_for(root)), "-I", "-B", "-X", f"pycache_prefix={scratch}",
                               "-c", PROBE, str(root)], cwd=scratch, timeout=90,
                              input=json.dumps(specs, ensure_ascii=True).encode("ascii"),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        outcome = json.loads(proc.stdout.decode("utf-8"))
    except (UnicodeError, ValueError):
        raise ValueError("The target venv failed the isolated import probe") from None
    if proc.returncode or "failure" in outcome:
        raise ValueError(f"Target venv import probe failed: {outcome.get('failure')}, "
                         f"{outcome.get('module')}, {outcome.get('reason') or outcome.get('missing')}")
    return outcome


def check_program_lease(target):
    # This process owns the exclusive lease. A normal import in another Python
    # process must be blocked before it can load any business modules.
    check = """
try:
    import pharos
except ValueError as error:
    if 'program.lock' in str(error):
        raise SystemExit(0)
raise SystemExit(1)
"""
    with tempfile.TemporaryDirectory() as scratch:
        child = subprocess.run([python_for(target), "-I", "-B", "-X", f"pycache_prefix={scratch}", "-c", check],
                               cwd=scratch, capture_output=True, timeout=20)
    if child.returncode:
        raise ValueError("New Python processes did not enforce the installed program lease")


def audit(source, target):
    incoming = catalog(source)
    observed = inventory(target)
    extra = sorted(observed.keys() - file_map(incoming).keys())
    records = {}
    for name, item in incoming.items():
        present = {p: observed[p] for p in item["files"] if p in observed}
        if present:
            records[name] = module_record(item["spec"], present, present == item["files"])
    return {"schema": 1, "target": str(target), "manager": digest(Path(__file__).read_bytes()),
            "source_versions": {k: v["version"] for k, v in incoming.items()},
            "modules": records, "unowned": extra, "probe": probe(target),
            "changes": changes(observed, file_map(incoming))}


def write_atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".pharos-write-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def put_object(control, sha, data):
    if not HASH.fullmatch(sha) or digest(data) != sha:
        raise ValueError("Staged bytes differ from the reviewed fingerprint")
    path = inside(control, f"objects/{sha}")
    if path.exists():
        if digest(path.read_bytes()) != sha:
            raise ValueError(f"Damaged saved program object: {sha}")
    else:
        write_atomic(path, data)


def reviewed_baseline(source, target, baseline, expected=None):
    raw = baseline.read_bytes()
    sha = digest(raw)
    if expected is not None and sha != expected:
        raise ValueError("The baseline file does not match its reviewed SHA-256")
    before = audit(source, target)
    if read_json(baseline) != before or before["unowned"]:
        raise ValueError("Unknown installed files or the source, target, manager or probe changed since audit")
    return raw, {"schema": 1, "target": str(target), "head": sha, "baseline": sha,
                 "lease_required_at_last_switch": False, "manager": before["manager"],
                 "modules": before["modules"]}



# This bootstrap dependency travels inside every immutable manager revision.
READER_ACCESS = r"""
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Target,
    [ValidateSet('Plan','Apply','Rollback','Bootstrap')][string]$Action = 'Plan',
    [string]$PlanFile, [string]$Expect, [string]$Staging
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
Import-Module -Name (Join-Path $PSHOME 'Modules/Microsoft.PowerShell.Security/Microsoft.PowerShell.Security.psd1') -ErrorAction Stop
$targetDir = (Resolve-Path -LiteralPath $Target).Path
$controlDir = Join-Path $targetDir '.pharos-modules'
if ($Action -eq 'Bootstrap') {
    $controlDir = (Resolve-Path -LiteralPath $Staging).Path
    $parentDir = [IO.Directory]::GetParent($controlDir)
    if ([IO.Path]::GetFileName($controlDir) -ne '.pharos-modules' -or
        $parentDir.Parent.FullName -ne $targetDir -or $parentDir.Name -notlike '.pharos-bootstrap-*') {
        throw 'Unexpected bootstrap staging path.'
    }
}
$rootItem = Get-Item -LiteralPath $controlDir -Force
$privateDir = Join-Path $controlDir 'objects'
$access = [Security.AccessControl.AccessControlSections]::Access
$identity = [Security.Principal.SecurityIdentifier]
$rx = [int][Security.AccessControl.FileSystemRights]::ReadAndExecute
$allow = [Security.AccessControl.AccessControlType]::Allow
$inherit = [Security.AccessControl.InheritanceFlags]'ContainerInherit,ObjectInherit'
$propagate = [Security.AccessControl.PropagationFlags]::None
$ignoredInheritance = [Security.AccessControl.PropagationFlags]::InheritOnly

function Check-Ordinary($Item) {
    if ($Item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Registry reparse point: $($Item.Name)" }
}
Check-Ordinary $rootItem
$children = @(Get-ChildItem -LiteralPath $controlDir -Force)
$permitted = 'objects','receipts','managers','manage-modules.py','state.json','baseline.json','program.lock','writer.lock','active-manager.json'
foreach ($item in $children) {
    Check-Ordinary $item
    if ($item.Name -notin $permitted) { throw "Unexpected registry entry: $($item.Name)" }
    if ($item.Name -in 'receipts','managers') {
        foreach ($child in Get-ChildItem -LiteralPath $item.FullName -Force) {
            Check-Ordinary $child
            if ($child.PSIsContainer -or $child.Name -notmatch '^[0-9a-f]{64}\.(json|py)$') {
                throw 'Unexpected registry metadata entry.'
            }
        }
    }
}
$relativeState = Join-Path $controlDir 'state.json'
$state = Get-Content -Raw -LiteralPath $relativeState -Encoding UTF8 | ConvertFrom-Json
if ($state.schema -ne 1 -or $state.target -ne $targetDir) { throw 'Registry target identity mismatch.' }
if (-not (Test-Path -LiteralPath $privateDir -PathType Container)) { throw 'Missing private program backup store.' }

function Sddl($Acl) { return $Acl.GetSecurityDescriptorSddlForm($access) }
function DescriptorHash([string]$Descriptor) {
    $hash = [Security.Cryptography.SHA256]::Create()
    try { return ([BitConverter]::ToString($hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($Descriptor)))).Replace('-','').ToLowerInvariant() }
    finally { $hash.Dispose() }
}
function EffectiveDacl([string]$Descriptor) {
    $acl = [Security.AccessControl.DirectorySecurity]::new()
    $acl.SetSecurityDescriptorSddlForm($Descriptor, $access)
    $rules = foreach ($r in $acl.GetAccessRules($true,$true,$identity)) {
        # Windows may set the auto-inherited bookkeeping flag on persistence
        # and converts inherited ACEs to explicit ACEs in a protected DACL.
        $inherited = $r.IsInherited -and -not $acl.AreAccessRulesProtected
        "$($r.AccessControlType)|$($r.IdentityReference.Value)|$([int]$r.FileSystemRights)|$([int]$r.InheritanceFlags)|$([int]$r.PropagationFlags)|$inherited"
    }
    return [string]$acl.AreAccessRulesProtected + ';' + (($rules | Sort-Object) -join ';')
}
function Set-AccessOnly([string]$Path, [string]$Descriptor) {
    # A fresh descriptor marks only the discretionary ACL as modified. The
    # PowerShell Set-Acl provider may also request audit/security privileges.
    $acl = [Security.AccessControl.DirectorySecurity]::new()
    $acl.SetSecurityDescriptorSddlForm($Descriptor, $access)
    if ($PSVersionTable.PSEdition -eq 'Core') {
        [IO.FileSystemAclExtensions]::SetAccessControl([IO.DirectoryInfo]::new($Path), $acl)
    } else {
        [IO.Directory]::SetAccessControl($Path, $acl)
    }
}
function Make-Plan {
    $public = Get-Acl -LiteralPath $controlDir
    $backup = Get-Acl -LiteralPath $privateDir
    $beforePublic = Sddl $public
    $beforeBackup = Sddl $backup
    $public.SetAccessRuleProtection($true,$true)
    $backup.SetAccessRuleProtection($true, $true)
    $reference = Join-Path $targetDir 'pharos\__init__.py'
    $program = Get-Acl -LiteralPath $reference
    $readers = @()
    foreach ($rule in $program.GetAccessRules($true,$true,$identity)) {
        if ($rule.PropagationFlags -band $ignoredInheritance) { continue }
        $rights = ([int]$rule.FileSystemRights) -band $rx
        if (-not ($rights -band [int][Security.AccessControl.FileSystemRights]::ReadData)) { continue }
        if ($rule.AccessControlType -ne $allow) { throw 'Program reference has an explicit read denial; inspect the ACL.' }
        $sid = $rule.IdentityReference
        $exists = @($public.GetAccessRules($true,$true,$identity) | Where-Object {
            $_.IdentityReference -eq $sid -and $_.AccessControlType -eq $allow -and
            (([int]$_.FileSystemRights -band $rights) -eq $rights) -and
            (($_.InheritanceFlags -band $inherit) -eq $inherit)
        })
        if ($exists.Count) { continue }
        $readRule = [Security.AccessControl.FileSystemAccessRule]::new(
            $sid, [Security.AccessControl.FileSystemRights]$rights, $inherit, $propagate, $allow)
        $public.AddAccessRule($readRule)
        $readers += [ordered]@{sid=$sid.Value; rights=[int]$readRule.FileSystemRights}
    }
    $afterPublic = Sddl $public
    $afterBackup = Sddl $backup
    return [ordered]@{schema=1; registry=$controlDir; reference=$reference; head=$state.head;
        added_read_rights=$readers; before_registry=$beforePublic; after_registry=$afterPublic;
        before_objects=$beforeBackup; after_objects=$afterBackup; dacl_sha256=[ordered]@{
            before_registry=(DescriptorHash (EffectiveDacl $beforePublic)); after_registry=(DescriptorHash (EffectiveDacl $afterPublic));
            before_objects=(DescriptorHash (EffectiveDacl $beforeBackup)); after_objects=(DescriptorHash (EffectiveDacl $afterBackup))}}
}

function Switch-Access($Plan, [bool]$Revert) {
    $oldRoot = if ($Revert) { $Plan.after_registry } else { $Plan.before_registry }
    $newRoot = if ($Revert) { $Plan.before_registry } else { $Plan.after_registry }
    $oldObjects = if ($Revert) { $Plan.after_objects } else { $Plan.before_objects }
    $newObjects = if ($Revert) { $Plan.before_objects } else { $Plan.after_objects }
    $currentRoot = Sddl (Get-Acl -LiteralPath $controlDir)
    $currentObjects = Sddl (Get-Acl -LiteralPath $privateDir)
    if ((EffectiveDacl $currentRoot) -notin @((EffectiveDacl $oldRoot),(EffectiveDacl $newRoot)) -or
        (EffectiveDacl $currentObjects) -notin @((EffectiveDacl $oldObjects),(EffectiveDacl $newObjects))) {
        throw 'An unreviewed registry permission has changed.'
    }
    # Keep old program bytes private at every intermediate step, even after an interruption.
    if ($Revert) {
        if ($currentRoot -ne $newRoot) { Set-AccessOnly $controlDir $newRoot }
        Set-AccessOnly $privateDir $newObjects
    } else {
        if ($currentObjects -ne $newObjects) { Set-AccessOnly $privateDir $newObjects }
        Set-AccessOnly $controlDir $newRoot
    }
    if ((EffectiveDacl (Sddl (Get-Acl -LiteralPath $controlDir))) -ne (EffectiveDacl $newRoot) -or
        (EffectiveDacl (Sddl (Get-Acl -LiteralPath $privateDir))) -ne (EffectiveDacl $newObjects)) {
        throw 'Registry permissions differ after applying the reviewed ACL.'
    }
}

if ($Action -eq 'Plan') {
    $proposed = Make-Plan
    $json = $proposed | ConvertTo-Json -Depth 5
    if ($PlanFile) {
        if (Test-Path -LiteralPath $PlanFile) { throw 'Choose a new ACL review file.' }
        $planPath = [IO.Path]::GetFullPath($PlanFile)
        if ($planPath.StartsWith($targetDir+'\', [StringComparison]::OrdinalIgnoreCase)) { throw 'Keep the review outside the installation.' }
        [IO.File]::WriteAllText($planPath,$json,[Text.UTF8Encoding]::new($false))
        [ordered]@{plan=$planPath; sha256=(Get-FileHash -LiteralPath $planPath).Hash.ToLowerInvariant();
                   added_read_rights=$proposed.added_read_rights} | ConvertTo-Json -Depth 5
    } else { $json }
    exit 0
}
if ($Action -eq 'Bootstrap') {
    Switch-Access (Make-Plan) $false
    exit 0
}
if (-not $PlanFile -or (Get-FileHash -LiteralPath $PlanFile).Hash.ToLowerInvariant() -cne $Expect) {
    throw 'The ACL plan does not match its reviewed SHA-256.'
}
$approved = Get-Content -Raw -Encoding UTF8 -LiteralPath $PlanFile | ConvertFrom-Json
if ($approved.schema -ne 1 -or $approved.registry -ne $controlDir -or $approved.head -ne $state.head) {
    throw 'The ACL plan does not match this registry and release.'
}
$writer = [IO.File]::Open((Join-Path $controlDir 'writer.lock'),'Open','Read','None')
try {
    Switch-Access $approved ($Action -eq 'Rollback')
} finally { $writer.Dispose() }
[ordered]@{action=$Action; registry=$controlDir; head=$state.head; objects=$privateDir} | ConvertTo-Json
"""


def reader_access(target, action, *, plan_file=None, expected=None, staging=None):
    if os.name != "nt":
        raise ValueError("Reader ACL repair is for Windows installations")
    with tempfile.TemporaryDirectory(prefix="pharos-reader-") as work:
        helper = Path(work) / "reader-access.ps1"
        helper.write_text(READER_ACCESS, encoding="utf-8-sig")
        shell = shutil.which("pwsh") or "powershell"
        command = [shell, "-NoProfile", "-NonInteractive", "-File", str(helper),
                   "-Action", action, "-Target", str(target)]
        for option, value in (("-PlanFile", plan_file), ("-Expect", expected), ("-Staging", staging)):
            if value is not None:
                command.extend([option, str(value)])
        proc = subprocess.run(command, capture_output=True, timeout=60)
    if proc.returncode:
        reason = proc.stderr.decode("utf-8", errors="replace").splitlines()
        raise ValueError("Registry ACL operation failed: " + (" ".join(reason[:8]) if reason else str(proc.returncode)))
    return json.loads(proc.stdout.decode("utf-8-sig")) if proc.stdout.strip() else {}


def bootstrap(source, target, baseline, expected):
    raw, state = reviewed_baseline(source, target, baseline, expected)
    control = inside(target, CONTROL)
    if control.exists():
        raise ValueError("This installation already has a module registry")
    with tempfile.TemporaryDirectory(prefix=".pharos-bootstrap-", dir=target) as work:
        staging = Path(work) / CONTROL
        staging.mkdir()
        for relative, sha in file_map(state["modules"]).items():
            put_object(staging, sha, inside(target, relative).read_bytes())
        write_atomic(staging / MANAGER, Path(__file__).read_bytes())
        write_atomic(staging / "baseline.json", raw)
        write_atomic(staging / "state.json", encoded(state))
        for name in ("program.lock", "writer.lock"):
            (staging / name).write_bytes(b"0")
        if os.name == "nt":
            reader_access(target, "Bootstrap", staging=staging)
        if inventory(target) != file_map(state["modules"]):
            raise ValueError("Installed files changed during baseline backup")
        staging.rename(control)
    return {"head": expected, "manager": str(control / MANAGER),
            "legacy": sorted(k for k, v in state["modules"].items() if not v["known"])}


@contextmanager
def lock(path, *, shared=False):
    """A read lease is shared by service processes; the OS drops it on exit."""
    no_link(path)
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        open_file = kernel.CreateFileW
        open_file.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                              wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
        open_file.restype = wintypes.HANDLE
        handle = open_file(str(path), 0x80000000, 1 if shared else 0, None, 3, 0, None)
        if handle == ctypes.c_void_p(-1).value:
            raise ValueError(f"Program is in use, maintenance is active or lock access failed: {path.name}")
        try:
            yield
        finally:
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel.CloseHandle(handle)
    else:
        import fcntl
        with path.open("rb") as file:
            try:
                fcntl.flock(file, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError(f"Program is in use or maintenance is active: {path.name}") from None
            yield


def active_manager(control, original):
    initial = inside(control, MANAGER)
    if digest(initial.read_bytes()) != original:
        raise ValueError("The bootstrap manager has changed")
    pointer = inside(control, "active-manager.json")
    if not pointer.exists():
        return initial, original
    selected = read_json(pointer)
    sha = selected.get("sha256", "")
    if selected.get("protocol") != MANAGER_PROTOCOL or not HASH.fullmatch(sha):
        raise ValueError("Unsupported or damaged manager selection")
    path = initial if sha == original else inside(control, f"managers/{sha}.py")
    if digest(path.read_bytes()) != sha:
        raise ValueError("The selected module manager differs from its pinned SHA-256")
    return path, sha


def current(target, *, check_caller=True):
    control = inside(target, CONTROL)
    state = read_json(inside(control, "state.json"))
    _, selected = active_manager(control, state["manager"])
    if (state.get("schema") != 1 or state.get("target") != str(target) or
        check_caller and digest(Path(__file__).read_bytes()) != selected):
        raise ValueError("Installation identity or bootstrap manager differs from its recorded version")
    for name, item in state["modules"].items():
        if module_record(item["spec"], item["files"], item["known"]) != item:
            raise ValueError(f"Invalid installed version record: {name}")
    if not HASH.fullmatch(state["head"]) or not HASH.fullmatch(state["baseline"]):
        raise ValueError("Invalid release identifier in the registry")
    if state["head"] == state["baseline"]:
        baseline = inside(control, "baseline.json")
        if digest(baseline.read_bytes()) != state["baseline"] or read_json(baseline)["modules"] != state["modules"]:
            raise ValueError("Installed baseline differs from the reviewed audit")
    elif read_json(inside(control, "receipts/" + state["head"] + ".json"))["after"] != state:
        raise ValueError("Installed registry differs from its committed receipt")
    return state


def verify_files(target, state):
    delta = changes(file_map(state["modules"]), inventory(target))
    if delta:
        raise ValueError("Unknown installed changes: " + json.dumps(delta, ensure_ascii=False))


def clean_state(target):
    control = inside(target, CONTROL)
    if inside(control, "pending.json").exists():
        raise ValueError("An interrupted module transaction needs recover")
    state = current(target)
    verify_files(target, state)
    return state


def guides_only(names, before, after):
    if set(names) != {"guides"}:
        return False
    if any(before.get(n) != after.get(n) for n in (before.keys() | after.keys()) - {"guides"}):
        return False
    for entry in (before.get("guides"), after.get("guides")):
        if entry and (any(not human_guide(p) for p in entry["files"]) or
                      any(entry["spec"].get(k) for k in ("imports", "requires", "optional_requires"))):
            return False
    old, new = before.get("guides"), after.get("guides")
    return old is None or new is None or old["spec"]["interface"] == new["spec"]["interface"]


def plan(target, source, selected, everything, baseline=None):
    if baseline is not None:
        if inside(target, CONTROL).exists():
            raise ValueError("Use the installed registry after bootstrap")
        _, state = reviewed_baseline(source, target, baseline)
    else:
        state = clean_state(target)
    old = state["modules"]
    candidate = catalog(source)
    names = sorted((old.keys() | candidate.keys()) if everything else set(selected))
    if not names or set(names) - (old.keys() | candidate.keys()):
        raise ValueError("Select valid module IDs with --module or --all; see catalog")
    desired = dict(old)
    for name in names:
        if name in candidate:
            desired[name] = candidate[name]
        else:
            del desired[name]
    root_guides = {"skill.md", "modify.md"}
    legacy_guides = {"docs/use.md", "docs/modify.md"}
    previous_guides = old.get("guides", {}).get("files", {}).keys()
    next_guides = desired.get("guides", {}).get("files", {}).keys()
    retiring_legacy_guides = legacy_guides <= previous_guides and not legacy_guides <= next_guides
    if (root_guides <= previous_guides or retiring_legacy_guides) and not root_guides <= next_guides:
        raise ValueError("This release must provide both program-root guides: skill.md and modify.md")
    live_guides = guides_only(names, old, desired)
    validate_dependencies(desired, allow_legacy=live_guides)
    before, after = file_map(old), file_map(desired)
    deps = {name: {k: item["spec"].get(k, [] if k == "imports" else {})
                   for k in ("requires", "optional_requires", "imports")}
            for name, item in desired.items()}
    selected_versions = {name: {"before": old.get(name, {}).get("version"),
                                "after": desired.get(name, {}).get("version")} for name in names}
    body = {"target": str(target), "base_head": state["head"], "selected": names,
            "source_id": digest(encoded({k: v["version"] for k, v in candidate.items()})),
            "versions": selected_versions, "changes": changes(before, after),
            "dependencies": deps, "guides_only": live_guides,
            "other_source_changes": sorted(n for n in (candidate.keys() | old.keys()) - set(names)
                                                if old.get(n) != candidate.get(n))}
    body["plan_id"] = digest(encoded(body))
    return body, state, desired


def require_offline(target, state):
    config = inside(target, "config/pharos.json")
    if config.is_file():
        runtime = read_json(config).get("runtime_root")
        if runtime and ((target / runtime).resolve() / "api/service.json").exists():
            raise ValueError("The API service has a process record; coordinate its verified stop before switching code")
    # Older installations take no program lease. Account for independently configured
    # API and stdio gateway processes even if the main service has no PID record.
    platform = state["modules"].get("platform", {})
    if (state["lease_required_at_last_switch"] and platform.get("known") and
            "pharos/release_runtime.py" in platform["files"]):
        return
    inspect_legacy_processes(target)


def inspect_legacy_processes(target):
    if os.name == "nt":
        command = r"""
$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath($env:PHAROS_INSPECT_INSTALL).TrimEnd('\') + '\'
$excluded = $env:PHAROS_INSPECT_SELF.Split(',') -as [int[]]
$items = Get-CimInstance -ClassName Win32_Process -Filter "Name = 'python.exe' OR Name = 'pythonw.exe' OR Name = 'pharos-serve.exe'"
foreach ($p in $items) {
    if ($excluded -contains [int]$p.ProcessId) { continue }
    $cmd = [string]$p.CommandLine
    if (-not $cmd) { throw 'Cannot inspect Python process identity' }
    if ($p.ExecutablePath -and $p.ExecutablePath.StartsWith($root, [StringComparison]::OrdinalIgnoreCase)) { exit 3 }
    $service = $cmd -match '(?i)pharos\.(api|gateway)|pharos-serve'
    if ($service -and $cmd.IndexOf($root, [StringComparison]::OrdinalIgnoreCase) -ge 0) { exit 3 }
    if ($service -and $cmd -notmatch '(?i)[A-Z]:[\\/][^"]*[\\/]python(?:w)?\.exe') { exit 4 }
}
"""
        result = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
                                env={**os.environ, "PHAROS_INSPECT_INSTALL": str(target),
                                     "PHAROS_INSPECT_SELF": f"{os.getpid()},{os.getppid()}"},
                                capture_output=True, timeout=20)
        if result.returncode:
            raise ValueError("A legacy Python/service process uses this installation or its identity could not be checked")
    elif Path("/proc").is_dir():
        for p in Path("/proc").glob("[0-9]*"):
            if p.name == str(os.getpid()):
                continue
            try:
                command = (p / "cmdline").read_bytes().split(b"\0")
                service = any(n in command for n in (b"pharos.api", b"pharos.gateway"))
                if service and ((p / "cwd").resolve() == target or
                                os.fsencode(target) in b" ".join(command)):
                    raise ValueError("A legacy service/gateway uses this installation")
            except (FileNotFoundError, ProcessLookupError):
                continue
    else:
        raise ValueError("Cannot inspect services for this legacy installation on this platform")


def replace_program_file(target, control, change, side):
    relative = change["path"]
    if not managed(relative):
        raise ValueError(f"Refusing a transaction path outside the program: {relative}")
    path = inside(target, relative)
    observed = digest(path.read_bytes()) if path.exists() else None
    if observed not in (change["before"], change["after"]):
        raise ValueError(f"Unrecognized file during a transaction: {relative}")
    wanted = change[side]
    if observed != wanted:
        if wanted is None:
            path.unlink()
        else:
            if not HASH.fullmatch(wanted):
                raise ValueError("Invalid backup object name")
            data = inside(control, f"objects/{wanted}").read_bytes()
            if digest(data) != wanted:
                raise ValueError(f"Damaged saved object: {relative}")
            write_atomic(path, data)
    if path.suffix == ".py":
        cache = inside(target, str(PurePosixPath(relative).parent / "__pycache__"))
        if cache.exists():
            for artifact in cache.glob(path.stem + ".*.pyc"):
                no_link(artifact)
                artifact.unlink(missing_ok=True)


def restore(target, control, journal, side):
    previous, next_state = journal["before"], journal["after"]
    for change in changes(file_map(previous["modules"]), file_map(next_state["modules"])):
        replace_program_file(target, control, change, side)
    state = journal[side]
    verify_files(target, state)
    write_atomic(control / "state.json", encoded(state))


def transact(target, before, after, names, *, capture, source=None):
    control = inside(target, CONTROL)
    journal = {"before": before, "after": after, "selected": names}
    live_guides = guides_only(names, before["modules"], after["modules"])
    with nullcontext() if live_guides else lock(inside(control, "program.lock")):
        if not live_guides:
            require_offline(target, before)
        verify_files(target, before)
        delta = changes(file_map(before["modules"]), file_map(after["modules"]))
        if source is not None:
            for change in delta:
                path = change["path"]
                for side, root in (("before", target), ("after", source)):
                    if change[side]:
                        put_object(control, change[side], inside(root, path).read_bytes())
        # Verify every rollback object before the first visible mutation.
        for change in delta:
            for side in ("before", "after"):
                sha = change[side]
                if sha and digest(inside(control, f"objects/{sha}").read_bytes()) != sha:
                    raise ValueError(f"Backup checksum mismatch: {change['path']}")
        pending = inside(control, "pending.json")
        write_atomic(pending, encoded(journal))
        try:
            guard_names = {"pharos/release_runtime.py", "pharos/__init__.py"}
            was_guarded = before["lease_required_at_last_switch"]
            will_guard = after["lease_required_at_last_switch"]
            introducing_guard = not was_guarded and will_guard and not live_guides
            if introducing_guard:
                # Switch the import guard before business files. It refuses the
                # exclusive lease and the pending journal during this transaction.
                for name in ("pharos/release_runtime.py", "pharos/__init__.py"):
                    for change in delta:
                        if change["path"] == name:
                            replace_program_file(target, control, change, "after")
                require_offline(target, before)
            ordered = sorted(delta, key=lambda c: (was_guarded and not will_guard and
                                                    c["path"] in guard_names, c["path"]))
            for change in ordered:
                if introducing_guard and change["path"] in guard_names:
                    continue
                replace_program_file(target, control, change, "after")
            verify_files(target, after)
            if not live_guides:
                probe(target, after["modules"])
                if after["lease_required_at_last_switch"]:
                    check_program_lease(target)
            if capture:
                receipt = inside(control, "receipts/" + after["head"] + ".json")
                write_atomic(receipt, encoded(journal))
            write_atomic(control / "state.json", encoded(after))
            pending.unlink()
        except BaseException:
            restore(target, control, journal, "before")
            pending.unlink()
            raise
    return {"head": after["head"], "guides_only": live_guides, "changes": delta}


def apply(target, source, names, everything, expected):
    control = inside(target, CONTROL)
    with lock(inside(control, "writer.lock")):
        preview, before, desired = plan(target, source, names, everything)
        if preview["plan_id"] != expected:
            raise ValueError("The approved plan_id does not match this plan")
        if before["modules"] == desired:
            return {"head": before["head"], "changes": [], "status": "already_installed"}
        guarded = before["lease_required_at_last_switch"] if preview["guides_only"] else (
            "pharos/release_runtime.py" in desired.get("platform", {}).get("files", {}))
        return transact(target, before, {**before, "modules": desired, "head": expected,
                                        "lease_required_at_last_switch": guarded},
                        preview["selected"], capture=True, source=source)


def rollback(target, expected):
    control = inside(target, CONTROL)
    with lock(inside(control, "writer.lock")):
        state = clean_state(target)
        if state["head"] != expected or not HASH.fullmatch(expected) or expected == state["baseline"]:
            raise ValueError("Rollback requires the exact latest non-baseline head")
        receipt = read_json(inside(control, "receipts/" + expected + ".json"))
        if receipt["after"] != state:
            raise ValueError("The release receipt does not match the current installation")
        return transact(target, state, receipt["before"], receipt["selected"], capture=False)


def recover(target):
    control = inside(target, CONTROL)
    with lock(inside(control, "writer.lock")):
        state = current(target)
        pending = inside(control, "pending.json")
        if not pending.exists():
            return {"head": state["head"], "status": "no_pending_transaction"}
        j = read_json(pending)
        if state not in (j["before"], j["after"]):
            raise ValueError("The pending transaction does not match either registered state")
        pure = guides_only(j["selected"], j["before"]["modules"], j["after"]["modules"])
        with nullcontext() if pure else lock(inside(control, "program.lock")):
            if not pure:
                require_offline(target, state)
            # state.json is the commit point. Roll back a partial uncommitted write.
            side = "after" if state == j["after"] else "before"
            restore(target, control, j, side)
            pending.unlink()
        return {"head": j[side]["head"], "status": "recovered", "side": side}


def manager_plan(target, candidate):
    state = clean_state(target)
    old_path, old = active_manager(inside(target, CONTROL), state["manager"])
    code = candidate.read_bytes()
    tree = ast.parse(code, filename=str(candidate))
    compatible = any(isinstance(s, ast.Assign) and len(s.targets) == 1 and
                     isinstance(s.targets[0], ast.Name) and s.targets[0].id == "MANAGER_PROTOCOL"
                     and isinstance(s.value, ast.Constant) and s.value.value == MANAGER_PROTOCOL
                     for s in tree.body)
    if not compatible:
        raise ValueError("Candidate manager does not support the installed registry/launcher protocol")
    body = {"target": str(target), "head": state["head"], "protocol": MANAGER_PROTOCOL,
            "before": old, "after": digest(code), "previous_path": str(old_path)}
    body["plan_id"] = digest(encoded(body))
    return body


def manager_apply(target, candidate, expected):
    control = inside(target, CONTROL)
    with lock(inside(control, "writer.lock")), lock(inside(control, "program.lock")):
        body = manager_plan(target, candidate)
        if expected != body["plan_id"]:
            raise ValueError("Manager upgrade differs from the reviewed plan")
        if body["before"] == body["after"]:
            return body
        require_offline(target, current(target))
        code = candidate.read_bytes()
        if digest(code) != body["after"]:
            raise ValueError("Manager candidate changed during staging")
        # Preserve all old managers. A sole atomic pointer selects the code; the
        # statically pinned bootstrap and every module rollback receipt stay valid.
        destination = inside(control, "managers/" + body["after"] + ".py")
        write_atomic(destination, code)
        check = """
import inspect, pathlib, runpy, sys
candidate = runpy.run_path(sys.argv[1])
root = pathlib.Path(sys.argv[2])
assert candidate['MANAGER_PROTOCOL'] == 1
state = candidate['current'](root, check_caller=False)
candidate['verify_files'](root, state)
for func, args, kw in [('lock', (root,), {'shared': True}), ('inside', (root, 'p'), {}),
                       ('clean_state', (root,), {}), ('main', ([],), {})]:
    inspect.signature(candidate[func]).bind(*args, **kw)
"""
        child = subprocess.run([sys.executable, "-I", "-B", "-c", check, str(destination), str(target)],
                               cwd=control, capture_output=True, timeout=60)
        if child.returncode:
            raise ValueError("The pinned candidate cannot read this registry, receipts or program files")
        write_atomic(inside(control, "active-manager.json"),
                     encoded({"protocol": MANAGER_PROTOCOL, "sha256": body["after"]}))
        return body


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for action in ("catalog", "audit", "bootstrap", "plan", "apply", "verify", "rollback", "recover",
                   "manager-plan", "manager-apply", "reader-plan", "reader-apply", "reader-rollback"):
        cmd = sub.add_parser(action)
        cmd.add_argument("--target", type=Path, required=action != "catalog")
        if action in {"catalog", "audit", "bootstrap", "plan", "apply"}:
            cmd.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1])
        if action in {"bootstrap", "plan"}:
            cmd.add_argument("--baseline", type=Path, required=action == "bootstrap",
                             help="Reviewed audit JSON; plan may preview an installation before bootstrap")
        if action in {"manager-plan", "manager-apply"}:
            cmd.add_argument("--candidate", type=Path, required=True)
        if action.startswith("reader-"):
            cmd.add_argument("--plan-file", type=Path, required=True)
        if action in {"apply", "rollback", "bootstrap", "manager-apply", "reader-apply", "reader-rollback"}:
            cmd.add_argument("--expect", required=True)
        if action in {"catalog", "plan", "apply"}:
            group = cmd.add_mutually_exclusive_group(required=action != "catalog")
            group.add_argument("--module", dest="modules", action="append", default=[])
            group.add_argument("--all", action="store_true")
        if action in {"catalog", "audit", "plan", "verify", "manager-plan"}:
            cmd.add_argument("--output", type=Path, help="Write a new JSON report outside the installation")
    args = parser.parse_args(argv)
    try:
        source = args.source.resolve(strict=True) if hasattr(args, "source") else None
        target = install_root(args.target) if args.target else None
        if args.action.startswith("reader-"):
            operation = args.action.split("-")[1].capitalize()
            result = reader_access(target, operation, plan_file=args.plan_file.resolve(),
                                   expected=getattr(args, "expect", None))
            print(json.dumps(result, ensure_ascii=True, indent=2))
            return 0
        if target and (target / CONTROL).is_dir() and args.action not in {"bootstrap", "audit"}:
            control = inside(target, CONTROL)
            installed = read_json(inside(control, "state.json"))
            active, signature = active_manager(control, installed["manager"])
            if digest(Path(__file__).read_bytes()) != signature:
                # Release candidates can carry a newer bootstrap. Existing installs
                # continue using their explicitly selected compatible manager.
                import runpy
                forwarded = list(sys.argv[1:] if argv is None else argv)
                if source and "--source" not in forwarded:
                    forwarded += ["--source", str(source)]
                return runpy.run_path(str(active))["main"](forwarded)
        if source and target and args.action != "catalog" and (target.is_relative_to(source) or source.is_relative_to(target)):
            raise ValueError("The candidate source and installation must be separate trees")
        if args.action == "catalog":
            entries = clean_state(target)["modules"] if target else catalog(source)
            result = {name: entries[name] for name in args.modules} if args.modules else entries
        elif args.action == "audit":
            result = audit(source, target)
        elif args.action == "bootstrap":
            result = bootstrap(source, target, args.baseline, args.expect)
        elif args.action == "verify":
            state = clean_state(target)
            result = {"head": state["head"], "modules": {k: {"version": v["version"], "known": v["known"]}
                      for k, v in state["modules"].items()}, **probe(target, state["modules"])}
        elif args.action == "plan":
            result, _, _ = plan(target, source, args.modules, args.all, args.baseline)
        elif args.action == "apply":
            result = apply(target, source, args.modules, args.all, args.expect)
        elif args.action == "rollback":
            result = rollback(target, args.expect)
        elif args.action == "manager-plan":
            result = manager_plan(target, args.candidate)
        elif args.action == "manager-apply":
            result = manager_apply(target, args.candidate, args.expect)
        else:
            result = recover(target)
        if getattr(args, "output", None):
            output = args.output.resolve()
            if output.suffix.lower() != ".json" or (target and output.is_relative_to(target)):
                raise ValueError("Reports require a new .json file outside the installation")
            data = encoded(result)
            with output.open("xb") as handle:
                handle.write(data)
            result = {"output": str(output), "sha256": digest(data),
                      **({"plan_id": result["plan_id"]} if args.action == "plan" else {})}
        print(json.dumps(result, ensure_ascii=True, indent=2))
        return 0
    except (KeyError, OSError, SyntaxError, TypeError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(2, f"Module maintenance refused: {error}\n")


if __name__ == "__main__":
    # Keep this installed path stable even across upgrades of the maintenance tool.
    own = Path(__file__).resolve()
    if own.parent.name == CONTROL and own.name == MANAGER:
        state = read_json(inside(own.parent, "state.json"))
        active, _ = active_manager(own.parent, state["manager"])
        if active != own:
            import runpy
            raise SystemExit(runpy.run_path(str(active))["main"]())
    raise SystemExit(main())
