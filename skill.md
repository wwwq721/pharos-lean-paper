---
name: pharos
description: "用 Pharos 开展或续接数学研究、查询成果和证据、调用独立审稿或 Lean 核验；修改组件、技能、论文规范或宿主时转入修改说明。"
---

# 使用 Pharos

> 写大型程序（超过大致10个代码文件）时，应该在程序的根目录内维护唯一一个程序使用说明入口（skill.md）和唯一一个程序修改说明入口，并且在阶段任务完成之后检查，以便后续想要修改某些功能，或者使用时，造成偏差（程序修改和使用说明里都要加上这句话）

Pharos 的根本目的是辅助 AI 写出完整、正确且可核查的数学证明，探索并记录研究过程中产生的命题、猜想、反例、失败路线和未解决问题，并在用户要求时将成果整理为清晰的数学文字或论文。旁支结果也按实际证据和状态记录，供后续研究继续推理和复用。

Pharos 是当前 AI 按需使用的研究工具插件，将命题、证明、探索和任务保存在同一处。当前 AI 可以亲自研究，也可以把具体问题交给所在软件的子代理。**所有研究操作都进同一个 HTTP API v2 服务。** Codex、其他支持 MCP 的软件和直接调用 HTTP 的程序，连接同一服务地址就会读到同一数据根。本页是使用说明的唯一正文。安装、替换组件、更改技能或换宿主的验收方法见[修改 Pharos](modify.md)。使用者沿唯一正文操作，减少因重复说明或版本混用产生的偏差。

当前聊天里的 AI 是主研究者。问题、证明路线、模型、推理投入和分工由主研究者按数学需要选择。可以先推演、记录一个尚未证明的节点、验证局部引理，再根据反馈改进或更换路线。Pharos 保存这些过程，在事实入库、形式证明、中文对应和论文交付处分别核验。编译失败或时间耗尽时，保留具体失败阶段和未决问题，数学结论仍由原假设、推导及实际证据决定。

Blueprint 将数学陈述、证明、引用和 Lean 声明名写进同一份带标签的 TeX 原稿。安装与运行的版本以实际健康响应、工具清单和组件登记为准。

## 第一次连接

HTTP API v2 是程序向 Pharos 服务提出请求、取得结果的共同约定。MCP 是让 AI 软件发现和调用工具的协议。Pharos 的 MCP 网关把请求转发给同一个 HTTP 服务，数学结果及权限由该服务判断。

工具清单按研究者、只读者等既有角色说明允许的操作；启动时的 `components.available`、`paper_formats` 是运行能力的诊断快照，不是角色权限。一次短探测超时不会撤销已授权的 Blueprint 请求。真实请求仍检查实际依赖、固定解析器版本、原件和证明；缺依赖报 `dependency_unavailable`，原生解析失败报 `blueprint_parse_failed`，不会冒充成功。用户关闭或未配置的模型仍按功能设置拒绝运行，独立审稿和任务来源要求不变。

1. 确定服务地址及这次应使用的数据根。Windows 安装位置可用 `C:/MathTools/Pharos`，默认地址为 `http://127.0.0.1:8765`。项目数据根和安装路径由安装配置决定。
2. 选择所在软件能用的连接方式。支持 **stdio MCP** 的软件可以启动一个通过标准输入输出收发请求的本地程序。让它用安装环境的 Python 执行 `-m pharos.gateway`，工作目录为安装根，`PHAROS_API_URL` 设为服务地址。用 `PHAROS_ROLE` 选择已有权限内的角色。已安装的 Windows 示例在 `config/mcp.json.example`。能访问该地址的软件也可以直接发 HTTP 请求，或使用下面的 Python 客户端。云端软件的 `127.0.0.1` 指云端机器，须为它提供实际可达的服务地址与凭据。[配置字段与连接权限](docs/configuration.md)
3. 查看 `GET /health` 和 `GET /v2/capabilities`。核对 `api_version` 为 `"2"`、`data_root` 是预期目录，记下 `health.pid` 以便定位实际服务进程。然后按当前角色取 `GET /v2/tools` 或在 MCP 中列工具。只读一条已有命题，核对编号与陈述。接通服务和这些只读检查都不会启动研究模型。

下面的 PowerShell 可直接在本机执行。它只查连接和现有中文事实。其他软件可用相同的工具名及参数。`author`、`caller` 与 `role` 是关键字参数，调用者标签只记录来源。

