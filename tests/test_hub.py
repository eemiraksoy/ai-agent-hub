from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from aiohttp import ClientSession, web

from server.app import create_app
from server.db import HubDatabase
from server.handoff import build_handoff_prompt
from server.providers.codex_adapter import parse_codex_jsonl_line
from server.providers.gemini_adapter import parse_gemini_or_agy_jsonl_line
from server.services.archive_importer import import_web_archive_bytes
from server.services.attachment_service import (
    AttachmentService,
    build_attachment_prompt_block,
)
from server.services.diff_service import WorkspaceDiffService
from server.services.history_scanner import ExternalHistoryScanner


class TestContextHandoffAndDatabase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = HubDatabase(Path(self.tmp.name) / "test.sqlite")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_10_turns_same_ai_then_switch_and_delta_return(self) -> None:
        """
        Kullanıcı senaryosu:
        1) İlk 5 tur (10 mesaj: kullanıcı + asistan) Gemini ile konuşulur -> native_resume, 0 ek geçmiş yükü.
        2) 11. mesajda Claude'a geçilir -> Smart Handoff (ilk mesajların özeti + son 3 mesaj + değişen dosyalar).
        3) Sonraki mesajda tekrar Gemini'ye dönülür -> Gemini zaten ilk 10 mesajı bildiği için sadece Claude deltası aktarılır!
        """
        thread = self.db.create_thread(
            title="Yeni Sohbet",
            mode="agent",
            project_path="C:/ornek/proje",
            active_provider="gemini",
            handoff_strategy="auto",
        )

        # Turn 1: fresh start on Gemini
        h1 = build_handoff_prompt(
            thread=thread,
            prior_messages=[],
            current_user_message="Mimariyi tasarlayalım ```python\ndef init_app():\n    return True\n```",
            target_provider="gemini",
            provider_session=None,
        )
        self.assertFalse(h1.handoff_applied)
        self.assertEqual(h1.strategy_used, "fresh_start")
        self.assertEqual(h1.estimated_handoff_tokens, 0)

        # Simulate 5 full user+gemini turns (10 messages total)
        last_msg = None
        for i in range(1, 6):
            self.db.add_message(thread.id, "user", f"Kullanıcı mesajı #{i}: modül {i} detayları")
            last_msg = self.db.add_message(
                thread.id,
                "assistant",
                f"Gemini yanıtı #{i}: modül {i} kuruldu.\n```python\ndef mod_{i}():\n    return {i}\n```",
                provider="gemini",
                modified_files=[f"src/mod_{i}.py"] if i == 5 else [],
            )
        assert last_msg is not None
        self.db.upsert_provider_session(thread.id, "gemini", "gem-native-123", last_msg.seq)

        # Auto-title check
        updated_thread = self.db.get_thread(thread.id)
        assert updated_thread is not None
        self.assertIn("Kullanıcı mesajı #1", updated_thread.title)

        # Continuing with Gemini on turn 6 -> must use native --resume with ZERO handoff tokens!
        prior = self.db.list_messages(thread.id)
        gem_sess = self.db.get_provider_session(thread.id, "gemini")
        h_same = build_handoff_prompt(
            thread=updated_thread,
            prior_messages=prior,
            current_user_message="Gemini ile devam ediyoruz",
            target_provider="gemini",
            provider_session=gem_sess,
        )
        self.assertFalse(h_same.handoff_applied)
        self.assertEqual(h_same.strategy_used, "native_resume")
        self.assertEqual(h_same.used_resume_session_id, "gem-native-123")
        self.assertEqual(h_same.estimated_handoff_tokens, 0)
        # Verify Claude & Codex have no sessions at all
        self.assertIsNone(self.db.get_provider_session(thread.id, "claude"))
        self.assertIsNone(self.db.get_provider_session(thread.id, "codex"))

        # Now 11th message: Switch to Claude!
        # In "auto" mode, normal-sized conversations (< 480K chars) transfer FULL verbatim history without loss!
        h_claude_auto = build_handoff_prompt(
            thread=updated_thread,
            prior_messages=prior,
            current_user_message="Claude, yukarıdaki mimaride güvenlik açığı var mı?",
            target_provider="claude",
            provider_session=None,
            workspace_modified_files=["src/mod_5.py", "src/extra.py"],
        )
        self.assertTrue(h_claude_auto.handoff_applied)
        self.assertEqual(h_claude_auto.strategy_used, "full")
        self.assertEqual(h_claude_auto.from_provider, "gemini")
        self.assertEqual(h_claude_auto.to_provider, "claude")
        self.assertEqual(h_claude_auto.delta_message_count, 10)
        self.assertIn("Konuşma Geçmişi (Tam Aktarım)", h_claude_auto.final_prompt)
        self.assertIn("src/mod_5.py", h_claude_auto.final_prompt)
        self.assertIn("src/extra.py", h_claude_auto.final_prompt)

        # Explicit "smart" strategy compresses older messages and keeps last 3 verbatim
        h_claude = build_handoff_prompt(
            thread=updated_thread,
            prior_messages=prior,
            current_user_message="Claude, yukarıdaki mimaride güvenlik açığı var mı?",
            target_provider="claude",
            provider_session=None,
            strategy_override="smart",
            workspace_modified_files=["src/mod_5.py", "src/extra.py"],
        )
        self.assertTrue(h_claude.handoff_applied)
        self.assertEqual(h_claude.strategy_used, "smart")
        self.assertIn("Çok Eski Mesajların Özeti (7 mesaj)", h_claude.final_prompt)
        self.assertIn("Son 3 Mesaj (Eksiksiz Tam Metin)", h_claude.final_prompt)

        # Also verify explicit 'full' strategy option
        h_claude_full = build_handoff_prompt(
            thread=updated_thread,
            prior_messages=prior,
            current_user_message="Tam geçmişle incele",
            target_provider="claude",
            provider_session=None,
            strategy_override="full",
        )
        self.assertEqual(h_claude_full.strategy_used, "full")
        self.assertIn("Konuşma Geçmişi (Tam Aktarım)", h_claude_full.final_prompt)

        # Record Claude's turn (seq 11 & 12)
        self.db.add_message(thread.id, "user", "Claude, güvenlik açığı var mı?")
        claude_reply = self.db.add_message(
            thread.id,
            "assistant",
            "Claude incelemesi: JWT doğrulaması eklenmeli.",
            provider="claude",
        )
        self.db.upsert_provider_session(thread.id, "claude", "cla-native-999", claude_reply.seq)

        # Switch BACK to Gemini -> Must resume gem-native-123 and ONLY send delta (2 messages: seq 11 & 12)!
        prior_after_claude = self.db.list_messages(thread.id)
        h_back_to_gemini = build_handoff_prompt(
            thread=updated_thread,
            prior_messages=prior_after_claude,
            current_user_message="Claude'un söylediği JWT doğrulamasını uygula.",
            target_provider="gemini",
            provider_session=gem_sess,
        )
        self.assertTrue(h_back_to_gemini.handoff_applied)
        self.assertEqual(h_back_to_gemini.used_resume_session_id, "gem-native-123")
        self.assertEqual(h_back_to_gemini.delta_message_count, 2)
        self.assertEqual(h_back_to_gemini.strategy_used, "delta_full")
        self.assertIn("JWT doğrulaması eklenmeli", h_back_to_gemini.final_prompt)


