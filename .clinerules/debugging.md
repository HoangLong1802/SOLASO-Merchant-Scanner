# AUTONOMOUS DEBUGGING RULES

## Diagnose before reading source code

1. Extract the exception type, function name, file and line number from the traceback.
2. Use targeted git grep to locate definitions and call sites.
3. Run Pyright for interface and type errors.
4. Run Ruff for static code diagnostics.
5. Inspect only affected functions and their dependencies.

## Repository intelligence

- Use CODE_MAP.md to navigate the project.
- Use Serena or Code Graph tools only if connected and operational.
- Fall back to native search tools when MCP fails.
- Do not repeatedly retry unavailable MCP servers.
- Never read entire large source files unnecessarily.

## Repair

- Identify the root cause before editing.
- Prefer the smallest correct patch.
- Preserve resource safeguards, checkpoint integrity and database records.
- Do not suppress errors to hide bugs.

## Verification

- Add a targeted regression test.
- Run relevant tests using py.
- Review git diff.
- Verify the original error is resolved.
- Stop after two unsuccessful attempts and report the blocker.

Use concise Vietnamese reports.
Do not claim completion without actual test results.