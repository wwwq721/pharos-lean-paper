# Pharos 调用约定

本文件给任务提供调用约定。日常操作按[使用 Pharos](../../skill.md)，修改程序、角色技能或接入其他宿主按[修改 Pharos](../../modify.md)。

Pharos 为当前 AI 提供数学检索、探索记录、候选证明审稿、Lean 检查与可追踪任务。当前主对话可以亲自推理和提交，也可以按需使用宿主原生代理；没有聊天登记或固定研究人员层级。

- 先读任务goal、明确材料与当前状态。所有工具共用唯一data_root，无需创建或选择项目；路径从真实任务材料取得。没有具体研究授权时只做只读检查。
- 服务为 `python -m pharos.api --root DATA_ROOT --config JSON`，默认本机端口 8765；MCP 为 `python -m pharos.gateway`，通过 `PHAROS_API_URL` 连接同一服务。
- 执行器只有 `host_agent` 和 `model_api`。原生任务先由 `task_create` 返回任务包，当前主对话实际派发代理，再以 `task_start` 绑定真实 harness / run_id，最后用 `task_result` 交回结果与实际宿主工具回执。仅创建任务、自报角色或自填运行编号不证明已执行。
- `model_api` 直接使用配置的 HTTP 模型接口。API 密钥只从配置指定的环境变量读取，不复制宿主认证或旧登录文件。沿用低消耗设置，不自动扩容或提高模型档位。
- 猜想、尝试、失败路线、反例和未解决问题保存在共享记忆中，说明证据和范围。证明失败不等于原命题为假。
- 完整候选证明可直接 `fact_submit`，不需要 worker 代交。原生通道返回 `review_pending` 与任务 ID 时尚未入库；独立上下文按 verifier 合同给出完整严格 JSON，`review_complete(task_id,report,provenance)` 核对真实来源与报告后才可能写入。始终检查实际 accepted、fact_id 和报告。
- 不手改事实库绕过审稿。事实撤销属于具体授权的管理操作，先预览依赖再确认。
- 模型审稿、Lean 陈述对应与 Lean 证明分别记录。`lean_statement` 可登记未证明命题；`lean_check` 要求实际证明与依赖证据。对应说明只是待审提案；`lean_review` 可续接独立审查。`lean` 表示完整陈述相同，`lean_proved` 还要求有效内核证明。旧证据保留并如实显示待重查。
- 任务状态与事件位于唯一数据根的 `tasks/<id>/`，用 `task_get/list/message/cancel` 续接。共享存储加锁，普通文件编辑仍须协调。
- `unknown` / `cancel_requested` 不自动重试。确认原执行已停后，以匹配 run_id 的 evidence（source 为 provider_status、host_tool 或 operator_confirmation，附真实 reason/reference）调用 `task_resolve`，只标为 cancelled，不提升证明或审稿等级；随后才能显式 `task_continue`。
- 上游数学方法技能按问题选用，不强制常驻主研究员、纯协调角色、持续补满代理、定时循环或自动创建 Goal。
- 按用户要求建立论文 `kind=paper` 或普通报告 `kind=report` 任务。`paper_build` 接收论文任务 ID 及 Blueprint 清单或 TeX 入口。普通 Markdown 报告和 PDF 预览按[共同写作与交付接口](../../docs/paper.md#同源构建)办理。

`fact_search`用kind=all/fact/lean区分材料；只有中文事实使用fact_id，形式声明用module/name/revision或graph_id/name。定义以当前陈述、明确前驱和绑定源码为准，不读取全局glossary推断同名符号。普通文件路径相对data_root，普通资料保留既有路径，.lean源码集中于lean；事实/证据/探索/任务存储禁止通用写入；旧冻结policy与真实回执不追改。

详细本机路径与既有证据见 `docs/windows-integration.md`。接口设计不代表真实 HTTP 模型或所有宿主已经验通。

知识检索先用 `knowledge_catalog` 查当前定义与适用对象。用 `filters` 控制命中、`fields/labels` 控制展示，挑中记录后按关系编号或证据版本展开。中文事实附 `erratum` 时，读其中的勘误；如有修订稿，按其编号另查命题和审稿。显式选择字段时可加入 `erratum`。操作例子见 `docs/knowledge.md`。
