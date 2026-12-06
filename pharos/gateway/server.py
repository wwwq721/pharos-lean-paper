"""Shared research tools; every call uses the common ResearchService context."""
from __future__ import annotations

import json
from pathlib import Path
import time
from typing import Any, Dict, List, Literal, Optional

from pharos.request import CURRENT, ReviewPending


def _context():
    context = CURRENT.get()
    if not context or 'data_root' not in context:
        raise RuntimeError('Research tools require the common ResearchService context')
    return context


def _data_root() -> Path:
    return Path(_context()['data_root']).resolve()


def _author() -> str:
    return _context()['author']


def _gm():
    from pharos.core.global_memory import GlobalMemory
    return GlobalMemory(_data_root())


def _fg():
    from pharos.core import FactGraph
    return FactGraph(_data_root())


def _verify(statement: str, proof: str) -> Dict[str, Any]:
    return _context()['reviewer'](statement, proof)


def agent_guidance(entry: Optional[str] = None, module: Optional[str] = None,
                   route: Optional[str] = None, path: Optional[str] = None,
                   offset: int = 0, limit: int = 4000,
                   expected_sha256: Optional[str] = None) -> Dict[str, Any]:
    """List the use and modify entry points, or read the installed guide with entry=use or modify.
    For specialised instructions, choose the module mentioned in the guide, a route, then a listed file.
    Pagination uses character offsets. Use the returned raw-file sha256 as expected_sha256 on later pages.
    Only declared public program resources can be read. No research data or site settings are opened."""
    from pharos.resources import guidance

    return guidance(entry=entry, module=module, route=route, path=path,
                    offset=offset, limit=limit, expected_sha256=expected_sha256)


