# Secrets Management

Never store duplicated plaintext `.env` files on disk. `core/secrets.py` resolves secrets in a strict priority order:

1. **systemd `LoadCredentialEncrypted` / `CREDENTIALS_DIRECTORY`** (recommended for Linux VMs & mini-PCs)
2. **File pointer `<NAME>_FILE=/path/to/secret`** (recommended for Docker & Kubernetes secrets; fails loudly if world-readable on POSIX)
3. **Process environment `<NAME>`** (injected at launch by `sops exec-env`, `op run`, `infisical run`, or Vault Agent)
4. **macOS Keychain** (optional local dev convenience when `IRIS_USE_KEYCHAIN=true`)

## Key Security Rule: Prefixed API Keys
Always store Iris's Anthropic key as **`IRIS_ANTHROPIC_API_KEY`** (never bare `ANTHROPIC_API_KEY`). That guarantees the sandboxed **Claude Code CLI** subprocess never silently switches from its own dedicated login to the API key. Every subprocess launched by `core/claude_cli.py` and `agents/iris/ocr_engine.py` uses `secrets.scrubbed_env()`, which strips all bot tokens, GitHub keys, and provider secrets.

## Recommended Recipes

### Linux VM / mini-PC (systemd encrypted credentials)
```bash
sudo systemd-creds encrypt --name=IRIS_ANTHROPIC_API_KEY - ~/iris/secrets/anthropic.cred
sudo chmod 600 ~/iris/secrets/anthropic.cred
```
Uncomment `LoadCredentialEncrypted=` lines in `deploy/iris.service`.

### Encrypted repo/local file (`sops` + `age`)
```bash
sops exec-env secrets.enc.yaml 'python -m agents.iris --config config/iris.yml'
```

### 1Password CLI (`op run`)
```bash
op run --env-file=op.env -- python -m agents.iris --config config/iris.yml
```

### GitHub App Private Key
- Keep the `.pem` key outside the repository with mode `0600`.
- Grant **only** the permissions Iris actually uses (see [`integrations/github.md`](integrations/github.md)).
- Never reuse one agent's GitHub App key or Slack/Discord/Telegram token for a second agent.

### Rotation Checklist
- Rotate API keys, bot tokens, and GitHub App private keys on a fixed schedule.
- When retiring an agent, revoke its chat app tokens, GitHub App key, and vault entry together.
- Verify no secret leaks into logs: `core/logging.py` automatically redacts known token prefixes (`sk-`, `xox*`, `gh*`, `glsa_`, Telegram tokens, PEM blocks).