class TestStreamParsersAndServices(unittest.TestCase):
    def test_gemini_agy_jsonl_parser(self) -> None:
        state = {
            "session_id": None,
            "got_stream_deltas": False,
            "text_parts": [],
            "plain_lines": [],
            "tool_events": [],
            "modified_files": [],
            "error": None,
        }
        parse_gemini_or_agy_jsonl_line('{"type":"system","session_id":"agy-conv-42"}', state)
        evs1 = parse_gemini_or_agy_jsonl_line(
            '{"type":"stream_event","event":{"type":"content_block_delta","delta":{"type":"text_delta","text":"Merhaba "}}}',
            state,
        )
        evs2 = parse_gemini_or_agy_jsonl_line(
            '{"type":"assistant","message":{"content":[{"type":"tool_use","name":"write_file","input":{"Path":"app.py"}}]}}',
            state,
        )
        self.assertEqual(state["session_id"], "agy-conv-42")
        self.assertEqual(evs1[0]["delta"], "Merhaba ")
        self.assertEqual(evs2[0]["type"], "tool_event")
        self.assertIn("app.py", state["modified_files"])

    def test_codex_jsonl_parser(self) -> None:
        state = {
            "session_id": None,
            "got_deltas": False,
            "text_parts": [],
            "plain_lines": [],
            "tool_events": [],
            "modified_files": [],
            "error": None,
        }
        parse_codex_jsonl_line('{"type":"thread.started","thread_id":"codex-uuid-77"}', state)
        parse_codex_jsonl_line(
            '{"type":"item.completed","item":{"type":"file_change","changes":[{"path":"index.ts","kind":"update"}]}}',
            state,
        )
        evs = parse_codex_jsonl_line(
            '{"type":"item.completed","item":{"type":"agent_message","text":"Dosya güncellendi."}}',
            state,
        )
        self.assertEqual(state["session_id"], "codex-uuid-77")
        self.assertIn("index.ts", state["modified_files"])
        self.assertEqual(evs[0]["delta"], "Dosya güncellendi.")

    def test_pure_python_snapshot_diff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "hello.py").write_text("print('eski')\n", encoding="utf-8")

            svc = WorkspaceDiffService()
            svc.capture_baseline("t1", str(root), force=True)

            # Modify hello.py and add new.py
            (root / "hello.py").write_text("print('yeni')\n", encoding="utf-8")
            (root / "new.py").write_text("x = 42\n", encoding="utf-8")

            diff = svc.get_workspace_diff("t1", str(root))
            self.assertEqual(diff["engine"], "snapshot")
            paths = {f["path"]: f["status"] for f in diff["files"]}
            self.assertEqual(paths.get("hello.py"), "modified")
            self.assertEqual(paths.get("new.py"), "added")
            self.assertIn("+print('yeni')", diff["unified_diff"])
            self.assertIn("-print('eski')", diff["unified_diff"])

    def test_external_history_scanner(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            # Create fake Codex session with internal tags + real user/assistant chat
            codex_file = home / ".codex" / "sessions" / "2026" / "12" / "rollout-1.jsonl"
            codex_file.parent.mkdir(parents=True)
            codex_lines = [
                json.dumps({"type": "session_meta", "payload": {"session_id": "cx-1", "cwd": str(home)}}),
                json.dumps({
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "user",
                        "content": [
                            {"type": "input_text", "text": "<environment_context>internal</environment_context>"},
                            {"type": "input_text", "text": "RF filtre hesabı yapalım"},
                        ],
                    },
                }),
                json.dumps({
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": "Kesim frekansı 2.4 GHz seçildi."}],
                    },
                }),
            ]
            codex_file.write_text("\n".join(codex_lines), encoding="utf-8")

            # Create fake Antigravity Gemini transcript
            agy_log = home / ".gemini" / "antigravity" / "brain" / "conv-99" / ".system_generated" / "logs" / "transcript.jsonl"
            agy_log.parent.mkdir(parents=True)
            agy_lines = [
                json.dumps({"type": "USER_INPUT", "content": "<USER_REQUEST>\nMerhaba Gemini\n</USER_REQUEST>"}),
                json.dumps({"type": "PLANNER_RESPONSE", "content": "Merhaba, nasıl yardımcı olabilirim?"}),
            ]
            agy_log.write_text("\n".join(agy_lines), encoding="utf-8")

            scanner = ExternalHistoryScanner(home_dir=home)
            items = scanner.scan_all()
            self.assertEqual(len(items), 2)
            codex_detail = scanner.get_external_session_detail("codex:cx-1")
            assert codex_detail is not None
            self.assertEqual(codex_detail["messages"][0]["content"], "RF filtre hesabı yapalım")

            # Verify automatic bulk sync into HubDatabase
            db = HubDatabase(home / "sync_test.sqlite")
            stats = scanner.sync_all_into_db(db)
            self.assertEqual(stats["threads_imported"], 2)
            self.assertEqual(len(db.list_threads()), 2)

    def test_web_archive_importer_chatgpt_and_claude(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = HubDatabase(Path(tmp) / "web.sqlite")
            chatgpt_json = json.dumps([
                {
                    "id": "cgpt-1",
                    "title": "Mikrodalga LNA Tasarımı",
                    "create_time": 1700000000,
                    "current_node": "n2",
                    "mapping": {
                        "n1": {
                            "parent": None,
                            "message": {
                                "author": {"role": "user"},
                                "content": {"parts": ["BFU730F gürültü katsayısı nedir?"]},
                            },
                        },
                        "n2": {
                            "parent": "n1",
                            "message": {
                                "author": {"role": "assistant"},
                                "content": {"parts": ["2.45 GHz için NF_min yaklaşık 0.6 dB'dir."]},
                            },
                        },
                    },
                }
            ]).encode("utf-8")
            stats = import_web_archive_bytes("conversations.json", chatgpt_json, db)
            self.assertEqual(stats["imported"], 1)
            threads = db.list_threads()
            self.assertEqual(threads[0].title, "Mikrodalga LNA Tasarımı")
            self.assertEqual(len(db.list_messages(threads[0].id)), 2)

    def test_attachment_markitdown_conversion_and_prompt_block(self) -> None:
        import asyncio
        import io
        import zipfile

        with tempfile.TemporaryDirectory() as tmp:
            svc = AttachmentService(uploads_root=Path(tmp) / "uploads")
            status = svc.get_plugin_status()
            self.assertTrue(status["markitdown"])
            self.assertTrue(status["docling"])

            # Create a small HTML document & ZIP to test MarkItDown conversion
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr("notlar.html", "<h1>RF Filtre</h1><p>Kesim frekansı 2.45 GHz</p>")
            meta = svc.save_upload("ders_notlari.zip", buf.getvalue())
            self.assertTrue(meta["convertible"])

            converted = asyncio.run(svc.convert_to_markdown(meta["id"], "markitdown"))
            self.assertTrue(converted["converted"])
            self.assertEqual(converted["converter"], "markitdown")
            self.assertTrue(converted["md_name"].endswith(".md"))
            self.assertGreater(converted["estimated_tokens"], 0)

            block, imgs, dirs = build_attachment_prompt_block([converted])
            self.assertEqual(imgs, [])
            self.assertIn("RF Filtre", block)
            self.assertIn('donusturucu="markitdown"', block)
            self.assertNotIn("ham dosyayı ekledi", block)


class TestHttpAndWebSocketServer(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = HubDatabase(Path(self.tmp.name) / "api.sqlite")
        self.app = create_app(db=self.db)
        self.runner = web.AppRunner(self.app)
        await self.runner.setup()
        self.site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await self.site.start()
        # Extract dynamic port
        sockets = self.site._server.sockets  # type: ignore[attr-defined]
        self.port = sockets[0].getsockname()[1]
        self.base_url = f"http://127.0.0.1:{self.port}"

    async def asyncTearDown(self) -> None:
        await self.runner.cleanup()
        self.tmp.cleanup()

    async def test_api_and_websocket_lifecycle(self) -> None:
        async with ClientSession() as session:
            # Index HTML
            async with session.get(f"{self.base_url}/") as r:
                self.assertEqual(r.status, 200)
                html = await r.text()
                self.assertIn("Relay", html)

            # Create thread
            async with session.post(
                f"{self.base_url}/api/threads",
                json={"title": "Test Oturumu", "mode": "chat", "active_provider": "gemini"},
            ) as r:
                self.assertEqual(r.status, 201)
                data = await r.json()
                tid = data["thread"]["id"]

            # WebSocket handshake
            async with session.ws_connect(f"{self.base_url}/ws") as ws:
                hello = await ws.receive_json()
                self.assertEqual(hello["type"], "connected")

            # Thread list
            async with session.get(f"{self.base_url}/api/threads") as r:
                self.assertEqual(r.status, 200)
                listed = await r.json()
                self.assertEqual(len(listed["threads"]), 1)
                self.assertEqual(listed["threads"][0]["id"], tid)

            # Seed messages + native session, then test /compact (local mode, 0 external CLI call)
            self.db.add_message(tid, "user", "Uzun bir RF filtre sorusu " + ("detay " * 80))
            m2 = self.db.add_message(tid, "assistant", "Chebyshev 5. derece hesaplandı. " + ("not " * 80), provider="gemini")
            self.db.upsert_provider_session(tid, "gemini", "old-gem-session-1", m2.seq)

            async with session.post(
                f"{self.base_url}/api/threads/{tid}/compact",
                json={"use_ai": False, "focus_note": "Chebyshev parametrelerini koru"},
            ) as r:
                self.assertEqual(r.status, 200)
                cdata = await r.json()
                self.assertTrue(cdata["compacted"])
                self.assertGreater(cdata["thread"]["compacted_after_seq"], 0)
                self.assertEqual(cdata["system_message"]["role"], "system")
                self.assertEqual(cdata["meta"]["type"], "compact")

            # Old native session must be cleared so next message starts fresh with compacted summary
            self.assertIsNone(self.db.get_provider_session(tid, "gemini"))

            # Verify handoff prompt uses compacted summary and excludes old raw messages
            refreshed = self.db.get_thread(tid)
            assert refreshed is not None
            h_res = build_handoff_prompt(
                thread=refreshed,
                prior_messages=self.db.list_messages(tid),
                current_user_message="Şimdi L1 değerini hesapla.",
                target_provider="gemini",
                provider_session=None,
            )
            self.assertEqual(h_res.strategy_used, "compacted")
            self.assertIn("Sıkıştırılmış Sohbet Özeti (/compact)", h_res.final_prompt)
            self.assertIsNone(h_res.used_resume_session_id)

            # Verify UpdateService applies zip safely without touching data/
            import io
            import zipfile
            from server.services.update_service import UpdateService, is_newer_version

            self.assertTrue(is_newer_version("1.0.1", "1.0.0"))
            self.assertFalse(is_newer_version("1.0.0", "1.0.0"))
            with tempfile.TemporaryDirectory() as utmp:
                uroot = Path(utmp)
                (uroot / "data").mkdir()
                (uroot / "data" / "ai_hub.sqlite").write_text("USER_DB_SAFE", encoding="utf-8")
                (uroot / "version.json").write_text('{"version":"1.0.0"}', encoding="utf-8")

                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w") as zf:
                    zf.writestr("ai-agent-hub-main/version.json", '{"version":"1.0.1","notes":"Test"}')
                    zf.writestr("ai-agent-hub-main/client/test.js", "console.log('v1.0.1');")
                    zf.writestr("ai-agent-hub-main/data/ai_hub.sqlite", "MALICIOUS_OVERWRITE")

                svc = UpdateService(base_dir=uroot)
                ures = svc._apply_zip_bytes(buf.getvalue())
                self.assertTrue(ures["updated"])
                self.assertEqual(ures["new_version"], "1.0.1")
                # data/ must remain untouched!
                self.assertEqual((uroot / "data" / "ai_hub.sqlite").read_text(encoding="utf-8"), "USER_DB_SAFE")
                self.assertTrue((uroot / "client" / "test.js").is_file())

    def test_web_archive_multifile_chatgpt_projects(self) -> None:
        from server.services.archive_importer import import_web_archive_files

        with tempfile.TemporaryDirectory() as tmp:
            db = HubDatabase(Path(tmp) / "multi.sqlite")
            conv1 = [{
                "id": "c-p1-a",
                "title": "Sistem Teorisi",
                "conversation_template_id": "g-p-abc123",
                "create_time": 1700000100,
                "update_time": 1700000200,
                "pinned_time": 1700000300,
                "current_node": "n1",
                "mapping": {"n1": {"parent": None, "message": {"author": {"role": "user"}, "content": {"parts": ["Merhaba"]}}}},
            }]
            conv2 = [{
                "id": "c-p1-b",
                "title": "Olasılık Kuramı",
                "conversation_template_id": "g-p-abc123",
                "create_time": 1700000010,
                "update_time": 1700000050,
                "current_node": "n1",
                "mapping": {"n1": {"parent": None, "message": {"author": {"role": "user"}, "content": {"parts": ["Soru 2"]}}}},
            }]
            stats = import_web_archive_files(
                [
                    ("conversations-000.json", json.dumps(conv1).encode("utf-8")),
                    ("conversations-001.json", json.dumps(conv2).encode("utf-8")),
                ],
                db,
            )
            self.assertEqual(stats["imported"], 2)
            self.assertEqual(stats["projects_imported"], 1)
            projects = db.list_projects()
            self.assertEqual(len(projects), 1)
            self.assertEqual(projects[0].source, "chatgpt-project:g-p-abc123")
            threads = db.list_threads()
            self.assertTrue(all(t.project_name == projects[0].name for t in threads))
            pinned_map = {t.title: t.pinned for t in threads}
            self.assertTrue(pinned_map["Sistem Teorisi"])

            # Rename project and verify threads follow + re-import keeps renamed project
            db.update_project(projects[0].id, name="Yüksek Lisans Dersleri")
            threads_after = db.list_threads()
            self.assertTrue(all(t.project_name == "Yüksek Lisans Dersleri" for t in threads_after))
            stats2 = import_web_archive_files(
                [("conversations-000.json", json.dumps(conv1).encode("utf-8"))], db
            )
            self.assertEqual(stats2["imported"], 0)
            self.assertEqual(len(db.list_projects()), 1)

    def test_raw_zip_auto_extracted_in_prompt_block(self) -> None:
        import zipfile
        from server.services.attachment_service import AttachmentService, build_attachment_prompt_block

        with tempfile.TemporaryDirectory() as tmp:
            svc = AttachmentService(uploads_root=Path(tmp))
            zpath = Path(tmp) / "sample_latex.zip"
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr("main.tex", r"\section{Giriş} Form 4 şablon içeriği.")
            meta = svc.save_upload("sample_latex.zip", zpath.read_bytes())
            # Even WITHOUT converting to .md (Ham Dosya mode), prompt block must include extracted content
            block, _, _ = build_attachment_prompt_block([meta])
            self.assertIn("<ek_arsiv", block)
            self.assertIn("main.tex", block)
            self.assertIn("Form 4 şablon içeriği", block)


class TestAutopilotEngine(unittest.TestCase):
    def test_load_model_selection_escalation_and_reviewer(self) -> None:
        from server.providers.claude_adapter import ClaudeCLIAdapter
        from server.providers.codex_adapter import CodexCLIAdapter
        from server.providers.gemini_adapter import GeminiCLIAdapter
        from server.services.autopilot_service import (
            build_plan_summary,
            escalate_model_and_effort,
            extract_json_block,
            format_summary_markdown,
            get_provider_5h_quota,
            pick_reviewer_provider,
            select_model_and_effort,
        )

        gem_cat = GeminiCLIAdapter().get_model_catalog()
        cl_cat = ClaudeCLIAdapter().get_model_catalog()
        cx_cat = CodexCLIAdapter().get_model_catalog()

        # Gemini load mapping
        m_light, e_light = select_model_and_effort("gemini", "light", gem_cat)
        self.assertEqual(m_light, "gemini-4-hydrogen")
        self.assertEqual(e_light, "low")

        m_heavy, e_heavy = select_model_and_effort("gemini", "heavy", gem_cat)
        self.assertEqual(m_heavy, "gemini-4-neon")
        self.assertEqual(e_heavy, "high")

        # Claude load mapping & reviewer smartest model (Opus 5.6 on Claude Pro or Opus 5.5 on bridge)
        m_cl_rev, e_cl_rev = select_model_and_effort("claude", "medium", cl_cat, is_review=True)
        self.assertIn("opus", m_cl_rev)
        self.assertEqual(e_cl_rev, "high")

        # Escalation bumps effort / model
        esc_m, esc_e, changed = escalate_model_and_effort("gemini", "gemini-4-hydrogen", "low", gem_cat)
        self.assertTrue(changed)
        self.assertEqual(esc_m, "gemini-4-neon")

        # Quota reading uses remaining_percent
        quotas = {
            "providers": {
                "codex": {"available": True, "hourly": {"remaining_percent": 8, "reset_at": "2026-12-23T01:00:00Z"}},
                "gemini": {"available": True, "hourly": {"remaining_percent": 85, "reset_at": "2026-12-23T02:00:00Z"}},
                "claude": {"available": True, "hourly": {"remaining_percent": 92, "reset_at": "2026-12-23T02:00:00Z"}},
            }
        }
        rem_cx, _ = get_provider_5h_quota(quotas, "codex")
        self.assertEqual(rem_cx, 8)

        # Reviewer picks a DIFFERENT available AI (>10% quota) respecting user priority order
        rev_prov, is_diff = pick_reviewer_provider(
            provider_order=["codex", "gemini", "claude"],
            executor_providers={"codex"},
            quotas_payload=quotas,
            quota_threshold=10,
            installed_providers={"codex", "gemini", "claude"},
        )
        self.assertTrue(is_diff)
        self.assertEqual(rev_prov, "gemini")

        # Verdict JSON extraction
        verdict = extract_json_block(
            'Denetim tamamlandı.\n```json\n{"verdict":"NEEDS_FIX","target_phase_index":2,"missing_items":["AWR ekran görüntüsü"],"fix_instructions":"AWR grafiğini ekle"}\n```'
        )
        assert verdict is not None
        self.assertEqual(verdict["verdict"], "NEEDS_FIX")
        self.assertEqual(verdict["target_phase_index"], 2)

        # SQLite persistence & summary table with 5h quota delta
        with tempfile.TemporaryDirectory() as tmp:
            db = HubDatabase(Path(tmp) / "ap.sqlite")
            t = db.create_thread("LNA Tasarımı", "agent", str(tmp), "codex")
            plan = db.create_autopilot_plan(
                thread_id=t.id,
                goal="LNA tasarla, MATLAB ve AWR doğrula, raporla",
                provider_order=["codex", "gemini", "claude"],
                phases=[
                    {
                        "id": "p1",
                        "index": 1,
                        "title": "MATLAB Tasarım",
                        "load": "heavy",
                        "provider": "codex",
                        "model": cx_cat["default_model"],
                        "reasoning_effort": "high",
                        "status": "completed",
                        "duration_sec": 42.5,
                        "quota_before_pct": 80,
                        "quota_after_pct": 74,
                        "quota_used_pct": 6,
                    },
                    {
                        "id": "p2",
                        "index": 2,
                        "title": "Çapraz AI Son Kontrol",
                        "load": "heavy",
                        "provider": "gemini",
                        "model": "gemini-4-neon",
                        "reasoning_effort": "high",
                        "is_review": True,
                        "status": "completed",
                        "duration_sec": 18.0,
                        "quota_before_pct": 95,
                        "quota_after_pct": 93,
                        "quota_used_pct": 2,
                    },
                ],
                quota_threshold=10,
                quota_policy="handoff",
                enable_cross_review=True,
            )
            fetched = db.get_latest_autopilot_plan(t.id)
            assert fetched is not None
            self.assertEqual(fetched["id"], plan["id"])
            summary = build_plan_summary(fetched)
            self.assertEqual(summary["completed_phases"], 2)
            md = format_summary_markdown(fetched, summary)
            self.assertIn("%80", md)
            self.assertIn("- %6", md)
            self.assertIn("%74", md)
            self.assertIn("Gemini", md)

            # Planner prompt with attachments & DB persistence
            from server.services.autopilot_service import build_planner_prompt

            p_prompt = build_planner_prompt(
                goal="Ekli ödevi çöz",
                mode="agent",
                project_path=str(tmp),
                attachments_block="<ek_belge dosya='odev.pdf'>Soru 1: 2.4 GHz LNA NF < 1.2 dB</ek_belge>",
            )
            self.assertIn("KULLANICININ YÜKLEDİĞİ EK DOSYALAR", p_prompt)
            self.assertIn("2.4 GHz LNA NF < 1.2 dB", p_prompt)

            plan_att = db.create_autopilot_plan(
                thread_id=t.id,
                goal="Ekli dosyaya göre planla",
                provider_order=["codex", "gemini"],
                phases=[],
                attachments=[{"id": "att-1", "filename": "odev.pdf"}],
            )
            self.assertEqual(len(plan_att["attachments"]), 1)
            self.assertEqual(plan_att["attachments"][0]["filename"], "odev.pdf")


class TestMultiSendAndSchedules(unittest.IsolatedAsyncioTestCase):
    async def test_multi_send_and_scheduled_tasks_api(self) -> None:
        import asyncio
        import time
        from aiohttp.test_utils import TestClient, TestServer
        from server.app import HUB_KEY, create_app
        from server.providers.base import AdapterRunResult, BaseCLIAdapter

        class _StubAdapter(BaseCLIAdapter):
            def __init__(self, pid: str) -> None:
                super().__init__()
                self.provider = pid
                self.label = pid.upper()

            def resolve_binary(self) -> str | None:
                return f"fake-{self.provider}"

            async def check_health(self):
                return {"provider": self.provider, "label": self.label, "installed": True}

            def get_model_catalog(self):
                return {"default_model": f"{self.provider}-m1", "default_effort": None, "models": [{"id": f"{self.provider}-m1", "label": self.label, "efforts": []}]}

            async def run_turn(self, run_id, prompt, cwd, mode, resume_session_id, on_event, **kwargs):
                txt = f"Yanıt ({self.provider}): OK"
                await on_event({"type": "text_delta", "delta": txt})
                return AdapterRunResult(text=txt, native_session_id=f"sess-{self.provider}", exit_code=0)

        with tempfile.TemporaryDirectory() as tmp:
            db = HubDatabase(Path(tmp) / "ms.sqlite")
            app = create_app(db=db)
            hub = app[HUB_KEY]
            for pid in ("gemini", "claude", "codex"):
                hub.adapters[pid] = _StubAdapter(pid)

            async with TestClient(TestServer(app)) as client:
                # Create thread
                r = await client.post("/api/threads", json={"title": "Test Multi", "mode": "chat", "active_provider": "gemini"})
                self.assertEqual(r.status, 201)
                tid = (await r.json())["thread"]["id"]

                # Multi-send to all 3 AIs in parallel
                mr = await client.post(
                    f"/api/threads/{tid}/messages/multi",
                    json={"content": "Bode diyagramı nedir?", "providers": ["gemini", "claude", "codex"]},
                )
                self.assertEqual(mr.status, 200)
                mdata = await mr.json()
                self.assertEqual(len(mdata["assistant_messages"]), 3)

                # Wait briefly for stub adapters to complete
                await asyncio.sleep(0.3)
                tr = await client.get(f"/api/threads/{tid}")
                msgs = (await tr.json())["messages"]
                # 1 user + 3 assistant replies — MUST contain real OK text, NEVER AttributeError/Hata!
                self.assertEqual(len(msgs), 4)
                asst_msgs = [m for m in msgs if m["role"] == "assistant"]
                provs = {m["provider"] for m in asst_msgs}
                self.assertEqual(provs, {"gemini", "claude", "codex"})
                for m in asst_msgs:
                    self.assertIn(f"Yanıt ({m['provider']}): OK", m["content"])
                    self.assertNotIn("Hata", m["content"])
                    self.assertNotIn("AttributeError", m["content"])

                # Native provider sessions cleared so next AI sees all 3 answers
                for pid in ("gemini", "claude", "codex"):
                    self.assertIsNone(db.get_provider_session(tid, pid))

                # Deleting a message MUST invalidate cached provider sessions so AI forgets it!
                db.upsert_provider_session(tid, "codex", "sess-codex-old", 4)
                self.assertIsNotNone(db.get_provider_session(tid, "codex"))
                ok_del = db.delete_message(tid, asst_msgs[0]["id"])
                self.assertTrue(ok_del)
                self.assertIsNone(db.get_provider_session(tid, "codex"))

                # Review verdict parser MUST return UNVERIFIED when JSON is missing (never silent PASS!)
                from server.services.autopilot_service import parse_review_verdict

                v_unv, _ = parse_review_verdict("Dosyalara erişemedim, doğrulayamadım.")
                self.assertEqual(v_unv, "UNVERIFIED")
                v_pass, _ = parse_review_verdict('Rapor tamam.\n```json\n{"verdict": "PASS"}\n```')
                self.assertEqual(v_pass, "PASS")
                v_fail, _ = parse_review_verdict('```json\n{"verdict": "FAILED", "summary": "Bozuk"}\n```')
                self.assertEqual(v_fail, "FAILED")

                # Scheduled task real completion & failure tracking via done_future
                past_ms = int((time.time() - 5) * 1000)
                t_ok = db.create_scheduled_task(
                    thread_id=tid, content="Zamanlı başarılı görev", provider="gemini", scheduled_for=past_ms
                )
                await hub._fire_scheduled_task(t_ok)
                t_ok_after = db.get_scheduled_task(t_ok["id"])
                assert t_ok_after is not None
                self.assertEqual(t_ok_after["status"], "completed")

                # Force adapter failure and verify scheduled task is marked FAILED (not completed!)
                class _FailingAdapter(_StubAdapter):
                    async def run_turn(self, run_id, prompt, cwd, mode, resume_session_id, on_event, **kwargs):
                        return AdapterRunResult(text="", exit_code=1, error="Kota doldu (test)")

                hub.adapters["claude"] = _FailingAdapter("claude")
                t_fail = db.create_scheduled_task(
                    thread_id=tid, content="Zamanlı başarısız görev", provider="claude", scheduled_for=past_ms
                )
                await hub._fire_scheduled_task(t_fail)
                t_fail_after = db.get_scheduled_task(t_fail["id"])
                assert t_fail_after is not None
                self.assertEqual(t_fail_after["status"], "failed")
                self.assertIn("Kota doldu", t_fail_after["error"] or "")

                # Daily SQLite online backup test
                bak = db.backup_database_if_needed(keep_days=7)
                self.assertIsNotNone(bak)
                assert bak is not None
                self.assertTrue(bak.is_file() and bak.stat().st_size > 0)

                # Schedule API CRUD check
                future_ms = int((time.time() + 3600) * 1000)
                sr = await client.post(
                    f"/api/threads/{tid}/schedules",
                    json={"content": "Saat 1'de raporu hazırla", "provider": "codex", "mode": "agent", "scheduled_for": future_ms},
                )
                self.assertEqual(sr.status, 201)
                sid = (await sr.json())["task"]["id"]

                lr = await client.get(f"/api/schedules?thread_id={tid}")
                tasks = [x for x in (await lr.json())["tasks"] if x["id"] == sid]
                self.assertEqual(len(tasks), 1)

                dr = await client.delete(f"/api/schedules/{sid}")
                self.assertTrue((await dr.json())["deleted"])

                # v1.5.8: Message star/pin persistence via PATCH /api/threads/{id}/messages/{msg_id}
                m_target = db.add_message(tid, "assistant", "Önemli RF formülü", provider="gemini")
                pr = await client.patch(
                    f"/api/threads/{tid}/messages/{m_target.id}",
                    json={"is_starred": True, "is_pinned": True},
                )
                self.assertEqual(pr.status, 200)
                pm = (await pr.json())["message"]
                self.assertTrue(pm["is_starred"])
                self.assertTrue(pm["is_pinned"])

                tr = await client.get(f"/api/threads/{tid}")
                fetched = [x for x in (await tr.json())["messages"] if x["id"] == m_target.id][0]
                self.assertTrue(fetched["is_starred"])
                self.assertTrue(fetched["is_pinned"])

                # v1.5.8: Interrupted Autopilot crash recovery on restart
                ap = db.create_autopilot_plan(
                    thread_id=tid,
                    goal="LNA analiz testi",
                    provider_order=["codex", "gemini"],
                    phases=[
                        {"id": "p1", "title": "Hesaplama", "status": "completed"},
                        {"id": "p2", "title": "MATLAB doğrulama", "status": "running"},
                    ],
                )
                db.update_autopilot_plan(ap["id"], status="running", current_phase_idx=1)
                recovered = db.recover_interrupted_autopilot_plans()
                self.assertEqual(len(recovered), 1)
                self.assertEqual(recovered[0]["status"], "paused")
                self.assertEqual(recovered[0]["phases"][1]["status"], "pending")
                self.assertIn("MATLAB doğrulama", recovered[0]["status_note"])

                tlist = await (await client.get("/api/threads")).json()
                self.assertEqual(len(tlist.get("interrupted_autopilot_plans", [])), 1)

                # v1.6.0: Shared Cross-AI Memory CRUD, auto-extraction across AIs, @Sohbet ref, and FTS5 recall
                from server.services.memory_service import extract_and_strip_memory_tags

                cleaned_txt, tags = extract_and_strip_memory_tags(
                    "Cevabım hazır.\n[[MEMORY:global|preference|Adım adım formül türetmeyi sever]]\n[[MEMORY:project|decision|Merkez frekansı 2.45 GHz]]"
                )
                self.assertEqual(cleaned_txt, "Cevabım hazır.")
                self.assertEqual(len(tags), 2)

                # Manual + bulk paste memory API & deduplication
                m_add = await client.post("/api/memories", json={"content": "Emir RF yüksek lisans öğrencisi", "scope": "global", "category": "profile"})
                self.assertEqual(m_add.status, 201)
                m_dup = await client.post("/api/memories", json={"content": "Emir RF yüksek lisans öğrencisi", "scope": "global"})
                self.assertEqual(m_dup.status, 409)
                m_bulk = await client.post("/api/memories", json={"bulk_text": "- MATLAB R2025b kullanır\n- AWR simülasyonu yapar", "scope": "global"})
                self.assertEqual(m_bulk.status, 201)
                self.assertEqual((await m_bulk.json())["count"], 2)

                # ChatGPT learns a memory automatically -> Gemini receives it in a brand-new thread + sees @Sohbet ref!
                captured_prompts: dict[str, str] = {}

                class _MemoryAwareAdapter(_StubAdapter):
                    async def run_turn(self, run_id, prompt, cwd, mode, resume_session_id, on_event, **kwargs):
                        captured_prompts[self.provider] = prompt
                        if self.provider == "codex":
                            reply = "BFU730F transistörünü kaydettim.\n[[MEMORY:global|BFU730F transistörü 3.3V ile çalışacak]]"
                        else:
                            reply = "Gemini ortak hafızayı ve referans sohbeti gördü."
                        await on_event({"type": "text_delta", "delta": reply})
                        return AdapterRunResult(text=reply, native_session_id=f"mem-{self.provider}", exit_code=0)

                hub.adapters["codex"] = _MemoryAwareAdapter("codex")
                hub.adapters["gemini"] = _MemoryAwareAdapter("gemini")

                t_gpt = await (await client.post("/api/threads", json={"title": "DCO Dithering", "active_provider": "codex"})).json()
                t_gpt_id = t_gpt["thread"]["id"]
                fut1 = asyncio.get_running_loop().create_future()
                await hub.execute_turn(thread_id=t_gpt_id, user_content="BFU730F bias 3.3V olacak", provider="codex", done_future=fut1)
                await asyncio.wait_for(fut1, timeout=5.0)

                # Verify [[MEMORY:...]] tag was stripped from stored message AND persisted to memories table!
                gpt_msgs = db.list_messages(t_gpt_id)
                self.assertNotIn("[[MEMORY:", gpt_msgs[-1].content)
                all_mems = db.list_memories(scope="global")
                self.assertTrue(any("BFU730F transistörü 3.3V" in m["content"] for m in all_mems))

                # Open a brand-new Gemini thread, reference @DCO Dithering explicitly
                t_gem = await (await client.post("/api/threads", json={"title": "Yeni Gemini Sohbeti", "active_provider": "gemini"})).json()
                t_gem_id = t_gem["thread"]["id"]
                fut2 = asyncio.get_running_loop().create_future()
                await hub.execute_turn(
                    thread_id=t_gem_id,
                    user_content="Önceki DCO bias kararını değerlendir",
                    provider="gemini",
                    referenced_thread_ids=[t_gpt_id],
                    done_future=fut2,
                )
                await asyncio.wait_for(fut2, timeout=5.0)

                gem_prompt = captured_prompts.get("gemini", "")
                self.assertIn("<ortak_hafiza>", gem_prompt)
                self.assertIn("BFU730F transistörü 3.3V", gem_prompt)
                self.assertIn("<referans_sohbetler>", gem_prompt)
                self.assertIn("DCO Dithering", gem_prompt)

                # FTS5 automatic cross-thread search check
                fts_hits = db.search_messages_fts(["BFU730F", "bias"], exclude_thread_id=t_gem_id, limit=3)
                self.assertTrue(any(h["thread_id"] == t_gpt_id for h in fts_hits))

                # v1.6.1: Remote PIN Auth security middleware, QR generation & session rotation
                # 1) Remote request blocked with 403 when disabled (simulated via X-Forwarded-For proxy header)
                rem_hdr = {"X-Forwarded-For": "192.168.1.55"}
                r_blocked = await client.get("/api/threads", headers=rem_hdr)
                self.assertEqual(r_blocked.status, 403)

                # 2) Enabling without PIN must fail with 400
                r_no_pin = await client.post("/api/remote/config", json={"enabled": True})
                self.assertEqual(r_no_pin.status, 400)

                # 3) Local host sets PIN + enables remote access -> QR SVG generated
                r_cfg = await client.post("/api/remote/config", json={"pin": "482915", "enabled": True})
                self.assertEqual(r_cfg.status, 200)
                cfg_data = await r_cfg.json()
                self.assertTrue(cfg_data["enabled"] and cfg_data["has_pin"])
                self.assertTrue(any(v.startswith("<svg") for v in cfg_data["qr_svgs"].values()))

                # 4) Remote API without cookie -> 401; remote page '/' -> PIN login HTML
                r_unauth = await client.get("/api/threads", headers=rem_hdr)
                self.assertEqual(r_unauth.status, 401)
                r_login_page = await client.get("/", headers=rem_hdr)
                self.assertEqual(r_login_page.status, 200)
                self.assertIn("Relay'e Bağlan", await r_login_page.text())

                # 5) Wrong PIN -> 401; Right PIN -> 200 + HttpOnly cookie -> remote API works!
                r_bad = await client.post("/api/remote/login", json={"pin": "0000"}, headers=rem_hdr)
                self.assertEqual(r_bad.status, 401)
                r_ok = await client.post("/api/remote/login", json={"pin": "482915"}, headers=rem_hdr)
                self.assertEqual(r_ok.status, 200)
                r_authed = await client.get("/api/threads", headers=rem_hdr)
                self.assertEqual(r_authed.status, 200)

                # 6) Remote device CANNOT alter host security settings (403)
                r_rem_cfg = await client.post("/api/remote/config", json={"enabled": False}, headers=rem_hdr)
                self.assertEqual(r_rem_cfg.status, 403)

                # 7) Host rotates sessions -> remote device immediately becomes 401 again!
                r_rot = await client.post("/api/remote/logout-all")
                self.assertEqual(r_rot.status, 200)
                r_after_rot = await client.get("/api/threads", headers=rem_hdr)
                self.assertEqual(r_after_rot.status, 401)

                # v1.6.2: Cloudflare Tunnel headers (CF-Connecting-IP / CF-Ray) MUST require PIN
                cf_hdr = {"CF-Connecting-IP": "198.51.100.77", "CF-Ray": "abc123-IST", "X-Forwarded-Proto": "https"}
                r_cf_unauth = await client.get("/api/threads", headers=cf_hdr)
                self.assertEqual(r_cf_unauth.status, 401)
                r_cf_start = await client.post("/api/remote/tunnel/start", headers=cf_hdr)
                self.assertEqual(r_cf_start.status, 401)

                # v1.6.3: T3-style Usage & API-Equivalent Cost Analytics across Codex + Claude + Antigravity
                from server.services.usage_service import UsageAnalyticsService
                import sqlite3 as _sqlite3

                def _enc_varint(v: int) -> bytes:
                    out = bytearray()
                    while True:
                        b = v & 0x7F
                        v >>= 7
                        if v:
                            out.append(b | 0x80)
                        else:
                            out.append(b)
                            break
                    return bytes(out)

                def _pb_varint(fn: int, v: int) -> bytes:
                    return _enc_varint((fn << 3) | 0) + _enc_varint(v)

                def _pb_bytes(fn: int, data: bytes) -> bytes:
                    return _enc_varint((fn << 3) | 2) + _enc_varint(len(data)) + data

                u_root = db.db_path.parent / "usage_mock"
                codex_dir = u_root / "codex"
                claude_dir = u_root / "claude"
                agy_dir = u_root / "agy"
                codex_dir.mkdir(parents=True)
                claude_dir.mkdir(parents=True)
                agy_dir.mkdir(parents=True)

                now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                now_sec = int(time.time())

                # 1) Synthetic Codex session JSONL (includes a duplicate snapshot to verify dedup!)
                (codex_dir / "rollout-test.jsonl").write_text(
                    "\n".join(
                        [
                            json.dumps({"type": "session_meta", "payload": {"session_id": "cx-1"}}),
                            json.dumps({"type": "turn_context", "payload": {"model": "gpt-6.3-astra"}}),
                            json.dumps(
                                {
                                    "timestamp": now_iso,
                                    "type": "event_msg",
                                    "payload": {
                                        "type": "token_count",
                                        "info": {
                                            "total_token_usage": {
                                                "input_tokens": 1_000_000,
                                                "cached_input_tokens": 800_000,
                                                "cache_write_input_tokens": 0,
                                                "output_tokens": 100_000,
                                                "reasoning_output_tokens": 20_000,
                                            }
                                        },
                                    },
                                }
                            ),
                            # Duplicate identical snapshot must be ignored!
                            json.dumps(
                                {
                                    "timestamp": now_iso,
                                    "type": "event_msg",
                                    "payload": {
                                        "type": "token_count",
                                        "info": {
                                            "total_token_usage": {
                                                "input_tokens": 1_000_000,
                                                "cached_input_tokens": 800_000,
                                                "cache_write_input_tokens": 0,
                                                "output_tokens": 100_000,
                                                "reasoning_output_tokens": 20_000,
                                            }
                                        },
                                    },
                                }
                            ),
                        ]
                    ),
                    encoding="utf-8",
                )

                # 2) Synthetic Claude JSONL (includes duplicate message.id to verify dedup!)
                c_line = json.dumps(
                    {
                        "timestamp": now_iso,
                        "message": {
                            "id": "msg_claude_1",
                            "model": "claude-sonnet-5-5",
                            "usage": {
                                "input_tokens": 500_000,
                                "cache_read_input_tokens": 500_000,
                                "cache_creation_input_tokens": 0,
                                "output_tokens": 100_000,
                            },
                        },
                    }
                )
                (claude_dir / "sess1.jsonl").write_text(c_line + "\n" + c_line + "\n", encoding="utf-8")

                # 3) Synthetic Antigravity SQLite DB with protobuf gen_metadata + steps timestamp
                agy_db = agy_dir / "conv1.db"
                ac = _sqlite3.connect(str(agy_db))
                ac.execute("CREATE TABLE gen_metadata (idx INTEGER, data BLOB, size INTEGER)")
                ac.execute("CREATE TABLE steps (idx INTEGER, metadata BLOB)")
                usage_pb = (
                    _pb_varint(2, 200_000)  # uncached input
                    + _pb_varint(3, 100_000)  # output
                    + _pb_varint(5, 800_000)  # cached input
                    + _pb_varint(9, 40_000)  # reasoning
                    + _pb_bytes(7, b"resp_agy_001")
                )
                gen_pb = _pb_bytes(1, _pb_bytes(4, usage_pb) + _pb_bytes(19, b"gemini-4-neon"))
                step_meta_pb = _pb_bytes(7, _pb_varint(1, now_sec)) + _pb_bytes(9, _pb_bytes(7, b"resp_agy_001"))
                ac.execute("INSERT INTO gen_metadata VALUES (0, ?, ?)", (gen_pb, len(gen_pb)))
                ac.execute("INSERT INTO steps VALUES (0, ?)", (step_meta_pb,))
                ac.commit()
                ac.close()

                hub.usage_service = UsageAnalyticsService(
                    db.db_path.parent,
                    codex_sessions_dir=codex_dir,
                    claude_projects_dir=claude_dir,
                    agy_conversations_dir=agy_dir,
                )
                ru = await client.get("/api/usage/summary?range=30d&force=1")
                self.assertEqual(ru.status, 200)
                ud = await ru.json()
                # Expected costs:
                # Codex gpt-6.3-astra: 0.2M*8 + 0.8M*0.4 + 0.1M*40 = 1.6 + 0.32 + 4.0 = 5.92
                # Claude sonnet-5-5:   0.5M*2 + 0.5M*0.1 + 0.1M*10 = 1.0 + 0.05 + 1.0 = 2.05
                # Gemini 4 neon:       0.2M*3 + 0.8M*0.15 + 0.1M*15 = 0.6 + 0.12 + 1.5 = 2.22
                # Total = 10.19 USD
                self.assertAlmostEqual(ud["totals"]["cost_usd"], 10.19, places=2)
                self.assertGreater(ud["totals"]["cache_savings_usd"], 9.0)
                self.assertEqual(ud["totals"]["requests"], 3)
                self.assertEqual(ud["totals"]["sessions"], 3)
                self.assertEqual(len(ud["models"]), 3)

                # v1.7.0: Cloud Hub ↔ Windows PC Agent Bridge end-to-end WebSocket test
                import os as _os
                old_role = _os.environ.get("RELAY_ROLE")
                _os.environ["RELAY_ROLE"] = "cloud"
                try:
                    # 1) Wrong bridge token must be rejected with 401
                    r_bad_tok = await client.get("/ws/pc-bridge", headers={"Authorization": "Bearer wrong-token"})
                    self.assertEqual(r_bad_tok.status, 401)

                    # 2) While PC is offline in cloud mode, Chat mode works 24/7, Agent mode returns clear offline notice
                    st_off = await (await client.get("/api/bridge/status")).json()
                    self.assertTrue(st_off["is_cloud"])
                    self.assertFalse(st_off["pc_online"])
                    bridge_token = st_off["bridge_token"]

                    t_br = await (await client.post("/api/threads", json={"title": "Bridge Test", "mode": "agent", "active_provider": "codex"})).json()
                    t_br_id = t_br["thread"]["id"]
                    fut_off = asyncio.get_running_loop().create_future()
                    await hub.execute_turn(thread_id=t_br_id, user_content="PC dosyalarına bak", provider="codex", mode="agent", done_future=fut_off)
                    res_off = await asyncio.wait_for(fut_off, timeout=5.0)
                    self.assertIn("çevrimdışı", res_off.get("error") or res_off.get("text") or "")

                    # 3) Connect a simulated Windows PC Worker over /ws/pc-bridge
                    async with client.ws_connect("/ws/pc-bridge", headers={"Authorization": f"Bearer {bridge_token}"}) as wws:
                        await wws.send_json({"type": "hello", "hostname": "EMIR-WIN11", "os": "windows", "providers": ["gemini", "claude", "codex"]})
                        ack = await wws.receive_json()
                        self.assertTrue(ack.get("ok"))

                        st_on = await (await client.get("/api/bridge/status")).json()
                        self.assertTrue(st_on["pc_online"])
                        self.assertEqual(st_on["worker"]["hostname"], "EMIR-WIN11")

                        # Run an Agent turn in cloud mode -> must route over WebSocket to PC Worker and stream back!
                        async def _fake_pc_worker_loop():
                            req_msg = await wws.receive_json()
                            self.assertEqual(req_msg["type"], "run_turn")
                            rid = req_msg["run_id"]
                            await wws.send_json({"type": "stream_event", "run_id": rid, "event": {"type": "text_delta", "delta": "PC'de MATLAB çalıştırıldı! "}})
                            await wws.send_json(
                                {
                                    "type": "turn_result",
                                    "run_id": rid,
                                    "result": {
                                        "text": "PC'de MATLAB çalıştırıldı! Sonuç: S11 = -18.4 dB",
                                        "native_session_id": "pc-sess-99",
                                        "exit_code": 0,
                                    },
                                }
                            )

                        worker_task = asyncio.create_task(_fake_pc_worker_loop())
                        fut_on = asyncio.get_running_loop().create_future()
                        await hub.execute_turn(thread_id=t_br_id, user_content="MATLAB S11 çalıştır", provider="codex", mode="agent", done_future=fut_on)
                        res_on = await asyncio.wait_for(fut_on, timeout=5.0)
                        await asyncio.wait_for(worker_task, timeout=5.0)
                        self.assertIn("S11 = -18.4 dB", res_on["text"])

                    # Wait briefly for WS close cleanup -> PC must report offline again
                    await asyncio.sleep(0.1)
                    st_after = await (await client.get("/api/bridge/status")).json()
                    self.assertFalse(st_after["pc_online"])
                finally:
                    if old_role is None:
                        _os.environ.pop("RELAY_ROLE", None)
                    else:
                        _os.environ["RELAY_ROLE"] = old_role

                # v1.7.2: Security hardening + speed/pagination regression tests
                # 1) Drive-by CSRF & CSWSH protection
                r_csrf_origin = await client.post(
                    "/api/threads",
                    json={"title": "Evil"},
                    headers={"Origin": "https://evil.example"},
                )
                self.assertEqual(r_csrf_origin.status, 403)

                r_csrf_site = await client.post(
                    "/api/threads",
                    json={"title": "Evil2"},
                    headers={"Sec-Fetch-Site": "cross-site"},
                )
                self.assertEqual(r_csrf_site.status, 403)

                r_csrf_text = await client.post(
                    "/api/threads",
                    data='{"title":"NoCors"}',
                    headers={"Content-Type": "text/plain", "Sec-Fetch-Site": "same-origin"},
                )
                self.assertEqual(r_csrf_text.status, 403)

                r_cswsh = await client.get("/ws", headers={"Origin": "https://evil.example"})
                self.assertEqual(r_cswsh.status, 403)

                # 2) Tailscale Funnel header MUST NOT bypass PIN even if Host=localhost
                funnel_hdr = {"Tailscale-Funnel-Request": "?1"}
                r_funnel_unauth = await client.get("/api/threads", headers=funnel_hdr)
                self.assertEqual(r_funnel_unauth.status, 401)

                # 3) Remote authenticated device CANNOT call host-only RCE/management routes (403)
                r_ok_again = await client.post("/api/remote/login", json={"pin": "482915"}, headers=rem_hdr)
                self.assertEqual(r_ok_again.status, 200)
                for path, payload in (
                    ("/api/fs/open", {"path": "C:\\Windows\\notepad.exe", "action": "open"}),
                    ("/api/providers/settings", {"provider": "gemini", "custom_path": "calc.exe"}),
                    ("/api/update/config", {"repo": "evil/repo"}),
                    ("/api/update/apply", {}),
                    ("/api/bridge/rotate-token", {}),
                ):
                    r_locked = await client.post(path, json=payload, headers=rem_hdr)
                    self.assertEqual(r_locked.status, 403, f"Expected 403 for remote {path}, got {r_locked.status}")

                # 4) Global PIN brute-force lockout defeats spoofed CF-Connecting-IP headers
                for i_bf in range(12):
                    r_bf = await client.post(
                        "/api/remote/login",
                        json={"pin": "9999"},
                        headers={"CF-Connecting-IP": f"203.0.113.{i_bf + 1}"},
                    )
                    self.assertEqual(r_bf.status, 401)
                r_bf_locked = await client.post(
                    "/api/remote/login",
                    json={"pin": "482915"},
                    headers={"CF-Connecting-IP": "203.0.113.200"},
                )
                self.assertEqual(r_bf_locked.status, 401)
                self.assertIn("Çok fazla hatalı deneme", (await r_bf_locked.json()).get("error", ""))

                # 5) Upload path-traversal rejection + non-raster Stored XSS attachment headers
                self.assertIsNone(hub.attachment_service.get_attachment("../ai_hub.sqlite"))
                html_meta = hub.attachment_service.save_upload("evil.html", b"<script>alert(1)</script>")
                r_html = await client.get(f"/api/uploads/{html_meta['id']}/file")
                self.assertEqual(r_html.status, 200)
                self.assertIn("attachment", r_html.headers.get("Content-Disposition", "").lower())
                self.assertEqual(r_html.headers.get("X-Content-Type-Options"), "nosniff")
                self.assertEqual(r_html.headers.get("Content-Security-Policy"), "sandbox")

                # 6) Server-side thread pagination (?limit=2) & LRU Diff cache cap (<=5)
                r_page = await client.get(f"/api/threads/{tid}?limit=2")
                self.assertEqual(r_page.status, 200)
                page_data = await r_page.json()
                self.assertEqual(len(page_data["messages"]), 2)
                self.assertTrue(page_data["has_more_messages"])

                for k_lru in range(7):
                    hub.diff_service.capture_baseline(f"lru-thread-{k_lru}", str(db.db_path.parent), force=True)
                self.assertLessEqual(len(hub.diff_service._baselines), 5)

                # v1.8.0: Checkpoints (3-state safe rollback), Fork, Isolated Git Worktree & PC-Online Queue
                # 1) Checkpoint save + preview + manual-edit 409 guard + force restore
                cp_ws = db.db_path.parent / "cp_workspace"
                cp_ws.mkdir(exist_ok=True)
                f_main = cp_ws / "main.py"
                f_extra = cp_ws / "extra.py"
                f_main.write_text("print('v1')\n", encoding="utf-8")
                before_s = hub.diff_service.snapshot_single_turn(str(cp_ws))
                f_main.write_text("print('v2_ai')\n", encoding="utf-8")
                f_extra.write_text("# ai created\n", encoding="utf-8")
                after_s = hub.diff_service.snapshot_single_turn(str(cp_ws))
                cp_meta = hub.checkpoint_service.save_turn_checkpoint(
                    thread_id=tid,
                    message_id=m_target.id,
                    project_path=str(cp_ws),
                    before_snap=before_s,
                    after_snap=after_s,
                    modified_files=["main.py", "extra.py"],
                )
                self.assertIsNotNone(cp_meta)
                self.assertEqual(cp_meta["file_count"], 2)

                r_cp_prev = await client.get(f"/api/threads/{tid}/checkpoints/{m_target.id}")
                self.assertEqual(r_cp_prev.status, 200)
                self.assertEqual((await r_cp_prev.json())["conflict_count"], 0)

                # Simulate user manual edit -> restore without force MUST return 409!
                f_main.write_text("print('v3_manual')\n", encoding="utf-8")
                r_cp_conflict = await client.post(f"/api/threads/{tid}/checkpoints/{m_target.id}/restore", json={"force": False})
                self.assertEqual(r_cp_conflict.status, 409)
                self.assertTrue((await r_cp_conflict.json())["needs_force"])

                # Force restore reverts main.py to v1 and deletes AI-created extra.py
                r_cp_ok = await client.post(f"/api/threads/{tid}/checkpoints/{m_target.id}/restore", json={"force": True})
                self.assertEqual(r_cp_ok.status, 200)
                self.assertEqual(f_main.read_text(encoding="utf-8"), "print('v1')\n")
                self.assertFalse(f_extra.exists())

                # 2) Conversation Fork (POST /api/threads/{id}/fork)
                existing_for_fork = db.list_messages(tid)
                second_seq = existing_for_fork[1].seq
                r_fork = await client.post(f"/api/threads/{tid}/fork", json={"upto_seq": second_seq, "title": "Deneme Dalı"})
                self.assertEqual(r_fork.status, 201)
                fork_tid = (await r_fork.json())["thread"]["id"]
                self.assertNotEqual(fork_tid, tid)
                fork_msgs = db.list_messages(fork_tid)
                self.assertEqual(len(fork_msgs), 2)

                # 3) "PC Açılınca Çalıştır" offline Agent queue (trigger_type="on_pc_online")
                r_pc_sched = await client.post(
                    f"/api/threads/{tid}/schedules",
                    json={"content": "PC açılınca MATLAB testini çalıştır", "provider": "codex", "mode": "agent", "trigger_type": "on_pc_online"},
                )
                self.assertEqual(r_pc_sched.status, 201)
                pc_task = (await r_pc_sched.json())["task"]
                self.assertEqual(pc_task["trigger_type"], "on_pc_online")
                await client.delete(f"/api/schedules/{pc_task['id']}")

                # 4) Isolated Git Worktree create -> edit -> merge -> remove (if git installed)
                import subprocess as _sp
                if _sp.run(["git", "--version"], capture_output=True).returncode == 0:
                    git_repo = db.db_path.parent / "wt_repo"
                    git_repo.mkdir(exist_ok=True)
                    _sp.run(["git", "init"], cwd=str(git_repo), check=True, capture_output=True)
                    _sp.run(["git", "config", "user.email", "test@relay.local"], cwd=str(git_repo), check=True, capture_output=True)
                    _sp.run(["git", "config", "user.name", "RelayTest"], cwd=str(git_repo), check=True, capture_output=True)
                    (git_repo / "README.md").write_text("# Test\n", encoding="utf-8")
                    _sp.run(["git", "add", "-A"], cwd=str(git_repo), check=True, capture_output=True)
                    _sp.run(["git", "commit", "-m", "init"], cwd=str(git_repo), check=True, capture_output=True)

                    t_wt = await (await client.post("/api/threads", json={"title": "WT Test", "mode": "agent", "project_path": str(git_repo)})).json()
                    t_wt_id = t_wt["thread"]["id"]
                    r_wt_c = await client.post(f"/api/threads/{t_wt_id}/worktree", json={"label": "feat-x"})
                    self.assertEqual(r_wt_c.status, 201)
                    wt_data = await r_wt_c.json()
                    wt_path = Path(wt_data["worktree_path"])
                    self.assertTrue(wt_path.is_dir())
                    (wt_path / "feature.txt").write_text("from worktree\n", encoding="utf-8")

                    r_wt_m = await client.post(f"/api/threads/{t_wt_id}/worktree/merge", json={})
                    self.assertEqual(r_wt_m.status, 200)
                    self.assertTrue((git_repo / "feature.txt").is_file())

                    r_wt_rm = await client.post(f"/api/threads/{t_wt_id}/worktree/remove", json={"force": False})
                    self.assertEqual(r_wt_rm.status, 200)
                    self.assertFalse(wt_path.exists())

                # 5) v1.8.6: Relative path traversal in /api/fs/open must be blocked (404)
                r_trav = await client.post(
                    "/api/fs/open",
                    json={"path": "../../../Windows/System32/cmd.exe", "action": "reveal", "project_path": "C:/Windows/System32"},
                )
                self.assertEqual(r_trav.status, 404)


class TestAuditRemediationV186(unittest.TestCase):
    def test_handoff_mega_messages_respect_budget(self) -> None:
        from server.types import Message, Thread

        th = Thread(
            id="t-mega",
            title="Mega",
            mode="chat",
            project_path=None,
            active_provider="codex",
            handoff_strategy="auto",
        )
        # 4 huge messages (200K chars each = 800K > 480K)
        msgs = [
            Message(id=f"m{i}", thread_id="t-mega", seq=i + 1, role="assistant", provider="gemini", content="A" * 200_000)
            for i in range(4)
        ]
        res = build_handoff_prompt(th, msgs, "Özetle", "codex", None)
        self.assertEqual(res.strategy_used, "smart")
        # Only latest 1 mega-message fits inside 360K budget (never 3*200K=600K overflow!)
        self.assertIn("Son 1 Mesaj (Eksiksiz Tam Metin)", res.final_prompt)

    def test_stale_claude_live_snapshot_rejected(self) -> None:
        import json as _json
        import time as _time
        from server.services.quota_service import QuotaService

        with tempfile.TemporaryDirectory() as td:
            snap = Path(td) / "claude_quota_live.json"
            # 10 hours old -> stale (> 6h)
            snap.write_text(
                _json.dumps({
                    "updated_at": _time.time() - 36000,
                    "five_hour": {"utilization": 0.2, "resetsAt": int(_time.time()) + 3600},
                }),
                encoding="utf-8",
            )
            self.assertIsNone(QuotaService._read_claude_live_snapshot(snap_path=snap))
            # Fresh (10 sec old) -> accepted
            snap.write_text(
                _json.dumps({
                    "updated_at": _time.time() - 10,
                    "five_hour": {"utilization": 0.2, "resetsAt": int(_time.time()) + 3600},
                }),
                encoding="utf-8",
            )
            fresh = QuotaService._read_claude_live_snapshot(snap_path=snap)
            self.assertIsNotNone(fresh)
            assert fresh is not None
            self.assertEqual(fresh["hourly"]["remaining_percent"], 80)

    def test_ask_ai_recursion_guard_and_intermixed_args(self) -> None:
        import os as _os
        import subprocess as _sp

        script = Path(__file__).resolve().parent.parent / "server" / "scripts" / "ask_ai.py"
        env = _os.environ.copy()
        env["RELAY_CONSULT_DEPTH"] = "1"
        p = _sp.run(
            ["python", str(script), "opus", "--effort", "low", "Merhaba"],
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(p.returncode, 3)


class TestPaket1CriticalReliabilityV189(unittest.IsolatedAsyncioTestCase):
    """Regression tests for Paket 1 (Opus Audit K1, K2, K3, Y10)."""

    async def test_k3_ai_compact_uses_chosen_model_and_reports_fallback_errors(self) -> None:
        from types import SimpleNamespace
        from server.app import HUB_KEY

        with tempfile.TemporaryDirectory() as td:
            db = HubDatabase(db_path=Path(td) / "hub.sqlite")
            app = create_app(db=db)
            hub = app[HUB_KEY]
            th = db.create_thread(title="Compact Test", mode="chat", active_provider="codex")
            db.add_message(th.id, "user", "Soru 1: LNA frekansı 2.45 GHz")
            db.add_message(th.id, "assistant", "Cevap 1: BFU730F transistör seçildi.", provider="codex")

            seen_models: list[str | None] = []

            class _FakeCompactAdapter:
                def resolve_binary(self) -> str:
                    return "fake-codex"

                async def run_turn(self, **kwargs):
                    seen_models.append(kwargs.get("model"))
                    return SimpleNamespace(
                        provider="codex",
                        text="### 1) Güncel Aktif Konu\nBFU730F 2.45 GHz LNA özeti.",
                        session_id=None,
                    )

            hub.adapters["codex"] = _FakeCompactAdapter()  # type: ignore[assignment]
            res = await hub.compact_thread(
                th.id, provider="codex", use_ai=True, model="gpt-6.3-astra"
            )
            self.assertTrue(res["compacted"])
            self.assertEqual(seen_models, ["gpt-6.3-astra"])
            self.assertIn("BFU730F 2.45 GHz LNA özeti", res["summary"])
            self.assertIsNone(res["meta"]["fallback_reason"])
            self.assertIn("ChatGPT • gpt-6.3-astra", res["meta"]["engine"])

            # Now simulate AI error -> must NOT swallow silently; must record fallback_reason
            db.add_message(th.id, "user", "Soru 2: S11 hedefi -12 dB")

            class _FailingCompactAdapter:
                def resolve_binary(self) -> str:
                    return "fake-codex"

                async def run_turn(self, **kwargs):
                    raise RuntimeError("kota doldu")

            hub.adapters["codex"] = _FailingCompactAdapter()  # type: ignore[assignment]
            res_err = await hub.compact_thread(th.id, provider="codex", use_ai=True, model="gpt-6.3-astra")
            self.assertTrue(res_err["compacted"])
            self.assertIsNotNone(res_err["meta"]["fallback_reason"])
            self.assertIn("kota doldu", res_err["meta"]["fallback_reason"])

            # Also test AdapterRunResult with error set AND non-empty error/partial text (never accepted as valid summary!)
            db.add_message(th.id, "user", "Soru 3: Bias noktası")

            class _ErrorResultCompactAdapter:
                def resolve_binary(self) -> str:
                    return "fake-codex"

                async def run_turn(self, **kwargs):
                    return SimpleNamespace(
                        provider="codex",
                        text="CLI rate limit error partial text",
                        error="429 Too Many Requests",
                        exit_code=1,
                        cancelled=False,
                        session_id=None,
                    )

            hub.adapters["codex"] = _ErrorResultCompactAdapter()  # type: ignore[assignment]
            res_adapter_err = await hub.compact_thread(th.id, provider="codex", use_ai=True, model="gpt-6.3-astra")
            self.assertTrue(res_adapter_err["compacted"])
            self.assertNotIn("CLI rate limit error partial text", res_adapter_err["summary"])
            self.assertIn("429 Too Many Requests", res_adapter_err["meta"]["fallback_reason"] or "")

    async def test_y10_concurrent_turn_blocked_while_compacting(self) -> None:
        import asyncio
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer
        from server.app import HUB_KEY

        with tempfile.TemporaryDirectory() as td:
            db = HubDatabase(db_path=Path(td) / "hub.sqlite")
            app = create_app(db=db)
            hub = app[HUB_KEY]
            th = db.create_thread(title="Compact Lock", mode="chat", active_provider="codex")
            db.add_message(th.id, "user", "Mesaj 1")
            hub.compacting_threads.add(th.id)
            try:
                self.assertTrue(hub.is_thread_busy(th.id))
                with self.assertRaises(web.HTTPConflict):
                    await hub.execute_turn(thread_id=th.id, user_content="Yeni mesaj", provider="codex")
                with self.assertRaises(web.HTTPConflict):
                    await hub.compact_thread(th.id, provider="codex", use_ai=False)
                async with TestClient(TestServer(app)) as client:
                    r_un = await client.post(f"/api/threads/{th.id}/uncompact", headers={"X-Relay-Client": "1"})
                    self.assertEqual(r_un.status, 409)
            finally:
                hub.compacting_threads.discard(th.id)

            # Multi-send preparation race: active_runs must be reserved BEFORE first await
            import server.core.multi_runner as _mr

            loop = asyncio.get_running_loop()
            reached_await = asyncio.Event()
            orig_build = _mr.build_attachment_prompt_block

            def _slow_build(*args, **kwargs):
                loop.call_soon_threadsafe(reached_await.set)
                import time as _t
                _t.sleep(0.15)
                return orig_build(*args, **kwargs)

            _mr.build_attachment_prompt_block = _slow_build  # type: ignore[assignment]
            try:
                hub.adapters["codex"] = type("_Fast", (), {"resolve_binary": lambda s: "x", "get_model_catalog": lambda s: {"models": [{"id": "gpt-6.3-astra", "efforts": []}], "default_model": "gpt-6.3-astra"}, "run_turn": lambda s, **kw: asyncio.sleep(0, result=type("R", (), {"text": "ok", "error": None, "exit_code": 0, "cancelled": False, "session_id": None, "modified_files": [], "tool_events": [], "usage": None})())})()  # type: ignore[assignment]
                hub.adapters["claude"] = type("_FastC", (), {"resolve_binary": lambda s: "x", "get_model_catalog": lambda s: {"models": [{"id": "claude-sonnet-5-6", "efforts": []}], "default_model": "claude-sonnet-5-6"}, "run_turn": lambda s, **kw: asyncio.sleep(0, result=type("R", (), {"text": "ok", "error": None, "exit_code": 0, "cancelled": False, "session_id": None, "modified_files": [], "tool_events": [], "usage": None})())})()  # type: ignore[assignment]
                t_multi = asyncio.create_task(
                    hub.execute_multi_turn(
                        thread_id=th.id,
                        user_content="Test",
                        providers=["codex", "claude"],
                    )
                )
                await asyncio.wait_for(reached_await.wait(), timeout=2.0)
                self.assertTrue(hub.is_thread_busy(th.id))
                with self.assertRaises(web.HTTPConflict):
                    await hub.compact_thread(th.id, provider="codex", use_ai=False)
                await t_multi
                await asyncio.sleep(0.05)
            finally:
                _mr.build_attachment_prompt_block = orig_build  # type: ignore[assignment]

    def test_k1_checkpoint_case_and_double_slash_path_never_deletes_existing(self) -> None:
        from server.services.checkpoint_service import CheckpointService
        from server.services.diff_service import WorkspaceDiffService

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "proj"
            (root / "src").mkdir(parents=True)
            app_p = root / "src" / "app.py"
            app_p.write_text("v = 1\n", encoding="utf-8")

            diff_svc = WorkspaceDiffService()
            cp_svc = CheckpointService(Path(td) / "data")
            before_snap = diff_svc.snapshot_single_turn(str(root))
            app_p.write_text("v = 2\n", encoding="utf-8")
            after_snap = diff_svc.snapshot_single_turn(str(root))

            cp = cp_svc.save_turn_checkpoint(
                thread_id="thread_case_test",
                message_id="msg_case_test",
                project_path=str(root),
                before_snap=before_snap,
                after_snap=after_snap,
                modified_files=["Src//./App.py"],
            )
            self.assertIsNotNone(cp)
            res = cp_svc.restore_checkpoint("thread_case_test", "msg_case_test", force=True)
            self.assertTrue(res["restored"])
            self.assertTrue(app_p.exists())
            self.assertEqual(app_p.read_text(encoding="utf-8"), "v = 1\n")
            self.assertEqual(res["deleted_files"], [])

    def test_k1_checkpoint_never_deletes_preexisting_binary_large_or_ignored_and_preserves_dotfiles(self) -> None:
        from server.services.checkpoint_service import CheckpointService
        from server.services.diff_service import WorkspaceDiffService

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "proj"
            root.mkdir()
            (root / "build").mkdir()

            # Pre-existing files: binary PDF, >384KB text, ignored build file, dotfile .env, non-UTF-8 file
            pdf_p = root / "report.pdf"
            pdf_p.write_bytes(b"%PDF-1.4\x00binary-original")
            big_p = root / "big.txt"
            big_p.write_bytes(b"X" * (420 * 1024))
            bld_p = root / "build" / "bundle.js"
            bld_p.write_text("console.log('orig');\n", encoding="utf-8")
            env_p = root / ".env"
            env_p.write_text("SECRET=v1\n", encoding="utf-8")
            latin_p = root / "latin1.txt"
            latin_orig = "Türkçe ISO-8859-9: \xfd\xfe\xf0\n".encode("latin-1")
            latin_p.write_bytes(latin_orig)

            diff_svc = WorkspaceDiffService()
            cp_svc = CheckpointService(Path(td) / "data")
            before_snap = diff_svc.snapshot_single_turn(str(root))

            # Simulate AI modifying all of them + creating a brand new file
            pdf_p.write_bytes(b"%PDF-1.4\x00binary-modified")
            big_p.write_bytes(b"Y" * (420 * 1024))
            bld_p.write_text("console.log('ai');\n", encoding="utf-8")
            env_p.write_text("SECRET=v2_ai\n", encoding="utf-8")
            latin_p.write_bytes(b"ai_overwrote")
            created_p = root / "ai_created.py"
            created_p.write_text("print('new')\n", encoding="utf-8")

            after_snap = diff_svc.snapshot_single_turn(str(root))
            cp = cp_svc.save_turn_checkpoint(
                thread_id="thread_k1_test",
                message_id="msg_k1_test",
                project_path=str(root),
                before_snap=before_snap,
                after_snap=after_snap,
                modified_files=[
                    "report.pdf",
                    "big.txt",
                    "build/bundle.js",
                    "./.env",
                    "latin1.txt",
                    "ai_created.py",
                ],
            )
            self.assertIsNotNone(cp)

            preview = cp_svc.preview_restore("thread_k1_test", "msg_k1_test")
            assert preview is not None
            actions = {item["rel_path"]: item["action"] for item in preview["files"]}
            self.assertEqual(actions["report.pdf"], "skip_uncaptured")
            self.assertEqual(actions["big.txt"], "skip_uncaptured")
            self.assertEqual(actions["build/bundle.js"], "skip_uncaptured")
            self.assertEqual(actions[".env"], "restore")
            self.assertEqual(actions["latin1.txt"], "restore")
            self.assertEqual(actions["ai_created.py"], "delete_created")

            restored = cp_svc.restore_checkpoint("thread_k1_test", "msg_k1_test", force=True)
            self.assertTrue(restored["restored"])
            # Pre-existing uncaptured files MUST STILL EXIST (never deleted!)
            self.assertTrue(pdf_p.exists())
            self.assertTrue(big_p.exists())
            self.assertTrue(bld_p.exists())
            self.assertIn("report.pdf", restored["skipped_files"])
            self.assertIn("big.txt", restored["skipped_files"])
            self.assertIn("build/bundle.js", restored["skipped_files"])
            # Dotfile and non-UTF-8 file restored with EXACT original bytes
            self.assertEqual(env_p.read_text(encoding="utf-8"), "SECRET=v1\n")
            self.assertEqual(latin_p.read_bytes(), latin_orig)
            # Truly AI-created file deleted
            self.assertFalse(created_p.exists())

    async def test_k2_csp_header_and_no_new_function_in_client(self) -> None:
        from aiohttp.test_utils import TestClient, TestServer
        from server.app import HUB_KEY

        with tempfile.TemporaryDirectory() as td:
            db = HubDatabase(db_path=Path(td) / "hub.sqlite")
            app = create_app(db=db)
            async with TestClient(TestServer(app)) as client:
                r = await client.get("/")
                self.assertEqual(r.status, 200)
                csp = r.headers.get("Content-Security-Policy", "")
                self.assertIn("default-src 'self'", csp)
                self.assertIn("object-src 'none'", csp)
                self.assertIn("form-action 'self'", csp)
                self.assertNotIn("unsafe-eval", csp)
                self.assertEqual(r.headers.get("X-Content-Type-Options"), "nosniff")

                # Preview sandbox route has its own opaque sandbox CSP
                r_sb = await client.get("/api/preview/sandbox")
                self.assertEqual(r_sb.status, 200)
                self.assertIn("sandbox allow-scripts", r_sb.headers.get("Content-Security-Policy", ""))

                # PIN login page (simulated remote proxy header) MUST have CSP with nonce and MUST NOT leak X-Relay-Script-Nonce
                app[HUB_KEY].remote_auth.set_pin("123456")
                app[HUB_KEY].remote_auth.set_enabled(True)
                r_pin = await client.get("/", headers={"X-Forwarded-For": "8.8.8.8"})
                self.assertEqual(r_pin.status, 200)
                pin_csp = r_pin.headers.get("Content-Security-Policy", "")
                self.assertIn("'nonce-", pin_csp)
                self.assertNotIn("X-Relay-Script-Nonce", r_pin.headers)
                self.assertEqual(r_pin.headers.get("X-Content-Type-Options"), "nosniff")

        client_js = Path(__file__).resolve().parent.parent / "client" / "js"
        for fname in ("dil_renderer.js", "markdown.js"):
            src = (client_js / fname).read_text(encoding="utf-8")
            self.assertNotIn("new Function(", src, f"{fname} must not call new Function(")


class TestPaket2ProvidersAutopilotV190(unittest.IsolatedAsyncioTestCase):
    """Regression tests for Paket 2 (Opus Audit Y1-Y7, Y11)."""

    async def test_y1_gemini_ask_policy_keeps_sandbox_on_large_prompt(self) -> None:
        from server.providers.gemini_adapter import GeminiCLIAdapter

        adapter = GeminiCLIAdapter()
        captured_cmds: list[list[str]] = []

        adapter.resolve_binary_with_flavor = lambda: ("agy.exe", "agy")  # type: ignore[method-assign]

        async def _fake_spawn(*, run_id, cmd, cwd, stdin_text, on_stdout_line):
            captured_cmds.append(list(cmd))
            return 0, "", False

        adapter._spawn_and_stream_lines = _fake_spawn  # type: ignore[method-assign]

        async def _noop(_ev):
            pass

        with tempfile.TemporaryDirectory() as td:
            res = await adapter.run_turn(
                run_id="r-y1",
                prompt="X" * 30_000,
                cwd=td,
                mode="agent",
                resume_session_id=None,
                on_event=_noop,
                approval_policy="ask",
            )
            self.assertEqual(res.exit_code, 0)
            self.assertEqual(len(captured_cmds), 1)
            self.assertIn("--sandbox", captured_cmds[0])
            self.assertNotIn("--mode", captured_cmds[0])

    async def test_y2_expired_resume_retry_preserves_approval_memory_and_consult(self) -> None:
        import asyncio
        from server.app import HUB_KEY
        from server.providers.base import AdapterRunResult

        with tempfile.TemporaryDirectory() as td:
            db = HubDatabase(db_path=Path(td) / "hub.sqlite")
            app = create_app(db=db)
            hub = app[HUB_KEY]
            db.add_memory("Kullanıcı RF mühendisliği çalışıyor.", scope="global", category="fact")
            th = db.create_thread(title="Y2 Retry", mode="agent", project_path=td, active_provider="claude")
            db.add_message(th.id, "user", "İlk mesaj")
            db.add_message(th.id, "assistant", "İlk yanıt", provider="claude")
            db.upsert_provider_session(th.id, "claude", "expired-sess-123", last_synced_seq=2)

            seen_prompts: list[str] = []

            class _RetryAdapter:
                def resolve_binary(self) -> str:
                    return "claude.exe"

                def get_model_catalog(self):
                    return {"models": [{"id": "claude-sonnet-5-6", "efforts": []}], "default_model": "claude-sonnet-5-6"}

                async def run_turn(self, **kwargs):
                    seen_prompts.append(kwargs["prompt"])
                    if kwargs.get("resume_session_id"):
                        return AdapterRunResult(text="", exit_code=1, error="session expired")
                    return AdapterRunResult(text="Yeniden deneme başarılı", exit_code=0, native_session_id="new-sess")

            hub.adapters["claude"] = _RetryAdapter()  # type: ignore[assignment]
            loop = asyncio.get_running_loop()
            done_fut = loop.create_future()
            await hub.execute_turn(
                thread_id=th.id,
                user_content="Dosyayı incele",
                provider="claude",
                mode="agent",
                project_path=td,
                approval_policy="ask",
                done_future=done_fut,
            )
            res = await asyncio.wait_for(done_fut, timeout=5.0)
            self.assertTrue(res["ok"])
            self.assertEqual(len(seen_prompts), 2)
            retried = seen_prompts[1]
            self.assertIn("<onay_politikasi>", retried)
            self.assertIn("<relay_ai_consult>", retried)
            self.assertIn("RF mühendisliği", retried)

    def test_y3_y4_codex_ask_sandbox_and_cancel_crash_never_success(self) -> None:
        src = (Path(__file__).resolve().parent.parent / "server" / "providers" / "codex_adapter.py").read_text(encoding="utf-8")
        self.assertIn('sandbox_mode = "read-only"', src)
        self.assertIn('rpc_approval_policy = "untrusted"', src)
        self.assertIn("rc = 1 if (error_msg is not None or cancelled) else 0", src)
        self.assertIn("turn_completed = False", src)

    async def test_y5_y6_y7_autopilot_cancel_pause_resume_and_failed_phase(self) -> None:
        from server.app import HUB_KEY

        with tempfile.TemporaryDirectory() as td:
            db = HubDatabase(db_path=Path(td) / "hub.sqlite")
            app = create_app(db=db)
            hub = app[HUB_KEY]
            th = db.create_thread(title="AP Y5-Y7", mode="agent", project_path=td, active_provider="codex")
            plan = db.create_autopilot_plan(
                thread_id=th.id,
                goal="Test plan",
                phases=[
                    {"index": 1, "title": "Faz 1", "description": "desc", "provider": "codex", "model": "gpt-6.3-astra", "status": "failed"},
                ],
                provider_order=["codex"],
                quota_threshold=10,
                approval_policy="auto",
            )
            assert plan is not None

            # Y7: Pause then Resume while plan is still in active_autopilots MUST clear ctrl["paused"]
            ctrl = {"paused": True, "cancelled": False, "skip_requested": False}
            hub.active_autopilots[plan["id"]] = ctrl
            resumed = await hub.start_autopilot_plan(plan["id"])
            self.assertFalse(ctrl["paused"])
            self.assertEqual(resumed["status"], "running")
            hub.active_autopilots.pop(plan["id"], None)

            # Y6: Resuming a paused plan with a failed phase re-queues failed -> pending
            db.update_autopilot_plan(plan["id"], status="paused")
            # Prevent actual background loop execution by stubbing _run_autopilot_loop
            async def _noop_loop(_pid, _c):
                hub.active_autopilots.pop(_pid, None)

            hub._run_autopilot_loop = _noop_loop  # type: ignore[method-assign]
            restarted = await hub.start_autopilot_plan(plan["id"])
            self.assertEqual(restarted["phases"][0]["status"], "pending")

    def test_y11_claude_auth_cache_preserves_state_on_timeout(self) -> None:
        import subprocess as _sp
        from server.providers.claude_adapter import ClaudeCLIAdapter

        adapter = ClaudeCLIAdapter()
        adapter._has_local_claude_credentials = lambda: False  # type: ignore[method-assign]
        adapter._auth_cache = (0.0, "claude.exe", True)  # expired cache with True

        orig_run = _sp.run

        def _timeout_run(*args, **kwargs):
            raise _sp.TimeoutExpired(cmd="claude", timeout=3)

        _sp.run = _timeout_run  # type: ignore[assignment]
        try:
            self.assertTrue(adapter._is_direct_claude_logged_in("claude.exe"))
        finally:
            _sp.run = orig_run  # type: ignore[assignment]

    async def test_early_cancel_and_pending_approval_unblock_and_partial_error(self) -> None:
        import asyncio
        from server.app import HUB_KEY
        from server.providers.base import AdapterRunResult
        from server.providers.gemini_adapter import GeminiCLIAdapter

        # 1) Early cancel before spawn returns cancelled=True immediately without spawning
        g = GeminiCLIAdapter()
        g.cancel_run("pre-cancelled-run")
        rc, _err, cancelled = await g._spawn_and_stream_lines(
            run_id="pre-cancelled-run",
            cmd=["python", "-c", "print('should never run')"],
            cwd=str(Path(__file__).resolve().parent),
            stdin_text=None,
            on_stdout_line=lambda _l: asyncio.sleep(0),
        )
        self.assertTrue(cancelled)
        self.assertEqual(rc, 1)
        self.assertNotIn("pre-cancelled-run", g._cancelled_runs)

        # 2) Pending approval is immediately declined when cancel_thread_run is called
        with tempfile.TemporaryDirectory() as td:
            db = HubDatabase(db_path=Path(td) / "hub.sqlite")
            app = create_app(db=db)
            hub = app[HUB_KEY]
            th = db.create_thread(title="Cancel Approval", mode="agent", project_path=td, active_provider="codex")
            loop = asyncio.get_running_loop()
            fut = loop.create_future()
            hub.pending_approvals["ap-1"] = fut
            hub._thread_approvals[th.id] = {"ap-1"}
            hub.active_runs[th.id] = {"run_id": "r-ap", "provider": "codex"}
            hub.cancel_thread_run(th.id)
            self.assertTrue(fut.done())
            self.assertEqual(fut.result(), "decline")

            # 3) Partial response with error MUST append warning marker
            class _PartialErrAdapter:
                label = "Codex"

                def resolve_binary(self) -> str:
                    return "codex.exe"

                def get_model_catalog(self):
                    return {"models": [{"id": "gpt-6.3-astra", "efforts": []}], "default_model": "gpt-6.3-astra"}

                async def run_turn(self, **kwargs):
                    return AdapterRunResult(
                        text="İlk kısım yazıldı",
                        exit_code=1,
                        error="bağlantı koptu",
                        cancelled=False,
                    )

            hub.active_runs.pop(th.id, None)
            hub.adapters["codex"] = _PartialErrAdapter()  # type: ignore[assignment]
            done_f = loop.create_future()
            await hub.execute_turn(
                thread_id=th.id,
                user_content="Analiz et",
                provider="codex",
                done_future=done_f,
            )
            res = await asyncio.wait_for(done_f, timeout=5.0)
            self.assertFalse(res["ok"])
            self.assertIn("İlk kısım yazıldı", res["text"])
            self.assertIn("Yanıt yarım kaldı", res["text"])
            self.assertIn("bağlantı koptu", res["text"])

    async def test_unc_path_blocked_in_fs_open(self) -> None:
        from aiohttp.test_utils import TestClient, TestServer

        with tempfile.TemporaryDirectory() as td:
            db = HubDatabase(db_path=Path(td) / "hub.sqlite")
            app = create_app(db=db)
            async with TestClient(TestServer(app)) as client:
                for unc in (r"\\evil-server\share\run.bat", r"/\evil-server\share\a.pdf", "//evil-server/share/a.pdf"):
                    r = await client.post(
                        "/api/fs/open",
                        json={"path": unc, "action": "open"},
                        headers={"X-Relay-Client": "1"},
                    )
                    self.assertEqual(r.status, 403, f"UNC path must be blocked: {unc}")

    async def test_codex_timeout_and_multi_resume_retry_and_prep_cancel(self) -> None:
        import asyncio
        from server.app import HUB_KEY
        from server.providers.base import AdapterRunResult

        # 1) Codex TimeoutError produces non-empty error and rc=1
        src_codex = (Path(__file__).resolve().parent.parent / "server" / "providers" / "codex_adapter.py").read_text(encoding="utf-8")
        self.assertIn('error_msg = str(exc).strip() or f"Codex zaman aşımı', src_codex)
        self.assertIn("rc = 1 if (error_msg is not None or cancelled) else 0", src_codex)

        # 2) Multi-Send resume retry works when resume_session_id fails
        with tempfile.TemporaryDirectory() as td:
            db = HubDatabase(db_path=Path(td) / "hub.sqlite")
            app = create_app(db=db)
            hub = app[HUB_KEY]
            th = db.create_thread(title="Multi Retry", mode="chat", active_provider="codex")
            db.add_message(th.id, "user", "Önceki soru")
            db.add_message(th.id, "assistant", "Önceki cevap", provider="codex")
            db.upsert_provider_session(th.id, "codex", "dead-codex-sess", last_synced_seq=2)

            calls: list[str | None] = []

            class _MultiRetryCodex:
                label = "Codex"

                def resolve_binary(self) -> str:
                    return "codex.exe"

                def get_model_catalog(self):
                    return {"models": [{"id": "gpt-6.3-astra", "efforts": []}], "default_model": "gpt-6.3-astra"}

                async def run_turn(self, **kwargs):
                    calls.append(kwargs.get("resume_session_id"))
                    if kwargs.get("resume_session_id"):
                        return AdapterRunResult(text="", exit_code=1, error="session expired")
                    return AdapterRunResult(text="Multi retry başarılı", exit_code=0)

            hub.adapters["codex"] = _MultiRetryCodex()  # type: ignore[assignment]
            loop = asyncio.get_running_loop()
            done_f = loop.create_future()
            await hub.execute_multi_turn(
                thread_id=th.id,
                user_content="Devam et",
                providers=["codex"],
                done_future=done_f,
            )
            res = await asyncio.wait_for(done_f, timeout=5.0)
            self.assertTrue(res["ok"])
            self.assertEqual(calls, ["dead-codex-sess", None])


class TestPaket3ReliabilityDataSafetyV191(unittest.IsolatedAsyncioTestCase):
    """Regression tests for Paket 3 (Y8 Agent Multi-Send, stream persistence, scheduler, DB, WS approvals)."""

    def test_memory_dedup_keeps_different_versions_and_numbers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = HubDatabase(db_path=Path(td) / "hub.sqlite")
            m1 = db.add_memory("Relay mevcut sürümü v1.8.7 olarak yayınlandı.", scope="global")
            m2 = db.add_memory("Relay mevcut sürümü v1.8.8 olarak yayınlandı.", scope="global")
            m3 = db.add_memory("Relay mevcut sürümü v1.8.8 olarak yayınlandı.", scope="global")
            self.assertIsNotNone(m1)
            self.assertIsNotNone(m2)
            self.assertIsNone(m3)  # exact duplicate still blocked

    def test_same_name_projects_disambiguated_by_path_on_delete(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = HubDatabase(db_path=Path(td) / "hub.sqlite")
            p1 = db.upsert_project(name="RF_Lab", path=str(Path(td) / "a"))
            p2 = db.upsert_project(name="RF_Lab", path=str(Path(td) / "b"))
            t1 = db.create_thread(title="T1", mode="agent", project_name="RF_Lab", project_path=p1.path)
            t2 = db.create_thread(title="T2", mode="agent", project_name="RF_Lab", project_path=p2.path)
            db.delete_project(p1.id)
            t1_after = db.get_thread(t1.id)
            t2_after = db.get_thread(t2.id)
            assert t1_after is not None and t2_after is not None
            self.assertIsNone(t1_after.project_name)
            self.assertEqual(t2_after.project_name, "RF_Lab")
            self.assertEqual(t2_after.project_path, p2.path)

            # Unique-name project delete MUST detach both worktree-path and pathless archive threads!
            p_uniq = db.upsert_project(name="TekProje", path=str(Path(td) / "main"))
            t_wt = db.create_thread(title="WT", mode="agent", project_name="TekProje", project_path=str(Path(td) / "worktree"))
            t_arch = db.create_thread(title="Arch", mode="chat", project_name="TekProje", project_path=None)
            db.delete_project(p_uniq.id)
            self.assertIsNone(db.get_thread(t_wt.id).project_name)  # type: ignore[union-attr]
            self.assertIsNone(db.get_thread(t_arch.id).project_name)  # type: ignore[union-attr]

    async def test_expired_approval_returns_410_and_scheduler_requeues_409(self) -> None:
        from aiohttp.test_utils import TestClient, TestServer
        from server.app import HUB_KEY

        with tempfile.TemporaryDirectory() as td:
            db = HubDatabase(db_path=Path(td) / "hub.sqlite")
            app = create_app(db=db)
            hub = app[HUB_KEY]
            async with TestClient(TestServer(app)) as client:
                r = await client.post(
                    "/api/approvals/nonexistent-id",
                    json={"decision": "accept"},
                    headers={"X-Relay-Client": "1"},
                )
                self.assertEqual(r.status, 410)
                body = await r.json()
                self.assertTrue(body.get("expired"))

            # Scheduler 409 conflict re-queues task to pending instead of failed
            th = db.create_thread(title="Sched 409", mode="chat", active_provider="codex")
            task = db.create_scheduled_task(
                thread_id=th.id,
                content="Zamanlı iş",
                provider="codex",
                scheduled_for=0,
            )
            hub.active_runs[th.id] = {"run_id": "busy", "provider": "codex"}
            await hub._fire_scheduled_task(task)
            hub.active_runs.pop(th.id, None)
            after_tasks = db.list_scheduled_tasks(thread_id=th.id)
            self.assertEqual(after_tasks[0]["status"], "pending")

    async def test_y8_agent_multi_send_runs_sequentially_and_preserves_partial_on_crash(self) -> None:
        import asyncio
        from server.app import HUB_KEY
        from server.providers.base import AdapterRunResult

        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "ws"
            proj.mkdir()
            (proj / "app.py").write_text("x = 0\n", encoding="utf-8")

            db = HubDatabase(db_path=Path(td) / "hub.sqlite")
            app = create_app(db=db)
            hub = app[HUB_KEY]
            th = db.create_thread(title="Agent Multi", mode="agent", project_path=str(proj), active_provider="codex")

            in_flight = 0
            max_concurrent = 0

            class _SeqAdapter:
                def __init__(self, name: str) -> None:
                    self.label = name

                def resolve_binary(self) -> str:
                    return f"{self.label}.exe"

                def get_model_catalog(self):
                    return {"models": [{"id": "m1", "efforts": []}], "default_model": "m1"}

                async def run_turn(self, **kwargs):
                    nonlocal in_flight, max_concurrent
                    in_flight += 1
                    max_concurrent = max(max_concurrent, in_flight)
                    await asyncio.sleep(0.05)
                    (proj / "app.py").write_text(f"x = '{self.label}'\n", encoding="utf-8")
                    in_flight -= 1
                    return AdapterRunResult(text=f"{self.label} done", exit_code=0, modified_files=["app.py"])

            hub.adapters["codex"] = _SeqAdapter("codex")  # type: ignore[assignment]
            hub.adapters["claude"] = _SeqAdapter("claude")  # type: ignore[assignment]
            loop = asyncio.get_running_loop()
            done_f = loop.create_future()
            await hub.execute_multi_turn(
                thread_id=th.id,
                user_content="Düzenle",
                providers=["codex", "claude"],
                mode="agent",
                project_path=str(proj),
                done_future=done_f,
            )
            res = await asyncio.wait_for(done_f, timeout=5.0)
            self.assertTrue(res["ok"])
            self.assertEqual(max_concurrent, 1)  # Strictly sequential in Agent mode!
            # Verify each provider's assistant message got a real checkpoint!
            msgs_after = [m for m in db.list_messages(th.id) if m.role == "assistant"]
            self.assertEqual(len(msgs_after), 2)
            for am in msgs_after:
                self.assertIn("checkpoint", am.handoff_meta or {})
                cp_data = hub.checkpoint_service.load_checkpoint(th.id, am.id)
                self.assertIsNotNone(cp_data)

            # Sequential Agent Multi-Send cancel during first provider leaves ZERO blank messages!
            th_c = db.create_thread(title="Agent Multi Cancel", mode="agent", project_path=str(proj), active_provider="codex")

            class _CancelFirstAdapter:
                label = "Codex"

                def resolve_binary(self) -> str:
                    return "codex.exe"

                def get_model_catalog(self):
                    return {"models": [{"id": "m1", "efforts": []}], "default_model": "m1"}

                async def run_turn(self, **kwargs):
                    hub.cancel_thread_run(th_c.id)
                    return AdapterRunResult(text="Birinci yarıda", exit_code=1, cancelled=True)

            hub.adapters["codex"] = _CancelFirstAdapter()  # type: ignore[assignment]
            done_c = loop.create_future()
            await hub.execute_multi_turn(
                thread_id=th_c.id,
                user_content="Düzenle",
                providers=["codex", "claude"],
                mode="agent",
                project_path=str(proj),
                done_future=done_c,
            )
            res_c = await asyncio.wait_for(done_c, timeout=5.0)
            self.assertFalse(res_c["ok"])
            self.assertTrue(res_c["cancelled"])
            for am in [m for m in db.list_messages(th_c.id) if m.role == "assistant"]:
                self.assertTrue(am.content.strip(), "Cancelled multi-send must not leave blank messages!")

            # Stream crash preserves partial text instead of overwriting
            class _CrashAfterDeltaAdapter:
                label = "Codex"

                def resolve_binary(self) -> str:
                    return "codex.exe"

                def get_model_catalog(self):
                    return {"models": [{"id": "m1", "efforts": []}], "default_model": "m1"}

                async def run_turn(self, **kwargs):
                    await kwargs["on_event"]({"type": "text_delta", "delta": "Önemli ara hesap: K=1.42"})
                    raise RuntimeError("beklenmeyen kesinti")

            th2 = db.create_thread(title="Crash Partial", mode="chat", active_provider="codex")
            hub.adapters["codex"] = _CrashAfterDeltaAdapter()  # type: ignore[assignment]
            done2 = loop.create_future()
            await hub.execute_turn(thread_id=th2.id, user_content="Hesapla", provider="codex", done_future=done2)
            r2 = await asyncio.wait_for(done2, timeout=5.0)
            self.assertFalse(r2["ok"])
            self.assertIn("Önemli ara hesap: K=1.42", r2["text"])
            self.assertIn("Beklenmeyen Sunucu Hatası", r2["text"])


class TestPaket4SecurityPdfMarkdownV192(unittest.TestCase):
    """Regression tests for Paket 4 (Y12 6-char PIN, zip-bomb/traversal guard, git -z)."""

    def test_y12_pin_requires_at_least_6_chars_and_legacy_4_digit_still_verifies(self) -> None:
        import base64 as _b64
        import hashlib as _hl
        import os as _os
        from server.services.remote_service import RemoteAuthService

        with tempfile.TemporaryDirectory() as td:
            db = HubDatabase(db_path=Path(td) / "hub.sqlite")
            auth = RemoteAuthService(db)
            with self.assertRaises(ValueError):
                auth.set_pin("1234")
            with self.assertRaises(ValueError):
                auth.set_pin("12345")
            auth.set_pin("123456")
            ok, err = auth.verify_pin("123456", client_ip="1.2.3.4")
            self.assertTrue(ok)
            self.assertIsNone(err)

            # Legacy 4-digit PIN hash already stored in DB must continue verifying
            salt = _os.urandom(16)
            dk = _hl.pbkdf2_hmac("sha256", b"4829", salt, 200_000)
            db.set_setting(
                "remote_pin_hash",
                {"salt": _b64.b64encode(salt).decode("ascii"), "hash": _b64.b64encode(dk).decode("ascii")},
            )
            ok_leg, err_leg = auth.verify_pin("4829", client_ip="1.2.3.5")
            self.assertTrue(ok_leg)
            self.assertIsNone(err_leg)

    def test_zip_extract_blocks_traversal_and_oversize_entries(self) -> None:
        import zipfile as _zf
        from server.services.attachment_service import AttachmentService

        with tempfile.TemporaryDirectory() as td:
            zpath = Path(td) / "test.zip"
            out_dir = Path(td) / "out"
            out_dir.mkdir()
            with _zf.ZipFile(zpath, "w", _zf.ZIP_DEFLATED) as z:
                z.writestr("safe.txt", "hello safe")
                z.writestr("../escape.txt", "should never escape")
                # 26 MB compressible entry (>25 MB per-file cap)
                z.writestr("bomb_26mb.txt", b"A" * (26 * 1024 * 1024))
            AttachmentService._extract_archive_to_dir(zpath, out_dir)
            self.assertTrue((out_dir / "safe.txt").is_file())
            self.assertFalse((Path(td) / "escape.txt").exists())
            self.assertFalse((out_dir / "bomb_26mb.txt").exists())

    def test_git_status_porcelain_z_handles_spaces_turkish_and_renames(self) -> None:
        import shutil as _sh
        import subprocess as _sp
        from server.services.diff_service import WorkspaceDiffService

        git_exe = _sh.which("git")
        if not git_exe:
            self.skipTest("git not installed")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "repo"
            root.mkdir()
            _sp.run([git_exe, "init"], cwd=str(root), check=True, capture_output=True)
            _sp.run([git_exe, "config", "user.email", "t@t.local"], cwd=str(root), check=True, capture_output=True)
            _sp.run([git_exe, "config", "user.name", "Tester"], cwd=str(root), check=True, capture_output=True)
            (root / "eski ad.txt").write_text("merhaba\n", encoding="utf-8")
            _sp.run([git_exe, "add", "."], cwd=str(root), check=True, capture_output=True)
            _sp.run([git_exe, "commit", "-m", "init"], cwd=str(root), check=True, capture_output=True)

            # Rename with spaces + add Turkish filename
            _sp.run([git_exe, "mv", "eski ad.txt", "yeni ad.txt"], cwd=str(root), check=True, capture_output=True)
            (root / "ğüşöçı notu.txt").write_text("içerik\n", encoding="utf-8")

            svc = WorkspaceDiffService()
            diff = svc.get_workspace_diff("tid-git-z", str(root))
            self.assertEqual(diff["engine"], "git")
            paths = {f["path"] for f in diff["files"]}
            self.assertIn("yeni ad.txt", paths)
            self.assertIn("ğüşöçı notu.txt", paths)
            self.assertNotIn("eski ad.txt", paths)


class TestPaket5MobilePreviewV193(unittest.IsolatedAsyncioTestCase):
    """Regression tests for Paket 5 (secure mobile/tablet file preview & download)."""

    async def test_mobile_thread_file_preview_enforces_boundary_and_allowlist(self) -> None:
        from aiohttp.test_utils import TestClient, TestServer
        from server.app import HUB_KEY

        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "proj"
            proj.mkdir()
            outside = Path(td) / "secret.pdf"
            outside.write_bytes(b"%PDF-1.4 outside")
            ok_pdf = proj / "ders_notu.pdf"
            ok_pdf.write_bytes(b"%PDF-1.4 inside")
            ok_svg = proj / "plot.svg"
            ok_svg.write_text("<svg></svg>", encoding="utf-8")
            deep_git = proj / ".git" / "a" / "b" / "c.txt"
            deep_git.parent.mkdir(parents=True)
            deep_git.write_text("git internal", encoding="utf-8")
            bad_env = proj / ".env"
            bad_env.write_text("SECRET=123", encoding="utf-8")
            bad_bat = proj / "run.bat"
            bad_bat.write_text("echo hi", encoding="utf-8")

            db = HubDatabase(db_path=Path(td) / "hub.sqlite")
            app = create_app(db=db)
            app[HUB_KEY].remote_auth.set_pin("654321")
            app[HUB_KEY].remote_auth.set_enabled(True)
            th = db.create_thread(title="Mobil PDF", mode="agent", project_path=str(proj), active_provider="codex")

            async with TestClient(TestServer(app)) as client:
                rem_hdr = {"X-Forwarded-For": "8.8.8.8"}

                # 0) Remote unauthenticated request -> 401; after PIN login -> 200!
                r_unauth = await client.get(f"/api/threads/{th.id}/file", params={"path": "ders_notu.pdf"}, headers=rem_hdr)
                self.assertEqual(r_unauth.status, 401)
                r_login = await client.post("/api/remote/login", json={"pin": "654321"}, headers={**rem_hdr, "X-Relay-Client": "1"})
                self.assertEqual(r_login.status, 200)

                # 1) Authorized PDF via remote auth -> 200 inline, application/pdf, NO sandbox CSP (Chrome PDF viewer!)
                r_ok = await client.get(f"/api/threads/{th.id}/file", params={"path": "ders_notu.pdf"}, headers=rem_hdr)
                self.assertEqual(r_ok.status, 200)
                self.assertEqual(r_ok.headers.get("Content-Type"), "application/pdf")
                self.assertIn("inline", r_ok.headers.get("Content-Disposition", ""))
                self.assertNotIn("sandbox", r_ok.headers.get("Content-Security-Policy", ""))
                self.assertEqual(await r_ok.read(), b"%PDF-1.4 inside")

                # 1b) SVG served as attachment + sandbox CSP (never inline same-origin script!)
                r_svg = await client.get(f"/api/threads/{th.id}/file", params={"path": "plot.svg"}, headers=rem_hdr)
                self.assertEqual(r_svg.status, 200)
                self.assertIn("attachment", r_svg.headers.get("Content-Disposition", ""))
                self.assertIn("sandbox", r_svg.headers.get("Content-Security-Policy", ""))

                # 2) Deep hidden dir .git/a/b/c.txt -> 403
                r_git = await client.get(f"/api/threads/{th.id}/file", params={"path": ".git/a/b/c.txt"}, headers=rem_hdr)
                self.assertEqual(r_git.status, 403)

                # 3) Traversal outside project_path -> 403
                r_out = await client.get(f"/api/threads/{th.id}/file", params={"path": "../secret.pdf"}, headers=rem_hdr)
                self.assertEqual(r_out.status, 403)

                # 4) Hidden dotfile .env -> 403
                r_env = await client.get(f"/api/threads/{th.id}/file", params={"path": ".env"}, headers=rem_hdr)
                self.assertEqual(r_env.status, 403)

                # 5) Executable .bat -> 403
                r_bat = await client.get(f"/api/threads/{th.id}/file", params={"path": "run.bat"}, headers=rem_hdr)
                self.assertEqual(r_bat.status, 403)

                # 6) UNC path -> 403
                r_unc = await client.get(f"/api/threads/{th.id}/file", params={"path": r"/\evil\share\a.pdf"}, headers=rem_hdr)
                self.assertEqual(r_unc.status, 403)

    async def test_claude_pro_quota_never_falls_back_to_antigravity(self) -> None:
        import json as _json
        import time as _time
        from unittest.mock import AsyncMock, patch
        from server.services.quota_service import QuotaService

        agy_fake = {
            "gemini": {"provider": "gemini", "label": "Gemini", "available": True, "hourly": None, "weekly": None},
            "claude": {"provider": "claude", "label": "Claude", "available": True, "hourly": {"remaining_percent": 100, "reset_at": None, "window_label": "5s", "disabled": False}, "weekly": None},
        }
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            # Case 1: Claude Pro credentials present -> must NOT fall back to Antigravity's claude quota
            cdir = home / ".claude"
            cdir.mkdir()
            (cdir / ".credentials.json").write_text(
                _json.dumps({"claudeAiOauth": {"accessToken": "expired-tok", "refreshToken": "ref"}}),
                encoding="utf-8",
            )
            qs = QuotaService(home_dir=home)
            with patch.object(qs, "_fetch_antigravity_quotas", AsyncMock(return_value=agy_fake)), \
                 patch.object(qs, "_fetch_claude_direct_quota", AsyncMock(return_value=None)), \
                 patch.object(qs, "_fetch_codex_quota", AsyncMock(return_value=None)):
                res = await qs.get_all_quotas(force=True)
            self.assertFalse(res["providers"]["claude"]["available"])

            # Case 2: No Claude Pro credentials -> falls back to Antigravity's claude quota
            (cdir / ".credentials.json").unlink()
            qs2 = QuotaService(home_dir=home)
            with patch.object(qs2, "_fetch_antigravity_quotas", AsyncMock(return_value=agy_fake)), \
                 patch.object(qs2, "_fetch_claude_direct_quota", AsyncMock(return_value=None)), \
                 patch.object(qs2, "_fetch_codex_quota", AsyncMock(return_value=None)):
                res2 = await qs2.get_all_quotas(force=True)
            self.assertTrue(res2["providers"]["claude"]["available"])

            # Case 3: Past reset_at in live snapshot resets remaining to 100 and clears reset_at
            snap = home / "claude_quota_live.json"
            snap.write_text(
                _json.dumps({
                    "updated_at": _time.time() - 60,
                    "five_hour": {"utilization": 0.4, "resetsAt": int(_time.time()) - 300},
                    "seven_day": {"utilization": 0.25, "resetsAt": int(_time.time()) + 86400},
                }),
                encoding="utf-8",
            )
            parsed = QuotaService._read_claude_live_snapshot(snap_path=snap)
            self.assertIsNotNone(parsed)
            assert parsed is not None
            self.assertEqual(parsed["hourly"]["remaining_percent"], 100)
            self.assertIsNone(parsed["hourly"]["reset_at"])
            self.assertEqual(parsed["weekly"]["remaining_percent"], 75)
            self.assertIsNotNone(parsed["weekly"]["reset_at"])

    def test_voice_tech_fixes_ic_and_turkish_terms(self) -> None:
        from server.services.voice_service import apply_tech_fixes, _merge_hotwords, DEFAULT_HOTWORDS

        raw = (
            "Keydons üzerinden yaptım. Decodurları Verilog A ile kontrol ediyorum. "
            "lead sonrası sonuçları alayım. Keydins'a koyup EMS simülasyonuyla koşarsak, "
            "verilokla modeleme yapalım, FLL tasarı mı? nihayi hale getirince projiyi bitirelim, "
            "blockların bir çoğu verilokta. DITR'da ve diter'ı kullanarak LSP'yi düşürdük."
        )
        fixed = apply_tech_fixes(raw)
        self.assertIn("Cadence üzerinden", fixed)
        self.assertIn("decoder'ları Verilog-A ile", fixed)
        self.assertIn("layout sonrası", fixed)
        self.assertIn("Cadence'a koyup AMS simülasyonuyla", fixed)
        self.assertIn("Verilog'la modelleme", fixed)
        self.assertIn("FLL tasarımı nihai hale getirince projeyi", fixed)
        self.assertIn("blokların birçoğu Verilog'ta", fixed)
        self.assertIn("dither'da ve dither'ı kullanarak LSB'yi", fixed)

        # Must NOT corrupt normal Turkish names, software LSP, valid decoder/decoders, non-IC questions,
        # OR Turkish words like spektrum/spektral, Verilog AMS, Verilog açık!
        safe = (
            "Cemil ile LSP server 32 bit yazdık, decoders çalışıyor, bu iyi bir tasarı mı? "
            "spektrum ve spektral analizde Verilog AMS ve Verilog açık kaldı."
        )
        self.assertEqual(apply_tech_fixes(safe), safe)
        # Standalone Turkish-inflected context word must still match ("simülasyon" -> "simülasyonlarını")
        self.assertEqual(apply_tech_fixes("EMS simülasyonlarını koştum"), "AMS simülasyonlarını koştum")

        # Turkish uppercase words (DÜZELTME, ÖDEV) must NOT be sliced into ASCII fragments (ZELTME, DEV)
        hw = _merge_hotwords(DEFAULT_HOTWORDS, "Merhaba DÜZELTME ÖDEV ELE514 TDC_Block NormalKelime")
        self.assertIn("ELE514", hw)
        self.assertIn("TDC_Block", hw)
        self.assertNotIn("Merhaba", hw)
        self.assertNotIn("ZELTME", hw)
        self.assertNotIn("DEV", hw)

        # Transient CUDA RuntimeError must fall back to CPU for that single request, emit warning, and keep _device='cuda'
        from unittest.mock import patch, MagicMock
        import numpy as _np
        from server.services.voice_service import VoiceService

        with tempfile.TemporaryDirectory() as td_cuda:
            vs = VoiceService(prewarm=False, data_dir=td_cuda)
            vs._model = MagicMock(name="cuda_model")
            vs._device = "cuda"
            vs._compute_type = "float16"
            fake_cpu = MagicMock(name="cpu_model")
            fake_seg = MagicMock(text="Cadence DCO testi")
            fake_info = MagicMock(language="tr")

            def _fake_run(model, audio_np, lang_arg, prompt, hotwords=None, device_hint=None):
                if model is vs._model:
                    raise RuntimeError("CUDA out of memory")
                return [fake_seg.text], fake_info

            with patch.object(vs, "_decode_audio_to_16k_mono", return_value=_np.zeros(1600, dtype=_np.float32)), \
                 patch.object(vs, "_load_cpu_fallback_unlocked", return_value=fake_cpu), \
                 patch.object(vs, "_run_transcribe", side_effect=_fake_run):
                out = vs._transcribe_sync(b"fake-audio", suffix=".webm", language="tr")
            self.assertEqual(out["text"], "Cadence DCO testi")
            self.assertEqual(out["device"], "cpu")
            self.assertIn("warning", out)
            self.assertEqual(vs._device, "cuda")

    def test_voice_personal_dictionary_and_repetition_loop_retry(self) -> None:
        from unittest.mock import patch, MagicMock
        import numpy as _np
        from server.services.voice_service import (
            VoiceService,
            detect_repetition_loop,
            apply_dictionary_fixes,
        )

        # 1) Repetition detector catches real Whisper loop, ignores normal Turkish speech
        looping = (
            "DCO'nun çıkıştır. Diyelim ki 3 kHz'ın çıkıştır. Bu sayılara 1 kHz'de 3 kere açacak. "
            "DITR'ı 3 kHz'ın çıkıştır. Bu sayılara 1 kHz'de 3 kere açıp kapatacak. "
            "Tabii ki her cycle'de 3 kHz'ın çıkıştır. Bu sayılara 1 kHz'de 4 kHz."
        )
        normal = (
            "DCO çıkışını 16 cycle boyunca sayacağız. 1599.8 MHz frekansından 1600 MHz hedefine "
            "ulaşmak için Delta-Sigma modülatör ile dither uygulayıp ortalama frekansı tutturacağız."
        )
        self.assertTrue(detect_repetition_loop(looping))
        self.assertFalse(detect_repetition_loop(normal))

        # 2) Personal dictionary persistence, hotwords cap <= 25, context-guarded alias, and model switch
        with tempfile.TemporaryDirectory() as td:
            vs = VoiceService(prewarm=False, data_dir=td)
            custom_terms = [
                {"term": "Varactor", "aliases": ["Varaktör", "Varakto"], "context": ""},
                {"term": "ChargePump", "aliases": ["Şarj Pamp"], "context": "PLL,FLL"},
            ] + [{"term": f"Term{i}", "aliases": [], "context": ""} for i in range(30)]
            saved = vs.save_dictionary(custom_terms, model="large-v3")
            self.assertEqual(saved["model"], "large-v3")
            self.assertLessEqual(len(vs._base_hotwords().split(",")), 25)

            # Reload from disk
            vs2 = VoiceService(prewarm=False, data_dir=td)
            self.assertEqual(vs2.model_size, "large-v3")
            self.assertEqual(apply_dictionary_fixes("Varaktör ile Şarj Pamp kurduk", vs2._dict_terms), "Varactor ile Şarj Pamp kurduk")
            self.assertEqual(apply_dictionary_fixes("PLL içinde Varaktör ve Şarj Pamp kurduk", vs2._dict_terms), "PLL içinde Varactor ve ChargePump kurduk")

            # Invalid model rejected
            with self.assertRaises(ValueError):
                vs2.save_dictionary(custom_terms, model="nonexistent-model")

            # 3) Repetition loop triggers hotwords-free retry and picks the clean result
            vs2._model = MagicMock(name="gpu_model")
            vs2._device = "cuda"
            fake_info = MagicMock(language="tr")
            calls = []

            def _fake_run(model, audio_np, lang_arg, prompt, hotwords=None, device_hint=None, temperatures=None):
                calls.append(hotwords)
                if hotwords:
                    return [looping], fake_info
                return [normal], fake_info

            with patch.object(vs2, "_decode_audio_to_16k_mono", return_value=_np.zeros(1600, dtype=_np.float32)), \
                 patch.object(vs2, "_run_transcribe", side_effect=_fake_run):
                res = vs2._transcribe_sync(b"fake-audio", suffix=".webm", language="tr")
            self.assertEqual(len(calls), 2)
            self.assertIsNotNone(calls[0])
            self.assertIsNone(calls[1])
            self.assertEqual(res.get("retry_reason"), "repetition_loop")
            self.assertIn("Delta-Sigma modülatör", res["text"])

            # 4) Too-short retry (<50% words) must be rejected and surface a warning
            def _fake_short_retry(model, audio_np, lang_arg, prompt, hotwords=None, device_hint=None, temperatures=None):
                if hotwords:
                    return [looping], fake_info
                return ["Sadece iki"], fake_info

            with patch.object(vs2, "_decode_audio_to_16k_mono", return_value=_np.zeros(1600, dtype=_np.float32)), \
                 patch.object(vs2, "_run_transcribe", side_effect=_fake_short_retry):
                res_short = vs2._transcribe_sync(b"fake-audio", suffix=".webm", language="tr")
            self.assertIsNone(res_short.get("retry_reason"))
            self.assertIn("tekrar algılandı", res_short.get("warning", ""))

            # 5) Empty dictionary stays empty (no silent fallback to defaults) and non-list rejected
            vs2.save_dictionary([])
            self.assertEqual(vs2._base_hotwords(), "")
            with self.assertRaises(ValueError):
                vs2.save_dictionary("not-a-list")

    async def test_voice_live_preview_gpu_only_and_nonblocking(self) -> None:
        from unittest.mock import MagicMock
        import numpy as _np
        from aiohttp.test_utils import TestClient, TestServer
        from server.app import create_app, HUB_KEY
        from server.db import HubDatabase
        from server.services.voice_service import VoiceService

        pcm = (_np.zeros(16000, dtype=_np.int16)).tobytes()
        with tempfile.TemporaryDirectory() as td:
            vs = VoiceService(prewarm=False, data_dir=td)
            # 1) CPU device -> skipped immediately
            vs._model = MagicMock(name="cpu_model")
            vs._device = "cpu"
            r_cpu = vs._transcribe_preview_pcm16_sync(pcm, language="tr")
            self.assertTrue(r_cpu["skipped"])

            # 2) GPU device but _inference_lock held -> non-blocking skip
            vs._device = "cuda"
            vs._inference_lock.acquire()
            try:
                r_busy = vs._transcribe_preview_pcm16_sync(pcm, language="tr")
                self.assertTrue(r_busy["skipped"])
            finally:
                vs._inference_lock.release()

            # 3) GPU device & lock free -> runs lightweight beam_size=1 preview and applies dictionary fixes
            fake_seg = MagicMock(text="Keydons DCO canlı önizleme")
            vs._model.transcribe.return_value = ([fake_seg], MagicMock(language="tr"))
            r_ok = vs._transcribe_preview_pcm16_sync(pcm, language="tr")
            self.assertFalse(r_ok["skipped"])
            self.assertEqual(r_ok["text"], "Cadence DCO canlı önizleme")
            call_kwargs = vs._model.transcribe.call_args.kwargs
            self.assertEqual(call_kwargs["beam_size"], 1)
            self.assertEqual(call_kwargs["best_of"], 1)
            self.assertFalse(call_kwargs["condition_on_previous_text"])

            # 4) HTTP route POST /api/voice/preview with raw Int16 PCM
            db = HubDatabase(db_path=Path(td) / "preview_route.sqlite")
            app = create_app(db=db)
            app[HUB_KEY].voice_service = vs
            async with TestClient(TestServer(app)) as client:
                resp = await client.post(
                    "/api/voice/preview?language=tr",
                    data=pcm,
                    headers={"X-Relay-Client": "1", "Content-Type": "application/octet-stream"},
                )
                self.assertEqual(resp.status, 200)
                body = await resp.json()
                self.assertFalse(body["skipped"])
                self.assertEqual(body["text"], "Cadence DCO canlı önizleme")

    def test_voice_polish_guard_and_benchmark_metrics(self) -> None:
        from unittest.mock import patch, MagicMock
        import numpy as _np
        from server.services.voice_service import VoiceService, validate_polished_text
        from server.scripts.voice_benchmark import compute_wer, compute_term_accuracy

        orig = "DCO çıkışını 16 cycle sayıp 1599.8 MHz'den 20 kHz yukarı çekelim, bunu değiştirme."
        # Clean punctuation/casing polish -> accepted
        ok, _ = validate_polished_text(
            orig,
            "DCO çıkışını 16 cycle sayıp 1599.8 MHz'den 20 kHz yukarı çekelim; bunu değiştirme.",
        )
        self.assertTrue(ok)
        # Changed number -> rejected
        ok_num, _ = validate_polished_text(orig, orig.replace("1599.8", "1600.0"))
        self.assertFalse(ok_num)
        # Changed unit -> rejected
        ok_unit, _ = validate_polished_text(orig, orig.replace("20 kHz", "20 MHz"))
        self.assertFalse(ok_unit)
        # Flipped negation -> rejected
        ok_neg, _ = validate_polished_text(orig, orig.replace("bunu değiştirme", "bunu değiştir"))
        self.assertFalse(ok_neg)
        # Length blowup (answering instead of cleaning) -> rejected
        ok_len, _ = validate_polished_text(orig, orig + " " + " ".join(["ekstra"] * 40))
        self.assertFalse(ok_len)
        # All 5 Opus edge cases + technical term swap (PLL -> FLL)
        self.assertFalse(validate_polished_text("20kHz adım kullan", "200kHz adım kullan")[0])
        self.assertFalse(validate_polished_text("10 kHz ve 20 MHz ölç", "20 kHz ve 10 MHz ölç")[0])
        self.assertFalse(validate_polished_text("Çıkış -10 dBm olsun", "Çıkış 10 dBm olsun")[0])
        self.assertFalse(validate_polished_text("Bunu kullanmayacağız", "Bunu kullanacağız")[0])
        self.assertFalse(validate_polished_text("Bu dosyayı silme", "Bu dosyayı sil")[0])
        self.assertFalse(validate_polished_text("PLL kilidi kur", "FLL kilidi kur", terms=["PLL", "FLL"])[0])

        # use_hotwords=False omits Whisper hotwords while keeping dictionary alias fixes & raw_text
        with tempfile.TemporaryDirectory() as td:
            vs = VoiceService(prewarm=False, data_dir=td)
            vs._model = MagicMock(name="gpu_model")
            vs._device = "cuda"
            seen_hw = []

            def _fake_run(model, audio_np, lang_arg, prompt, hotwords=None, device_hint=None, temperatures=None):
                seen_hw.append(hotwords)
                return ["Keydons DCO testi"], MagicMock(language="tr")

            with patch.object(vs, "_decode_audio_to_16k_mono", return_value=_np.zeros(1600, dtype=_np.float32)), \
                 patch.object(vs, "_run_transcribe", side_effect=_fake_run):
                res = vs._transcribe_sync(b"fake", use_hotwords=False, include_raw=True)
            self.assertEqual(seen_hw, [None])
            self.assertEqual(res["raw_text"], "Keydons DCO testi")
            self.assertEqual(res["text"], "Cadence DCO testi")
            self.assertIn("repetition_score", res)

        # Benchmark metric helpers
        self.assertEqual(compute_wer("Cadence DCO layout", "Cadence DCO layout"), 0.0)
        self.assertGreater(compute_wer("Cadence DCO layout", "Keydons DCO lead"), 0.5)
        matched, expected = compute_term_accuracy("Cadence DCO FLL", "Cadence DCO PLL", ["Cadence", "DCO", "FLL"])
        self.assertEqual((matched, expected), (2, 3))

    def test_video_preview_transcode_for_gemini(self) -> None:
        import av as _av
        import numpy as _np
        from fractions import Fraction
        from server.scripts.make_video_preview import make_video_preview
        from server.services.attachment_service import AttachmentService, build_attachment_prompt_block

        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "sample_big.mov"
            # Create a tiny valid synthetic 1-second video (640x360) with PyAV
            with _av.open(str(src), mode="w", format="mov") as c:
                s = c.add_stream("libx264", rate=Fraction(10, 1))
                s.width = 640
                s.height = 360
                s.pix_fmt = "yuv420p"
                img = _np.zeros((360, 640, 3), dtype=_np.uint8)
                for idx in range(10):
                    img[:, :, 0] = (idx * 25) % 255
                    fr = _av.VideoFrame.from_ndarray(img, format="rgb24").reformat(format="yuv420p")
                    fr.pts = idx
                    for pkt in s.encode(fr):
                        c.mux(pkt)
                for pkt in s.encode(None):
                    c.mux(pkt)

            out = make_video_preview(src, max_dim=320, target_fps=5, target_mb=2.0)
            self.assertTrue(out.is_file())
            self.assertEqual(out.suffix, ".mp4")
            with _av.open(str(out)) as check_c:
                v_s = next((st for st in check_c.streams if st.type == "video"), None)
                self.assertIsNotNone(v_s)
                assert v_s is not None
                self.assertLessEqual(max(v_s.codec_context.width, v_s.codec_context.height), 320)

            svc = AttachmentService(uploads_root=Path(td) / "uploads")
            meta = svc.save_upload("clip.mov", src.read_bytes())
            self.assertEqual(meta["kind"], "video")
            block, _imgs, _dirs = build_attachment_prompt_block([meta])
            self.assertIn("<ek_video ", block)
            self.assertIn("_ai_preview.mp4", block)

    def test_streaming_thinking_and_paragraph_separation_across_tools(self) -> None:
        import json as _json
        from server.providers.gemini_adapter import parse_gemini_or_agy_jsonl_line

        st = {
            "session_id": None,
            "got_stream_deltas": False,
            "text_parts": [],
            "plain_lines": [],
            "tool_events": [],
            "modified_files": [],
            "error": None,
        }
        lines = [
            # Empty encrypted thinking block (Claude 5.x) must NOT create a noisy placeholder row
            _json.dumps({"type": "stream_event", "event": {"type": "content_block_start", "content_block": {"type": "thinking"}}}),
            _json.dumps({"type": "stream_event", "event": {"type": "content_block_stop"}}),
            # Real thinking block with thinking_delta text
            _json.dumps({"type": "stream_event", "event": {"type": "content_block_start", "content_block": {"type": "thinking"}}}),
            _json.dumps({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "Testbench reset sinyalini kontrol ediyorum.\n"}}}),
            _json.dumps({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "MUX genişliği 12 bit olmalı.\n"}}}),
            _json.dumps({"type": "stream_event", "event": {"type": "content_block_stop"}}),
            _json.dumps({"type": "stream_event", "event": {"type": "content_block_start", "content_block": {"type": "text"}}}),
            _json.dumps({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Başlıyorum."}}}),
            _json.dumps({"type": "stream_event", "event": {"type": "content_block_stop"}}),
            _json.dumps({"type": "tool_use", "name": "Bash", "input": {"command": "python test.py", "description": "PLL prototip simülasyonunu çalıştır"}}),
            _json.dumps({"type": "stream_event", "event": {"type": "content_block_start", "content_block": {"type": "text"}}}),
            _json.dumps({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "İki sorun var."}}}),
        ]
        all_evs = []
        for ln in lines:
            all_evs.extend(parse_gemini_or_agy_jsonl_line(ln, st))

        full_text = "".join(st["text_parts"])
        self.assertEqual(full_text, "Başlıyorum.\n\nİki sorun var.")
        thinking_evs = [e["tool"] for e in all_evs if e.get("type") == "tool_event" and e["tool"].get("name") == "thinking"]
        self.assertEqual(len(thinking_evs), 3)
        self.assertIn("Testbench reset", thinking_evs[0]["summary"])
        self.assertFalse(thinking_evs[0]["update_last"])
        self.assertIn("MUX genişliği", thinking_evs[1]["summary"])
        self.assertTrue(thinking_evs[1]["update_last"])
        self.assertEqual(thinking_evs[2]["status"], "completed")
        self.assertTrue(thinking_evs[2]["update_last"])
        bash_evs = [e["tool"] for e in all_evs if e.get("type") == "tool_event" and e["tool"].get("name") == "Bash"]
        self.assertEqual(len(bash_evs), 1)
        self.assertEqual(bash_evs[0]["summary"], "PLL prototip simülasyonunu çalıştır")

        # Native Claude Agent/Task subagent tool_use + tool_result -> subagent_event
        sa_start = parse_gemini_or_agy_jsonl_line(
            _json.dumps(
                {
                    "type": "assistant",
                    "message": {
                        "content": [
                            {
                                "type": "tool_use",
                                "id": "toolu_sa1",
                                "name": "Agent",
                                "input": {"description": "Kod tabanını araştır", "subagent_type": "Explore", "prompt": "PLL dosyalarını bul"},
                            }
                        ]
                    },
                }
            ),
            st,
        )
        sa_done = parse_gemini_or_agy_jsonl_line(
            _json.dumps(
                {
                    "type": "user",
                    "message": {
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": "toolu_sa1",
                                "content": "dco_model.v ve tb_pll.v bulundu.",
                                "is_error": False,
                            }
                        ]
                    },
                }
            ),
            st,
        )
        sa_evs = [e for e in (sa_start + sa_done) if e.get("type") == "subagent_event"]
        self.assertEqual(len(sa_evs), 2)
        self.assertEqual(sa_evs[0]["status"], "running")
        self.assertEqual(sa_evs[0]["icon"], "🔍")
        self.assertEqual(sa_evs[1]["status"], "completed")
        self.assertIn("dco_model.v", sa_evs[1]["output"])

    def test_multi_agent_team_dag_and_autonomous_bridge(self) -> None:
        import asyncio
        async def _run() -> None:
            from aiohttp.test_utils import TestClient, TestServer
            from server.app import create_app, HUB_KEY
            from server.db import HubDatabase
            from server.providers.base import AdapterRunResult

            with tempfile.TemporaryDirectory() as td:
                db = HubDatabase(Path(td) / "hub.sqlite")
                app = create_app(db=db)
                hub = app[HUB_KEY]
                call_order: list[str] = []

                class _FakeTeamAdapter:
                    def __init__(self, pid: str) -> None:
                        self.provider_id = pid

                    def get_model_catalog(self) -> dict[str, Any]:
                        return {
                            "provider": self.provider_id,
                            "default_model": f"{self.provider_id}-m1",
                            "default_effort": "medium",
                            "models": [{"id": f"{self.provider_id}-m1", "label": self.provider_id, "efforts": ["medium"]}],
                        }

                    async def run_turn(self, run_id, prompt, cwd, mode, resume_session_id, on_event, **kwargs):
                        call_order.append(f"{self.provider_id}:{run_id}")
                        await on_event({"type": "tool_event", "tool": {"name": "read_file", "summary": "dco_model.v"}})
                        await asyncio.sleep(0.03)
                        out = f"[{self.provider_id} OK] " + ("denetledi" if "Denetçi" in prompt else "hazırladı")
                        await on_event({"type": "text_delta", "delta": out})
                        return AdapterRunResult(text=out, exit_code=0)

                    def cancel_run(self, run_id: str) -> bool:
                        return True

                for pid in ("gemini", "claude", "codex"):
                    hub.adapters[pid] = _FakeTeamAdapter(pid)

                async with TestClient(TestServer(app)) as client:
                    r_pre = await client.get("/api/team/presets")
                    self.assertEqual(r_pre.status, 200)
                    presets = (await r_pre.json())["presets"]
                    self.assertGreaterEqual(len(presets), 2)

                    r_th = await client.post("/api/threads", json={"title": "Team DAG Test", "mode": "agent"})
                    tid = (await r_th.json())["thread"]["id"]

                    r_start = await client.post(
                        f"/api/threads/{tid}/team",
                        json={
                            "goal": "PLL jitter optimizasyonu yap",
                            "coordinator_provider": "claude",
                            "workers": [
                                {"id": "w1", "role": "Araştırmacı", "icon": "🔍", "provider": "gemini", "depends_on": ["root"]},
                                {"id": "w2", "role": "Kodlayıcı", "icon": "⚙️", "provider": "claude", "depends_on": ["root"]},
                                {"id": "w3", "role": "Denetçi", "icon": "🛡️", "provider": "codex", "depends_on": ["w1", "w2"]},
                            ],
                        },
                    )
                    self.assertEqual(r_start.status, 201)
                    tr_id = (await r_start.json())["team_run"]["id"]

                    # Wait for DAG + synthesis to complete
                    for _ in range(40):
                        await asyncio.sleep(0.05)
                        runs = (await (await client.get(f"/api/threads/{tid}/team-runs")).json())["team_runs"]
                        if runs and runs[0]["status"] == "completed":
                            break

                    runs = (await (await client.get(f"/api/threads/{tid}/team-runs")).json())["team_runs"]
                    self.assertEqual(runs[0]["id"], tr_id)
                    self.assertEqual(runs[0]["status"], "completed")
                    nodes_by_id = {n["id"]: n for n in runs[0]["nodes"]}
                    for nid in ("root", "w1", "w2", "w3", "synth"):
                        self.assertEqual(nodes_by_id[nid]["status"], "completed")
                    # Verify Denetçi ran after w1 & w2
                    self.assertGreaterEqual(nodes_by_id["w3"]["started_at"], nodes_by_id["w1"]["finished_at"])
                    self.assertGreaterEqual(nodes_by_id["w3"]["started_at"], nodes_by_id["w2"]["finished_at"])

                    # Autonomous bridge live-node reporting (running -> completed)
                    tok = hub.issue_team_bridge_token(tid, "auto-r1", "claude", "claude-m1", "Otonom görev")
                    r_live = await client.post(
                        "/api/team/live-node",
                        headers={"X-Relay-Team-Token": tok},
                        json={"node_id": "sub_1", "role": "Araştırmacı", "provider": "gemini", "status": "running", "activity": "Tarıyor..."},
                    )
                    self.assertEqual(r_live.status, 200)
                    r_done = await client.post(
                        "/api/team/live-node",
                        headers={"X-Relay-Team-Token": tok},
                        json={"node_id": "sub_1", "status": "completed", "activity": "Bitti", "output": "Bulgular hazır"},
                    )
                    self.assertEqual(r_done.status, 200)
                    await hub.finalize_autonomous_team_for_token(tok, final_output="Tamam")
                    runs2 = (await (await client.get(f"/api/threads/{tid}/team-runs")).json())["team_runs"]
                    self.assertEqual(len(runs2), 2)
                    self.assertEqual(runs2[0]["origin"], "autonomous")
                    self.assertEqual(runs2[0]["status"], "completed")

                    # Unfinished autonomous subagent must be finalized as failed (not falsely completed)
                    tok2 = hub.issue_team_bridge_token(tid, "auto-r2", "claude", "claude-m1", "Yarım kalan görev")
                    await client.post(
                        "/api/team/live-node",
                        headers={"X-Relay-Team-Token": tok2},
                        json={"node_id": "sub_2", "role": "Denetçi", "provider": "codex", "status": "running", "activity": "Çalışıyor..."},
                    )
                    await hub.finalize_autonomous_team_for_token(tok2, final_output="Kısmi")
                    runs3 = (await (await client.get(f"/api/threads/{tid}/team-runs")).json())["team_runs"]
                    self.assertEqual(runs3[0]["status"], "failed")

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
