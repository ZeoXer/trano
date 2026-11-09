# Operations Journal application

This package provides deterministic conversion, validation, rendering, and
repository-native publishing for the Operations Journal skill.

It does not connect to Slack, call an AI API, or load a project `.env`. The
online Agent supplies a thread transcript and downloaded attachments, writes the
structured `organized.json`, and uses its existing Git/`glab` identity.

From the repository root:

```bash
uv sync --project operations/app --extra dev --extra docs
operations/scripts/journal prepare --message-file thread.md --source-url '<url>' file.pdf
operations/scripts/journal validate operations/.work/agent-jobs/<job-id>
operations/scripts/journal publish operations/.work/agent-jobs/<job-id>
```

The committed `uv.lock` is the dependency source of truth for local and Agent
runtimes. Provision the online Agent host with `uv sync` during deployment where
possible; a Slack job may otherwise create the environment itself, installing
only the declared dependencies into `operations/app/.venv`. The repository
wrapper then uses the resulting `operations/app/.venv/bin/python` directly.

Canonical behavior is defined outside the Python package:

- `operations/AGENT_POLICY.md`
- `operations/config/`
- `operations/resources/`
