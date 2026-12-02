# maind

A shared brain for your AI agents, where nothing leaves without your OK.

Agents that read the outside world never hold your private data, the agents that decide never read the outside raw, and every outward action waits for you, or for a standing rule you wrote.

**Beta.** Built alongside one real brain in daily use; tested offline and in a handful of live runs. Expect rough edges and changes to the manifest format. Tested on Linux; macOS should work but is untested; not Windows.

**AI assistant asked to "start using maind" or "start using a brain"? Follow [ONBOARDING.md](ONBOARDING.md).** It starts by asking the owner's goal.

## The idea

- **A brain is files in git.** A small core every agent loads, a company layer (plan, decisions), one section per function, and rule files only you change. A manifest (`maind/brain.toml`) names each section's owner and who may read it. Lists that change item by item (leads, applications) are SQLite tables with a text dump in git.
- **Readers read the outside.** One reader per source: the web, mail a trusted tool fetched, web forms, or one MCP server's read tools. A reader sees only sections marked `open`, holds read tools only, and writes only its own report.
- **Departments decide.** A department (sales, research, marketing) holds its private facts and tables and works from the readers' reports. It has no web, mail or outside tools.
- **Doors act.** Sending mail, submitting a form, posting, an MCP write: each is code registered in the manifest, owned by a department. The agent proposes an exact payload; you see it on a card and approve or decline; the door runs that payload once and checks your approval itself.
- **Standing approvals, if you want them.** Routine mail (a follow-up to someone you already approved mail to) can go under a rule you write in the manifest: a daily cap, and never with money, a commitment, a new recipient or another agent's request. Without rules, every outward action is a card.
- **`maind check` refuses any agent that holds untrusted input, private data and a way out together.** The roles make that hold by construction; the check states it directly, so a hand-edited manifest can't slip through.
- **The gate.** An agent's only output is a typed reply (Pydantic). Before anything lands in the brain it's checked: schema, ownership, a deterministic scan for injected text, and an optional judge model. Outside text is scanned as it arrives, and on the `pydantic` runner fenced as data when the agent sees it.
- **Suspect means stop.** Injected text in what an agent read or wrote suspends the agent and holds its output for you. Only you clear it.

What this aims for: outside text can mislead an agent, but it can't act through it. It doesn't make agents immune to prompt injection; it limits what an injected agent can reach and do. [DESIGN.md](DESIGN.md) has the whole design and its known limits.

## Install

Python 3.11+.

```
uv tool install "maind @ git+https://github.com/dave8172/maind"            # the CLI
uv tool install "maind[pydantic] @ git+https://github.com/dave8172/maind"  # + the pydantic runner (any model)
```

Extras: `pydantic` (agents on any model Pydantic AI supports), `mcp` (MCP readers on that runner), `forms` (web forms and the vault; then `playwright install chromium`), `defender` (an ML second opinion on outside text, warnings only). Onboarding also uses the clone's `ONBOARDING.md`, `templates/` and `skills/`; `bin/maind` runs straight from a clone, with its `.venv` if there is one.

## Two runners

Each brain picks one in `[brain] runner`; an agent may override it.

- **`claude`**: your own Claude Code (`claude` on PATH) on your Claude plan, so runs cost nothing beyond the plan. Limit: the account email is in every run's context, so `maind check` warns on each reader that can reach a URL.
- **`pydantic`**: Pydantic AI with any model it supports, on your own key: Anthropic, OpenAI, Google, Mistral, Groq, OpenRouter, a local model through Ollama, and more. Set `model = "openai:<model>"` (any `provider:model` Pydantic AI knows) on an agent and `judge_model` on the brain; `haiku`, `sonnet` and `opus` are shorthands for Claude. Install that provider's Pydantic AI extra beside maind's (`--with "pydantic-ai-slim[openai]==2.77.0"`) and set its usual key variable (`OPENAI_API_KEY`, …). Web search uses the provider's own search where it has one and a local DuckDuckGo search where it doesn't. Budgets per run and per month, no account-email leak, and in-run doors: a door call pauses the run until you decide, then resumes it. Run live so far with Claude and an OpenAI model; other providers are tested offline only.

## Start

Say "start using maind" to your assistant in your project folder (Claude Code: link the skills first, below). It asks your goal, how you measure progress, the lists you keep, your hard rules, the services you use and how agents should run; shows you a design; builds it with `maind init`; and ends with a first run that ends in a first approved action.

By hand: [ONBOARDING.md](ONBOARDING.md), and [templates/brain.example.toml](templates/brain.example.toml) for a whole worked example (a consultant: web, mail and forms readers, a sales department, a form door).

## Commands

```
maind init --name <name> [folder] [--runner claude|pydantic]   # a new brain's skeleton
maind check                      # validate the manifest and the roles; list sections
maind context <agent>            # an agent's default prompt size and scope
maind read <file> [heading]      # outline of a big file, or one section of it
maind where <path> …             # its section, owner and write rule
maind run <agent> --for-human "<your words>" "<task>"   # run an agent on your request
maind ask <agent> --from <agent> "<question>"           # agent to agent: actions wait for you
maind status [--brief]           # suspended agents, held items, approvals, asks (wire --brief into SessionStart)
maind show <id>                  # a held item (escaped) or an approval card (the exact payload)
maind approve <id> · maind decline <id> [reason]        # your word only
maind clear <agent> --release <q-…> --drop <q-…>        # your word only
maind brief                      # outcomes of sends and other long work, each told once
maind table <db> --dump          # a table's text dump for git
maind form read <url>            # a web form's fields and typed answers schema (reads only)
maind vault ask <keys…> --why "…"                       # your details, asked on a one-time secure page, encrypted
maind access [--write]           # several brains on one machine: project ownership → edit locks
```

## Skills that come with it

`skills/` holds Claude Code skills. Install by linking each into `~/.claude/skills/` (`ln -s <clone>/skills/* ~/.claude/skills/`); other assistants can follow the same files by hand.

- `start-maind`: onboarding ("start using maind"), runs [ONBOARDING.md](ONBOARDING.md).
- `update-maind`: close a session by writing what the next one needs into the brain under its rules.
- `dream-maind`: prune the brain: stale lines, oversized sections, wide views, old run records.

## Known limits (beta)

- Mail: a mail door is any tool you have with the check/send contract (DESIGN §6). maind's own Gmail and Outlook door is planned, not built.
- MCP readers and in-run doors are tested offline only.
- The judge and the scan are filters, not guarantees: the roles and doors are the boundary, and the card is where you catch the rest.
- One owner per brain; no team roles yet.

## Tests and evidence

`python -m pytest tests` runs offline (a fake `claude` and a scripted model stand in). Roles and doors are kept at 100% line coverage.

`evidence/` holds the small experiments behind the design: a shared brain against a message board (60 runs), and a cheap model routing a session's facts to the right section.

## Licence

Apache-2.0. See [LICENSE](LICENSE).
