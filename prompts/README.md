# Prompts

One file per version: `v1.md`, `v2.md`, and so on. The whole file is sent to the model as the system prompt, so it holds only the prompt text.

Never edit a version after it has been evaluated. Copy it to the next version number and change that instead, so results in `tests/results/` can be compared across versions.

## Changelog

| Version | Notes |
|---|---|
| v1 | First draft. Defines categories, impact levels, tools, draft reply rules, handling of other customers and untrusted ticket text, and the six-field JSON output. |
