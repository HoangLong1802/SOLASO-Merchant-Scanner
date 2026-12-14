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

Use the project checkout at D:\SOLASO-Merchant-Scanner as the working directory. Read MACHINE_PROFILE.md and SETUP_REPORT.md before repeating migration checks.

Use `setup.ps1` and `start.ps1` for a fresh Windows checkout. Keep executables, credentials, merchant data, and runtime artifacts in local ignored files.

For a Scanner runtime signature mismatch, compare the class binding inside Streamlit with system Python before editing it. Use `start.ps1 -Restart` only after jobs are idle.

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


# LOCAL CODING AGENT RULES

- Work on one task at a time.
- Identify exact files and functions before editing.
- Do not explore the entire repository unnecessarily.
- Make small, reversible changes.
- Preserve existing working functionality.
- Never remove safeguards to hide errors.
- Run targeted tests after every modification.
- Review git diff before reporting completion.
- Never claim success without actual test results.
- Stop after two repeated unsuccessful attempts and report the blocker.
- Update CURRENT_TASK.md after each completed task.
- Keep responses concise.
- Prefer working code over lengthy explanations.
- Use Python through the py command.
- Explain results in Vietnamese.

# FAST ENGINEERING MODE

- Work on one task only.
- Locate relevant functions using git grep or targeted search.
- Read only required code ranges.
- Do not read entire large files.
- Do not read historical logs or terminals.
- Do not repeat previous analysis.
- Do not use MCP when native tools are sufficient.
- Prefer minimal, correct patches.
- Preserve all existing safeguards.
- Execute relevant regression tests.
- Review git diff.
- Stop after two unsuccessful repair attempts and report the exact blocker.
- Never claim success without tests.
- Avoid lengthy explanations.
- Use Python through py.
- Report results in Vietnamese.

# MIGRATION MAP

- Runtime resolves active paths through scripts/maintenance/project_paths.py and data/migration/active_paths.json. New sessions belong under data/sessions/YYYY-MM. Keep legacy checkpoint paths and original SQLite files for rollback.
- Run scripts/maintenance/migration_inventory.py in read-only mode during active jobs. Write manifests only to new paths under ignored data/migration/.
- Move neither a session nor a database until maintenance is confirmed and its backup, checksums and references have been verified.

### Cổng cutover production

- Chạy cổng kiểm tra hiện hữu trong scripts/maintenance/cutover.py trước khi đối soát tệp đang ghi, sao lưu hoặc kích hoạt đường dẫn. Nếu phát hiện worker hay listener, dừng cutover và giữ các bản gốc.

### Build portable

- Chạy `Build_SOLASO.bat` bằng Windows x64. Khi đã có bản build, dùng `-Name SOLASO-Merchant-Scanner-vNext` để giữ bản trước và các thư mục dữ liệu.
- Giữ tài nguyên build trong manifest và phụ thuộc trong requirements.lock. Kiểm thử launcher với workspace fixture và cổng riêng. Giữ liên kết checkpoint production theo hướng dẫn tại scripts/build/HUONG_DAN.md.
