# 修改 Pharos

> 写大型程序（超过大致10个代码文件）时，应该在程序的根目录内维护唯一一个程序使用说明入口（skill.md）和唯一一个程序修改说明入口，并且在阶段任务完成之后检查，以便后续想要修改某些功能，或者使用时，造成偏差（程序修改和使用说明里都要加上这句话）

Pharos 的使用目的见[使用说明开头的根本目的](skill.md)。本页是替换、移机、部署与回退的唯一说明；查成果和开展数学研究请用[使用 Pharos](skill.md)。

修改 Pharos 的根本目的是增强 Pharos 对数学证明、探索、书写和论文交付的辅助能力。论文按用户要求的形式交付。未来更强的模型和不同 AI 软件应能利用继续研究所需的数学成果及其核验依据。辅助工具和工作步骤可以随 AI 能力和研究需要调整或替换。

为此，论证错误能被指出，未通过检验的思路按实际状态记录、正式收录与交付须通过相应核验；研究路线、证明策略、模型和分工由 AI 按具体任务自主选择，Pharos 的流程、模板和实现选择不构成对研究思路和证明路线的规定。组件、接口和内部实现可以演进，但功能、结论可靠性、运行稳定性、证明完整性、探索记录、关键核验和证据追踪能力不得削弱。

数学原文和事实身份按研究版本更新，旧稿按普通文件处理。当前核验状态依据对应版本的实际审查与核验结果更新，各次审查回执和执行证据按当时核验的版本保存，保留查证所需的原件。模块内部如何实现或替换，由相应模块在这些目标下决定。使用说明和修改说明各维护唯一正文，入口链接、安装副本和历史记录注明所对应的版本。

