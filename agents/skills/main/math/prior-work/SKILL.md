---
name: prior-work
description: "Survey the project's existing mathematical results and related literature before choosing the first main proof route. Check the earlier survey when resuming and investigate material gaps. Record sources, applicable results and promising techniques."
---

> 本技能落实[研究工作约定中的前期调研](../../../../contracts/main_agent.md#数学工作)。当前 AI 可以亲自完成，也可在已授权任务内使用宿主原生代理。调研深度依本题的数学需要和已授权范围决定。

> 路径约定：普通资料沿用任务给定位置，调用文件工具须写全相对唯一data_root的准确路径；目录不形成独立成果库。查中文事实显式用kind=fact，定义只取当前命题及明确前驱。

# prior-work — survey the field before choosing a route

Find the exact results already available in the project and the related
literature. Look for related problems, known cases, conditional results, and
technical lemmas that bear on the goal. Read how the useful sources establish
their results and identify the assumptions and mechanisms each prospective
application needs.

## When

- **At the start of a new problem**, read any applicable project guidance and
  finish the first survey before selecting the first main proof route. Focus
  the search on the authorized question and the techniques that could apply.
- **When resuming**, read the existing survey and trace the results that matter
  to the current goal. Extend the survey when a new question or a substantial
  obstruction leaves a gap.

## Who does what

The current AI may search, read papers, derive mathematics and write the survey.
Use native host agents only when a specific direction benefits from independent
work. Create a clear `task_create` package, bind the real run through
`task_start`, and return notes plus genuine tool receipts through `task_result`.
No fixed helper/worker hierarchy or minimum concurrency is required. Review the
decisive sources yourself before adopting a transfer claim; search or download
only within the authorized task and budget.

## The folder

```
literature/
  SURVEY.md                    the survey and the candidate routes — you write it
  papers/<arxiv_id>.pdf|.txt   every paper read: the PDF, its text extracted once
  notes/<arxiv_id>.md          one note per paper, in the fixed form below
```

One shared copy per data_root: a paper downloaded here is never downloaded again, and
workers read `literature/papers/` too.

## How to search

1. **Check project results first.** Read the current project materials and
   use `fact_search(kind="fact")` and `fact_get` when the project has a
   knowledge base. Consult `gm_search` and `gm_get` for earlier findings and
   open questions. Record the exact result and its source or version.
2. **`search_arxiv_theorems` is the primary tool.** Phrase queries as complete
   mathematical statements when possible, but also query by mechanism ("a
   compactness argument that survives losing X") when that targets the gap
   better. Each hit returns the verbatim theorem text plus `arxiv_id` and
   `theorem_id` — those identifiers are how you pull the exact paper.
3. **Search wide.** Do not restrict yourself to the surface vocabulary of the
   problem: nearby variants, stronger and weaker hypotheses, other fields, and
   proof-level or theory-level analogies are all fair game whenever they
   plausibly transfer to the same missing mechanism — say what the transfer
   idea is. Do not stop after the first plausible hit.
4. **Fall back to the built-in web search** when the theorem search comes up
   weak — for specific results, terminology, standard references, canonical
   constructions, and the papers that cite a key paper.
5. **An errored search is an outage, not absence.** The search tool returns an
   explicit `error` with empty results when the service is down; never turn
   that into "nothing in the literature". Retry or use the fallback.

When known counterexamples or obstructions could constrain the proposed
statement, search for the precise assumptions and conclusions that distinguish
them from the current goal.

## Read what you find — this is where the value is

- **A useful hit is a paper to read, not a snippet to quote.** Download the
  exact paper into `literature/papers/`, extract its text **once** (keep the
  `.txt` beside the PDF), and read the relevant part before relying on the
  result. Later passes read the saved text — never re-extract the same paper, and never
  grep the folder recursively as a substitute for search.
- Check any applicable project guidance about superseded or excluded sources.
- **Cite the current version.** Check the latest arXiv version and any
  corrigendum before relying on a stated range or constant. Record the version with every reference.
- **Read the proof, not just the statement**, and extract the techniques,
  reductions, and constructions that could carry over to the target.
- **Expand the definitions from the paper's own context** and check the result
  actually applies in this setting — the same words often mean different
  things in different subfields.
- **A partial result gets a failure analysis**: which extra hypotheses its
  method needs, where the proof breaks without them, and what obstruction that
  reveals. Do not just force the object to satisfy the extra hypotheses.
- Investigate the literature relevant to a proposed method and record the
  source, assumptions and expected obstruction at the depth the problem warrants.

## The helper's brief and its note

Hand each helper one direction, the seed hits (ids) you already have, the
folder paths, the do-not-cite section, and this form for every paper it
reads — `literature/notes/<arxiv_id>.md`:

```
title · authors · arxiv id · version read · date
Exact statements used (theorem numbers, hypotheses verbatim)
Mechanism of the proof, in a paragraph
What the method needs (hypotheses, structure, inputs)
How far it gets toward our goal, and where it breaks
Techniques that might transfer, each with the transfer idea
Do-not-cite check · open questions · what was searched and not found
```

## SURVEY.md — the detailed survey

Dated at the top, revised in place with a dated revision note whenever a later
pass changes the picture. It holds the mathematics; route *status* lives on
the board, never here in a second copy.

1. **The problem in the field's terms** — standing definitions, how the goal
   relates to what is known, the precise sense in which it is open.
2. **Known results** — the strongest results toward the goal, each stated
   exactly with hypotheses, `arxiv_id`, theorem number and version; and what
   is known to fail.
3. **Key papers and how they do it** — per paper: the mechanism, what it
   needs, how far it gets, where it breaks for this goal.
4. **Technique inventory** — each technique: what it does, why it works, its
   exact applicability and limits, the identifiers, how it might connect to
   the problem.
5. **Candidate routes** — for techniques worth pursuing, record the transfer
   idea, first needed result and expected obstacle. Choose a first probe if
   it would clarify the mathematical obstacle.
6. **Obstructions, negative results, near-misses** met on the way; **open
   threads**; the queries tried that found nothing.

## Sync with the board

- Link relevant candidate routes to their sources in `ROUTES.md` when the
  task uses a route board. Mark untested candidates as such and probe the
  statements most likely to clarify the obstacle.
- Use global memory (`gm_add`, kind `direction` or `plan`) for findings worth
  sharing across tasks. Keep literature notes traceable and check the
  applicability of the cited results when they enter a proof.
