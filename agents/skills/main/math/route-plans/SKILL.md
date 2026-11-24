---
name: route-plans
description: "Compare materially different decomposition routes, test the most informative statements within budget, and synthesize common failure mechanisms; current AI may work directly or use native tasks."
---

> 本技能是在已授权任务内按需选用的方法。当前 AI 可以亲自推理或使用宿主原生代理；main/worker/helper 仅指任务职责。时限、额度与具体任务优先，不自动派发、补满并发或创建 Goal；论文与报告由用户触发。

> 路径约定：普通资料沿用任务给定位置，调用文件工具须写全相对唯一data_root的准确路径；目录不形成独立成果库。查中文事实显式用kind=fact，定义只取当前命题及明确前驱。

# Route plans

This skill compares decomposition routes for the full goal. The current AI
may perform both high-level planning and detailed proofs or counterexamples.
Use `obtain-immediate-conclusions`, `direct-proving` and
`construct-counterexamples` directly or through native host agents as useful.
A result's eligibility for the fact graph depends on independent review, not on
whether its author was called main, helper or worker.

## Input

- the goal, quoted from the current task or its explicitly supplied problem text, and the expert's direction
  (`expert_guidance/GUIDANCE.md` — its recommended strategies are routes
  before anything else is);
- `literature/SURVEY.md` — the technique inventory and the candidate routes
  the survey produced (`$prior-work`);
- the workers' findings: `conclusion`, `example`, `counterexample`,
  `dead_end`, `obstacle` (`gm_search`, then `gm_get` the ones that matter)
  and the verified facts that constrain the problem (`fact_search`). If the
  goal's shape is still unclear — its equivalent forms, what any proof must
  respect — derive the immediate consequences yourself or assign a precise native task, using the
  `obtain-immediate-conclusions` method;
- the route board, `ROUTES.md`: what is live, parked, dead, and why.

## Procedure

1. Gather the current information that materially constrains the problem:
   useful examples, failed claims, known obstructions, counterexamples,
   relevant results from the survey, and the verified facts and also human expert guidance.
2. Propose **materially different** decomposition plans — Two or three credible plans beat six variants of one. Two plans are materially different when they rest on different key ingredients, a different mechanism or a different critical input, so that the obstruction or counterexample that kills one does not kill the other. Same mechanism with different bookkeeping, the same subgoals in another order, or different notation is one plan.
3. For each plan, state:
   - the main idea of the plan — the mechanism, in a paragraph;
   - the ordered subgoals, each as a task a worker could be assigned, with
     clear deliverables (general statements, never instance tables);
   - why this plan is plausible given the current information — which
     facts, examples, and results it rests on;
   - which earlier failures, counterexamples, or obstructions it tries to
     avoid, and how;
   - the first statement that would show it is working, and the decisive
     obstacle you expect.
4. Choose a plan's **probe**: the statement whose outcome would tell the most,
   usually a load-bearing subgoal. Attempt it yourself or create a bounded
   `task_create` assignment and dispatch through the host. Try a direct proof,
   then a focused counterexample or obstruction analysis when appropriate.
   Record the outcome and stuck points. Probe routes according to value and
   available budget; do not dispatch every plan automatically.
5. A claim a plan rests on that feels fragile is tested the same way: a
   worker's task to construct a counterexample (its
   `construct-counterexamples` skill), before anything stands on the claim.
   A counterexample that kills a route is worth a fact.

## Output

Publish one `plan` finding per decomposition (`gm_add`, kind `plan`, a
judgment): `claim` = the plan's goal + summary, `evidence` = its motivation,
carrying these fields:

```json
{
  "plan_id": "...",
  "record_type": "decomposition_plan",
  "goal": "...",
  "plan_summary": "...",
  "subgoals": ["..."],
  "motivation": ["..."],
  "uses_information_from": {
    "examples": ["..."],
    "counterexamples": ["..."],
    "key_failures": ["..."],
    "search_results": ["..."]
  },
  "status": "proposed|screening|screened|selected|failed|solved",
  "route": "the route board name"
}
```

Then enter each plan on `ROUTES.md` (its format: the `checkpoint` skill) with its
origin — expert-recommended, from the survey, or your own — its status, and
its probe (which worker, which statement). A plan that is never entered on
the board does not exist for the current research.

## Reading a probe

The probe comes back as the worker's findings and facts: a `proof_attempt`
or fact (the statement went through — the plan is **selected**, give it a
standing allocation and its next subgoals), a `counterexample` (the claim is
false as stated — the plan is dead or must be restated), an `obstacle` /
`dead_end` with concrete stuck points (the plan is **failed** at this probe —
its stuck points go to the synthesis below). Grade the plan by what the probe
produced, in the plan's history on the board; never by how the attempt
felt.

## When plans fail — synthesize before planning again

The main-agent form of the worker skill `identify-key-failures`, across the
whole portfolio, because the pattern that matters is usually only visible
from above. Inputs: the failed plans and the routes parked or dead on the
board; the probes' stuck points (workers' `proof_attempt` findings with
status `stuck`, their `obstacle` findings); the swarm's `dead_end` findings
and the `verification` rejections (`gm_search(kinds=["verification"])` —
what the verifier keeps refusing is a failure pattern too); the relevant
`counterexample` and `example` findings.

1. Gather the reports from all failed plans; if only the probes have run so
   far, work directly from the probe failures.
2. List the key stuck points for each plan.
3. Identify what is common across those failures: recurring obstructions or
   counterexamples; decomposition patterns that keep breaking; search gaps
   or missing background (`$prior-work`, narrowly, at the obstruction); the
   verifier's recurring objections (a hypothesis everyone forgets, a case
   nobody covers).
4. Summarize what the failures suggest for the next generation of plans:
   what any new plan must avoid, what it must first establish.
5. When every plan has failed and no pattern leads anywhere, reason at the
   level of mechanisms — helpers may think with you on orthogonal questions
   — before planning again; never re-issue the same routes in new words
   without any updates or reflections drawn from the previous mistakes.

Publish the synthesis (`gm_add`, kind `dead_end`): `claim` = the common
stuck points, `evidence` = the per-plan failures, carrying:

```json
{
  "record_type": "key_failures_summary",
  "failed_plan_ids": ["..."],
  "plan_failures": [{"plan_id": "...", "stuck_points": ["..."]}],
  "common_failures": ["..."],
  "implications_for_next_plans": ["..."]
}
```

Close the plans on the route board (dead, with what killed each — a plan is
abandoned only under the conditions of
`$determining-when-to-abandon-a-proof-strategy`, and never while its recent
work directly aids the main proof) and carry
the common failures into the checkpoint's **What is dangerous** — where a
future session, and every task you write, will meet them. If the reports
are too weak for a real synthesis, say so on the board and name what is
missing; one targeted worker task usually settles it. Then plan again.

## Not ready?

If you cannot yet propose meaningful plans, say so on the board (an
"untried" entry naming the missing information and the blockers) and get the
information: a worker on the immediate conclusions or on a toy example, or
`$prior-work` at the obstruction.

## Tools

- `gm_add` (publish the plan findings) · `gm_search` / `gm_get` (recall the
  examples, counterexamples, and dead ends the plans build on) ·
  `fact_search` / `fact_get` · `search_arxiv_theorems`
- `task_create/start/result` for optional native probes with real run evidence
- `task_create` for an optional digest you need first (what do the dead ends on
  route X have in common; what does paper Y's method require); native tasks may also develop precise mathematical arguments
