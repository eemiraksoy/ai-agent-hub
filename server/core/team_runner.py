from __future__ import annotations

import asyncio
import json
import secrets
import time
import uuid
from typing import TYPE_CHECKING, Any

from aiohttp import web

from server.handoff import build_handoff_prompt
from server.services.attachment_service import build_attachment_prompt_block
from server.services.memory_service import build_shared_memory_context
from server.types import VALID_PROVIDERS

if TYPE_CHECKING:
    from server.core.hub import OrchestratorHub


TEAM_PRESETS: list[dict[str, Any]] = [
    {
        "id": "research_build_audit",
        "name": "Araştır + Kodla + Denetle",
        "desc": "Araştırmacı ve Kodlayıcı paralel çalışır, ardından Denetçi ikisini kontrol edip Ana Koordinatör son sentezi sunar.",
        "workers": [
            {
                "id": "w1",
                "role": "Araştırmacı",
                "icon": "🔍",
                "provider": "gemini",
                "model": "gemini-4-neon",
                "effort": "medium",
                "depends_on": ["root"],
                "instruction": "Konuyu, mevcut kodları/dosyaları ve teknik gereksinimleri derinlemesine araştır; net bulgular, riskler ve öneriler çıkar.",
            },
            {
                "id": "w2",
                "role": "Kodlayıcı",
                "icon": "⚙️",
                "provider": "claude",
                "model": "claude-opus-5-6",
                "effort": "medium",
                "depends_on": ["root"],
                "instruction": "Görevin teknik çözümünü, tasarımını veya kod/simülasyon taslağını somut ve uygulanabilir şekilde hazırla.",
            },
            {
                "id": "w3",
                "role": "Denetçi",
                "icon": "🛡️",
                "provider": "codex",
                "model": "gpt-6.3-astra",
                "effort": "medium",
                "depends_on": ["w1", "w2"],
                "instruction": "Araştırmacı ve Kodlayıcı çıktılarını kritik gözle denetle; hataları, eksikleri, çelişkileri ve iyileştirme noktalarını netçe raporla.",
            },
        ],
    },
    {
        "id": "parallel_research_audit",
        "name": "Paralel Araştırma & Çapraz Denetim",
        "desc": "İki farklı AI paralel analiz yapar, Denetçi bulguları karşılaştırıp doğrular.",
        "workers": [
            {
                "id": "w1",
                "role": "Araştırmacı (Gemini)",
                "icon": "🔍",
                "provider": "gemini",
                "model": "gemini-4-neon",
                "effort": "medium",
                "depends_on": ["root"],
                "instruction": "Konuyu geniş kapsamlı incele, alternatif yaklaşımları ve artı/eksileri çıkar.",
            },
            {
                "id": "w2",
                "role": "Teknik Analist (GPT)",
                "icon": "📐",
                "provider": "codex",
                "model": "gpt-6.3-astra",
                "effort": "medium",
                "depends_on": ["root"],
                "instruction": "Matematiksel/mühendislik doğruluğu, sınır durumları ve sayısal hesapları çıkar.",
            },
            {
                "id": "w3",
                "role": "Baş Denetçi (Claude)",
                "icon": "🛡️",
                "provider": "claude",
                "model": "claude-opus-5-6",
                "effort": "medium",
                "depends_on": ["w1", "w2"],
                "instruction": "İki analizi çapraz kontrol et, çelişkileri çöz ve en güvenilir teknik kararı belirt.",
            },
        ],
    },
    {
        "id": "fast_dual_check",
        "name": "Hızlı İkili (Üretici + Denetçi)",
        "desc": "Önce Üretici çözümü hazırlar, ardından Denetçi kontrol edip onaylar.",
        "workers": [
            {
                "id": "w1",
                "role": "Üretici",
                "icon": "⚡",
                "provider": "claude",
                "model": "claude-opus-5-6",
                "effort": "medium",
                "depends_on": ["root"],
                "instruction": "Kullanıcının isteğini eksiksiz ve temiz şekilde çöz.",
            },
            {
                "id": "w2",
                "role": "Denetçi",
                "icon": "🛡️",
                "provider": "codex",
                "model": "gpt-6.3-astra",
                "effort": "medium",
                "depends_on": ["w1"],
                "instruction": "Üretici'nin çıktısını satır satır incele, bug/eksik varsa somut düzeltmeler öner.",
            },
        ],
    },
]

_TOOL_TR_LABELS: dict[str, str] = {
    "read_file": "Dosya okunuyor",
    "read": "Dosya okunuyor",
    "write_file": "Dosya yazılıyor",
    "write": "Dosya yazılıyor",
    "edit_file": "Dosya düzenleniyor",
    "edit": "Dosya düzenleniyor",
    "run_command": "Komut çalıştırılıyor",
    "bash": "Terminal komutu",
    "command_execution": "Komut çalıştırılıyor",
    "grep_search": "Kodda arama yapılıyor",
    "grep": "Kodda arama yapılıyor",
    "glob": "Dosyalar taranıyor",
    "list_dir": "Klasör inceleniyor",
    "search_web": "Web araması yapılıyor",
    "web_search": "Web araması yapılıyor",
    "thinking": "🧠 Düşünülüyor",
    "agent_thought": "🧠 Düşünülüyor",
}


