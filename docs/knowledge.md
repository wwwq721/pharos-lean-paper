# 知识结构与按需查询

本页是知识规则、字段与按需查询的专门参考。业务使用从[使用 Pharos](../skill.md)进入，发布程序中的规则或替换读取器从[修改 Pharos](../modify.md)进入。

Pharos 把知识库的结构随程序发布。项目的数据根保存命题、证明、任务和原始证据。结构由版本化的定义描述，包括每类对象如何定位、关系的方向、标签的判定条件、哪些材料能作依据。换数据根可使用同一份规则。换分类规则也可以复用原有的数学内容。

## 查询命题的勘误

中文事实有勘误时，默认的 `fact_get` 和搜索卡片同时返回原命题与 `erratum`。指定 `fields` 时，只有显式选择 `erratum` 才读取勘误。可单独查询 `fact_get(fact_id=编号, fields=["erratum"])`。勘误中的 `replacement.fact_id` 指向可另行打开的正式修订稿；原版和修订版各凭自己的审查记录引用。

项目在 `notes/errata/<原事实编号>/<原文数学版本>.json` 保存阅读说明。数学版本取该原件的 `fact_content_sha256`。用普通材料工具读写 `{"text": "具体勘误"}`，已有正式修订稿时可附 `"replacement": {"fact_id": "...", "revision": "..."}`。新命题仍经 `fact_submit` 单独审稿。勘误文件只提供编辑说明和定位，不能改变命题或任何证明标签。

查询 `declared_predecessor` 时，`source` 是引用方，`target` 是前驱。`predecessor_record` 的原始值是引用方登记的前驱编号。关系列表同时固定此次定位到的前驱版本；要确认当时的审稿人读的是哪一版，应另查审稿任务冻结的材料及其指纹。

## 从命题读到一份审查

下面的 `c` 是连接 Pharos 的 Python 客户端。本例使用改造后的知识规则第 3 版。MCP 转发相同工具名和参数。

```python
options = c.call("knowledge_catalog", {})
v = options["schema_version"]
if v != "3":
    raise ValueError("这次连接尚未提供知识规则第 3 版")

# 精确了解“已证明”的含义、可用值、判定规则和证据种类。
c.call("knowledge_catalog", {"section": "labels", "key": "proved", "schema_version": v})

# filters 决定谁入选，fields 决定返回哪些字段。需要返回标签值时另传 labels。
hits = c.call("fact_search", {
    "query": "Hausdorff 维数 两段填隙", "kind": "fact", "limit": 1,
    "filters": {"proved": True}, "fields": ["fact_id", "statement"], "schema_version": v,
})
if not hits["results"]:
    raise ValueError("本库没有匹配的已证事实，请换用本库的检索词")
fact = hits["results"][0]
edges = c.call("relation_list", {
    "fact_id": fact["fact_id"], "relation_type": "lean_correspondence",
    "filters": {"exact": True}, "schema_version": v,
})
if not edges["results"]:
    raise ValueError("这条事实没有可读取的完整对应")
record = edges["results"][0]
print(record["group_id"], record["record_revision"], record["targets"], record["source_scopes"])
relation_id = record["relation_id"]
page = c.call("relation_get", {
    "relation_id": relation_id, "evidence": "correspondence_review",
    "detail": "summary", "limit": 400,
})["evidence"]
if page["next_offset"] is not None:
    more = c.call("relation_get", {
        "relation_id": relation_id, "evidence": "correspondence_review",
        "detail": "summary", "offset": page["next_offset"], "limit": 400,
    })
```

需要关系标签时用 `relation_get(relation_id=..., labels=["exact", "coverage"])`。读取原始审查时将 `detail` 设为 `raw`，从偏移 0 开始，按返回的 `next_offset` 续读。`relation_id` 固定这条记录，`group_id` 固定事实数学版本及完整声明组，`record_revision` 固定该份不可变记录。`source` 是准确事实，`targets` 包含全部声明端点，一个成员也用同一列表。`source_scopes` 给出审查覆盖的文档、节点、`stage` 和证明阶段的 `proof_id`。一般知识查询在 `source_scope_versions[].frozen_scope` 显示冻结原件的核对结果，此时活动文稿的 `status` 为 `not_checked`。显式查询 Blueprint 节点时可对比该版文稿；新稿仍须用相应版本的证据。

### 命题和具体文字证明的核验范围

