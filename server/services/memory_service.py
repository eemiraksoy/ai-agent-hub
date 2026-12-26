from __future__ import annotations

import re
from typing import Any

from server.db import HubDatabase
from server.types import Thread

# Common Turkish + English stopwords ignored during automatic FTS5 cross-thread recall
_STOPWORDS: set[str] = {
    "bir", "bu", "şu", "ve", "veya", "ile", "için", "gibi", "daha", "çok", "ama",
    "fakat", "ancak", "çünkü", "nasıl", "neden", "niye", "nedir", "hangi", "kim",
    "ben", "sen", "biz", "siz", "bana", "sana", "bunu", "şunu", "bunun", "onun",
    "olan", "olarak", "kadar", "sonra", "önce", "şimdi", "burada", "orada", "var",
    "yok", "evet", "hayır", "tamam", "lütfen", "hadi", "yap", "yapar", "mısın",
    "misin", "musun", "müsün", "edelim", "yapalım", "istiyorum", "lazım", "gerek",
    "şey", "şeyler", "hakkında", "üzerinde", "ilgili", "mesela", "örneğin", "yani",
    "the", "and", "for", "with", "that", "this", "from", "have", "what", "when",
    "where", "which", "would", "could", "should", "about", "there", "their", "then",
    "into", "your", "just", "like", "make", "please", "help", "can", "you", "how",
}

_MEMORY_TAG_RE = re.compile(
    r"\[\[\s*MEMORY\s*:\s*(global|project)\s*(?:\|\s*(profile|preference|decision|fact|rule)\s*)?\|\s*(.+?)\s*\]\]",
    re.IGNORECASE,
)

_EXPLICIT_USER_MEMORY_PATTERNS: list[re.Pattern[str]] = [
    re.compile(
        r"(?:bunu\s+)?(?:ortak\s+)?haf[ıi]za(?:na|ya)\s+(?:kaydet|ekle|al|yaz)\s*[:\-]?\s*(.+)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:bunu\s+)?unutma\s*[:\-]\s*(.+)",
        re.IGNORECASE,
    ),
    re.compile(
        r"bundan\s+sonra\s+(?:hep|her\s+zaman|daima|art[ıi]k)\s+(.+)",
        re.IGNORECASE,
    ),
    re.compile(
        r"remember\s+(?:that|this)\s*[:\-]?\s*(.+)",
        re.IGNORECASE,
    ),
]


def extract_query_terms(text: str) -> list[str]:
    """Extracts high-signal keywords for fast local FTS5 cross-thread lookup."""
    tokens = re.findall(r"[A-Za-zÇĞİÖŞÜçğıöşü0-9_+-]{3,}", text or "")
    seen: set[str] = set()
    out: list[str] = []
    for tok in tokens:
        low = tok.lower()
        if low in _STOPWORDS or low.isdigit():
            continue
        if low not in seen:
            seen.add(low)
            out.append(tok)
    return out[:10]


def extract_and_strip_memory_tags(text: str) -> tuple[str, list[dict[str, str]]]:
    """
    Parses invisible [[MEMORY:global|...]] / [[MEMORY:project|...]] tags emitted by
    Gemini, Claude, or ChatGPT and strips them cleanly from the displayed reply.
    """
    raw = text or ""
    found: list[dict[str, str]] = []
    for m in _MEMORY_TAG_RE.finditer(raw):
        scope = m.group(1).lower().strip()
        cat = (m.group(2) or "fact").lower().strip()
        content = " ".join((m.group(3) or "").strip().split())
        if len(content) >= 5:
            found.append({"scope": scope, "category": cat, "content": content})

    if not found:
        return raw, []

    cleaned = _MEMORY_TAG_RE.sub("", raw)
    # Clean leftover empty trailing lines caused by stripped tags
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned, found