def _format_tool_activity(tool: dict[str, Any]) -> str:
    raw_name = str(tool.get("name") or "işlem")
    label = _TOOL_TR_LABELS.get(raw_name.lower(), raw_name)
    summary = str(tool.get("summary") or "").strip()
    if summary:
        return f"{label}: {summary[:110]}"
    return label


class TeamRunnerMixin:
    """DAG-based Multi-Agent Team Workflow runner + Autonomous Sub-Agent Live Graph."""

    def get_team_presets(self) -> list[dict[str, Any]]:
        return TEAM_PRESETS

    def _compute_waiting_labels(self, nodes: list[dict[str, Any]]) -> None:
        by_id = {n["id"]: n for n in nodes}
        for n in nodes:
            if n.get("status") != "waiting":
                n["waiting_for"] = []
                continue
            deps = n.get("depends_on") or []
            pending_names: list[str] = []
            for did in deps:
                dep = by_id.get(did)
                if dep and dep.get("status") not in ("completed",):
                    pending_names.append(str(dep.get("role") or did))
            n["waiting_for"] = pending_names
            if pending_names:
                n["activity"] = f"Bekliyor: {', '.join(pending_names)}"

    def _build_team_edges(self, nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
        edges: list[dict[str, Any]] = []
        for n in nodes:
            for dep in n.get("depends_on") or []:
                edges.append({"from": dep, "to": n["id"]})
        return edges

    async def start_team_run(
        self,
        thread_id: str,
        goal: str,
        workers: list[dict[str, Any]],
        coordinator_provider: str = "claude",
        coordinator_model: str | None = None,
        coordinator_effort: str | None = None,
        approval_policy: str = "auto",
        attachment_ids: list[str] | None = None,
        title: str | None = None,
    ) -> dict[str, Any]:
        if thread_id in self.active_runs or thread_id in self.compacting_threads:
            raise web.HTTPConflict(
                text=json.dumps(
                    {"error": "Bu sohbette zaten çalışan bir AI yanıtı veya ekip iş akışı var."},
                    ensure_ascii=False,
                ),
                content_type="application/json",
            )

        thread = self.db.get_thread(thread_id)
        if not thread:
            raise web.HTTPNotFound(
                text=json.dumps({"error": "Sohbet bulunamadı."}, ensure_ascii=False),
                content_type="application/json",
            )

        clean_goal = (goal or "").strip()
        if not clean_goal:
            raise web.HTTPBadRequest(
                text=json.dumps({"error": "Ekip görevi boş olamaz."}, ensure_ascii=False),
                content_type="application/json",
            )

        if not workers or not isinstance(workers, list):
            workers = TEAM_PRESETS[0]["workers"]

        coord_prov = coordinator_provider if coordinator_provider in VALID_PROVIDERS else "claude"
        coord_cat = self.adapters[coord_prov].get_model_catalog()
        coord_valid = {m["id"] for m in coord_cat.get("models", [])}
        chosen_coord_model = coordinator_model if coordinator_model in coord_valid else coord_cat.get("default_model")
        chosen_coord_effort = coordinator_effort or coord_cat.get("default_effort") or "medium"

        now_ms = int(time.time() * 1000)
        nodes: list[dict[str, Any]] = [
            {
                "id": "root",
                "kind": "coordinator_in",
                "role": "Ana Koordinatör",
                "icon": "🎯",
                "provider": coord_prov,
                "model": chosen_coord_model,
                "effort": chosen_coord_effort,
                "task": clean_goal,
                "depends_on": [],
                "status": "completed",
                "waiting_for": [],
                "activity": f"Görev {len(workers)} alt agent'a dağıtıldı",
                "tool_events": [],
                "output": clean_goal,
                "output_preview": clean_goal[:200],
                "error": None,
                "started_at": now_ms,
                "finished_at": now_ms,
            }
        ]

        worker_ids: list[str] = []
        depended_on: set[str] = set()
        for idx, raw_w in enumerate(workers[:8]):
            wid = str(raw_w.get("id") or f"w{idx + 1}").strip() or f"w{idx + 1}"
            if wid in ("root", "synth") or wid in worker_ids:
                n_sfx = idx + 1
                while f"w{n_sfx}" in worker_ids:
                    n_sfx += 1
                wid = f"w{n_sfx}"
            worker_ids.append(wid)

            w_prov = str(raw_w.get("provider") or "claude").strip()
            if w_prov not in VALID_PROVIDERS:
                w_prov = "claude"
            w_cat = self.adapters[w_prov].get_model_catalog()
            w_valid = {m["id"] for m in w_cat.get("models", [])}
            w_model = raw_w.get("model") if raw_w.get("model") in w_valid else w_cat.get("default_model")
            w_effort = raw_w.get("effort") or w_cat.get("default_effort") or "medium"

            raw_deps = raw_w.get("depends_on")
            if isinstance(raw_deps, list) and raw_deps:
                deps = [str(d) for d in raw_deps if str(d) == "root" or str(d) in worker_ids[:-1]]
            else:
                deps = ["root"]
            if not deps:
                deps = ["root"]
            for d in deps:
                if d != "root":
                    depended_on.add(d)

            nodes.append(
                {
                    "id": wid,
                    "kind": "worker",
                    "role": str(raw_w.get("role") or f"Agent {idx + 1}").strip()[:48],
                    "icon": str(raw_w.get("icon") or "🤖").strip()[:4],
                    "provider": w_prov,
                    "model": w_model,
                    "effort": w_effort,
                    "task": str(raw_w.get("instruction") or raw_w.get("task") or "").strip(),
                    "depends_on": deps,
                    "status": "waiting",
                    "waiting_for": [],
                    "activity": "Sırada bekliyor...",
                    "tool_events": [],
                    "output": "",
                    "output_preview": "",
                    "error": None,
                    "started_at": None,
                    "finished_at": None,
                }
            )

        # Leaf workers feed into final Coordinator synthesis node
        leaf_workers = [wid for wid in worker_ids if wid not in depended_on] or list(worker_ids)
        nodes.append(
            {
                "id": "synth",
                "kind": "coordinator_out",
                "role": "Ana Sentez (Koordinatör)",
                "icon": "🧠",
                "provider": coord_prov,
                "model": chosen_coord_model,
                "effort": chosen_coord_effort,
                "task": "Tüm alt agent bulgularını birleştirip net, eksiksiz son yanıtı oluştur.",
                "depends_on": leaf_workers,
                "status": "waiting",
                "waiting_for": [],
                "activity": "Alt agent sonuçları bekleniyor...",
                "tool_events": [],
                "output": "",
                "output_preview": "",
                "error": None,
                "started_at": None,
                "finished_at": None,
            }
        )

        self._compute_waiting_labels(nodes)
        edges = self._build_team_edges(nodes)

        attachments = self.attachment_service.get_attachments(attachment_ids or [])
        prior_messages = self.db.list_messages(thread_id)
        role_summary = " • ".join(f"{n['icon']} {n['role']}" for n in nodes if n["kind"] == "worker")

        user_msg = self.db.add_message(
            thread_id=thread_id,
            role="user",
            content=clean_goal,
            provider=None,
            attachments=attachments,
        )
        assistant_msg = self.db.add_message(
            thread_id=thread_id,
            role="assistant",
            content="",
            provider=coord_prov,
            model=chosen_coord_model,
            reasoning_effort=chosen_coord_effort,
            handoff_meta={"team_mode": True, "team_roles": role_summary},
        )

        team_run = self.db.create_team_run(
            thread_id=thread_id,
            title=title or (clean_goal[:64] + ("…" if len(clean_goal) > 64 else "")),
            goal=clean_goal,
            nodes=nodes,
            edges=edges,
            origin="manual",
            coordinator_provider=coord_prov,
            coordinator_model=chosen_coord_model,
            coordinator_effort=chosen_coord_effort,
            final_message_id=assistant_msg.id,
        )
        team_run_id = team_run["id"]

        run_box: dict[str, Any] = {
            "run_id": team_run_id,
            "thread_id": thread_id,
            "team": True,
            "team_run_id": team_run_id,
            "provider": coord_prov,
            "assistant_message_id": assistant_msg.id,
            "text_parts": [],
            "tool_events": [],
            "text_len": 0,
            "cancel_requested": False,
            "child_runs": {},  # node_id -> (provider, sub_run_id)
            "nodes": nodes,
            "edges": edges,
        }
        self.active_runs[thread_id] = run_box
        self.active_team_runs[team_run_id] = run_box

        updated_thread = self.db.get_thread(thread_id)
        await self.broadcast(
            {
                "type": "turn_started",
                "thread": updated_thread.to_dict() if updated_thread else thread.to_dict(),
                "user_message": user_msg.to_dict(),
                "assistant_message": assistant_msg.to_dict(),
                "run_id": team_run_id,
            }
        )
        await self.broadcast(
            {
                "type": "team_run_started",
                "thread_id": thread_id,
                "team_run": team_run,
            }
        )

        clean_policy = approval_policy if approval_policy in ("ask", "auto", "full") else "auto"
        asyncio.create_task(
            self._execute_team_dag(
                team_run_id=team_run_id,
                thread_id=thread_id,
                assistant_message_id=assistant_msg.id,
                goal=clean_goal,
                nodes=nodes,
                edges=edges,
                prior_messages=prior_messages,
                attachments=attachments,
                approval_policy=clean_policy,
            )
        )

        return {
            "team_run": team_run,
            "thread": updated_thread.to_dict() if updated_thread else thread.to_dict(),
            "user_message": user_msg.to_dict(),
            "assistant_message": assistant_msg.to_dict(),
        }

    async def cancel_team_run(self, team_run_id: str) -> bool:
        box = self.active_team_runs.get(team_run_id)
        if box:
            box["cancel_requested"] = True
            if box.get("thread_id"):
                self.decline_thread_approvals(box["thread_id"])
            for _nid, (prov, sub_rid) in list((box.get("child_runs") or {}).items()):
                try:
                    self.adapters[prov].cancel_run(sub_rid)
                except Exception:
                    pass
            return True
        # Also support cancelling an active autonomous team run via its parent thread run
        for _tok, ctx in list(self._team_bridge_tokens.items()):
            if ctx.get("team_run_id") == team_run_id and ctx.get("thread_id"):
                return bool(self.cancel_thread_run(ctx["thread_id"]))
        return False

    async def _broadcast_team_node(
        self,
        team_run_id: str,
        thread_id: str,
        nodes: list[dict[str, Any]],
        edges: list[dict[str, Any]],
        node: dict[str, Any],
        persist: bool = True,
    ) -> None:
        self._compute_waiting_labels(nodes)
        if persist:
            try:
                self.db.update_team_run(team_run_id, nodes=nodes, edges=edges)
            except Exception:
                pass
        await self.broadcast(
            {
                "type": "team_node_updated",
                "thread_id": thread_id,
                "team_run_id": team_run_id,
                "node": node,
                "nodes": nodes,
            }
        )

    async def _execute_team_dag(
        self,
        team_run_id: str,
        thread_id: str,
        assistant_message_id: str,
        goal: str,
        nodes: list[dict[str, Any]],
        edges: list[dict[str, Any]],
        prior_messages: list[Any],
        attachments: list[dict[str, Any]],
        approval_policy: str,
    ) -> None:
        thread = self.db.get_thread(thread_id)
        run_box = self.active_team_runs.get(team_run_id) or {}
        if not thread:
            self.active_runs.pop(thread_id, None)
            self.active_team_runs.pop(team_run_id, None)
            return

        turn_started_ms = int(time.time() * 1000)
        by_id = {n["id"]: n for n in nodes}
        worker_nodes = [n for n in nodes if n["kind"] == "worker"]
        synth_node = next((n for n in nodes if n["kind"] == "coordinator_out"), None)

        async def _on_team_approval(req: dict[str, Any], prov_name: str) -> str:
            aid = str(req.get("id") or uuid.uuid4())
            req["id"] = aid
            loop = asyncio.get_running_loop()
            fut: asyncio.Future[str] = loop.create_future()
            self.pending_approvals[aid] = fut
            self._thread_approvals.setdefault(thread_id, set()).add(aid)
            ap_payload = {
                "type": "approval_request",
                "thread_id": thread_id,
                "thread_title": thread.title,
                "message_id": assistant_message_id,
                "provider": prov_name,
                "approval": req,
            }
            self._pending_approval_payloads[aid] = ap_payload
            await self.broadcast(ap_payload)
            try:
                return await asyncio.wait_for(fut, timeout=180.0)
            except Exception:
                return "decline"
            finally:
                self.pending_approvals.pop(aid, None)
                self._pending_approval_payloads.pop(aid, None)
                t_set = self._thread_approvals.get(thread_id)
                if t_set:
                    t_set.discard(aid)

        # DAG wave scheduler + shared prep all wrapped inside try/except/finally so active_runs NEVER leaks
        running_tasks: dict[str, asyncio.Task[Any]] = {}
        try:
            exec_cwd = self.resolve_execution_cwd(thread.mode, thread.project_path)
            def _prep_shared() -> tuple[str, list[str], list[str], str]:
                att_block, img_paths, ex_dirs = build_attachment_prompt_block(attachments)
                mem_prefix, _ = build_shared_memory_context(
                    db=self.db,
                    thread=thread,
                    user_message=goal,
                    include_memory_profile=True,
                )
                return att_block, img_paths, ex_dirs, mem_prefix

            att_block, img_paths, ex_dirs, mem_prefix = await asyncio.to_thread(_prep_shared)

            # Recent thread context snippet for workers
            recent_ctx_lines: list[str] = []
            for pm in prior_messages[-6:]:
                role_lbl = "Kullanıcı" if pm.role == "user" else f"Asistan ({pm.provider or 'ai'})"
                body = (pm.content or "").strip()
                if body:
                    recent_ctx_lines.append(f"[{role_lbl}]: {body[:900]}")
            recent_ctx = "\n\n".join(recent_ctx_lines)

            async def _run_single_worker(node: dict[str, Any]) -> None:
                if run_box.get("cancel_requested"):
                    node["status"] = "cancelled"
                    node["activity"] = "İptal edildi"
                    node["finished_at"] = int(time.time() * 1000)
                    await self._broadcast_team_node(team_run_id, thread_id, nodes, edges, node)
                    return

                node["status"] = "running"
                node["started_at"] = int(time.time() * 1000)
                node["activity"] = f"⚡ {node['role']} başlatılıyor..."
                await self._broadcast_team_node(team_run_id, thread_id, nodes, edges, node)

                # Collect upstream outputs for dependent workers
                upstream_blocks: list[str] = []
                for dep_id in node.get("depends_on") or []:
                    if dep_id == "root":
                        continue
                    dep_n = by_id.get(dep_id)
                    if dep_n and dep_n.get("output"):
                        upstream_blocks.append(
                            f"=== {dep_n.get('icon', '')} {dep_n.get('role', dep_id)} ÇIKTISI ===\n"
                            f"{str(dep_n['output'])[:8000]}"
                        )

                parts: list[str] = []
                if mem_prefix:
                    parts.append(mem_prefix)
                parts.append(
                    f"Sen Relay çoklu-agent ekibindeki **{node['role']}** rolündesin.\n"
                    f"Görevinin çıktısını doğrudan Ana Koordinatör'e raporlayacaksın; net, yapılandırılmış ve somut ol.\n"
                    f"Türkçe yanıt ver."
                )
                if node.get("task"):
                    parts.append(f"ROL TALİMATIN:\n{node['task']}")
                if recent_ctx:
                    parts.append(f"SON SOHBET BAĞLAMI:\n{recent_ctx}")
                if att_block:
                    parts.append(att_block)
                parts.append(f"ANA KULLANICI GÖREVİ:\n{goal}")
                if upstream_blocks:
                    parts.append("ÖNCEKİ AGENT ÇIKTILARI (BUNLARI İNCELE VE DEĞERLENDİR):\n" + "\n\n".join(upstream_blocks))

                worker_prompt = "\n\n".join(parts)
                sub_run_id = f"team-{team_run_id[:8]}-{node['id']}-{uuid.uuid4().hex[:6]}"
                prov = node["provider"]
                run_box.setdefault("child_runs", {})[node["id"]] = (prov, sub_run_id)

                w_text_parts: list[str] = []
                last_emit_ts = 0.0

                async def _on_worker_ev(ev: dict[str, Any]) -> None:
                    nonlocal last_emit_ts
                    etype = ev.get("type")
                    now_m = time.monotonic()
                    if etype == "text_delta":
                        delta = str(ev.get("delta") or "")
                        if delta:
                            w_text_parts.append(delta)
                            joined = "".join(w_text_parts)
                            node["output_preview"] = joined[-240:] if len(joined) > 240 else joined
                            lines = [ln.strip() for ln in joined.splitlines() if ln.strip()]
                            tail = lines[-1][-105:] if lines else ""
                            node["activity"] = f"✍️ {tail}" if tail else f"✍️ Yazıyor ({len(joined)} kr)..."
                            if now_m - last_emit_ts >= 0.35:
                                last_emit_ts = now_m
                                await self._broadcast_team_node(
                                    team_run_id, thread_id, nodes, edges, node, persist=False
                                )
                    elif etype == "text_reset":
                        w_text_parts.clear()
                        node["output_preview"] = ""
                    elif etype == "tool_event":
                        tool = ev.get("tool")
                        if tool:
                            clean_tool = {k: v for k, v in tool.items() if k != "_raw"}
                            tlist = node.setdefault("tool_events", [])
                            t_iid = clean_tool.get("item_id")
                            upd_ok = False
                            if tool.get("update_last") and tlist:
                                if t_iid:
                                    for ti in range(len(tlist) - 1, -1, -1):
                                        if tlist[ti].get("item_id") == t_iid:
                                            tlist[ti] = clean_tool
                                            upd_ok = True
                                            break
                                elif tlist[-1].get("name") == tool.get("name"):
                                    tlist[-1] = clean_tool
                                    upd_ok = True
                            if not upd_ok:
                                tlist.append(clean_tool)
                            node["activity"] = _format_tool_activity(clean_tool)
                            last_emit_ts = now_m
                            await self._broadcast_team_node(
                                team_run_id, thread_id, nodes, edges, node, persist=False
                            )

                try:
                    if run_box.get("cancel_requested"):
                        node["status"] = "cancelled"
                        node["activity"] = "İptal edildi"
                        node["finished_at"] = int(time.time() * 1000)
                        return
                    adapter = self.adapters[prov]
                    res = await adapter.run_turn(
                        run_id=sub_run_id,
                        prompt=worker_prompt,
                        cwd=exec_cwd,
                        mode=thread.mode,
                        resume_session_id=None,
                        on_event=_on_worker_ev,
                        model=node.get("model"),
                        reasoning_effort=node.get("effort"),
                        image_paths=img_paths,
                        extra_dirs=ex_dirs,
                        approval_policy=approval_policy,
                        approval_callback=lambda req, _p=prov: _on_team_approval(req, _p),
                    )
                    out_txt = (res.text or "".join(w_text_parts)).strip()
                    node["output"] = out_txt
                    node["output_preview"] = out_txt[:240]
                    node["finished_at"] = int(time.time() * 1000)
                    if res.cancelled or run_box.get("cancel_requested"):
                        node["status"] = "cancelled"
                        node["activity"] = "İptal edildi"
                    elif res.exit_code != 0 and not out_txt:
                        node["status"] = "failed"
                        node["error"] = res.error or f"Hata kodu: {res.exit_code}"
                        node["activity"] = f"❌ {node['error'][:100]}"
                    else:
                        node["status"] = "completed"
                        dur_s = max(1, round((node["finished_at"] - (node["started_at"] or node["finished_at"])) / 1000))
                        node["activity"] = f"✅ Tamamlandı ({dur_s} sn • {len(out_txt)} kr)"
                except Exception as exc:
                    node["status"] = "failed"
                    node["error"] = str(exc)
                    node["finished_at"] = int(time.time() * 1000)
                    node["activity"] = f"❌ Hata: {str(exc)[:100]}"
                finally:
                    (run_box.get("child_runs") or {}).pop(node["id"], None)
                    await self._broadcast_team_node(team_run_id, thread_id, nodes, edges, node, persist=True)

            # In agent mode with a bound workspace, serialize workers (even in 'ask' mode, since
            # Codex can approve file edits) so two agents never overwrite the same project file concurrently.
            serialize_writes = bool(thread.mode == "agent" and thread.project_path)
            while True:
                if run_box.get("cancel_requested"):
                    break
                for wn in worker_nodes:
                    if wn["status"] != "waiting":
                        continue
                    if serialize_writes and running_tasks:
                        break
                    deps = wn.get("depends_on") or ["root"]
                    if all(by_id.get(d, {}).get("status") in ("completed", "failed") for d in deps):
                        running_tasks[wn["id"]] = asyncio.create_task(_run_single_worker(wn))
                        if serialize_writes:
                            break
                if not running_tasks:
                    break
                done_set, _ = await asyncio.wait(
                    running_tasks.values(),
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for wid_k, t_obj in list(running_tasks.items()):
                    if t_obj in done_set:
                        running_tasks.pop(wid_k, None)
            if running_tasks:
                await asyncio.gather(*running_tasks.values(), return_exceptions=True)

            # Final Coordinator Synthesis -> streams into chat assistant_message!
            final_text = ""
            final_error: str | None = None
            cancelled = bool(run_box.get("cancel_requested"))

            if synth_node and not cancelled:
                synth_node["status"] = "running"
                synth_node["started_at"] = int(time.time() * 1000)
                synth_node["activity"] = "🧠 Alt agent bulguları sentezleniyor..."
                await self._broadcast_team_node(team_run_id, thread_id, nodes, edges, synth_node, persist=True)

                report_sections: list[str] = []
                for wn in worker_nodes:
                    st_lbl = "✅" if wn["status"] == "completed" else "❌"
                    body = wn.get("output") or wn.get("error") or "(çıktı yok)"
                    report_sections.append(
                        f"### {st_lbl} {wn['icon']} {wn['role']} ({wn['provider']} / {wn.get('model') or ''})\n{body[:9000]}"
                    )

                synth_prompt = (
                    f"{mem_prefix + chr(10) + chr(10) if mem_prefix else ''}"
                    "Sen Relay'in **Ana Koordinatör** agent'ısın. Aşağıdaki uzman alt agent'lar kullanıcının görevi için "
                    "çalışıp bulgularını sana teslim etti.\n"
                    "Görevin: Tüm ekip bulgularını tutarlı, net, tekrarsız ve uygulanabilir tek bir son yanıtta birleştir; "
                    "varsa Denetçi'nin yakaladığı kritik uyarılara özellikle yer ver.\n\n"
                    f"KULLANICI GÖREVİ:\n{goal}\n\n"
                    "ALT AGENT RAPORLARI:\n\n" + "\n\n---\n\n".join(report_sections)
                )

                synth_run_id = f"team-{team_run_id[:8]}-synth"
                c_prov = synth_node["provider"]
                run_box.setdefault("child_runs", {})["synth"] = (c_prov, synth_run_id)
                accumulated_text: list[str] = run_box["text_parts"]
                last_s_emit = 0.0

                async def _on_synth_ev(ev: dict[str, Any]) -> None:
                    nonlocal last_s_emit
                    etype = ev.get("type")
                    if etype == "text_delta":
                        delta = str(ev.get("delta") or "")
                        if delta:
                            offset = int(run_box.get("text_len", 0))
                            accumulated_text.append(delta)
                            run_box["text_len"] = offset + (len(delta.encode("utf-16-le")) // 2)
                            joined = "".join(accumulated_text)
                            synth_node["output_preview"] = joined[-240:]
                            synth_node["activity"] = f"✍️ Sentez yazılıyor ({len(joined)} kr)..."
                            await self.broadcast(
                                {
                                    "type": "message_delta",
                                    "thread_id": thread_id,
                                    "message_id": assistant_message_id,
                                    "provider": c_prov,
                                    "delta": delta,
                                    "offset": offset,
                                }
                            )
                            now_m = time.monotonic()
                            if now_m - last_s_emit >= 0.45:
                                last_s_emit = now_m
                                await self._broadcast_team_node(
                                    team_run_id, thread_id, nodes, edges, synth_node, persist=False
                                )
                    elif etype == "text_reset":
                        accumulated_text.clear()
                        run_box["text_len"] = 0
                        synth_node["output_preview"] = ""
                        try:
                            self.db.update_message(message_id=assistant_message_id, content="")
                        except Exception:
                            pass
                        await self.broadcast(
                            {
                                "type": "message_reset",
                                "thread_id": thread_id,
                                "message_id": assistant_message_id,
                                "provider": c_prov,
                            }
                        )
                    elif etype == "tool_event":
                        tool = ev.get("tool")
                        if tool:
                            clean_tool = {k: v for k, v in tool.items() if k != "_raw"}
                            synth_node.setdefault("tool_events", []).append(clean_tool)
                            synth_node["activity"] = _format_tool_activity(clean_tool)
                            await self._broadcast_team_node(
                                team_run_id, thread_id, nodes, edges, synth_node, persist=False
                            )

                s_res = None
                if run_box.get("cancel_requested"):
                    cancelled = True
                    synth_node["status"] = "cancelled"
                    synth_node["activity"] = "İptal edildi"
                    synth_node["finished_at"] = int(time.time() * 1000)
                else:
                    s_res = await self.adapters[c_prov].run_turn(
                        run_id=synth_run_id,
                        prompt=synth_prompt,
                        cwd=exec_cwd,
                        mode=thread.mode,
                        resume_session_id=None,
                        on_event=_on_synth_ev,
                        model=synth_node.get("model"),
                        reasoning_effort=synth_node.get("effort"),
                        approval_policy=approval_policy,
                        approval_callback=lambda req, _p=c_prov: _on_team_approval(req, _p),
                    )
                (run_box.get("child_runs") or {}).pop("synth", None)
                if s_res is not None:
                    final_text = (s_res.text or "".join(accumulated_text)).strip()
                    synth_node["output"] = final_text
                    synth_node["output_preview"] = final_text[:240]
                    synth_node["finished_at"] = int(time.time() * 1000)
                    if s_res.cancelled or run_box.get("cancel_requested"):
                        cancelled = True
                        synth_node["status"] = "cancelled"
                        synth_node["activity"] = "İptal edildi"
                    elif s_res.exit_code != 0 and not final_text:
                        final_error = s_res.error or f"Sentez hatası ({s_res.exit_code})"
                        synth_node["status"] = "failed"
                        synth_node["error"] = final_error
                        synth_node["activity"] = f"❌ {final_error[:100]}"
                    else:
                        synth_node["status"] = "completed"
                        dur_s = max(1, round((synth_node["finished_at"] - (synth_node["started_at"] or synth_node["finished_at"])) / 1000))
                        synth_node["activity"] = f"✅ Sentez tamamlandı ({dur_s} sn)"
            elif synth_node and cancelled:
                synth_node["status"] = "cancelled"
                synth_node["activity"] = "İptal edildi"
                synth_node["finished_at"] = int(time.time() * 1000)

            completed_at_ms = int(time.time() * 1000)
            overall_status = "cancelled" if cancelled else ("failed" if final_error else "completed")
            if cancelled and not final_text:
                final_text = "*(Ekip iş akışı kullanıcı tarafından durduruldu.)*"
            elif final_error and not final_text:
                final_text = f"⚠️ **Ekip sentezi hatası:** {final_error}"

            updated_team = self.db.update_team_run(
                team_run_id,
                status=overall_status,
                nodes=nodes,
                edges=edges,
                finished_at=completed_at_ms,
            )

            final_msg = self.db.update_message(
                message_id=assistant_message_id,
                content=final_text or "*(Boş yanıt)*",
                handoff_meta={
                    "team_mode": True,
                    "team_run_id": team_run_id,
                    "duration_ms": max(0, completed_at_ms - turn_started_ms),
                },
                created_at=completed_at_ms,
            )
            refreshed_thread = self.db.get_thread(thread_id)
            if self.active_runs.get(thread_id) is run_box:
                self.active_runs.pop(thread_id, None)
            if self.active_team_runs.get(team_run_id) is run_box:
                self.active_team_runs.pop(team_run_id, None)

            await self.broadcast(
                {
                    "type": "team_run_finished",
                    "thread_id": thread_id,
                    "team_run": updated_team,
                }
            )
            await self.broadcast(
                {
                    "type": "turn_completed",
                    "thread_id": thread_id,
                    "thread": refreshed_thread.to_dict() if refreshed_thread else None,
                    "message": final_msg.to_dict() if final_msg else None,
                    "cancelled": cancelled,
                    "error": final_error,
                }
            )
        except Exception as exc:
            completed_at_ms = int(time.time() * 1000)
            updated_team = None
            final_msg = None
            try:
                updated_team = self.db.update_team_run(
                    team_run_id,
                    status="failed",
                    nodes=nodes,
                    edges=edges,
                    finished_at=completed_at_ms,
                )
                final_msg = self.db.update_message(
                    message_id=assistant_message_id,
                    content=f"⚠️ **Ekip iş akışı hatası:** {exc}",
                    created_at=completed_at_ms,
                )
            except Exception:
                pass
            if self.active_runs.get(thread_id) is run_box:
                self.active_runs.pop(thread_id, None)
            if self.active_team_runs.get(team_run_id) is run_box:
                self.active_team_runs.pop(team_run_id, None)
            await self.broadcast(
                {
                    "type": "team_run_finished",
                    "thread_id": thread_id,
                    "team_run": updated_team,
                }
            )
            await self.broadcast(
                {
                    "type": "turn_completed",
                    "thread_id": thread_id,
                    "thread": (self.db.get_thread(thread_id).to_dict() if self.db.get_thread(thread_id) else None),
                    "message": final_msg.to_dict() if final_msg else None,
                    "cancelled": False,
                    "error": str(exc),
                }
            )
        finally:
            if self.active_runs.get(thread_id) is run_box:
                self.decline_thread_approvals(thread_id)
                self.active_runs.pop(thread_id, None)
            if self.active_team_runs.get(team_run_id) is run_box:
                self.active_team_runs.pop(team_run_id, None)

    # ------------------------------------------------------------------
    # Autonomous Sub-Agent Live Graph Bridge (ask_ai.py -> live branch!)
    # ------------------------------------------------------------------
    def issue_team_bridge_token(self, thread_id: str, run_id: str, provider: str, model: str | None, goal: str) -> str:
        tok = secrets.token_urlsafe(24)
        self._team_bridge_tokens[tok] = {
            "thread_id": thread_id,
            "run_id": run_id,
            "provider": provider,
            "model": model,
            "goal": goal,
            "team_run_id": None,
            "nodes": [],
            "edges": [],
        }
        return tok

    async def finalize_autonomous_team_for_token(
        self,
        token: str | None,
        final_output: str = "",
        cancelled: bool = False,
        error: str | None = None,
    ) -> None:
        if not token:
            return
        ctx = self._team_bridge_tokens.pop(token, None)
        if not ctx or not ctx.get("team_run_id"):
            return
        tr_id = ctx["team_run_id"]
        nodes = ctx["nodes"]
        edges = ctx["edges"]
        now_ms = int(time.time() * 1000)
        had_failed_child = False
        for n in nodes:
            if n["kind"] == "coordinator_out":
                n["status"] = "cancelled" if cancelled else ("failed" if error else "completed")
                n["finished_at"] = now_ms
                n["output"] = final_output
                n["output_preview"] = final_output[:240]
                n["error"] = error
                n["activity"] = (
                    "İptal edildi"
                    if cancelled
                    else (f"❌ Hata: {str(error)[:100]}" if error else "✅ Ana agent sentezi tamamladı")
                )
            elif n["status"] == "running":
                # A child still marked running when parent finished did not report clean completion
                n["status"] = "cancelled" if cancelled else "failed"
                n["finished_at"] = now_ms
                if not cancelled:
                    had_failed_child = True
                    n["error"] = n.get("error") or "Alt agent tamamlanma bildirimi göndermeden sonlandı."
                    n["activity"] = "❌ Alt agent yarım kaldı / zaman aşımı"
            elif n["status"] == "failed":
                had_failed_child = True
        overall_status = "cancelled" if cancelled else ("failed" if (error or had_failed_child) else "completed")
        updated = self.db.update_team_run(
            tr_id,
            status=overall_status,
            nodes=nodes,
            edges=edges,
            finished_at=now_ms,
        )
        await self.broadcast(
            {
                "type": "team_run_finished",
                "thread_id": ctx["thread_id"],
                "team_run": updated,
            }
        )

    async def upsert_autonomous_team_node(self, token: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        ctx = self._team_bridge_tokens.get(token)
        if not ctx:
            return None
        thread_id = ctx["thread_id"]
        now_ms = int(time.time() * 1000)
        created_new_run = False

        if not ctx.get("team_run_id"):
            root_node = {
                "id": "root",
                "kind": "coordinator_in",
                "role": "Ana Agent",
                "icon": "🎯",
                "provider": ctx["provider"],
                "model": ctx.get("model"),
                "effort": "medium",
                "task": ctx["goal"],
                "depends_on": [],
                "status": "completed",
                "waiting_for": [],
                "activity": "Alt agent'lara görev delege etti",
                "tool_events": [],
                "output": ctx["goal"],
                "output_preview": ctx["goal"][:200],
                "error": None,
                "started_at": now_ms,
                "finished_at": now_ms,
            }
            synth_node = {
                "id": "synth",
                "kind": "coordinator_out",
                "role": "Ana Agent (Sonuç)",
                "icon": "🧠",
                "provider": ctx["provider"],
                "model": ctx.get("model"),
                "effort": "medium",
                "task": "Alt agent çıktılarını birleştiriyor",
                "depends_on": [],
                "status": "waiting",
                "waiting_for": [],
                "activity": "Alt agent sonuçları bekleniyor...",
                "tool_events": [],
                "output": "",
                "output_preview": "",
                "error": None,
                "started_at": None,
                "finished_at": None,
            }
            ctx["nodes"] = [root_node, synth_node]
            ctx["edges"] = []
            tr = self.db.create_team_run(
                thread_id=thread_id,
                title=f"Otonom Ekip: {ctx['goal'][:52]}",
                goal=ctx["goal"],
                nodes=ctx["nodes"],
                edges=ctx["edges"],
                origin="autonomous",
                coordinator_provider=ctx["provider"],
                coordinator_model=ctx.get("model"),
            )
            ctx["team_run_id"] = tr["id"]
            created_new_run = True

        nodes: list[dict[str, Any]] = ctx["nodes"]
        node_id = str(payload.get("node_id") or f"sub_{uuid.uuid4().hex[:6]}")
        existing = next((n for n in nodes if n["id"] == node_id), None)
        if existing is None:
            new_node = {
                "id": node_id,
                "kind": "worker",
                "role": str(payload.get("role") or "Alt Agent")[:48],
                "icon": str(payload.get("icon") or "🤖")[:4],
                "provider": str(payload.get("provider") or "claude"),
                "model": payload.get("model"),
                "effort": payload.get("effort") or "medium",
                "task": str(payload.get("task") or ""),
                "depends_on": ["root"],
                "status": str(payload.get("status") or "running"),
                "waiting_for": [],
                "activity": str(payload.get("activity") or "⚡ Çalışıyor..."),
                "tool_events": [],
                "output": str(payload.get("output") or ""),
                "output_preview": str(payload.get("output") or "")[:240],
                "error": payload.get("error"),
                "started_at": now_ms,
                "finished_at": None,
            }
            # Insert before synth node
            synth_idx = next((i for i, n in enumerate(nodes) if n["id"] == "synth"), len(nodes))
            nodes.insert(synth_idx, new_node)
            synth = next((n for n in nodes if n["id"] == "synth"), None)
            if synth and node_id not in synth["depends_on"]:
                synth["depends_on"].append(node_id)
            target_node = new_node
        else:
            for k in ("status", "activity", "output", "error"):
                if k in payload and payload[k] is not None:
                    existing[k] = payload[k]
            if payload.get("output"):
                existing["output_preview"] = str(payload["output"])[:240]
            if payload.get("status") in ("completed", "failed", "cancelled"):
                existing["finished_at"] = now_ms
            target_node = existing

        edges = self._build_team_edges(nodes)
        ctx["edges"] = edges
        self._compute_waiting_labels(nodes)
        updated_tr = self.db.update_team_run(ctx["team_run_id"], nodes=nodes, edges=edges)

        if created_new_run:
            await self.broadcast(
                {
                    "type": "team_run_started",
                    "thread_id": thread_id,
                    "team_run": updated_tr,
                }
            )
        else:
            await self.broadcast(
                {
                    "type": "team_node_updated",
                    "thread_id": thread_id,
                    "team_run_id": ctx["team_run_id"],
                    "node": target_node,
                    "nodes": nodes,
                    "edges": edges,
                }
            )
        return updated_tr
