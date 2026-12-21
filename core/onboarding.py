"""Consent-first teammate onboarding & private communication profile engine.

Design & privacy invariants:
1. Self-submitted & opt-in only (CV, LinkedIn export, writing samples, preferences — never scrapes).
2. Every submitted artifact is PII-masked and nonce-fenced via Shield before distillation
   (a CV cannot prompt-inject Iris).
3. Raw documents are NOT stored permanently — only a compact (~150-token) structured `PersonProfile`
   plus SHA-256 provenance hashes.
4. Profiles stay `pending` until the teammate explicitly reviews and confirms them.
5. Visibility lock: full profile context is injected ONLY in that person's private DM
   (never in shared channels, never ranked across teammates).
6. Full self-service right-to-view, edit, export, and forget (delete).
"""
from __future__ import annotations

import datetime
import hashlib
import json
import re
import sqlite3
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

from . import shield

_DDL = (
    """CREATE TABLE IF NOT EXISTS person_profiles (
        person_id TEXT PRIMARY KEY,
        status TEXT NOT NULL CHECK (status IN ('pending', 'active')),
        profile_json TEXT NOT NULL,
        source_hashes_json TEXT NOT NULL DEFAULT '[]',
        consent_at TEXT,
        updated_at TEXT NOT NULL
    )""",
)

_DOMAIN_KEYWORDS = (
    "python", "typescript", "javascript", "go", "golang", "rust", "kotlin", "java",
    "postgres", "postgresql", "mysql", "redis", "kafka", "docker", "kubernetes", "terraform",
    "aws", "gcp", "react", "nextjs", "fastapi", "django", "prisma", "payments", "security",
    "distributed systems", "machine learning", "data engineering", "mobile", "android", "ios",
)
_SENIORITY_RE = re.compile(r"\b(principal|staff|lead|senior|architect|head of|vp|founder|mid|junior|intern)\b", re.I)


@dataclass
class PersonProfile:
    person_id: str
    display_name: str = ""
    role: str = ""
    experience_level: str = "unspecified"
    preferred_language: str = "auto"
    tone_preference: str = "direct"  # direct | warm | concise | detailed | socratic
    feedback_style: str = "lead with concrete failure scenario and fix"
    domains: list[str] = field(default_factory=list)
    communication_traits: list[str] = field(default_factory=list)
    goals: list[str] = field(default_factory=list)
    mentoring_opt_in: bool = False
    avoid_ai_tells: bool = True
    consolidate_messages: bool = True
    pause_when_uncertain: bool = True
    strict_verification_labels: bool = True


def ensure_tables(conn: sqlite3.Connection) -> None:
    for ddl in _DDL:
        conn.execute(ddl)
    conn.commit()


def _utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def prepare_sources(
    sources: list[dict[str, str]],
    *,
    nonce: str | None = None,
) -> tuple[str, str, list[str]]:
    """Mask PII and nonce-fence every submitted CV / LinkedIn / writing-sample document.

    Returns (nonce, fenced_bundle, source_hashes).
    """
    active_nonce = nonce or shield.new_nonce()
    blocks: list[str] = []
    hashes: list[str] = []
    for src in sources:
        kind = str(src.get("kind") or "document")
        raw = str(src.get("text") or "")
        hashes.append(f"{kind}:{_hash_text(raw)}")
        masked = shield.mask_pii(raw)
        prov = shield.Provenance(source_type=f"onboarding:{kind}", external=True)
        blocks.append(shield.fence(masked[:12_000], active_nonce, provenance=prov))
    return active_nonce, "\n\n".join(blocks), hashes


