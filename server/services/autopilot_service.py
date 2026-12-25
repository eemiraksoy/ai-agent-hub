from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from server.types import VALID_PROVIDERS

LOAD_LEVELS = ("light", "medium", "heavy", "critical")
LOAD_LABELS_TR = {
    "light": "Hafif",
    "medium": "Orta",
    "heavy": "Ağır",
    "critical": "Kritik",
}
PROVIDER_LABELS = {
    "gemini": "Gemini",
    "claude": "Claude",
    "codex": "ChatGPT",
}
EFFORT_ORDER = ["low", "medium", "high", "xhigh", "max"]


def _choose_effort(allowed: list[str], preferred: list[str]) -> str | None:
    if not allowed:
        return None
    for eff in preferred:
        if eff in allowed:
            return eff
    return allowed[0]


def select_model_and_effort(
    provider: str,
    load: str,
    catalog: dict[str, Any],
    *,
    is_review: bool = False,
) -> tuple[str, str | None]:
    """
    İş yüküne (`light` / `medium` / `heavy` / `critical`) veya kontrolcü (`is_review=True`)
    rolüne göre verilen sağlayıcının gerçek kataloğundan en uygun (model_id, reasoning_effort)
    çiftini döndürür.
    """
    models = catalog.get("models") or []
    default_model = str(catalog.get("default_model") or (models[0]["id"] if models else ""))
    by_id = {m["id"]: m for m in models if isinstance(m, dict) and m.get("id")}

    def _find_by_keywords(keywords: list[str]) -> str | None:
        for kw in keywords:
            for m in models:
                mid = str(m.get("id") or "").lower()
                if kw in mid:
                    return str(m["id"])
        return None

    # Identify tier models dynamically from the provider's catalog
    if provider == "gemini":
        light_m = _find_by_keywords(["hydrogen", "flash", "lite"]) or default_model
        med_m = _find_by_keywords(["carbon", "pro"]) or default_model
        smart_m = _find_by_keywords(["neon", "ultra", "carbon"]) or default_model
    elif provider == "claude":
        light_m = _find_by_keywords(["haiku", "sonnet"]) or default_model
        med_m = _find_by_keywords(["sonnet"]) or default_model
        smart_m = _find_by_keywords(["opus", "sonnet"]) or default_model
    else:  # codex / ChatGPT
        # On Codex, keeping the primary model and tuning reasoning_effort preserves prompt cache!
        # Only drop to mini/nano for explicitly light tasks if a mini model exists in catalog.
        light_m = _find_by_keywords(["mini", "nano", "spark"]) or default_model
        med_m = default_model
        smart_m = _find_by_keywords(["astra", "codex", "5.4", "5.3"]) or default_model

    if is_review:
        chosen_model = smart_m
        allowed = (by_id.get(chosen_model) or {}).get("efforts") or []
        chosen_effort = _choose_effort(allowed, ["high", "medium", "xhigh"])
        return chosen_model, chosen_effort

    norm_load = load if load in LOAD_LEVELS else "medium"
    if norm_load == "light":
        chosen_model = light_m
        pref_efforts = ["low", "medium"]
    elif norm_load == "medium":
        chosen_model = med_m
        pref_efforts = ["medium", "low", "high"]
    elif norm_load == "heavy":
        chosen_model = smart_m
        pref_efforts = ["high", "medium", "xhigh"]
    else:  # critical
        chosen_model = smart_m
        pref_efforts = ["xhigh", "high", "max", "medium"]

    allowed = (by_id.get(chosen_model) or {}).get("efforts") or []
    chosen_effort = _choose_effort(allowed, pref_efforts)
    return chosen_model, chosen_effort


