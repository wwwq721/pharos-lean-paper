# Pharos Lean & Paper Edition

Pharos 的 Lean 与论文改版。以 [FrenzyMath 的 Pharos](https://github.com/frenzymath/Pharos) 为基础，面向 Windows 和由当前 AI 对话主导的数学研究。

- **Lean 核验。** 独立调用已配置的 Lake 工程，核验指定声明，保存可追溯的源码、依赖、工具链和结果。论文发起的检查使用稿件专用回执，并以只读方式使用共享工程。
- **论文。** 使用 Blueprint 原稿记录数学陈述、证明和引用，从同一份原稿生成网页、依赖图和 PDF。论文可以按本稿的要求审查全部展示证明，并把采用的文字版本与准确证据对应起来。
- **知识库留存。** 盘点回执、检查数学证据及编译复用的引用，预演归集或压缩，并核对回执原文。 [知识库维护说明](modify.md#管理知识库留存)
- **接入。** 当前聊天可亲自研究或通过所在 AI 软件分工。研究任务和成果通过同一套 HTTP API 与 MCP 工具查阅。

## 来源与设计参考

| 来源 | 本改版怎样使用 |
| --- | --- |
| [FrenzyMath/Pharos `aa0b72e`](https://github.com/frenzymath/Pharos/commit/aa0b72e4a7211311a3156ef7d993cd3be9f57445) | 上游程序基线。沿用事实图、探索记录和独立审稿的基础机制。 |
| [Lean 4](https://github.com/leanprover/lean4)、[Lake](https://lean-lang.org/doc/reference/latest/Build-Tools-and-Distribution/Lake/) 和 [Mathlib4](https://github.com/leanprover-community/mathlib4) | 形式化语言、工程与依赖，以及可复用的数学库。 |
| [Patrick Massot 的 leanblueprint](https://github.com/PatrickMassot/leanblueprint) 与 [plasTeX](https://github.com/plastex/plastex) | 原生 Blueprint 解析、网页和依赖图构建。Windows 依赖锁中采用 leanblueprint 0.0.20 和 plasTeX 3.1。 |
| [Lean 社区《Writing the blueprint》](https://leanprover-community.github.io/archive/stream/509433-Brownian-motion/topic/Writing.20the.20blueprint.html) | 共享写作指引的参考，尤其是明确假设、列出所用结果与组织证明。发布包通过下面的准备脚本获取所用版本。 |
| [Sheldon Axler 的 *Linear Algebra Done Right*](https://linear.axler.net/) | 数学环境使用边框区分内容的排版参考。 |

上游署名与改动说明见 [NOTICE](NOTICE)，上游许可证见 [Apache License 2.0](LICENSE)。

## 开始使用

准备 Python 3.12、项目所需的 Lean/Lake 工具链和可工作的 TeX 环境。从仓库根目录执行下面的命令，获取已固定的公开写作参考并核对内容指纹。

```powershell
python scripts/prepare-writing-reference.py
```

使用已有的依赖环境或按 [Windows 安装说明](docs/windows-integration.md) 准备离线依赖，再配置自己的项目数据根。正式入口是[使用 Pharos](skill.md)和[修改 Pharos](modify.md)。论文要求集中在[共享论文接口](docs/paper.md)。
