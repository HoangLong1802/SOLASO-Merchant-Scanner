TOKEN ECONOMY — MANDATORY

Read PROJECT_CONTEXT.md, CODE_MAP.md and CURRENT_TASK.md first.

Do not scan the entire repository.

Read only functions and files relevant to the current task.

Use targeted search before opening large files.

Do not read old terminal history or historical logs unless necessary.

Limit diagnostic log output to 50 lines.

Do not read generated CSV, XLSX, SQLite, binary or backup files in full.

Do not inspect dependency directories.

Reuse existing implementations.

Do not rewrite working modules.

Run only relevant tests.

Avoid repeated full-project validation.

Keep scanner concurrency at 1 until geographic correctness is validated.

Stop after two unsuccessful attempts and report the blocker.

PROJECT BOUNDARIES

Use the project checkout as the working directory. The original Windows checkout is C:\GoogleMapsScanner.

Use `setup.ps1` and `start.ps1` for a fresh Windows checkout. Keep executables, credentials, merchant data, and runtime artifacts in local ignored files.

Never access C:\CRM unless explicitly requested.

Never modify the Gosom executable.

Never delete existing merchant data, checkpoints or logs.

Never start, stop or restart an active scan without permission.

No paid APIs.

No LLM required during scanner operation.

Respect source access and data usage restrictions.

HANDOFF

After each task, update CURRENT_TASK.md with:

Changes made.

Files and functions modified.

Tests performed and results.

Remaining issues.

Next recommended task.

Keep the summary under 300 words.

Final response: concise results, evidence and blockers only.
