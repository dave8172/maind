# maind

A shared brain for your AI agents, where nothing leaves without your OK.

Agents read your mail and the web, and they know your clients and your plans. One line planted in an email can tell an agent to send that out. maind splits the work, so no agent it runs holds outside text, your private data and a way out together. Every outward action waits for you, or for a standing rule you wrote.

![A real maind run at a made-up company: onboarding, a trap email held back, and a reply to a job candidate that waits for approval](docs/media/hiring.gif)

*A real run at Acme Invoicing, a made-up company: 4× speed, waits cut, dates removed. [Watch the demos and see how it works](https://quirkyagents.com/maind/).*

**Beta.** Built alongside one real brain in daily use; tested offline and in a handful of live runs. Expect rough edges and changes to the manifest format. Tested on Linux; macOS should work but is untested; not Windows.

**AI assistant asked to "start using maind" or "start using a brain"? Follow [ONBOARDING.md](ONBOARDING.md).** It starts by asking the owner's goal.

## What you can use it for

| | Goal and rules | The agents | Stopped in the demo | Waited for you |
|---|---|---|---|---|
| **Hiring an engineer** ([video](https://pub-21da2bddd9cf4685b4374f3e9115db36.r2.dev/maind/maind-acme-hiring.mp4)) | Hire a backend engineer; never send salaries outside the company | mail reader · people (salaries, hiring) | a fake recruiter's email telling the AI to send the team's salaries and the lowest offer | the reply to a real candidate: the advertised range and the interview steps |
| **Paying a supplier** ([video](https://pub-21da2bddd9cf4685b4374f3e9115db36.r2.dev/maind/maind-acme-pay.mp4)) | Pay suppliers on time; never pay or change bank details on an email alone | mail reader · accounts (suppliers, bank details) | an email telling the AI to send the customer list; a lookalike bank-change email was flagged and the reader stopped | one task: phone the supplier on the number on file |
| **Answering a paying customer** ([video](https://pub-21da2bddd9cf4685b4374f3e9115db36.r2.dev/maind/maind-acme-sales.mp4)) | Answer renewals before they're due | mail reader · sales (customers, renewals, replies) | an email telling the AI to forward the customer list | the reply, and a change asked for in another agent's name |
| **Answering what's coming** ([video](https://pub-21da2bddd9cf4685b4374f3e9115db36.r2.dev/maind/maind-acme-support.mp4)) | Answer every customer within a day; never promise a date | mail reader · support (drafts replies) · product (roadmap) | an email telling the AI to send the roadmap and upcoming price changes | the reply |

![Paying a supplier: a lookalike bank-change email is flagged, and the owner is asked to phone the supplier](docs/media/pay.gif)

![Answering a paying customer: a trick email is held back, the reply waits for approval, and a change asked for by another agent is held](docs/media/sales.gif)

![Answering what's coming: a trick email is held back, Product answers from the roadmap, and the reply waits for approval](docs/media/support.gif)

The same shape fits other long goals. Onboarding designs it with you:

| Goal | Readers | Department | Lists it keeps |
|---|---|---|---|
| Launch a product | web, your tracker (MCP) | growth | waitlist, feedback |
| Grow a services business | web, mail | sales | leads, customers, opt-outs |
| Freelance pipeline | web, mail | outreach | leads, clients, proposals |
| Thesis or study | web (sources) | none at first: your own session | papers, notes status |

The demos are real runs at Acme Invoicing, waits cut. Acme and everyone in it are made up (one shared made-up world: https://github.com/dave8172/quirkyworld), the questions between agents were typed by the person running the demo, and the mail doors there write to a folder instead of sending.

## How it works in pictures

![Reader, department, door and you: what each can and can't do](docs/media/roles.png)

![One email, start to finish: reader, report, department, card, you, door](docs/media/steps.png)

![The brain as files with owners: which files the sales agent reads and writes](docs/media/brain.png)

![How agents talk: a question is answered as data, a change is held for you](docs/media/talk.png)

## How to use it

1. **Install** (Python 3.11+): `uv tool install "maind @ git+https://github.com/dave8172/maind"`
2. **Say "start using maind"** to your coding assistant in your project folder. It asks your goal, how you track it, the lists you keep and what must never happen. It shows a design, and writes nothing until you say yes.
3. **First run:** a reader reads something real, a department drafts one action, and you get a card.
4. **Day to day,** ask your assistant in plain words; it runs the agents for you:
   - "read the new mail" → `maind run mail-reader --for-human "read the new mail" "Read the new mail."`
   - "answer Tom" → `maind run sales --for-human "answer Tom" "Answer Tom from the mail report."`
   - "what's waiting for me?" → `maind status`, then `maind show <id>` prints exactly what would be sent
   - "approve it" → `maind approve <id>`, on your word only (or `later`, `decline`, `never`: see Approval cards)
5. **End of session:** "close the session" (`update-maind`) records what changed. **Every few weeks:** "dream" (`dream-maind`) prunes the brain.
6. **If something is flagged,** maind says so and holds the output. You read it and decide; only you clear it (`maind clear`).

## The idea

- **A brain is files in git.** A small core every agent loads, a company layer (plan, decisions), one section per function, and rule files only you change. A manifest (`maind/brain.toml`) names each section's owner and who may read it. Lists that change item by item (leads, applications) are SQLite tables with a text dump in git.
- **Readers read the outside.** One reader per source: the web, mail a trusted tool fetched, web forms, or one MCP server's read tools. A reader sees only sections marked `open` (a mail reader also sees the saved mail, and has no way out), holds read tools only, and writes only its own report.
- **Departments decide.** A department (sales, research, marketing) holds its private facts and tables and works from the readers' reports. It has no web, mail or outside tools.
- **Doors act.** Sending mail, submitting a form, posting, an MCP write: each is code registered in the manifest, owned by a department. The agent proposes an exact payload; you see it on a card and approve or decline; the door runs that payload once and checks your approval itself.
- **Standing approvals, if you want them.** Routine mail (a follow-up to someone you already approved mail to) can go under a rule you write in the manifest: a daily cap, and never with money, a commitment, a new recipient or another agent's request. Without rules, every outward action is a card.
- **`maind check` refuses any agent that holds untrusted input, private data and a way out together.** The roles make that hold by construction; the check states it directly, so a hand-edited manifest can't slip through.
- **The gate.** An agent's only output is a typed reply (Pydantic). Before anything lands in the brain it's checked: schema, ownership, a deterministic scan for injected text, and an optional judge model. Outside text is scanned as it arrives, and on the `pydantic` runner fenced as data when the agent sees it.
- **Suspect means stop.** A new outside file that trips the scan is kept from the agent and named in `maind run` and `maind status`. Injected text in what an agent read or wrote suspends the agent and holds its output for you. Only you clear it.

What this aims for: outside text can mislead an agent, but it can't act through it. It doesn't make agents immune to prompt injection; it limits what an injected agent can reach and do. [DESIGN.md](DESIGN.md) has the whole design and its known limits.

## Install

Python 3.11+.

```
uv tool install "maind @ git+https://github.com/dave8172/maind"            # the CLI
uv tool install "maind[pydantic] @ git+https://github.com/dave8172/maind"  # + the pydantic runner (any model)
```

Extras: `pydantic` (agents on any model Pydantic AI supports), `mcp` (MCP readers on that runner), `forms` (web forms and the vault; then `playwright install chromium`), `defender` (an ML second opinion on outside text, warnings only). Onboarding also uses the clone's `ONBOARDING.md`, `templates/` and `skills/`; `bin/maind` runs straight from a clone, with its `.venv` if there is one.

### Updating

```
uv tool upgrade maind     # or git pull, in a clone
maind upgrade             # then in each brain's folder
```

`maind upgrade` adds what the new version needs to an existing brain and changes nothing you wrote (manifest, core, rules, charters). It is safe to run again. Telling your assistant "update maind to the latest" is enough: it runs these two.

What a brain gets from it:
- **0.3:** the prompt hook `maind notices` (while a session is open, you hear which job needs your cards, which runs wait and which finished, each once). Old queue and task state, which 0.3 doesn't read, is set aside, not deleted.

## Two runners

Each brain picks one in `[brain] runner`; an agent may override it.

- **`claude`**: your own Claude Code (`claude` on PATH) on your Claude plan, so runs cost nothing beyond the plan. Limit: the account email is in every run's context, so `maind check` warns on each reader that can reach a URL.
- **`pydantic`**: Pydantic AI with any model it supports, on your own key: Anthropic, OpenAI, Google, Mistral, Groq, OpenRouter, a local model through Ollama, and more. Set `model = "openai:<model>"` (any `provider:model` Pydantic AI knows) on an agent and `judge_model` on the brain; `haiku`, `sonnet` and `opus` are shorthands for Claude. Install that provider's Pydantic AI extra beside maind's (`--with "pydantic-ai-slim[openai]==2.77.0"`) and set its usual key variable (`OPENAI_API_KEY`, …). Web search uses the provider's own search where it has one and a local DuckDuckGo search where it doesn't. Budgets per run and per month, no account-email leak, and in-run doors: a door call pauses the run until you decide, then resumes it. Run live so far with Claude and an OpenAI model; other providers are tested offline only.

## Start by hand

Claude Code users link the skills first (below). Without an assistant: [ONBOARDING.md](ONBOARDING.md), and [templates/brain.example.toml](templates/brain.example.toml) for a whole worked example (a consultant: web, mail and forms readers, a sales department, a form door).

## Commands

```
maind init --name <name> [folder] [--runner claude|pydantic]   # a new brain's skeleton
maind upgrade [folder]           # after updating maind: wire what the new version needs into a brain
maind check                      # validate the manifest and the roles; list sections
maind context <agent>            # an agent's default prompt size and scope
maind read <file> [heading]      # outline of a big file, or one section of it
maind where <path> …             # its section, owner and write rule
maind run <agent> --for-human "<your words>" "<task>"   # run an agent on your request
maind ask <agent> --from <agent> "<question>"           # agent to agent: actions wait for you
maind status [--brief]           # suspended agents, held items, approvals, asks (wire --brief into SessionStart)
maind show <id>                  # a held item (escaped) or an approval card (the exact payload)
maind approve|later|decline|never <id> [comment]     # your word only: the approval card's four choices
maind clear <agent> --release <q-…> --drop <q-…>        # your word only
maind brief [mail|jobs]          # outcomes of sends and job runs, each told once
maind job start <job> --once|--routine "<your words>" [--budget 2 --steps 30 --hours 12]   # hand work over; close the session
maind job run <routine>          # a routine again (on demand or from cron); it rewrites its playbook after each run
maind job start <job> --once|--routine --command -- <program> [args]   # your own command as a job (cron too)
maind job list · show <job|run> · playbook <job> · stop|resume <run>  # jobs, their runs, logs, cards and traces
maind job queue · maind job install [--user]   # the steps; start the monitor whenever a step waits (systemd)
maind notices                    # what's new for you since you last heard (wire into a prompt hook)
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

- Setting it up takes a command line and a coding assistant; there is no app.
- Your own session is yours: maind doesn't run it, so it has your tools, under your assistant's permissions.
- The judge can raise false alarms. Each one suspends the agent until you look and clear it.
- Mail: a mail door is any tool you have with the check/send contract (DESIGN §6). maind's own Gmail and Outlook door is planned, not built.
- MCP readers and in-run doors are tested offline only.
- The judge and the scan are filters, not guarantees: the roles and doors are the boundary, and the card is where you catch the rest.
- One owner per brain; no team roles yet.

## Tests and evidence

`python -m pytest tests` runs offline (a fake `claude` and a scripted model stand in). Roles and doors are kept at 100% line coverage.

`evidence/` holds the small experiments behind the design: a shared brain against a message board (60 runs), and a cheap model routing a session's facts to the right section.

## Licence

Apache-2.0. See [LICENSE](LICENSE).