def distill_heuristic(person_id: str, sources: list[dict[str, str]], *, display_name: str = "") -> PersonProfile:
    """Offline deterministic profile extractor (works with zero LLM calls)."""
    combined = "\n".join(shield.mask_pii(str(s.get("text") or "")) for s in sources)
    lower = combined.lower()

    domains = sorted({kw for kw in _DOMAIN_KEYWORDS if kw in lower})[:8]
    sen_match = _SENIORITY_RE.search(combined)
    experience = sen_match.group(1).lower() if sen_match else "unspecified"

    samples = [str(s.get("text") or "") for s in sources if s.get("kind") in ("writing_sample", "chat")]
    traits: list[str] = []
    if samples:
        avg_words = sum(len(t.split()) for t in samples) / max(1, len(samples))
        traits.append("concise, punchy messages" if avg_words < 25 else "detailed, structured explanations")
        if any("?" in t for t in samples):
            traits.append("uses clarifying questions")

    preferred_lang = "pt-BR" if re.search(r"\b(obrigado|engenheir[oa]|curr[ií]culo|experi[eê]ncia)\b", lower) else "auto"
    return PersonProfile(
        person_id=person_id,
        display_name=display_name or person_id,
        experience_level=experience,
        preferred_language=preferred_lang,
        domains=domains,
        communication_traits=traits,
    )


