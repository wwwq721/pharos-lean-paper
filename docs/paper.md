# Blueprint 写作与正式交付

这是 author、section_writer、reporter、acceptance 共用的唯一 `paper_interface`。四个角色完整参考[《Writing the blueprint》固定原页](../agents/resources/writing-blueprint/Writing-the-blueprint.html)，同时执行本共享指引和用户对当前稿件提出的要求。原页 SHA-256 为 `e9fdaff96ac48fc18e988bf6ca5904ed837ee28a28d401f56499195600c4f081`，包含 2025 年 11 月 5、8、17 日讨论，注明更新于 2026 年 2 月 28 日。政策保存原始 HTML 及本接口指纹，历史任务沿用所冻结的原件。 公开源码中的原件由 `python scripts/prepare-writing-reference.py` 获取。讨论及作者见[Lean 社区公开归档](https://leanprover-community.github.io/archive/stream/509433-Brownian-motion/topic/Writing.20the.20blueprint.html)。

指南面向准备实现当前命题、未必通读前文的读者：明确对象、量词、假设和定义；按数学需要抽出小引理；显式引用所用结果；补齐 Mathlib 尚未提供的前提。分别记录陈述阶段与证明阶段的 `\uses`。数学概念与形式化表达须准确对应，数学判断决定目标和关键推理。

## 研究顺序与核验范围

研究者自行选择证明方法，并决定何时推导、查阅 Lean、组织正文和开展形式化。正文按本稿要回答的数学问题及论证的依赖顺序组织。选择写法时，考虑读者贯穿全文需要掌握的对象、记号和前置结论。引入辅助空间、范数或编码时，交代它简化的推导，以及回到目标对象时保留的性质和相应依据。

正式提交时，按用户对本稿的要求核对当前陈述、证明和引用。使用已有结果时，核对准确版本、定理陈述、适用条件及在本稿中的实际用法。要求整篇稿件的证明路线与 Lean 对应时，逐项核对正文实际使用的构造、估计和推理所依据的 Lean 证据。等价改写、重排或合并后，仍须指出证据如何支持本稿的推导。采用新的实质推导时，为该推导补齐证据后再通过路线验收。

分别报告书面数学审阅、Lean 内核检查、当前稿件与 Lean 的陈述对应和实际证明路线对应的范围。按[文字证明的核验标注约定](knowledge.md#命题和具体文字证明的核验范围)核对证据，说明对象、量词、范数、测度、常数、严格性和指定构造的实质差异，以及实际证据如何弥合。主根通过、旧 `exact`、作者标志、构建和普通论文验收各按实际范围使用。

## 最小适配

源稿证明必须使用 `\begin{pharosproof}{目标标签}`，结束于 `\end{pharosproof}`。适配器核对准确目标后生成上游 `proof` 与 `\proves`；普通源稿 `proof` 不放行。分离证明及多个证明均保留，投影上游图时明确记录 `primary_proof_id`。已有 Mathlib 结果可准确引用或链接文档，不重复证明，不要求每个常规库引理单独造节点；登记的库节点可使用显式绑定的空证明。`\leanok` 和 `\mathlibok` 仅为作者标记，不能当真实内核或独立对应证据。未证、未实现节点可以保存和构建，保持实际状态。11 月 17 日聚合建议仅作展示分组，不生成虚假定理或丢失实际引用。

论文仅由用户触发；研究节点、草稿和普通报告无需先写论文。各角色沿本接口读同一指南，合同只约定职责、输入输出和真实来源，不另加次数、强制嵌套、固定章节、字数、禁词、常规计算全展开或新颖性门槛。下列版式及论证要求用于正式写作交付，不是保存草稿或独立 Lean 核验的前置条件。

## 数学环境与思路说明

网页与 PDF 的数学环境统一使用圆角细框和标题条：定义为浅黄色；定理、引理、命题、推论、性质等为浅蓝色；证明使用颜色更淡的独立框。长陈述、长证明及说明可跨页，不能为保留整个框而溢出页面。编号、标签、证明目标、引用和核验证据保持原义。

定义先明确所定义的对象及其所属集合或空间，再用定义式、集合构造、映射或充要条件确定含义。变量、参数、索引范围和量词必须明确；命名和记号须给出对应关系，已经明确的前文约定可以准确引用，无需重复展开。直觉、动机和通俗解释置于框外，框内的数学关系本身须足以确定对象。可以使用“设、记、称为”等中文逻辑和命名语句，不以符号密度或禁词替代判断，不强制为所有对象重做定义；须区分定义、需要证明的性质和解释。

稿件展示的每份证明都须明确引入对象。每一步推理都须交代所用的条件、定义或结果，说明依据如何适用于当前对象，以及由此推出什么。构造对象时须说明对象为何存在并满足要求。引用已有结果时须明确适用的版本、假设和结论，并说明条件如何满足。可以合写依据清楚的常规计算，合并分情况，或采用更直接的等价论证。读者仍需自行补出的推论应写进证明框。证明框内采用明确的数学语言，中文用于设定、命名、逻辑连接和引用。框外说明阐释思路，论证的依据与推导保存在证明框内。完整性由数学审阅判断。

需要解释选择某条路线的原因时，在同一份 `pharosproof` 内写 `\begin{pharosexplanation}...\end{pharosexplanation}`。显示顺序是“证明框 → 白底、无框、正常字体的思路说明 → 证明续框”；前后始终是同一份证明和同一个目标，`\uses` 仍归入这份证明。说明应放在完整段落或公式之间，不能用结束并重新开始两份 `pharosproof` 模拟中断。原本独立的两种证明仍分别保留两份 `pharosproof`，不合并它们的身份与引用。思路说明帮助理解正式论证，不承担正式论证中尚未写出的必需步骤。

## 同源构建

新建正式论文任务后，用 `blueprint_document_create(lean_name, paper_task_id=task_id)` 创建归论文任务管理的文稿。也可选择未登记的 TeX，首次构建按该论文任务登记。构建已登记的研究稿时可直接选择原稿，原稿继续归研究使用。跨稿或知识库引用按各自原件的准确版本读取。

用 `blueprint_source_write` 编辑稿件目录内登记的 TeX，已有文件写入时传原字节指纹。新增章节先用 `blueprint_sources_configure` 在 `editable_sources` 声明稿件目录内相应路径，再用 `blueprint_source_write` 创建，随后从正文加入 `\input`。外部共享源可作为输入读取。登记输入和比较指纹的通用用法见[研究文稿操作](../skill.md#研究一个-blueprint-节点)。

`paper_build(task_id, source, output=None, expected_sha256=None)` 的 source 为 Blueprint 文档清单或明确 TeX 入口，由唯一节点适配器归一。正文及显式引用的章节供网页和 PDF 共用；web.tex、print.tex 和宏可以分别处理显示，不能另写数学正文。不会自动发现未引用文件。旧 outline、% pharos-entry、NESTED 指纹、辅助次数和 entries.uses 不再是新版前置。

构建冻结文档、节点、分阶段关系、全部输入、指南和适配规则、环境及产物指纹。真实 Blueprint/plasTeX 生成 HTML 与依赖图，真实 TeX 引擎生成 PDF。复制输入至隔离目录后构建，结束重核原稿；正式发布只创建新 PDF：Windows 文件句柄在提交期间阻止普通写入和原子换目标，最后以不允许覆盖的原子改名发布完整文件。已有路径一律保留；expected_sha256 只检查冲突，匹配也不授权覆盖。主 AI 或其他调用方自行选择带任务、版本或时间标记的新路径，并把实际 output 链接交给用户，不为常规命名追问。工具不静默改名。构建成功只表示产物生成，不等于数学、内核或交付验收。

普通报告可用 `kind="report"` 任务交付 Markdown。需要 PDF 预览时使用现有 `pharos.orchestration.render.render`。正式 `paper_build` 从同源 Blueprint 清单或 TeX 入口构建。

## 真实独立审阅

构建返回 build_id 与 review_materials。把用户对本稿的具体要求、原稿、节点、引用、指南和构建结果一并交给真正独立的审阅者。审阅者依据当前正文和明确引用检查每份书面证明，发现跳步时在 `issues` 写明正文位置及读者还需补出的推论。稿件要求或声称形式化时，按本稿范围另行判定与 Lean 的对应。审阅任务冻结全部材料，交回实际结果与匹配宿主回执。paper_accept 核对当前原稿、文档版本、政策与实际 PDF。材料变化后重新构建和审阅，旧 pass 仅解释原绑定材料。

引用知识库成果时，用 `{fact_id, revision}` 将实际采用的数学版本加入任务材料和独立审阅材料。从稿件节点绑定事实时也传入该版本。登记候选绑定之后，审阅者仍须核对原件和该结果在正文中的实际用法。

paper_review.schema_version=3，绑定 build_id、policy_sha256、source_fingerprint、document_revision、pdf_sha256，并包含：

- verdict: pass、issues: [] 和说明实际检查范围的非空 summary。
- checks: {mathematics: true, structure: true, references: true}。
- nodes：以准确 node_id 为键，每项含 passed: true 和非空 scope，核对陈述、证明目标、阶段依赖及引用，不填旧次数锚点。逐节点核对对象所属范围、定义关系、量词、索引、运算及必要推理依据，准确区分定义与待证性质；scope 记录实际查过的内容。
- 实际 PDF 检查额外给出 checks.pdf: true 与 checked_pages: [1, ..., 实际页数]，每页恰好一次。

数学和逐页 PDF 可以同次真实任务完成，亦可分别完成。未证节点如实呈现不阻止构建；以已证口吻作出的主张须有准确依据。候选、作者标记、扫描、编译成功或单条声明成功不能代替相应范围的真实核验。

### 当前稿件的形式化声明与实际证明路线

`task_create(kind="paper", paper_requirements={"level":"ordinary"|"statements"|"proof_route"})` 保存用户要求。新建任务时带入用户已对本稿约定的要求，省略该字段时程序取 `ordinary`。该参数专用于论文任务。要求参加任务输入指纹，`task_continue` 保留已记录的级别，构建冻结任务输入指纹与要求并供验收核对。`ordinary` 允许未证节点和没有 Lean 候选的稿件。`statements` 要求全部实际节点的陈述与 Lean 对应，定理须有有效 Lean 证明，定义按相关声明检查。`proof_route` 另要求全部展示证明（包括非主证明）的实际证明路线与 Lean 对应，并核本稿引用与实际应用。

同一次真实独立 `paper_review` 必填 `formalization.manuscript_claim={level,scope,sources}`：审阅者报告稿件实际作出的最强声明；`scope` 非空，`sources` 列实际构建文本中的准确原字节范围。普通稿也要说明没有发现更强声明。程序取任务要求与稿件声明中较强级别。独立审阅者负责判断自然语言声明是否低报、与 Lean 的数学对应是否准确、正文推理是否完整。

源范围统一为 `{path,start,end,content_sha256}`（UTF-8 原字节、半开区间）。构建记录的 `formalization_inventory.items` 给出准确 `node_id/stage/proof_id/source/uses/dependencies/lean_candidates`；`dependencies` 绑定每个引用标签和准确目标节点。强级别必须取得准确被引用的外稿结果陈述与本稿应用证据；引用已有结果不要求重新审外稿全部证明。外稿正文实际纳入本稿时照常审全部显示内容。当前不能取得必要的历史外稿语义时明确拒绝强级验收，旧对应记录仍保留原义，不用旧 `exact` 顶替本次路线审查。

`formalization.statement_audits` 在两个强级别下恰好覆盖 inventory 中全部 statement。`route_audits` 只在 `proof_route` 下恰好覆盖全部 proof。每项复制准确 `node_id/stage`、证明项的 `proof_id`、`source/uses/dependencies`，并给出：

- `members`：选择真实证据的列表。按 `{graph_id,name}` 读取知识库已有声明，或按 `{group_id,record_revision}` 从真实旧组取得组件证据。为本稿调用 `blueprint_check(...)` 时，Lean 默认保存文稿专用回执并返回定位。用 `{graph_id,name,receipt_file,receipt_sha256,source,source_sha256}` 引用原回执和准确 Lean 源，其中 `name` 是所选声明。需要正式入库的成果另走知识库入口。服务重核实际声明版本、回执指纹和当前状态。没有作者 `\lean` 标记不单独导致拒绝；已登记标记须全部有准确选中对应；额外关键步骤声明只可来自同图该候选的实际依赖闭包。联合根图和回执按次读取复用。
- `contribution`、`comparison`、`differences`：说明证据的实际贡献和语义比较。statement 比较至少明确 `objects/quantifiers`；整体 proof 比较明确 `objects/quantifiers/norms/measures/constants/strictness/witnesses` 七类，确实不涉及时说明原因。`differences` 显式列空或列 `{description,resolution,status:"resolved",declarations:[实际已选声明名],compiled_source_locators:[...]}`，解决须绑定实际已核依据；“可以推导”不是新包装已核的证据。程序只查范围、结构和真实证据，语义是否充分由本次独立审阅判断。
- 每份 proof 另给 `status:"matched"`、`complete:true` 和非空 `steps`。每个实质构造或中间估计记录该证明内准确 `source`、`contribution/comparison/differences` 及所用非空 `declarations`；`compiled_source_locators` 只补充源码定位。细步骤只比较相关项，不重复七类空话。编译源定位选择 `{graph_id,root,source}`，`root` 必须是本项实际已核声明，Lean 源范围须在该声明所属、真实编译绑定的自有源中；程序核源文件及范围原字节，不声称该范围被内核单独核验。审阅者核该范围与实际声明证明的联系；同文件无关段落不能代替真实声明证据。

独审任务材料对选用的原始回执、根 Lean 源、实际声明所属 Lean 源和旧组原记录使用 `{path,binding_kind:"raw_sha256",raw_sha256}` 冻结，可用 `file_read/fact_get` 按需读取，不内联巨大回执。服务复用同图读取，核实际名称解析、当前回执、具体成员证明资格及根依赖闭包，外部依赖壳、Prop 定义和未核包装不冒充定理证明。局部步骤必须在真实 `owned_build` 已成功编译、整文件 SHA 相符的声明源中，结束重核所选原件。普通库引用可在 `library_references` 写 `{reference,statement,hypotheses,applicability}` 说明成熟结果的准确应用；这些文字和编译源范围只补充已有实际声明证据，不能单独证明新的关键构造或中间估计，也不要求每条常规 Mathlib 引理另核一个根。

验收记录保存有效级别、实际解出的证据版本和回执、审阅指纹与准确范围。只有当前稿件通过 `proof_route` 整篇验收，才可标注该版展示的证明已完整形式化。普通稿、陈述级验收或旧 proof-stage `exact` 各按其实际覆盖使用。同一结论采用指定测度、圆周或方形见证、具体常数时，须核对本稿证据对这些实际步骤的覆盖。

## 旧稿转换

维护时可调用 `pharos.orchestration.paper_migration.migrate_paper_sources(source_root, target_root, sources=[明确正文入口], dry_run=True)` 先预演，再写入独立目标。交付清单给出的完整可编辑正文优先于未填充模板。转换保留全部正文、证明与数学宏，用真实 Blueprint 解析产生节点；只按可核的原文结构绑定证明，歧义保留准确来源和未解析状态。普通 `proof` 未确定目标时不能通过正式构建。转换记录给出原字节快照和结构编辑依据；旧任务的冻结输入、原批准对象及旧 PDF/审阅保持原义，新增的续接元数据不授予新版验收。新的稿件仍须按本页重新构建与真实独立审阅。

## 跨文档依赖图与数学图形

跨稿 `uses` 必须在原稿清单明确登记目标 `document/document_id/document_revision/label`，并由同一 Blueprint 解析器找到准确节点。真实网页图以“外稿引用”虚线方框和陈述/证明阶段边展示，链接到本次构建内冻结的外稿版本、节点原文与完整来源；外稿节点不计作本文新定理。历史外稿必须取得经原证据校验的整份文档快照、宏与清单，缺失或版本不符时拒绝构建。目标原文与外稿资产参加同一源指纹及网页产物清单，不能只在查询结果中有边而在实际图中丢掉。

数学 TikZ 图保留原坐标、公式、图注和端点，由真实 TeX 图像编译生成网页 SVG，并与打印稿共用同一正文。旧页眉 `titleformat` 等版式指令可随新模板退役，数学图不能因此删除。网页缺图资产会使构建失败；实际 PDF 的输入记录也须与隔离源、系统 TeX/字体和生成辅助文件相符。成功生成图像仍需实际逐页检查。

## 发布与状态证据版本

本轮 policy 为第5版、build 为第4版、acceptance 为第4版；独立 paper_review 为第3版。构建记录明确 `publication.mode=windows_native_create_only`，绑定实际 PDF 文件对象身份及字节指纹。文件对象身份（FileID）只用于本次发布和验收时防止抢写，不是数学事实或文档版本编号；以后字节相同的受控迁移、归档定位仍沿原件证据和映射处理，不改写历史记录。较旧构建和原验收只解释原绑定材料，不能直接作为新版验收。已有 PDF 即使指纹匹配也返回冲突，调用方另选新路径；发布前被其他程序抢先创建的目标同样保留。验收期间也对实际 PDF 持操作系统写删保护并核对身份、字节与全部页面。保护释放后，外部修改会使当前稿件验收失效。该保护发布器本轮实际验证于 Windows；其他系统缺少对应已验证实现时明确拒绝正式发布，不回退为未经保护的覆盖。

所有原生图例、声明页与链接必须清楚区分：作者在 TeX 的登记和上游颜色汇总、尚未核对的 Lean 名称候选、真实名称解析，以及有准确回执的 Lean 内核结果。作者颜色或“完成”标记不能称为内核通过；搜索链接不保证名称存在或属于 Mathlib。本渲染器没有读取真实解析/核验记录时，明确显示未查询/未接入，不能给候选套上“已解析声明”或“Mathlib已有”的事实口吻。只有取得并冻结真实证据时，才另列相应核验范围。固定指南原 HTML 保持原字节不改。