在维护源码内编辑程序根的 `skill.md` 和 `modify.md`，按组件发布流程将两篇正文带到安装包。连接已提供 `agent_guidance` 的服务时，HTTP 和 MCP 调用 `agent_guidance(entry="modify")` 都读取所连安装的本页。分页、指纹和按角色读业务技能见[在宿主内读指引](skill.md#在宿主内读手册和专业指引)。

## 找到要改的东西

- **维护源码**存放可修改的程序、技能、默认样式和知识规则。维护源码为当前仓库，安装根由操作者选择。安装可以采用维护源码中的部分组件版本。
- **研究数据**属于项目，位于实际配置的服务数据根。中文命题、自有 Lean 源、Blueprint 原稿、审稿回执和冻结依据按项目及原版本管理。
- **外部环境**包括目标安装的 Python、已安装的依赖包、Lean/Mathlib 工程、TeX/字体和浏览器，按该机实际版本与路径检查。宿主的派发能力、模型配置及密钥环境变量也须在目标环境分别确认。
- **历史资料**包括 `output/Pharos` 中按日期保留的安装备份、旧补丁和回执，数据根中的旧模板、`formal/history/`、`tasks/policies/` 以及旧任务冻结材料。目录中有相同名字的技能、CSS 或规则文件时，用下面的归属和版本盘点定位正在维护的原件。旧资料只解释原运行，不参加组件替换。

安装服务、MCP 网关和 Python 客户端用各自真实解释器导入程序。进程启动后可能一直运行旧代码。先在[使用手册的只读核对](skill.md#第一次连接)记录服务地址、PID、数据根和工具清单，再分清要替换的是盘上的哪一层。

角色授权与机器能力分开核对。`describe_tools` 只按现有角色给出接口；`components.available` 是启动诊断，短探测失败不筛掉研究接口，也不新增全发行登记前置。真实调用使用原有依赖、配置和固定版本解析器，缺依赖与原生解析失败分别保留明确错误；只读角色禁写、未配置或关闭的模型、任务与独审来源边界继续生效。修改这个路由层无需改 Blueprint 解析器原字节，因此不应让全部 `document_revision` 漂移。

## 判断一个单元是否完整

论文形式化交付门槛由 `paper_delivery` 的 `paper_formalization.py` 维护：任务要求参加输入指纹，build 保存该指纹及实际阶段清单；同次真实独立审阅核当前文稿声明和实际证明对应。当前 policy/build/review/acceptance 为 5/4/3/4，完整合同只在 [paper.md](docs/paper.md#当前稿件的形式化声明与实际证明路线) 维护。改动时针对普通稿可交付、强声明缺证拒绝、准确真实证据通过、全部显示证明及引用范围、回执/源码变化做实际样例，并核 HTTP/MCP 的同一 task_create 参数。旧组与旧验收只按原范围读取，不新增事实写入或新独审任务种类，不修改数学解析器身份。

先从已发布说明、实际调用这个单元的程序和已有成果，写明受检版本承诺完成哪些事。每项写出调用入口、必要输入、使用者应得到的结果，以及哪些情况应该拒绝。再对照候选的 `modules.json`。即使一个文件连同清单条目一起删掉，原来依赖它的职责仍可由这份对照查出。

- 沿入口一直查到会实际读取的程序、规则、角色指引和模板。每份原件有一个归属。多个角色共用的正文登记一次，在各角色的阅读入口引用它。注明所需的其他单元、外部程序或服务，以及可选件缺失时仍可使用的功能。
- 在隔离目标从使用者的正常入口完成一项有可辨认结果的任务。对版本错配、必要材料缺失、输入无效或可选件停用等与该职责有关的情况，检验具体返回值及留下的状态。承诺读旧数据的单元还要用原版本的材料复查。
- 记录受检版本、入口、样例和结果。文件指纹用来确认具体版本；角色是否能取到正文、读写能否往返、回退后旧结果还能否读出，分别由对应行为证明。真实外部服务和本地模拟各记所测范围。满足这些对外约定后，单元内部的实现和替换方法由该单元维护。

## Lean、知识库与论文的模块边界

更换 Lean 执行器或论文工具时，要能按原版本接续数学成果和核验证据。维护时分别核对调用所需的模块、实际读写的数据以及安装清单中的依赖。

- **Lean** 根据指定工程、源码和目标声明执行核验。研究及文稿的原始证据分别存于 `formal/receipts/` 与 `formal/paper-receipts/`。普通失败的排错摘要存于 `diagnostics/lean-failures.json`。这份运行记录最多保留 128 条、384 KiB，下次写入时去掉 30 天前的条目。保留新产生的模块来源及加载原件，并对实际落盘的回执和见证执行旧版兼容的读取。独立执行依赖基础平台、Lean 环境、证据读取和执行器。 [Lean 使用入口](skill.md#从声明核验到中文对应)
- **知识库** 按事实编号和数学版本维护命题、文字证明、依赖及对应审查。读取证据时保留原回执和原审查范围。命题已有 Lean 证明时，核验范围仍按所对应的陈述或具体证明判断。单独停用执行器，已保存的成果仍可查。原工具链缺失时，原回执仍可读，当前有效性标为待重核（`stale`）。[知识查询](docs/knowledge.md)
- **论文** 按事实编号和数学版本只读引用知识库。原稿、引用、构建和本稿验收记录归论文侧。本稿发起的 Lean 核验使用稿件专用回执。引用已有结果时，核对所引版本的证据、适用条件及本稿用法。编辑、构建、核验或移除论文原稿后，知识库条目、全局声明索引和既有核验状态应保持一致。需要入库时走知识库登记。具体文字证明的 Lean 标注按本版该份证明实际使用的构造、估计和推理核对。任务要求或稿件声称整篇路线已核验时，另检查全文展示的每份证明。定稿文字路线按数学推导的完整性和简洁性选择。[论文验收](docs/paper.md#当前稿件的形式化声明与实际证明路线)

### 统一服务、稿件输入和共享 Lean 工程

- **统一服务按需使用知识库。** HTTP 和 MCP 共用工具契约。停用知识库后，原 Lean 入口仍执行核验、保存并返回原回执，普通文件材料和本地文稿继续可用。需要事实或历史知识记录的调用在使用时检查所需组件。完整安装继续自动登记公共 Lean 声明索引。恢复知识库时，可从已保存的公开回执查到停用期间的核验。卸下事实存储时，同时卸下依赖它的探索记录组件。[服务入口](pharos/gateway/server.py)
- **研究稿的有效输入独立于论文的活动源码。** Blueprint 的读取和源登记按实际读入的文件及文稿归属检查。研究稿直接或间接读入一份论文可编辑的 TeX 时，指出冲突的文件。使用 Blueprint 的专用接口维护文稿清单及输入。普通文件写入拒绝新建或改写归属清单，旧命名的有效清单也参与归属检查。论文与研究稿通过独立资料中的固定 TeX 版本共用宏或章节，或按编号和准确版本引用结果。已有 `formal/blueprint/snapshots/<SHA256>` 原件可作为只读的补充材料。迁移时保留旧证据的绑定，重读受影响的活动研究稿，记录引用及文档版本的变化。[Blueprint 源检查](pharos/blueprint/registry.py)
- **论文核验只读共享工程。** Lean 复用已核验的依赖，将临时探测和中间文件放在运行目录。本稿从源码核验时，从标准输入交给 Lean 待核文本，并保留原文件路径供相对引用和声明定位。新回执与自有编译记录绑定 `include_str` 中可直接确定路径的附件，读回时核对实际路径及字节指纹。正式回执仍归文稿专用目录，历史回执按原范围读取。已有依赖缺少有效编译记录时，先由独立 Lean 入口准备。普通核验、论文核验和校验共享证据的操作按实际工程及所共用的目录取得同一组锁。Windows 锁由系统协调。[Lean 执行](pharos/integrations/lean.py) · [工程锁](pharos/integrations/lean_environment.py)

### 改动后的检查

用同一个隔离样例核对受影响的入口。

1. 实际卸下知识库组件，通过原 HTTP 入口核验并读回原回执，检查查库调用报告缺少的组件。装回知识库后，再查已保存的结果。单独停用 Lean 执行器时，核对已有文字证明和原证据仍可读。
2. 核对论文所引用的事实版本、原回执和独立审查。编辑、构建、核验或移除稿件时，比较知识库条目、全局声明索引、回执和活动研究稿的查询结果。共用 TeX 的样例覆盖同目录、跨目录和间接输入，并试用普通写入改动归属清单、读取采用旧清单名的论文输入。改变数学假设或证明路线后，核对旧证据的适用范围。
3. 在共享工程目录实际不可写的隔离环境，用已编译目标和需要直接核源的目标检查论文 Lean 核验。核对目标、源码、实际依赖、公理及回执。恢复隔离工程权限后，单独改变源码通过 `include_str` 读取的静态附件，复查原回执的有效性。并发验收覆盖同一工程及其路径别名，核对前后编译产物与运行中的写入。
4. 在同一隔离工程重复普通失败，改变源码再核一次。查看诊断的记录编号、计数和实际新增的文件。再核有新完成模块、派生加载索引损坏和正式回执落盘后响应超时的样例，并核正常入口仍能从真正的原件恢复查阅和复用。

## 查看一个单元的完整交付件

操作脚本在维护源码的 `scripts/manage-modules.py`。一个**单元**是一起发布、能通过同一组检查的一组文件。维护源码根的 `modules.json` 是候选文件归属、依赖和检查入口的唯一清单，`outside_modules` 另列启动配置、外部环境、开发测试和历史资料。Windows 整装器 `scripts/install-windows.py` 和数据发布器 `scripts/publish-data.py` 随 `platform` 单元在停机时更新。接管旧安装后，`.pharos-modules/state.json` 记录该安装实际选用的组合，用 `verify` 核对。下列 PowerShell 示例从维护源码的仓库根运行，按实际安装替换路径。

```powershell
$pharosSource = (Get-Location).Path
$pharosInstall = 'C:\MathTools\Pharos'
$pharosPython = Join-Path $pharosInstall 'runtime\venv\Scripts\python.exe'
$pharosTool = Join-Path $pharosSource 'scripts\manage-modules.py'
$pharosCatalog = & $pharosPython $pharosTool catalog --source $pharosSource | ConvertFrom-Json
$pharosCatalog.PSObject.Properties | ForEach-Object { '{0}  {1}' -f $_.Name, $_.Value.spec.title }
$pharosUnit = (& $pharosPython $pharosTool catalog --source $pharosSource --module paper_writing | ConvertFrom-Json).paper_writing
$pharosUnit | ConvertTo-Json -Depth 12
```

先从目录选出和任务相符的单元 ID，再读单元详情。`files` 是逐个相对路径及 SHA256（原始字节的内容指纹），`version` 绑定文件和单元声明。`spec.contract` 说明承诺的接口，`requires`、`optional_requires` 是必需、可选单元及接口号，`imports` 是实际导入检查项，`entrypoints` 与 `checks` 给出原有入口和测试。`routes` 列出角色所读的材料；遇到 `@名称` 时在本单元的 `shared_resources` 查原件，短转向的目标见 `redirects`。安装与候选来自不同的目录，候选可取自修改后的维护树或另一份相容的发行源码。按这组相对路径取得全部文件，包括短转向及其实际正文，保留清单和相应依赖。

已登记的安装用 `& $pharosPython (Join-Path $pharosInstall '.pharos-modules\manage-modules.py') catalog --target $pharosInstall --module paper_writing` 查它**实际选用**的文件组合。同样的 `--module` 配 `--source` 查的是候选。`verify` 报告目标解释器的实际导入、已验证的资源/知识规则/调用约定及运行过的软件样例，范围取决于安装中已知的单元。对实际外部编译器、宿主和模型的检查仍须通过它们各自的入口。

| 你要改什么 | 怎样挑选和检查 |
| --- | --- |
| Blueprint 的文稿、节点或编辑 | `blueprint` 管理研究稿与论文稿的归属、原生解析、证明目标、阶段引用及身份。`service` 提供创建、读取、源文件编辑和输入登记接口。论文编辑限定在该稿拥有的 TeX，已登记研究原稿可作为只读构建来源。凡是查知识、核 Lean、审中文对应或组稿时用到节点的地方，都须能追到同一解析器、同一版数学原稿。[节点操作](skill.md#研究一个-blueprint-节点) |
| 写作方法、角色或论文排版交付 | `paper_writing` 的四个角色都读 `paper_interface`（`docs/paper.md`）和唯一 `writing_guide`（随包的《Writing the blueprint》原页）。`paper_style` 管同源正文的网页与打印模板、宏和预览样式。`paper_structure` 查节点、引用和证明目标，`paper_delivery` 冻结、构建并验收，`tex_pdf` 提供真实 TeX 排版，`markdown_pdf` 服务普通预览。改专业接口或指南后，重核各角色取得的原件和新任务的冻结政策。[论文接口与指南](docs/paper.md) |
| 知识标签、节点关系或对应审查 | `knowledge_rules` 给出知识规则第 3 版，`knowledge_query` 按关系、阶段和准确版本读证据。`lean_correspondence` 绑定事实与整组声明的独立审查。`task_materials` 冻结任务输入，`mathematical_review` 管中文事实审稿。改事实写入或材料格式时，对照 `fact_store` 及实际使用这一格式的所有调用方。[知识协议](docs/knowledge.md) |
| 核验 Lean 或读取旧证据 | `lean_environment` 检查配置和实际工程，`lean_execution` 直接调用真实 Lean 并发布原始执行回执，`lean_evidence` 校验与读取回执。`lean_correspondence` 按准确声明和事实版本处理知识库登记与对应审查。改执行器须用普通声明、命题、依赖和失败输入复验。旧审查按其冻结的原件、工具链、目标和范围取回。[实际核验入口](skill.md#从声明核验到中文对应) |
| 服务、客户端、宿主或直接模型 | `service` 定义业务与权限，`http_api` 经 HTTP API v2 提供唯一业务接口，`http_client` 调用该接口，`mcp_gateway` 只按同一契约转发。`host_agent` 由宿主真实派发，显式选择 `model_api` 才走相应外部模型。接口变更一次，沿调用链核对参数、分页、错误和返回证据。更换宿主按本页末节验证。 |
| 用户和维护者读的手册 | 选择 `guides`。工作区入口和外部宿主指引可指向同一正文。安装里的两篇正文由该单元发布。数学审稿和写作任务实际读取的合同、方法技能及样式都各有业务归属。 |

沿用同一接口的替代件，编辑该单元原件和需要的 `files` 即可。新增单元时，在候选清单内另给 ID、接口、文件、依赖、导入及验收。要卸下已有单元，在候选源码中移除该声明及其归属文件，或将移交的文件登记到新的唯一属主，再在计划中选旧 ID 和必要的配套单元。版本不兼容会拒绝预演。依赖方需要变更时，显式同选相关 ID。程序不会自动把所有其他候选变化打包。新实现需要外部程序或 Python 包时，在目标环境准备指定版本，核实导入位置和真实外部命令。正式库留给正式任务。

更换工具或研究流程时，在正式维护源码中完成替换，验收通过后发布到实际使用的安装版。必要时转换仍在使用的资料，并验证新版能接续研究。确认没有剩余使用方后，从正式版本移除已被替代的旧实现和入口。确需暂时兼容时，写清仍依赖这一实现或入口的材料或调用方，以及何时可以撤除。

数学框与证明内说明由 `paper_style/presentation` 的 TeX、CSS 和原生网页模板实现。`tex_pdf` 在隔离副本分段并保留证明目标和引用，沿用原生依赖图的节点与边，在构建时把图画好。`paper_delivery` 按证明编号冻结核验标注，并负责正式 HTML 和 PDF 的发布。样式复核覆盖实际网页、PDF 的内部跳转、证明跨页和同一命题的多份证明。依赖图验收须在浏览器直接打开交付的本地文件。交付目录继承配置输出目录的访问规则。

本机候选试验应使用已配置好排版工具的实际普通账户，在独立程序、数据、运行目录和端口的候选服务中调用 `paper_build`，不借用正式研究根。构建环境记录进程令牌取得的真实账户/SID（其他系统记录实际用户号），不是 `USERNAME` 或 `APPDATA` 字串；账户名称属于机器配置，不写成程序通用准入条件。测试客户端及独审者均沿该候选服务构建，不从各自受限环境另启 TeX；真实工具和已有格式文件的版本另行核对。

运行单元声明的回归检查时，在隔离维护源码的根目录使用准备好的测试环境，例如 `& $pharosTestPython -m pytest @pharosChecks`，其中 `$pharosChecks = @($pharosUnit.spec.checks)`，`$pharosTestPython` 是该测试环境的解释器。再通过部署后的正常入口复查，才能核实实际使用的是替换件。

## 改动 Blueprint 时保留哪些约定

**原稿和身份。** 由 `pharos.blueprint.parse_document` 从已登记的原件解析。`document_id` 是文档的稳定编号。`document_revision` 绑定准确入口、实际正文、宏和模板等输入的原字节、影响解析与关系的清单字段及解析器版本。网页和打印引用同一数学正文。`node_id` 由文档编号、该版本和唯一标签组成。换正文、宏、事实绑定或跨稿引用版本后，按新节点重做受影响的核验。事实可被不同文档引用，已有 `fact_id` 保持原义，数学内容版本另看 `fact_content_sha256`。

**编辑和证明目标。** 在正常入口验证建一个无事实、无论文任务的研究文档，安全改已有正文与宏，从普通资料目录加入新章节，登记附加源并修复坏稿。清单和已登记 TeX 按原字节指纹比较后写入。区分原生程序实际读取、本地包的字面引用、作者显式登记和未能解析的动态项。对复杂的本地同名包，须用显式登记覆盖漏掉的实际输入，并试改内层文件，确认版本变化。`\begin{pharosproof}{目标标签}` 把证明绑到准确节点，分离放置和多个证明均可。应能读出陈述的 `\uses` 及各 `proof_id` 的引用。普通未绑定的 `proof`、错目标和悬空引用须报告到具体位置。作者勾选 `\leanok`、模型给出肯定报告或构建成功都各有自己的记录。

**知识规则第 3 版。** 从 `relation_list` 与 `relation_get` 读回下列关系，核实方向、端点和证据。

- `blueprint_fact` 由节点指向准确中文事实及数学版本。初次绑定是候选，确认程度按绑定依据及审查范围显示。
- `blueprint_lean` 由节点的陈述或具体证明指向实际可解析的 Lean 声明版本。一个名字可能重名或缺证据，留在 `unresolved`，不能凭文本造一个端点。
- `blueprint_uses` 从引用方指向所引用的节点。跨文档目标要有路径、文档编号、文档版本及标签。原件不足时保留缺项。该关系描述文稿写出的依赖，Lean 声明图另记录从实际表达式提取的引用。

中文事实与 Lean 的整组对应由 `lean_correspondence` 单独记录。`source` 指准确事实，`targets` 始终是完整列表。`group_id` 绑定事实编号、数学版本及去重后的全部 `module/name/revision`，换排列保持同组，换成员或事实数学版本产生另一组。`record_revision` 是该份不可变记录的字节指纹，`relation_id` 可定位那次审查和证据分页。`source_scopes` 绑定准确文档节点、`stage` 和证明阶段的 `proof_id`。用公开 `relation_list` 从事实、组、准确成员、节点及其交集查回完整记录，验证分页保留全部成员，错配产生空结果。不同阶段、另一文档或同组另一次审查要核对各自的记录。完整 `exact` 只适用于独立审查实际覆盖的整体。`partial`、`direction`、`conditional`、`unreviewed` 及失效各自展示，组内单条声明继续显示自身的核验状态。

**真实内核和不可变证据。** 普通类型或定义经 `mode="declaration"` 成功得到 `checked`，证明状态为 `not_checked`。命题的形式陈述可为 `formalized`，已核得证明才为 `verified`。取实际 `formal/receipts` 原回执，核查目标、输入及依赖、工具链、工程与构建位置、时间及原字节，再区分 Lean、中文整组对应和作者标志。`lean_decls`、节点索引、编译回执定位索引、缓存的依赖清单、`.olean`、图和网页均可由相应原件产生。冻结的审稿和构建材料属于当次证据。修改索引日期、重排显示字段或迁移文件不改变历史核验的日期、对象或结论。

**Lean 执行器。** 隔离复现原版成功根与已知超时根，固定源码、工具链及现有产物，再测新版本的冷、热运行。不同请求在同一 Lean 进程内可能观察到前一请求留下的环境。当前实现为不同请求分别启动真实 Lean 探测，只对完全相同且经原回执认证的请求跨次复用加载清单。编译和证据检查都绑定原生读取的导入头（顺序与模式）、选项、实际输入与产物、自有依赖、Lean 运行程序及其动态库（Windows DLL）的内容。只把导入名称去重后比较会丢掉这些差异。按模块续接中断检查时，从原回执重核已完成模块的这些绑定，再继续未完成的部分。

工程冷初始化在第一次可信环境/搜索路径快照与来源守护前，按实际工程配置创建缺失的本工程输出根并加载配置；沿用锁定本地依赖检查及 `--no-cache --no-build --keep-toolchain`，不编译数学或更新依赖。准备计入同一 deadline，之后重新读取元数据和全部来源/终检；不能忽略缺失路径来掩盖变化。新建路径先全部解析，拒绝经 junction 在工程外新增，已有合法自定义目录不因此禁用。验收至少包含全新无配置/输出缓存工程的正常 Blueprint 首次调用，以及真实输入变化和新建路径逃逸拒绝；已初始化工程的旧性能结果只保留其原范围。

工程版本查询未完成时必须拒绝，不能把两次相同缺项当成稳定环境。成功的环境记录不混入运行诊断，拒绝原件另存期望值、实际读数和查询错误；预算耗尽也保全已读诊断。核验中的本地 Git 查询至多使用剩余总时限内的 30 秒，普通历史查询仍为 3 秒；合法的非 Git 路径依赖保持原支持方式。查询失败与实际版本变化分开解释，不能凭随后读数一致就断言前次一定是超时。

候选 Windows 执行器使用第 5 版模块来源绑定。先找出要监测的目录。首次采信路径或加载来源前，启动按文件名记录的目录监测，重新核对布局，并一直监测到实际编译、模块终检、目标声明核验及回执发布。覆盖源文件、搜索目录、配置和工具链，也覆盖尚不存在的较高优先级同名文件、模块名对应的目录、编译伴件，以及中间目录联接和嵌套联接的真实目标。已选输入另核实际内容。相关文件短暂出现又消失、事件缓冲区溢出或覆盖无法确认，都使本次核验失效。当前模块先在私有随机目录生成产物，移入正式位置时逐件核对名称和 SHA256。写入许可只限当前模块的确切输出，其他导入的变化仍会被检出。新协议续编只采用带这项保护且已完成终检的模块证据。较早的第 4 版模块记录按原范围读取，需有第 5 版保证时重新编译。

第 4 版回执发布协议由独立的读取程序在时限内打开候选原件，核对全部字节的 SHA256。归档时成对保留原回执及同目录的 `<原回执文件名>.<nonce>.commit`（`nonce` 为本次标识）。历史接口只有在两份完整文件均可读且匹配时才首次采用数学证据。临时进程通信、原件中的成功状态或作者标志都不足以提前采用。旧版真实回执按产生时的协议解释。

持久见证只记录预算内实际完成的候选读核。`usable_after_seconds` 计到发布方成功回读成对文件的时刻，不能据此确定历史读者最早可用的时刻。`return_seconds` 计执行器整次调用，正常 API 还要由调用方实测从发起到收齐响应的总耗时，包括等锁、核验、持久发布、回读和收尾。本轮指定的九项均须经正常 API 返回 `verified` 且在 180 秒内完成。迟归档的有效数学证据可以离线保留，超时调用仍记超时。错误和输入变化另留实际事件。未来可按相同依据验证新的探测或缓存算法，数学路线由研究问题决定。

**论文独立验收。** 实际从四个角色取得同一指南，用含未证节点、独立小引理和显式目标的源生成真实网页、依赖图与 PDF。跨稿引用冻结目标版本，文中数学图保留相同坐标与标注。正式 PDF 只在新的输出路径原子发布。验收须覆盖他人抢先新建目标、已有 PDF 指纹恰好匹配这两种冲突，分别核对原字节和返回路径。由操作 AI 另选带版本标识的新名，将本次实际输出交给审阅者及用户。独立审阅核对整份数学内容、各节点和实际 PDF 的每一页。旧版 Axler、使用次数嵌套、`NESTED` 和强制提纲只解释相应历史批准对象。[论文接口](docs/paper.md)

## 盘点、预演、切换与回退

1. **盘点安装。** 在安装根第一次进入模块管理前运行 `audit`。`changes` 比较完整候选和实际安装。`unowned` 列出缺少归属的现有程序文件。先弄清独有项和本机自定义，解决遗漏的归属。将这次盘点保存为安装根之外的新 JSON，读过并核对 SHA256 后做 `bootstrap`。登记目录 `.pharos-modules/` 保留实际旧字节、回退起点及所用维护器。下一次直接用该安装登记的维护器。`known=false` 表示某个旧单元和此次候选的文件组合不同，接口未经确认。初次接管存在此类旧单元时，首次业务代码切换应选择完整候选（`--all`）或显式选齐未知单元及联动项。只有纯人读 `guides` 可在此之前单独切换。
2. **预演。** 对一个或多个确切 ID 运行 `plan`。`base_head` 是当前目标起点，`source_id` 绑定整套候选版本，`selected` 是所选单元，`versions` 是所选单元的前后版本，`changes` 列每一处旧/新字节指纹。`dependencies` 给出预计组合中各单元的依赖，`other_source_changes` 列未选择的其他候选差异。保存 `plan_id`。多个单元的接口须同时变动时重复 `--module`。单独更新本手册时，`--module guides` 的计划必须给出 `guides_only=true`。
3. **在隔离目标演练。** 用独立的程序、数据、Lake 工程、运行与输出目录和端口，保留原版本成功、失败和耗时的真实基线，再换完整候选。按单元目录列的检查，从正常业务入口取得成功结果和拒绝结果，回退后核对旧字节及实际行为。涉及排版、Lean 和真实宿主时，分别取各自证据，由独立上下文复查关键变更、当前材料与验收缺口。模拟检查注明范围。HTTP 覆盖业务路径，本轮 Blueprint 切换只做一次真实 stdio MCP 转发，对照相同服务、角色、工具和材料的结果。改动影响研究接续或工具替换时，用一个受影响的实际任务演练，确认继续研究所需的材料可用，所采用的核验记录可追溯到当时核验的版本，并记录连带改动、资料迁移和用户介入。
4. **正式切换。** 再读在用任务和服务记录。需要替换业务代码、合同或默认样式时，协调在途任务完成、停止受影响服务和网关，保留配置及可验证的程序回退点。再次运行 `plan`，核对目标和范围后，将此次正式目标的 `plan_id` 交给 `apply --expect`。源、目标或依赖发生漂移时，查清修改、重新盘点并重做计划。仅 `guides` 中的人读说明有独立的在线发布方式。每次按实际清单核对涉及的路径。
5. **确认实际运行版本。** `verify` 核对受管文件并用安装根自己的 Python 验证导入。检查 `python`、`imports[名称].origin` 和 `distributions` 的实际包版本。启动该安装的服务，重新连接网关，核对 `/health` 的 `pid`、`data_root`、`program_release.mode/head/program_root`，以及 `/v2/capabilities` 的 `program_release.modules[单元].version/known`、`imported_python` 和正常业务读回。在 `mode="managed"` 的进程，启动时的 `head` 和模块版本应与本次部署相符。只在不停服务时更新过 `guides`，客户端实际读到的两正文可按字节指纹另核对。`mode="checkout"` 是直接从源码启动。旧服务不带 `program_release` 时，记为“进程未报告模块指纹”，在隔离端口测试或受控重启后取证。
6. **回退。** 对最近一笔要撤回的发布，带它的准确事务标识执行 `rollback --expect`，再做 `verify` 和同一只读业务检查。运行代码回退后按同样方式重启并复核该进程。中断且存在未完成事务时先用 `recover` 检查恢复，核对基线后再继续。程序回退与数据代际切换分别操作。先读回切换后新增或改动的命题、文档、审稿、任务和回执，确认旧程序对当前数据的读取与写入均相容，才恢复写入。不相容时保留新增成果和写入保护，使用与这些材料相容的版本恢复运行。

**首次登记**时使用下面的命令。`--output` 只接受位于安装根之外、尚不存在的 JSON 文件。`audit` 返回文件名和原始字节 SHA256。`bootstrap` 会再盘点并比对原件。

Windows 新版 `bootstrap` 会让原本能读程序的宿主也能读取版本登记、锁文件和发布回执。旧程序原件备份保存在私有的 `.pharos-modules/objects/`。旧安装若遇到登记目录拒绝读取，先用 `reader-plan --target <安装根> --plan-file <安装根外的新JSON>` 生成计划，核对登记路径、`head`、新增读取权限和输出的 `sha256`。确认后用 `reader-apply --target <安装根> --plan-file <同一JSON> --expect <sha256>` 修复，再用原宿主读取版本。要恢复原权限，用 `reader-rollback` 配同一组参数。每个命令都支持 `--help`。旧安装已固定的维护器缺少这些命令时，直接运行经核对的维护源码 `scripts/manage-modules.py`，无需切换安装中的维护器。

```powershell
$pharosBaseline = Join-Path $env:TEMP ('pharos-before-' + [guid]::NewGuid().ToString('N') + '.json')
$pharosAudit = & $pharosPython $pharosTool audit --source $pharosSource --target $pharosInstall --output $pharosBaseline | ConvertFrom-Json
if ($LASTEXITCODE -ne 0) { throw '盘点失败，请查看维护器的报错' }
$pharosBaselineId = (Get-FileHash -Algorithm SHA256 -LiteralPath $pharosBaseline).Hash.ToLowerInvariant()
if ($pharosAudit.sha256 -ne $pharosBaselineId) { throw '盘点指纹不符' }
Get-Content -LiteralPath $pharosBaseline -Raw -Encoding UTF8
# 登记前可只读预演。登记后的 plan 使用当前登记状态，省略 --baseline。
& $pharosPython $pharosTool plan --source $pharosSource --target $pharosInstall --baseline $pharosBaseline --module guides
# 审阅并确认要接管这个安装后再执行下一行。
& $pharosPython $pharosTool bootstrap --source $pharosSource --target $pharosInstall --baseline $pharosBaseline --expect $pharosBaselineId
```

**更换已经登记、接口已知的单元**时，以下以论文写作方法为例。预演和切换用相同选择，且使用目标对应的管理器。首次代码切换若需 `--all`，应在两处同时换用 `--all` 并审阅完整变更。

```powershell
$pharosTool = Join-Path $pharosInstall '.pharos-modules\manage-modules.py'
$pharosSelection = @('--module', 'paper_writing')
$pharosPlan = & $pharosPython $pharosTool plan --source $pharosSource --target $pharosInstall @pharosSelection | ConvertFrom-Json
if ($LASTEXITCODE -ne 0) { throw '预演失败，请查看依赖或版本差异' }
$pharosPlan | ConvertTo-Json -Depth 12

# 正式切换前，先完成隔离验收并协调受影响的服务和网关。
$pharosChange = & $pharosPython $pharosTool apply --source $pharosSource --target $pharosInstall @pharosSelection --expect $pharosPlan.plan_id | ConvertFrom-Json
if ($LASTEXITCODE -ne 0) { throw '发布未成功，请核对报错与当前状态' }
$pharosChange | ConvertTo-Json -Depth 12
& $pharosPython $pharosTool verify --target $pharosInstall
```

**回退或中断恢复**另行执行。最近一次真正写入的 `apply` 或 `verify` 返回当前 `head`。`already_installed` 只表示该次没有变化。确认要撤销的那笔事务，执行 `& $pharosPython $pharosTool rollback --target $pharosInstall --expect $pharosChange.head`，再查 `verify`。存在未完成事务时则执行 `& $pharosPython $pharosTool recover --target $pharosInstall`，核对所恢复的 `head`。此流程只管理程序单元。

**新机或隔离试装**使用 `scripts/install-windows.py` 建立一个尚不存在的安装根和该目标自己的虚拟环境。先备好可工作的基础 Python、源码 `runtime/wheels` 的离线依赖、独立的数据、运行、输出目录及所需外部工程，在源码根执行以下命令。需要正式论文验收时，另在目标解释器准备可导入的 `pypdf` 并查看服务的 `components.paper_acceptance`。参数变量填写目标机实际绝对路径。完成后用本节的 `audit/bootstrap` 登记，启动时指定隔离端口。首次安装入口负责建立环境。已有受管安装的组件替换继续用 `plan/apply`。

```powershell
& $pharosBasePython .\scripts\install-windows.py --target $pharosTrialInstall --data-root $pharosTrialData --runtime-root $pharosTrialRuntime --output-root $pharosTrialOutput --lean-project $pharosTrialLean
```

要从旧安装练习回退，先取得相应老版程序原件，在独立根配置自己的 Python、与该根匹配的包导入位置以及试验数据，再用待发布的完整候选执行盘点和预演。真实研究数据、生产虚拟环境和正在用的编译工程不作试验写入目标。

### 发布当前研究材料和正式 Lake 工程

程序组件用 `plan/apply` 发布。日常 Blueprint 节点、关系、源文件和证据通过正常接口逐件保存，以读取的准确版本防止覆盖，不需要整库搬移或管理员权限。批量改变结构或工程位置时，盘点受影响事实、声明、文稿、在途任务及引用，保留原件、旧证据、缺项和可核对的备份。需要转换时才在独立目标转换并逐项对账，邀请独立审阅者核转换覆盖和采用的证据；缺材料记 `unresolved`，旧记录仍解释其原范围。

这里的 `generation` 是整批输入的指纹。`scripts/publish-data.py --root <正式数据根> <操作>` 提供合作发布协议 2：公开维护标记、Pharos 及参与 AI 共用的访问租约、任务排空、操作前后原件核对和保全备份。它不阻止无关应用直接改目录，不修改目录访问权限。参与 AI 的直接写入也必须经相同租约或先协调停写。Lean 编译来源的连续保护、完整证明、公理与原件见证是另一项数学证据要求，不因这个发布协议改变。涉及程序换版时分别保留原程序、原配置、研究材料与外部环境。

1. 批量维护前，记录实际程序、配置、数据根和任务状态，协调旧服务与参与 AI 停写。`inventory` 的 `complete_sha256` 包括普通文件、空目录和链接记录，外部依赖只记链接目标。准备并核对备份；不要覆盖旧证据。首次接管尚未遵守合作锁的旧服务时，仍需确认旧进程停机；`--previous-pid/--previous-port` 只用于这次明确接管，必须成对提供。它们留作历史，不在协议 2 的每次操作反复检查可重用的 PID。
2. **保留现有目录维护：** 用准确对账的独立备份执行 `begin-edit --backup <备份根> --source-sha <活动根与备份共有的完整指纹>`。它取得合作租约、等前台和后台访问排空并核任务，写 `positioned` 维护记录，不移动两棵目录。**确需整代替换：** 才用 `begin --staging <候选根> --source-sha <旧指纹> --candidate-sha <候选指纹>` 和 `position --transaction <事务号>`；候选须有完整迁移对账，目录需满足同卷移动要求。两个入口默认都用合作协议 2，不创建全树 ACL。
3. **接续旧协议 1：** 先读 `status` 和 `legacy-acl-status --transaction <事务号>`。只读检查已原状的条目不要求 `WRITE_DAC`（修改 Windows 权限的权利）；真实残留 frozen 权限仍按原身份恢复，未知或无权项逐项报告并等待授权，不忽略、不接管所有权。旧事务已经 `positioned` 且身份、任务、保全旧代与当前代均可核实时，显式执行 `adopt-cooperative --transaction <事务号> --source-sha <原事务旧指纹> --current-sha <本次复核当前完整指纹>`。程序记录从协议 1 到 2 的接续依据，保留两根与旧证据，阶段仍为 `positioned`，不冒充已激活。未知阶段或未解决 ACL 会拒绝。
4. 在普通账户的新程序、新配置解释器内设置独立的 `PHAROS_MAINTENANCE_HTTP_TOKEN`，运行 `serve-private --transaction <事务号> --config <新配置> --port <独立回环端口>`。同一普通 HTTP 契约用于最终路径的 Lean、真实原生独审及读回；公开业务按维护标记返回 503。会话持有合作源租约，并在前后核保全旧原件；关闭时等已获准的后台工作完成。令牌不写入日志或命令行，不需要管理员私服或 RunAs 启动壳。
5. 完成实际受影响验收后，以新的完整指纹执行 `activate --transaction <事务号> --final-sha <经审阅的最终完整指纹>`。发布者在合作租约内复核两代原件、任务、Lean 附件及适用的迁移记录，写持久提交决定后结束维护。指纹冲突、来源变化或未知占位均保留维护与新成果。正常启动用该次启动的实际句柄、创建时间、解释器与 HTTP 的 PID/数据根/程序根核对身份；未知旧 PID 不自动终止，旧记录确需的查询无权时如实报告。
6. 中断后用 `status/recover` 续接持久决定。要回退，以同一事务执行 `rollback`；未激活候选可附 `--reviewed-sha <当前完整指纹>`。程序把整个当前代（含私验新回执）保全后恢复备份，不删除新成果；配置、程序和依赖确认适配后执行 `finish-rollback` 再开服务。若已激活后出现新成果，先保持维护并重新审阅，不用旧指纹覆盖。未执行的转换或回退可用 `retain` 绑定重新审阅的当前代。禁止手删维护标记或改 journal 假装结束。

配置 `lean_project` 以选择实际 Lake 工程。普通核验使用项目声明的工具链、依赖和构建配置。历史回执所绑定的路径与指纹属于原核验环境。旧数据迁移若确需使用外部 Mathlib 和 Lake 包目录联接，通过 `PHAROS_LEAN_DEPENDENCIES` 显式指定批准的绝对依赖根，再按受检迁移工具的项目布局验证。

发布时将程序、配置及实际研究原件各按其版本核对，并保存用于回退和复核的依据。

### 管理知识库留存

用现有研究数据维护脚本的 `knowledge` 命令盘点和处置存量，由操作员在阶段收尾主动运行。命题、文字证明、独立证明路线、反例和受阻推理保留可复用的内容及依据。普通失败沿用任务诊断。编译复用来源、冻结的独立审查、论文验收和真实核验仍按原件和见证查证。重复成功按数学内容、核验范围和独立用途判断。一旦某份原件仍是编译或验收来源，先核对并验证其替代入口。

- Windows 安装用安装环境的 Python 执行 `scripts/publish-data.py --root <研究库> knowledge inventory`。统计是按文件字节相加。附加两个或多个 `--compare <回执文件名>` 可比较编译清单内容，并显示逐份重复的字节数。
- 用同一入口执行 `knowledge preview <回执文件名>`。本项目的独立发布档案用 `--reference-root <档案目录>` 一并核查，可多次指定。预演报告包含受影响引用、保留理由、排错摘要及 `plan_sha256`。有编译记录、发布见证或引用的文件不进入这条归集命令。
- 只归集已审定的预演结果。调用 `knowledge stage <回执文件名> --expect <plan_sha256> --destination <同盘待删目录>`，沿用相同的 `--reference-root`。工具核对研究资料没有漂移，短时取得现有维护锁，再移交原件并记一份简短凭据。正在处理研究请求或发布时，操作员稍后重试。用 `knowledge verify <原回执SHA256>` 读回已移交字节，由操作者删除待删件。
- 仍在使用的大回执可在空闲时用 `knowledge compact <回执文件名> --expect <原回执SHA256>` 原位压缩。核对路径、原字节和实际释放量后，仍由原来的证据读取办法打开该文件。
- 对上一代目录沿正式迁移记录核对实际路径和身份。确认结束回退后保留当时的迁移记录，移动退役目录。下次发布按实际验收重新判断上一代的去留。已保留的 Lean 原件仍用正常证据入口分页和校验。

### 替换维护器本身

从目标安装的稳定入口 `.pharos-modules/manage-modules.py` 操作。读取可信候选维护器的实际文件，先执行 `manager-plan`，核对旧、新代码指纹、登记协议和 `previous_path`。受影响进程退出后，用同一候选和 `plan_id` 执行 `manager-apply`。随后用该稳定入口重做 `verify`。若需切回，把这次返回的 `previous_path` 当作候选，再走相同的预演与切换。既有发布回执仍由原 `head` 定位。

```powershell
$pharosTool = Join-Path $pharosInstall '.pharos-modules\manage-modules.py'
$pharosCandidateTool = Join-Path $pharosSource 'scripts\manage-modules.py'
$pharosToolPlan = & $pharosPython $pharosTool manager-plan --target $pharosInstall --candidate $pharosCandidateTool | ConvertFrom-Json
if ($LASTEXITCODE -ne 0) { throw '维护器预演失败' }
$pharosToolPlan | ConvertTo-Json
# 核实该安装已离线，审阅候选和可恢复的原版本后执行。
& $pharosPython $pharosTool manager-apply --target $pharosInstall --candidate $pharosCandidateTool --expect $pharosToolPlan.plan_id
```

## 更换宿主、迁往另一台机器

1. 若只换 AI 软件，保留同一个服务地址和数据根，在新宿主中按[使用说明](skill.md#第一次连接)配置 stdio MCP 或 HTTP。先对照相同角色的工具清单，读同一已知 `fact_id`、一份版本化证据或既有任务冻结材料，用编号和正文核对。宿主没有本机执行能力时提供它真正能访问的服务连接。
2. 若连机器也换，携带候选程序、两篇手册、清单以及要交接的数据原件和历史依据。另行配置目标机 Python、数据根、运行目录、服务端口与外部工具。Windows 的 `runtime/venv` 依赖它创建时的基础 Python。目标机以自己的解释器和包路径实际验收。非 Windows 环境还需核实脚本和可执行文件查找方法，已有 Windows 回执限于原环境。[配置字段](docs/configuration.md)
3. 在得到具体研究授权后，选择一个小任务，在新宿主真实派发，记录宿主名称、工具与实际运行编号。交回完整结果和匹配的运行回执。需要独立审稿时再由独立上下文读取冻结政策并走 `review_complete`，读回实际状态。无法提供独立代理的宿主可用于查询和准备候选，审稿保留待审。新宿主使用直接模型接口、Lean 或排版时，分别实测实际供应商、内核或版面。
4. 交接注明读写的服务地址、目标数据根、运行进程版本、通过了哪些公共入口及哪些能力仍待验证。只读 HTTP、真实 stdio MCP、同一软件内的原生代理、第三方宿主、真实模型、Lean 和 PDF 是不同的实测范围。


## 阶段收尾检查

程序版本发布时，同步更新使用者实际打开的工作区导航、宿主说明入口和任务记录。程序根 `skill.md` 和 `modify.md` 分别作为唯一的使用和修改正文，核对维护源码与安装版本，并用正常入口打开新版链接。发现现行索引仍指向已被替代的路径，就在本次发布中更新，确认仍在使用的路径和依赖迁移后退役旧导航。保留仍有用途的数学成果、原件定位和正式回退依据，按当时的准确版本查阅。检查以本次实际变更为范围。

论文新版通过验收后，同步更新当前的论文阅读入口和任务记录，核对 PDF 或网页确属本次验收的交付。被替代的书面证明、出版和 Lean 核验记录按原版定位。已终止、已替代的构建和预览在核清现行引用、续接和独有材料后收尾，避免在当前交付目录积累旧入口。

更新并精简项目 `tasks.md`，保留当前目标、实际验证范围、未完成事项和必要续接入口。核实旧稿、备份和生成产物是否仍有引用、复核或回退用途，再清理确认无用的临时文件、重复副本或可重建产物。保留仍有用途的成果和版本，以及真实核验依据和查证所需的原件。