```powershell
$pharosInstall = 'C:\MathTools\Pharos'
Push-Location -LiteralPath $pharosInstall
try {
    @'
from pharos.client import Client

c = Client("http://127.0.0.1:8765", role="reader", author="操作员", caller="连接核对")
status = c.health()
caps = c.capabilities()
assert status["api_version"] == caps["api_version"] == "2"
assert status["data_root"] == caps["data_root"]
print(status["pid"], caps["data_root"])
print([tool["name"] for tool in c.tools()])
print(c.call("fact_search", {"kind": "fact", "query": "维数", "limit": 1,
                             "fields": ["fact_id", "statement"]}))
'@ | & (Join-Path $pharosInstall 'runtime\venv\Scripts\python.exe') -X utf8 -
} finally {
    Pop-Location
}
```

首次读取请人工将打印的数据根同预期目录比较。上例的 `reader` 用于查询。要建文档、改稿或核声明时，用服务允许的 `researcher` 等研究角色重新取工具清单。数据根由服务决定，在另一工作目录启动客户端也会读到同一库。另一项工作需要独立知识库时，用另一份配置指定该工作的 `data_root`、`runtime_root` 及空闲端口，并让客户端连接新地址。Windows 需要启动服务时运行安装根的 `scripts/start-service.ps1`。停服务前检查受影响的任务，再运行 `scripts/stop-service.ps1`。[连接配置](docs/configuration.md)

HTTP 工具调用为 `POST /v2/tools/<工具名>`，JSON 包含 `arguments` 及可选的 `author`、`role`、`caller`。成功的 HTTP 包装为 `{"ok": true, "result": ...}`。Python 客户端会取出 `result`。工具结果中的 `error`、拒收和待审仍要读取。运行的服务决定工具名、完整参数和角色权限。HTTP API 版本、当前进程加载的程序版本、知识规则版本是三件事。诊断或发布时按[修改说明](modify.md)分别核对。

### 在宿主内读手册和专业指引

工具清单中有 `agent_guidance` 时，直接调用 `agent_guidance()` 可见 `use` 和 `modify` 两个入口。`agent_guidance(entry="use")` 读取所连程序包的本页，`entry="modify"` 读取修改手册。结果含相对 `path`、原始字节指纹 `sha256`、正文 `text` 和 `next_offset`。按 `next_offset` 续读，并把第一页的 `sha256` 传为 `expected_sha256`，即可防止把换版前后的两页拼在一起。旧服务未列出这个工具时，在目标安装或它随附的程序包中打开 程序根的 `skill.md`、`modify.md`。

`agent_guidance(module="research_skills")` 给出[研究工作约定](agents/contracts/main_agent.md)和方法指引。新问题按其中的前期调研要求查项目成果和相关文献，续接时从已有调研起步。`module="mathematical_review"` 给出数学审稿指引。要写作时，`agent_guidance(module="paper_writing")` 列出 `author`、`section_writer`、`reporter`、`acceptance` 四条路线。选 `route`，再把返回的 `path` 传给同一个调用，可逐页读取实际 `source`。四个角色完整参考同一份《Writing the blueprint》原页，执行[共享写作指引](docs/paper.md)和用户对本稿的要求。历史任务使用该任务材料冻结的版本。

## 查数学成果和原件

| 想做什么 | 从哪里开始 |
| --- | --- |
| 查中文定理或实际的 Lean 形式声明 | `fact_search` 选 `kind="fact"`、`"lean"` 或 `"all"`。需要时再读 `fact_get` |
| 准确打开一个成果 | 中文用原 `fact_id`。Lean 声明用 `module/name/revision`，省略版本时先读候选。一次检查用 `graph_id/name` |
| 打开一版原稿中的数学节点 | `fact_search(kind="blueprint_node", query=...)` 按研究稿的标签或正文摘要查候选。`fact_get(kind="blueprint_node", node_id=...)` 打开准确版本，也可用 `document_id`、`document_revision`、`label` 定位。归论文任务管理的文稿按具体文档或节点定位。读依赖时区分陈述和具体证明 |
| 了解“已证明”、字段或关系方向 | `knowledge_catalog` 给出本次 `schema_version`。`filters` 选择命中对象，`fields` 和 `labels` 选择返回内容 |
| 找独立审查、某版文字证明、登记的引用 | `relation_list` 取得 `relation_id`，再用 `relation_get` 读那一条证据。`fact_evidence` 按事实编号、证据种类与版本读原文。续页沿用原定位 |
| 续接任务、探索或阅读资料 | `task_list/get`、`gm_search/get` 和 `file_read`。普通文件路径相对数据根。`file_write` 覆盖前取回并原样传入 `expected_sha256` |