`lean` 与 `lean_proved` 按命题检索。前者表示数学对象、假设和完整结论与形式声明对应，后者还要求有效的 Lean 证明。只有实际证据能覆盖当前这份文字证明的前提、关键构造、估计和推理，且能定位 Lean 检查过的相应步骤，才给这份文字证明加 Lean 核验标注。一个文字步骤可以由多条 Lean 推导共同支撑。整篇论文的证明路线审计遵循[论文验收接口](paper.md#当前稿件的形式化声明与实际证明路线)。

停用 Lean 执行器后仍可查询已登记的声明与回执。此时证据读取模块继续核对原回执及其绑定的源、依赖和环境。已归论文任务的内容按具体文档或节点检索。活动稿件的编辑和删除由论文侧处理，已入库事实和已冻结审查继续从原件读取。

| 想查什么 | 从哪里开始 |
| --- | --- |
| 当前选项 | `knowledge_catalog()` 列出活动对象、标签、关系、证据、筛选名及公开版本。用 `section`、`key`、`schema_version` 读取具体释义。候选程序的对外查询使用第 3 版 |
| 哪些字段可以选 | `knowledge_catalog(section="objects", key="fact")` 或 `key="lean"` 的 `read_fields`、`search_fields`。中文事实默认只给类型、编号、命题。查任务引用与前驱的反向统计须显式选 `fields=["usage"]` |
| 一份文字证明、源码或回执 | `fact_evidence(fact_id=..., evidence=..., detail="summary")`。同一证据续页回传返回的 `revision`、`schema_version`，保持种类和 detail 相同 |
| 同组或不同组的中文对应 | `relation_list(relation_type="lean_correspondence", fact_id=...)`。也可给 `group_id`、准确成员的 `module`、`name`、`revision` 或 `node_id`。多项取交集，分页按记录，每行保留所有 `targets`。指定成员 `revision` 时必须同时给 `module` 和 `name`。按返回的 `relation_id` 读具体审查，核对 `source_scopes`、`coverage`、`correspondence_status` 和 `freshness` |
| 已登记的证明依赖、任务输入 | 从 `knowledge_catalog(section="relations")` 选择类型。关系返回有方向的 `source`、`target` 及绑定；用同一个 `relation_id` 读取前驱登记或当时冻结的材料 |
| 文稿节点及其关系 | `fact_get(kind="blueprint_node", node_id=...)`。新关系 `blueprint_fact` 从节点指向准确事实，`blueprint_lean` 从陈述或某一证明指向实际声明，`blueprint_uses` 从引用节点指向被引节点。`source_scope` 标阶段及证明编号，无法定位的项列入 `unresolved`。跨稿目标要有准确版本 |
| 独立 Lean 声明 | 用 `fact_search(kind="lean", ...)` 找候选。用 `fact_get` 的 `module/name/revision` 指定声明版本，或用 `graph_id/name` 指定一次检查中的节点。用 `fact_evidence(graph_id=..., name=..., evidence="lean_receipt")` 读该节点摘要或那次原始回执的指定字符页 |

读取整组保存的 Lean 回执时，`fact_evidence` 或 `relation_get` 的 `lean_receipt` 摘要给出各份原件和当时的检查结果。要读原文，传 `detail="raw"` 和其中一份 `files[].sha256` 作为 `artifact_sha256`。续页保持这份 SHA 和所选组记录版本，结果为单份原件的 `receipt_text`。要连续读很多页，可以用返回的 `locator.path` 与 `locator.sha256` 调 `file_read`。用 `file_read(verify_only=true, expected_sha256=...)` 一次核对整份原件字节。摘要记录当时的结果。查询当前有效性时，用 `fact_get` 读取相应声明，或单独查看该组关系的有效性标签。

未要求的标签和证据从返回值中省略。主动查询证据时，`available` 表示读到了选定记录，`absent` 表示原本没有该项，`unavailable` 会说明文件缺失、绑定不符等原因。一个历史文件可读与其现在仍支持原命题是两种判断。分页的 `length`、`offset`、`next_offset` 在证据页中均以 Unicode 字符计数，`truncated` 表明还有下文；每页证据最多 16,000 字符，关系列表的 offset 按条数计，每页最多 100 条。

## 命题、任务材料和审稿依据的维护位置

### 从送审稿到事实原件

新收录的中文事实仍是一份 Markdown 文件。文件头的 `pharos_fact_format: 2` 指明原件的读法。程序用独立的边界标记分开陈述、证明和直观说明，用结构化字段保存术语与前驱。正文可以包含 `## Proof`、代码块或边界标记本身，术语可以取名为 `predecessors`，读取时恢复送审的字符串。文件格式号与知识分类的 `schema_version` 分别记录。

`fact_submit` 发布前对待写文本运行正式读取器，逐项比对陈述、证明、术语和有序前驱。复用已有编号也要比对这四项。旧编号算法会忽略某些空白差异；若只在这种宽松比较下相同，发布返回 `accepted=false`，并在 `write_error` 指出已有编号及差异字段。检索、文字证明证据和任务材料使用同一原件。

旧原件保留原字节与编号，继续按原格式读取。旧文件的重复分段标题或重复顶层字段使内容无法唯一确定时，单读会要求核对冻结送审稿。[字段读写](../pharos/core/fact_files.py) · 维护源码回归用例为 `pharos/tests/test_reviewed_fact_roundtrip.py`。

| 改动 | 负责的程序 |
| --- | --- |
| 从命题编号、数学内容版本或关联记录的字节指纹定位原件 | [FactFiles](../pharos/core/fact_files.py) 供事实读写、证据查询、关系和任务材料共用。迁移时按字节指纹保存的旧材料只在指定历史版本时查找 |
| 冻结、续接和复核任务材料 | [TaskMaterials](../pharos/materials.py) 处理普通附件及旧任务的材料迁移清单。批准时重读送审原件，写入时在事实库的锁内比对前驱或中文与 Lean 的关联 |
| 判断任务是否明确列入某命题 | [冻结输入读取器](../pharos/knowledge/task_inputs.py) 同时供 `usage`、`task_input` 列举和准确关系读取使用。相同记录产生相同的版本核对结果 |
| 核对整组对应和某次审查的绑定 | [组记录读取器](../pharos/knowledge/groups.py) 按原件验证成员、阶段、审查及有效性。`formal/blueprint/groups/<group_id>/<record_revision>.json` 是准确记录，节点、索引和查询结果按源生成。“已证明”还要求完整对应及有效的证明回执 |
| 增减可选实现或必读审稿指引 | [组件清单](../pharos/components.py) 决定服务能力和工具发现。[审稿规则](../pharos/verify/policy.py) 用同一有序清单生成冻结材料与审稿说明。改变必读文件结构时保留旧包版本的解释 |

该表列出源码的职责。连接某个安装时，按[修改说明](../modify.md)核对运行进程和模块版本；项目的任务记录说明实际验收范围。

## 修改规则

`versions.json` 给出候选默认版本 3 和各版定义的规范内容指纹。第 3 版以第 2 版为基础，增加 Blueprint 节点、三种节点关系和整组对应。旧的第 1、2 版定义仍是发行文件。旧批准材料从已迁入且可核对的历史原件取回。活动查询不再接受 `schema_version="1"` 或 `"2"`。[第 3 版定义](../pharos/knowledge/definitions/3.json)

真正需要下一版规则时，在隔离的维护源码添加一个尚未发行的版本文件。例如当前为 3，可创建 `pharos/knowledge/definitions/4.json`，写 `"version": "4", "extends": "3"` 和要变动的条目。省略的条目沿用上版，写 `null` 可停用。替换一项时写出该项完整定义。以下命令检查并切换当前维护副本的定义入口。

```text
python -m pharos.knowledge publish 4
```

命令验证新规则、读取器、适用对象和引用。将新增版本文件和更新后的 `versions.json` 纳入 `knowledge_rules`，联动需要改变的读取器，再按[模块预演和发布步骤](../modify.md#盘点预演切换与回退)检查。已发布的 JSON 保留原件，旧结论按当时规则与绑定的审查、回执解释。

| 要改的内容 | 写法与接入点 |
| --- | --- |
| 从已有记录组合新标签 | 在 `labels` 写 `name/meaning/targets/values/rule/evidence`。规则可读 `source` 或引用同版 `label`，以 `equals` 精确比较，也可用 `all/any/not` 组合布尔条件。筛选与显示都执行这一条规则 |
| 从现有记录定义新关系 | 在 `relations` 选择提供端点与定位的 `provider`，列出起点、终点。可用 `"where": {"exact": true}` 将一种对应关系限于完整对应。直接读取也须满足此条件 |
| 从一份审查拆出新的证据种类 | 在 `evidence` 复用 `correspondence_review` 读取器，指定适用对象和 `"pointer": "/response/verification_report/gaps"`。指针用斜线逐层选择 JSON 字段，该片段仍绑定整份原审查的指纹。按需将新种类加入相应标签的 `evidence` 列表 |
| 新材料需要新算法 | 在 [catalog.py](../pharos/knowledge/catalog.py) 的 `SIGNALS` 声明新观测的适用对象，再在 [facts.py](../pharos/knowledge/facts.py) 实现读取，或在 [relations.py](../pharos/knowledge/relations.py)、[evidence.py](../pharos/knowledge/evidence.py) 中为新记录格式接入一个读取器。关系提供按事实列举和按编号精确读取两种操作，证据读取器声明支持对象、绑定检验和分页。再在该版定义中引用读取器 |
| 停用或调整 | 在同一新版处理引用该项的规则、证据、关系条件和 `aliases`。移除活动示例中的旧用法，保留尚被采用的历史批准对象、冻结依据和准确定位 |

维护时在隔离环境检查 `pharos/tests/test_knowledge_releases.py` 和 `pharos/tests/test_blueprint_knowledge.py` 涵盖的规则增删、节点和整组读取，再通过 HTTP 验证相同材料的正常查询与拒绝情形。MCP 转发与这套业务共用同一服务，本轮只取一次真实转发的对照结果。审稿协议、数学原文和原回执各有独立版本，展示分类的改变无需启动审稿或 Lean。
