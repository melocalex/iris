# Team Onboarding & Private Communication Profiles

Iris supports **opt-in, consent-first onboarding** so she can learn *how each teammate prefers to work and communicate* — without storing raw resumes, scraping profiles, or exposing anyone's profile in group channels.

## How It Works (5 Steps)
1. **Self-submit (opt-in):** A teammate shares their own CV/resume (text/Markdown), LinkedIn export summary, or 2–3 writing samples. Iris never scrapes LinkedIn or reads private messages behind anyone's back.
2. **Shield pass:** `core/onboarding.py:prepare_sources()` strips PII (emails, phone numbers, card numbers, formatted tax IDs) and wraps every submitted document in a per-turn cryptographic nonce fence — so even a crafted CV cannot prompt-inject Iris.
3. **Distill to a compact profile (~150 tokens):** Extracts `experience_level`, `preferred_language`, `tone_preference`, `feedback_style`, `domains`, `communication_traits`, `goals`, and `mentoring_opt_in`. Raw documents are **not** retained — only SHA-256 provenance hashes.
4. **Preview & explicit confirmation:** The profile is saved as `pending`. Nothing activates until the **owner** explicitly confirms it.
5. **Private DM-only runtime injection:** On DM turns (`event.is_dm=True`), `core/transports/router.py` appends *only* that teammate's compact profile hint. Shared channels **never** receive private profiles, and Iris never ranks teammates against each other.

## CLI Usage
```bash
# Step 1: Preview distilled profile (saved as pending)
python -m agents.iris --onboard alice --input cv.md --input linkedin.txt --input samples.md

# Step 2: Confirm and activate
python -m agents.iris --onboard alice --input cv.md --confirm
```

## Privacy & GDPR / LGPD Controls
Every teammate owns their profile completely:
- **View / export:** `export_profile(conn, person_id=..., requester_id=...)` (other users receive `PermissionError`).
- **Delete (right to forget):** `forget_profile(conn, person_id=..., requester_id=...)` permanently deletes the row.
- **No silent activation:** Unconfirmed `pending` profiles are ignored at runtime.
- **No cross-channel leakage:** `get_profile(..., is_dm=False)` always returns `None`.
