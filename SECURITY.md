# Security Policy

## Reporting a Vulnerability
Please **do not** open a public issue for security vulnerabilities. Report privately via GitHub Security Advisories on [`melocalex/iris`](https://github.com/melocalex/iris/security/advisories).

## Security Architecture Summary
Iris enforces critical boundaries in Python, never solely in prompts:
- **Prompt-injection Shield (`core/shield.py`):** Per-turn cryptographic nonce fences, bidirectional taint locks (untrusted external text vs production/local CLI; production data vs web egress), PII prose masking, and output mass-mention disarming.
- **Action Brake (`core/brake.py`):** Atomic conditional state claims, destructive plans (`L<n>`), outbound confirmation drafts (`C<n>`), and audit logs.
- **Sandboxed Claude Code CLI (`core/claude_cli.py`):** Ephemeral `git archive` snapshots (no `.git`, no worktree `.env`), strict isolation flags verified daily (fails closed if any disappears), and scrubbed subprocess environments.
- **GitHub Webhook (`core/webhook.py`):** Constant-time `HMAC-SHA256` signature validation (`X-Hub-Signature-256`).
- **SSRF Protection (`core/web.py`):** Rejects non-global IPs and pins resolved IPs per hop to prevent DNS rebinding.
- **Secrets (`core/secrets.py`):** Rejects world-readable secret files, prefixes API keys so CLI subprocesses never inherit them, and redacts credential patterns from all logs.
- **Supply-Chain Updates (`agents/iris/maintenance.py`):** 3-day soak, SHA-256, `gh attestation verify` using the bot App token, smoke test, atomic symlink swap, and auto-rollback after 3 failures.
