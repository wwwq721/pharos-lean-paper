"""Load a published knowledge schema, validate dependencies, and interpret its rules."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import NamedTuple

DEFINITIONS = Path(__file__).with_name('definitions')
SECTIONS = ('objects', 'labels', 'relations', 'evidence', 'aliases')


class Signal(NamedTuple):
    value_type: type
    targets: set[str]


# Contracts for the observations exposed by fact, declaration and relation readers.
SIGNALS = {
    'fact.accepted': Signal(bool, {'fact'}),
    'relation.provider': Signal(str, {'relation'}),
    'verification.formalization_status': Signal(str, {'fact', 'relation:lean_correspondence'}),
    'verification.formal_proof_status': Signal(str, {'fact', 'lean', 'relation:lean_correspondence'}),
    'verification.proof_status': Signal(str, {'fact'}),
    'verification.correspondence_status': Signal(str, {'fact', 'relation:lean_correspondence'}),
    'verification.coverage': Signal(str, {'fact', 'relation:lean_correspondence'}),
    'verification.freshness': Signal(str, {'fact', 'lean', 'relation:lean_correspondence'}),
}


def release_digest(document: dict) -> str:
    """Stable across whitespace, formatting and Windows line endings."""
    encoded = json.dumps(document, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    return hashlib.sha256(encoded.encode('utf-8')).hexdigest()


def _supports(targets, target):
    return target in targets or target.startswith('relation:') and 'relation' in targets


def _same(left, right):
    # Python considers True == 1. The JSON API treats them as different values.
    return type(left) is type(right) and left == right


class Catalog:
    def __init__(self, version, versions, definitions, *, check_readers):
        self.version = version
        self.versions = versions
        self.objects = definitions['objects']
        self.labels = definitions['labels']
        self.relations = definitions['relations']
        self.evidence = definitions['evidence']
        self.aliases = definitions['aliases']
        self._validate(check_readers)

    def describe(self, section=None, key=None):
        result = {'schema_version': self.version}
        if section is None:
            if key is not None:
                raise ValueError('Supply a section with the definition key')
            result['versions'] = self.versions
            for name in SECTIONS:
                result[name] = {k: d['name'] for k, d in getattr(self, name).items()}
        elif section not in SECTIONS:
            raise ValueError('Unknown catalog section. Choose from ' + ', '.join(SECTIONS))
        else:
            definitions = getattr(self, section)
            if key is None:
                result[section] = {k: self._explain(section, k) for k in definitions}
            elif key not in definitions:
                raise ValueError(f'Unknown {section} key {key!r} in schema {self.version}')
            else:
                result.update(section=section, key=key, definition=self._explain(section, key))
        return result

    def _explain(self, section, key):
        definition = dict(getattr(self, section)[key])
        if section == 'relations':
            target = 'relation:' + definition['provider']
            definition['labels'] = [k for k in self.labels if self.applies(k, target)]
            definition['evidence'] = [k for k, v in self.evidence.items()
                                      if definition['provider'] in v['targets']]
        if section == 'objects' and key in ('fact', 'lean'):
            from .query import FACT_READ_FIELDS, FACT_SEARCH_FIELDS, LEAN_READ_FIELDS, LEAN_SEARCH_FIELDS
            read, search = ((FACT_READ_FIELDS, FACT_SEARCH_FIELDS) if key == 'fact'
                            else (LEAN_READ_FIELDS, LEAN_SEARCH_FIELDS))
            definition.update(read_fields=sorted(read), search_fields=sorted(search),
                              labels=[k for k in self.labels if self.applies(k, key)])
        return definition

    def applies(self, label_id, target):
        if label_id not in self.labels:
            raise ValueError(f'Unknown label {label_id!r} in schema {self.version}. See knowledge_catalog.')
        return _supports(self.labels[label_id]['targets'], target)

    def check_selection(self, target, labels=None, filters=None):
        for key in (*list(labels or ()), *list(filters or {})):
            if not self.applies(key, target):
                raise ValueError(f'Label {key!r} does not apply to {target}. See knowledge_catalog.')
        for key, value in (filters or {}).items():
            if not any(_same(value, allowed) for allowed in self.labels[key]['values']):
                raise ValueError(f'Invalid filter value for {key!r}. Choose from {self.labels[key]["values"]}')

    def matches(self, target, filters, read):
        self.check_selection(target, filters=filters)
        return all(_same(self._value(key, read), value) for key, value in (filters or {}).items())

    def project(self, target, labels, read):
        self.check_selection(target, labels)
        return {key: self._value(key, read) for key in labels or ()}

    def _value(self, key, read):
        return self._eval(self.labels[key]['rule'], read)

    def _eval(self, rule, read):
        if 'all' in rule:
            return all(self._eval(term, read) for term in rule['all'])
        if 'any' in rule:
            return any(self._eval(term, read) for term in rule['any'])
        if 'not' in rule:
            return not self._eval(rule['not'], read)
        if 'label' in rule:
            value = self._value(rule['label'], read)
        else:
            value = read(rule['source'])
        return _same(value, rule['equals']) if 'equals' in rule else value

    def _validate(self, check_readers):
        for section in SECTIONS:
            for key, item in getattr(self, section).items():
                if (not isinstance(item, dict) or not isinstance(item.get('name'), str)
                        or not item['name'].strip() or not isinstance(item.get('meaning'), str) or not item['meaning'].strip()
                        or not re.fullmatch(r'[a-z][a-z0-9_]*', key)):
                    raise ValueError(f'Invalid definition {section}/{key}')
        providers = {d['provider'] for d in self.relations.values()}
        for key, item in self.aliases.items():
            if item.get('scope') not in {'all', 'fact', 'linked_roots'} or not isinstance(item.get('filters'), dict):
                raise ValueError('Invalid verification alias: ' + key)
            self.check_selection('fact', filters=item['filters'])
            if item['scope'] == 'all':
                self.check_selection('lean', filters=item['filters'])
        for key, item in self.relations.items():
            for endpoint in ('source', 'target'):
                if item[endpoint] not in self.objects:
                    raise ValueError(f'Unknown {endpoint} object for relation {key}')
            self.check_selection('relation:' + item['provider'], filters=item.get('where'))
        for key, item in self.evidence.items():
            if not item['targets'] or set(item['targets']) - (providers | {'fact', 'lean'}):
                raise ValueError(f'Unknown evidence target for {key}')
        targets = {'fact', 'lean', 'relation'} | {'relation:' + p for p in providers}
        for key, item in self.labels.items():
            if not item.get('targets') or set(item['targets']) - targets or not item.get('values'):
                raise ValueError(f'Invalid targets or values for label {key}')
            if not item.get('evidence') or set(item['evidence']) - self.evidence.keys():
                raise ValueError(f'Unknown or missing evidence for label {key}')
            for target in item['targets']:
                kind = self._check_rule(item['rule'], target, [key], check_readers)
                if check_readers and any(type(v) is not kind for v in item['values']):
                    raise ValueError(f'Label {key} values do not match its rule output')
        if check_readers:
            # Old releases remain explainable when a maintainer retires a reader.
            from .relations import EVIDENCE_PROVIDERS, RELATION_PROVIDERS
            for section, readers in [('relations', RELATION_PROVIDERS), ('evidence', EVIDENCE_PROVIDERS)]:
                for key, item in getattr(self, section).items():
                    provider = readers.get(item['provider'])
                    if provider is None:
                        raise ValueError(f'Unknown {section} provider for {key}: {item["provider"]}')
                    if section == 'relations' and tuple(item[e] for e in ('source', 'target')) != provider.endpoints:
                        raise ValueError(f'Incompatible endpoints for relation {key}')
                    if section == 'evidence' and set(item['targets']) - provider.targets:
                        raise ValueError(f'Evidence {key} has targets not supported by its reader')
                    if 'pointer' in item and (section != 'evidence' or not provider.supports_pointer
                            or not isinstance(item['pointer'], str) or not item['pointer'].startswith('/')
                            or re.search(r'~(?![01])', item['pointer'])):
                        raise ValueError(f'Invalid or unsupported JSON pointer for {key}')

    def _check_rule(self, rule, target, chain, check_readers):
        if isinstance(rule, dict):
            for op in ('all', 'any'):
                if set(rule) == {op} and isinstance(rule[op], list) and rule[op]:
                    for term in rule[op]:
                        if self._check_rule(term, target, chain, check_readers) is not bool and check_readers:
                            raise ValueError(f'{op} requires boolean rules in {chain[-1]}; compare a status with equals')
                    return bool
            if set(rule) == {'not'}:
                if self._check_rule(rule['not'], target, chain, check_readers) is not bool and check_readers:
                    raise ValueError(f'not requires a boolean rule in {chain[-1]}')
                return bool
            op = 'label' if 'label' in rule else 'source'
            if set(rule) in ({op}, {op, 'equals'}) and isinstance(rule[op], str):
                name = rule[op]
                if op == 'label':
                    if name in chain:
                        raise ValueError('Cyclic label rules: ' + ' -> '.join(chain + [name]))
                    if not self.applies(name, target):
                        raise ValueError(f'Label {name} cannot be used on {target}')
                    kind = self._check_rule(self.labels[name]['rule'], target, chain + [name], check_readers)
                else:
                    signal = SIGNALS.get(name)
                    if check_readers and (signal is None or not _supports(signal.targets, target)):
                        raise ValueError(f'Unknown or inapplicable observation {name!r} on {target}')
                    kind = signal.value_type if signal is not None else None
                if 'equals' in rule:
                    if check_readers and type(rule['equals']) is not kind:
                        raise ValueError(f'Wrong comparison type for {name} in {chain[-1]}')
                    return bool
                return kind
        raise ValueError(f'Invalid rule in {chain[-1]} for {target}: {rule!r}')


def load_catalog(directory: Path, schema_version=None):
    """Apply small immutable release deltas; null retires an entry in that release."""
    index = json.loads((directory / 'versions.json').read_text(encoding='utf-8'))
    return _load_release(directory, index, schema_version)


def _load_release(directory, index, schema_version, *, check_readers=False):
    releases = index['releases']
    version = index['current'] if schema_version is None else schema_version
    pending, seen = [], set()
    parent = version
    while parent is not None:
        if (not isinstance(parent, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', parent)
                or parent not in releases):
            raise ValueError(f'Unknown knowledge schema version {parent!r}. See knowledge_catalog.')
        if parent in seen:
            raise ValueError('Cycle in knowledge schema releases: ' + parent)
        seen.add(parent)
        doc = json.loads((directory / (parent + '.json')).read_text(encoding='utf-8'))
        if doc.get('version') != parent or release_digest(doc) != releases[parent]:
            raise ValueError(f'Published knowledge schema {parent} changed. Publish a new revision.')
        unexpected = set(doc) - set(SECTIONS) - {'version', 'extends'}
        if unexpected:
            raise ValueError(f'Unknown schema sections in {parent}: {sorted(unexpected)}')
        pending.append(doc)
        parent = doc.get('extends')
    definitions = {section: {} for section in SECTIONS}
    for doc in reversed(pending):
        for section, records in definitions.items():
            for key, definition in doc.get(section, {}).items():
                if definition is None:
                    if key not in records:
                        raise ValueError(f'Cannot retire unknown {section}/{key}')
                    del records[key]
                else:
                    records[key] = definition
    return Catalog(version, list(releases), definitions, check_readers=check_readers)


def get_catalog(schema_version=None):
    if schema_version in ('1', '2'):
        raise ValueError('Current knowledge API requires schema_version 3; use the migration tool for older records')
    result = load_catalog(DEFINITIONS, schema_version)
    result.versions = [v for v in result.versions if v not in ('1', '2')]
    return result
