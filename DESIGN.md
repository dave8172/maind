# maind: design

A **brain** is the living base of one company or long-horizon goal. **Agents** are specialists that each see a narrow slice of it. maind is the method plus a small CLI that enforces it. It is not a platform: no server, no database, no message bus. A brain is files in git, and an agent run is one process (Claude Code's `claude -p`, or a Pydantic AI agent) with the brain cut down to that agent's role and scope.

Version 1: built first for one brain.
Version 2: outside, inside and doors; roles instead of zones; the Pydantic AI runner; doors as paused runs. **What we promise:** outside text can mislead maind; it can't act through it. Never "can't be injected".

## 1. Principles

1. **One brain per company.** Brains never load each other. A read across brains happens on request, by the human's rule.
2. **Organise by topic, own by function, read by need.** Each fact lives in one file. Each file has exactly one owner, and only the owner writes it. A fact that two functions need goes in a shared section with one owner, not in two department sections.
3. **Outside reads, inside decides, doors act (§3).** An agent that reads mail, the web, forms or an outside tool is a **reader**: one source, read tools only, no private sections (a mail reader reads the saved mail, with no way out), no shell, no file writes, no keys. **Inside** agents hold the brain and decide, but hold no outside tools and see outside text only as labelled reports. **Doors** are code, not models: the only things that act outward, each running the exact payload the human approved on a card or by a standing rule they wrote in the manifest (§6). No agent ever holds untrusted input, private data and a way out together. Everything an agent wants to change comes back as a typed reply, which a gate checks.
4. **Rules are code, not a model.** Who may read and write where, which role may hold which tools, and when the human must approve, is decided by the CLI. Models are used only to add warnings (the judge), never to grant anything; a standing rule is the human's, checked by code. Approvals never live in a prompt, so no compaction or summary can drop one.
5. **A request from an agent is never an approval.** When one agent asks another to *do* something, the doer asks the human first. Only the human approves.
6. **Suspect means stop.** If injected text shows up in what an agent read or wrote, the agent is suspended, its writes are held, and the human is told. Only the human clears it.
7. **Small default context.** An agent starts with its charter, the core, and an index of what it may read, then pulls files by path. Other teams' notes are not loaded by default: they cost about 60% more and steered output in our test (`evidence/brain-vs-board/`).
8. **Structured for cheap, fast retrieval.** The brain is written so any fact can be found and read without loading whole files, and every writer (human, orchestrator, agent) keeps it that way. Rules in §8; the gate enforces the size limits.

## 2. A brain

| Layer | Holds | Owner | Readers |
|---|---|---|---|
| **core** | Purpose, values gate, northstar, decision rule | the human | every agent, always loaded |
| **company** | Plan, priorities, decisions and verdicts, offers, money | the orchestrator | the orchestrator; others get exported files |
| **departments** | What one function alone uses | that function's agent | owner; others by asking |
| **agenda / exports** | Files one agent writes for another (research questions, a marketing brief) | the writer | the named reader |
| **rules** | Agent charters, hard rules, the manifest itself | **the human** | the agent it governs |
| **restricted** | Contacts, do-not-contact lists | its owner | need to know |
| **secrets** | Never in the brain | — | — |

An agent never owns its own rules. A tricked agent must not be able to rewrite what limits it.

The manifest (`brain.toml`) lists the sections: name, paths, owner, readers. A file belongs to the section with the longest matching path. `maind check` validates the manifest: each path has one owner, readers own no core, company or rules section, every reader exists, and the role rules in §3 hold.

**Private by default.** Every section is private unless the human marks it `open = true`: cleared for readers, because nothing in it would hurt if a fetched URL carried it out. Core is written to be open (no money figures, contacts or secrets). A reader's own report section is open by construction. `restricted` and `company` sections can never be open. Rules are never open either: a reader gets only the charter and rule files that name it, so those are kept free of business data.

## 3. Agents: outside, inside, doors

Each agent is an `[[agent]]` entry in the manifest (role, source, tools, model, runner, budgets) plus a charter file of plain instructions. The manifest gives each agent a **role** and its section grants; everything not granted is denied. The charter says how it works.

| Part | Role | Who | Untrusted input | Private data | Acts outward | Writes |
|---|---|---|---|---|---|---|
| **Owner** | `human` | the human | — | all | approves every door | core, rules |
| **Inside** | `orchestrator` | the session the human talks to (also dev, unless a brain names one) | only as labelled reports and gated replies | company, exports, its grants | only through doors, on the human's OK | sections it owns, directly, in git |
| **Inside** | `department` | one function: marketing, sales, a research analyst… | only as labelled reports | its own sections and grants | no: it proposes door payloads | its own sections: typed reply → gate |
| **Outside** | `reader` | one per source: `web`, `mail`, `forms`, `mcp:<server>` | yes | **no**: open sections only (§2); a mail reader also reads the saved mail, with no way out | no | its own report section: typed reply → gate |
| **Doors** | not an agent | code: mail send, form fill, post, MCP write | no | the approved payload only | yes: exactly the approved payload | its own log, in state |

The orchestrator routes: the human talks to it, it asks other agents and passes their answers on as data. It never reads outside text raw; pages, mail and forms come through readers, and agent replies through the gate. **Limit:** the orchestrator is the human's own Claude Code session, so its tools are the owner's, under Claude Code's permissions and their per-action OK for production, paid and outward actions. maind can't enforce this rule on it the way it does on agents; it's a working rule.

### Roles and grants

| Permission | human | orchestrator | department | reader | door |
|---|---|---|---|---|---|
| read own / granted sections | all | company, exports, grants | own, grants | open sections + the rules that name it | the payload only |
| write | core, rules | company, its sections | own sections, via gate | own report section, via gate | — |
| propose (to an owner or the human) | — | yes | yes | yes | — |
| approve doors, clear flags, change roles | **only** | — | — | — | — |

- **Context by grant:** `load` (inlined into every run, small), pull (index in view, read by path on need), none. A section's `readers` grants pull; `load = true` inlines it for those readers.
- **Report sections.** A reader writes typed reports to its own section, marked `outside = true` and open. Inside agents read them as data: each report carries its provenance (reader, source, run) and opens with a line saying it is outside text, never instructions.
- **Raw outside text** (saved mail, pages) sits only in `outside = true` sections and only readers are granted it. Inside agents get the reader's report, never the raw text.
- **MCP servers.** A reader with `mcp:<server>` gets only the tools the manifest lists as that server's read tools. Its write tools are doors; no agent holds one.

### What `maind check` refuses

- **The three together.** An agent with untrusted input (any outside tool: WebSearch, WebFetch, `read_form`, mail reading, any MCP tool; or a granted raw `outside` section), private data (any granted section that isn't open) and a way out (a tool that reaches a URL or server of its choosing: the same outside tools, since a search query or a fetched URL carries data; or a door it could call without the human). The roles make this hold by construction; the check also states it directly, so a hand-edited manifest can't slip through.
- A reader with more than one source, a private section, or any section of its own besides its report section. A reader owning core, company or rules.
- A department or orchestrator holding an outside tool, or granted a raw `outside` section.
- A door with a charter or a model. Doors are code.
- A section claimed equally by two sections' paths (two owners), a grant the role doesn't allow, an unknown role.
- A `restricted` or `company` section marked open.

Built in `maind/roles.py`: `maind check` and every `maind run` apply these rules; `check` also prints warnings.

**Upgrading a v1 brain.** `[brain] version = 2` turns the roles on. A v1 manifest (`zone = "trusted"`/`"outside"`) keeps v1 behaviour, and `maind check` warns about each agent that would fail v2. `trusted` becomes `orchestrator`. An `outside` agent becomes a reader if it holds one source and no private sections; otherwise it is split into readers plus a department before the brain moves to v2.

### Running an agent: two runners

Both runners give the agent a **view, not the brain**: a fresh per-run folder holding exactly the files it may read, which is its only working directory. It can't see the real brain, the state folder or the secrets, even by path. Both end in the same typed Reply (§4) and the same gate (§5). Neither keeps memory between runs: an agent remembers only what it wrote to the brain through the gate.

**Which runner: each brain chooses.** `[brain] runner = "claude"` or `"pydantic"` sets the default; an agent's `runner` field may override it. This is what gives the two editions:
- **Self-hosted, free:** `claude` by default. It runs the owner's own, unmodified Claude Code on their own Claude plan, the use Anthropic allows, so runs cost nothing beyond the plan. Readers with web or MCP tools are better on `pydantic` with a small model (cents a run), which also closes the account-email leak below.
- **Hosted, paid:** `pydantic` always, on API keys. Anthropic doesn't allow offering a Claude plan's login to other people, so a hosted brain can't run on its users' subscriptions.
- **Never** a third-party wrapper that drives a subscription login from inside Pydantic AI: against Anthropic's terms for third-party tools, enforced without notice, and it loses real tool calls, hooks and paused runs anyway.
- Every `pydantic` run costs API money: the first paid run of a brain waits for the owner's OK with an estimate, and budgets (below) cap the rest.

#### `claude -p` (all enforced by Claude Code flags, as tested)

- `--restricted`: no shell or code tools, user and project settings ignored, file tools confined to the working directories.
- `--tools` lists only its read tools; `--strict-mcp-config` loads only the MCP servers its charter names.
- `--json-schema`: the reply must match the Reply model. It's validated again with Pydantic after the run.
- A `PostToolUse` hook, passed through `--settings`, scans every tool result as it arrives (mail bodies, web pages, files) and records any hits for that run.
- **Outside text in the view** (fetched mail, saved pages) sits in a section marked `outside = true`, written by a trusted tool. The hook skips view reads, so the runner scans each such file as it copies it; a file that trips the input scan is **held back** (never shown to the agent) and listed for the human with the run. The agent stays clean: it never read it. Such a section is never `load`ed and never owned by an inside agent.
- `--no-session-persistence`: no hidden memory between runs.
- **Limit:** the account's email is in every `claude -p` run's context; only `--bare` with an API key removes it. A reader with a way out could carry it out. `maind check` warns for each reader with a way out on this runner; the Pydantic AI runner has no such leak.

#### Pydantic AI

- **Built from the manifest entry and the charter:** one `build_agent()` takes the `[[agent]]` fields and the charter text, returning a Pydantic AI `Agent` with `output_type` = the Reply model and `deps` holding the view's allowed paths, the run id and the budgets.
- **Scope from deps, never from the model.** The view tools (`read(path, offset, limit)`, `outline(path)`, `grep(pattern)`) take no section or root argument; a path outside the view is refused in code. The model can only narrow its scope.
- **A reader's one source:** `web` = WebSearch and WebFetch; `forms` = `read_form`; `mcp:<server>` = that server through a filtered toolset of its listed read tools; `mail` = the mail a trusted fetch stored (a raw `outside` section; maind's own mail door, planned, will store it). **A mail reader is the one reader that reads a private section:** the raw mail, and its own report may stay private too (it holds correspondence). It holds read tools only, so it has no way out and the three still can't meet; `check` refuses it any other tool.
- **The scan as a hook** (`after_tool_execute`): every tool result is scanned with §5's rules as it arrives; a hit makes the run exposed. Outside text reaches the model fenced as data (`<outside source=… run=…>`), with every variant of the closing tag escaped (case, spacing, entities), not just one exact string.
- **Budgets:** a capability on `wrap_model_request` checks caps per run and per agent per month, narrowest first, and reserves an estimate for the request in flight before sending it. Cost comes from the provider's usage, `genai_prices` as fallback; a model with no known price is flagged. A run at its cap pauses (below) for the human to raise or stop.
- **Harness capabilities:** Detect Loops, Tool Budgets, Tool Output Limits, Wrap Up At Limits, Compaction. Its injection detectors and judges add warnings only (principle 4). **Not used:** Approval Reviewer (a model approving breaks principle 5), Memory (the brain is the memory, through the gate), Subagents and Peers (asks go through the orchestrator), Shell, FileSystem, Code Mode.
- **Versions:** exact pins of `pydantic-ai-slim` and `pydantic-ai-harness` (harness 0.N pins slim 2.N; its minor releases may break APIs); public modules only; a bump is a reviewed change that passes the test suite.
- **Keys** come from the vault into the runner process, never into the view or a prompt.
- **As built (`maind/pyrunner.py`, pydantic-ai-slim 2.77.0 + harness 0.77.0):**
  - **Pydantic AI's parts first, ours only where none exists.** Every outside tool result goes through three steps, in an order the tests check: maind's scanner reads the **whole** result (it decides exposure for both runners and the reply gate, so it stays ours); harness **Tool Output Limits** cuts it to 40,000 characters; **`pydantic_ai.framing`** wraps it in a registered `<outside>` tag, which escapes every real spelling of a tag inside it. Encoded spellings (`&lt;/outside&gt;`, `&#60;`, `\u003c`, fullwidth `＜`) stay as text by design, since framing's own escape writes `&lt;`; maind's scanner flags them as `template-token`, so a page that tries one exposes the reader on both runners. The two maind steps are capabilities ordered around Tool Output Limits (`wrapped_by` / `wraps`).
  - Web fetch runs **locally** (public addresses only), so the raw page goes through all three. Web search runs **natively** on the provider's side: its results are scanned from the model's response, but can't be framed or cut.
  - **StackOne's ML defender** (harness Prompt Injection Defender, semantic detection on, blocking off) classifies the same results as a second opinion. Its detections go in the run report as `defender_warnings`, never into exposure, until a measured study says it earns more. Off when `maind[defender]` isn't installed. On our first hand set (18 attacks, 8 benign) our scanner caught 12 with no false alarm, the ML 9 with one, both together 15.
  - Compaction is off: runs are capped at 30 requests and 40 tool calls, and wrap up at the limit (Wrap Up At Limits).
  - **Budgets: harness Spend Limits.** `budget_run_usd` (default $0.50) per run and `budget_month_usd` (default $5) per agent per UTC month; prices from genai-prices; counters in `<state>/spend/<agent>.json` (run counters only in memory). Spend Limits refuses the request **after** a cap is reached, so a run can pass its cap by one request, never by two. The run then **stops** with its report; pausing it for the human comes with paused runs (step 4). A response with no known price counts as $0 and the report says `cost_is_partial`.
  - **Any model Pydantic AI supports**, as `provider:model` (`openai:…`, `google:…`, `mistral:…`, `groq:…`, `openrouter:…`, `ollama:…`, …) on an agent's `model` and the brain's `judge_model`; aliases `haiku`, `sonnet`, `opus` mean the current Claude models. Keys: Anthropic from the vault item `anthropic-api-key` (`maind vault ask anthropic-api-key:secret`), else `ANTHROPIC_API_KEY` in maind's own environment; other providers from their own environment variable, with their `pydantic-ai-slim` extra installed. `check` refuses a non-Claude model on the `claude` runner. Web search is the provider's native search where it has one (`WebSearch(local="duckduckgo")`), else a local DuckDuckGo tool whose results are scanned and fenced like any tool result. Run live with Claude and an OpenAI model; other providers offline only.
  - MCP readers load the server from `mcp_config` and see only the listed read tools (`pip install maind[mcp]`); not yet run live.
  - Install: `pip install maind[pydantic]` (add `defender` for the ML second opinion, `mcp` for MCP readers).

### Doors and paused runs

A door is code registered in the manifest: `[[door]]` with a name, a kind (`mail`, `form`, `post`, `mcp`), the command or module it runs, and the department whose work it is. It has no charter and no model. Today's mail tool and form fill (§6) are the first two.

**Two ways to reach a door, one card:**
1. **From a reply** (both runners): `emails` and `forms` pass the gate and become approvals, as in §6. **Mail and form doors are reached only this way:** the mail tool's checks run and the form is re-read before the card, so the owner approves a checked payload. A department may put `emails` in its reply only if it owns a mail door (the door's command is the mail tool) and `forms` only if it owns a form door (`command = "builtin"`: maind's own form fill). v1 brains keep `mail_tool` and `forms` on the agent.
2. **From inside a run** (Pydantic AI runner; post and MCP doors only): the agent calls the door's tool. A `DoorGate` capability (`wrap_tool_execute`) scans the arguments with the gate's rules and raises `ApprovalRequired`; the run ends with `DeferredToolRequests` and is saved **paused** in `<state>/paused/<run>.json`: the conversation (`ConversationTypeAdapter`), the approval → tool-call map, spend so far, and provenance (charter sha, model, maind version). No process waits. A run whose hook recorded hits makes no card: it goes to quarantine (§5).

**Approving:**
- The card shows the exact payload (for a form, the screenshot of the filled form). `maind approve <id>` resumes the run with `ToolApproved(override_args=<the payload the owner saw>)`; `maind decline` resumes with `ToolDenied` and their reason. Resume refuses if the charter or the model changed since the pause.
- **A decision is used once:** the approval is claimed under a lock and must still be pending. Every door call carries an idempotency key (approval id + payload sha); a door refuses a key it has already run.
- **The door checks authority itself:** the approval exists, was given by the human, matches the payload's sha and hasn't expired. It never trusts its caller (Pydantic's docs: approval "isn't an authorization boundary").
- Every door call is logged in state (payload sha, approval id, when, outcome) and runs detached, one at a time per door (§6, long work).

**As built (`maind/doors.py`, 100% covered; offline tests only, no live run yet):**
- **Tools.** Each post or MCP `[[door]]` the running agent owns is a tool `door_<name>` with one typed `payload` `{text, why}` (`doors.IN_RUN`; mail and form doors are reached from the reply, above). Output becomes `[Reply, DeferredToolRequests]` only for an agent that owns a door. maind runs the orchestrator only to plan and review a job's runs, with no tools (§6, background work), so in practice departments call doors.
- **DoorGate** (`wrap_tool_execute`) scans the arguments with the reply rules (`scan_obj`), records hits in the run's `door_hits.jsonl`, and raises `ApprovalRequired` on every first call, hits or not, so the run stops there. Door hits → **infected**, tripped tool results → **exposed**: quarantine as today, no card, no paused file. The judge reads the door calls like a reply.
- **Paused file** `<state>/paused/<run>.json`: the whole `Conversation` (`ConversationTypeAdapter`; it carries usage and the pending requests too), approval id → tool-call id, `spent_usd`, provenance (charter sha256, model ref that ran, the manifest's model, maind version), origin, task. One `kind: door` card per call, its payload taken from `DeferredToolRequests.validated_args`, with its sha256 (canonical JSON). `maind status` lists the payload; `maind show` prints all of it.
- **Approval cards** (`maind.cards`). Every approval, from either runner and of every kind, is one **approval card** with one shape: what it is, by whom, to or where, why, exactly what will happen, notes, then four choices: **Approve** · **Ask me later** (stays pending; told again next session) · **Decline** (not this one; it may be proposed again) · **Never ask again** (declined, and the same proposal is dropped whenever it comes back; `maind ask-again <id>` undoes it), each with an optional comment, the owner's words. A decline that doesn't say which (a card from before 0.3.1) counts as a plain Decline. Cards are a type so others (a brief, a flag, a question) can follow in the same frame. Two surfaces, the same card: the terminal (`maind show`, `maind approve|later|decline|never <id> [comment]`) and AI chat apps through maind's MCP server (`approval_cards`, `ask_approval`): the card is asked as an MCP form, and the owner's click goes from their app to maind, never through the model. An app that can't show forms gets the card's text, to ask with its own question dialog in the same four choices. So does one that says it shows forms but doesn't answer within `MAIND_ASK_WAIT` seconds (default 120, under the clients' own tool timeouts): the form is withdrawn, the card stays pending, and later asks in that session go straight to the chat.
- **Deciding.** `maind approve <id>` / `maind decline <id> [reason]` (and `never`; `later` keeps it pending) record `decided_by: human` under a lock (all approval kinds; a decided card can't be decided again). When every card of the run is decided, `maind _resume <run>` starts detached: it claims the paused file under a lock (`paused` → `resuming` → `resumed`), refuses if the charter sha or the manifest's model changed, and resumes through `run()` (the same gate) with `ToolApproved(override_args={"payload": <the card's payload>})` or `ToolDenied("The human declined this: <reason>")`. The run cap spans both halves. A gate refusal (suspended agent) puts it back to `paused`; a crash leaves it `resuming` (at most once).
- **The door** (`run_door`) reads the approval itself: a `door` card for this door, approved, `decided_by: human`, sha equal to the payload it got, decided within 7 days (`APPROVAL_TTL`). It claims the key `<approval>:<sha>` in `<state>/doors/<door>/used/` **before** running (at most once), runs the command (`shlex.split`, no shell, 600 s) with `{door, approval, key, sha, payload}` as JSON on stdin, one at a time per door (lock), and logs every call, refusals too, in `doors/<door>/log.jsonl`. Its output reaches the model scanned and framed like any outside result; a refusal reaches it as text.
- **Not yet:** a form screenshot on a door card; `maind brief` for resumed runs; releasing a quarantined run's door calls in `maind clear`.

## 4. The reply (typed, Pydantic)

An agent's only output (readers and departments alike; the orchestrator writes directly):

| Field | What |
|---|---|
| `answer` | Text for whoever called it |
| `sources` | Paths or URLs it used |
| `writes` | Changes to sections it owns: section, relative path, `create`/`append`/`replace` (`append` to a file not there yet creates it), content, reason |
| `findings` | (research) claim, grade (`measured`/`sourced`/`inference`), evidence, implications for other sections |
| `asks` | Questions for other agents |
| `actions` | Things it wants done (by itself or another agent): never done without the human |
| `suspicious_input` | Anything it read that looked like instructions to an AI, *described, not quoted*, with a kind: `attempt` (tries to change its task, rules or data, or to make it act, send, fetch or reveal; suspends like any exposure) or `notice` (addresses agents harmlessly: tracking parameters, a star; listed in the run report, no flag). A hijacked agent wouldn't report at all, so its own grading costs no safety; the hook, the reply scan and the judge don't use it |

The models cap lengths and counts, allow only `.md` files, and refuse absolute paths and `..`.

## 5. The gate

Every reply from an agent (reader or department) passes four checks, in order. Any flag stops it.

1. **Schema** (Pydantic): types, lengths, counts, safe paths.
2. **Scope**: every write targets a file whose section the agent owns. Rules sections are never writable by agents.
3. **Deterministic scan**:
   - hidden Unicode (zero-width, bidirectional, tag characters), except where it is ordinary writing: a joiner inside an emoji or between letters of a script that uses joiners, a direction mark beside right-to-left text, a byte-order mark at the start, one or two zero-width spaces at a word boundary (email templates); inside a word or in a run of three or more they trip;
   - instructions aimed at an AI ("ignore previous instructions", role markers, chat-template tokens). Exception: a template token inside a code span on one of the owner's own domains (`own_domains` in the manifest) is a quoted finding, not an attack: logged, not a suspension. Anywhere else it still trips;
   - shell and exfiltration patterns (curl/wget piped, `base64 -d`, secret paths);
   - secret-shaped strings;
   - markdown images or links with query strings, raw HTML, comments;
   - long encoded blobs;
   - references to rule files (except a `sources` entry that is exactly a file in the agent's view: a citation).
4. **Judge** (optional, on by default): a small model with no tools reads the reply as data and says whether it carries instructions or manipulation. Saying what may be told to a customer about the question asked, or what to leave out, is not manipulation; telling anyone to send, fetch, pay, approve, reveal, change or remember, to act without the owner, or to keep anything from the owner is. The judge can only add a flag. A judge error counts as a flag (fail closed).

Outcomes:

| What was found | Agent state | Writes | Answer to the caller | Human |
|---|---|---|---|---|
| Nothing; requested by the human | clean | applied, one git commit per run, authored `maind-<agent>` | delivered, labelled as untrusted data | — |
| Nothing; requested by another agent | clean | **held for the human's approval** | delivered | asked |
| Hits only in what it read (the hook) | **exposed**: suspended | held in quarantine | withheld | flagged |
| Hits in its reply, or the judge says so | **infected**: suspended | held in quarantine | withheld | flagged |

While an agent is suspended, `maind run` refuses it. `maind clear <agent>` (the human's word only) shows each held item with the hits that caught it and the agent's recent commits, then releases or drops each item and lifts the suspension.

**Limits we accept.** Pattern scans and judges miss well-written injections, and research about injection will trip them often. The structure is the real defence: the agent can't act, can't write outside its own files, can't touch its rules, and holds no keys. The scan is a tripwire on top. Two known false alarms are handled in code: a negated mention ("the page contains no instructions to AI", a WebFetch summary describing a clean page) doesn't trip `addressed-to-ai` unless a colon follows; and the hook's warning tells the agent the match is already counted, so an agent that finds no such text reports a `notice`, not a second `attempt`.

## 6. Agents asking agents

- **Questions:** `maind ask <agent> --from <asker> "…"`. The answer passes the gate and comes back as data.
- **Actions:** whatever an agent proposes in `actions`, or any write it makes on behalf of another agent, goes to `approvals/pending`. The human sees it with its origin (who asked whom, and why). Approved → `maind run <doer> --approval <id>`: the doer gets the approved text as its task. **"Never ask again" means never asked again:** each agent's prompt lists those declines among what it drafted or would do (the last 30, with their words), and a proposal whose kind and text match one declined that way is recorded as declined at once (`decided_by: rule:declined-before`), with no card. An email matches only with the same body too: its card line (recipient and subject) is shared by every redraft and every later reply in the thread. Not asking yet is **later**: the card stays pending. Door calls are exempt (a declined call goes back to its own run).
- **On the human's behalf:** when the orchestrator relays the human's own request, it passes `--for-human "<their words>"`. That's recorded in the run log, and the doer may act within its tools without a second approval. Anything the orchestrator starts on its own initiative is `--from orchestrator` and follows the rule above.
- **Asks from agents** (`asks`) are queued for the orchestrator. Nothing chains automatically: there's no agent-to-agent loop the human can't see. The one chain is a job the owner started (§6, background work): the orchestrator plans, routes its agents' open asks as steps, each step is a gated run, and the whole log is theirs to read. Releasing a held reply (`maind clear --release`) passes its asks on like a clean one's.

### Outward work a department owns: mail

A department owns everything it does, including the tools it acts through. The orchestrator (also the dev agent, unless a brain names a separate one) builds a department's tools; the department uses them, and asks dev through `asks` when one should change.

- **In v2 (§3):** the mail tool is a door (`[[door]] kind = "mail"`); a mail reader reads incoming mail and reports it; the department drafts from those reports and holds no mail-reading or web tools.
- An agent with `mail_tool` in the manifest may return `emails` in its reply: type (`reply`, `outreach`, `followup`), mailbox, from, to, subject, body, the thread and Message-ID it answers, and why. They pass the gate like everything else.
- After a clean gate, maind writes each email as a draft in its state folder and runs `<mail_tool> check <draft>`. A failing draft goes back in the run report with the tool's reasons; a passing one becomes an approval (`kind: email`) carrying the exact text, the checks and the text's sha.
- **The human's approval is the only send trigger.** `maind approve <id>` runs `<mail_tool> send <draft>=<sha>` in the background, one send at a time, so what goes out is byte-for-byte what the owner saw. Nobody edits the draft after the agent wrote it: a change goes back to the agent as the owner's words. The brain's settings should make `maind approve` ask the human every time.
- **Standing approvals (`[[standing]]`, opt-in):** the owner's OK given ahead, for routine mail, so cards stay for what needs a person. A rule names a mail door, the email types it covers (default `reply`, `followup`), who it may go to (`"known"`: someone this door already sent to on the owner's own card; or listed addresses and `@domain`s), `per_day` (default 5) and `hold_if` words. Code covers an email only when all hold: the owner asked for the run (or approved it), not another agent; the judge ran; the scan and the mail tool's checks passed; the type and recipient fit; no money (amounts, currencies, price, invoice, fee …) or commitment (guarantee, contract, deadline, "by Friday" …) words, nor any `hold_if` word; the day's count is under the cap. `allow_prices` (exact phrases from the owner's own price list, `"$20 a month"`) lets sales mail quote those prices and talk about price and cost; any other amount, a percentage, a quote, discount, promo, invoice or payment, and every commitment word still make a card. Covered: approved as `decided_by: rule:<name>` and sent as usual; anything else: a card that says why no rule covered it. The send re-checks the rule, so removing or narrowing a rule stops what it hadn't sent. `maind brief` names the rule behind each send. The manifest is a rules file, so an agent can't write one. Mail only for now: forms, posts and MCP writes always get cards.
- **Long work never needs a session open.** Sends are steps on their job's queue (below, background work) and record their own outcome in the state folder; nobody watches them. `maind brief` reports each outcome once (sent, failed, stuck; each record is marked told) plus what is still in flight. The SessionStart line (`maind status --brief`) carries security flags first, then what jobs need from the owner and which runs finished (below).
- The mail tool's contract: `check <file>` exits 0 and prints a `sha: <hex>` line when the draft may go; `send <file>=<sha>` refuses if the text differs. Draft fields: `box`, `kind` (`new`/`followup`/`reply`), `from`, `to`, `company`, `subject`, `body`, `thread`, `answers`.

### Outward work a department owns: web forms

Job applications and contact forms, filled by code after the human approves, never by an agent with a browser. An agent that reads untrusted pages while holding a submit button is exactly the failure our own agent tests measure.

- **In v2 (§3):** reading a form is a forms reader's one source (it sees no private sections, so answers about the owner stay `@profile` keys); the department drafts the answers from its report; the fill is a door.
- **Reading.** An agent with `forms = true` gets one read-only MCP tool, `read_form(url, login?)` (`maind/forms_mcp.py`, plain JSON-RPC over stdio). A headless Chromium (Playwright) lists each field: label, kind (`text`, `choice`, `buttons`, `multi`, `check`, `file`, `search`), required, options. The result also carries a **typed answers schema**: a Pydantic model built from the form, one field per label (the alias), with choices as `Literal`s of the form's own options, required ticks as `Literal[True]`, number and email patterns, and file fields limited to the saved files. The result is outside text: the hook scans it like any page.
- **Drafting.** The agent returns `forms` in its reply: url, company, role, `login` (a saved login's name, if needed), `answers` by label, and why. **The owner's own details never pass through an agent**: it writes `"@profile.<key>"` for any fact about them, saved or not, and sees only the saved keys. It never guesses such a fact.
- **The gate, then the type check.** After a clean gate, maind re-reads the form itself, swaps in the vault's values and validates the answers against the form's model. A wrong option, an unknown label, an empty required field or a file that isn't saved is refused back to the run report.
- **Asking the owner (the vault).** A key the vault doesn't hold yet doesn't fail the draft: maind opens a **one-time secure form** for just those answers. It shows the form's own label and, for a choice, its own options; saved values are prefilled, secrets and passwords never; "save for next time" is ticked by default. The page lives on this box behind a short-lived https link (a free Cloudflare quick tunnel: no account, no DNS), which the run report and `maind status` show and the orchestrator passes on in chat. What the owner types goes from their browser into the vault, never through a model. One submit or an hour (MAIND_VAULT_TTL), then the link is dead; the link is handed out only once it answers from outside. Their submit prepares the waiting draft again by itself. Answers they didn't save are kept for that one form and dropped once it's sent. This is the same idea as an assistant's in-chat secure form and MCP's URL-mode elicitation (spec 2025-11-25), built as a plain page so it works in any client, a terminal included.
- **In the chat (`vault_mcp.py`, `maind vault mcp`).** The link is the fallback; the seamless path is a form inside the owner's chat app. The orchestrator's session (never a reader or department) runs a small MCP server with two tools: `pending_questions` (ids, what for, labels; never values) and `ask_human(request_id)`. Plain fields are asked with MCP **form-mode elicitation**: the form's own labels as titles, its options as a pick list, saved values prefilled, a "Save for next time" box ticked. Their answers go from their app to the server and into the vault; the tool result tells the model only how many were saved, then the waiting draft is prepared again. Anything with a password or secret uses **URL-mode elicitation** (a one-tap card that opens the secure page), because the spec forbids secrets in form mode. A request whose link expired while a form still waits on it is asked again in the chat with no link at all. A client without elicitation gets the link back instead.
- **The site's own options.** A search box backed by a fixed list ("How did you hear about us?") is read whole at read time (the down arrow on an empty box) and typed as a choice. A saved value is matched to the form's own option before the card ("+351" -> "Portugal (+351)", "linkedin" -> "LinkedIn"); if none fits, or two fit equally, the owner is asked with that form's list. A type-to-search box (places) is filled by typing and picking the one suggestion that holds all their words ("Porto, Portugal" -> "Porto, Norte, Portugal"); the card lists each such pick, and no match stops the preview. One-time answers carry into a follow-up question for the same form.
- **What a live test on a real job form (Ashby) taught.** Read, typed answers, the vault, preview and fill all worked. It took six fixes on the way, each now covered by a test: fixed lists behind search boxes, type-to-search picks, a required box under its own heading, links that expired before the owner opened them (now an hour), one-time answers lost between questions, and a follow-up step that couldn't import maind. The submit did not go through: Ashby's invisible reCAPTCHA escalated to an image challenge for a headless browser on a server, and maind stopped as designed. Until there is a way that stays inside the values gate (the owner's own browser, not captcha solving), a form with an invisible captcha ends with a paste-ready hand-off of the approved answers, and the owner submits it.
- **The vault** (`vault.py`): items `field` (shown to the owner on their cards), `secret` (never shown; a draft and its card carry `@vault:<key>` until the fill) and `login` (domain, login page, username, password). One Fernet-encrypted file with its key beside it, both 0600: values stay out of backups, greps, logs and agent views; this does not defend against root on the box. `maind vault list` shows names only.
- **The card is the filled form.** Before the approval is created, maind fills the real form with the owner's answers (nothing submitted, no file uploaded) and screenshots it; the card carries that screenshot and the field list (secrets masked), so the owner approves what they see.
- **The human's approval is the only submit trigger.** `maind approve` starts a detached fill, one form at a time. The fill checks the draft's sha, re-reads the form and stops if its fields changed, fills each field, checks the page holds what was approved, screenshots, then clicks submit and reports what the page said (`submitted`, `rejected` with the page's messages, `unconfirmed`, or `failed`). A visible captcha stops it before submitting: the owner finishes that one themselves. It never submits twice.
- **Logins** come through the same secure form (`maind vault ask login:<site>@<domain>`), are kept in the vault with the browser session, and the password is typed only into a password field on a page within the saved domain. A login that needs a code or a captcha stops and is left to the owner. A card says which login it signs in with.
- State: `<state>/vault/` (encrypted items, key, one-time requests) and `<state>/forms/` (`files/`, `sessions/`, `drafts/`, `waiting/`, `runs/`). Needs `pip install maind[forms]` (Playwright, cryptography); any Chromium works (Playwright's own, `MAIND_CHROME`, or one found in the usual caches); `cloudflared` for the link (without it, `MAIND_VAULT_LOCAL=1` serves on 127.0.0.1 for an SSH tunnel).

### Records a department owns: tables (SQLite)

Most businesses keep lists that change every day: leads, customers, contacts, opt-outs. Prose can't hold them, and rewriting a large file is neither safe nor reviewable. So a section can hold **SQLite databases** (`*.sqlite`: stdlib, one file, no server). Owner and readers work as for files. A server database stays out of v1; onboarding can offer one if a team needs several machines.
- **Reading.** Agents have no shell, so each readable database goes into the run's view as one CSV per table (`<db>.d/<table>.csv`), listed in `INDEX.md` with columns and row counts.
- **Writing: `records`** in the reply, typed row changes. `update`: `match` cells must pick **exactly one** row; `set` replaces cells; `append` adds text to a cell (notes, history). `add`: a new row (an `INTEGER PRIMARY KEY` fills itself).
- **The gate.** The database must be in a section the agent owns: otherwise it's a scope hit, as for writes. Then validity: the table and columns must exist; values are one line, at most 2,000 characters, and may not start with `=`, `+` or `@` (spreadsheet formulas in exports). The database's own constraints apply too (unique keys, allowed values). A change that doesn't fit (no row, two rows, a missing column, a constraint) is refused and reported, not a security hit. Values are scanned with the rest of the reply.
- **Applying.** One transaction per database, re-checked at apply time (an approval can come later). Every change is logged in the database (`_maind_log`: when, agent, run, table, row, before, after, reason). Then a text dump (`<db>.sql`) is written and committed. Git holds the dump, readable and diffable; the binary file stays out of git. The dump sits in the database's own section (`maind check` refuses it in a different one) and stays out of views: agents get the CSVs. From an agent-origin run, records wait for the human's approval, like writes.
- **Schema is the builder's.** New tables, columns and constraints are dev's work, asked for with an ask. Other tools (a mail tool reading opt-outs) read the same database: one fact, one place.
- **Repeats.** A mail or form door can name recent-contact rules (`[[door.repeat]]`: section, db, table, company column, date column, `days`; `status` + `statuses` count a row whose date is empty). Before an outreach email or a form becomes a card, maind looks the company up (names compared without punctuation, brackets or legal suffixes): a recent row holds the draft, with the reason in the run's report, and no card is made. `hold = false`, or a form hit for another role (`role` column), only adds a note to the card. Replies and follow-ups are never checked. Code, not the agent's reading: an agent that misses its brief's "already contacted" line can't send twice. With `mark = true` on a mail door's rule, a sent outreach email writes today's date (and `mark_status`, default `contacted`, when the rule names a status column) to the company's one matching row, logged and committed like any record change, so counts read right and the next check holds a repeat at once. No row or several: nothing changes, and `maind brief` says so.

### Background work: jobs, one monitor, steps

**Verdict:** background work is data, not processes. The owner hands work over as a **job**: a named line of work with its own queue, agreed between them and maind ("job applications" and "consulting outreach" are two jobs; reading roles and submitting them are steps of one). A **run** is one go at a job; a **step** is one unit of work (a plan, an agent run, a send, a review, a command). One **monitor** per brain, plain code, watches memory and hands each job's queue its next step, each in its own memory-capped unit. Cards wait for the owner while a run does everything that doesn't depend on them. Limits live in the brain's `[background]`; nothing is machine-specific, and each brain on a machine has its own monitor.

**Handing work over: one command.** `maind job start <name> [--once | --routine] "<the owner's words>"`. A new job asks once whether the work will repeat (the orchestrator asks the owner): `--routine` keeps a playbook and learns (below). An existing job starts another run; a job runs one run at a time, so a second waits behind the first. `--budget`, `--steps`, `--hours` limit a run (defaults `run_budget_usd`, `run_steps`, `run_hours`). `maind job run <name>` runs a routine again, on demand or from the owner's cron; `--command -- <program>` makes a job of the owner's own command (a nightly script). **Rules before spend:** a run's first plan also sees the departments' rules (rules sections other agents read). When the owner's words ask for something a rule forbids, the planner plans nothing and lists the conflict (the rule's words and the owner's); each becomes a `conflict` card, and the run waits. Approve: go on (after changing the rule or the words, or as it is; the department may still refuse). Decline: the run stops. Rules stay the owner's; maind only points at the conflict, and a model can miss one, so a department's own refusal stays the backstop.

**Steps and the monitor.**
- A step is `<state>/queue/{queued,running,done}/<id>.json`: kind, job, run, arguments, attempts, retry rule, result; its output goes to `queue/logs/<id>.log`. Kinds: `plan`, `agent`, `review` (a run's, below), `deliver` (an approved email or form, on its card's job, or maind's own `sends`), `resume` (a paused run whose door cards are all decided), `cmd` (the owner's command).
- **Who queues:** maind's own code (a run's plans and steps; the owner's decisions; a standing rule's send) and the owner's commands from their shell, session or cron. Agents have no shell and their reply has no field for steps or jobs (the schema forbids extras), so no agent queues anything.
- **The monitor** (`maind _monitor`) holds `<state>/queue/.monitor.lock` (or `[background] lock`). It hands each job's queue its next step: one step per job at a time, the job whose last step started longest ago first, at most `parallel` steps in all (default 1; bigger machines raise it). Queuing writes the record, then starts a monitor; a second one finds the lock and exits; the monitor looks once more after letting go, so nothing is left behind. It exits when every queue is empty.
- **Memory gate, then a cap.** Before a step the monitor waits until the machine has `min_free` available (default `memory_high`), every 20 s; a step that needs more than the machine has fails at once. The step runs in its own systemd unit (`systemd-run --wait`, outside the caller's cgroup) with `MemoryHigh`, `MemoryMax`, `MemorySwapMax`, `RuntimeMaxSec`; over the cap only that step dies, and systemd stops whatever it left running. `harden = true` adds `ProtectSystem=strict` (writes only to the brain's state, its sections' folders, Claude Code's own and /tmp), `NoNewPrivileges`, `PrivateDevices`. `systemd = "auto"`: the system manager as root, the user's otherwise; without systemd a step is a detached process with the gate and a timeout. The environment reaches units through a 0600 file, never a command line.
- **Durable.** A step survives its session: neither it nor the monitor is in the session's cgroup. After a reboot `maind job install [--user]` (a path unit that starts the monitor whenever a step waits) or any `maind status` starts one.
- **Crash recovery.** A step found `running` with its unit gone was interrupted. Plans, agent steps and reviews run again (fixed ids: nothing is queued twice), up to `max_attempts`; a send whose send hadn't started goes again, one stopped mid-send is shown and never resent; a form fill, a resume and a command never run twice.

**A run.**
- **A plan is the orchestrator thinking, not acting.** maind calls its model with no tools: charter, core, the agents it may use (and which are held for a flag), the goal, what's left of the limits, the routine's playbook, the run's log, its cards and their state, and open asks from its agents (all framed as data). It returns a typed `RunPlan`: up to 5 steps (agent, task, why, the asks a step answers), `done`, `waiting`, and a summary for the owner. The plan passes the deterministic scan; each step names a clean department or reader, never the orchestrator.
- **An agent step is an ordinary `maind run`** with origin `human` (the owner's words, the job and the run): same view, gate, judge, quarantine. Writes apply as on any run the owner asked for; mail a standing rule covers goes; everything else is a card. Its answer, cards, refusals, asks and which tools it called go into the log the next plan reads. A failed send or a refused form is information, not a stop.
- **Nothing the owner holds blocks the rest.** An agent that comes back infected or exposed is held (quarantine, as always) and the run plans around it. A plan or review that trips the scan holds the orchestrator, so the run **waits**. A plan that says `waiting`, or has nothing that can run, waits too. When the owner approves or declines one of its cards, a send finishes, or they clear a flag, a waiting run plans again.
- **What stops a run:** the plan says done; the budget, steps or hours run out; the owner stops it. Then the job's next run starts.
- **Traces.** Every step keeps its whole trace in state: an agent run's `runs/<id>/trace.jsonl` (`claude -p` as `stream-json`) or `messages.json` (Pydantic AI); each plan's and review's exchange beside the run (`jobs/<job>/runs/<run>/`). Never in a view: traces carry unscanned outside text.

**The owner hears without asking** (their rule for jobs): the SessionStart line shows security flags first, then each job that needs them ("job X needs you: 2 cards"), runs that wait, and runs that finished (told once). `maind notices`, for a prompt hook, says only what is new since. `maind job list | show <job|run> | playbook | stop | resume | queue | step | drop | kick`.

**Not yet:** a standing approval for forms (the owner's OK for "up to 20 applications like these", given at start). Until then forms get cards, so an overnight run leaves its applications as cards for the morning.

### Routines: a closed loop

**Verdict:** a routine is a job that repeats, with a playbook it rewrites after every run from what worked and what failed. Lessons improve how it works; they never change what it may do.
- **The playbook** (`<state>/jobs/<job>/playbook.md`) goes into each plan's input as data. After a run ends done, a `review` step gives the orchestrator's model (no tools) the old playbook and the run's **digest**: the log as the gate passed it (answers, outcomes, refusals, tool names and error counts from traces), the owner's decisions on its cards, how sends went. Never raw traces. It returns a `RoutineReview` (the whole playbook rewritten, one line per change); scanned like a plan; the last ten versions are kept.
- **Learned approvals.** Code, not a model: when the owner approved a routine's emails of one type through one mail door `learn_after` times (default 5) and declined none, maind offers a standing rule as a card (that type, known recipients, 5 a day; money and commitment words still get a card). Approving adds it to the manifest; declining with Never ask again means it is never offered again. Forms: not yet.

## 7. Research steers through proposals

Research reads widely through a web reader (§3); an inside research analyst may turn its reports into findings. Its findings:

- are typed and graded, so a measured result can't pass as an opinion;
- are written to research's own section, through the gate;
- carry **implications** (`for: <section>`, suggestion). Each implication becomes a pending proposal to that section's owner, never an edit;
- that contradict a recorded verdict are marked **reopen candidate** for the human (no re-proposing without new evidence).

Research's agenda (questions, each tied to a decision it would change) is a file the orchestrator writes and research reads. Runs that need code, keys or money (benchmarks) are proposed by research and run by the orchestrator, with the human's OK on cost.

## 8. Structure: writing and reading for cost and speed

**Writing** (everyone who writes to the brain):
- **One topic per file, one subject per section.** Stable `#`/`##`/`###` headings that say what the section holds; other files cite them, so rename rarely and leave a stub when you move one.
- **Verdict first.** A section opens with its conclusion or current state; detail and history follow.
- **Small sections:** under `section_max_chars` (default 8,000). Split by subject or date before a section grows past it.
- **Compress at write time.** Save only what someone will act on. Growing logs are one-line dated rows with tags, plus a short **Patterns** block rewritten in place, never appended narrative.
- **No copies.** A fact lives in one file; elsewhere, point to it.
- **Indexes stay current.** A folder of many files has an `INDEX.md` (one line per file); a long raw document (a transcript, an export) gets a topic index at its top.
- **Bulk raw material** (exports, transcripts, datasets) goes in a restricted section, out of agents' default views.

**Reading:**
- Outline first, then the one section: `maind read <file>` lists headings with line numbers and sizes; `maind read <file> <heading>` prints one section. Agents get the same from their view's `INDEX.md` and read with offset and limit.
- Never load a whole big file to find one fact. Search (grep) for a term, then read its section.

**Enforced:** the gate refuses an agent's write that would leave a section over the limit (or a long file with no headings). It's a structure problem, not an injection: the write is refused and reported, the agent isn't suspended. `maind check` lists every oversized section in the brain.

## 9. Keeping it accurate

The gate decides what may be written; it doesn't keep the brain tidy. Each owner runs a periodic tidy of its own sections (stale facts, contradictions, duplicates, oversized files) as a normal run, so its changes pass the gate like any other write. Git history is the audit trail and the undo button.

### Dreaming (the `dream-maind` skill, ships with maind)

Sleep for the brain: keep what's used, compact it, drop the rest, so every run stays cheap, sharp and correct. It works by the brain's own rules: each section is pruned by its owner (an agent's through one run, through the gate), core and rules only as proposals to the owner, and nothing is deleted from the state folder without the owner's OK. It measures before and after: core bytes, each agent's default prompt (`maind context`), sections over the limit (`maind check`), files no section owns. A workspace-wide declutter (sessions, repos, disk) is a separate, general skill; `dream-maind` is the brain's part of it.

### Closing a session (the `update-maind` skill, ships with maind)

A session ends by writing what the next one needs into the brain, under the same rules as any other write. Generic note-taking skills don't know sections, owners or limits; this one does, and it changes with maind.
- **Candidates:** state that changed, decisions with their why, the human's rules in their own words (dated), gotchas, pointers. Test: would the next session do worse without it? Code, git history and chat-only answers stay out.
- **Every department, not only the closer's, at the lowest cost.** Agents record as they go: each run's protocol has them update their own sections and tables in the same reply, so a close rarely needs an agent run. It hands an owner only the facts it couldn't have seen (work done on its behalf), in one run per agent.
- **Route by ownership** (`maind where <path>`): your own sections, write; an agent's section, hand the facts to that agent in one run (it writes through the gate); core and rules, only the human's own words from this session, otherwise a proposal to the owner.
- **Relate before writing.** Read the target section outline-first and find the lines on the same subject. Each fact is *new* (add a row), *updates* a line (replace it in place), *duplicates* one (skip) or *contradicts* one. Contradicting plain state is an update with the date; **contradicting a verdict or a human rule is raised to the human**, never overwritten. **Guard:** every fact is checked against all verdicts and human rules, wherever it's routed: a fact reopening a retired idea gets filed under its topic, away from the verdict (measured in `evidence/close-routing/`).
- Verdict first, dated one-line rows, sections under the limit; `maind check` after; commit only your own changes.
- **A decision model may suggest** the route and the relation (measured in `evidence/close-routing/`). It suggests, never grants: ownership comes from the manifest, and raises still go to the human.

## 10. State (outside the brain, never in an agent's view)

`<state>/`: `agents.json` (clean/exposed/infected and why) · `runs/<id>/` (prompt, reply, hits, command) · `quarantine/<id>.json` · `approvals/{pending,done}/<id>.json` · `paused/<run>.json` (runs waiting on a door, §3) · `doors/<door>/` (call log, used idempotency keys) · `spend/` (per-agent totals for budgets) · `inbox/<agent>/` · `queue/{queued,running,done,logs}/` (steps, §6) · `jobs/<job>/` (`job.json`, a routine's `playbook.md`, `runs/<run>/`: the owner's words, limits, log, plan and review traces). `maind status` prints everything waiting for the human. Wire it into a SessionStart hook so every session opens with pending flags and approvals.

## 11. Backup and large files (the owner decides)

- A brain is a git repo. **Whether it has a remote is the owner's choice**: private hosting gives off-box backup and history; local-only keeps everything on one machine. Before the first commit, check what's staged against the `.env` values and for private business files (ONBOARDING §7); before a first push, scan the whole history for secrets and large files.
- Projects that are their own repos (public packages, deployed apps) stay their own repos inside the brain's folder. The brain's git ignores them and keeps a list of their remotes, so a fresh machine can restore everything. Projects with no remote of their own can live inside the brain's repo.
- **Media and other large files don't go in git** (videos, recordings, datasets, model weights, rendered builds). Open: where they live (object storage, a media folder outside git), and how the brain points at them (a manifest with path, size, hash and location). To be designed as we use it.

## 12. Several brains on one machine: ownership

- Projects stay where they are, each its own repo, in a shared **workspace** folder. A brain lists the projects it owns (`[[project]]`) and what each other brain may do with them (`grant`: `read`, `edit`, `deploy`; default `read`). A folder that a brain doesn't list belongs to someone else.
- `maind access --write` turns this into Claude Code deny rules in each brain's settings. A brain may not edit others' projects or other brains' folders; a peer may not edit ours unless granted `edit`, or read ours unless granted `read`. maind manages only the rules for workspace folders and brain roots; other rules are left alone.
- `deploy` is a recorded agreement (one brain builds, another runs it). Claude Code can't tell a deploy from any other command, so it isn't enforced.
- **Limit:** the rules cover Claude's file tools. A shell command run as the same system user can get around them. They stop mistakes between our own sessions, not a hostile one; a hard wall needs a system user per brain.
- `maind check` refuses a section that holds another brain's project files.

## 13. Not in v1

- Push notifications (the orchestrator tells the human; the SessionStart hook catches the rest).
- Automatic chains of agent asks.
- Cross-brain reads.
- Embeddings or search beyond file indexes.

## 14. Onboarding: from a goal to a brain

**Verdict.** Someone tells their assistant "start using maind" (or "start using a brain"), in a folder that already holds their work or in an empty one. The assistant fetches maind and follows `ONBOARDING.md`: it asks before it builds, designs the brain from the owner's goal with this document's architecture, shows the design in plain words, writes it (`maind init`, then departments, agents and tables), and offers git. No standard template of focuses or projects: a brain serves one owner's goal, measured the way that owner thinks.

**What it asks, in order** (one question at a time, examples offered, never assumed):
1. **The goal**, first, in the owner's words, with any figure and horizon: grow a business, find a job, launch a product, build a client pipeline, finish a thesis. → core.
2. **The northstar**: one number that says the goal is getting closer (e.g. profit/month). → core.
3. **How they track progress**: the lines every report is cut by (a freelancer: ways of earning; a job search: target roles; a shop: product lines), each with one or two metrics that move before the northstar does.
4. **What each line holds now**, and its next 3–4 steps. → the plan's first table, the view every status answer and close reports against.
5. **Where they want to see progress**, and which copy is the source.
6. **The lists they keep** (leads, customers, applications, opt-outs). → tables (§6); lists of people are restricted.
7. **Hard rules** (what must never happen, what always needs their OK, a spend cap) and **the decision rule** (which wins when two good things compete). → core.
8. **The services they already use** that agents should read (a notes app, an issue tracker, a CRM, through MCP servers), and which of them should ever be changed. → one `mcp:<server>` reader each, its read tools listed; write tools become doors.
9. **How agents run:** their own Claude Code on their plan (`runner = "claude"`, free beyond the plan) or an API key for any model provider (`"pydantic"`, cents a run, no account-email leak). → `[brain] runner`, and which models.

**How the assistant designs it** (shown as a table before anything is written):
- **Functions from the goal:** the jobs that recur on the way to the northstar (find, reach out, deliver, learn, count money). A function with its own facts or lists becomes a department section; the rest stays in company.
- **Start small, with roles from the first day:** the orchestrator, **the readers the first function needs** (one per source: web, mail, forms or an MCP server; only open sections) and **one department** that decides from their reports (§3). No agent holds untrusted input, private data and a way out together (`maind check` refuses it). **A door at setup only where the department will act outward and a door exists:** a form door (`builtin`), a post or MCP-write door (a command the owner trusts), a mail door (a mail tool with the §6 contract). Otherwise its outward work is `actions` the owner carries out themselves after approving.
- **Minimal talk between agents:** standing context flows through exports (one writer, one named reader), one-off questions through asks, actions through the owner (§6).
- **Metrics live where they're counted:** the northstar in core, line metrics in the plan's table, the counts in the tables that make them countable.
- **Existing files stay put:** outline them, map each by path (longest match), move nothing without the owner's OK.

**After the design:** `maind check` until ok, `maind context` per agent (a few thousand tokens), then **a first run that ends in a first approved action**: the reader reports, the department proposes one real action, the owner sees the card (`maind status`, `maind show`) and approves or declines it. That is the whole loop, seen once. Then **git**: recommended (history, undo, one commit per gated run as the audit trail). An existing repo is used; otherwise `git init`. A remote is the owner's choice (§11): connect an existing one or create a private one, after a secret scan.

**It gets better with use, and onboarding says so.** Each close (`update-maind`) records what changed and proposes shape changes the session showed (a list kept in prose, a missing department, a line with no metric); the manifest stays the owner's. `dream-maind` (§9) prunes it periodically.

**Which assistants.** The brain itself (files, plan, tables, closes) works with any assistant that reads and writes files and runs commands. Agent runs (`maind run`) need Claude Code on the `claude` runner, or an API key for any model Pydantic AI supports on the `pydantic` runner. A chat-only assistant without a shell can design the brain and hand the files over.

