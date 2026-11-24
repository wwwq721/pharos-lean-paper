---
name: query-memory
description: "Recall what is already known — your own prior reasoning, the swarm's shared findings (including dead ends and verifier feedback), and the verified facts — before doing new work. Use when prior conclusions, examples, dead branches, verification outcomes, or verified results may inform the current question, claim, subgoal, or branch decision."
---

> 本技能是在已授权任务内按需选用的方法。当前 AI 可以亲自推理或使用宿主原生代理；main/worker/helper 仅指任务职责。时限、额度与具体任务优先，不自动派发、补满并发或创建 Goal；论文与报告由用户触发。

# Query Memory

Before spending effort, check what already exists. There are three places to
look, in the three-memory model:

1. **The current task and supplied notes**: read its actual input/results and
   the notes explicitly provided under materials; do not assume a private
   directory or inspect another task's unrelated working notes.
2. **Global memory** (shared findings): `gm_search(query, kinds=...)` over the
   swarm's findings. Especially useful kinds:
   - `dead_end` / `obstacle` — paths that already died (skip them);
   - `verification` — outcomes of others' `fact_submit` (learn from rejections);
   - `conclusion` / `example` / `counterexample` / `plan` — others' results to build on.
   Search through `gm_search` — it is indexed and cheap, and returns the best
   12 **summaries** across kinds (id, claim, a short evidence snippet) plus
   how many matched per kind; pass `kinds=[...]` and a larger `limit` to look
   at one kind closely. Read the hits, then `gm_get(id)` only the few entries
   you actually need in full. Do not grep the
   `global_memory/<kind>.jsonl` files: they grow to tens of MB.
   Open a jsonl directly only to read one entry you
   already identified.
3. **Fact graph** (verified truth): `fact_search(query, kind="fact")` (BM25 over the reviewed
   prose facts) to find results you can cite or that show your subgoal is already
   proved. For a short list select `fields=["fact_id", "statement"]`. Discover
   filters and their meanings with `knowledge_catalog`. Read the original
   statement, proof, and definitions with `fact_get` and the selected fields.
   Use `relation_list/relation_get` for one cited relation and its evidence. Resolve
   symbols from that fact and explicitly cited predecessors, never a global
   glossary. For exact Lean statements use `fact_search(query, kind="lean")`
   and `fact_get` with module/name/revision or graph_id/name; those entries
   are not prose fact IDs or automatically reviewed correspondences.

## Procedure

1. Obey the current prompt's restrictions first. If it forbids a direction, file,
   or search, that overrides default recall. If it recommends specific results or
   directions, raise their priority.
2. Start with the cheapest relevant source: your own local memory for your
   context; `gm_search` for the swarm's findings; the fact graph for verified
   building blocks.
3. Prefer a narrow, targeted query (specific `kinds`, a sharp query string) over
   reading everything.
4. **Material boundary:** use the shared tools and the materials explicitly
   relevant to this task. Do not infer authority from a folder name or scan
   unrelated task notes. All accepted facts and Lean evidence share one data root.

## Retrieval priority

- A relevant **verified fact** (fact graph) is the strongest hit — you can build
  on it directly by citing its `fact_id`.
- A sibling's **`dead_end`/`obstacle`** saves you from re-walking a dead path.
- A sibling's **`verification`** rejection tells you why a similar claim failed.
- A `conclusion`/`example`/`counterexample` is awareness — useful, but **never a
  brick** (only facts are). Re-verify anything you intend to build on.

## Output

Record consequential uses through explicit task material references or the
actual proof's predecessors. Searching is not mathematical use. Do not create
a duplicate finding merely to log that a result was read.

## Tools

- `gm_search` (recall shared findings; BM25 over global memory)
- `fact_search` (recall verified facts; BM25 over the fact graph — novelty + citation lookup)
- `fact_get` (one fact's statement, or its proof with `with_proof=True`)
- task results and supplied notes are read from their exact task/material locations