def escalate_model_and_effort(
    provider: str,
    current_model: str,
    current_effort: str | None,
    catalog: dict[str, Any],
) -> tuple[str, str | None, bool]:
    """
    Bir faz başarısız olduğunda aynı sağlayıcıda bir üst modele veya bir üst
    düşünme seviyesine yükseltir. `(new_model, new_effort, changed)` döndürür.
    """
    models = catalog.get("models") or []
    by_id = {m["id"]: m for m in models if isinstance(m, dict) and m.get("id")}
    smart_model, smart_effort = select_model_and_effort(provider, "critical", catalog)

    # First try bumping reasoning effort on current model if it's already smart
    if current_model == smart_model:
        allowed = (by_id.get(current_model) or {}).get("efforts") or []
        if current_effort in EFFORT_ORDER and allowed:
            idx = EFFORT_ORDER.index(current_effort)
            for nxt in EFFORT_ORDER[idx + 1 :]:
                if nxt in allowed:
                    return current_model, nxt, True
        return current_model, current_effort, False

    # Otherwise upgrade to the provider's smartest model with high/xhigh effort
    return smart_model, smart_effort, True


def get_provider_5h_quota(
    quotas_payload: dict[str, Any] | None, provider: str
) -> tuple[int | None, str | None]:
    """
    Sağlayıcının 5 saatlik (`hourly`) kalan kota yüzdesini ve yenilenme zamanını (ISO) döndürür.
    `hourly` yoksa `weekly`'ye düşer. Bilinmiyorsa `(None, None)` döndürür.
    """
    if not quotas_payload:
        return None, None
    provs = quotas_payload.get("providers") or {}
    info = provs.get(provider)
    if not isinstance(info, dict) or not info.get("available"):
        return None, None
    bucket = info.get("hourly") or info.get("weekly")
    if not isinstance(bucket, dict):
        return None, None
    rem = bucket.get("remaining_percent")
    if rem is None:
        rem = bucket.get("remaining_pct")
    reset_at = bucket.get("reset_at")
    try:
        rem_int = int(rem) if rem is not None else None
    except Exception:
        rem_int = None
    return rem_int, str(reset_at) if reset_at else None


def pick_available_provider(
    provider_order: list[str],
    quotas_payload: dict[str, Any] | None,
    quota_threshold: int,
    installed_providers: set[str],
    exclude: set[str] | None = None,
) -> str | None:
    exclude = exclude or set()
    for p in provider_order:
        if p not in VALID_PROVIDERS or p not in installed_providers or p in exclude:
            continue
        rem, _ = get_provider_5h_quota(quotas_payload, p)
        if rem is None or rem > quota_threshold:
            return p
    return None


def pick_reviewer_provider(
    provider_order: list[str],
    executor_providers: set[str],
    quotas_payload: dict[str, Any] | None,
    quota_threshold: int,
    installed_providers: set[str],
) -> tuple[str | None, bool]:
    """
    İşi yapan AI'dan FARKLI, kurulu ve kotası > eşik olan ilk sağlayıcıyı seçer.
    `(provider, is_different_ai)` döndürür.
    """
    # 1) Prefer a different provider from the user's priority order
    diff = pick_available_provider(
        provider_order,
        quotas_payload,
        quota_threshold,
        installed_providers,
        exclude=executor_providers,
    )
    if diff:
        return diff, True

    # 2) Also check any other installed provider outside provider_order if available
    all_order = [p for p in ("codex", "gemini", "claude") if p not in provider_order]
    diff_any = pick_available_provider(
        all_order,
        quotas_payload,
        quota_threshold,
        installed_providers,
        exclude=executor_providers,
    )
    if diff_any:
        return diff_any, True

    # 3) Fallback to any available provider in priority order (same AI)
    same = pick_available_provider(
        provider_order,
        quotas_payload,
        quota_threshold,
        installed_providers,
    )
    return same, False


