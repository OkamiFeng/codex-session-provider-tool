from __future__ import annotations

import argparse
import json
import locale
import os
import shutil
import sqlite3
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable


@dataclass(frozen=True)
class SessionRecord:
    id: str
    title: str
    sqlite_provider: str
    jsonl_provider: str | None
    created_at: int
    updated_at: int
    source: str
    cwd: str
    rollout_path: Path
    model: str | None = None
    archived: bool = False

    @property
    def has_jsonl(self) -> bool:
        return self.rollout_path.exists()

    @property
    def has_provider_mismatch(self) -> bool:
        return self.jsonl_provider is not None and self.sqlite_provider != self.jsonl_provider


@dataclass(frozen=True)
class ProviderChange:
    session_id: str
    title: str
    sqlite_from: str
    jsonl_from: str | None
    to_provider: str
    rollout_path: Path
    change_sqlite: bool
    change_jsonl: bool

    @property
    def display_from_to(self) -> str:
        sources = []
        if self.change_sqlite:
            sources.append(self.sqlite_from)
        if self.change_jsonl and self.jsonl_from is not None:
            sources.append(self.jsonl_from)
        unique_sources = sorted(set(sources))
        if len(unique_sources) == 1:
            return f"{unique_sources[0]} -> {self.to_provider}"
        pieces = []
        if self.change_sqlite:
            pieces.append(f"SQLite: {self.sqlite_from}")
        if self.change_jsonl and self.jsonl_from is not None:
            pieces.append(f"JSONL: {self.jsonl_from}")
        return f"{'; '.join(pieces)} -> {self.to_provider}"


@dataclass(frozen=True)
class BackupResult:
    backup_path: Path
    copied_paths: tuple[Path, ...]


@dataclass(frozen=True)
class UpdateResult:
    updated_sqlite_rows: int
    updated_jsonl_files: int
    changes: tuple[ProviderChange, ...]
    backup: BackupResult | None = None


def default_codex_home() -> Path:
    configured_home = os.environ.get("CODEX_HOME")
    if configured_home:
        return Path(configured_home).expanduser()
    return Path.home() / ".codex"


def normalize_provider(provider: str) -> str:
    normalized = provider.strip()
    if not normalized:
        raise ValueError("provider 不能为空")
    return normalized


def load_sqlite_sessions(codex_home: Path) -> list[dict[str, object]]:
    db_path = codex_home / "state_5.sqlite"
    if not db_path.exists():
        raise FileNotFoundError(f"找不到 SQLite 数据库：{db_path}")

    query = """
        SELECT
            id,
            rollout_path,
            created_at,
            updated_at,
            source,
            model_provider,
            cwd,
            title,
            archived,
            model
        FROM threads
        ORDER BY updated_at DESC, id DESC
    """
    uri = f"file:{db_path}?mode=ro"
    with sqlite3.connect(uri, uri=True) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(query).fetchall()
    return [dict(row) for row in rows]


def read_jsonl_provider(rollout_path: Path) -> str | None:
    if not rollout_path.exists():
        return None
    with rollout_path.open("r", encoding="utf-8") as handle:
        for line in handle:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get("type") != "session_meta":
                continue
            payload = event.get("payload")
            if isinstance(payload, dict):
                provider = payload.get("model_provider")
                if isinstance(provider, str):
                    return provider
    return None


def collect_sessions(codex_home: Path) -> list[SessionRecord]:
    codex_home = Path(codex_home).expanduser()
    sessions = []
    for row in load_sqlite_sessions(codex_home):
        rollout_path = Path(str(row["rollout_path"])).expanduser()
        if not rollout_path.is_absolute():
            rollout_path = codex_home / rollout_path
        sessions.append(
            SessionRecord(
                id=str(row["id"]),
                title=str(row["title"] or ""),
                sqlite_provider=str(row["model_provider"]),
                jsonl_provider=read_jsonl_provider(rollout_path),
                created_at=int(row["created_at"] or 0),
                updated_at=int(row["updated_at"] or 0),
                source=str(row["source"] or ""),
                cwd=str(row["cwd"] or ""),
                rollout_path=rollout_path,
                model=str(row["model"]) if row["model"] is not None else None,
                archived=bool(row["archived"]),
            )
        )
    return sessions


