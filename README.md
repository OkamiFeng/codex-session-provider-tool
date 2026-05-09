# Codex Session Provider Tool

[中文说明](README.zh-CN.md)

![Screenshot](screenshot.png)

A local Python GUI tool for inspecting, backing up, and updating Codex session provider metadata on macOS and Windows.

The tool reads provider information from both:

- `<Codex home>/state_5.sqlite` in `threads.model_provider`
- `<Codex home>/sessions/**/*.jsonl` in `session_meta.payload.model_provider`

It shows mismatches between SQLite and JSONL metadata, previews every `from -> to` provider change before writing, and creates backups before updates.

## Features

- List local Codex sessions with title, provider, timestamps, working directory, and rollout JSONL path.
- Show provider counts from SQLite and JSONL.
- Detect SQLite/JSONL provider mismatches and missing JSONL files.
- Back up Codex session data, SQLite databases, and related config files.
- Preview all provider changes before applying them.
- Update only structured provider fields without replacing text in conversation bodies.
- Run in GUI mode or print a read-only summary from the command line.

## Requirements

- Python 3.10 or newer.
- `tkinter`, which is included with the standard Python installers for macOS and Windows.
- No third-party pip packages are required. See [requirement.txt](requirement.txt).

## Quick Start

Create and activate a virtual environment on macOS:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirement.txt
```

Create and activate a virtual environment on Windows PowerShell:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirement.txt
```

Launch the GUI:

```bash
python codex_session_provider_tool.py
```

Print a read-only summary:

```bash
python codex_session_provider_tool.py --list
```

Use a custom Codex home directory:

```bash
python codex_session_provider_tool.py --codex-home /path/to/.codex --list
```

You can also set `CODEX_HOME` instead of passing `--codex-home` every time:

```bash
export CODEX_HOME="$HOME/.codex"
python codex_session_provider_tool.py --list
```

```powershell
$env:CODEX_HOME = "$env:USERPROFILE\.codex"
python codex_session_provider_tool.py --list
```

## Codex Home

By default, the tool uses `~/.codex`, which resolves to the current user's home directory on both macOS and Windows. If your Codex data is stored somewhere else, use `--codex-home` or `CODEX_HOME`.

## Recommended Workflow

1. Close Codex Desktop before applying provider updates.
2. Launch the tool and click refresh.
3. Choose a backup directory.
4. Run a backup first.
5. Enter the target provider, for example `openai`.
6. Review the `from -> to` preview table.
7. Apply the update only after confirming the preview.

## Tests

```bash
python -m unittest discover -s tests -v
```

## Safety Notes

This tool modifies local Codex session metadata. It is designed to update only structured provider fields, but you should still create a backup before applying changes and avoid running it while Codex Desktop is writing active sessions.