`fact_graph/facts/` 保存逐条审稿的命题、证明和前驱，`lean/` 保存自有公共 Lean 源码，`formal/` 保存执行回执、对应审查和历史原件，`global_memory/` 保存探索，`tasks/<id>/` 保存任务与事件。现有论文、普通材料和文献保留各自路径。通过专用工具写事实、任务和证据。索引可以从原件重建。定义取自当前陈述、登记的前驱和绑定的源码。[知识查询、勘误与分页示例](docs/knowledge.md)

`usage` 只统计明确冻结的非审稿任务输入及已登记的事实前驱。Lean 引用边记录真实类型或证明表达式中的引用。两者各有自己的来源。搜索次数、同名符号或文稿中相似的措辞无法补出一条数学依赖。

## 建任务和交回独立审稿

当前聊天可自行推导，或按问题选择合适的执行方式。`host_agent` 使用宿主（当前 AI 软件）实际提供的子代理、消息、等待和停止能力。操作 AI 可在宿主支持的范围内选择模型、推理投入 `effort` 和并行分工。显式选 `model_api` 时，由服务依任务和提供商配置调用直接 HTTP 模型接口。任务可传 `model`、`effort`，实际采用哪项以执行记录为准。通道未配置或失败时返回实际状态，不会转用另一个账号或供应商。旧的命令行模型执行器已经退役。更换宿主继续使用同一业务 API 和任务合同。[模型配置](docs/configuration.md)

1. 材料可以用 `{"path":"notes/问题.md"}`、`{"text":"完整原文"}` 或 `{"fact_id":"已有编号"}`。`task_create` 冻结此次输入并给出 `task_id`。查看冻结的原文和指纹，再把完整任务交给真实代理。对支持按版本定位的服务，可附 `revision`，可选 `path` 须和编号、版本一致。旧安装的兼容方法见下节。
2. 宿主实际派发后，把真实的 `harness`、`run_id`、`tool` 与 `source="host_tool"` 用 `task_start` 绑定到任务。完成后用 `task_result` 交回完整的 `result`。`provenance.receipt.run_id` 应对应这次运行，`receipt.output` 是同一个完整结果。保存了任务包只说明输入已准备好。可按当前角色从 `GET /v2/tools` 读取准确参数。
3. 将完整候选交 `fact_submit`。若得到 `review_pending`，先取回对应任务，把材料第一项 `tasks/policies/<hash>.json` 的整份冻结合同和有序检查指引交给独立审稿上下文。按清单逐项读候选、前驱原件及当时材料，提交严格 JSON 报告。若任务带 `input.reference_checks`，肯定报告的 `verification_report.reference_checks` 应逐项写出 `fact_id`、`revision`、`application`，说明应用在哪一步、假设怎样满足。旧任务按各自冻结合同验收。
4. 用 `review_complete` 交回该次独立运行的完整报告和匹配回执。检查实际 `accepted`、写入结果及 `fact_id`，再按编号读回命题与证明。独立审稿判断文字证明。审稿任务的原材料、目标和规则仍能核对时，`task_continue` 将补充要求存入 `review_feedback`。数学资料变更时重新冻结并送审。旧报告与旧 policy 继续解释原版。

新宿主须如实说明能否派发独立代理、取得运行标识和完整结果，以及能否实际转发消息或停止运行。`task_message` 只保存消息，原生任务还需宿主转发。模型 API 在下次显式续接时获取消息。`unknown` 或 `cancel_requested` 表示原执行可能尚未停，先查真实宿主或提供商。取得匹配原 `run_id` 的停止依据后，以 `task_resolve` 记录实际 `source`、`reason`、`reference`。显式 `task_continue` 产生关联原任务的新任务编号。宿主将补充材料交给实际代理，在该编号下绑定真实运行并交回结果，保留原输入、失败和事件。

## 识别所连版本的能力

旧安装和新候选可以都报告 API v2。以连接目标的 `/v2/capabilities`、按角色得到的工具清单及正常入口的实际结果为准。`components` 报告组件加载状态，`paths.blueprint` 指向文稿目录。`executors.model_api` 分别报告配置状态和可用性。`paper_formats` 列出服务支持的格式，实际排版还需要对应引擎。`reader` 与 `verifier` 都可读取研究材料、核验依据和冻结任务。正式登记与写入由具备写入工具的角色执行。