def compute_stats(sessions: Iterable[SessionRecord]) -> dict[str, object]:
    session_list = list(sessions)
    sqlite_counts = Counter(session.sqlite_provider for session in session_list)
    jsonl_counts = Counter(
        session.jsonl_provider
        for session in session_list
        if session.jsonl_provider is not None
    )
    return {
        "total": len(session_list),
        "sqlite_provider_counts": dict(sorted(sqlite_counts.items())),
        "jsonl_provider_counts": dict(sorted(jsonl_counts.items())),
        "provider_mismatches": sum(1 for session in session_list if session.has_provider_mismatch),
        "missing_jsonl": sum(1 for session in session_list if not session.has_jsonl),
    }


def build_update_plan(
    sessions: Iterable[SessionRecord],
    target_provider: str,
    source_provider: str | None = None,
) -> list[ProviderChange]:
    target = normalize_provider(target_provider)
    source = normalize_provider(source_provider) if source_provider else None
    changes = []
    for session in sessions:
        if source is not None and session.sqlite_provider != source:
            continue
        change_sqlite = session.sqlite_provider != target
        change_jsonl = session.jsonl_provider is not None and session.jsonl_provider != target
        if not change_sqlite and not change_jsonl:
            continue
        changes.append(
            ProviderChange(
                session_id=session.id,
                title=session.title,
                sqlite_from=session.sqlite_provider,
                jsonl_from=session.jsonl_provider,
                to_provider=target,
                rollout_path=session.rollout_path,
                change_sqlite=change_sqlite,
                change_jsonl=change_jsonl,
            )
        )
    return changes


def backup_codex_data(codex_home: Path, backup_root: Path, timestamp: str | None = None) -> BackupResult:
    codex_home = Path(codex_home).expanduser()
    backup_root = Path(backup_root).expanduser()
    stamp = timestamp or time.strftime("%Y%m%d-%H%M%S")
    backup_path = backup_root / f"codex-backup-{stamp}"
    backup_path.mkdir(parents=True, exist_ok=False)

    relative_targets = [
        Path("state_5.sqlite"),
        Path("logs_2.sqlite"),
        Path("session_index.jsonl"),
        Path("config.toml"),
        Path(".codex-global-state.json"),
        Path("sessions"),
        Path("sqlite"),
    ]
    copied = []
    for relative in relative_targets:
        source = codex_home / relative
        if not source.exists():
            continue
        destination = backup_path / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, destination)
        elif source.suffix in {".sqlite", ".db", ".sqlite3"}:
            _backup_sqlite_file(source, destination)
        else:
            shutil.copy2(source, destination)
        copied.append(destination)
    return BackupResult(backup_path=backup_path, copied_paths=tuple(copied))


def update_provider(
    codex_home: Path,
    target_provider: str,
    source_provider: str | None = None,
    backup_root: Path | None = None,
) -> UpdateResult:
    codex_home = Path(codex_home).expanduser()
    sessions = collect_sessions(codex_home)
    changes = tuple(build_update_plan(sessions, target_provider, source_provider))
    if not changes:
        return UpdateResult(updated_sqlite_rows=0, updated_jsonl_files=0, changes=changes)

    backup = backup_codex_data(codex_home, backup_root) if backup_root is not None else None
    target = normalize_provider(target_provider)
    source = normalize_provider(source_provider) if source_provider else None

    updated_sqlite_rows = _update_sqlite_provider(codex_home / "state_5.sqlite", target, source)
    updated_jsonl_files = 0
    for change in changes:
        if change.change_jsonl and _update_jsonl_provider(change.rollout_path, target):
            updated_jsonl_files += 1
    return UpdateResult(
        updated_sqlite_rows=updated_sqlite_rows,
        updated_jsonl_files=updated_jsonl_files,
        changes=changes,
        backup=backup,
    )


