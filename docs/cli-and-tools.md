# 工具接口与任务交接

本页是参数与结果字段参考。连接、操作顺序和兼容方法见[使用 Pharos](../skill.md)，组件替换及跨宿主验收见[修改 Pharos](../modify.md)。从当前 HTTP API v2 服务取得该角色实际可用的工具与完整参数定义。

| 工具 | 用途 |
| --- | --- |
| `gm_add`、`gm_search`、`gm_get` | 记录与检索探索 |
| `fact_submit`、`fact_search`、`fact_get` | 独立审稿后收录中文事实，检索与读取事实、Lean 声明及 Blueprint 节点 |
| `knowledge_catalog` | 查对象、字段、标签、关系、证据与版本，指定 section/key 查一项释义 |
| `relation_list`、`relation_get`、`fact_evidence` | 逐项定位，并按摘要或原件分页读取已绑定的证据 |
| `fact_revoke` | 撤销工具只在服务允许且客户端角色允许时出现。获准的管理服务先预览将连带撤销的后继事实，再根据具体授权确认 |
| `blueprint_document_create`、`blueprint_document_get`、`blueprint_source_write`、`blueprint_sources_configure` | 创建、解析、按准确源指纹改稿或按清单指纹登记附加源 |
| `lean_statement`、`lean_check`、`blueprint_check` | 在已配置的 Lean 工程中核验声明、命题陈述或证明。明确选择文稿节点时检查对应阶段 |
| `blueprint_bind_fact`、`lean_review` | 登记中文事实候选，由独立审稿核实完整声明组对准确事实的覆盖 |
| `search_arxiv_theorems` | 检索文献中的数学陈述 |
| `task_create/get/list/start/result/message/cancel` | 创建、查看、派发交接、记录结果、补充消息和取消任务 |
| `task_resolve`、`task_continue` | 确认原执行已停止，再显式建立续接任务 |
| `review_complete` | 交回独立审稿及真实执行来源，完成写入门禁 |
| `file_read`、`file_write` | 路径相对唯一数据根；写入限普通材料与公共Lean源，不绕过证据门禁 |
| `paper_build`、`paper_accept`、`paper_deliver` | 构建同源网页、依赖图和 PDF，登记验收并发布，或恢复已验收稿件的交付 |

工具参数与返回值以当前工具定义为准；来源标签不是身份认证。主 AI 可以直接使用获准工具，不需要让 worker 代交候选证明。

## 共同接口与读取

