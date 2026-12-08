# Agent Instructions (example)

<!--
A deliberately small, generic instruction file. Copy it into your overlay as
agent-instructions/AGENTS.md and run `workflow-audit startup` to see what it
costs at the start of every session. Every line here is re-read in every
thread, so keep only what changes agent behavior.
-->

## Working style

- One goal per task. Ask before widening scope.
- Prefer deleting code over adding layers.
- Run the project's own checks before reporting a task as done.

## Repository conventions

- Follow `docs/CODING_STANDARDS.md` if the project has one.
- Do not commit local configuration, credentials, or personal agent files.

## Reporting

- Summarize changed files, decisions, and anything left unverified.
