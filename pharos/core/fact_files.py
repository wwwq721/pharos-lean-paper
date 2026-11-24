"""Locate Chinese originals and their formal associations under one Pharos data root."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Dict, List

from ._util import checked_id, data_path, utf8_text
from .schema import Fact

_PRED_RE = re.compile(r"^predecessors:\s*\[(.*)\]\s*$")
_GLOSS_LINE_RE = re.compile(r"^\s{2}([^:]+):\s*(.*)$")
_FORMAT_KEY = "---\npharos_fact_format: "
_FORMAT_V2 = _FORMAT_KEY + "2\n"
_BOUNDARY = "<!-- pharos-field -->"
_SEPARATOR = "\n" + _BOUNDARY + "\n"
_JSON_TEXT = "<!-- pharos-json --> "
_SECTIONS = ("statement", "proof", "intuition")
_LEGACY_HEADINGS = {f"## {name}": name for name in _SECTIONS}
_HEADER_TYPES = {"author": str, "predecessors": list, "glossary_introduces": dict, "external_refs": list}


class AmbiguousLegacyFact(ValueError):
    """The old original admits more than one interpretation of a reviewed field."""


def _encode_body(value: str) -> str:
    # Ordinary mathematics, including any Markdown headings, stays verbatim.
    # A JSON string protects literal format markers and CR from text-mode I/O.
    if _BOUNDARY in value or value.startswith(_JSON_TEXT) or "\r" in value:
        return _JSON_TEXT + json.dumps(value, ensure_ascii=False)
    return value


def serialize_fact(fact: Fact) -> str:
    """Write one Markdown original with typed metadata and explicit field boundaries."""
    header = [_FORMAT_V2.rstrip("\n"), "fact_id: " + fact.fact_id]
    for key in _HEADER_TYPES:
        encoded = json.dumps(getattr(fact, key), ensure_ascii=False, sort_keys=key == "glossary_introduces")
        header.append(key + ": " + encoded)
    parts = ["\n".join([*header, "---", ""])]
    for name in _SECTIONS:
        value = getattr(fact, name)
        if name != "intuition" or value:
            parts.append(f"## {name}\n" + _encode_body(value))
    return _SEPARATOR.join([*parts, ""])


def _versioned_text(text: str) -> str | None:
    # Also accept raw Windows text passed by callers that read bytes rather than read_text().
    if text.startswith(("---\r\npharos_fact_format:", "---\rpharos_fact_format:")):
        text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not text.startswith(_FORMAT_KEY):
        return None
    if not text.startswith(_FORMAT_V2):
        raise ValueError("Unsupported Pharos fact file format")
    return text


def _v2_sections(text: str, names) -> dict[str, str]:
    header, *parts = text.split(_SEPARATOR)
    if not header.endswith("\n---\n") or len(parts) not in (3, 4) or parts[-1] != "":
        raise ValueError("Invalid Pharos fact section boundaries")
    values = {}
    for name, part in zip(_SECTIONS, parts[:-1]):
        heading, newline, value = part.partition("\n")
        if not newline or heading != f"## {name}":
            raise ValueError(f"Missing Pharos fact section: {name}")
        if name not in names:
            continue
        if value.startswith(_JSON_TEXT):
            value = json.loads(value[len(_JSON_TEXT):])
            if not isinstance(value, str):
                raise ValueError(f"Expected text in Pharos fact section: {name}")
        values[name] = value
    return values


def fact_sections(text: str, names=_SECTIONS) -> dict[str, str]:
    """Read explicit boundaries, or the unique named sections of a legacy original."""
    versioned = _versioned_text(text)
    if versioned is not None:
        return _v2_sections(versioned, names)
    sections = {}
    active = None
    for line in text.splitlines():
        name = _LEGACY_HEADINGS.get(line.strip().lower())
        if name is not None:
            if name in sections:
                raise AmbiguousLegacyFact(f"无法确认旧原件的 {name} 分段：同名标题重复，请核对冻结送审稿")
            active = sections[name] = []
        elif active is not None:
            active.append(line)
    return {name: "\n".join(lines).strip() for name, lines in sections.items() if name in names}


def section_of(text: str, name: str) -> str:
    return fact_sections(text, (name,)).get(name, "")


def _one_line(statement: str) -> str:
    return " ".join(s.strip() for s in statement.splitlines() if s.strip())


def statement_of(text: str) -> str:
    """Return the statement as a one-line search snippet."""
    return _one_line(section_of(text, "statement"))


def search_text_and_statement(raw: str) -> tuple[str, str]:
    """Rank actual words even when a submitted line break needed escaping on disk."""
    versioned = _versioned_text(raw)
    if versioned is None:
        return raw, statement_of(raw)
    meta = _v2_metadata(versioned)
    sections = _v2_sections(versioned, _SECTIONS)
    glossary = meta["glossary_introduces"]
    parts = [meta["fact_id"], meta["author"], *meta["predecessors"], *glossary.keys(), *glossary.values(),
             json.dumps(meta["external_refs"], ensure_ascii=False), *sections.values()]
    return "\n".join(parts), _one_line(sections["statement"])


def fact_content_digest(raw: str) -> str:
    """Bind formal evidence to the claim, proof, terminology and dependencies."""
    content = read_fact_content(raw)
    # Preserve the keys used by all existing mathematical revision hashes.
    content["glossary"] = content.pop("glossary_introduces")
    return hashlib.sha256(json.dumps(content, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def read_fact_content(raw: str) -> dict:
    """The four reviewed mathematical fields, without whitespace or dependency sorting."""
    meta = parse_frontmatter(raw)
    sections = fact_sections(raw, ("statement", "proof"))
    return {"statement": sections.get("statement", ""), "proof": sections.get("proof", ""),
            "predecessors": meta["predecessors"], "glossary_introduces": meta["glossary_introduces"]}


def _v2_metadata(text: str) -> dict:
    header, close, _ = text.partition("\n---\n")
    if not close:
        raise ValueError("Unterminated Pharos fact frontmatter")
    values = {}
    for line in header.split("\n")[2:]:
        key, separator, encoded = line.partition(": ")
        if not separator or key in values:
            raise ValueError("Invalid Pharos fact metadata line")
        if key == "fact_id":
            values[key] = encoded
        elif key in _HEADER_TYPES:
            value = json.loads(encoded)
            if not isinstance(value, _HEADER_TYPES[key]):
                raise ValueError(f"Invalid Pharos fact metadata: {key}")
            values[key] = value
    if "fact_id" not in values or not _HEADER_TYPES.keys() <= values.keys():
        raise ValueError("Incomplete Pharos fact metadata")
    if (not all(isinstance(v, str) for v in values["predecessors"])
            or not all(isinstance(v, str) for v in values["glossary_introduces"].values())
            or not all(isinstance(v, dict) for v in values["external_refs"])):
        raise ValueError("Invalid Pharos fact metadata entries")
    return values


def parse_frontmatter(text: str) -> Dict[str, object]:
    """Extract predecessors, glossary, and bibliography from a fact's frontmatter.

    Absent fields default to empty lists or dictionaries.
    """
    versioned = _versioned_text(text)
    if versioned is not None:
        meta = _v2_metadata(versioned)
        return {key: meta[key] for key in ("predecessors", "glossary_introduces", "external_refs")}

    preds: List[str] = []
    gloss: Dict[str, str] = {}
    refs: List[Dict[str, object]] = []
    in_gloss = False
    seen = set()
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if i > 0 and line.strip() == "---":
            break
        if in_gloss and (gm := _GLOSS_LINE_RE.match(line)):
            gloss[gm.group(1).strip()] = gm.group(2).strip()
            continue
        key = line.partition(":")[0]
        if key in {"predecessors", "glossary_introduces", "external_refs"}:
            if key in seen:
                raise AmbiguousLegacyFact(f"无法确认旧原件的 {key} 字段：顶层键重复，请核对冻结送审稿")
            seen.add(key)
        m = _PRED_RE.match(line)
        if m:
            preds = [x.strip() for x in m.group(1).split(",") if x.strip()]
            in_gloss = False
            continue
        if line.startswith("glossary_introduces:"):
            in_gloss = "{}" not in line
            continue
        if line.startswith("external_refs:"):
            in_gloss = False
            payload = line.strip()[len("external_refs:"):].strip()
            try:
                refs = json.loads(payload) if payload else []
            except json.JSONDecodeError:
                refs = []
            continue
        in_gloss = False
    return {"predecessors": preds, "glossary_introduces": gloss, "external_refs": refs}


@dataclass(frozen=True)
class FactOriginal:
    path: Path
    text: str

    @cached_property
    def revision(self):
        return fact_content_digest(self.text)


def recorded_fact_id(text):
    """Only the identity in the original frontmatter counts, including for legacy IDs."""
    lines = text.splitlines()
    if lines and lines[0] == '---':
        for line in lines[1:]:
            if line == '---':
                break
            if line.startswith('fact_id:'):
                return line.partition(':')[2].strip()
    return None


def material_revision(item):
    revision = item.get('revision', item.get('fact_content_sha256'))
    if item.get('fact_content_sha256', revision) != revision:
        raise ValueError('Conflicting mathematical revisions for the material fact')
    return checked_id(revision, 64, 'fact content revision') if revision is not None else None


class FactFiles:
    """The store layout, inverse path recognition and exact-version reads."""

    def __init__(self, root):
        self.root = Path(root).resolve()
        graph = self.root / 'fact_graph'
        self.facts_dir = graph / 'facts'
        self.revoked_dir = graph / '_revoked'
        self.verification_dir = graph / 'verification'
        self.history = self.root / 'formal' / 'history'
        self.archived_materials = self.history / 'materials'

    def fact_path(self, fact_id, *, revoked=False):
        checked_id(fact_id, 16, 'fact_id')
        directory = self.revoked_dir if revoked else self.facts_dir
        return data_path(self.root, directory / (fact_id + '.md'))

    def association_history(self, fact_id):
        return data_path(self.root, self.history / 'associations' / checked_id(fact_id, 16, 'fact_id'))

    def association_path(self, fact_id, revision=None):
        if revision is not None:
            return data_path(self.root, self.association_history(fact_id) /
                             (checked_id(revision, 64, 'association revision') + '.json'))
        return data_path(self.root, self.verification_dir / (checked_id(fact_id, 16, 'fact_id') + '.json'))

    def identify(self, path, *, origin_root=None):
        """Interpret an old absolute path relative to its recorded origin, never by suffix alone."""
        relative = Path(str(path).replace('\\', '/'))
        if relative.is_absolute():
            base = Path(origin_root) if origin_root else self.root
            if not relative.is_relative_to(base):
                return None
            relative = relative.relative_to(base)
        for kind, directory, suffix in (('fact', self.facts_dir, '.md'),
                                        ('revoked', self.revoked_dir, '.md'),
                                        ('association', self.verification_dir, '.json')):
            if relative.parent == directory.relative_to(self.root) and relative.suffix.lower() == suffix:
                return kind, checked_id(relative.stem, 16, 'material fact_id')
        return None

    def _read(self, path, fact_id):
        try:
            text = path.read_text(encoding='utf-8')
        except FileNotFoundError:
            return None
        if recorded_fact_id(text) != fact_id:
            raise ValueError(f'无法确认：Fact original at {path} does not identify {fact_id}')
        return FactOriginal(path, text)

    def material_fact(self, item, *, origin_root=None):
        """Read the declared identity without consulting today's contents of a frozen input."""
        if not isinstance(item, dict):
            raise ValueError('Invalid frozen material in task input')
        declared = item.get('fact_id')
        if declared is not None:
            checked_id(declared, 16, 'material fact_id')
        path = item.get('path')
        if 'path' not in item:
            return declared
        if not isinstance(path, str) or not path.strip():
            raise ValueError('Material path must be a nonempty string')
        identity = self.identify(path, origin_root=origin_root)
        if identity and identity[0] in {'fact', 'revoked'}:
            if declared is not None and declared != identity[1]:
                raise ValueError(f'Material fact_id {declared} and fact path {path} conflict')
            return identity[1]
        if declared is not None:
            archive = self.root / Path(str(path).replace('\\', '/'))
            if (not material_revision(item) or archive.parent != self.archived_materials
                    or not re.fullmatch(r'[a-f0-9]{64}\.md', archive.name)):
                raise ValueError(f'Material fact_id {declared} and path {path} conflict')
        return declared

    def current(self, fact_id):
        return self._read(self.fact_path(fact_id), fact_id)

    def _archived(self, path, fact_id):
        # Migration kept exact task originals by byte digest. A similarly named attachment is insufficient.
        if path.parent != self.archived_materials or not re.fullmatch(r'[a-f0-9]{64}\.md', path.name):
            return None
        data = data_path(self.root, path).read_bytes()
        if hashlib.sha256(data).hexdigest() != path.stem:
            return None
        text = utf8_text(data)
        return FactOriginal(path, text) if recorded_fact_id(text) == fact_id else None

    def resolve_fact(self, fact_id, revision=None, *, path=None, allow_revoked=False):
        """An explicit path selects that original only. Never substitute another copy on a mismatch."""
        current = self.fact_path(fact_id)
        if revision is not None:
            checked_id(revision, 64, 'fact content revision')
        if path is not None:
            selected = data_path(self.root, path)
            if selected == current or (revision and selected == self.fact_path(fact_id, revoked=True)):
                original = self._read(selected, fact_id)
            elif revision and selected.parent == self.archived_materials and selected.is_file():
                original = self._archived(selected, fact_id)
            else:
                raise ValueError(f'Material fact_id {fact_id} and path {path} conflict for the selected version')
            if original and (revision is None or original.revision == revision):
                return original
            raise ValueError(f'无法确认：Material path {path} does not contain fact {fact_id} at the selected revision')
        original = self._read(current, fact_id)
        if original and (revision is None or original.revision == revision):
            return original
        if revision or allow_revoked:
            original = self._read(self.fact_path(fact_id, revoked=True), fact_id)
            if original and (revision is None or original.revision == revision):
                return original
        if revision:
            for archived in sorted(self.archived_materials.glob('*.md')):
                original = self._archived(archived, fact_id)
                if original and original.revision == revision:
                    return original
        raise ValueError(f'无法确认：Fact {fact_id} or its requested mathematical content revision is unavailable')

    def association_bytes(self, fact_id, revision=None):
        path = self.association_path(fact_id)
        if revision is not None:
            checked_id(revision, 64, 'association revision')
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            data = None
        current = hashlib.sha256(data).hexdigest() if data is not None else None
        if revision is None or revision == current:
            return None if data is None else (path, data, current, False)
        path = self.association_path(fact_id, revision)
        try:
            data = path.read_bytes()
        except FileNotFoundError as exc:
            raise ValueError('无法确认：Requested association revision is unavailable: ' + revision) from exc
        if hashlib.sha256(data).hexdigest() != revision:
            raise ValueError('Historical association bytes differ from their revision')
        return path, data, revision, True