旧版若尚未校验任务材料的编号、路径和版本是否一致，准备当前材料时只传 `fact_id`，核对冻结正文与指纹。历史文字证明用 `fact_evidence` 选 `evidence="written_proof"` 和 `revision`。历史审查仅适用于所批准的材料。程序登记和正在运行的模块版本可按[修改说明](modify.md)核对。

## 研究一个 Blueprint 节点

日常新增节点、编辑正文与 Lean 源、保存关系和核验回执，使用普通账户和下面的正常接口。Pharos 用合作访问锁、维护标记和逐文件版本核对协调自己及参与研究的 AI；全库换位、系统管理员权限和目录 ACL（Windows 的文件访问权限表）不属于这些操作的前置条件。需要批量维护时从[修改说明](modify.md#发布当前研究材料和正式-lake-工程)进入。维护期间公开调用等待或返回维护状态；不要绕开标记直接改受检原件。Lean 的真实编译来源保护、公理检查与原回执、永久见证要求仍按原标准执行。

一个节点表示一版原稿中由唯一标签标出的定义或命题。原稿可以没有证明、没有中文事实编号，也没有论文任务。先把对象、量词、假设和要研究的结论写清楚，按需要添加证明和 Lean 候选声明。`\lean{全限定声明名}` 登记候选，`\uses{标签列表}` 登记所在陈述或证明的实际引用。源稿的每个证明写 `\begin{pharosproof}{目标标签} … \end{pharosproof}`。分离放置或同一命题有多个证明时，这个目标和各自的 `proof_id` 决定证明归属。没有绑定目标的普通 `proof` 无法进入正式构建。

1. **创建或打开。** `blueprint_document_create(lean_name=...)` 为一个候选声明新建独立研究文档。保留返回的 `manifest_path`（文档登记清单）、`entry`（可编辑的数学正文）及 `document_id`。已有文档直接调用 `blueprint_document_get(document=清单路径)`，取这一版的 `document_revision`、`nodes`、实际读取的 `files` 和任何未解析项。`node_id` 绑定文档编号、版本和节点标签。修改或绑定事实后重新读取，从新返回的节点继续。
2. **编辑并防止覆盖。** 普通 Lean 源在 `lean/`，通过 `file_write` 写入，覆盖时传普通 `file_read` 返回的 `sha256`。更新**已登记的 TeX 源**则用 `blueprint_source_write(document, path, text, expected_sha256)`，指纹取 `blueprint_document_get` 的 `files` 中该路径的原始字节 SHA256。两种指纹的计算方法不同。提交时服务先比对旧内容，仍为读到的那一版才写入，这就是比较后交换（CAS）。冲突时重读再合并。网页与打印入口、两者实际引用的正文、宏和本地依赖均需能追溯到准确来源。
3. **添加一节。** 先用 `file_write` 在普通资料目录创建例如 `research-sources/lemma.tex`。从已登记的 `content.tex` 所在目录计算到该文件的相对路径，用上一项的 CAS 给正文加入 `\input{相对路径}`，再用 `blueprint_document_get` 核对新节点和 `files`。受保护的 Blueprint 目录只编辑已登记或曾成功解析并登记的现有源。已有普通文件仍需带它自己的旧指纹。解析失败时保留坏稿和错误，用刚才 `blueprint_source_write` 返回的 `sha256` 返修该源，再读整份文档。

4. **登记附加输入。** 要冻结解析器未必能自动看见的本地包或资源，或让已存在的 TeX 源在文稿损坏时仍可返修，使用 `blueprint_sources_configure(document=清单路径, expected_manifest_sha256=清单原字节指纹, supplementary_inputs=[资源路径], editable_sources=[TeX路径])`。路径相对 `data_root`，补充材料须已存在。传入的列表替换原列表，省略的字段保留。既有 Blueprint 冻结原件可放在 `supplementary_inputs` 中作只读材料。论文和研究稿共用的 TeX 请引用独立资料的固定版本。保存返回的新 `manifest_sha256`，重读整份文档后再使用新节点。

`source_origins` 的 `observed_native` 表示原生解析器实际观察到的输入，`package_literal` 表示按本地包中的字面引用找到，`author_declared` 表示作者在清单中显式声明。简单的字面嵌套可以自动找到，动态操作可能列在 `unresolved`。例如文稿自带复杂的同名 `amsthm.sty` 时，对照原包找出实际读取但尚未列入的内层文件，用 `supplementary_inputs` 显式登记。清单所列文件的原字节参加冻结，内层文件变化也会改变 `document_revision`。跨文档 `\uses` 还要在原稿清单的 `cross_document_uses` 给出目标的文档路径、编号、准确版本与标签。

## 从声明核验到中文对应

`lean_statement(source, theorem)` 或 `lean_check(source, theorem)` 直接检查数据根内实际 `.lean` 文件和目标声明，使用已配置的 Lake 工程。核对普通类型或定义可调用 `lean_check(source, theorem, mode="declaration")`。直接核验可在停用论文及 Blueprint 时运行，回执及声明可经知识查询读回。显式传 `document` 时仍核验所选节点，省略 `node_id` 时文档须恰有一个节点。

`blueprint_check(document, node_id, source, theorem, stage, proof_id?, mode)` 在明确选择文稿节点时使用同一 Lean 执行器。`source` 是数据根内实际 `.lean` 文件的相对路径，`theorem` 填原稿 `\lean` 中登记的全名，也可以是类型或普通定义。`stage="statement"` 选陈述里的候选，`stage="proof"` 须给出对应 `proof_id`。`mode` 决定这次请 Lean 检查什么。选了文稿的调用默认取得文稿专用回执，按[论文接口](docs/paper.md#当前稿件的形式化声明与实际证明路线)引用。需要将研究声明登记供知识库检索时，直接核验准确 Lean 声明，或在研究稿核验时显式传 `paper_only=False`。

| 目的 | 如何读结果 |
| --- | --- |
| 核实任意声明，包括类型、定义或已有的库声明 | `mode="declaration"`。实际解析、导出和证据有效时得到 `checked`，`proof_status="not_checked"` |
| 核实一个命题的形式陈述 | `mode="statement"`。可以得到只有陈述的 `formalized`。是否有证明值，应看这条准确声明和实际回执 |
| 核实命题的证明 | `mode="proof"`。内核实际检查证明、公理和依赖，只有通过才得到 `verified`。超时、缺依赖或拒绝会按真实状态返回 |

核验中如果源码、导入文件或其查找路径发生变化，候选执行器会拒绝此次检查，即使变化的文件已恢复原状。确认要使用的原稿和依赖后再重验该声明。

新回执会记录 `include_str "附件.txt"` 这类可直接确定路径的附件及其内容指纹。附件随后发生变化时，使用原回执前先重核。历史回执仍按当时实际记录的输入读取。

`verified` 说明这条 Lean 命题有证明证据。`\leanok`、`\mathlibok` 只是作者标志。新版历史查询要读到完整原回执和同目录配套的见证文件，核对两者匹配，才会采用这份数学证据。见证表明独立的读取程序在时限内读完了整份候选回执，并核对了内容指纹。完整调用若因发布、回读或收尾超过 180 秒，本次仍报超时。稍后归档的有效数学证据可以保留。

普通报错和超时返回 `diagnostic` 时，可用 `file_read` 打开 `diagnostic.path`，按 `diagnostic.id` 查排错摘要。调用方已绑定 Pharos 任务时，`task_get(task_id, with_events=true)` 也可查看近期诊断。目标、失败阶段、已确认的输入与错误一致时，同一条诊断会更新次数。发现反例或有复用价值的失败路线，记录准确条件、卡住的推理和证据，从 `gm_search` 按数学问题查找。仍可复用的编译原件各自保留。另有已确认原件的超时响应带 `committed_receipt` 定位，按原件、见证和调用状态分别核对。

存量回执在阶段收尾时按[管理知识库留存](modify.md#管理知识库留存)查看占用、依赖和处置。数学研究可直接继续用查询、送审、Lean 和论文工具。

首次使用新 Lake 工程时，正常请求先核对 `lean-toolchain`、锁定的 `lake-manifest.json` 及现有依赖，再准备本工程配置缓存与自有输出。准备计入本次请求时限。请先装好锁定的依赖版本。缺失的输出位置若经目录联接指向工程外，会明确报告所需路径。已存在的合法自定义输出仍按原来源检查。首次大工程的准备耗时和后续常规调用分别报告。

文稿专用核验只读取共享工程的配置、缓存和产物。需要的依赖尚无有效编译记录时，结果指明所缺模块；可用正常研究入口准备该工程，也可为需要单独准备的证明使用独立工程。

查现存声明与证据无需重新编译。核验使用已配置的 Lake 工程和该工程声明的工具链。旧回执按原版本取证。[工程与证据位置](modify.md#发布当前研究材料和正式-lake-工程)

需要和中文成果对应时，先通过 `fact_submit` 及独立审稿取得真实 `fact_id`。`blueprint_bind_fact(document, label, fact_id, expected_manifest_sha256, revision?)` 用清单的原字节指纹绑定候选事实及数学版本，再读新文档版本。引用已有稿件时给出已核对的 `revision`。随后用 `lean_review` 交出完整 `members`（以已登记的研究声明 `graph_id`、`name` 定位）、`source_scopes`（文档路径、准确 `node_id`、`stage`，证明阶段再给 `proof_id`）、拟议 `coverage` 及 `explanation`。独立审稿人核对全部成员如何共同覆盖中文结论、所需条件和各节点阶段。`partial` 是部分结论，`direction` 是单一方向，`conditional` 是多出条件，`unreviewed` 是尚无审查。只有准确事实版本、完整声明组、审查范围和当前证据都匹配，才能使用整组 `exact`。`lean_proved` 还要求必要成员的有效证明。

知识规则第 3 版用 `relation_list(relation_type="lean_correspondence", fact_id=...)` 返回事实 `source`、完整 `targets`（一个成员也用列表）、`group_id` 与 `record_revision`。也可按 `group_id`、准确成员 `module/name/revision` 或文稿 `node_id` 反查整组，多种条件取交集。`group_id` 绑定该事实数学版本和全部声明版本，`record_revision` 绑定具体一份不可变记录。用返回的 `relation_id` 读取该次审查及后续分页。文稿的 `document_revision` 与事实的 `fact_content_sha256` 各自回答“是哪一版”。`blueprint_fact`、`blueprint_lean`、`blueprint_uses` 分别查节点的事实、声明和分阶段引用。未解析端点、过期凭据和未审范围按原状态阅读。[知识查询参考](docs/knowledge.md)

## 用户要求写作时

新建 `kind="paper"` 任务时，将用户对本稿约定的交付要求写入 `paper_requirements`。选择级别、续接保留和整稿验收方法见[论文交付接口](docs/paper.md#当前稿件的形式化声明与实际证明路线)。

研究节点和普通报告可独立保存。用户要求正式论文时建 `kind=paper` 任务，并按同源构建流程创建论文文稿或选用已有原稿。`paper_build(task_id, source, output?, expected_sha256?, proof_statuses?)` 以文档清单或明确的 TeX 入口生成网页、依赖图和 PDF。`proof_statuses` 按本版 `proof_id` 标明逐份证明的核验状态。网页与打印版共同引用同一数学正文。未证节点保留未证状态。旧书版的 Axler 版式、按使用次数强制嵌套以及强制提纲或 `NESTED` 模板仅解释相应旧稿。 [同源构建](docs/paper.md#同源构建)

定义、命题和证明的数学框、框外思路说明与同一证明的续框见[数学环境与思路说明](docs/paper.md#数学环境与思路说明)。

构建在隔离目录使用真实引擎，发布前重核原稿。待审 PDF 使用带版本标识的新文件名，遇到冲突时另选名字。通过 `paper_accept` 后，用结果的 `delivery.html` 和 `delivery.pdf` 分别交给用户网页入口和 PDF。网页的章节、图和资源随同一目录发布。逐份证明的 Lean 标注及 PDF 内部链接规则见[共享写作规范](docs/paper.md)。

用 `build_id` 和 `review_materials` 将用户对本稿的具体要求及构建材料交给真正独立的审阅者，按[整篇审阅约定](docs/paper.md#真实独立审阅)审查。若同一审阅完成数学和逐页 PDF 检查，以 `paper_accept(task_id, build_id, review_task_id)` 登记正式验收并发布成品。两项分开审时再传 `pdf_review_task_id`。用 `task_get` 只读查询作者任务状态、原验收版本和实际成品。原验收已完成而交付目录缺失时，以 `paper_deliver(task_id, acceptance_id)` 恢复所选冻结稿。普通报告走 `kind="report"` 任务，可使用 Markdown 和预览入口。 [工具说明](docs/cli-and-tools.md#报告与论文)


## 阶段结束

阶段任务完成后，按[修改说明的阶段收尾检查](modify.md#阶段收尾检查)核对说明、实际版本和续接记录。
