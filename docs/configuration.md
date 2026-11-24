# 配置

本页给出配置字段的含义。首次连接见[使用 Pharos](../skill.md)，安装、替换、移机与回退见[修改 Pharos](../modify.md)。

服务以 `python -m pharos.api --root DATA_ROOT --config JSON` 启动，默认只监听 `127.0.0.1:8765`。MCP网关从 `PHAROS_API_URL` 连接同一HTTP v2服务，没有项目选择参数。

### MCP 如何取得当前工具

宿主启动 `python -m pharos.gateway`，网关先读取服务的 `/v2/capabilities`。当前网关支持 Pharos HTTP API v2。若服务不可达，检查 `PHAROS_API_URL`、服务进程和访问权限。若服务报告其他版本，使用匹配的网关或连接 v2 服务。

每次 MCP 请求工具清单，网关按 `PHAROS_ROLE` 向 `/v2/tools` 取最新定义。服务的 `name`、`description`、`parameters` 和可选 `annotations` 分别提供名称、说明、完整参数结构和读写等提示。维护者在服务端增减工具或参数，部署服务后，宿主重新获取工具清单即可看到变化。每次调用由服务检查角色权限、参数和默认值。网关运行只需 MCP 依赖、HTTP 客户端和服务地址。

| 字段 | 含义 |
| --- | --- |
| `data_root` | 唯一成果、探索、任务和材料根；与启动参数一致 |
| `default_executor` | 省略 `review_executor` 时，独立审稿从此取值，缺省为 `host_agent` |
| `review_executor` | 独立审稿使用的执行器。普通 `task_create` 省略 `executor` 时使用 `host_agent`，需要 `model_api` 时由调用方显式选择 |
| `model_api.protocol` | 实际模型接口协议 |
| `model_api.base_url` | HTTP模型服务地址 |
| `model_api.api_key_env` | 保存密钥的环境变量名，不是密钥 |
| `model_api.model` | 显式选择的模型 |
| `model_api.reasoning_effort` | 提供商实际支持的推理档位 |
| `model_api.timeout`、`max_turns` | 请求时限与有界执行轮数 |
| `runtime_root`、`output_root` | 本站点的程序运行目录与交付输出目录 |
| `lean_project` | 实际调用 Lake 的工程根。依赖与迁移资料见[修改说明](../modify.md#发布当前研究材料和正式-lake-工程) |
| `lean_environment` | 明确的 `PHAROS_LEAN_*` 执行设置 |

数据根的优先顺序为启动参数 `--root`、配置文件中的 `data_root`、环境变量 `PHAROS_DATA_ROOT`。安装版配置已填数据根，单改环境变量或客户端工作目录仍会连到原库。同时运行另一项目时，给它独立的数据根、运行目录和端口，并让该项目的客户端连接对应地址。API密钥只从指定环境变量读取，不进入配置、任务或报告，不复制宿主登录文件。`host_agent` 使用宿主原生能力；创建任务包不表示服务已派发代理。

项目的 `fact_graph/`、`formal/`、`lean/`、`blueprint/`、`global_memory/`、`tasks/` 与普通材料目录都位于同一 `data_root`。MCP 网关从 `PHAROS_API_URL` 取服务地址，直接 HTTP 客户端使用调用时指定的地址。HTTP 服务启用了 `PHAROS_HTTP_TOKEN` 时，客户端须使用相符的 Bearer 令牌。角色标签限定工具权限。[连接与读取](../skill.md#第一次连接)

沿用已锁定的Lean/Mathlib环境，不自动下载、升级或重建外部依赖，不运行 `lake update`。新增或修改自有证明时，实际构建缺少可信源/产物绑定及受影响的自有模块；未变且证据有效的产物可复用。读取和搜索不启动Lean。源码、依赖、编译配置或环境变化使受影响证据失效，须准确显示。

`PHAROS_BLUEPRINT_PYTHON` 可指定安装了 leanblueprint、plasTeX 及依赖的解释器，缺省使用服务的 Python。生成依赖图还要可用的 Graphviz 与相应 Python 绑定。`PHAROS_TEX_ENGINE` 可指定实际使用的 TeX 排版程序，正式 PDF 核验使用 `pypdf`。普通 Markdown 预览可通过 `PHAROS_MATHJAX_JS`、`PHAROS_CHROME_BIN` 指定 MathJax 和浏览器。查询 `/v2/capabilities` 的 `components` 取得当前配置，再经实际入口验所需外部依赖。[论文构建与验收接口](paper.md)

配置示例不证明某个提供商、模型或宿主已验通；实际来源和范围以对应验收记录为准。