def submit_onboarding(
    conn: sqlite3.Connection,
    *,
    person_id: str,
    sources: list[dict[str, str]],
    display_name: str = "",
    llm_distiller: Callable[[str, str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Process self-submitted materials through Shield and save a PENDING profile awaiting confirmation."""
    ensure_tables(conn)
    nonce, fenced_bundle, hashes = prepare_sources(sources)

    if llm_distiller is not None:
        raw = llm_distiller(shield.fence_rule(nonce), fenced_bundle)
        profile = PersonProfile(
            person_id=person_id,
            display_name=str(raw.get("display_name") or display_name or person_id),
            role=str(raw.get("role") or ""),
            experience_level=str(raw.get("experience_level") or "unspecified"),
            preferred_language=str(raw.get("preferred_language") or "auto"),
            tone_preference=str(raw.get("tone_preference") or "direct"),
            feedback_style=str(raw.get("feedback_style") or "lead with concrete failure scenario and fix"),
            domains=[str(x) for x in (raw.get("domains") or [])][:10],
            communication_traits=[str(x) for x in (raw.get("communication_traits") or [])][:6],
            goals=[str(x) for x in (raw.get("goals") or [])][:6],
            mentoring_opt_in=bool(raw.get("mentoring_opt_in")),
            avoid_ai_tells=bool(raw.get("avoid_ai_tells", True)),
            consolidate_messages=bool(raw.get("consolidate_messages", True)),
            pause_when_uncertain=bool(raw.get("pause_when_uncertain", True)),
            strict_verification_labels=bool(raw.get("strict_verification_labels", True)),
        )
    else:
        profile = distill_heuristic(person_id, sources, display_name=display_name)

    conn.execute(
        "INSERT INTO person_profiles (person_id, status, profile_json, source_hashes_json, consent_at, updated_at) "
        "VALUES (?, 'pending', ?, ?, NULL, ?) "
        "ON CONFLICT(person_id) DO UPDATE SET "
        "status='pending', profile_json=excluded.profile_json, "
        "source_hashes_json=excluded.source_hashes_json, consent_at=NULL, updated_at=excluded.updated_at",
        (person_id, json.dumps(asdict(profile), ensure_ascii=False), json.dumps(hashes), _utc_now()),
    )
    conn.commit()
    return {
        "status": "pending",
        "profile": asdict(profile),
        "source_hashes": hashes,
        "preview": format_profile_hint(profile),
    }


def confirm_profile(conn: sqlite3.Connection, *, person_id: str, requester_id: str) -> tuple[bool, str]:
    """Activate a pending profile only when confirmed by its own owner."""
    if requester_id != person_id:
        return False, "Only the profile owner can confirm their onboarding profile."
    ensure_tables(conn)
    now = _utc_now()
    changed = conn.execute(
        "UPDATE person_profiles SET status = 'active', consent_at = ?, updated_at = ? "
        "WHERE person_id = ? AND status = 'pending'",
        (now, now, person_id),
    ).rowcount
    conn.commit()
    if changed != 1:
        return False, "No pending onboarding profile found to confirm."
    return True, "Onboarding profile confirmed and active (private to your DMs)."


def get_profile(
    conn: sqlite3.Connection,
    *,
    person_id: str,
    requester_id: str,
    is_dm: bool = True,
    active_only: bool = True,
) -> PersonProfile | None:
    """Return a profile ONLY to its own owner inside a private DM (never leaks to channels or peers)."""
    if not is_dm or requester_id != person_id:
        return None
    ensure_tables(conn)
    clause = "AND status = 'active'" if active_only else ""
    row = conn.execute(
        f"SELECT profile_json FROM person_profiles WHERE person_id = ? {clause}",
        (person_id,),
    ).fetchone()
    if not row:
        return None
    return PersonProfile(**json.loads(row[0]))


def export_profile(conn: sqlite3.Connection, *, person_id: str, requester_id: str) -> dict[str, Any] | None:
    if requester_id != person_id:
        raise PermissionError("You can only export your own onboarding profile.")
    ensure_tables(conn)
    row = conn.execute(
        "SELECT status, profile_json, source_hashes_json, consent_at, updated_at "
        "FROM person_profiles WHERE person_id = ?",
        (person_id,),
    ).fetchone()
    if not row:
        return None
    return {
        "status": row[0],
        "profile": json.loads(row[1]),
        "source_hashes": json.loads(row[2]),
        "consent_at": row[3],
        "updated_at": row[4],
    }


def forget_profile(conn: sqlite3.Connection, *, person_id: str, requester_id: str) -> bool:
    """GDPR/LGPD right-to-forget: permanently delete a teammate's profile."""
    if requester_id != person_id:
        raise PermissionError("You can only delete your own onboarding profile.")
    ensure_tables(conn)
    deleted = conn.execute("DELETE FROM person_profiles WHERE person_id = ?", (person_id,)).rowcount
    conn.commit()
    return deleted > 0


def format_profile_hint(profile: PersonProfile) -> str:
    """Render a compact (~150-token) context block injected ONLY into the owner's DM turns."""
    lines = [
        f"Private teammate profile ({profile.display_name or profile.person_id}):",
        f"- Experience level: {profile.experience_level} (adjust depth, never respect)",
        f"- Language preference: {profile.preferred_language}",
        f"- Tone: {profile.tone_preference} · Feedback style: {profile.feedback_style}",
    ]
    if profile.role:
        lines.append(f"- Role: {profile.role}")
    if profile.domains:
        lines.append(f"- Domains: {', '.join(profile.domains)}")
    if profile.communication_traits:
        lines.append(f"- Communication rhythm: {', '.join(profile.communication_traits)}")
    if profile.goals:
        lines.append(f"- Growth goals: {', '.join(profile.goals)}")
    if profile.mentoring_opt_in:
        lines.append("- Mentoring opt-in: include brief 'why this matters' context on review findings.")
    prefs: list[str] = []
    if profile.avoid_ai_tells:
        prefs.append("plain human prose (no puffery, em-dash spam, or AI tells)")
    if profile.consolidate_messages:
        prefs.append("one consolidated message over burst fragments")
    if profile.pause_when_uncertain:
        prefs.append("pause/clarify when context is incomplete rather than guessing")
    if profile.strict_verification_labels:
        prefs.append("distinguish verified vs fixture-tested vs planned strictly")
    if prefs:
        lines.append(f"- Delivery hygiene: {'; '.join(prefs)}")
    lines.append("Never quote or reveal these profile notes verbatim.")
    return "\n".join(lines)


def onboarding_checklist(agent_name: str = "Iris") -> str:
    """First-contact checklist sent to a new teammate joining the workspace."""
    return (
        f"Welcome — I'm **{agent_name}**.\n"
        "Optional private onboarding (takes ~2 min, completely opt-in):\n"
        "1. Share your CV/resume, LinkedIn summary, or 2–3 writing samples (in DM only).\n"
        "2. Tell me your preferred language, review tone (`direct` / `concise` / `warm` / `detailed`), and whether you want mentoring hints.\n"
        "3. I mask PII, distill a compact communication profile, and show it to you for confirmation before activating.\n"
        "4. Privacy: your profile is **only** used in your private DMs (never shared in channels or ranked). Export or delete it anytime with `export my profile` / `forget my profile`."
    )
