# Repository Agent Instructions

This repository contains only Trano (formerly Operations Journal): the
conversion CLI under `operations/app/`, the site under `operations/site/`, and
published documents under `operations/journal/`.

When a Slack mention directed to the Agent clearly asks to save, organize, or
publish a thread into Trano, read and follow the skill below. `journal`,
case-insensitive `trano`, and case-insensitive `markdown` are supported,
including `@Agent journal`, `@Agent trano`, `@Agent markdown`,
`@Agent 存進 trano`, and `@Agent 寫到 Trano`. Use `markdown` like
`trano` in natural requests such as `幫我把這串整理到 markdown` or
`幫我 markdown 一下這串`; no fixed mention-and-keyword format is required.
Interpret the saving intent rather than requiring a fixed keyword or phrase:

`.agents/skills/capture-operation-journal/SKILL.md`

General summaries, questions about Trano/the journal or Markdown syntax, ordinary mentions, quoted
commands, and negated saving requests are not authorization to create a branch
or Merge Request. Website/skill maintenance requests are not document jobs.