def gm_add(
    kind: str,
    claim: str,
    evidence: str = "",
    verifiable: Optional[bool] = None,
    glossary: Optional[Dict[str, str]] = None,
    links: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Publish a finding to shared global memory (claim + evidence). Verifiable
    kinds (conclusion/example/counterexample/proof_attempt) require explicit
    evidence; judgments (plan/direction/obstacle) do
    not. Define symbols and include the actual evidence and scope."""
    entry_id = _gm().append(
        kind, claim=claim, evidence=evidence, author=_author(),
        verifiable=verifiable, glossary=glossary, links=links,
    )
    return {"id": entry_id, "kind": kind}


_SNIPPET = 300


def gm_search(query: str, kinds: Optional[List[str]] = None, limit: int = 12,
              limit_per_kind: int = 10) -> Dict[str, Any]:
    """BM25 over shared global-memory findings. Use to reuse others' results,
    avoid duplicate work, and learn which paths already failed.

    Returns the best ``limit`` hits **across all kinds** (default 12), ranked,
    plus ``counts_by_kind`` — how many matched per kind — so you can see where
    to dig: pass ``kinds=[...]`` (and a larger ``limit``) to look at one kind
    closely. **Hits are summaries** — id, kind, author, claim, and the first
    few hundred characters of evidence — so a round of searching does not
    flood your context with whole proofs; ``gm_get(id)`` the few you need."""
    raw = _gm().search(query, kinds=kinds, limit_per_kind=limit_per_kind)
    hits: List[Dict[str, Any]] = []
    for kind in raw["results_by_kind"].values():
        for hit in kind["results"]:
            e = hit["entry"]
            ev = str(e.get("evidence") or "")
            hits.append({"score": hit["score"], "id": e.get("id"), "kind": e.get("kind"),
                         "author": e.get("author"), "status": e.get("status"),
                         "fact_id": e.get("fact_id"), "claim": e.get("claim"),
                         "evidence": ev[:_SNIPPET] + ("…" if len(ev) > _SNIPPET else "")})
    hits.sort(key=lambda h: -h["score"])
    return {"query": query, "results": hits[:max(0, int(limit))],
            "counts_by_kind": {k: v["count"] for k, v in raw["results_by_kind"].items() if v["count"]}}


def gm_get(entry_id: str) -> Dict[str, Any]:
    """The full global-memory entry for one id you found with ``gm_search`` —
    the whole evidence, glossary, links. Fetch only the entries you need;
    never page through memory with it."""
    e = _gm().get(entry_id)
    return {"entry": e} if e else {"entry": None, "error": f"no entry {entry_id!r}"}


def fact_submit(
    statement: str,
    proof: str,
    predecessors: Optional[List[str]] = None,
    glossary_introduces: Optional[Dict[str, str]] = None,
    intuition: str = "",
    source_id: Optional[str] = None,
    external_refs: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """The only way to write a fact. Calls the verifier and writes the node IFF
    accepted. On reject, returns repair hints without creating a fact. Cite the
    returned ``fact_id`` in downstream proofs.

    Once a verdict exists, the verification outcome is **always** recorded to
    global memory (kind ``verification``) — accept, reject, or accept-but-write-
    failed — so a verdict is never stored by nobody (the verifier is stateless;
    this worker tool persists it). ``source_id`` optionally links to the
    global-memory finding being promoted.

    When your proof cites an external (published) result, pass it in
    ``external_refs`` as a structured entry — e.g.
    ``{"key": "HL26", "authors": ["Han", "Liu"], "title": "...",
    "arxiv": "2603.03817", "year": 2026, "cited_for": "Theorem 1.2"}`` (ground it
    with ``search_arxiv_theorems``). This is captured on the fact so the
    literature the proof leans on stays traceable; it is mutable metadata and
    does not affect the ``fact_id``."""
    from pharos.core.journal import FindingJournal

    fg = _fg()
    journal = FindingJournal(_data_root())

    try:
        result = _verify(statement, proof)
    except ReviewPending as pending:
        return {'accepted': False, 'status': 'review_pending', 'task_id': pending.task['task_id'],
                'task': pending.task, 'next_action': 'Dispatch the task through its selected executor, then review_complete'}
    except Exception as e:
        # Record failed verification attempts as well as completed verdicts.
        journal.append("verification", claim=statement, evidence=f"verify error: {e}",
                  author=_author(), verifiable=False, verdict="error", fact_id=None)
        return {"accepted": False, "verdict": "error", "error": str(e)}
    if not isinstance(result, dict):
        return {"accepted": False, "verdict": "error",
                "error": f"verify service returned a non-dict body ({type(result).__name__})"}
    verdict = result.get("verdict")
    report = result.get('verification_report', {})
    accepted = (verdict == "correct" and isinstance(report, dict)
                and isinstance(report.get('summary'), str) and bool(report['summary'].strip())
                and report.get('critical_errors') == [] and report.get('gaps') == [])
    run_id = result.get("run_id")
    verify_log = result.get('verify_log') or (str(_data_root() / "verifier" / "runs" / run_id / "log.md")
                  if run_id else None)

    # Preserve the verification trace even when writing the fact fails.
    fact_id = None
    write_error = None
    if accepted:
        try:
            fact_id = fg.add(
                author=_author(), statement=statement, proof=proof,
                predecessors=predecessors, glossary_introduces=glossary_introduces,
                intuition=intuition, external_refs=external_refs,
                reviewed_predecessors=_context().get('reviewed_predecessors'),
                exact_reuse=True,
            )
        except Exception as e:
            write_error = str(e)

    journal.append(
        "verification",
        claim=statement,
        evidence="verdict: correct" if accepted else (result.get("repair_hints") or "verdict: wrong"),
        author=_author(),
        verifiable=False,
        links={"source_id": source_id, "predecessors": predecessors or []},
        verdict=verdict,
        fact_id=fact_id,
        write_error=write_error,
        verification_report=result.get("verification_report"),
        verify_log=verify_log,
    )

    if not accepted:
        return {
            "accepted": False,
            "verdict": verdict,
            "repair_hints": result.get("repair_hints"),
            "verification_report": result.get("verification_report"),
            "verify_log": verify_log,
        }
    if write_error:
        return {"accepted": False, "fact_id": None, "write_error": write_error,
                "verify_log": verify_log}
    return {"accepted": True, "fact_id": fact_id, "verify_log": verify_log}


def fact_search(query: str, limit: int = 10, verification: Optional[str] = None, *,
                kind: str = 'all', include_internal: bool = False,
                fields: Optional[List[str]] = None, labels: Optional[List[str]] = None,
                filters: Optional[Dict[str, Any]] = None,
                schema_version: Optional[str] = None) -> Dict[str, Any]:
    """Rank Chinese facts and exported Lean declarations. Select labels and fields independently.

    Use knowledge_catalog for current label IDs, evidence, meanings and rule versions.
    Section objects, key fact or lean, gives search_fields for the selected object.
    A default Chinese fact card includes erratum when a project note exists for that version.
    Include erratum in an explicit field selection to see the note and any replacement locator.
    filters maps label IDs to required values (all must match). labels controls which
    label values to display. With kind=all, only applicable object types are searched.
    An explicit Lean filter can match a recorded stale or historical version. Each
    version prefers a current valid check when one exists.
    fields selects each row's content; kind=fact, fields=["fact_id","statement"]
    returns those two fields, without a proof or status. With kind=all, fields unique
    to one object type select that type; a mix of fact-only and Lean-only fields yields
    separate rows. Keep returned schema_version
    to repeat the same rules. Exact Lean declarations use module/name/revision.
    Discover compatible verification filters via knowledge_catalog(section="aliases").
    """
    from pharos.knowledge.query import search
    try:
        return search(_data_root(), _context()['seen'], query, limit, verification, kind,
                      include_internal, fields, labels, filters, schema_version)
    except ValueError as exc:
        return {'error': str(exc), 'results': []}


def fact_get(fact_id: Optional[str] = None, with_proof: bool = False, *,
             graph_id: Optional[str] = None, module: Optional[str] = None,
             name: str = '', revision: Optional[str] = None,
             offset: int = 0, limit: int = 100, fields: Optional[List[str]] = None,
             labels: Optional[List[str]] = None, schema_version: Optional[str] = None,
             kind: Optional[str] = None, node_id: Optional[str] = None,
             document: Optional[str] = None, document_id: Optional[str] = None,
             document_revision: Optional[str] = None, label: Optional[str] = None) -> Dict[str, Any]:
    """Read one fact_id[/mathematical revision], declaration module/name[/revision], or check graph_id[/name].

    A Chinese fact returns the original statement, with erratum when that version has a reading note.
    Follow erratum.replacement.fact_id to open a separately reviewed revision. Request fields such as proof,
    predecessors, verification, lean or usage explicitly. Usage scans declared references
    and verified frozen non-review task inputs. Unconfirmable records include their reason in usage.unavailable.
    An archived Chinese revision supports its original mathematical text fields. Use knowledge_catalog for labels and fact_evidence or
    relation_list/relation_get to read one version-bound piece of evidence. Look up
    objects/fact or objects/lean in knowledge_catalog for read_fields. A module/name
    without revision lists candidates; declaration labels require a specific node.
    For a selected declaration, fields=["verification"] includes its own proof_status.
    """
    from pharos.knowledge.catalog import get_catalog
    from pharos.knowledge.query import read_fact, read_lean, read_blueprint_node
    has_blueprint = kind == 'blueprint_node' or any(value is not None for value in
        (node_id, document, document_id, document_revision, label))
    if has_blueprint:
        if kind not in (None, 'blueprint_node') or any(value is not None for value in (fact_id, graph_id, module)) or name or revision or with_proof:
            return {'error':'Blueprint node selection cannot be mixed with fact or Lean selectors'}
        try:
            return read_blueprint_node(_data_root(), node_id=node_id, document=document, document_id=document_id,
                                       document_revision=document_revision, label=label, fields=fields)
        except (ValueError, OSError) as exc:
            return {'error':str(exc)}
    if kind is not None:
        return {'error':'Unsupported object kind for this selector'}
    if sum(selector is not None for selector in (fact_id, graph_id, module)) != 1:
        return {'error': 'Select exactly one of fact_id, module/name/revision, or graph_id/name'}
    try:
        root = _data_root()
        catalog = get_catalog(schema_version)
        if fact_id is not None:
            if name:
                raise ValueError('fact_id cannot be combined with a Lean name')
            return read_fact(root, _context()['seen'], fact_id, with_proof, fields, labels, catalog, revision)
        if with_proof:
            raise ValueError('with_proof requires a Chinese fact_id')
        if module is not None and not (module and name):
            raise ValueError('A declaration selector requires module and name')
        if graph_id is not None and revision is not None:
            raise ValueError('A snapshot selector cannot include revision')
        return read_lean(root, graph_id, module, name, revision, offset, limit, fields, labels, catalog)
    except ValueError as exc:
        return {'error': str(exc)}


def knowledge_catalog(schema_version: Optional[str] = None, section: Optional[str] = None,
                      key: Optional[str] = None) -> Dict[str, Any]:
    """Discover labels, relations and evidence kinds, meanings, rules, and source bindings.
    Choose a section (objects, labels, relations, evidence, aliases), optionally one key. Omit the version
    for current definitions; supply a returned schema_version to inspect its frozen meaning."""
    from pharos.knowledge.catalog import get_catalog
    try:
        return get_catalog(schema_version).describe(section, key)
    except ValueError as exc:
        return {'error': str(exc)}


def relation_list(fact_id: Optional[str] = None, relation_type: str = '', labels: Optional[List[str]] = None,
                  filters: Optional[Dict[str, Any]] = None, offset: int = 0, limit: int = 20,
                  schema_version: Optional[str] = None, include_history: bool = False,
                  node_id: Optional[str] = None, document: Optional[str] = None,
                  document_id: Optional[str] = None, document_revision: Optional[str] = None,
                  label: Optional[str] = None, group_id: Optional[str] = None,
                  module: Optional[str] = None, name: Optional[str] = None,
                  revision: Optional[str] = None) -> Dict[str, Any]:
    """List exact correspondence groups or Blueprint relations. Group, member and node selectors intersect.

    A member revision requires both its module and name. Blueprint-only document selectors
    cannot be mixed with correspondence-group selectors. Pagination preserves complete groups.
    """
    from pharos.knowledge.relations import list_relations, list_blueprint_relations
    try:
        if relation_type.startswith('blueprint_'):
            if any(x is not None for x in (group_id, module, name, revision)):
                raise ValueError('Group and member selectors require lean_correspondence')
            if schema_version not in (None, '3'):
                raise ValueError('Blueprint relations require schema version 3')
            if labels or filters or include_history:
                raise ValueError('Labels, filters and history are not supported on Blueprint source edges')
            return list_blueprint_relations(_data_root(), relation_type, fact_id=fact_id, node_id=node_id,
                document=document, document_id=document_id, document_revision=document_revision,
                label=label, offset=offset, limit=limit)
        if any(x is not None for x in (document, document_id, document_revision, label)):
            raise ValueError('Document selectors require a Blueprint relation type')
        if any(x is not None and not x.strip() for x in (group_id, module, name, revision, node_id)):
            raise ValueError('Group, member and node selectors cannot be empty')
        group_selection = any(x is not None for x in (group_id, module, name, revision, node_id))
        if group_selection and relation_type != 'lean_correspondence':
            raise ValueError('Group, member and node selectors require lean_correspondence')
        if revision is not None and (not module or not name):
            raise ValueError('Member revision requires module and name')
        if relation_type != 'lean_correspondence' and not fact_id:
            raise ValueError('fact_id is required for this relation type')
        return list_relations(_data_root(), fact_id=fact_id, relation_type=relation_type, labels=labels,
                              filters=filters, offset=offset, limit=limit, schema_version=schema_version,
                              include_history=include_history, group_id=group_id, module=module,
                              name=name, revision=revision, node_id=node_id)
    except (ValueError, OSError) as exc:
        return {'error':str(exc)}


def relation_get(relation_id: str, labels: Optional[List[str]] = None,
                 evidence: Optional[str] = None, detail: str = 'summary',
                 offset: int = 0, limit: int = 2000, schema_version: Optional[str] = None,
                 artifact_sha256: Optional[str] = None) -> Dict[str, Any]:
    """Read one exact relation and requested labels. Add one evidence kind from
    knowledge_catalog; detail=summary or raw selects a summary or a character page.
    For group receipt raw pages, use artifact_sha256 from the receipt summary on every page."""
    from pharos.knowledge.relations import get_relation
    try:
        return get_relation(_data_root(), relation_id=relation_id, labels=labels, evidence=evidence,
                            detail=detail, offset=offset, limit=limit, schema_version=schema_version,
                            artifact_sha256=artifact_sha256)
    except ValueError as exc:
        return {'error': str(exc)}


def fact_evidence(evidence: str, fact_id: Optional[str] = None, detail: str = 'summary',
                  offset: int = 0, limit: int = 2000, schema_version: Optional[str] = None,
                  revision: Optional[str] = None, graph_id: Optional[str] = None, name: str = '',
                  artifact_sha256: Optional[str] = None) -> Dict[str, Any]:
    """Read one evidence kind for a fact_id or a declaration in a particular check (graph_id + name).
    Discover kinds with knowledge_catalog. Select summary or a raw character page.
    For group receipt raw pages select artifact_sha256 from the summary.
    For later pages repeat the returned revision and schema_version with the same selector, detail and kind."""
    from pharos.knowledge.evidence import get_fact_evidence
    try:
        if (fact_id is None) == (graph_id is None):
            raise ValueError('Select exactly one of fact_id or graph_id/name')
        if graph_id is not None:
            if artifact_sha256 is not None:
                raise ValueError('graph_id already selects a single receipt')
            from pharos.knowledge.declaration_evidence import get_declaration_evidence
            return get_declaration_evidence(_data_root(), graph_id, name, evidence, detail=detail,
                                            offset=offset, limit=limit, schema_version=schema_version,
                                            revision=revision)
        if name:
            raise ValueError('A declaration name requires graph_id')
        return get_fact_evidence(_data_root(), fact_id=fact_id, evidence=evidence, detail=detail,
                                 offset=offset, limit=limit, schema_version=schema_version, revision=revision,
                                 artifact_sha256=artifact_sha256)
    except ValueError as exc:
        return {'error': str(exc)}


def lean_check(source: str, theorem: str, fact_id: Optional[str] = None,
               correspondence: str = '', timeout: float = 180,
               review_correspondence: bool = True, document: Optional[str] = None,
               node_id: Optional[str] = None, stage: str = 'statement',
               proof_id: Optional[str] = None, paper_only: Optional[bool] = None,
               mode: Literal['proof', 'statement', 'declaration'] = 'proof') -> Dict[str, Any]:
    """Check a named Lean declaration from source in the configured Lake project.

    Select proof, proposition statement, or declaration-only checking with mode.
    Pass document to use the same Blueprint node and phase check as blueprint_check.
    A document check keeps its receipt private by default. Set paper_only=false
    to register a declaration from an explicitly selected research document.
    """
    return _run_formal(source, theorem, fact_id, timeout,
                       review_correspondence, document, node_id, stage, proof_id, paper_only, mode=mode)


def lean_statement(source: str, theorem: str, fact_id: Optional[str] = None,
                   correspondence: str = '', timeout: float = 180,
                   review_correspondence: bool = True, document: Optional[str] = None,
                   node_id: Optional[str] = None, stage: str = 'statement',
                   proof_id: Optional[str] = None, paper_only: Optional[bool] = None) -> Dict[str, Any]:
    """Check a named Lean proposition in the configured Lake project.

    Pass document to select an exact Blueprint node and phase, with a private
    receipt unless you explicitly select research registration.
    The receipt reports Lean's proof status separately from statement checking.
    """
    return _run_formal(source, theorem, fact_id, timeout,
                       review_correspondence, document, node_id, stage, proof_id, paper_only, mode='statement')


def _run_formal(source, theorem, fact_id, timeout, review_correspondence,
                document, node_id, stage, proof_id, paper_only, *, mode):
    from pharos.integrations import lean_check as execution

    if paper_only is None:
        paper_only = document is not None
    root = _data_root()
    scope = {'document': document, 'node_id': node_id, 'stage': stage, 'proof_id': proof_id, 'fact_id': fact_id}
    try:
        deadline = execution.resolve_deadline(timeout)
        if document is None:
            if node_id is not None or stage != 'statement' or proof_id is not None or paper_only:
                raise ValueError('Blueprint node, proof phase and paper_only require a registered document')
            result = execution.check_declaration(root, source=source, theorem=theorem,
                project=_context().get('config', {}).get('lean_project'),
                runtime_root=_context().get('config', {}).get('runtime_root'),
                mode=mode, timeout=timeout, deadline=deadline, failure_scope=scope)
            if 'declaration' in result:
                with execution.published_evidence(result):
                    _publish_research_check(root, result, deadline)
                    execution.check_deadline(deadline, 'declaration_binding')
        else:
            from pharos.blueprint.checks import check_blueprint_node
            result = check_blueprint_node(root, document=document, node_id=node_id,
                source=source, theorem=theorem, stage=stage, proof_id=proof_id, mode=mode,
                timeout=timeout, deadline=deadline, publish_declaration=not paper_only,
                publisher=_publish_research_check, fact_id=fact_id)
        result.update(document=document, fact_id=fact_id,
                      correspondence_status='not_reviewed', linked=False)
        if fact_id:
            result['next_action'] = 'group_correspondence_review_required'
            if review_correspondence:
                result['correspondence_review'] = {'status':'not_requested',
                    'reason':'Call lean_review with the complete group and source scopes'}
        if not paper_only and result['status'] in {'checked', 'formalized', 'verified'}:
            receipt = result.get('receipt', {})
            with execution.published_evidence(result):
                try:
                    _log_lean_verification(root, claim='Lean check: ' + theorem,
                        evidence=receipt.get('error') or 'status: ' + result['status'],
                        verifiable=False, author=_author(), fact_id=fact_id,
                        links={'source':source, 'receipt':receipt.get('result')}, method='lean',
                        status=result['status'], linked=False, write_deadline=min(deadline, time.monotonic() + 0.25))
                except OSError as exc:
                    result['verification_log_error'] = str(exc)
                execution.check_deadline(deadline, 'verification_recording')
        return result
    except TimeoutError as exc:
        result = execution.timeout_response(root, exc, source=source, theorem=theorem, mode=mode,
            paper_only=paper_only, scope=scope,
            default_stage='blueprint_check' if document is not None else 'lean_execution')
        return {**result, 'fact_id': fact_id}
    except (OSError, ValueError, TypeError) as exc:
        return {'status':'error', 'linked':False, 'fact_id':fact_id, 'error':str(exc)}


def _publish_research_check(root, result, deadline):
    try:
        from pharos.integrations.formal import publish_declaration_check
    except ModuleNotFoundError as exc:
        if exc.name not in {'pharos.integrations.formal', 'pharos.core.factgraph'}:
            raise
        # The execution receipt already exists and is discoverable when the
        # knowledge catalog is available again.
        return False
    publish_declaration_check(root, result, deadline)
    return True


def _log_lean_verification(root, **entry):
    try:
        from pharos.core.journal import FindingJournal
    except ModuleNotFoundError as exc:
        if exc.name != 'pharos.core.journal':
            raise
        return
    FindingJournal(root).append('verification', **entry)


def lean_review(fact_id: str, coverage: str = 'exact',
                source_scopes: Optional[List[Dict[str, Any]]] = None,
                members: Optional[List[Dict[str, str]]] = None,
                explanation: str = '') -> Dict[str, Any]:
    """Request independent review of the full versioned Blueprint declaration group.

    Each member selects an actual graph_id and declaration name. Paper-only
    evidence also supplies receipt_file, receipt_sha256, source and source_sha256.
    Each scope selects the exact registered document, node, phase and proof where relevant.
    """
    if not source_scopes or not members:
        return {'status':'error', 'fact_id':fact_id,
                'error':'Provide complete source_scopes and graph_id/name members for group review'}
    try:
        from pharos.integrations.formal import review_blueprint_group
        return review_blueprint_group(_data_root(), fact_id=fact_id,
            source_scopes=source_scopes, members=members, explanation=explanation,
            coverage=coverage, reviewer=_verify)
    except ReviewPending as pending:
        return {'accepted': False, 'status': 'review_pending', 'task_id': pending.task['task_id'],
                'task': pending.task, 'next_action': 'Dispatch the independent review, then call review_complete'}
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return {'status':'error', 'fact_id':fact_id, 'error':str(exc)}


def fact_revoke(fact_id: str, reason: str, confirm: bool = False) -> Dict[str, Any]:
    """Cascade-revoke a wrong fact and everything that depends on it —
    destructive, main-agent only, and **two-step**: without ``confirm`` it only
    lists what would go (each dependent with its statement) so you can see what
    the cascade sweeps; call again with ``confirm=True`` to do it. A dependent
    whose statement is still valuable is re-proved afterwards (assign a worker),
    not spared: as written it stands on a wrong fact."""
    from pharos.core.factgraph import statement_of

    fg = _fg()
    try:
        exists = fg.exists(fact_id)
    except ValueError as exc:
        return {"error": str(exc)}
    if not exists:
        return {"error": f"unknown fact_id {fact_id!r}"}
    cascade = [fact_id] + fg.descendants(fact_id)
    if not confirm:
        return {"would_revoke": [{"fact_id": f, "statement": statement_of(fg.get_raw(f) or "")}
                                 for f in cascade],
                "count": len(cascade), "confirm": False}
    return {"revoked": fg.revoke(fact_id, reason=reason)}


def search_arxiv_theorems(query: str, num_results: int = 10) -> Dict[str, Any]:
    """Semantic search over arXiv theorem statements (Matlas). Returns
    **verbatim, as-published** theorem / lemma / definition statements — statement
    fidelity matters for math reasoning and citation checking. Phrase the query as
    a *complete mathematical statement* when possible. Returns ranked results,
    each with ``title``, the full ``theorem`` text, ``arxiv_id``, and the in-paper
    ``theorem_id``. External HTTP, no auth; on outage returns an ``error`` and
    empty ``results`` (retry / fall back to built-in web search)."""
    _context()
    from pharos.integrations.matlas import search
    return search(query, num_results=num_results)


_TOOLS = {
    "agent_guidance": agent_guidance,
    "gm_add": gm_add,
    "gm_search": gm_search,
    "gm_get": gm_get,
    "lean_check": lean_check,
    "lean_statement": lean_statement,
    "lean_review": lean_review,
    "fact_submit": fact_submit,
    "fact_search": fact_search,
    "fact_get": fact_get,
    "knowledge_catalog": knowledge_catalog,
    "relation_list": relation_list,
    "relation_get": relation_get,
    "fact_evidence": fact_evidence,
    "fact_revoke": fact_revoke,
    "search_arxiv_theorems": search_arxiv_theorems,
}

# These hints describe what the implementations actually do. They are metadata
# for MCP clients, not an authorization layer; roles.py remains authoritative.
_TOOL_ANNOTATIONS = {
    "agent_guidance": dict(readOnlyHint=True),
    "gm_add": dict(readOnlyHint=False, destructiveHint=False),
    "gm_search": dict(readOnlyHint=True),
    "gm_get": dict(readOnlyHint=True),
    "lean_check": dict(readOnlyHint=False, destructiveHint=False),
    "lean_statement": dict(readOnlyHint=False, destructiveHint=False),
    "lean_review": dict(readOnlyHint=False, destructiveHint=False),
    "fact_submit": dict(readOnlyHint=False, destructiveHint=False),
    "fact_search": dict(readOnlyHint=True),
    "fact_get": dict(readOnlyHint=True),
    "knowledge_catalog": dict(readOnlyHint=True),
    "relation_list": dict(readOnlyHint=True),
    "relation_get": dict(readOnlyHint=True),
    "fact_evidence": dict(readOnlyHint=True),
    "fact_revoke": dict(readOnlyHint=False, destructiveHint=True),
    "search_arxiv_theorems": dict(readOnlyHint=True, openWorldHint=True),
}