def _backup_sqlite_file(source: Path, destination: Path) -> None:
    try:
        with sqlite3.connect(source) as src_conn:
            with sqlite3.connect(destination) as dst_conn:
                src_conn.backup(dst_conn)
    except sqlite3.DatabaseError:
        shutil.copy2(source, destination)


def _update_sqlite_provider(db_path: Path, target_provider: str, source_provider: str | None) -> int:
    with sqlite3.connect(db_path) as conn:
        if source_provider is None:
            cursor = conn.execute(
                "UPDATE threads SET model_provider = ? WHERE model_provider != ?",
                (target_provider, target_provider),
            )
        else:
            cursor = conn.execute(
                """
                UPDATE threads
                SET model_provider = ?
                WHERE model_provider = ? AND model_provider != ?
                """,
                (target_provider, source_provider, target_provider),
            )
        conn.commit()
        return int(cursor.rowcount)


def _update_jsonl_provider(rollout_path: Path, target_provider: str) -> bool:
    if not rollout_path.exists():
        return False
    changed = False
    output_lines = []
    with rollout_path.open("r", encoding="utf-8") as handle:
        for line in handle:
            newline = ""
            content = line
            if line.endswith("\r\n"):
                content = line[:-2]
                newline = "\r\n"
            elif line.endswith("\n"):
                content = line[:-1]
                newline = "\n"
            try:
                event = json.loads(content)
            except json.JSONDecodeError:
                output_lines.append(line)
                continue
            payload = event.get("payload")
            if (
                event.get("type") == "session_meta"
                and isinstance(payload, dict)
                and payload.get("model_provider") != target_provider
            ):
                payload["model_provider"] = target_provider
                output_lines.append(
                    json.dumps(event, ensure_ascii=False, separators=(",", ":")) + newline
                )
                changed = True
            else:
                output_lines.append(line)
    if changed:
        rollout_path.write_text("".join(output_lines), encoding="utf-8")
    return changed


def format_unix_time(value: int) -> str:
    if not value:
        return ""
    return datetime.fromtimestamp(value).strftime("%Y-%m-%d %H:%M:%S")


GUI_TEXT = {
    "zh": {
        "initial_status": "建议在修改前关闭 Codex Desktop，然后先备份。",
        "choose": "选择",
        "refresh": "刷新",
        "provider_edit": "Provider 修改",
        "provider_filter": "筛选 provider",
        "target_provider": "目标 provider",
        "update_all": "更新全部 session",
        "update_filtered": "只更新当前筛选 provider",
        "backup_dir": "备份目录",
        "backup_only": "仅备份",
        "update_provider": "更新 provider",
        "preview_title": "修改预览：from -> to",
        "all": "(全部)",
        "none": "无",
        "unchanged": "(不变)",
        "not_backed_up": "(未备份)",
        "read_failed_title": "读取失败",
        "read_failed_status": "读取失败：{error}",
        "read_done_status": "已读取 {count} 个 session。",
        "total_sessions": "总 session",
        "mismatches": "不一致",
        "missing_jsonl": "缺失 JSONL",
        "preview_status": "预览将修改 {count} 个 session。",
        "backup_failed_title": "备份失败",
        "backup_failed_status": "备份失败：{error}",
        "backup_done_title": "备份完成",
        "backup_dir_message": "备份目录：\n{path}",
        "backup_done_status": "备份完成：{path}",
        "no_changes_title": "无需修改",
        "no_changes_message": "当前没有需要修改的 provider。",
        "more_changes": "\n... 还有 {count} 个",
        "confirm_update_title": "确认更新 provider",
        "confirm_update_message": (
            "将修改 {count} 个 session。\n"
            "目标 provider：{target}\n"
            "备份目录：{backup_dir}\n\n"
            "{summary}\n\n"
            "建议确认 Codex Desktop 已关闭或没有正在写入会话。继续吗？"
        ),
        "update_failed_title": "更新失败",
        "update_failed_status": "更新失败：{error}",
        "update_done_title": "更新完成",
        "update_done_message": (
            "SQLite 更新行数：{sqlite_rows}\n"
            "JSONL 更新文件数：{jsonl_files}\n"
            "备份目录：{backup_path}"
        ),
    },
    "en": {
        "initial_status": "Close Codex Desktop before updating, and create a backup first.",
        "choose": "Choose",
        "refresh": "Refresh",
        "provider_edit": "Provider Edit",
        "provider_filter": "Provider filter",
        "target_provider": "Target provider",
        "update_all": "Update all sessions",
        "update_filtered": "Update filtered provider only",
        "backup_dir": "Backup directory",
        "backup_only": "Backup only",
        "update_provider": "Update provider",
        "preview_title": "Change preview: from -> to",
        "all": "(All)",
        "none": "None",
        "unchanged": "(unchanged)",
        "not_backed_up": "(not backed up)",
        "read_failed_title": "Read failed",
        "read_failed_status": "Read failed: {error}",
        "read_done_status": "Loaded {count} sessions.",
        "total_sessions": "Total sessions",
        "mismatches": "Mismatches",
        "missing_jsonl": "Missing JSONL",
        "preview_status": "Preview will update {count} sessions.",
        "backup_failed_title": "Backup failed",
        "backup_failed_status": "Backup failed: {error}",
        "backup_done_title": "Backup complete",
        "backup_dir_message": "Backup directory:\n{path}",
        "backup_done_status": "Backup complete: {path}",
        "no_changes_title": "No changes",
        "no_changes_message": "There are no providers to update.",
        "more_changes": "\n... and {count} more",
        "confirm_update_title": "Confirm provider update",
        "confirm_update_message": (
            "This will update {count} sessions.\n"
            "Target provider: {target}\n"
            "Backup directory: {backup_dir}\n\n"
            "{summary}\n\n"
            "Make sure Codex Desktop is closed or not writing active sessions. Continue?"
        ),
        "update_failed_title": "Update failed",
        "update_failed_status": "Update failed: {error}",
        "update_done_title": "Update complete",
        "update_done_message": (
            "SQLite rows updated: {sqlite_rows}\n"
            "JSONL files updated: {jsonl_files}\n"
            "Backup directory: {backup_path}"
        ),
    },
}


