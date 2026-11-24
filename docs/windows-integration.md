# Windows 安装和运行

使用独立程序目录、项目资料目录、运行目录与输出目录。以下示例路径按机器实际情况填写。

## 准备环境

准备 Python 3.12、Git、拟使用的 Lean/Lake 工程及 PDF 构建所需的 TeX。准备与 [Windows 依赖锁](../requirements-windows.lock)一致的 Python 依赖和 Windows wheel。`pygraphviz` 需要可用的 Graphviz 与适配目标 Python 的构建环境。

从源码根运行 `python scripts/prepare-writing-reference.py` 获取共享写作指引引用的固定原件。已有这份原件时可以用 `--local <文件>` 从本机读入，脚本也会核对相同的 SHA-256。

## 安装或接入已有 Python

Windows 整装器从源码的 `runtime/wheels/` 读取所需的离线 wheel。也可以先在目标程序根建 `runtime/venv`，安装锁文件中的依赖，然后使用同一个整装入口。

```powershell
python scripts/install-windows.py `
    --target C:/MathTools/Pharos `
    --data-root D:/Math/PharosData `
    --output-root D:/Math/PharosOutput `
    --runtime-root D:/Math/PharosRuntime `
    --lean-project D:/Math/LeanProject
```

程序把该机配置写到安装目录的 `config/pharos.json`。如果已有兼容的 Python 环境，可以按[连接配置](configuration.md)配置服务，再用该环境运行 `python -m pharos.api --help` 查看启动参数。

在安装根运行 `scripts/start-service.ps1`。通过[使用说明](../skill.md#第一次连接)核对服务和实际数据根，连接当前 AI 软件。选择正式程序单元、预演修改与回退见[修改说明](../modify.md)。
