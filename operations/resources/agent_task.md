# Trano agent job `$job_id`

Source kind: `$source_kind`
Source reference: `$source_reference`

Conversion is mandatory and has already run. Use `extracted.md` as the primary
textual source; do not replace or bypass it by reading native attachments
directly. Inspect every listed visual input only for images, charts, tables,
layout, or content that conversion did not preserve. If conversion warnings
required a visual fallback, record the limitation in `source_notes`.

Visual inputs:
$model_files

Images you may embed in `body` (link them exactly as listed, e.g. `![說明](assets/source-1/image1.png)`):
$assets

Write `organized.json` matching `organized-document.schema.json`
(`organized.template.json` is a blank starting point). Do not modify any other
file in this job.

## Rules

$rules

## Categories

$categories
