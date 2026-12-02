# maind: working on the method and the CLI

**This repo is the method and the CLI, not anyone's brain.** Brains live with their owners, each in its own folder (`maind init`). Work here changes the design, the gate, the roles, the runners and the doors; work *inside* a brain (running agents, approving, clearing) happens in that brain's session.

- **`DESIGN.md` is the source of truth.** Change it first, then code. Its invariants (principles 3–6: outside reads, inside decides, doors act; the three never together; only the owner approves or clears) don't weaken without the maintainer's word.
- **No one's specifics in this repo:** examples use `acme`, `/home/you`, `example.com`. Run a privacy scan before every push.
- **Tests are offline:** `.venv/bin/python -m pytest -q tests` (a fake `claude` and a scripted Pydantic AI model stand in). Roles and doors stay at 100% line coverage: `pytest --cov=maind.roles --cov=maind.doors`. Live checks run against a real brain, and each notes its cost from the run report.
- **Files under ~1,000 lines; Python 3.11+.** Pydantic AI and the harness are pinned exactly; bump them only with the test suite.
- **Onboarding gaps are fixed in `ONBOARDING.md`** (and `templates/`), never patched in a user's brain.

## Facts that shaped it (tested with Claude Code 2.1.330)

- `claude -p --restricted` confines file tools to the working dirs, removes Bash, WebFetch and code tools unless `--tools` names them, and ignores user and project settings. `--settings` (hooks, permissions) still applies.
- `--json-schema` gives `structured_output` in `--output-format json`; Pydantic re-validates.
- `PostToolUse` hooks from `--settings` run in print mode and see `tool_response`. They return `additionalContext` to warn the model.
- The account email is in every `claude -p` run's context (even with `--system-prompt`); only `--bare` with an API key avoids it. Readers with web tools could leak it by URL; `maind check` warns.
- A deny rule `Edit(//path/**)` blocks Edit and Write there but not Read. In `claude -p`, reading outside the working folder needs a permission nobody can give, so test reads interactively or with `--add-dir`.
- WebFetch returns a model's summary of the page, so raw injection text often doesn't reach the agent's context or the hook. The reply scan and the agent's own `suspicious_input` carry more of the load.

## Open

- False positives: research that describes attacks trips the scan (the override rule fires only on wording aimed at the reader). Watch the rate before loosening anything.
- A "retry with reason" verdict for plain schema or scope mistakes when nothing else tripped.
- Standing approvals cover mail only; forms, posts and MCP writes always get cards. A reviewer on a second model (flags only) is not built.