def choose_gui_language(locale_name: str | None) -> str:
    if locale_name and locale_name.lower().replace("-", "_").startswith("zh"):
        return "zh"
    return "en"


def current_gui_language() -> str:
    locale_name = locale.getlocale()[0] or locale.getlocale(locale.LC_CTYPE)[0]
    return choose_gui_language(locale_name)


def gui_text(key: str, language: str | None = None, **kwargs: object) -> str:
    selected_language = language if language in GUI_TEXT else "en"
    template = GUI_TEXT[selected_language][key]
    return template.format(**kwargs) if kwargs else template


def run_gui() -> None:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    class CodexProviderApp(tk.Tk):
        def __init__(self) -> None:
            super().__init__()
            self.title("Codex Session Provider Tool")
            self.geometry("1280x760")
            self.sessions: list[SessionRecord] = []
            self.preview_changes: list[ProviderChange] = []
            self.language = current_gui_language()
            self.all_provider_label = gui_text("all", self.language)

            self.codex_home_var = tk.StringVar(value=str(default_codex_home()))
            self.backup_dir_var = tk.StringVar(value=str(Path.cwd() / "codex-backups"))
            self.target_provider_var = tk.StringVar(value="openai")
            self.provider_filter_var = tk.StringVar(value=self.all_provider_label)
            self.scope_var = tk.StringVar(value="all")
            self.status_var = tk.StringVar(value=gui_text("initial_status", self.language))

            self._build_widgets(ttk)
            self.refresh_sessions()

        def _build_widgets(self, ttk_module) -> None:
            root = ttk_module.Frame(self, padding=10)
            root.pack(fill="both", expand=True)

            path_frame = ttk_module.Frame(root)
            path_frame.pack(fill="x")
            ttk_module.Label(path_frame, text="Codex home").pack(side="left")
            ttk_module.Entry(path_frame, textvariable=self.codex_home_var, width=70).pack(
                side="left", padx=6, fill="x", expand=True
            )
            ttk_module.Button(path_frame, text=gui_text("choose", self.language), command=self.choose_codex_home).pack(side="left")
            ttk_module.Button(path_frame, text=gui_text("refresh", self.language), command=self.refresh_sessions).pack(side="left", padx=4)

            stats_frame = ttk_module.Frame(root)
            stats_frame.pack(fill="x", pady=(8, 6))
            self.stats_label = ttk_module.Label(stats_frame, text="", justify="left")
            self.stats_label.pack(side="left", fill="x", expand=True)

            table_frame = ttk_module.Frame(root)
            table_frame.pack(fill="both", expand=True)
            columns = (
                "id",
                "title",
                "sqlite_provider",
                "jsonl_provider",
                "updated_at",
                "created_at",
                "cwd",
                "rollout_path",
            )
            self.session_tree = ttk_module.Treeview(table_frame, columns=columns, show="headings", height=13)
            headings = {
                "id": "Session ID",
                "title": "Title",
                "sqlite_provider": "SQLite provider",
                "jsonl_provider": "JSONL provider",
                "updated_at": "Updated",
                "created_at": "Created",
                "cwd": "CWD",
                "rollout_path": "Rollout JSONL",
            }
            widths = {
                "id": 245,
                "title": 210,
                "sqlite_provider": 120,
                "jsonl_provider": 120,
                "updated_at": 150,
                "created_at": 150,
                "cwd": 260,
                "rollout_path": 360,
            }
            for column in columns:
                self.session_tree.heading(column, text=headings[column])
                self.session_tree.column(column, width=widths[column], anchor="w")
            session_scroll = ttk_module.Scrollbar(table_frame, orient="vertical", command=self.session_tree.yview)
            self.session_tree.configure(yscrollcommand=session_scroll.set)
            self.session_tree.pack(side="left", fill="both", expand=True)
            session_scroll.pack(side="right", fill="y")

            controls = ttk_module.LabelFrame(root, text=gui_text("provider_edit", self.language))
            controls.pack(fill="x", pady=8)

            ttk_module.Label(controls, text=gui_text("provider_filter", self.language)).grid(row=0, column=0, sticky="w", padx=6, pady=6)
            self.provider_filter = ttk_module.Combobox(
                controls,
                textvariable=self.provider_filter_var,
                values=[self.all_provider_label],
                width=18,
                state="readonly",
            )
            self.provider_filter.grid(row=0, column=1, sticky="w", padx=6, pady=6)
            self.provider_filter.bind("<<ComboboxSelected>>", lambda _event: self.update_preview())

            ttk_module.Label(controls, text=gui_text("target_provider", self.language)).grid(row=0, column=2, sticky="w", padx=6, pady=6)
            ttk_module.Entry(controls, textvariable=self.target_provider_var, width=20).grid(
                row=0, column=3, sticky="w", padx=6, pady=6
            )
            self.target_provider_var.trace_add("write", lambda *_args: self.update_preview())

            ttk_module.Radiobutton(
                controls,
                text=gui_text("update_all", self.language),
                variable=self.scope_var,
                value="all",
                command=self.update_preview,
            ).grid(row=0, column=4, sticky="w", padx=8)
            ttk_module.Radiobutton(
                controls,
                text=gui_text("update_filtered", self.language),
                variable=self.scope_var,
                value="filtered",
                command=self.update_preview,
            ).grid(row=0, column=5, sticky="w", padx=8)

            ttk_module.Label(controls, text=gui_text("backup_dir", self.language)).grid(row=1, column=0, sticky="w", padx=6, pady=6)
            ttk_module.Entry(controls, textvariable=self.backup_dir_var, width=62).grid(
                row=1, column=1, columnspan=3, sticky="we", padx=6, pady=6
            )
            ttk_module.Button(controls, text=gui_text("choose", self.language), command=self.choose_backup_dir).grid(
                row=1, column=4, sticky="w", padx=6
            )
            ttk_module.Button(controls, text=gui_text("backup_only", self.language), command=self.backup_now).grid(row=1, column=5, sticky="w", padx=6)
            ttk_module.Button(controls, text=gui_text("update_provider", self.language), command=self.apply_update).grid(
                row=1, column=6, sticky="w", padx=6
            )
            controls.columnconfigure(3, weight=1)

            preview_frame = ttk_module.LabelFrame(root, text=gui_text("preview_title", self.language))
            preview_frame.pack(fill="both", expand=True)
            preview_columns = ("session_id", "title", "from_to", "sqlite_from", "jsonl_from", "to_provider")
            self.preview_tree = ttk_module.Treeview(
                preview_frame,
                columns=preview_columns,
                show="headings",
                height=8,
            )
            preview_headings = {
                "session_id": "Session ID",
                "title": "Title",
                "from_to": "From -> To",
                "sqlite_from": "SQLite from",
                "jsonl_from": "JSONL from",
                "to_provider": "To",
            }
            preview_widths = {
                "session_id": 245,
                "title": 220,
                "from_to": 260,
                "sqlite_from": 120,
                "jsonl_from": 120,
                "to_provider": 120,
            }
            for column in preview_columns:
                self.preview_tree.heading(column, text=preview_headings[column])
                self.preview_tree.column(column, width=preview_widths[column], anchor="w")
            self.preview_tree.pack(fill="both", expand=True)

            ttk_module.Label(root, textvariable=self.status_var, anchor="w").pack(fill="x", pady=(8, 0))

        def choose_codex_home(self) -> None:
            selected = filedialog.askdirectory(initialdir=str(Path(self.codex_home_var.get()).expanduser()))
            if selected:
                self.codex_home_var.set(selected)
                self.refresh_sessions()

        def choose_backup_dir(self) -> None:
            selected = filedialog.askdirectory(initialdir=str(Path(self.backup_dir_var.get()).expanduser().parent))
            if selected:
                self.backup_dir_var.set(selected)

        def refresh_sessions(self) -> None:
            try:
                self.sessions = collect_sessions(Path(self.codex_home_var.get()))
            except Exception as exc:
                messagebox.showerror(gui_text("read_failed_title", self.language), str(exc))
                self.status_var.set(gui_text("read_failed_status", self.language, error=exc))
                return
            self._render_sessions()
            self._render_stats()
            self._refresh_provider_filter_values()
            self.update_preview()
            self.status_var.set(gui_text("read_done_status", self.language, count=len(self.sessions)))

        def _render_sessions(self) -> None:
            self.session_tree.delete(*self.session_tree.get_children())
            selected_filter = self.provider_filter_var.get()
            for session in self.sessions:
                if selected_filter != self.all_provider_label and session.sqlite_provider != selected_filter:
                    continue
                self.session_tree.insert(
                    "",
                    "end",
                    values=(
                        session.id,
                        session.title,
                        session.sqlite_provider,
                        session.jsonl_provider or "(missing)",
                        format_unix_time(session.updated_at),
                        format_unix_time(session.created_at),
                        session.cwd,
                        str(session.rollout_path),
                    ),
                )

        def _render_stats(self) -> None:
            stats = compute_stats(self.sessions)
            sqlite_counts = ", ".join(
                f"{provider}: {count}" for provider, count in stats["sqlite_provider_counts"].items()
            ) or gui_text("none", self.language)
            jsonl_counts = ", ".join(
                f"{provider}: {count}" for provider, count in stats["jsonl_provider_counts"].items()
            ) or gui_text("none", self.language)
            self.stats_label.config(
                text=(
                    f"{gui_text('total_sessions', self.language)}: {stats['total']}    "
                    f"SQLite provider: {sqlite_counts}    "
                    f"JSONL provider: {jsonl_counts}    "
                    f"{gui_text('mismatches', self.language)}: {stats['provider_mismatches']}    "
                    f"{gui_text('missing_jsonl', self.language)}: {stats['missing_jsonl']}"
                )
            )

        def _refresh_provider_filter_values(self) -> None:
            providers = sorted({session.sqlite_provider for session in self.sessions})
            values = [self.all_provider_label, *providers]
            self.provider_filter.configure(values=values)
            if self.provider_filter_var.get() not in values:
                self.provider_filter_var.set(self.all_provider_label)

        def _source_provider_for_scope(self) -> str | None:
            if self.scope_var.get() != "filtered":
                return None
            selected = self.provider_filter_var.get()
            if selected == self.all_provider_label:
                return None
            return selected

        def update_preview(self) -> None:
            self._render_sessions()
            self.preview_tree.delete(*self.preview_tree.get_children())
            try:
                self.preview_changes = build_update_plan(
                    self.sessions,
                    self.target_provider_var.get(),
                    self._source_provider_for_scope(),
                )
            except ValueError:
                self.preview_changes = []
                return
            for change in self.preview_changes:
                self.preview_tree.insert(
                    "",
                    "end",
                    values=(
                        change.session_id,
                        change.title,
                        change.display_from_to,
                        change.sqlite_from if change.change_sqlite else gui_text("unchanged", self.language),
                        change.jsonl_from if change.change_jsonl else gui_text("unchanged", self.language),
                        change.to_provider,
                    ),
                )
            self.status_var.set(gui_text("preview_status", self.language, count=len(self.preview_changes)))

        def backup_now(self) -> None:
            try:
                backup = backup_codex_data(Path(self.codex_home_var.get()), Path(self.backup_dir_var.get()))
            except Exception as exc:
                messagebox.showerror(gui_text("backup_failed_title", self.language), str(exc))
                self.status_var.set(gui_text("backup_failed_status", self.language, error=exc))
                return
            messagebox.showinfo(
                gui_text("backup_done_title", self.language),
                gui_text("backup_dir_message", self.language, path=backup.backup_path),
            )
            self.status_var.set(gui_text("backup_done_status", self.language, path=backup.backup_path))

        def apply_update(self) -> None:
            self.update_preview()
            if not self.preview_changes:
                messagebox.showinfo(
                    gui_text("no_changes_title", self.language),
                    gui_text("no_changes_message", self.language),
                )
                return
            summary = "\n".join(
                f"{change.session_id}: {change.display_from_to}" for change in self.preview_changes[:12]
            )
            if len(self.preview_changes) > 12:
                summary += gui_text("more_changes", self.language, count=len(self.preview_changes) - 12)
            confirmed = messagebox.askyesno(
                gui_text("confirm_update_title", self.language),
                gui_text(
                    "confirm_update_message",
                    self.language,
                    count=len(self.preview_changes),
                    target=normalize_provider(self.target_provider_var.get()),
                    backup_dir=Path(self.backup_dir_var.get()).expanduser(),
                    summary=summary,
                ),
            )
            if not confirmed:
                return
            try:
                result = update_provider(
                    Path(self.codex_home_var.get()),
                    self.target_provider_var.get(),
                    self._source_provider_for_scope(),
                    Path(self.backup_dir_var.get()),
                )
            except Exception as exc:
                messagebox.showerror(gui_text("update_failed_title", self.language), str(exc))
                self.status_var.set(gui_text("update_failed_status", self.language, error=exc))
                return
            self.refresh_sessions()
            backup_path = result.backup.backup_path if result.backup else gui_text("not_backed_up", self.language)
            messagebox.showinfo(
                gui_text("update_done_title", self.language),
                gui_text(
                    "update_done_message",
                    self.language,
                    sqlite_rows=result.updated_sqlite_rows,
                    jsonl_files=result.updated_jsonl_files,
                    backup_path=backup_path,
                ),
            )

    app = CodexProviderApp()
    app.mainloop()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="List, back up, preview, and update Codex session provider metadata."
    )
    parser.add_argument("--codex-home", default=str(default_codex_home()), help="Codex home directory.")
    parser.add_argument("--list", action="store_true", help="Print a text summary instead of opening GUI.")
    args = parser.parse_args(argv)

    if args.list:
        sessions = collect_sessions(Path(args.codex_home))
        stats = compute_stats(sessions)
        print(f"total: {stats['total']}")
        print(f"sqlite_provider_counts: {stats['sqlite_provider_counts']}")
        print(f"jsonl_provider_counts: {stats['jsonl_provider_counts']}")
        print(f"provider_mismatches: {stats['provider_mismatches']}")
        return 0

    run_gui()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
