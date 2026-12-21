# Observability Integration (Optional, Read-Only)

Iris can query **Grafana** (Prometheus + Loki) strictly in read-only mode to investigate production alerts or answer operator questions.

## Security Guarantees
- Create a **Viewer-only** Grafana service account token (`GRAFANA_TOKEN`), stored via your secret provider.
- **Bidirectional taint lock (`core/shield.py`):**
  - If a turn reads untrusted PR/web/external text, all Grafana/Loki tools are **locked out** for that turn.
  - If a turn reads production Grafana/Loki data, web egress and external outbound sends are **locked out** for that turn.
  - Automated background PR reviews never have production tool access.
- Always aggregate in LogQL/PromQL (`sum by`, `count_over_time`) instead of pulling raw user rows.
- Prose output is passed through `shield.mask_pii()` before reaching the model or chat.

## Environment Keys
- `GRAFANA_URL` — e.g. `https://grafana.example.com`
- `GRAFANA_TOKEN` — Viewer-only service account token (`glsa_...`)