def extract_json_block(text: str) -> dict[str, Any] | None:
    if not text:
        return None
    # Prefer fenced ```json ... ``` blocks (take the last one for review verdicts)
    fenced = re.findall(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", text, re.IGNORECASE)
    for raw in reversed(fenced):
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                return obj
        except Exception:
            continue

    # Fallback: try finding outermost {...}
    starts = [m.start() for m in re.finditer(r"\{", text)]
    for start in reversed(starts):
        depth = 0
        for i in range(start, len(text)):
            ch = text[i]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    candidate = text[start : i + 1]
                    try:
                        obj = json.loads(candidate)
                        if isinstance(obj, dict):
                            return obj
                    except Exception:
                        break
                    break
    return None


VALID_REVIEW_VERDICTS = ("PASS", "NEEDS_FIX", "UNVERIFIED", "FAILED")


def parse_review_verdict(text: str) -> tuple[str, dict[str, Any] | None]:
    """
    Denetçi AI yanıtından yapısal karar bloğunu okur.
    Geçerli bir karar JSON'u yoksa ASLA sessizce PASS döndürmez -> `UNVERIFIED` döndürür!
    """
    obj = extract_json_block(text)
    if not isinstance(obj, dict):
        return "UNVERIFIED", None
    raw_v = str(obj.get("verdict") or "").upper().strip()
    if raw_v in VALID_REVIEW_VERDICTS:
        return raw_v, obj
    return "UNVERIFIED", obj


def apply_cache_friendly_smoothing(
    phases: list[dict[str, Any]], catalogs: dict[str, Any]
) -> list[dict[str, Any]]:
    """
    Cache Koruma Kuralı: Aynı sağlayıcıda ardışık fazlarda gereksiz model zıplamasını önler.
    (Örn. Codex'te light/medium/heavy arasında aynı modelde kalıp sadece thinking effort değiştirerek
    sunucu prompt cache'ini korur; Gemini'de ise 2 ağır fazın ortasında tek bir orta faz varsa
    modeli bozmak yerine effort düşürür.)
    """
    non_review = [p for p in phases if not p.get("is_review")]
    for i in range(1, len(non_review)):
        prev = non_review[i - 1]
        curr = non_review[i]
        if prev.get("provider") != curr.get("provider"):
            continue
        prov = curr["provider"]
        # If Codex has same primary model available and current is light/medium after heavy,
        # keep prev model and just lower reasoning_effort so prompt cache stays warm!
        if prov == "codex" and prev.get("model") != curr.get("model"):
            cat = catalogs.get(prov) or {}
            by_id = {m["id"]: m for m in cat.get("models") or []}
            if prev.get("model") in by_id:
                allowed = by_id[prev["model"]].get("efforts") or []
                curr["model"] = prev["model"]
                if curr.get("load") == "light":
                    curr["reasoning_effort"] = _choose_effort(allowed, ["low", "medium"])
                elif curr.get("load") == "medium":
                    curr["reasoning_effort"] = _choose_effort(allowed, ["medium", "low"])
    return phases


def build_planner_prompt(
    goal: str,
    mode: str,
    project_path: str | None,
    revision_note: str | None = None,
    previous_phases: list[dict[str, Any]] | None = None,
    attachments_block: str | None = None,
) -> str:
    mode_desc = (
        f"Proje / Agent Modu (Çalışma Klasörü: {project_path})"
        if mode == "agent" and project_path
        else "Sohbet / Analiz / Araştırma Modu"
    )
    rev_block = ""
    if revision_note and previous_phases:
        compact_prev = [
            {
                "index": p.get("index"),
                "title": p.get("title"),
                "load": p.get("load"),
                "description": p.get("description"),
                "deliverables": p.get("deliverables"),
            }
            for p in previous_phases
            if not p.get("is_review")
        ]
        rev_block = (
            f"\n\nMEVCUT PLAN:\n{json.dumps(compact_prev, ensure_ascii=False, indent=2)}\n"
            f"KULLANICININ REVİZYON TALEBİ:\n{revision_note}\n"
            "Mevcut planı bu talebe göre güncelle.\n"
        )

    att_section = ""
    if attachments_block and attachments_block.strip():
        att_section = (
            "\n\nKULLANICININ YÜKLEDİĞİ EK DOSYALAR (PLANI HAZIRLAMADAN ÖNCE BUNLARI DİKKATLE İNCELE):\n"
            "ÖNEMLİ: Planı yalnızca kısa hedef metnine göre değil, aşağıdaki ek dosyaların gerçek içeriğine, "
            "teknik gereksinimlerine, tablolarına, verilerine ve dosya yollarına dayanarak somut ve doğru şekilde oluştur!\n"
            f"{attachments_block.strip()}\n"
        )

    return (
        "SİSTEM GÖREVİ — OTOPİLOT FAZ PLANLAYICI (SADECE JSON DÖNDÜR):\n"
        f"Çalışma Ortamı: {mode_desc}\n"
        "Kullanıcının hedefini (ve varsa ekli dosyalarını) inceleyerek optimum **3 ile 5 arası kaba, anlamlı FAZA (Milestone)** böl.\n"
        "KURALLAR:\n"
        "1) 10-15 küçük mikro adıma BÖLME! Token ve önbellek (cache) verimliliği için 3 ila 5 büyük faz oluştur.\n"
        "2) Her fazda AI'ın somut olarak NE YAPACAĞINI, NELERİ ÇIKARACAĞINI ve NELERİ KAYDEDECEĞİNİ açıkça yaz.\n"
        "3) Her faz için gerçekçi bir iş yükü (`load`) belirle:\n"
        "   - `light`: Dosya listeleme, hızlı özet, basit formatlama\n"
        "   - `medium`: Standart kodlama, doküman/rapor/sunum üretimi, normal analiz\n"
        "   - `heavy`: Karmaşık mühendislik/matematik hesabı, simülasyon, çok dosyalı kodlama/refactor\n"
        "   - `critical`: Çok zor mimari tasarım, kritik hata ayıklama, derin doğrulama\n"
        "4) Son kontrol/denetim fazını sen ekleme (sistem onu otomatik olarak farklı bir AI ile sona ekleyecek).\n"
        "5) Yanıtını YALNIZCA aşağıdaki şemaya uyan tek bir ```json ... ``` bloğu olarak Türkçe ver:\n"
        "```json\n"
        "{\n"
        '  "plan_title": "Kısa ve net plan başlığı",\n'
        '  "phases": [\n'
        "    {\n"
        '      "title": "Faz 1 başlığı",\n'
        '      "load": "heavy",\n'
        '      "description": "Bu fazda yapılacak işlemlerin net ve detaylı açıklaması",\n'
        '      "deliverables": ["Üretilecek/kaydedilecek somut çıktı 1", "Somut çıktı 2"],\n'
        '      "acceptance_criteria": "Bu fazın eksiksiz sayılması için doğrulama kriteri"\n'
        "    }\n"
        "  ]\n"
        "}\n"
        "```\n"
        f"{rev_block}"
        f"{att_section}\n"
        f"KULLANICI HEDEFİ:\n{goal}\n"
    )


def build_phase_execution_prompt(
    plan: dict[str, Any],
    phase: dict[str, Any],
    completed_phases: list[dict[str, Any]],
    is_rework: bool = False,
) -> str:
    deliverables = phase.get("deliverables") or []
    deliv_lines = (
        "\n".join(f"- [ ] {d}" for d in deliverables)
        if deliverables
        else "- Faz açıklamasındaki tüm çıktıları eksiksiz tamamla."
    )
    prior_block = ""
    if completed_phases:
        lines = []
        for cp in completed_phases:
            excerpt = str(cp.get("result_excerpt") or "").strip()
            if len(excerpt) > 650:
                excerpt = excerpt[:650] + "..."
            lines.append(
                f"• Faz {cp['index']} ({cp['title']} — {PROVIDER_LABELS.get(cp.get('provider',''), cp.get('provider',''))}):\n  {excerpt or 'Tamamlandı.'}"
            )
        prior_block = "\n\nÖNCEKİ TAMAMLANAN FAZLARIN ÖZETİ:\n" + "\n".join(lines)

    if is_rework:
        return (
            f"OTOPİLOT DÜZELTME GÖREVİ (Faz {phase['index']}: {phase['title']})\n"
            f"ANA HEDEF: {plan['goal']}\n"
            f"{prior_block}\n\n"
            "SON KONTROLCÜ YAPAY ZEKA AŞAĞIDAKİ EKSİKLERİ TESPİT ETTİ — LÜTFEN YALNIZCA BUNLARI EKSİKSİZ TAMAMLA VE DÜZELT:\n"
            f"{phase.get('description') or ''}\n\n"
            f"TAMAMLANMASI GEREKEN SOMUT ÇIKTILAR:\n{deliv_lines}\n\n"
            "İşini bitirdiğinde hangi eksikleri giderdiğini ve oluşturduğun/güncellediğin dosya veya çıktıları netçe raporla."
        )

    return (
        f"OTOPİLOT YÜRÜTME — FAZ {phase['index']}: {phase['title']}\n"
        f"ANA HEDEF: {plan['goal']}\n"
        f"{prior_block}\n\n"
        f"BU FAZDA YAPILACAKLAR:\n{phase.get('description') or ''}\n\n"
        f"ZORUNLU ÇIKTILAR / TESLİM LİSTESİ (HİÇBİRİNİ ATLAMA):\n{deliv_lines}\n\n"
        f"KABUL KRİTERİ: {phase.get('acceptance_criteria') or 'Tüm çıktılar doğrulanmış ve eksiksiz olmalı.'}\n\n"
        "KURALLAR:\n"
        "- Yalnızca bu fazın kapsamına odaklan ve hiçbir çıktıyı yarım/baştan savma bırakma.\n"
        "- Bitirdiğinde ürettiğin/kaydettiğin tüm dosyaları, grafikleri, tabloları veya sonuçları madde madde özetle."
    )


def build_cross_review_prompt(
    plan: dict[str, Any],
    completed_phases: list[dict[str, Any]],
) -> str:
    phase_summaries = []
    for cp in completed_phases:
        if cp.get("is_review"):
            continue
        delivs = ", ".join(cp.get("deliverables") or [])
        excerpt = str(cp.get("result_excerpt") or "").strip()
        if len(excerpt) > 1200:
            excerpt = excerpt[:1200] + "..."
        phase_summaries.append(
            f"### Faz {cp['index']}: {cp['title']} (Yapan: {PROVIDER_LABELS.get(cp.get('provider',''), cp.get('provider',''))} / {cp.get('model','')})\n"
            f"- İstenen Çıktılar: {delivs or '-'}\n"
            f"- Kabul Kriteri: {cp.get('acceptance_criteria') or '-'}\n"
            f"- Üretilen Sonuç Özeti:\n{excerpt or '(Boş)'}\n"
        )
    joined = "\n".join(phase_summaries)
    return (
        "OTOPİLOT ÇAPRAZ AI SON KONTROL & DENETİM GÖREVİ:\n"
        "Sen bağımsız ve titiz bir denetçi yapay zekasın. Aşağıdaki ana hedefe ve her faz için istenen teslim listesine göre "
        "yapılan tüm işleri (varsa proje klasöründeki dosyaları/çıktıları da kontrol ederek) denetle.\n\n"
        f"ANA HEDEF:\n{plan['goal']}\n\n"
        f"TAMAMLANAN FAZLAR:\n{joined}\n\n"
        "DENETİM KURALLARI:\n"
        "1) İstenen herhangi bir ekran görüntüsü, tablo, dosya, anlatım veya hesap eksik ya da baştan savma bırakılmış mı kontrol et.\n"
        "2) Önce kısa ve net bir Türkçe denetim raporu yaz.\n"
        "3) Yanıtının EN SONUNA mutlaka aşağıdaki formatta bir ```json ... ``` karar bloğu ekle:\n"
        "   - Her şey eksiksiz ve tatmin ediciyse:\n"
        '   ```json\n   {"verdict": "PASS", "summary": "Tüm fazlar ve çıktılar eksiksiz doğrulandı."}\n   ```\n'
        "   - Ciddi bir eksik/hata varsa ve ilgili fazın tekrar yapılması gerekiyorsa:\n"
        '   ```json\n   {"verdict": "NEEDS_FIX", "target_phase_index": 2, "missing_items": ["Eksik 1", "Eksik 2"], "fix_instructions": "Eksikleri gidermek için net talimat"}\n   ```\n'
        "   - Dosyalara erişemediysen veya doğrulamayı tamamlayamadıysan (asla uydurma PASS verme!):\n"
        '   ```json\n   {"verdict": "UNVERIFIED", "summary": "Doğrulama yapılamadı çünkü ..."}\n   ```\n'
        "   - Görev temelden başarısızsa:\n"
        '   ```json\n   {"verdict": "FAILED", "summary": "Kritik hata nedeni"}\n   ```\n'
    )


def build_plan_summary(plan: dict[str, Any]) -> dict[str, Any]:
    phases = plan.get("phases") or []
    rows = []
    total_duration = 0.0
    quota_by_provider: dict[str, dict[str, Any]] = {}

    for p in phases:
        dur = float(p.get("duration_sec") or 0.0)
        total_duration += dur
        prov = str(p.get("provider") or "")
        q_before = p.get("quota_before_pct")
        q_after = p.get("quota_after_pct")
        q_used = p.get("quota_used_pct")
        if prov:
            agg = quota_by_provider.setdefault(
                prov,
                {
                    "provider": prov,
                    "label": PROVIDER_LABELS.get(prov, prov),
                    "start_pct": q_before,
                    "end_pct": q_after,
                    "total_used_pct": 0,
                },
            )
            if agg["start_pct"] is None and q_before is not None:
                agg["start_pct"] = q_before
            if q_after is not None:
                agg["end_pct"] = q_after
            if isinstance(q_used, (int, float)):
                agg["total_used_pct"] += int(q_used)

        rows.append(
            {
                "index": p.get("index"),
                "title": p.get("title"),
                "is_review": bool(p.get("is_review")),
                "is_rework": bool(p.get("is_rework")),
                "load": p.get("load", "medium"),
                "provider": prov,
                "provider_label": PROVIDER_LABELS.get(prov, prov),
                "model": p.get("model") or "",
                "reasoning_effort": p.get("reasoning_effort") or "",
                "status": p.get("status") or "pending",
                "duration_sec": round(dur, 1),
                "quota_before_pct": q_before,
                "quota_after_pct": q_after,
                "quota_used_pct": q_used,
                "escalated": bool(p.get("escalated")),
            }
        )

    return {
        "plan_id": plan["id"],
        "status": plan["status"],
        "total_phases": len(phases),
        "completed_phases": sum(1 for p in phases if p.get("status") == "completed"),
        "rework_count": int(plan.get("rework_count") or 0),
        "total_duration_sec": round(total_duration, 1),
        "quota_by_provider": list(quota_by_provider.values()),
        "rows": rows,
    }


def format_summary_markdown(plan: dict[str, Any], summary: dict[str, Any]) -> str:
    lines = [
        f"### 🗺️ Otopilot Plan Özeti — {plan.get('goal', '')[:90]}",
        "",
        "| Faz | AI & Model | Başlangıç (5s) | Harcanan | Kalan (5s) | Süre | Durum |",
        "| :--- | :--- | :---: | :---: | :---: | :---: | :---: |",
    ]
    status_icons = {
        "completed": "✅ Tamam",
        "skipped": "⏭️ Atlandı",
        "failed": "❌ Hata",
        "paused": "⏸️ Duraklatıldı",
        "pending": "⏳ Bekliyor",
    }
    for r in summary.get("rows") or []:
        tag = " 🔍" if r.get("is_review") else (" 🔧" if r.get("is_rework") else "")
        eff = f" • {r['reasoning_effort']}" if r.get("reasoning_effort") else ""
        qb = f"%{r['quota_before_pct']}" if r.get("quota_before_pct") is not None else "—"
        qu = f"- %{r['quota_used_pct']}" if r.get("quota_used_pct") is not None else "—"
        qa = f"%{r['quota_after_pct']}" if r.get("quota_after_pct") is not None else "—"
        dur = f"{r['duration_sec']} sn" if r.get("duration_sec") else "—"
        st = status_icons.get(r.get("status", ""), r.get("status", ""))
        lines.append(
            f"| {r['index']}. {r['title']}{tag} | {r['provider_label']} ({r['model']}{eff}) | {qb} | **{qu}** | {qa} | {dur} | {st} |"
        )

    if summary.get("quota_by_provider"):
        lines.append("")
        lines.append("**Sağlayıcı Bazlı Toplam 5 Saatlik Kota Kullanımı:**")
        for qp in summary["quota_by_provider"]:
            sp = f"%{qp['start_pct']}" if qp.get("start_pct") is not None else "—"
            ep = f"%{qp['end_pct']}" if qp.get("end_pct") is not None else "—"
            lines.append(
                f"- **{qp['label']}:** Başlangıç {sp} → Toplam Harcanan **-%{qp['total_used_pct']}** → Kalan **{ep}**"
            )
    return "\n".join(lines)


def seconds_until_iso(iso_str: str | None, default_wait: int = 300) -> int:
    if not iso_str:
        return default_wait
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        diff = int(dt.timestamp() - time.time())
        return max(30, min(diff + 15, 6 * 3600))
    except Exception:
        return default_wait
