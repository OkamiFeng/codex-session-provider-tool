# Codex Session Provider Tool

![截图](screenshot.png)

这是一个支持 macOS 和 Windows 的本地 Python GUI 工具，用来查看、备份和修改本机 Codex session 的 provider 元数据。

工具会同时读取：

- `<Codex home>/state_5.sqlite` 中的 `threads.model_provider`
- `<Codex home>/sessions/**/*.jsonl` 中的 `session_meta.payload.model_provider`

它可以展示 SQLite 与 JSONL 的 provider 不一致情况，在写入前预览每一条 `from -> to` 修改，并在更新前创建备份。

## 功能

- 表格列出本机 Codex session：标题、provider、创建/更新时间、工作目录、rollout JSONL 路径。
- 统计 SQLite 和 JSONL 中的 provider 数量。
- 检测 SQLite/JSONL provider 不一致和缺失 JSONL 的 session。
- 备份 Codex session 数据、SQLite 数据库和相关配置文件。
- 更新前展示所有 provider 修改预览。
- 只修改结构化 provider 字段，不替换对话正文中的文本。
- 支持 GUI，也支持命令行只读查看统计。

## 环境要求

- Python 3.10 或更高版本。
- `tkinter`，macOS 和 Windows 的标准 Python 安装通常已包含。
- 不需要第三方 pip 依赖，见 [requirement.txt](requirement.txt)。

## 快速开始

在 macOS 创建并启用虚拟环境：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirement.txt
```

在 Windows PowerShell 创建并启用虚拟环境：

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirement.txt
```

启动 GUI：

```bash
python codex_session_provider_tool.py
```

命令行只读查看统计：

```bash
python codex_session_provider_tool.py --list
```

指定自定义 Codex home：

```bash
python codex_session_provider_tool.py --codex-home /path/to/.codex --list
```

也可以设置 `CODEX_HOME`，避免每次传入 `--codex-home`：

```bash
export CODEX_HOME="$HOME/.codex"
python codex_session_provider_tool.py --list
```

```powershell
$env:CODEX_HOME = "$env:USERPROFILE\.codex"
python codex_session_provider_tool.py --list
```

## Codex Home

默认情况下，工具使用 `~/.codex`，这个路径在 macOS 和 Windows 上都会解析到当前用户的 home 目录。如果你的 Codex 数据目录不在这里，请使用 `--codex-home` 或 `CODEX_HOME` 指定。

## 建议流程

1. 更新 provider 前先关闭 Codex Desktop。
2. 启动工具并点击刷新。
3. 选择备份目录。
4. 先执行一次备份。
5. 输入目标 provider，例如 `openai`。
6. 检查 `from -> to` 预览表。
7. 确认预览无误后再执行更新。

## 测试

```bash
python -m unittest discover -s tests -v
```

## 安全说明

这个工具会修改本机 Codex session 元数据。它的实现目标是只更新结构化 provider 字段，但仍建议在修改前先备份，并避免在 Codex Desktop 正在写入 session 时运行更新。
