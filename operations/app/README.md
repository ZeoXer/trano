# Trano application

This package provides deterministic conversion, validation, rendering, and local
Git commits for the `save-to-trano` skill.

It does not connect to Slack or any chat service, call an AI API, push to a
remote, or load a project `.env`. The agent supplies the material (a
conversation transcript, page text, a Slack thread, or files), writes
`organized.json`, and the CLI commits the note to the current branch.

From the repository root:

```bash
uv sync --project operations/app --extra dev --extra docs
operations/scripts/journal prepare --kind chat --text-file conversation.md --reference 'Claude Code session'
operations/scripts/journal validate operations/.work/agent-jobs/<job-id>
operations/scripts/journal publish operations/.work/agent-jobs/<job-id>
```

`--kind` is one of `chat`, `web`, `file`, `slack`, or `note`. The older
`--message`, `--message-file`, and `--source-url` flags remain as aliases.

The committed `uv.lock` is the dependency source of truth. The repository
wrapper uses `operations/app/.venv/bin/python` when it exists.

Canonical behavior is defined outside the Python package:

- `operations/AGENT_POLICY.md`
- `operations/config/`
- `operations/resources/`
