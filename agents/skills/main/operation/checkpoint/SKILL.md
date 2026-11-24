---
name: checkpoint
description: "A complete strategy snapshot for a substantive transition or handoff, preserving key theorems, routes, evidence and open questions; no automatic timer or research dispatch."
---

> 本技能是在已授权任务内按需选用的方法。当前 AI 可以亲自推理或使用宿主原生代理；main/worker/helper 仅指任务职责。时限、额度与具体任务优先，不自动派发、补满并发或创建 Goal；论文与报告由用户触发。

> 路径约定：普通资料沿用任务给定位置，调用文件工具须写全相对唯一data_root的准确路径；目录不形成独立成果库。查中文事实显式用kind=fact，定义只取当前命题及明确前驱。

# checkpoint — the strategy audit and its record

Your session will end: killed, host restarted, context exhausted. What survives
is the stores, and rebuilding "where does this problem actually stand" from
hundreds of facts and findings is expensive and error-prone. The checkpoint is
the machine archive that makes resuming cheap — **written by you, in your own
session, for a future you**, as the record of the deliberate macro-level audit
you choose when a substantive transition or handoff needs a durable record.

Two things follow from what it is:

- **The audit and the checkpoint are one action.** Thinking about the global
  road to the theorem, deciding routes and allocation, and writing it down are
  not separate duties; the checkpoint *is* the audit's record. Do not audit
  without writing, and do not write without auditing.
- **It is the upstream of the other outputs.** The human report is written from
  the latest checkpoint (it does not re-derive the position from facts); the
  paper outline is seeded from it; the concept of "key theorems", which is
  inherited across the whole research effort, lives here and nowhere else. This is
  guidance about what those readers will lean on, not a rule that binds them —
  but write so that they can.

