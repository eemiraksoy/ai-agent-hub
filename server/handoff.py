from __future__ import annotations

import re
from server.types import HandoffResult, HandoffStrategy, Message, ProviderSession, Thread

PROVIDER_LABELS_CHAT = {
    "gemini": "Gemini",
    "claude": "Claude",
    "codex": "ChatGPT",
}

PROVIDER_LABELS_AGENT = {
    "gemini": "Gemini Agent",
    "claude": "Claude Agent",
    "codex": "Codex Agent",
}


def get_provider_display_label(provider: str | None, mode: str = "chat") -> str:
    if not provider:
        return "Asistan"
    table = PROVIDER_LABELS_AGENT if mode == "agent" else PROVIDER_LABELS_CHAT
    return table.get(provider, provider.capitalize())

CODE_BLOCK_RE = re.compile(r"```([a-zA-Z0-9_+-]*)\n([\s\S]*?)```", re.MULTILINE)


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, round(len(text) / 3.8))


def _speaker_label(msg: Message, mode: str = "chat") -> str:
    if msg.role == "user":
        return "Kullanıcı"
    if msg.provider:
        return get_provider_display_label(msg.provider, mode)
    return "Asistan"


def compress_message_for_summary(content: str, max_chars: int = 340) -> str:
    """Kod bloklarını kısa imzalara dönüştürür ve uzun açıklamaları sıkıştırır (0 token maliyeti)."""
    if not content:
        return ""

    def _replace_code(match: re.Match[str]) -> str:
        lang = match.group(1) or "kod"
        body = match.group(2).strip()
        lines = body.splitlines()
        first_line = lines[0].strip()[:60] if lines else ""
        return f" [{lang} kod bloğu, {len(lines)} satır: {first_line}] "

    cleaned = CODE_BLOCK_RE.sub(_replace_code, content)
    # Keep important bullet/header lines or first sentences
    lines = [ln.strip() for ln in cleaned.splitlines() if ln.strip()]
    important: list[str] = []
    total = 0
    for ln in lines:
        if total + len(ln) > max_chars and important:
            break
        important.append(ln)
        total += len(ln)
    joined = " | ".join(important)
    if len(joined) > max_chars:
        return joined[: max_chars - 1] + "…"
    return joined


def build_local_structured_summary(messages: list[Message]) -> str:
    """Önceki mesajlardan kural tabanlı hızlı yapılandırılmış özet üretir."""
    entries: list[str] = []
    for msg in messages:
        if msg.role == "system" or not msg.content.strip():
            continue
        speaker = _speaker_label(msg)
        snippet = compress_message_for_summary(msg.content)
        file_note = ""
        if msg.modified_files:
            file_note = f" (Değişen dosyalar: {', '.join(msg.modified_files[:5])})"
        entries.append(f"- [{speaker}]: {snippet}{file_note}")
    return "\n".join(entries)


def format_verbatim_messages(messages: list[Message]) -> str:
    blocks: list[str] = []
    for msg in messages:
        if msg.role == "system" or not msg.content.strip():
            continue
        speaker = _speaker_label(msg)
        meta_parts: list[str] = []
        if msg.modified_files:
            meta_parts.append(f"Değişen dosyalar: {', '.join(msg.modified_files)}")
        header = f"### [{speaker}]" + (f" ({'; '.join(meta_parts)})" if meta_parts else "")
        blocks.append(f"{header}\n{msg.content.strip()}")
    return "\n\n".join(blocks)


def collect_modified_files(
    messages: list[Message], workspace_modified_files: list[str] | None = None
) -> list[str]:
    seen: list[str] = []
    for msg in messages:
        for f in msg.modified_files:
            if f not in seen:
                seen.append(f)
    for f in workspace_modified_files or []:
        if f not in seen:
            seen.append(f)
    return seen


