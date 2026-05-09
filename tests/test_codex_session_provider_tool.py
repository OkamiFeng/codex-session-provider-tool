import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from codex_session_provider_tool import (
    backup_codex_data,
    build_update_plan,
    choose_gui_language,
    collect_sessions,
    compute_stats,
    default_codex_home,
    gui_text,
    update_provider,
)


class CodexSessionProviderToolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.codex_home = Path(self.tmp.name) / ".codex"
        self.codex_home.mkdir()
        self.sessions_dir = self.codex_home / "sessions" / "2026" / "05" / "09"
        self.sessions_dir.mkdir(parents=True)
        self.db_path = self.codex_home / "state_5.sqlite"
        self._create_state_db()
        self.rollout_one = self.sessions_dir / "rollout-one.jsonl"
        self.rollout_two = self.sessions_dir / "rollout-two.jsonl"
        self._write_rollout(self.rollout_one, "s1", "openai-http", "Body still says openai-http.")
        self._write_rollout(self.rollout_two, "s2", "openai-http", "Another body says openai-http.")
        (self.codex_home / "session_index.jsonl").write_text('{"id":"s1"}\n', encoding="utf-8")
        (self.codex_home / "config.toml").write_text('[projects]\n', encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def _create_state_db(self):
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE threads (
                    id TEXT PRIMARY KEY,
                    rollout_path TEXT NOT NULL,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    source TEXT NOT NULL,
                    model_provider TEXT NOT NULL,
                    cwd TEXT NOT NULL,
                    title TEXT NOT NULL,
                    sandbox_policy TEXT NOT NULL DEFAULT '',
                    approval_mode TEXT NOT NULL DEFAULT '',
                    tokens_used INTEGER NOT NULL DEFAULT 0,
                    archived INTEGER NOT NULL DEFAULT 0,
                    model TEXT
                )
                """
            )
            conn.execute(
                """
                INSERT INTO threads
                    (id, rollout_path, created_at, updated_at, source, model_provider, cwd, title, model)
                VALUES
                    ('s1', ?, 1778300000, 1778300100, 'vscode', 'openai-http', '/tmp/a', 'Old provider', 'gpt-5.5'),
                    ('s2', ?, 1778300200, 1778300300, 'vscode', 'openai', '/tmp/b', 'Mismatch provider', 'gpt-5.5')
                """,
                (str(self.sessions_dir / "rollout-one.jsonl"), str(self.sessions_dir / "rollout-two.jsonl")),
            )

    def _write_rollout(self, path, session_id, provider, body_text):
        meta = {
            "timestamp": "2026-05-09T00:00:00Z",
            "type": "session_meta",
            "payload": {
                "id": session_id,
                "model_provider": provider,
                "title": "fixture",
            },
        }
        body = {
            "timestamp": "2026-05-09T00:00:01Z",
            "type": "event_msg",
            "payload": {"message": body_text},
        }
        path.write_text(
            json.dumps(meta, ensure_ascii=False) + "\n"
            + json.dumps(body, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    def test_collect_sessions_and_compute_stats(self):
        sessions = collect_sessions(self.codex_home)

        self.assertEqual([session.id for session in sessions], ["s2", "s1"])
        self.assertEqual(sessions[0].sqlite_provider, "openai")
        self.assertEqual(sessions[0].jsonl_provider, "openai-http")
        self.assertTrue(sessions[0].has_provider_mismatch)

        stats = compute_stats(sessions)
        self.assertEqual(stats["total"], 2)
        self.assertEqual(stats["sqlite_provider_counts"], {"openai": 1, "openai-http": 1})
        self.assertEqual(stats["jsonl_provider_counts"], {"openai-http": 2})
        self.assertEqual(stats["provider_mismatches"], 1)

    def test_build_update_plan_shows_from_to_for_filtered_provider(self):
        sessions = collect_sessions(self.codex_home)

        changes = build_update_plan(sessions, target_provider="openai", source_provider="openai-http")

        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0].session_id, "s1")
        self.assertEqual(changes[0].sqlite_from, "openai-http")
        self.assertEqual(changes[0].jsonl_from, "openai-http")
        self.assertEqual(changes[0].to_provider, "openai")
        self.assertEqual(changes[0].display_from_to, "openai-http -> openai")

    def test_build_update_plan_all_includes_jsonl_only_mismatch(self):
        sessions = collect_sessions(self.codex_home)

        changes = build_update_plan(sessions, target_provider="openai")

        by_id = {change.session_id: change for change in changes}
        self.assertEqual(set(by_id), {"s1", "s2"})
        self.assertTrue(by_id["s1"].change_sqlite)
        self.assertTrue(by_id["s1"].change_jsonl)
        self.assertFalse(by_id["s2"].change_sqlite)
        self.assertTrue(by_id["s2"].change_jsonl)

    def test_backup_and_update_provider_touch_only_structured_fields(self):
        backup = backup_codex_data(self.codex_home, Path(self.tmp.name) / "backups", timestamp="fixed")

        self.assertTrue((backup.backup_path / "state_5.sqlite").exists())
        self.assertTrue((backup.backup_path / "sessions" / "2026" / "05" / "09" / "rollout-one.jsonl").exists())

        result = update_provider(self.codex_home, target_provider="openai")
        self.assertEqual(result.updated_sqlite_rows, 1)
        self.assertEqual(result.updated_jsonl_files, 2)

        sessions = collect_sessions(self.codex_home)
        stats = compute_stats(sessions)
        self.assertEqual(stats["sqlite_provider_counts"], {"openai": 2})
        self.assertEqual(stats["jsonl_provider_counts"], {"openai": 2})
        self.assertEqual(stats["provider_mismatches"], 0)

        body_text = self.rollout_one.read_text(encoding="utf-8").splitlines()[1]
        self.assertIn("Body still says openai-http.", body_text)

    def test_default_codex_home_uses_codex_home_environment_override(self):
        custom_home = str(Path(self.tmp.name) / "custom-codex-home")

        with patch.dict(os.environ, {"CODEX_HOME": custom_home}):
            self.assertEqual(default_codex_home(), Path(custom_home))

    def test_choose_gui_language_uses_chinese_for_zh_locale(self):
        self.assertEqual(choose_gui_language("zh_CN"), "zh")
        self.assertEqual(choose_gui_language("zh-TW"), "zh")

    def test_choose_gui_language_uses_english_for_other_locales(self):
        self.assertEqual(choose_gui_language("en_US"), "en")
        self.assertEqual(choose_gui_language(None), "en")

    def test_gui_text_returns_language_specific_labels(self):
        self.assertEqual(gui_text("choose", "zh"), "选择")
        self.assertEqual(gui_text("choose", "en"), "Choose")


if __name__ == "__main__":
    unittest.main()