It is not a dispatch order (that is each worker's `TASK.md`), not a
report for the operator (that is the human report, coarser than
this), and not the route board (that is `ROUTES.md`, live, which the
checkpoint copies). Finer than both: the reader is you.

## When

Use after a substantive change or when preparing to hand off: a route closes,
a central obstacle changes, the proof architecture changes, guidance changes, or
a target is established. On resume, first read the latest record and verify its
load-bearing references. Do not republish an unchanged snapshot merely because
time passed. This skill does not create a timer, Goal, new model task or paper.

## Reading rule: the latest, only

All checkpoints are kept; **every reader takes only the latest** — you, the
report writer, the outline — and `ROUTES.md` for the board as it stands now.
Older ones exist for a human who asks for history.
Consequently a checkpoint is never a delta on the previous one: **write each as
a fresh, complete report as if none existed**, with the previous one open as a
reference, and put the delta in its own section inside it. A reader of the
latest must never need the one before.

## The audit, then the record

1. **Read** — `expert_guidance/GUIDANCE.md` first; `ROUTES.md`; the latest
   checkpoint; what entered the fact graph since it (`fact_search` with kind="fact"); recent findings and `verification` traces
   (`gm_search`, summaries, then `gm_get` the few that matter); each worker's
   current task; every subagent result that came back.
   Never a worker's local memory. Subagents may compile raw digests for you
   (facts added on route X since T, what the rejections on route Y have in
   common); the judgment and the writing are yours.
2. **Think at the level of the whole road to the theorem**, not local
   activity: for every credible route, how far its mechanism has actually been
   carried, the decisive obstacle that remains, what evidence strengthened or
   weakened it, whether its worker allocation is still justified, and whether
   the primary should continue, be complemented, or yield to a parked route.
   Fact volume and activity inside the primary route are not macro progress.
3. **Decide** — route status changes, the missing bridges to hand out, the
   allocation — checking the plan against GUIDANCE.md. A deviation from an
   expert instruction is the operator's decision, declared and parked, never
   quietly made.
4. **Record the decisions on `ROUTES.md` and publish the checkpoint** after
   checking references and current evidence. The current AI may carry out the
   next mathematics itself. If useful, create a precise `task_create` task,
   dispatch through the host, and retain the actual start/result provenance;
   no automatic worker allocation follows publication.

## Draft privately, publish once

Checkpoint files are write-once artifacts. Never create a timestamped file in
the material checkpoint directory while the audit is still in progress, and never patch, append to,
or replace one after publication. A file in that directory is a published
snapshot: readers may consume it immediately and use its timestamp as the
boundary for later facts.

1. Compose the whole checkpoint in `materials/<subject>/checkpoint-drafts/current.md`.
   Create the private draft directory when needed; readers do not inspect it.
   The header's timestamp line must initially be exactly `Timestamp: DRAFT`.
   Revise this draft as often as the audit requires.
2. Before publishing, complete the audit and do one final consistency pass:
   refresh material facts and findings, settle `ROUTES.md`, verify every cited
   `fact_id`, confirm all nine sections are complete, and ensure no late result
   still needs to be folded into this snapshot.
3. Publish the complete final text once through file_write into the task's
   `materials/<subject>/checkpoints/` directory, with one matching UTC header
   and unique timestamped filename. An existing destination must not be
   overwritten; choose a fresh name if it already exists. The common file
   operation publishes one complete version. An interrupted draft stays a draft.
4. Facts or changes discovered after publication belong in a later substantive
   snapshot. `ROUTES.md` remains the live record. Keep existing snapshots and
   real verification evidence; do not add a duplicate archive just for logging.

## What it contains

Every section is present every time. An empty one is written honestly ("no
route has died yet") — a reader must be able to tell "nothing here" from "not
considered".

1. **Header.** Timestamp; trigger (the substantive event); the current task
   goal quoted verbatim from its goal or explicitly supplied problem text.
2. **Verdict.** Is the goal proved? If not, the single thing blocking it, the
   current best proof skeleton, and the central missing lemma.
3. **Key theorems — inherited.** The human-granularity statements this research effort
   is about, in two lists:
   - *Established*: each stated precisely, with the `fact_id`s that together
     support it. Key theorems rarely coincide with single fact-graph nodes —
     one may rest on a chain of a dozen facts, or be only partly covered; say
     which part is verified and which is not. Alignment is your judgment, not a
     mechanical check.
   - *Expected*: for each live route, the theorem(s) it is trying to prove,
     stated as precisely as the route currently allows, with what stands
     between here and there.
   Every entry from the previous checkpoint is carried forward. An entry leaves
   only by being proved (moves up), killed (moves to the dead routes, with the
   reason), or restated (say what changed and why).
4. **The route board — `ROUTES.md`, copied as it stands.** `ROUTES.md` is the
   current problem's strategy record in its supplied materials directory;
   coordinate its editor when tasks run in parallel. Every route decision — entering,
   grading, killing, reallocating — lands there when it is made; the
   checkpoint carries a copy so that each one is self-contained. One entry
   for every route ever considered, including dead ones:
   - name; mechanism in a paragraph; **origin**: expert-recommended (with the
     instruction's date), from the literature (which paper — the `prior-work`
     survey is where most routes are born), or your own;
   - **status**: primary · secondary · parked (with explicit revisit
     conditions) · dead (what killed it — a `fact_id`, a counterexample, an
     obstruction; decided by `$determining-when-to-abandon-a-proof-strategy`)
     · human-closed (the instruction's date and words; never reopened
     without the human);
   - **history**: how many rounds of work it has had, how many assignments to
     which workers, what each returned, the cumulative conclusion;
   - **frontier**: the exact statement the next piece must deliver —
     hypotheses, the object, the form of the conclusion — so a future you or a
     worker can resume the route without re-deriving its contract;
   - the decisive obstruction, and the evidence for and against the route;
   - **allocation**: who is on it, why, what each is expected to deliver,
     and what would make you redirect them — intent, not liveness (whether a
     actual execution state comes from task/run evidence).

   **User-recommended strategies remain visible with their instruction source.**
   Consider them seriously within the current task and budget. Record any
   obstruction or proposed change clearly; a recommendation does not require
   continuous model execution, fixed staffing or automatic capacity expansion.
   A route explicitly closed by the user stays closed.

5. **Progress since the last checkpoint — graded, and accurate.** The
   baseline is the previous checkpoint file, never `ROUTES.md`. The operator
   reads this section to learn one thing: did the research advance, or spin? It is
   the one place you grade yourself, so grade with evidence only.
   - *Last time's decisions, and what each produced.* Every decision the
     previous checkpoint recorded — a route change, an assignment, a probe —
     with its outcome by now: a verified statement (`fact_id`), a route dead
     for a verified reason, a narrower frontier, or nothing yet.
   - *Movement, stated in statements.* Per route, the frontier statement
     before and after, and the assessments recorded in its history on
     `ROUTES.md` since the previous checkpoint
     (`$assessing-genuine-mathematical-progress`).
   - *One plain closing sentence per route and for the current research*, in that
     skill's vocabulary: **substantial progress** (name what was understood
     or reduced, and the fact), **modest but real progress** (say what
     advanced and what did not), or **lack of progress** (say which pattern
     repeats and what you will change). Write the true one: the operator
     acts on it, and a flattering grade costs them more than a bad one.
   - *Grade decisions by outcome, not by size.* "The Sigma2 re-plan now targets
     statement S through the resolvent cover; it has produced one dead probe
     and nothing verified" is a grade. "A major architectural sharpening, not
     closure" is not: it names no statement and no outcome. A re-plan that has
     produced nothing yet is *untested*, whatever it felt like.
   Also here: instructions received since the last checkpoint, and routes
   whose status changed.
6. **What is dangerous.** Heuristics that look right and are not; statements
   false as stated; arguments that quietly assume the conclusion; the
   rejections whose lesson generalizes. This section saves the most time,
   because these are the mistakes a fresh session makes again.
7. **The missing bridges.** The smallest statements which, if proved, would
   close the gap — each phrased precisely enough to hand to a worker as-is,
   and tagged with the route it serves.
8. **What I am thinking now.** The plan for the next four hours; hypotheses
   under consideration and what you believe about them; what evidence would
   change the plan; questions you have sent to subagents and what each is for.
9. **Parked for the operator.** Decisions that are theirs — confirming the
   answer, a revocation, a deviation from an instruction, anything leaving
   the machine — each stated once, with what you are doing meanwhile.

## Discipline

- **The goal is fixed.** Quote it; never redefine, weaken, restrict to a
  special case, or substitute a proxy. If the evidence says it may be false or
  unreachable, say so plainly while keeping the goal as stated.
- **Only actual accepted `fact_id`s identify model-reviewed premises.** A claim without one is awareness; every id
  you cite must exist. One invented id makes the whole checkpoint untrustworthy
  to the reader who needs it most.
- **No numerical distance estimates** ("≈ 8–12 facts", "80% done"). Distance
  is qualitative. **No process telemetry** — cost, uptime, worker deaths,
  pressure come only from actual task/run evidence, reported in the human
  report, not here.
- **Honest, not reassuring.** Surface hidden assumptions and the places your
  own summary could mislead; do not round "substantial progress" up to "almost
  done" — you are the one who will be misled.
- **Global, not locally captive.** Judge the whole portfolio against the fixed
  goal; never let the route that occupied the recent context erase a reliable
  parked one.
- Before presenting a route as novel, search the literature broadly
  (`search_arxiv_theorems`, varied formulations and technique names); record
  what you learn as findings. Literature notes are leads, never facts.

## Where it lives

```
materials/<subject>/ROUTES.md                                 # the route board — live, rewritten in place
materials/<subject>/checkpoint-drafts/current.md              # private mutable draft; never read as a checkpoint
materials/<subject>/checkpoints/<YYMMDDHHMM>.md     # one file per checkpoint; the latest is the last by name
```

Publish the complete file with the common material file operation; that is the output. The report
writer and the outline read the latest file in this folder; the previous ones
stay immutable for history.


程序维护阶段结束时，使用程序根[修改说明的阶段收尾检查](../../../../../modify.md#阶段收尾检查)，与研究检查点分别按实际任务保留记录。
