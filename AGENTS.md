# Repository Agent Instructions

This repository is Trano: a personal notebook published as a small blog. It
contains the conversion CLI under `operations/app/`, the site under
`operations/site/`, and the notes themselves under `operations/journal/`.

When the user clearly asks to save, record, or organize something into Trano,
read and follow the skill below. This works from any interface the agent runs in
(Claude Code, a chat app, a Slack bot, or another agent host). Typical requests:
`存進 trano`, `幫我整理成筆記`, `記到 Trano`, `把這篇文章做成筆記`,
`save this to trano`, `trano 一下`, and the aliases `journal` and `markdown`
(`幫我 markdown 一下這串`). Interpret the saving intent rather than requiring a
fixed keyword or phrase:

`.agents/skills/save-to-trano/SKILL.md`

General summaries, questions about Trano or Markdown syntax, quoted commands,
and negated requests (`先不要存`) are not authorization to write a note.
Website, CLI, or skill maintenance requests are ordinary code changes, not note
jobs.
