# Onboarding: start using maind

**For the AI assistant.** The owner said something like "start using maind" or "start using a brain" in their project. Follow this file from top to bottom. The design rules behind each step are in `DESIGN.md` (§14 for onboarding); read §1–§3 and §6 before step 4.

Ask before you build. One question at a time, in plain words, with examples. Write nothing into their folder before step 6, and nothing at all that they haven't seen in step 5.

## 0. Get maind and look at the folder

1. **Fetch maind** outside the owner's project, e.g. `git clone https://github.com/dave8172/maind ~/.local/share/maind`. Install it in the clone: `python3 -m venv .venv && .venv/bin/pip install -e .`, adding the extras the design will need once step 3 is answered (`-e ".[pydantic,mcp,forms]"`: `pydantic` for an API key, `mcp` for an MCP reader on it, `forms` for web forms and the vault, then `.venv/bin/playwright install chromium`); `bin/maind` runs straight from it. Put it on PATH (`ln -s <clone>/bin/maind ~/.local/bin/maind`) so settings and hooks can call `maind`.
2. **Claude Code?** If you are Claude Code, also link the skills: `ln -s <clone>/skills/* ~/.claude/skills/`. (`start-maind` is this onboarding; `update-maind` closes a session; `dream-maind` prunes.) Other assistants: read `skills/update-maind/SKILL.md` and `skills/dream-maind/SKILL.md` when the owner closes a session or asks for a dream. Agent runs (`maind run`) need Claude Code (`claude` on PATH) on the `claude` runner, or an Anthropic API key on the `pydantic` runner (step 3.5); everything else works from any assistant with files and a shell.
3. **Already a brain?** If `maind/brain.toml` exists here or in a parent folder, stop: say so, run `maind check`, and offer the close (`update-maind`) or a dream instead. One brain per company.
4. **What's here.** List the folder (depth 2, skipping `.git`, `node_modules`, virtualenvs). Read the instruction files (`CLAUDE.md`, `AGENTS.md`, `README.md`) and outline big docs (`maind read <file>`); never read everything. Note: an existing git repo, existing plans or goal docs, lists kept in spreadsheets or CSVs.
5. **Other brains on this machine?** `ls ~/.maind` shows the state folders of brains made with the default; `find ~ -maxdepth 4 -path '*/maind/brain.toml'` finds their manifests. If there are some, ask whether this brain shares a projects folder with them (DESIGN §12); that comes back in step 6.

## 1. The goal (ask first)

> "What do you want maind to help you reach? Something that takes months or years. For example: grow and run my business, find a new job, launch a product and get paying users, build a steady client pipeline as a freelancer, finish a thesis."

Then: any figure and horizon ("$100K a year within five years", "an offer by March", "100 paying users this year"). Keep their words; they go into the core verbatim.

## 2. The northstar and how they track

1. > "What single number tells you the goal is getting closer?" (profit per month, interviews per month, paying users). Offer one from their goal if they're unsure; they choose.
2. > "How do you think about progress: by what lines?" Examples: a business by product line or customer segment; a freelancer by way of earning (retainers, projects, a marketplace); a job search by target role. Ask, don't assume.
3. For each line: one or two **leading metrics** (move before the northstar: replies, applications sent, demos booked) and **what it holds now plus its next 3–4 steps**.
4. > "Where do you want to see progress?" (this plan file, a dashboard, a notes app). One copy is the source; the others are kept in step at each close.

## 3. Lists and rules