def extract_explicit_user_memories(
    user_message: str, project_name: str | None = None
) -> list[dict[str, str]]:
    """Detects explicit user instructions like 'Hafızaya kaydet: ...' or 'Bundan sonra hep ...'."""
    text = (user_message or "").strip()
    if not text or len(text) > 1200:
        return []
    out: list[dict[str, str]] = []
    for pat in _EXPLICIT_USER_MEMORY_PATTERNS:
        m = pat.search(text)
        if m:
            captured = " ".join(m.group(1).strip().splitlines()).strip(" .\"'")
            if len(captured) >= 6:
                scope = "project" if (project_name and "proje" in text.lower()) else "global"
                out.append(
                    {
                        "scope": scope,
                        "category": "preference" if "bundan sonra" in text.lower() else "fact",
                        "content": captured[:350],
                    }
                )
            break
    return out


def build_referenced_thread_digest(
    db: HubDatabase, thread_id: str, max_chars: int = 4500
) -> str | None:
    """Builds a compact, high-signal digest of a past thread referenced via @Sohbet."""
    th = db.get_thread(thread_id)
    if not th:
        return None
    msgs = [m for m in db.list_messages(thread_id) if m.role in ("user", "assistant") and (m.content or "").strip()]
    if not msgs and not th.rolling_summary:
        return None

    prov_labels = {"gemini": "Gemini", "claude": "Claude", "codex": "ChatGPT"}
    header = f"### Referans Sohbet: {th.title}"
    if th.project_name:
        header += f" (Proje: {th.project_name})"

    parts: list[str] = [header]
    budget = max_chars - len(header) - 40

    if th.rolling_summary and th.rolling_summary.strip():
        summ = th.rolling_summary.strip()[: min(1400, budget // 2)]
        parts.append(f"**Sohbet Özeti:**\n{summ}")
        budget -= len(summ) + 25

    # Include recent turns (and first user turn if thread is long) within budget
    selected: list[Any] = []
    if len(msgs) > 8:
        selected.append(msgs[0])
        selected.extend(msgs[-7:])
    else:
        selected = msgs

    lines: list[str] = []
    used = 0
    for m in selected:
        who = "Kullanıcı" if m.role == "user" else prov_labels.get(m.provider or "", m.provider or "AI")
        snippet = (m.content or "").strip()
        if len(snippet) > 900:
            snippet = snippet[:900].rstrip() + "…"
        entry = f"- **{who}:** {snippet}"
        if used + len(entry) > budget and lines:
            break
        lines.append(entry)
        used += len(entry)

    if lines:
        parts.append("\n".join(lines))
    return "\n\n".join(parts)


def build_shared_memory_context(
    db: HubDatabase,
    thread: Thread,
    user_message: str,
    referenced_thread_ids: list[str] | None = None,
    include_memory_profile: bool = True,
) -> tuple[str, dict[str, Any]]:
    """
    Compiles Relay's unified Cross-AI Shared Memory context:
    1. Global + Project persistent memories (shared by Gemini, Claude, and ChatGPT) +
       zero-cost [[MEMORY:...]] auto-learning instruction.
    2. Explicit @Sohbet referenced past threads (full compact digest).
    3. Automatic lightweight SQLite FTS5 recall from other past threads (toggleable).
    """
    blocks: list[str] = []
    meta: dict[str, Any] = {
        "global_memories_count": 0,
        "project_memories_count": 0,
        "referenced_threads": [],
        "auto_recalled_threads": [],
    }

    auto_memory_enabled = db.get_setting("shared_memory_enabled", True)
    auto_recall_enabled = db.get_setting("auto_cross_thread_recall", True)

    # 1. Shared Global + Project Memories
    if include_memory_profile and auto_memory_enabled:
        global_mems = db.list_memories(scope="global")[:25]
        proj_mems = (
            db.list_memories(scope="project", project_name=thread.project_name)[:20]
            if thread.project_name
            else []
        )
        meta["global_memories_count"] = len(global_mems)
        meta["project_memories_count"] = len(proj_mems)

        mem_lines: list[str] = []
        if global_mems:
            mem_lines.append("#### Kullanıcı Hakkında Kalıcı Bilgiler & Tercihler (Tüm AI'lar Ortak):")
            for m in global_mems:
                mem_lines.append(f"- {m['content']}")
        if proj_mems:
            mem_lines.append(f"\n#### '{thread.project_name}' Projesi Ortak Hafızası:")
            for m in proj_mems:
                mem_lines.append(f"- {m['content']}")

        auto_learn_note = (
            "\n[Otomatik Ortak Hafıza Kuralı: Kullanıcı kendisi, kalıcı çalışma tercihleri, "
            "tekrar uyarılacak kurallar veya proje kararları hakkında gelecek sohbetlerde de "
            "hatırlanması gereken YENİ ve kalıcı bir bilgi paylaşırsa, yanıtının en sonuna "
            "tek satırda `[[MEMORY:global|kısa net bilgi]]` veya proje kararıysa "
            "`[[MEMORY:project|kısa net bilgi]]` ekle. Geçici soru/detaylar için ASLA ekleme.]"
        )
        mem_body = ("\n".join(mem_lines) + "\n" if mem_lines else "") + auto_learn_note
        blocks.append(f"<ortak_hafiza>\n{mem_body.strip()}\n</ortak_hafiza>")

    # 2. Explicit @Sohbet Referenced Threads
    clean_ref_ids: list[str] = []
    for rid in referenced_thread_ids or []:
        s = str(rid or "").strip()
        if s and s != thread.id and s not in clean_ref_ids:
            clean_ref_ids.append(s)

    if clean_ref_ids:
        digests: list[str] = []
        for rid in clean_ref_ids[:4]:
            d = build_referenced_thread_digest(db, rid, max_chars=4200)
            if d:
                digests.append(d)
                th_obj = db.get_thread(rid)
                meta["referenced_threads"].append(
                    {"id": rid, "title": th_obj.title if th_obj else rid}
                )
        if digests:
            blocks.append(
                "<referans_sohbetler>\n"
                "Kullanıcı bu soruda aşağıdaki geçmiş sohbet(ler)e açıkça referans verdi. "
                "Bu geçmiş bilgileri bağlam olarak kullan:\n\n"
                + "\n\n---\n\n".join(digests)
                + "\n</referans_sohbetler>"
            )

    # 3. Automatic Lightweight Cross-Thread Recall via SQLite FTS5
    if auto_recall_enabled and len((user_message or "").strip()) >= 12:
        terms = extract_query_terms(user_message)
        if len(terms) >= 2:
            hits = db.search_messages_fts(
                terms=terms,
                exclude_thread_id=thread.id,
                prefer_project_name=thread.project_name,
                limit=3,
            )
            # Exclude threads already explicitly referenced via @
            hits = [h for h in hits if h["thread_id"] not in clean_ref_ids]
            if hits:
                recall_lines: list[str] = []
                total_len = 0
                for h in hits:
                    excerpt = " ".join((h["content"] or "").split())[:420]
                    if len(excerpt) < 20:
                        continue
                    proj_tag = f" • Proje: {h['project_name']}" if h.get("project_name") else ""
                    line = f"- **{h['thread_title']}**{proj_tag}: {excerpt}"
                    if total_len + len(line) > 1400 and recall_lines:
                        break
                    recall_lines.append(line)
                    total_len += len(line)
                    meta["auto_recalled_threads"].append(
                        {"id": h["thread_id"], "title": h["thread_title"]}
                    )
                if recall_lines:
                    blocks.append(
                        "<ilgili_gecmis_sohbetler>\n"
                        "Kullanıcının diğer sohbetlerinden alakalı olabilecek kısa notlar "
                        "(yalnızca gerçekten ilgiliyse faydalan, ilgisizse yok say):\n"
                        + "\n".join(recall_lines)
                        + "\n</ilgili_gecmis_sohbetler>"
                    )

    if not blocks:
        return "", meta
    return "\n\n".join(blocks), meta