def build_handoff_prompt(
    thread: Thread,
    prior_messages: list[Message],
    current_user_message: str,
    target_provider: str,
    provider_session: ProviderSession | None,
    strategy_override: HandoffStrategy | None = None,
    workspace_modified_files: list[str] | None = None,
    force_no_resume: bool = False,
    project_instructions: str | None = None,
) -> HandoffResult:
    """
    Aynı modelle devam ediliyorsa native --resume kullanır (0 ek geçmiş yükü).
    Başka bir modele geçildiyse:
      - Hedef model hiç konuşmadıysa tüm geçmiş üzerinden 'full' veya 'smart' devir yapar.
      - Hedef model daha önce konuştuysa sadece o andan sonra diğer AI'larla yapılan 'delta' mesajları aktarır!
    """
    clean_prior = [
        m
        for m in prior_messages
        if m.role in ("user", "assistant")
        and m.content.strip()
        and not m.content.strip().startswith("**Hata (")
    ]
    compacted_seq = int(getattr(thread, "compacted_after_seq", 0) or 0)
    has_compact_anchor = bool(compacted_seq > 0 and (thread.rolling_summary or "").strip())

    # Eğer sohbet /compact ile sıkıştırıldıysa, compact noktasından önceki eski mesajları
    # artık ham haliyle taşımıyoruz; sadece compact özeti + compact sonrası mesajlar kullanılır!
    if has_compact_anchor:
        effective_prior = [m for m in clean_prior if m.seq > compacted_seq]
    else:
        effective_prior = clean_prior

    last_assistant = next(
        (m for m in reversed(effective_prior or clean_prior) if m.role == "assistant"),
        None,
    )
    last_provider = last_assistant.provider if last_assistant else None

    # 1. Yeni sohbetin ilk mesajı (ve compact özeti yok)
    if not effective_prior and not has_compact_anchor:
        prompt = _apply_mode_framing(thread, current_user_message, project_instructions)
        return HandoffResult(
            final_prompt=prompt,
            used_resume_session_id=None,
            handoff_applied=False,
            strategy_used="fresh_start",
            from_provider=None,
            to_provider=target_provider,
            delta_message_count=0,
            estimated_handoff_tokens=0,
        )

    last_seq = effective_prior[-1].seq if effective_prior else compacted_seq
    can_resume = (
        not force_no_resume
        and provider_session is not None
        and bool(provider_session.native_session_id)
        and (not has_compact_anchor or provider_session.last_synced_seq > compacted_seq)
    )

    # 2. Aynı AI ile kesintisiz devam (ör. 1..10. mesajlar hep Gemini) -> 0 ek bağlam yükü!
    if can_resume and provider_session is not None and provider_session.last_synced_seq >= last_seq:
        return HandoffResult(
            final_prompt=current_user_message,
            used_resume_session_id=provider_session.native_session_id,
            handoff_applied=False,
            strategy_used="native_resume",
            from_provider=target_provider,
            to_provider=target_provider,
            delta_message_count=0,
            estimated_handoff_tokens=0,
        )

    # 3. Model değişimi, compact sonrası ilk temiz oturum veya eski dış sohbetten devam
    if can_resume and provider_session is not None and provider_session.last_synced_seq > 0:
        unseen = [m for m in effective_prior if m.seq > provider_session.last_synced_seq]
        is_delta = True
        resume_id = provider_session.native_session_id
    else:
        unseen = effective_prior
        is_delta = False
        resume_id = None

    strategy = strategy_override or thread.handoff_strategy or "auto"
    total_unseen_chars = sum(len(m.content) for m in unseen)

    # Kullanıcı /compact yapmadıysa sohbeti erkenden kırpma!
    # Modern modellerin (GPT-6.3, Claude 5.6, Gemini 4) 200K-1M bağlamı var:
    # ~480.000 karaktere (~125K token) kadar TÜM geçmiş kelimesi kelimesine aktarılır.
    # Bundan bile büyük dev sohbetlerde (ör. 350+ mesaj) sondan geriye doğru ~360.000 karakterlik
    # en güncel mesajların TAMAMI eksiksiz verilir; yalnızca en eski kısım özetlenir.
    MAX_AUTO_FULL_CHARS = 480_000
    RECENT_VERBATIM_BUDGET_CHARS = 360_000

    if strategy == "auto":
        use_smart = total_unseen_chars > MAX_AUTO_FULL_CHARS
    else:
        use_smart = strategy == "smart"

    modified_files = collect_modified_files(unseen, workspace_modified_files)
    target_label = get_provider_display_label(target_provider, thread.mode)
    from_label = (
        get_provider_display_label(last_provider, thread.mode)
        if last_provider
        else "Önceki AI"
    )

    sections: list[str] = []
    summary_preview: str | None = None

    if has_compact_anchor and not is_delta:
        compact_text = (thread.rolling_summary or "").strip()
        summary_preview = compact_text[:280] + ("…" if len(compact_text) > 280 else "")
        sections.append(
            f"## Sıkıştırılmış Sohbet Özeti (/compact)\n{compact_text}"
        )
        if unseen:
            if not use_smart or len(unseen) <= 3:
                sections.append(
                    f"## Sıkıştırma Sonrası Mesajlar\n{format_verbatim_messages(unseen)}"
                )
            else:
                older = unseen[:-3]
                recent = unseen[-3:]
                sections.append(
                    f"## Sıkıştırma Sonrası Ara Özet ({len(older)} mesaj)\n{build_local_structured_summary(older)}"
                )
                sections.append(
                    f"## Son {len(recent)} Mesaj (Tam Metin)\n{format_verbatim_messages(recent)}"
                )
        strategy_used = "compacted"
    elif not use_smart or len(unseen) <= 3:
        # TAM GEÇMİŞ AKTARIMI (veya kısa delta)
        verbatim = format_verbatim_messages(unseen)
        sections.append(f"## Konuşma Geçmişi (Tam Aktarım)\n{verbatim}")
        strategy_used = "delta_full" if is_delta else "full"
    else:
        # AKILLI BAĞLAM DEVRİ:
        # Sondan geriye doğru mümkün olan en fazla güncel mesajı (bütçe dahilinde TAM METİN) koru;
        # yalnızca bütçeyi aşan en eski mesajları sıkıştır. (Elle "smart" seçildiyse en az son 3 mesaj.)
        if strategy == "smart":
            recent_count = min(len(unseen), 3)
        else:
            # Always keep at least the latest 1 message verbatim; add older messages
            # strictly within RECENT_VERBATIM_BUDGET_CHARS so huge messages never overflow!
            recent_count = 0
            acc_chars = 0
            for m in reversed(unseen):
                mlen = len(m.content or "")
                if recent_count >= 1 and (acc_chars + mlen) > RECENT_VERBATIM_BUDGET_CHARS:
                    break
                acc_chars += mlen
                recent_count += 1
            recent_count = max(1, min(len(unseen), recent_count))

        older = unseen[:-recent_count] if recent_count < len(unseen) else []
        recent = unseen[-recent_count:]

        if older:
            if thread.rolling_summary and not is_delta:
                older_summary = thread.rolling_summary.strip() + "\n" + build_local_structured_summary(older)
            else:
                older_summary = build_local_structured_summary(older)

            summary_preview = older_summary[:280] + ("…" if len(older_summary) > 280 else "")
            sections.append(
                f"## Çok Eski Mesajların Özeti ({len(older)} mesaj)\n{older_summary}"
            )
        sections.append(
            f"## Son {len(recent)} Mesaj (Eksiksiz Tam Metin)\n{format_verbatim_messages(recent)}"
        )
        strategy_used = "delta_smart" if is_delta else "smart"

    if modified_files:
        files_bullet = "\n".join(f"- `{p}`" for p in modified_files[:25])
        sections.append(f"## Çalışma Alanında Değişen / İlgili Dosyalar\n{files_bullet}")

    handoff_body = "\n\n".join(sections)
    handoff_tokens = estimate_tokens(handoff_body)

    mode_note = (
        f"Şu an SOHBET & DERS ÇALIŞMA modundasın; kodlama ajanı/Codex kimliğiyle değil, doğrudan {target_label} sohbet ve araştırma asistanı olarak dosya değiştirmeden yanıt ver."
        if thread.mode == "chat"
        else f"Şu an PROJE AGENT (Kodlama) modundasın ({target_label}). Çalışma klasörü: {thread.project_path or '.'}"
    )

    is_cross_provider_switch = bool(last_provider and last_provider != target_provider)

    if strategy_used == "compacted" and not is_cross_provider_switch:
        intro = (
            f"Bu oturumda önceki uzun konuşma /compact ile sıkıştırıldı ve yeni temiz oturum başlatıldı. "
            f"{mode_note}\n"
            f"Aşağıdaki <baglam_devri> bloğunu mevcut konuşma hafızan olarak kabul et, "
            f"özeti tekrar etme ve doğrudan <yeni_istek> bölümündeki mesaja yanıt vererek devam et."
        )
    else:
        intro = (
            f"Bu oturum çoklu-AI çalışma alanında devam ediyor. "
            f"Kullanıcı az önce {from_label} modelinden sana ({target_label}) geçiş yaptı. "
            f"{mode_note}\n"
            f"Aşağıdaki <baglam_devri> bloğunu mevcut konuşma hafızan olarak kabul et, "
            f"geçmişi tekrar özetleme ve doğrudan <yeni_istek> bölümündeki mesaja yanıt vererek devam et."
        )

    proj_rule_block = (
        f"<proje_kalici_talimati>\n{project_instructions.strip()}\n</proje_kalici_talimati>\n\n"
        if project_instructions and project_instructions.strip()
        else ""
    )

    final_prompt = (
        f"{intro}\n\n"
        f"{proj_rule_block}"
        f"<baglam_devri>\n{handoff_body}\n</baglam_devri>\n\n"
        f"<yeni_istek>\n{current_user_message.strip()}\n</yeni_istek>"
    )

    return HandoffResult(
        final_prompt=final_prompt,
        used_resume_session_id=resume_id,
        handoff_applied=is_cross_provider_switch or strategy_used == "compacted",
        strategy_used=strategy_used,
        from_provider=last_provider,
        to_provider=target_provider,
        delta_message_count=len(unseen) if unseen else len(clean_prior),
        estimated_handoff_tokens=handoff_tokens,
        summary_preview=summary_preview,
    )


def _apply_mode_framing(
    thread: Thread, user_message: str, project_instructions: str | None = None
) -> str:
    msg = user_message.strip()
    if project_instructions and project_instructions.strip():
        return (
            f"Bu sohbet '{thread.project_name or 'Proje'}' klasörüne bağlıdır. "
            f"Aşağıdaki kalıcı proje talimatlarına uyarak yanıt ver:\n"
            f"<proje_kalici_talimati>\n{project_instructions.strip()}\n</proje_kalici_talimati>\n\n"
            f"{msg}"
        )
    return msg