1. **Lists**: > "Which lists do you keep that change item by item?" Anything with rows (leads, customers, applications, contacts, opt-outs, orders) becomes a **SQLite table** owned by the department that works it. Reasons, rules and verdicts stay prose.
2. **Hard rules**: > "What must never happen? What should always wait for your OK?" (sending email, spending over an amount, deleting, posting publicly, naming someone). Outward actions always wait for them in maind; ask what else, including a monthly cap on agent runs if they pay per use. → core, `## Rules` (in words: core holds no money figures); a cap becomes each agent's `budget_month_usd` and `budget_run_usd` in the manifest (step 6.3).
3. **Decision rule**: > "When two good things compete for your time, which wins?" (the long-term goal over quick money; customers already paying over new ones). → core, `## Decision rule`.
4. **Services they already use**: > "Which tools do you already keep work in that agents should read? A notes app, an issue tracker, a CRM, a calendar. And should agents ever change anything there?" Each one with an MCP server can become an **MCP reader** (step 6.3), with only its read tools listed, once a function needs it (step 4). It must run headless with a token (a local server, or a remote one with a token header); a hosted server that only signs in through a browser won't work for agent runs. Changing anything there is a door the owner approves each time, or simply not allowed; say which.
5. **How agents run**: > "Do you use Claude Code on a Claude plan, or do you have an API key for a model provider (Anthropic, OpenAI, Google, a local model…)?" A plan → `runner = "claude"`: runs cost nothing beyond the plan, but the account email is in every run's context, so `maind check` warns on readers that can reach the web. A key → `runner = "pydantic"`, with `model = "<provider>:<model>"` on each agent and `judge_model` on the brain (Claude shorthands: `haiku`, `sonnet`, `opus`; another provider also needs its `pydantic-ai-slim` extra installed): cents a run, no email leak, budgets per run and per month. Both can mix: an agent may override the brain's runner.

## 4. Design the brain

Work it out yourself from DESIGN.md's architecture; don't ask them to design it.

