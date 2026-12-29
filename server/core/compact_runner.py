from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from typing import TYPE_CHECKING, Any

from aiohttp import web

logger = logging.getLogger(__name__)

from server.handoff import (
    build_local_structured_summary,
    estimate_tokens,
    format_verbatim_messages,
)
from server.types import VALID_PROVIDERS

if TYPE_CHECKING:
    from server.core.hub import OrchestratorHub


class CompactRunnerMixin:
    """Thread context compaction (/compact) engine for OrchestratorHub."""

    async def compact_thread(
        self,
        thread_id: str,
        provider: str | None = None,
        use_ai: bool = True,
        focus_note: str | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        """
        Gemini / Antigravity benzeri /compact işlemi:
        - Konuşma geçmişini yoğun, yapılandırılmış bir bağlam özetine sıkıştırır.
        - Eski şişmiş CLI oturumlarını (--resume) sıfırlar.
        - Sonraki mesajda sıfırdan temiz oturum + sadece sıkıştırılmış özet ile devam edilmesini sağlar.
        - Sohbete görsel bir sistem kartı (role='system') ekler.
        """
        if thread_id in self.active_runs or thread_id in self.compacting_threads:
            raise web.HTTPConflict(
                text=json.dumps(
                    {"error": "Bu sohbette aktif bir yanıt veya /compact işlemi sürerken yeni /compact çalıştırılamaz."},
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

        self.compacting_threads.add(thread_id)
        try:
            return await self._run_compact_thread(
                thread_id=thread_id,
                thread=thread,
                provider=provider,
                use_ai=use_ai,
                focus_note=focus_note,
                model=model,
            )
        finally:
            self.compacting_threads.discard(thread_id)

    async def _run_compact_thread(
        self,
        *,
        thread_id: str,
        thread: Any,
        provider: str | None = None,
        use_ai: bool = True,
        focus_note: str | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:

        all_msgs = self.db.list_messages(thread_id)
        clean_msgs = [
            m
            for m in all_msgs
            if m.role in ("user", "assistant")
            and m.content.strip()
            and not m.content.strip().startswith("**Hata (")
        ]
        if not clean_msgs:
            return {
                "compacted": False,
                "error": "Sıkıştırılacak yeterli sohbet mesajı bulunmuyor.",
                "thread": thread.to_dict(),
            }

        prev_anchor = int(getattr(thread, "compacted_after_seq", 0) or 0)
        new_since_compact = [m for m in clean_msgs if m.seq > prev_anchor] if prev_anchor > 0 else clean_msgs
        if not new_since_compact:
            return {
                "compacted": False,
                "error": "Sohbet zaten son mesaja kadar sıkıştırılmış durumda.",
                "thread": thread.to_dict(),
            }

        before_tokens = sum(estimate_tokens(m.content) for m in new_since_compact)
        if prev_anchor > 0 and thread.rolling_summary:
            before_tokens += estimate_tokens(thread.rolling_summary)

        # Build recency-first source material (with 2-stage hierarchical compact for huge chats!)
        source_blocks: list[str] = []
        if prev_anchor > 0 and thread.rolling_summary:
            source_blocks.append(
                f"## Önceki Sıkıştırılmış Özet\n{thread.rolling_summary.strip()[:4500]}"
            )
        raw_transcript = format_verbatim_messages(new_since_compact)
        budget_left = max(12000, 21000 - sum(len(b) for b in source_blocks))

        local_fallback = (
            ((thread.rolling_summary or "").strip() + "\n\n" if prev_anchor > 0 and thread.rolling_summary else "")
            + build_local_structured_summary(new_since_compact[-40:])
        ).strip()

        final_summary = local_fallback
        engine_label = "Yerel Hızlı Sıkıştırma (0 Token)"
        ai_fallback_error: str | None = None

        # Use explicitly requested provider (or current thread's active provider — never force Gemini!)
        chosen_provider = (
            provider
            if provider in VALID_PROVIDERS
            else (thread.active_provider if thread.active_provider in VALID_PROVIDERS else "gemini")
        )
        if use_ai:
            adapter = self.adapters.get(chosen_provider)
            if not adapter or not adapter.resolve_binary():
                chosen_provider = thread.active_provider
                adapter = self.adapters.get(chosen_provider)
            if not (adapter and adapter.resolve_binary()):
                ai_fallback_error = f"Seçilen AI CLI aracı ({chosen_provider}) bulunamadı; yerel özet kullanıldı."
                engine_label = "Yerel Hızlı Sıkıştırma (AI CLI bulunamadı — yedek)"
            else:
                if model and str(model).strip():
                    chosen_model = str(model).strip()
                elif chosen_provider == "gemini":
                    chosen_model = "gemini-4-hydrogen"
                elif chosen_provider == thread.active_provider and thread.active_model:
                    chosen_model = thread.active_model
                else:
                    chosen_model = None

                async def _noop(_ev: dict[str, Any]) -> None:
                    return None

                if len(raw_transcript) <= budget_left:
                    source_blocks.append(f"## Tüm Konuşma Mesajları\n{raw_transcript}")
                else:
                    # 2-STAGE HIERARCHICAL COMPACT for huge chats (preserves MUCH more detail!)
                    recent_budget = 14800
                    recent_msgs = []
                    recent_chars = 0
                    for m in reversed(new_since_compact):
                        chunk = format_verbatim_messages([m])
                        if recent_msgs and recent_chars + len(chunk) > recent_budget:
                            break
                        if not recent_msgs and len(chunk) > recent_budget:
                            recent_msgs.append(m)
                            recent_chars = recent_budget
                            break
                        recent_msgs.append(m)
                        recent_chars += len(chunk)
                    recent_msgs.reverse()
                    recent_count = len(recent_msgs)
                    older_msgs = (
                        new_since_compact[:-recent_count]
                        if recent_count < len(new_since_compact)
                        else []
                    )

                    # Stage 1: Deep AI synthesis of older + middle milestones
                    older_digest = ""
                    if older_msgs:
                        target_samples = min(len(older_msgs), 55)
                        step = len(older_msgs) / target_samples
                        sampled = [
                            older_msgs[min(len(older_msgs) - 1, int(i * step))]
                            for i in range(target_samples)
                        ]
                        sampled_text = build_local_structured_summary(sampled)
                        if len(sampled_text) > 19500:
                            sampled_text = sampled_text[:3000] + "\n...\n" + sampled_text[-16000:]
                        stage1_prompt = (
                            "SİSTEM GÖREVİ (1. AŞAMA — GEÇMİŞ ARŞİV ÖZETLEME; SOHBETE CEVAP VERME!):\n"
                            "Aşağıdaki eski/orta aşama sohbet kayıtlarından tüm önemli teknik kararları, "
                            "incelenen makaleleri/kaynakları, formülleri, sayısal parametreleri, devre/kod/dosya adlarını "
                            "ve elenen/seçilen alternatifleri kronolojik maddeler halinde yoğun ama kapsamlı (800-1400 kelime) özetle.\n"
                            "Kullanıcıya soru sorma, sadece teknik özet yaz.\n\n"
                            f"<eski_gecmis>\n{sampled_text}\n</eski_gecmis>\n\n"
                            "HATIRLATMA: Sadece teknik geçmiş özetini yaz, sohbete cevap verme."
                        )
                        try:
                            s1 = await adapter.run_turn(
                                run_id=f"compact-s1-{uuid.uuid4()}",
                                prompt=stage1_prompt,
                                cwd=str(self.db.chat_sandbox_dir),
                                mode="chat",
                                resume_session_id=None,
                                on_event=_noop,
                                model=chosen_model,
                                reasoning_effort="medium" if chosen_provider == "gemini" else None,
                                approval_policy="ask",
                            )
                            s1_err = getattr(s1, "error", None)
                            s1_rc = getattr(s1, "exit_code", 0)
                            s1_cancel = bool(getattr(s1, "cancelled", False))
                            if not s1_err and not s1_cancel and (s1_rc in (0, None)) and s1.text.strip():
                                older_digest = s1.text.strip()[:6500]
                            else:
                                logger.warning(
                                    "AI /compact stage-1 failed for thread=%s provider=%s: err=%s rc=%s cancelled=%s",
                                    thread_id,
                                    chosen_provider,
                                    s1_err,
                                    s1_rc,
                                    s1_cancel,
                                )
                                older_digest = sampled_text[-5500:]
                        except Exception as s1_exc:
                            logger.warning("AI /compact stage-1 exception for thread=%s: %s", thread_id, s1_exc)
                            older_digest = sampled_text[-5500:]

                    if older_digest:
                        source_blocks.append(
                            f"## Önceki & Orta Aşamaların Detaylı Özeti (1. Aşama)\n{older_digest}"
                        )

                    recent_verbatim = format_verbatim_messages(recent_msgs)
                    if len(recent_verbatim) > recent_budget:
                        recent_verbatim = recent_verbatim[-recent_budget:]
                    source_blocks.append(
                        f"## EN GÜNCEL MESAJLAR (Son {recent_count} mesaj — EN YÜKSEK ÖNCELİK)\n{recent_verbatim}"
                    )

                source_text = "\n\n".join(source_blocks)
                focus_instruction = (
                    f"\n- Kullanıcının özel odak talimatı: {focus_note.strip()}"
                    if focus_note and focus_note.strip()
                    else ""
                )
                compact_prompt = (
                    "SİSTEM GÖREVİ (/compact GENİŞ TEKNİK DEVİR ÖZETİ — SOHBETE DEVAM ETME!):\n"
                    "Aşağıdaki <konusma_gecmisi> bir sohbetin arşividir. Kullanıcıya soru sorma, selam verme, sohbete cevap verme!\n"
                    "Yalnızca başka bir yapay zekanın bu sohbeti kaldığı yerden HİÇBİR KRİTİK TEKNİK AYRINTI KAYBETMEDEN "
                    "devralabilmesi için **GENİŞ, DERİN VE YAPILANDIRILMIŞ TEKNİK DEVİR ÖZETİ** yaz.\n"
                    "KURALLAR:\n"
                    "- Yüzeysel/kısa geçme! Önemli tüm sayısal değerleri, frekans/süre/bit/tolerans hesaplarını, "
                    "formülleri (LaTeX), devre topolojilerini, PDK/kütüphane/hücre/dosya adlarını, referans makaleleri, "
                    "neden X yerine Y seçildiğini ve son açık soruyu eksiksiz koru.\n"
                    "- EN GÜNCEL MESAJLAR bölümüne en yüksek ağırlığı ver; önceki aşamaları da 4. başlıkta bütünlüklü aktar.\n"
                    "- Hedef uzunluk: Uzun teknik sohbetlerde 1800-3500 token (doyurucu, eksiksiz, gereksiz tekrarsız).\n"
                    "- Yanıtı doğrudan şu 5 Markdown başlığıyla Türkçe yaz:\n"
                    "  ### 1) Güncel Aktif Konu & Hedef Spesifikasyonlar\n"
                    "  ### 2) Kesinleşen Mimari, Formüller & Teknik Parametreler\n"
                    "  ### 3) Tartışılan Alternatifler, Alınan Kararlar & Gerekçeleri\n"
                    "  ### 4) Önceki Aşamaların & Kaynakların Kronolojik Özeti\n"
                    "  ### 5) Tam Kaldığımız Yer, Açık Sorular & Sonraki Adım"
                    f"{focus_instruction}\n\n"
                    f"<konusma_gecmisi>\n{source_text}\n</konusma_gecmisi>\n\n"
                    "HATIRLATMA: Yukarıdaki sohbete cevap verme veya kullanıcıya soru sorma; YALNIZCA istenen 5 başlık altında "
                    "geniş, kapsamlı ve teknik açıdan eksiksiz devir özetini yaz."
                )

                try:
                    res = await adapter.run_turn(
                        run_id=f"compact-{uuid.uuid4()}",
                        prompt=compact_prompt,
                        cwd=str(self.db.chat_sandbox_dir),
                        mode="chat",
                        resume_session_id=None,
                        on_event=_noop,
                        model=chosen_model,
                        reasoning_effort="medium" if chosen_provider == "gemini" else None,
                        approval_policy="ask",
                    )
                    res_err = getattr(res, "error", None)
                    res_rc = getattr(res, "exit_code", 0)
                    res_cancel = bool(getattr(res, "cancelled", False))
                    if res_err or res_cancel or (res_rc not in (0, None)):
                        err_detail = str(res_err or ("iptal edildi" if res_cancel else f"çıkış kodu {res_rc}"))
                        logger.warning(
                            "AI /compact stage-2 adapter error for thread=%s provider=%s: %s",
                            thread_id,
                            chosen_provider,
                            err_detail,
                        )
                        ai_fallback_error = f"{chosen_provider} özetleme hatası: {err_detail}"
                        engine_label = "Yerel Hızlı Sıkıştırma (AI hatası — yedek)"
                    elif res.text.strip():
                        final_summary = res.text.strip()
                        prov_names = {"gemini": "Gemini", "claude": "Claude", "codex": "ChatGPT"}
                        p_lbl = prov_names.get(chosen_provider, chosen_provider)
                        m_suffix = f" • {chosen_model}" if chosen_model else ""
                        engine_label = f"{p_lbl}{m_suffix} (/compact)"
                    else:
                        ai_fallback_error = "Seçilen AI boş özet döndürdü; yerel özet kullanıldı."
                        engine_label = "Yerel Hızlı Sıkıştırma (AI boş yanıt — yedek)"
                except Exception as exc:
                    logger.warning("AI /compact failed for thread=%s provider=%s: %s", thread_id, chosen_provider, exc)
                    ai_fallback_error = f"{chosen_provider} özetleme hatası: {exc}"
                    engine_label = f"Yerel Hızlı Sıkıştırma (AI hatası — yedek)"

        after_tokens = estimate_tokens(final_summary)
        saved_pct = (
            max(0, min(99, round((1 - (after_tokens / before_tokens)) * 100)))
            if before_tokens > 0
            else 0
        )

        # Save compact summary, clear ALL old native CLI sessions, and append visible system divider
        compact_meta = {
            "type": "compact",
            "engine": engine_label,
            "compacted_messages": len(new_since_compact),
            "before_tokens": before_tokens,
            "after_tokens": after_tokens,
            "saved_pct": saved_pct,
            "focus_note": focus_note.strip() if focus_note and focus_note.strip() else None,
            "fallback_reason": ai_fallback_error,
        }
        sys_msg = self.db.add_message(
            thread_id=thread_id,
            role="system",
            content=final_summary,
            provider=chosen_provider if use_ai else None,
            handoff_meta=compact_meta,
        )
        updated_thread = self.db.update_thread(
            thread_id,
            rolling_summary=final_summary,
            compacted_after_seq=sys_msg.seq,
        )
        self.db.clear_all_provider_sessions(thread_id)

        payload = {
            "compacted": True,
            "summary": final_summary,
            "meta": compact_meta,
            "system_message": sys_msg.to_dict(),
            "thread": updated_thread.to_dict() if updated_thread else thread.to_dict(),
        }
        await self.broadcast({"type": "thread_compacted", **payload})
        return payload
