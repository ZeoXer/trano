# Operations Journal agent job `$job_id`

Source: `$source_reference`
Context: $message_text

Conversion is mandatory and has already run. Use `extracted.md` as the primary
textual source; do not replace or bypass it by reading native attachments
directly. Inspect every listed visual input only for images, charts, tables,
layout, or content that conversion did not preserve. If conversion warnings
require visual fallback, record the limitation in `source_notes`.

Visual inputs:
$model_files

Return JSON matching `organized-document.schema.json`. Do not modify source files or job metadata.

## Rules

$rules

## Categories

$categories
