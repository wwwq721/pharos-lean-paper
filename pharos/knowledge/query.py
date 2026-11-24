"""Rank existing records, then evaluate and disclose only the requested views."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import re

from pharos.core import FactGraph
from pharos.core.bm25 import tokenize
from pharos.core.fact_files import AmbiguousLegacyFact, fact_sections, parse_frontmatter, statement_of
from pharos.integrations import formal
from .catalog import get_catalog
from .facts import FactSignals, lean_signal
from .errata import read_erratum


FACT_CARD = ('kind', 'fact_id', 'statement')
LEAN_CARD = ('kind', 'module', 'name', 'revision', 'statement')
FACT_SEARCH_FIELDS = {*FACT_CARD, 'score', 'seen', 'verification', 'lean', 'fact_ids', 'facts', 'erratum'}
FACT_READ_FIELDS = {*FACT_CARD, 'proof', 'predecessors', 'glossary_introduces',
                    'external_refs', 'verification', 'lean', 'usage', 'erratum'}
LEAN_SEARCH_FIELDS = {*LEAN_CARD, 'graph_id', 'score', 'checked_at', 'source', 'checks',
                      'verification', 'declaration_kind', 'external', 'is_proposition',
                      'has_proof', 'is_statement_definition', 'expanded_statement',
                      'definition_body', 'fact_ids', 'matching_fact_ids'}
LEAN_READ_FIELDS = (LEAN_SEARCH_FIELDS - {'score', 'matching_fact_ids'}) | {'root', 'local_declarations', 'local_propositions',
                    'local_proofs', 'root_has_proof', 'external_references', 'scope',
                    'receipt_file', 'receipt_sha256', 'nodes', 'edges', 'page', 'node',
                    'dependencies', 'used_by', 'versions', 'selection_required', 'usage'}


def _select(row, fields):
    return {key: row[key] for key in fields if key in row}


def read_blueprint_node(root, *, node_id=None, document=None, document_id=None,
                        document_revision=None, label=None, fields=None, **kwargs):
    from .blueprint import read_node
    row = read_node(root, node_id=node_id, document=document, document_id=document_id,
                    document_revision=document_revision, label=label)
    if fields is None or set(fields) & {'correspondence_groups', 'original_fact_evidence'}:
        from .groups import list_group_records, group_info
        binding = row.get('fact_binding') or {}
        records = list_group_records(root, binding['fact_id']) if binding.get('fact_id') else []
        row['correspondence_groups'] = [group_info(root, r, source_node=row) for r in records
            if any(s['node_id'] == row['node_id'] for s in r['source_scopes'])]
        row['original_fact_evidence'] = [group_info(root, r) for r in records
            if r.get('evidence_scope') == 'original_material' or
               not any(s['node_id'] == row['node_id'] for s in r['source_scopes'])]
    return _select(row, fields) if fields is not None else row


def _validate_fields(fields, supported):
    unknown = set(fields or ()) - supported
    if unknown:
        raise ValueError('Unsupported field(s): ' + ', '.join(sorted(unknown))
                         + '. Available: ' + ', '.join(sorted(supported)))


class _RootLinks:
    """Reverse complete groups without projecting coverage to their members."""

    def __init__(self, graph, entries, signals):
        from .groups import list_group_records, group_info
        self.group_rows = [(r, group_info(graph.root, r)) for r in list_group_records(graph.root)]

    def from_fact(self, fact_id):
        return None

    def for_entry(self, entry):
        return sorted({r['fact_id'] for r, info in self.group_rows if any(
            all(m[k] == entry[k] for k in ('module', 'name', 'revision')) for m in r['members'])})


def _domains(catalog, kind, labels, filters):
    if kind not in {'fact', 'lean', 'all'}:
        raise ValueError('kind must be all, fact or lean')
    if kind != 'all':
        catalog.check_selection(kind, labels, filters)
        return {kind}
    domains, errors = set(), []
    for target in ('fact', 'lean'):
        try:
            catalog.check_selection(target, labels, filters)
            domains.add(target)
        except ValueError as exc:
            errors.append(str(exc))
    if not domains:
        raise ValueError('No common object type for the selection. ' + ' / '.join(errors))
    return domains


def _linked_terms(graph, query):
    """A Chinese-only projection of a joint search can still match its exact Lean root."""
    from .groups import list_group_records
    words = set(tokenize(query))
    if not words:
        return []
    rows = []
    for record in list_group_records(graph.root):
        terms = ' '.join(m['name'] for m in record['members'])
        if not words.isdisjoint(tokenize(terms)):
            rows.append({'kind': 'root_name', 'name': terms, '_search_text': terms,
                         '_fact': record['fact_id'], '_group': record['group_id']})
    return rows


def search(root, seen, query, limit, verification, kind, include_internal,
           fields, labels, filters, schema_version):
    catalog = get_catalog(schema_version)
    if kind == 'blueprint_node':
        from .blueprint import nodes
        if labels or filters or verification not in (None, 'any'):
            raise ValueError('Blueprint node status is scoped to explicit correspondence groups; select a group for verification labels')
        words = set(tokenize(query))
        rows = []
        for node in nodes(root):
            terms = set(tokenize(node['label'] + ' ' + node.get('source', {}).get('summary', '')))
            score = len(words & terms)
            if words and not score:
                continue
            row = {k: v for k, v in node.items() if not k.startswith('_')}
            row['score'] = score
            rows.append(row)
        rows.sort(key=lambda r: (-r['score'], r['node_id']))
        return {'schema_version': catalog.version, 'query': query,
                'results': [_select(r, fields) if fields is not None else r for r in rows[:min(max(limit, 0), 100)]]}
    domains = _domains(catalog, kind, labels, filters)
    alias = {'scope': 'all', 'filters': {}} if verification is None else catalog.aliases.get(verification)
    if alias is None:
        raise ValueError(f'Unknown verification alias {verification!r}. See knowledge_catalog, section aliases.')
    legacy, alias_scope = alias['filters'], alias['scope']
    catalog.check_selection('fact', [], legacy)
    supported = {'fact': FACT_SEARCH_FIELDS, 'lean': LEAN_SEARCH_FIELDS}
    _validate_fields(fields, set().union(*(supported[d] for d in domains)))
    projections = {d for d in domains if set(fields or ()) <= supported[d]}
    # A fact_id card has no meaning for a standalone Lean declaration. Explicit
    # heterogeneous columns, e.g. fact_id plus revision, produce typed rows.
    if projections:
        domains = projections
    if alias_scope == 'fact' and (kind != 'all' or labels or filters):
        domains.discard('lean')
    max_rows = min(max(limit, 0), 100)
    response = {'query': query, 'schema_version': catalog.version, 'results': []}
    if not max_rows or not domains:
        return response
    graph = FactGraph(root)
    signals = lru_cache(maxsize=None)(lambda fid: FactSignals(root, fid))
    entries = formal.declaration_entries(root, include_internal=include_internal,
                                         defer_validation=True) if 'lean' in domains else []
    material = _linked_terms(graph, query) if kind == 'all' and domains == {'fact'} else entries
    unavailable = []
    ranked = graph.search(query, limit=None, formal_entries=material, include_facts='fact' in domains,
                          defer_empty_statements=True, unavailable=unavailable)
    if unavailable:
        response['unavailable'] = unavailable
    # A joint search merges independently reviewed roots. A fact-only search
    # has no reason to load the exported Lean declaration graph.
    joint = False  # Group coverage is never projected to an individual member.
    needs_links = joint or (entries and (alias_scope == 'linked_roots' or
                                         set(fields or ()) & {'fact_ids', 'matching_fact_ids'}))
    links = _RootLinks(graph, entries, signals) if needs_links else None
    fact_fields = FACT_CARD if fields is None else fields
    lean_fields = LEAN_CARD if fields is None else fields
    emitted_facts, emitted_roots, statuses = set(), set(), {}

    def matches_fact(fid):
        read = signals(fid)
        return catalog.matches('fact', legacy, read) and catalog.matches('fact', filters or {}, read)

    def fact_card(hit, entry, ids):
        fid = hit['fact_id']
        data = dict(hit)
        if 'statement' in fact_fields and 'statement' not in data:
            data['statement'] = statement_of(graph.get_raw(fid) or '')
        if fid in seen:
            data['seen'] = True
        seen.add(fid)
        if 'verification' in fact_fields:
            data['verification'] = _select(signals(fid).verification(), (
                'level', 'lean_status', 'formalization_status', 'formal_proof_status',
                'proof_status', 'correspondence_status', 'coverage', 'freshness'))
        if 'lean' in fact_fields:
            lean = links.from_fact(fid) if entry is not None else _fact_lean(root, signals(fid))
            data['lean'] = lean or []
        if 'fact_ids' in fact_fields:
            data['fact_ids'] = ids
        if 'facts' in fact_fields:
            data['facts'] = [{'fact_id': other, 'statement': statement_of(graph.get_raw(other) or '')}
                             for other in ids]
        card = _select(data, fact_fields)
        if fields is None or 'erratum' in fact_fields:
            note = read_erratum(graph, fid)
            if note is not None or fields is not None:
                card['erratum'] = note
        if fields is None and len(ids) > 1:
            card['fact_ids'] = ids
        if labels is not None:
            card['labels'] = catalog.project('fact', labels, signals(fid))
            if len(ids) > 1:
                if fields is None:
                    card['facts'] = [{'fact_id': other} for other in ids]
                for member in card.get('facts', []):
                    member['labels'] = catalog.project('fact', labels, signals(member['fact_id']))
        return card

    def emit_facts(ids, entry, hit):
        # An explicit per-object projection must not discard an original ID or
        # replace its label values with those of a different Chinese wording.
        remaining = [fid for fid in ids if fid not in emitted_facts and matches_fact(fid)]
        if not remaining:
            return any(fid in emitted_facts for fid in ids)
        grouped = fields is None or 'facts' in fields or ('fact_ids' in fields and not labels)
        for fid in (remaining[:1] if grouped else remaining):
            if len(response['results']) >= max_rows:
                break
            try:
                if fid == hit.get('fact_id'):
                    fact = hit
                else:
                    raw = graph.get_raw(fid)
                    if raw is None:
                        continue
                    fact = {'kind': 'fact', 'fact_id': fid, 'statement': statement_of(raw), 'score': hit['score']}
                response['results'].append(fact_card(fact, entry, remaining if grouped else [fid]))
            except AmbiguousLegacyFact as exc:
                response.setdefault('unavailable', []).append({'fact_id': fid, 'reason': str(exc)})
        emitted_facts.update(remaining)
        return True

    for hit in ranked:
        if len(response['results']) >= max_rows:
            break
        if hit['kind'] == 'fact':
            fid = hit['fact_id']
            if fid in emitted_facts:
                continue
            entry = links.from_fact(fid) if joint else None
            ids = [fid] if entry is None else [fid] + [other for other in links.for_entry(entry) if other != fid]
            emit_facts(ids, entry, hit)
            continue
        if hit['kind'] == 'root_name':
            fid = hit['_fact']
            if fid not in emitted_facts:
                info = signals(fid).verification()
                if any(g.get('group_id') == hit['_group'] for g in info.get('groups', [])):
                    emit_facts([fid], None, hit)
            continue
        root_key = (hit['module'], hit['name'], hit['revision'])
        if root_key in emitted_roots:
            continue
        emitted_roots.add(root_key)
        linked = links.for_entry(hit) if links else []
        if joint and linked and emit_facts(linked, hit, hit):
            continue
        if alias_scope == 'fact':
            continue
        matching = []
        if alias_scope == 'linked_roots':
            matching = [fid for fid in linked if catalog.matches('fact', legacy, signals(fid))]
            if not matching:
                continue
        hit = formal.current_declaration(root, hit, statuses, include_checks='checks' in lean_fields,
                                         include_stale=bool(filters or (alias_scope == 'all' and legacy)))
        if hit is None:
            continue
        if alias_scope == 'linked_roots':
            hit['matching_fact_ids'] = matching
        read = lambda source: lean_signal(hit, source)
        if alias_scope == 'all' and not catalog.matches('lean', legacy, read):
            continue
        if not catalog.matches('lean', filters or {}, read):
            continue
        hit['fact_ids'] = linked
        card = _select(hit, lean_fields)
        if labels is not None:
            card['labels'] = catalog.project('lean', labels, read)
        response['results'].append(card)
    return response


def _fact_lean(root, signals):
    from .groups import fact_groups
    return fact_groups(root, signals.fact_id)


def read_fact(root, seen, fact_id, with_proof, fields, labels, catalog, revision=None):
    catalog.check_selection('fact', labels)
    _validate_fields(fields, FACT_READ_FIELDS)
    if with_proof and fields is not None and 'proof' not in fields:
        raise ValueError('Include proof in fields when using with_proof=true')
    selected = list(FACT_CARD if fields is None else fields)
    if with_proof and 'proof' not in selected:
        selected.append('proof')
    graph = FactGraph(root)
    needs_text = bool(set(selected) & {'statement', 'proof', 'predecessors', 'external_refs', 'glossary_introduces'})
    if revision is None:
        raw = graph.get_raw(fact_id) if needs_text else None
    else:
        original = graph.files.resolve_fact(fact_id, revision)
        if original.path != graph.files.fact_path(fact_id) and (labels or set(selected) & {'usage', 'lean', 'verification'}):
            raise ValueError('Current labels, usage and verification cannot describe a historical fact revision')
        raw = original.text
    if raw is None and (needs_text or not graph.exists(fact_id)):
        raise ValueError('Unknown fact_id: ' + fact_id)
    seen.add(fact_id)
    row = {'kind': 'fact', 'fact_id': fact_id}
    text_fields = set(selected) & {'statement', 'proof'}
    if text_fields:
        sections = fact_sections(raw, text_fields)
        row.update({key: sections.get(key, '') for key in text_fields})
    if set(selected) & {'predecessors', 'external_refs', 'glossary_introduces'}:
        row.update(parse_frontmatter(raw))
    signals = FactSignals(root, fact_id, raw=raw)
    if 'verification' in selected:
        row['verification'] = signals.verification()
    if 'lean' in selected:
        row['lean'] = _fact_lean(root, signals)
    out = _select(row, selected)
    if fields is None or 'erratum' in selected:
        note = read_erratum(graph, fact_id, raw)
        if note is not None or fields is not None:
            out['erratum'] = note
    if labels is not None:
        out.update(labels=catalog.project('fact', labels, signals), schema_version=catalog.version)
    return out


def read_lean(root, graph_id, module, name, revision, offset, limit, fields, labels, catalog):
    catalog.check_selection('lean', labels)
    _validate_fields(fields, LEAN_READ_FIELDS)
    if labels and (not name or (module and not revision)):
        raise ValueError('For declaration labels supply module/name/revision or graph_id/name')
    if fields is not None:
        if module and revision is None:
            _validate_fields(fields, {'kind', 'module', 'name', 'versions', 'selection_required'})
        elif not name:
            _validate_fields(fields, {'kind', 'graph_id', 'source', 'checked_at', 'receipt_file',
                                      'receipt_sha256', 'root', 'local_declarations', 'local_propositions',
                                      'local_proofs', 'root_has_proof', 'external_references', 'scope',
                                      'nodes', 'edges', 'page', 'verification', 'usage', 'checks'})
        else:
            _validate_fields(fields, LEAN_READ_FIELDS - {'versions', 'selection_required', 'nodes'})
    # A usage request needs the selected version even if the caller hides it.
    requested = None if fields is None else set(fields)
    if requested is not None and labels:
        requested.add('verification')
    if module:
        result = formal.declaration_get(root, module, name, revision, offset=offset, limit=limit,
                                        fields=requested)
    else:
        result = formal.snapshot_get(root, graph_id, name, offset=offset, limit=limit, fields=requested)
    if 'error' in result:
        return result
    if fields is not None and 'checks' in fields and 'checks' not in result:
        result['checks'] = [_select(result, ['graph_id', 'receipt_file', 'receipt_sha256', 'checked_at'])]
    if fields is not None and set(fields) & {'fact_ids', 'usage'}:
        entries = result.get('versions', [])
        node = result.get('node')
        if node and not node.get('external'):
            entry = {**node, 'checks': result.get('checks') or [
                {'receipt_sha256': result['receipt_sha256'], 'receipt_file': result['receipt_file']}]}
            entries = [entry]
        signals = lru_cache(maxsize=None)(lambda fid: FactSignals(root, fid))
        links = _RootLinks(FactGraph(root), entries, signals)
        for entry in entries:
            entry['fact_ids'] = links.for_entry(entry)
        if node:
            result['fact_ids'] = entries[0]['fact_ids'] if entries else []
    if fields is None:
        out = result
    else:
        node = result.get('node', {})
        data = {**node, 'declaration_kind': node.get('kind'), **result}
        if 'verification' in fields and node:
            data['verification'] = node['verification']
        out = _select(data, fields)
        if 'usage' in fields:
            # Private context is consumed and removed by ResearchService.call.
            out['_usage_target'] = {'node': node, 'fact_ids': result.get('fact_ids', [])}
    if labels is not None:
        out.update(labels=catalog.project('lean', labels, lambda source: lean_signal(result['node'], source))
                   if labels else {}, schema_version=catalog.version)
    return out