- **Functions:** the jobs that recur on the way to the northstar. A function with its own facts or lists → a department section with one owner. The rest stays in `company` (the plan, decisions, verdicts), owned by the orchestrator.
- **Roles from the first day, few agents:** the orchestrator (you, trusted), **the readers the first function needs** (one per source, usually one or two), and **one department** that decides from their reports. Services from step 3.4 that no function needs yet wait. Add more as use shows need.
  - A **reader** (role `reader`) reads one `source`: `web`, `mail` (mail a trusted tool fetched), `forms`, or `mcp:<server>`. Read tools only, open sections only; it writes only its own report section (`outside = true`, `open = true`; a mail reader's may stay private). Its writes pass the gate.
  - A **department** (role `department`) holds the function's private facts and tables and reads the reports. It has read tools only: no web, no mail, no outside MCP.
  - Work that needs no outside text is the orchestrator's until it grows.
- **Doors at setup, only where they exist** (`[[door]]`, owned by the department; DESIGN §3): a **form** door (`command = "builtin"`, needs the `forms` extra) if it applies to things; a **mail** door only if they have a mail tool with the check/send contract (DESIGN §6); a **post** or **MCP-write** door for a command they trust (pydantic runner). Without a door, outward work is an `actions` entry: the owner approves it and does it themselves. Every door payload waits for the owner's OK, each time.
- **Keep the three apart:** sections are private unless marked `open = true`; a reader sees only open ones, and no agent holds untrusted input, private data and a way out together (`maind check` refuses it).
- **Talk, minimally:** standing context through **exports** (one file, one writer, a named reader: the orchestrator's brief to a department, a department's report back); one-off questions through `maind ask`; actions always through the owner.
- **Metrics:** northstar in core; line metrics in the plan's table; the counts come from tables (rows by status, by date). Check the northstar is countable: if nothing they keep records it (interviews, say), propose the table with dated rows and say why.
- **Existing files stay where they are.** Sections map paths; propose a move only when a file mixes two owners, and only with their OK.

Typical shapes (a starting point, adjust to what they said):

| Goal | Tracking lines | Readers (source) | Department · doors | Tables |
|---|---|---|---|---|
| Grow a services business | by offer or customer segment | scout (web), mail-reader (mail) | sales · mail door if they have a mail tool | `crm.sqlite`: leads, customers, opt_outs |
| Run a shop | by product line | scout (web), an MCP reader for the shop platform | marketing · none at first (`actions`) | orders summary, customers, suppliers |
| Find a job | by target role | scout (web: finds roles), form-reader (forms) | applications · form door (`builtin`) | `jobs.sqlite`: applications; `contacts.sqlite` (restricted): recruiters |
| Launch a product | by stage: build, users, revenue | research (web), an MCP reader for the tracker | growth · none at first | `users.sqlite`: waitlist, feedback |
| Freelance pipeline | by way of earning | scout (web), mail-reader (mail) | outreach · mail door if they have a mail tool | `crm.sqlite`: leads, clients, proposals |
| Thesis or study | by chapter or paper | research (web: sources) | the orchestrator (no department yet) | `sources.sqlite`: papers, notes status |

`templates/brain.example.toml` is a whole worked example (a consultant: web, mail and forms readers, a sales department, a form door); `maind check` passes on it.

Lists of people (contacts, customers, recruiters) are **restricted**: their own database in their own section, never readable by an agent with web or form tools. A business brain is the most complex: start with the plan and one department that touches money, add the rest as use shows need.

## 5. Show the design, get a yes

One short message:
- the goal, northstar and tracking lines in their words;
- a table: section · holds · owner · who reads it;
- the agents: name · what it does · role (orchestrator, department, reader + its source) · what it may never do;
- the doors: name · kind · what runs it · which department owns it (or "none yet: outward work comes as actions you approve");
- the runner (their plan or an API key) and, for an API key, a monthly cap;
- the tables and their columns;
- what stays where it is, and anything you'd move (with why).

Change it until they say yes. Nothing is written before.

## 6. Build it

1. `maind init --name <name>` in their folder (`--orchestrator <name>` to call the trusted agent something other than `dev`; `--core <file>` if they already keep a purpose doc; `--no-claude` if you aren't Claude Code; `--runner pydantic` for an API key, from step 3.5). It writes the manifest (each section's include patterns only for files that exist, the rest named in a comment), your charter, `CORE.md` and `PLAN.md` (only if missing), the state folder (`~/.maind/<name>`), the session-start status line and approval prompts, and `.gitignore` lines for databases. It refuses an existing brain.
2. **Fill core** (goal, northstar, hard rules, decision rule) with their words, and **the plan's table** (one row per line: metric, now, next steps). Core stays short: every agent loads it.
3. **Readers, the department and doors:** add each `[[section]]`, `[[agent]]` and `[[door]]` to `maind/brain.toml` the way `templates/brain.example.toml` does (kinds and fields: DESIGN §2–§3), with a charter for each agent in `maind/agents/` started from `templates/agents/` (`reader-web.md`, `reader-mail.md`, `reader-forms.md`, `reader-mcp.md`, `department.md`, `research.md`). Each reader owns one report section the department reads. Raw outside text a trusted tool saves (fetched mail) is a `restricted` section owned by you, `outside = true`, read only by its mail reader. Exports for each agent's standing context: an export may sit inside a department's folder, because a file belongs to the section with the **longest matching path** (`root` + pattern), so a narrower export pattern wins.
   **Folders and budgets:** create each section's `root` (`check` refuses a missing one) and put a `.gitkeep` in each empty report folder, so a fresh clone checks too. You may seed a department's first files (playbook, brief) during onboarding; after that, its own agent writes them. On the `pydantic` runner, set `budget_month_usd` (and `budget_run_usd`) on each agent so the sum stays under the owner's cap, with room for the judge. Hard rules a department works under (contact limits, preferences) go in its charter or a rules section naming it: code can't check them, so they're also why every outward action is a card.
   **MCP servers, up front:** for each service from step 3.4, write its server's config (the `mcpServers` JSON Claude Code uses) to `maind/mcp/<server>.json`, point the reader's `mcp_config` at it, and list only its read tools in `mcp_read_tools` (read each tool's description, from its docs or by listing the server's tools with its token; judge by what it does, not its HTTP verb: a search sent as POST is a read; anything that creates, updates, sends or deletes is a write tool). The key under `mcpServers` must be the server name in `source = "mcp:<server>"` (`check` refuses another). Tokens go in the config as `${VAR}` and in maind's own environment, never in the brain.
   **Map every existing file** the brain should know: `maind where <file>` for each doc found in step 0.4; one that says *no section* gets a section's `include` or stays outside the brain on purpose. `maind check` doesn't list unowned files.
4. **Tables:** create each database (the `sqlite3` CLI, or Python's `sqlite3` module when the CLI is missing) in the owning department's section; the section's `include` covers both `<db>.sqlite` and its `<db>.sql` dump (`maind check` refuses the dump in a different section) (a primary key, `CHECK` constraints for status values), import any list they already keep, then `maind table <db> --dump` for the text dump git keeps. A fresh machine restores with `sqlite3 <db> < <db>.sql` (or `executescript` in Python). The list they imported from (a CSV, a sheet) now duplicates the table: propose archiving or removing it, on their OK.
5. **Other brains** (step 0.5): `[[peer]]` and `[[project]]` entries, then `maind access` to preview and `--write` on their OK. The other brain's owner adds the matching peer on their side.
6. `maind check` until ok. `maind context <agent>` for each agent: a few thousand tokens; trim views that are larger. `maind check` enforces the roles and **keeps the three apart**; read its warnings too.
7. **Tell the next session it's a brain:** add a short block to the instruction file their assistant loads every session (`CLAUDE.md`, `AGENTS.md`, `GEMINI.md`): this folder is a maind brain; `maind status` at the start; close with `update-maind`; prune with `dream-maind`; outward actions wait for the owner.
8. **A first run that ends in a first approved action**, once they agree to its cost (estimate it first: one run is one model session; on a plan it costs nothing extra). On the `pydantic` runner the key comes first: for Anthropic, `maind vault ask anthropic-api-key:secret --why "API key for maind's pydantic runner"` (the vault needs the `forms` extra) or `ANTHROPIC_API_KEY` in maind's environment; for another provider, its usual variable (`OPENAI_API_KEY`, …) in maind's environment. The judge runs on the same runner and key.
   1. The reader, on a small real task: `maind run <reader> --for-human "<their words>" "<task>"`. Show the report it wrote and the run's outcome (`clean`, or held items and why).
   2. The department, from that report: `maind run <department> --for-human "<their words>" "<task that leads to one outward step>"`. It proposes one real action, or a door payload. A form needs a form-reader's report of that form first (reader → form-reader → department), and the owner's details: the first thing they see may be a one-time secure page asking for them (`@profile` keys) and `maind form files` for the resume, then the card. Some sites show a captcha at submit; then the card's answers are theirs to paste.
   3. `maind status` lists the card; `maind show <id>` prints exactly what would happen. The owner picks one of the approval card's four choices (approve, ask me later, decline, never ask again), and you run `maind approve|later|decline|never <id> "<comment>"` on their word only, or ask it with the MCP tool `ask_approval`, which records their own click. A door then runs that exact payload once; an action is theirs to carry out.
   That is the whole loop: outside text came in through a reader, the department decided, nothing left without the owner's OK.

## 7. Git

> "I recommend keeping the brain in git: you get its full history, an undo for any change, and one commit per agent run as an audit trail. Shall I set it up?"

- **Already a repo:** commit the brain files there, after the staged-file check below.
- **No repo:** `git init`, the check below, then the first commit. A folder that was never in git usually holds things that were never meant for it.
- **Before the first commit:** a secret in a commit stays in history even before any push, and removing it means rewriting history. So:
  1. **`.gitignore` first.** Read it, or write one. Keep out databases, `.env` files, virtual environments and business files the owner keeps private (workbooks, exports, contracts, scans); ask which of those the folder holds.
  2. **Stage, then check what's staged.** For each value in each `.env` file, search the staged files for it. Report only the variable and file names, never the value. List every staged spreadsheet, PDF and archive, and confirm each with the owner.
  3. **Commit only when both are clean.**
- **A remote** is their choice: connect a repo they already have, or create a new **private** one (`gh repo create --private`). Before the first push, scan the whole history for secrets and big files (DESIGN §11). Databases stay out; their `.sql` dumps go in, except a restricted table of people (contacts, recruiters) if the remote may ever be shared: keep that dump out too.
- **Paths are absolute** in `brain.toml` (section roots, state). A clone on another machine or a moved folder needs them rewritten, then `maind check`.

## 8. Tell them how it grows

Close with a short note, in your words:
- **It gets better with every use.** At the end of each session, say "close the session" (the `update-maind` skill): it records what changed into the right sections, reports by their tracking lines, and proposes shape changes the session showed (a new table, a new department, a line with no metric). They approve every change to the rules.
- **Every few weeks, "dream"** (the `dream-maind` skill): prunes stale lines, splits big sections, keeps each agent's context small, so runs stay cheap and correct.
- **They approve every outward action** (email, form, post, spend) and only they clear a flagged agent. Once routine mail makes cards a habit, they can write a standing approval for it (`[[standing]]`, DESIGN §6); don't propose one in the first weeks.
- Where to see progress, and the one command that shows anything waiting for them: `maind status`.