旧服务按 `fact_id` 读取现行中文原件，历史文字证明可由 `fact_evidence(fact_id=..., evidence="written_proof", revision=...)` 定位。能否依赖额外的版本和路径校验，按[实际服务的版本与能力](../skill.md#识别所连版本的能力)判断。

HTTP接口为 `GET /v2/capabilities`、`GET /v2/tools` 和 `POST /v2/tools/<name>`；请求只包含 `arguments` 及可选 `author/role/caller`，不接受项目字段。Python客户端为 `Client(base_url, *, author=..., role=..., caller=...)`。MCP从同一服务读取工具定义，不另行实现查询或证据判断。

`fact_search(query, kind="all")` 排序中文事实与 Lean 声明。`kind="fact"`、`"lean"` 分别选其中一类，`kind="blueprint_node"` 按标签或正文摘要检索文稿节点。`verification="model_review"` 只选择中文事实。`lean`、`lean_proved` 的中文判定取决于整组对应和证明，返回的 `matching_fact_ids` 可以定位关联事实。单条声明的 `verification.proof_status` 要读该声明的实际核验结果。节点的审查范围从具体组查询。

`fact_get` 每次选用一类定位。

- `fact_id` 读取中文事实。`with_proof=True` 加文字证明。可加 `revision` 指定数学内容指纹。读取旧版时可选原陈述、证明、术语和前驱。现行审查和使用概览须按现行编号另查。
- `module/name` 省略 `revision` 时列版本候选。指定 `revision` 读取准确声明及汇集的检查。
- `graph_id/name` 指定一次核验快照中的声明和引用。省略 `name` 可分页读图。
- `kind="blueprint_node"` 配 `node_id`，或配 `document_id/document_revision/label`，读取准确文稿节点。旧节点可读范围取决于采用的证据是否保有可核的原稿快照。

同一声明进入多个审查组时，保留每条中文事实和每次具体审查的身份。声明的 `checks` 列出多次核验，引用边取自实际表达式。定义从当前命题、明确前驱和绑定的源码读取。[知识关系和证据字段](knowledge.md)

普通研究文件的路径相对 `data_root`。用 `file_write` 更新文件时，将普通 `file_read` 返回的 `sha256` 传为 `expected_sha256`。已登记的 TeX 原稿使用 `blueprint_source_write` 和原字节指纹。任务材料可用 `{"fact_id": "准确已有ID"}`、`{"path": "materials/准确路径"}` 或明确文本。`fact_get(fields=["usage"], ...)` 的 `explicit_inputs_and_declared_predecessors` 列出明确的非审稿任务输入和已登记前驱。Lean 实际表达式引用另见 `used_by` 边。

`file_read` 对超过 1 MiB 的文件给出 `status="page_required"`、`size_bytes` 和 `raw_sha256`。将 `raw_sha256` 作为 `expected_sha256` 传给分页读取，或者加 `verify_only=true` 一次核对完整原件。HTTP 工具请求的正文上限是 16 MiB。大型材料先保存再按路径引用。

字段、标签过滤与展示可以独立选择。先查 `knowledge_catalog()`；定义、原始材料和按版本维护的调用示例见 [知识结构与按需查询](knowledge.md)。

维护源码的任务材料写作 `{"fact_id": "命题编号"}`，或加 `revision` 读取指定原件。任务冻结同一次读取所得的 `text`、全文指纹 `sha256` 和数学内容指纹 `revision`。另给 `path` 时，编号、路径和版本须相符。普通附件仍用 `{"path": "notes/问题.md"}`。历史材料缺失或版本不符时会说明“无法确认”。

`fact_get` 的 `usage.tasks` 与 `relation_list(relation_type="task_input")` 都核对任务编号、建任务时的输入指纹和所选项的冻结材料。有效项进入结果，有冲突的项进入同级 `unavailable`，其中有任务编号和原因。用返回的 `relation_id` 配合 `evidence="task_material"` 可以读回当时的清单项。旧清单有编号但没有冻结原文时，仍可确认列入清单，数学内容版本显示 `unrecorded`。

`/v2/capabilities` 的 `components` 报告本进程实际加载的组件。`executors.model_api.available` 还取决于配置，`paper_formats` 列正式构建入口支持的源扩展名。外部工具须在实际运行中核实。HTTP 与 MCP 按调用角色公布同一组工具。

## Lean 核验

`lean_check(source, theorem, mode="proof", timeout=180)` 读取数据根内的 `.lean` 源和准确的声明全名，使用服务配置的 Lake 工程。`mode="declaration"` 核验普通定义、类型或定理声明，返回 `checked` 和 `proof_status="not_checked"`。`mode="statement"` 与 `lean_statement` 对应，核验该声明表达的命题。`mode="proof"` 要求所选定理有有效证明。

兼容入口可传已登记的 `document`，以及可选的 `node_id`、`stage`、`proof_id` 来使用同一 Blueprint 核验。省略节点编号时，文稿须恰有一个节点。指定任何文稿时，核验默认保存该文稿引用的原始回执及同目录见证文件。要在知识库登记研究文稿的 Lean 声明，须显式给 `paper_only=false`。已经登记为论文的文稿仅使用默认行为。成功结果提供 `graph_id`、`source`、`source_sha256`、`receipt_file` 和 `receipt_sha256`。文稿回执按这些准确的字段引用。登记的研究回执可按 `graph_id` 或声明版本在知识库中查阅。[论文采用回执的字段](paper.md)

独立保存的文稿核验复用已有可验证的编译产物。选中的当前源码可以直接检查，缺少已编译的共享导入时报告对应模块。可用独立的研究核验准备依赖，也可在隔离的 Lean 工程中准备并核验。

## 原生任务

`task_create(goal, materials=[], executor="host_agent", model?, effort?, limits?, kind="research", request_id?)` 返回任务包。指定准确问题、材料位置、期望结果与限制；仅创建记录不代表代理已经启动。

主对话使用宿主原生代理工具实际派发任务，再用 `task_start` 绑定该次真实 harness / run_id。完成后用 `task_result` 交回结果、输入输出引用和实际宿主工具回执。不能编造运行 ID、复制无关回执，或仅把自己标成 reviewer 来冒充独立审查。需要补充材料用 `task_message`；需要停止用 `task_cancel` 并确认宿主实际执行状态。

显式选择 `model_api` 时，服务按任务与站点配置调用 HTTP 模型接口，可传 `model` 和 `effort`。缺少配置、网络失败与模型拒绝分别记录，服务不会静默改用其他来源。旧命令行模型执行器已退役。连接和续接操作见[使用说明](../skill.md#建任务和交回独立审稿)。

任务文件位于唯一数据根的 `tasks/<id>/task.json`、`events.jsonl`，材料和结果通过输入输出引用续接。用 `task_get/list` 查看真实状态；有结果文件不等于任务或数学结论已验收。

`unknown` 表示原请求结果不明，`cancel_requested` 表示已请求停止但尚未确认。不能自动重试这些请求。先从提供商、宿主或用户明确确认原执行确已停止，再调用 `task_resolve(task_id,evidence)`；evidence 必须包含与原执行匹配的 `run_id`，以及 `source`（`provider_status`、`host_tool` 或 `operator_confirmation`）、非空 `reason` 和实际 `reference`。不能用等待时间或自填状态冒充停止证据。

`task_resolve` 只将该次执行标为 `cancelled`，不接受其数学结果，也不提升审稿或证明等级。确认停止后才能显式 `task_continue` 建立后续任务；审稿修订须重新提交与新内容绑定的候选，不把旧审稿当作普通研究任务续跑。

## 审稿与入库

原生通道的 `fact_submit` 返回 `review_pending` 与 task_id 时，候选事实尚未入库。将审稿包交给独立上下文，按 verifier 合同与数学检查技能完成严格 JSON 报告；用 `review_complete(task_id, report, provenance)` 交回实际来源与回执。完整报告通过服务检查后，才可能写入事实并返回真实 fact_id。不要只根据请求成功或任务完成推断数学正确。

`lean_review` 接受整组 `members`、准确 `source_scopes`、拟议 `coverage` 与 `explanation`，可返回 `review_pending`。取得匹配的独立报告后读取对应的 `relation_id` 和 `record_revision`。[声明、证明和整组中文对应](../skill.md#从声明核验到中文对应)

新送审的证明若列了前驱，任务清单 `input.reference_checks` 给出每个编号及其数学内容指纹。审稿人给出 `correct` 时，在 `verification_report.reference_checks` 中为每个编号填写 `fact_id`、`revision` 和 `application`，写明使用位置、假设如何满足、结论支持哪一步。引用无关或条件不足时，在原有的错误或缺口栏说明，并给出 `wrong`。无前驱的证明沿用原报告格式。历史任务按送审时冻结的指引读取。

## 报告与论文

只有用户请求正式论文时才建 `kind=paper`。`paper_build(task_id, source, output?, expected_sha256?)` 读取 Blueprint 清单或明确的 TeX 入口，返回 `build_id`、`review_materials`。待审 PDF 只在新路径原子创建，已存在或被抢先创建都返回冲突。调用方选择新版本名并报告实际产物路径。`paper_accept(task_id, build_id, review_task_id, pdf_review_task_id?)` 核对该版数学审阅和逐页 PDF 检查，登记验收并发布成品。普通报告可用 `kind=report`，Markdown 另有预览。四角色的唯一写作指南、专业合同和正式报告字段见[论文接口](paper.md)。

`task_list` 给出作者任务执行状态和论文验收概览。`task_get(task_id, paper_acceptance_id?)` 查实际交付的网页与 PDF，分别显示验收的构建、当时的验收规则、活动源文件是否与该版相符，以及交付是否已读回。已有验收而交付中断时，`paper_deliver(task_id, acceptance_id)` 按原编号核对并恢复那一版。成品相符时返回已有路径，目录已有冲突时保留原文件，读权限不足时报告无法确认。
