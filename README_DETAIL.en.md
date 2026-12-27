# Locohane-Agent detailed documentation (a local AI agent platform / compliant with the SKILL.md standard)

> For an overview, quick setup steps and basic usage, see [README.en.md](README.en.md).
> This document collects the details of the design, directory layout, settings and operation, for administrators and developers.
> This is the English translation of [README_DETAIL.md](README_DETAIL.md). The Japanese version is authoritative; if they differ, follow the Japanese version.

An AI agent platform that works completely offline. Skill definitions comply with the
**Agent Skills standard (SKILL.md format)** published by Anthropic.
Specification: <https://agentskills.io/specification>

The design policy is "thin and transparent". No clever mechanisms (dynamic imports, hot reloading, metaclasses) are used.
It scans and reads `skills/` at startup, and that is all. The top priority is that the paths and timing of saving and deleting files
can be followed clearly from the code.

![Locohane](public/settings/icon.png)

Origin of the name: **Lo**cal (the local environment) + 小羽 (**cohane**, a Japanese name meaning "small feather")

## Purpose of this project

This project aims to be self-hosted and server-driven so that several users in a workplace or group can use it at the same time,
and to let the agent carry out tasks stably not with a high-performance large-parameter model but even with low-parameter models.

The intended use is specialized work where mistakes are not allowed, such as design work. So reproducibility of results
(small variance) is prioritized over performance gains. For growing skills and prompts too, the "self-evolving" approach,
where the agent automatically rewrites its own skills, is not adopted. With the same idea as repeating the same process dozens to a hundred times
to confirm stability when ramping up mass production in manufacturing, every change is followed by running the same evaluation repeatedly
with the real local LLM (**skill stabilization tryout**), and it is adopted only after confirming that every run passes
(see "Automatic tuning loop for prompt assets (evals/)"). What the agent itself does is limited to
recording in persistent memory (issues and countermeasures) and creating draft skills that only their creator can use;
whether to reflect them in the official procedures is decided through external evaluation and the approval of skill developers
(see "Draft skills (per user) and promotion").

- **Path memory** (`src/path_memory.py`, the
  Tool Usage Guidelines of `system_prompt.md`): automatically attaches short reference numbers `@N`
  to the results of `Glob`/`Grep`/`Read`, preventing the LLM from repeatedly failing by rebuilding long absolute paths itself.
  A folder's `@N` followed by a child path, such as `@N/photo_01.png` (`\` also works as the separator), resolves to that path inside the folder
  (appending a child path to a file's `@N` is an error).
- **Loop detection, guards and retries** (`[thinking_loop_guard]` in `config.ini`,
  `ChatLlamaCpp` in `src/llm/chat_model.py`, `ThinkingLoopDetected` in
  `src/llm/loop_guard.py`): detects that a response has fallen into a repetition loop,
  injects a nudge message and retries automatically. So that it does not freeze even beyond the limit,
  `app.py` shows a cutoff message and ends.
- **Extended glob** (`Glob` in `src/tools/glob_tool.py`, common logic in
  `src/tools/_file_tools_common.py`):
  in addition to the normal glob results, returns the number of matches, a directory list and path memory references,
  making it easier for the LLM to correct its search scope by itself.
- **The read-only permission boundary and forced delegation to the explore sub-agent** (`_SUBAGENT_TOOLS` in
  `src/tools/registry.py`, `agents/explore.md`, Task Delegation in
  `system_prompt.md`): carves exploration out to a read-only sub-agent,
  spreading the token usage per request and stabilizing it. In addition,
  `[main_agent_tool_guard]` in `config.ini` restricts with a whitelist the main agent's own direct calls to
  heavy tools and skill scripts with large token consumption, such as `Read`/`Grep`/`analyze_image`,
  effectively forcing delegation.
- **Designing an upper limit on the main agent's token usage** (`agents/worker.md`,
  `src/main_token_guard.py`, `src/context_compaction.py`, `[graph] token_guard_*` in
  `config.ini`): the main agent is the control tower, and if it becomes unstable
  the whole task breaks down, so "keeping the number of tokens per request at about 128,000 or fewer"
  is a design principle (originally the guideline was under 64,000, but as the countermeasures below improved,
  up to 128,000 became stable). In processing many files, having sub-agents return their read results
  to the main agent in full makes the token count grow monotonically until it stops without responding
  (measured: in processing 297 images, tokens per request grew from 24,833 to 128,000,
  reaching the context limit of the time and stopping. The guideline of 128,000 is not the stopping point of that case
  but was chosen as the range that the current setup (`--ctx-size 256000`) can handle stably. `[graph] token_guard_soft_threshold`
  is not the guideline but a safety device for when it keeps growing beyond that, set to the context length minus a margin).
  As a countermeasure, there is the writable sub-agent `worker`, which completes everything from reading to writing internally
  and returns only the number processed and failures to the main agent. Since that countermeasure assumes `worker`
  ends normally, `write_scratch_note` exists as insurance for when it is cut off midway by the token limit:
  the sub-agent appends what it found to a scratch file at each milestone of its investigation,
  so even when cut off, the delegator can decide how to continue just by being handed the file path.
  In addition, summarizing the history by `context_compaction` and automatic generation of handoff prompts by `main_token_guard`
  reinforce it in multiple layers.
- **A design that gives no bash/npm-equivalent tools** (the `run_script` family of tools in `src/tools/`,
  `create_plan`/`approve_plan`, `_GUARD_BLOCKED_CMDS`): letting low-parameter models
  run arbitrary commands carries a high risk of runaways and mistakes, so no tools equivalent to a general shell,
  bash or npm are exposed at all. Command execution is limited to `run_script` (whitelist method), predefined
  under skills, and all write tools are blocked until the plan is approved through `create_plan` -> `approve_plan`
  (approval is automatic by default; `[plan] auto_approve = false` makes the user approve manually. Either way, nothing can be
  written while the plan is not approved).
  Even `execute_python_code`, which can run arbitrary code, has guards that block starting
  git/npm/pip and writing outside the project, preventing the minimum of destructive operations.
- **The "ops JSON DSL" design of document generation skills** (`scripts/_*.py` of `skills/pptx-create`
  and `skills/docx-create`): applies the "no bash/npm-equivalent tools" design above consistently
  to generating pptx/docx. Instead of having the LLM write raw `python-pptx`/
  `python-docx` code, it is confined to a finite set of `op`s (`set_range`/
  `add_chart`/`format_table`, etc.) and a JSON schema, narrowing it down to operations that work reliably without syntax errors
  or file corruption even with low-parameter models (Anthropic's official `skills/pptx`, `skills/xlsx`, etc. take the opposite approach,
  relying on Claude's own prior knowledge to write raw `python-pptx`/`openpyxl` code directly, and their SKILL.md is a diff document
  that adds only the "pitfalls" rather than the library API itself).
  xlsx is the exception to this design: `skills/excel-edit` lets the LLM write raw openpyxl code directly
  (the same content becomes a smaller payload than a list of one op per cell; the helper module `xlkit`
  takes care of the consistent look and the checks on save).
  For visual consistency, `pptx-create`/`excel-edit`/`docx-create`/`pdf-tools`
  share the same 8-color themes (`charcoal`/`navy`, etc., based on the Design
  Ideas of Anthropic's official pptx skill). Only `pdf-tools` (`create_pdf.py`) is an exception,
  having the LLM write semantic HTML directly (converted to `reportlab` Flowables by an in-house parser, no JS execution) —
  unlike the XML-based formats of xlsx/pptx/docx, HTML does not fatally break the file
  even if it is somewhat malformed, so expressiveness can be secured safely within this principle.
- **Running multiple instances with the settings dashboard** (the `admin/` package,
  `admin.bat`): a separate admin tool that supports "several users in a workplace or group can use it at the same time"
  on the settings side too. Besides changing `config.ini`, `public/settings/` and
  sign-in users from a browser UI without a text editor, it can
  **start, stop and restart Locohane as several instances at the same time**
  (e.g. adding a second instance that runs with another model and other endpoints).
  Each instance is completely separated in its data such as conversation history, persistent memory and uploads,
  its settings override diff (`instances/<name>/config_overrides.json`) and its sign-in users,
  and data corruption from multiple launches is prevented by an exclusive lock (`src/instance_lock.py`).
  For details, see "Settings dashboard (admin tool)".

---

## Architecture

```
                 ┌──────────────────────────────────────────────┐
   Browser ────▶ │  app.py (chat screen)                        │
                 │   - receives user input with @cl.on_message  │
                 │   - streams tokens with astream_events       │
                 │   - visualizes tool calls with cl.Step       │
                 │   - approve_plan: automatic by default; asks │
                 │     with cl.AskActionMessage if set to manual│
                 └───────────────┬──────────────────────────────┘
                                 │ runs
                 ┌───────────────▼──────────────────────────────┐
                 │  src/graph.py  ReAct loop (2 implementations) │
                 │                                               │
                 │  handwritten: START→[agent]⇄[tools]→END       │
                 │    (handwritten StateGraph, wired by hand)    │
                 │  prebuilt   : delegates to create_react_agent │
                 │    (chosen with config.ini [graph] implementation)│
                 └───┬───────────────────────────┬──────────────┘
                     │ model calls               │ tool execution
       ┌─────────────▼───────────┐   ┌───────────▼──────────────────────┐
       │ ChatOpenAI              │   │ src/tools/ (42 tools)               │
       │  → llama-server /v1     │   │  read_skill / read_skill_file /    │
       │  (OpenAI-compatible)    │   │  run_script / execute_python_code /│
       └─────────────────────────┘   │  get_tool_source / check_work_dir_status /│
                                      │  Read / Glob / Grep / json_query / │
                                      │  search_path_memory / analyze_image /│
                                      │  dispatch_agent / create_plan /    │
                                      │  approve_plan / update_task_progress/│
                                      │  get_plan_status / lock_plan_mode /│
                                      │  AskUserQuestion / ask_user_choice /│
                                      │  provide_download /                │
                                      │  create_memory / update_memory /   │
                                      │  delete_memory / read_memory /     │
                                      │  search_memory / list_memories /   │
                                      │  list_document_collections /       │
                                      │  search_documents /                │
                                      │  search_document_paths / help      │
                                      │  (file ops on skills/ are limited  │
                                      │   to it; Read/Glob/Grep take any   │
                                      │   absolute path)                   │
                                      └───────┬───────────────┬──────────┘
                                              │ scan/read/run │ read/write
    startup ┌─────────────────────────────┐  │   ┌────────────▼───────────┐
   Discovery │ src/skills.py                │◀─┘   │ src/memory.py           │
   (stage 1) │  scans skills/ and injects   │      │  saves 4 kinds under    │
             │  name+description into the   │      │  data/memory/:          │
             │  system prompt               │      │  User/Feedback/Project/ │
             └─────────────────────────────┘      │  Reference; inserts the │
                                                    │  MEMORY.md index into  │
   conversation state                               │  {{memory}}            │
           ┌──────────────────────────────┐      └────────────────────────┘
           │ AsyncSqliteSaver              │   ┌────────────────────┐
           │  → data/checkpoints.sqlite   │   │ skills/            │
           └──────────────────────────────┘   │  <name>/SKILL.md   │
                                                │  <name>/scripts/   │
                                                │  <name>/references/│
                                                │  <name>/assets/    │
                                                └────────────────────┘
```

Only `dispatch_agent` is a special tool that runs an independent ReAct loop inside `src/subagent.py`;
its internal tool calls (`read_skill`/`read_skill_file`/`run_script`/`execute_python_code`, etc.,
limited to the tools that the kind chosen with `agent_type` has) do not appear in the parent's conversation history or graph trace
(an intentional design to save context). Kind definitions are loaded at startup by scanning `agents/*.md` (frontmatter with
`name`/`description`/`tools`/`model`, equivalent to Claude Code's `.claude/agents/*.md`).

In `model` (optional), write the `model` name of an endpoint in `[llm].sub_url`. When given, sub-agents of that kind choose an endpoint
according to `sub_routing_strategy`, with only the endpoints in `sub_url` whose `model` matches (case-insensitive) as candidates
(even when `sub_url` is not set and the main endpoints are inherited, if the inherited endpoint is not the specified model, an endpoint of the specified model is chosen).
`model: inherit` (from Claude Code's definition files) and an empty string are treated as not specified.
If no endpoint matches (or all are outside their `start`/`end` time ranges), `[llm].sub_default_model` below is used, and if that cannot be used either, the specification is ignored and the normal routing rules apply.
It can also be specified per delegation with the `model` argument of `dispatch_agent`/`dispatch_agent_batch`, taking precedence over the frontmatter.
If neither is given (or the specified model cannot be used), `[llm].sub_default_model` (if empty, endpoints are chosen without looking at model names as before) is used the same way.
Note that `sub_default_model` is effective even in the setting where `sub_url` is not set and the main endpoints are inherited, so if the main agent is using an endpoint of another model,
it is not inherited, and an endpoint of the `sub_default_model` model is chosen from `main_url`
(leave it empty if you want sub-agents to use the same endpoint as the main agent).
The same specification also applies to building models for rebuilding and compaction inside the job (`_PREFERRED_SUB_MODEL` in `src/llm/routing.py`).

```markdown
---
name: explore
description: ...
tools: read_skill, Read, Grep
model: Qwen3.6-35B-A3B
---
```

At startup, `LOCOHANE.md` under `[paths].project_locohane_dir` (default `.locohane`)
(if it exists) is also loaded and inserted into `{{project_instructions}}` of the system prompt
(equivalent to Claude Code's CLAUDE.md; see `src/project_instructions.py`).

### Where progressive disclosure (3 stages) is implemented

| Stage | Content | Implementation |
|------|------|------|
| 1. Discovery | At startup, inject only the frontmatter (name/description) of each `SKILL.md` | `src/skills.py` |
| 2. Read | The LLM chooses a skill and reads its whole body with `read_skill` | `src/tools/read_skill.py` |
| 3. Execute | Following the instructions in the body, read/run only when needed with `read_skill_file`/`run_script` | `src/tools/read_skill_file.py`/`src/tools/run_script.py` |

Supplements about `read_skill` in stage 2:

- **Constraining the choice of skill names**: at startup, `init_tools(skill_names=...)` replaces the `skill_name` argument of `read_skill`
  with a `Literal` type of the existing skill names (`apply_skill_name_enum`). `"enum": [...]` appears in the tools schema sent to the LLM,
  and names not in the list are returned to the LLM as a validation error before reaching the tool itself.
- **What it returns**: the body without the frontmatter, wrapped in `<skill_content name="...">`, and if there is `references/`,
  the file list with `@N` (path memory) appended at the end (the contents are not read). `read_skill_file`
  accepts these `@N` as is (an `@N` pointing outside the skills root is refused). It also accepts a folder's `@N`
  followed by a child path, such as `@N/xxx.md`.
- **Protection from context reduction**: when a `read_skill` result (skill body) falls within the summarized part of `[context_compaction]`, it is not summarized but
  reattached verbatim after the summary (`_render_reattached_skills` in `src/context_compaction.py`;
  limits are `skill_reattach_max_chars_per_skill`/`skill_reattach_total_max_chars`).

Skill loading is implemented **entirely as LangGraph tool calls**, so it appears in the graph trace and
is visualized in the chat screen as steps such as "reading this skill now".

### List of built-in tools and how they are exposed to the LLM

"Built-in tools" are stateless functions that are always exposed to the LLM independently of skill bodies
(in contrast, SKILL.md is "knowledge and procedures" and is not itself a tool.
The LLM accesses skill bodies and scripts indirectly through the **built-in tools**
`read_skill`/`read_skill_file`/`run_script`).

**How the LLM learns about them**: **not** by embedding tool descriptions in text such as system_prompt.md
(prompt-based). They are sent as structured data in every request as the `tools` parameter of the OpenAI-compatible API.

1. Each tool is defined as a function with LangChain's `@tool` decorator under the `src/tools/` package
   (as a rule one file per tool). The function's docstring is automatically converted into `description`,
   and its type-hinted arguments into the JSON Schema `parameters`
   (standard functionality of `langchain_core.tools.tool`; this project has no conversion code of its own).
2. `get_all_tools()` (`src/tools/registry.py`) returns a list merging the built-in tools and the dynamic tools from MCP.
3. `build_model(config).bind_tools(get_all_tools())` in `src/graph.py` (on the sub-agent side,
   `src/subagent.py`) binds this list to a `ChatOpenAI`-family class (`ChatLlamaCpp` in
   `src/llm/chat_model.py`).
4. When the HTTP request is actually sent, the functions passed with `bind_tools` are converted into a `tools` array
   in the OpenAI Function Calling format and included in the request body sent to `base_url` (the `/v1` endpoint of llama-server).
   LangGraph receives the `tool_calls` in the LLM's response and runs the corresponding Python functions.

In other words, the LLM's clue to "what tools can be used" is not the text of the system prompt
but **the `tools` field itself, sent with each request**
(including `name`/`description`/`parameters`, interpreted by the model's Function Calling capability).
Only the skills' frontmatter (name/description) is separately injected as text into the system prompt
at startup by `src/skills.py` (the Discovery stage, which is prompt-based).

Besides the 3 stages above, there are the following 42 tools independent of skill loading (all under the `src/tools/` package, as a rule one file per tool).
Tool descriptions and return values are written in English (the LLM relays them to the user in the user's language).

| Tool | Role |
|--------|------|
| `read_skill` | Reads the whole body of a skill's SKILL.md (progressive disclosure stage 2) |
| `read_skill_file` | Reads files under the skills directory (references/assets, etc.; progressive disclosure stage 3) |
| `run_script` | Runs a script under a skill's scripts/ (needs an approved plan; approval is automatic by default and can be switched to manual in `config.ini`). It blocks until completion, so when a long run close to the timeout is expected, use `run_script_background` |
| `run_script_background` | Starts the same scripts as `run_script` (approval needed likewise). Until completion it waits while notifying progress (elapsed seconds, partial output) directly to the chat, so the LLM itself does not need to poll. Only if it is still not done after the configured safety limit (`[scripts].background_inline_wait_max_seconds`) does it return a `job_id` and end the turn |
| `check_script_job` / `stop_script_job` | Used only in the fallback after the safety limit above: checking the status of the job and forcibly stopping it. Consecutive `check_script_job` calls on a running job at intervals shorter than `[scripts].background_min_poll_interval_seconds` are refused by the server |
| `execute_python_code` | Runs Python code generated by the LLM on the spot (needs approval; can be disabled in `config.ini`). It blocks until completion, so when a long run close to the timeout is expected, use `execute_python_code_background`. To refer to `@N` (path memory) in the code, you need to expand it into the real path by calling `path_memory.resolve()` via the `AGENT_SRC_DIR` environment variable. A pre-run guard blocks writing, deleting and renaming under the project folder, such as `src/`, `app.py`, `config.ini` and `skills/`. The write destination is limited to the working folder if the user specified one (see "Switching the working directory" below), otherwise to the session's own temporary area `_tmp_<name>` under `default_workdir` (writing directly under `default_workdir` is not allowed, to prevent malfunctions in other sessions) |
| `execute_python_code_background` | Starts the same code as `execute_python_code` (approval, disabling in `config.ini`, path memory expansion and the project folder protection guard are the same). Like `run_script_background`, it waits while notifying progress until completion, and checking status and stopping (only after the safety limit) use the shared `check_script_job`/`stop_script_job` |
| `execute_python_code_readonly` | The read-only version of `execute_python_code` (cannot write files, no approval needed). Given only to read-only sub-agent kinds such as `explore` (`tools:` of `agents/*.md`); the main agent does not have it |
| `write_scratch_note` | Appends what was found during an investigation to a scratch file. It can always be called even without plan approval, and since the tool itself decides the write destination, it cannot write to arbitrary paths. For handing off when cut off by the token limit |
| `write_thread_note` / `list_thread_notes` / `read_thread_note` | Thread notes closed within the same thread (see "Difference from thread notes" below). A note mechanism separate from `write_scratch_note` for handing over the details of investigation results between the delegator and delegates. The main agent and all sub-agents can read and write |
| `get_tool_source` | When `run_script` errors, returns the absolute path of the script for investigating the cause (does not return its content) |
| `check_work_dir_status` | Checks the actual access status of the current working directory |
| `Read` / `Glob` / `Grep` | Reading, file name search and full-text search on any absolute path on the local file system (names matching Claude Code's tools of the same names. Read-only, so they can always be called even without plan approval. Logic in `src/tools/read_tool.py`/`glob_tool.py`/`grep_tool.py`, common processing in `_file_tools_common.py`) |
| `Write` / `Edit` | Creating text files and replacing parts of them (names matching Claude Code's tools). Sub-agent (`worker`) only; not given to the main agent. Needs plan approval, and writes only under the working directory and the session's `_tmp_` folder (the same range as `execute_python_code`). Relative paths are based on the cwd of `execute_python_code` (`_tmp_`). A long script is put in a file once and fixed by replacing only the wrong part, saving the time and context of resending the whole script for each fix. Write does not replace an existing file without `overwrite`; Edit replaces only a unique match, keeps the encoding and line endings, and returns the changed lines with line numbers (`src/tools/file_edit_tools.py`) |
| `json_query` | JMESPath queries on JSON/dicts (read-only) |
| `search_path_memory` | Searches the current conversation's path memory (`@N`) for paths similar to a file name etc. (character bigrams + cosine similarity, read-only). Tools that take a path resolve not only a bare `@N` but also a folder's `@N` followed by a child path (`@N/file name`) |
| `provide_download` | Presents an existing file as a download button on the chat screen |
| `analyze_image` | Shows an image file to the LLM as visual information so the LLM itself analyzes, describes and judges its content (for vision models). With `show_in_chat=True`, it also shows a preview on the chat screen at the same time as analyzing (use this for "show it" / "let me see". It cannot be called to only display without looking at the content). To embed an image within the answer text (a cell of a Markdown table, etc.), just write `![description](absolute path)` directly in the answer text without using the tool (it is automatically converted right before sending into a URL the browser can fetch; `_embed_local_images_as_session_urls` in `app.py`) |
| `analyze_media` | Passes a video/audio file to the LLM as is, so the LLM itself watches or listens to it (for models and inference servers that support video/audio). The conversation history keeps only a reference to the file; right before a request is sent, video is expanded to `video_url` and audio to `input_audio` (`src/media.py`). A type missing from the inputs the server lists in `/v1/models` is not sent, and a file the server refuses is replaced with the reason and the request is sent again (the LLM tells the user the reason). The size limit is `[media] max_file_mb` |
| `dispatch_agent` | Delegates a task to a sub-agent (`src/subagent.py`) and receives only the final answer. The kind of sub-agent must always be specified with the `agent_type` argument (there is no implicit default). Kind definitions are `agents/*.md` (equivalent to Claude Code's `.claude/agents/*.md`). They are scanned merged with `.locohane/agents/*.md`, and for the same name, the `.locohane/agents` side takes precedence. Specifying the optional `orchestrator_skill` argument (the skill name of an orchestrator SKILL.md that uses several skills across the board) mechanically injects the whole body of that SKILL.md at the start of the task, preventing mandatory rules and prohibitions from dropping out when summarized (details in section 7 of `skills/SKILLS_README.md`). The optional `model` argument can specify a model name from `[llm].sub_url`, taking precedence over the frontmatter `model` of `agents/*.md` (nonexistent model names are ignored). Until completion it waits while notifying progress (elapsed time, number of iterations) directly to the chat, so the LLM itself does not need to poll. Only if it is still not done after the configured safety limit (`[subagent].background_inline_wait_max_seconds`) does it return a `job_id` and end the turn |
| `dispatch_agent_batch` | Delegates work that applies the same processing to many files in a folder to several sub-agents in parallel. It gets the files matching `pattern` (relative to `path`; without `/` only direct children, with levels such as `*/ocr_md/*.md` or `**/*.jpg` subfolders are searched too; `{a,b}` expansion allowed; files outside `path` via `..` etc. are excluded) in order of their path relative to `path`, splits them into groups of `group_size`, mechanically appends the absolute paths of the assigned files to the end of each group's task, and runs them in parallel on the same job infrastructure as `dispatch_agent` (the `[subagent].max_parallel` semaphore, progress notifications, stop button support). Instead of `pattern`, it can also take `files` (a list of `@N`/absolute paths: files scattered over several folders that an earlier explore found by searching); they are then split in the order given, and each group is told to open only its assigned files and report the facts it confirmed with their source (the second phase of an information lookup; see `[subagent].lookup_files_per_agent`). The LLM only needs to call it once and does not need to line up several `dispatch_agent` calls in one response (parallel issuing is unstable with low-parameter models). The return value is only the status of each group and the first 400 characters of its final answer (1500 with `files`); the full text is saved in a thread note. Groups that are "error", "truncated", "killed" or "not started" also list their assigned files for re-delegation. Progress notifications are a single aggregated message for all groups, not one per group. The number of groups per call is up to `[subagent].batch_max_groups` (default 50; 0 or less is unlimited; exceeding it is an error before starting). When the safety limit (`background_inline_wait_max_seconds`) is exceeded, it returns the results of completed groups and the `job_id`s of running groups (the Steps of running groups close with a "background" badge). When the number of groups cut off by LLM timeouts/communication errors reaches `[subagent].batch_stop_after_unreachable_groups`, the remaining groups are not started and are returned as "not started". When interrupted with the stop button, it saves the results of completed groups and the assigned files of unfinished groups in a thread note, and puts that topic in the guidance of the next turn |
| `check_dispatch_agent_job` / `stop_dispatch_agent_job` | Used only in the fallback after the safety limit above: checking the status of the job and forcibly stopping it |
| `create_plan` / `approve_plan` / `update_task_progress` | Create, approve and update the progress of a multi-step execution plan (after approval, the individual confirmations of `run_script` are skipped). Each step has `content` (what to do) and `activeForm` (the present progressive form shown while running) |
| `get_plan_status` / `lock_plan_mode` | Checks whether it is currently Plan Mode (the locked state where write tools are blocked) or Edit Automatically (the state where an approved plan can be executed), and manually goes back from the latter to the former without user approval |
| `show_cad_viewer` | Shows a shape (CAD file or CadQuery code) in a 3D viewer in the chat that can be rotated and zoomed, and returns the geometry (type, area, normal, radius, CadQuery selectors, etc.) of the faces, edges, vertices or parts the user clicked and confirmed. The AI built into the viewer writes files and uses skills, so the viewer opens only after a plan has been approved (`create_plan`/`approve_plan`), even just to show a file (see "3D viewer (CAD)" below) |
| `AskUserQuestion` / `ask_user_choice` | Asks the user for additional information needed to continue the conversation (`AskUserQuestion` is free text: a single input when `labels` is omitted, several items presented together when given. `ask_user_choice` is multiple choice, and "✏️ Other (free input)" and "❌ Cancel" are always added automatically to the displayed choices) |
| `create_memory` / `update_memory` / `delete_memory` / `read_memory` / `search_memory` / `list_memories` | Save, update, delete, read in full, search and list persistent memory across threads (`src/memory.py`). The main agent has all 6 tools. `dispatch_agent` sub-agents get narrowed sets per kind: `explore` and `worker` have all 6 plus `save_glossary_term` (memory is the only thing `explore` can write, so that it records what it found on the spot instead of handing it to `worker`), and `verifier` has only the reading tools (see `tools:` of `agents/*.md`). Glossary entries cannot be saved with `create_memory`/`update_memory` |
| `save_glossary_term` | Registers one term in the glossary as one file (`src/glossary.py`). The meaning (a text that only points to a file is rejected) and the sources are required. The name is made from the term. A saved entry with the same term or alias is updated instead (merging duplicates), and related terms are written into both entries. After saving it returns a few passages of the knowledge that mention the term (see "Glossary" under "Persistent memory") |
| `list_document_collections` / `search_documents` / `search_document_paths` | The collection list and semantic search of internal documents ingested into the vector DB (`src/vector_db/`) (read-only; `search_document_paths` searches by file and folder names). Search results carry the source path (`@N`), page, etc., and the whole is truncated to `[vector_db] max_result_chars`. While `[vector_db] enabled = false`, they return that it is disabled (see "Vector DB (semantic search of documents)") |
| `help` | Returns the user-facing help text (`system_prompt/help.md`) as is |

`run_script` (including `run_script_background`) and `execute_python_code` (including `execute_python_code_background`)
are write tools, so they cannot run unless the plan has been approved with `create_plan`/`approve_plan`
(`cl.user_session["plan_approved"]` is True);
if not approved, they return an error (Plan Mode). By default (`[plan] auto_approve = true` in
`config.ini`), the approval happens automatically when `approve_plan` is called and the work goes straight on.
If it is changed to `false`, the user approves manually with the ✅ approve / 🚫 reject buttons of `cl.AskActionMessage`,
and on timeout it errs on the safe side (not approved). Even with automatic approval, the block in the tools leads to the order
"plan first, then write", which keeps a low-parameter model from starting to write without a plan. `execute_python_code`
(including `execute_python_code_background`) can be disabled as a tool with `[scripts] code_execution_enabled`
in `config.ini`.

Not all of the 42 tools and skills above can be called directly from the main agent.
`[main_agent_tool_guard]` in `config.ini` (default `mode = all`) restricts the main agent's
own direct calls to built-in tools and skill scripts under `run_script` with the whitelist
`allow_entries` (sub-agents under `dispatch_agent` are not covered). The `Read`/`Grep`/`json_query`/`analyze_image`/`execute_python_code` family
and most skill scripts are not included in this list, so being unregistered = not callable
effectively forces delegation to `dispatch_agent` (the aim is to prevent hitting the token limit by hammering
heavy tools with large token consumption; for details see the comments in `config.ini`).

---

## File layout

```
Locohane/
├── config.ini              # all settings (LLM endpoints, storage paths, script execution, graph implementation, sub-agents)
├── requirements.txt        # pip dependencies (pinned versions)
├── app.py                  # app entry point
├── app.bat                 # startup batch for Windows (follows the host/port of instances/default/)
├── admin.bat               # startup batch for the settings dashboard (admin tool)
├── python_env.bat.example  # example of the Python environment setting (copy it to python_env.bat and fix PYTHON_DIR; python_env.bat is not tracked by git)
├── admin/                  # the settings dashboard itself (details in the "Settings dashboard" section)
│   ├── server.py            # FastAPI entry point (`python -m admin.server`)
│   ├── auth.py               # sign-in, sessions and CSRF of the admin tool itself
│   ├── instances.py          # creating, deleting, copying and consistency checks of instances/
│   ├── supervisor.py         # starting, stopping and restarting a child process per instance
│   ├── ini_catalog.py        # read-only parser of config.ini (never rewrites it)
│   ├── ini_catalog_en.py     # English catalog of the config.ini descriptions (for the English display of the dashboard)
│   ├── overrides.py          # validating, saving, backing up and auditing config_overrides.json
│   ├── env_files.py          # reading and writing instances/<name>/.env
│   ├── env_overrides.py      # detecting keys overridden by environment variables
│   ├── settings_files.py     # reading and writing display settings (public/settings/, instances/<name>/settings/)
│   ├── audit.py              # change history log (JSON Lines)
│   ├── monitor.py            # read processing for the monitor screen (running status, conversations, token trends, logs, LLM endpoints)
│   ├── knowledge.py          # HTTP API of the knowledge screen (vector DB collection management, ingestion jobs)
│   ├── ingest_worker.py      # child process that runs ingestion and copying (ingest worker) and its client in the admin tool
│   ├── memories.py           # HTTP API of the memory screen (viewing and editing the instance's persistent memory)
│   ├── assistant.py          # HTTP API of the admin assistant ("Ask AI" at the top right; only reads settings and advises)
│   ├── assistant_index.py    # search for the admin assistant (simple RAG over config.ini, README_DETAIL.md and the API reference)
│   ├── i18n.py               # server-side display language (English translations of error messages, middleware reading X-Locohane-Lang)
│   ├── ASSISTANT_GUIDE.md    # screen guide the admin assistant rereads every time (edits take effect without a restart)
│   ├── skill_lab/            # Skill Lab (the "Skill Lab" section of "Settings dashboard")
│   │   ├── api.py             # HTTP API of the lab (/api/instances/{name}/skill-lab/...)
│   │   ├── themes.py          # storage, file operations and state of research themes (data/<name>/skill_lab/themes/ of the target instance)
│   │   ├── sources.py         # lists of users' drafts, official skills and official agents that can be imported
│   │   ├── evaluation.py      # evaluating themes (layering assets onto evals/run_all.py and running with the lab's LLM endpoints)
│   │   ├── llm.py / fixer.py / judge.py / drafting.py  # AI fixes, AI judging and drafting by the lab's LLM
│   │   ├── worker.py          # the worker started as a skill tuning worker (evaluate -> AI fix -> re-evaluate -> tryout)
│   │   └── promotion.py       # promotion (to the instance-only location), sending back, archiving drafts
│   └── static/                # frontend (plain HTML/JS, no build needed. The lab screen is skill_lab.js, the knowledge screen knowledge.js, the display language i18n.js, English translations i18n_en.js)
├── instances/               # per-instance directories managed by the admin tool (.gitignored, created at run time)
│   └── <name>/               # per-instance settings folder. By default it also serves as the instance-only extension directory ([skill_lab] instance_locohane_dir: skills/ and agents/ promoted in the lab, evals/ for regression tests)
├── README.en.md            # English version of README.md
├── README_DETAIL.en.md     # English version of README_DETAIL.md (this document)
├── CLAUDE.md               # project-specific additional instructions (Claude Code format)
├── QWEN.md                 # project-specific additional instructions (Qwen Code format; one line referring to CLAUDE.md)
├── VERSION                 # the authoritative version number (one line; "Versioning and release procedure" section)
├── CHANGELOG.md            # change history (Keep a Changelog format)
├── LICENSE                 # this project's license (MIT)
├── THIRD_PARTY_LICENSES.md # list of licenses of dependent OSS (regenerated with tools/gen_licenses.py)
├── memo.md                 # notes for developers
├── issue.md                # notes on known issues (maintained by hand)
├── issue/                  # per-case Markdown files the monitor-app-log skill files automatically when it detects anomalies in app_*.log
├── pytest.ini              # pytest settings
├── .env.example            # sample environment variables
├── .gitignore              # Git exclusion settings
├── .mcp.json.example        # example connection settings to `mcp_server/`, which distributes our own skills as an MCP server (for MCP clients such as Claude Code, project scope; copy it to `.mcp.json` and fix the path. `.mcp.json` is not tracked by git)
├── .claude/
│   └── skills/             # skills for Claude Code (development support; not used when the app runs)
│       ├── tune-prompt/           # automatic tuning of prompt assets such as system_prompt.md
│       ├── create-eval-case/      # creating new eval cases in evals/cases/
│       ├── consolidate-memory/    # consolidating duplicates in the persistent memory of all instances (daily)
│       ├── apply-memory-to-skills/ # reflecting the memory of a specified instance into SKILL.md and running tune-prompt
│       ├── promote-skill/         # running one draft skill through the skill stabilization tryout and promoting it to the instance-only location (normally use the admin tool's Skill Lab)
│       └── monitor-app-log/       # periodically monitoring app_*.log and filing issues in issue/ automatically
├── .qwen/                  # Qwen Code's directory equivalent to `.claude/` (settings.json, skills/, etc.)
├── .locohane/                # project_locohane_dir (default). Its contents are detected automatically at startup
│   ├── LOCOHANE.md.example  # sample LOCOHANE.md (placing it gives project-specific instructions)
│   ├── settings.json.example # sample MCP server connection settings (copy to settings.json; settings.json is not tracked by git)
│   ├── skills/              # additional skills merged into the scan of skills_dir (same names take precedence; currently only README.md and empty)
│   └── agents/              # additional agent kinds merged into the scan of agents_dir (same names take precedence; currently only README.txt and empty)
├── frontend/                # custom React frontend
│   ├── src/
│   │   ├── chat/            # communication with the server and conversation state (connection, messages, questions, sign-in; the server side is src/ui/)
│   │   ├── components/      # UI components (AskFormBar, PlanCard, SidePanel, etc. CadViewerBar and cad/ are the 3D viewer; only cad/CadScene.ts loads three.js, lazily)
│   │   ├── i18n/            # display language (Japanese/English texts, LanguageProvider, useI18n)
│   │   └── utils/           # utilities
│   └── public/
├── public/                  # files served to the browser
│   ├── build/               # frontend build output
│   ├── settings/            # header, icon and welcome text settings
│   ├── icons/                # UI icon images
│   ├── custom.css           # custom CSS
│   └── UI変更ガイド.md      # UI customization guide (Japanese)
├── system_prompt/
│   ├── system_prompt.md     # system prompt for the main agent
│   ├── help.md              # user-facing help returned by the help tool (English; the LLM relays it in the user's language)
│   ├── compaction_prompt.md # instructions for automatically summarizing the conversation history
│   ├── subagent_common.md   # common prompt for sub-agents
│   ├── memory_review.md     # prompt of the recorder of the memory review
│   ├── handoff_prompt.md    # cutoff/handoff instructions injected into the LLM when approaching the token limit
│   └── compressing_test/    # workspace for verifying the effect of prompt compression (development experiments related to tune-prompt)
├── tools/
│   └── gen_licenses.py      # script to regenerate THIRD_PARTY_LICENSES.md
├── mcp_server/               # implementation of the side that distributes skills/ as an MCP server to external clients (Claude Code, etc.) (started from `.mcp.json`; details in `mcp_server/MCP_README.md`)
│   ├── MCP_README.md         # detailed guide to the distribution methods and client connection settings
│   ├── server.py              # entry point (creates the FastMCP instance, registers Resources/Tools)
│   ├── config.py              # collected settings (SKILLS_SRC/WORKDIR/timeout seconds/excluded file names; overridable with environment variables)
│   ├── publish.py              # creates temporary copies for Resources distribution (excluding secret files such as .env)
│   └── skill_tools.py          # the 3 tools of the Tools method (list_skills/read_skill/run_skill_script)
├── evals/                   # automatic evaluation and tuning loop for prompt assets
│   ├── README.md            # how to run, how to write cases
│   ├── run_all.py           # runs all cases at once
│   ├── run_case.py          # runs one case (no chat screen server needed)
│   ├── case_schema.py       # schema of case YAML
│   ├── headless_ui.py # stub of src/ui
│   ├── timing_callbacks.py  # callbacks measuring actual timing for config_timeouts
│   ├── analyze_timing.py    # aggregating and analyzing measured timing results
│   ├── analyze_investigation_order.py # temporary aggregation script for verifying tuning
│   ├── tuning_log.md        # tuning history
│   ├── handoff_prompt.md    # handoff notes for resuming tune-prompt
│   ├── handoff_config_timeouts_skill.md # handoff notes from developing the config_timeouts target
│   ├── cases/               # evaluation cases (YAML)
│   │   ├── system_prompt/   # cases for the system prompt
│   │   ├── system_prompt_scale/ # cases for scaling
│   │   ├── config_timeouts/ # cases for tuning timeout settings
│   │   └── excel-skills/    # cases for the Excel skills
│   ├── fixtures/            # fixture data for evaluation (sets of data specified as work_dir)
│   │   └── answer/<target>/ # answer data and fixture generation scripts for cases/<target>
│   ├── history/             # snapshots before tuning
│   └── results/             # run results (regenerable, .gitignored)
├── src/
│   ├── config.py            # config.ini loader (frozen dataclass)
│   ├── version.py           # reads the version number from the VERSION file (__version__)
│   ├── skills.py            # skill discovery middleware (stage 1, Discovery)
│   ├── agent_types.py       # agent kind discovery (agents/*.md)
│   ├── tools/                # LangGraph tools (stages 2 and 3 + independent tools). As a rule one file per tool
│   │   ├── registry.py       # get_all_tools(), MCP tool registration, the _BASE_TOOLS/_SUBAGENT_TOOLS lists
│   │   ├── tool_node.py      # ImageAwareToolNode, filtering tools for the main agent
│   │   ├── _state.py         # central management of module-shared state (config values, semaphores, registries, etc.)
│   │   ├── _file_tools_common.py # common logic of Read/Glob/Grep
│   │   └── (read_skill.py/run_script.py/dispatch_agent.py, etc., one file per tool)
│   ├── path_memory.py       # reading and writing the path memory (@N) registry
│   ├── memory.py            # reading and writing persistent memory, rebuilding the index
│   ├── memory_recall.py     # automatic memory search at the start of a conversation
│   ├── memory_review.py     # review of what to remember at the end of a task (recorder)
│   ├── vector_db/            # vector DB (semantic search of internal documents; the "Vector DB (semantic search of documents)" section)
│   │   ├── extract.py / chunking.py # extracting text from documents, splitting into chunks
│   │   ├── render.py         # rendering pages and image files as images for image_input (Office goes through PDF via COM)
│   │   ├── embeddings.py     # computing embeddings with /v1/embeddings
│   │   ├── catalog.py        # collection definitions and records of ingested files (catalog.sqlite)
│   │   ├── store.py / sqlite_vec_store.py / qdrant_store.py # where vectors are stored (sqlite-vec / Qdrant)
│   │   ├── keyword_index.py  # keyword index of the text (keywords/<collection name>.sqlite, BM25 of SQLite FTS5)
│   │   ├── sqlite_batch.py   # batched commits of SQLite writes (for ingestion; WAL, synchronous=NORMAL)
│   │   ├── journal.py        # ingestion journal (ingest_journal.sqlite; cleans up files left half-written by a forced termination)
│   │   ├── gc_pacer.py       # periodic collection of cyclic garbage (httpx responses) during ingestion and copying
│   │   └── ingest.py / search.py # differential ingestion (CLI: python -m src.vector_db.ingest), search
│   ├── cad/                  # shape processing of the 3D viewer (show_cad_viewer); runs in a subprocess ("3D viewer (CAD)" section)
│   │   ├── run_cad.py         # entry point of the subprocess (reading files; the parts put before and after CadQuery code)
│   │   ├── export_mesh.py     # B-rep (STEP/IGES/BREP/BIN/DXF, result of code) -> viewer data (needs cadquery)
│   │   ├── export_model.py    # the viewer's "Save": exports the 3D model with colors / hidden parts applied as STEP / DXF / colored STL
│   │   ├── stl_reader.py / mesh_data.py # reading STL (including colored), grouping into planar regions, building viewer data (numpy only)
│   │   ├── timing.py         # time per step of the CAD conversion (shown in the log)
│   │   ├── fastjson.py / unique_rows.py # fast reading / writing of large JSON (meteorjson, else json), a fast np.unique(axis=0)
│   │   └── formats.py         # supported extensions
│   ├── project_instructions.py # loading .locohane/LOCOHANE.md
│   ├── graph.py             # ReAct loop (switches between handwritten / prebuilt)
│   ├── llm/                  # building ChatOpenAI (llama-server connection)
│   │   ├── chat_model.py     # ChatLlamaCpp, build_model()
│   │   ├── loop_guard.py     # repetition loop detection (ThinkingLoopDetected)
│   │   ├── thinking_control.py # switching the thinking level per step ([thinking_control])
│   │   ├── routing.py        # endpoint routing (round_robin/random/priority_failover)
│   │   └── diagnostics.py    # diagnostic logging
│   ├── message_history.py   # shared helpers for the conversation history (safe cut points, latest token count; used by context_compaction)
│   ├── context_compaction.py # automatic summarization and compaction of the conversation history
│   ├── main_token_guard.py  # token guard of the main agent, automatic generation of handoff prompts
│   ├── tool_loop_guard.py   # detecting loops that repeat exactly the same response consecutively ([tool_loop_guard])
│   ├── subagent.py          # the internal ReAct loop of dispatch_agent
│   ├── mcp_client.py        # MCP server connection (stdio), tool conversion
│   ├── chat_log.py          # recording conversation logs in text files
│   ├── thread_store.py      # conversation thread list (left sidebar), lightweight store for resuming
│   ├── ui/                  # the chat screen server (communication, sessions, sign-in; design: ui/DESIGN.md, settings: ui/config.toml)
│   ├── plan_persist.py      # persisting plan/plan_approved changes to thread_store immediately without waiting for the turn to finish
│   ├── ask_relay.py         # state that hands over waiting for responses to approve_plan/AskUserQuestion/ask_user_choice to another session after switching threads
│   ├── ask_reconnect.py     # patch that resends pending questions (buttons, input box) to the new connection after a WebSocket reconnect of the same session
│   ├── user_injection.py    # per-thread queue of additional user instructions sent while generating (interjection)
│   ├── instance_lock.py     # process exclusive lock preventing multiple launches on the same data directory
│   ├── cleanup.py           # automatic deletion of unneeded files
│   ├── files.py             # file upload processing
│   ├── images.py            # image processing, Data URL conversion
│   ├── media.py             # passing video/audio to the LLM (expansion before sending, fallback when unsupported)
│   ├── tool_labels.py       # display names of tools (shared by the UI's Step badges and the progress display of sub-agents)
│   ├── i18n.py              # display language for the chat screen (texts of system notices, buttons, etc., and the response language instruction)
│   ├── log_rotation.py      # date-time rotation of app.log
├── agents/
│   ├── README/AGENTS_README.md # guide to writing agent kind definitions (frontmatter) (moved under README/ to avoid warnings when scanning *.md)
│   ├── explore.md           # read-only agent kind for general investigation and office document/PDF investigation
│   ├── worker.md            # writable agent kind that completes read -> write internally along an approved plan
│   └── verifier.md          # agent kind for verifying deliverables
├── skills/
│   ├── SKILLS_README.md    # guide for skill developers
│   ├── skill-creator/       # meta-skill for creating per-user draft skills, making improvements, and checking their content
│   ├── docx-read/           # docx read-only (paragraphs, tables, document properties, whether there are Track Changes)
│   ├── docx-create/         # generating new docx (headings/paragraphs/tables/images/page setup, etc.)
│   ├── docx-edit/           # editing existing docx (find/replace, Track Changes, adding/deleting paragraphs)
│   ├── docx-render/         # rendering Word document pages as images
│   ├── excel-read/          # xlsx/xls/xlsm read-only (sheet list, cell data)
│   ├── excel-edit/          # creating/editing xlsx/xlsm (openpyxl code + the xlkit helper)
│   ├── excel-recalc/        # recalculating formulas of xlsx/xlsm/xls, detecting error cells
│   ├── excel-vba-read/      # reading VBA macro code of xlsm/xls only
│   ├── excel-vba-edit/      # adding/overwriting/deleting and running VBA macro code of xlsm
│   ├── excel-render/        # rendering Excel sheets as images
│   ├── image-measure/       # measuring dimensions from images and videos (boxes, any points, flat surfaces; independent of CAD)
│   ├── cad-create/          # STEP/STL from a dimensions JSON
│   ├── mesh-create/         # colored mesh (STL) of any shape from photos or a video (uses small models on the CPU)
│   ├── image-model-check/   # pass/fail check of a 3D model drawn like the images and compared with them
│   ├── pdf-tools/           # reading PDFs, rendering pages as images, generating PDFs
│   ├── pptx-read/           # pptx read-only (extracting text, tables, speaker notes)
│   ├── pptx-create/         # generating new pptx (16:9 template method)
│   ├── pptx-inspect/        # reading the structure of existing pptx templates (finding shape_index)
│   ├── pptx-edit/           # partially editing existing pptx templates (keeping the design)
│   ├── pptx-render/         # rendering PowerPoint slides as images
│   ├── office_shared/       # Python common processing shared by the scripts/ of the docx/excel/pptx skills (has no SKILL.md and is not exposed to the LLM)
│   └── web-search/          # web search with the Tavily API (needs an API key)
│       # Read/Glob/Grep/json_query/search_path_memory are native tools
│       # (src/tools/read_tool.py etc., src/path_memory.py).
├── tests/                   # pytest test cases
│   ├── conftest.py
│   ├── fixtures/
│   └── test_*.py            # tests of each module
└── data/                    # created at run time (.gitignored)
    ├── checkpoints.sqlite   # LangGraph conversation state
    ├── logs/                # app operation logs (date-time rotation)
    ├── logs_chat/           # conversation logs (user messages + AI responses)
    ├── memory/              # persistent memory (subfolders per type + MEMORY.md)
    ├── path_memory/         # path memory registries (.json)
    ├── plans/               # detailed plan Markdown when create_plan is passed detail_markdown
    └── temp/                # default working directory (thread-only folders _tmp_*/; uploaded files go here too)
```

At the top of each module, a comment states "which stage of the specification this file implements".

---

## Scope of compliance with the Agent Skills specification

Specification: <https://agentskills.io/specification>

### What is compliant

- **SKILL.md frontmatter**: `name` and `description` (required) are validated.
  `license`, `compatibility`, `metadata` and `allowed-tools` (optional) can be read.
- **`name` validation rules**: 1-64 characters / only lowercase letters, digits, hyphens and underscores /
  cannot start or end with a separator / no consecutive separators / **must match the parent directory name**.
- **`description` validation**: non-empty, 1024 characters or fewer.
- **Directory structure**: reading and running assume `scripts/`, `references/` and `assets/`.
- **The 3 stages of progressive disclosure** (Discovery / Read / Execute).
- **Call examples in SKILL.md bodies use the command line form**: examples that call scripts under
  `scripts/` are written not in Locohane's own `run_script` JSON argument form
  (`{"skill_name":..., "script_filename":..., "script_args":[...]}`) but in the
  `python <script>.py <args...>` form shared with other Agent Skills environments (Claude Code, etc.)
  (see section 4-0 of `skills/SKILLS_README.md`). This means the `skills/<name>/`
  folders can be taken as is to other environments, and conversely third-party Agent Skills published on GitHub etc.
  in the `python <script>.py <args...>` form (SKILL.md written for other environments)
  can be brought into Locohane without the barrier of differing call notations
  (environment-specific preparation, such as installing dependencies, is needed separately). The conversion from this form
  to Locohane's own `run_script` call has no implementation on either the SKILL.md side or the code side;
  the common prompt instructions on the LLM side (the "Conversion rules for SKILL.md call examples" section of
  `system_prompt/system_prompt.md` and `system_prompt/subagent_common.md`)
  do it when calling the tool.
- SKILL.md files that violate the specification are **skipped with a warning log** (the whole thing does not fail).
- **Draft skills (a Locohane-specific extension)**: drafts created by skill-creator use the same SKILL.md format,
  but they are not scanned at startup; they appear in the list as `username/skill name` only in their creator's conversations
  (see "Draft skills (per user) and promotion"). After promotion, they are treated the same as normal skills.

### Out of scope (not implemented)

- **`allowed-tools`**: the field can be read, but automatic approval based on it is not implemented (it is also experimental in the specification).
- **No integration with the official validator (skills-ref)**: only our own minimal validation. If strict validation is needed,
  use `skills-ref validate ./skills/<name>` separately.
- **Deeply nested references**: reference files are assumed to be one level from SKILL.md.

---

## Where data is stored and how to delete it manually

Everything is under `data/` (changeable with the `dir` keys of `[paths]`/`[elements]`/`[log]`/`[default_workdir]` etc. in `config.ini`). By default, data is kept in `../Locohane_Agent-Settings/`, at the same level as the repository (outside the repository, so it survives re-cloning or deleting the working tree; `data/` and `instances/` are also .gitignored in case you keep them inside the repository). To change the storage root all at once, instead of rewriting each key individually, change only `[paths] common_data_dir` (default `../Locohane_Agent-Settings/data/${instance}`) (the values of the corresponding keys are written referring to `${common_data_dir}`). `${instance}` is replaced with the name of the running instance (`default` when started directly with `app.bat`), so by default data is separated per instance into `../Locohane_Agent-Settings/data/<instance name>/`. `data/` in the table below means `../Locohane_Agent-Settings/data/<instance name>/` (e.g. `../Locohane_Agent-Settings/data/default/`) with the default settings.

**Not on a network:** `[admin] instances_dir`, `[paths] common_data_dir`, `checkpoint_db`, `[thread_store] db` and `[vector_db] dir`
(where SQLite databases are kept) must be on a local disk. A UNC path (`\\server\share\…`) or a network drive (Z: etc.) is rejected at startup
and when saving on the settings dashboard (SQLite on a file share locks slowly and unreliably, operations easily fail with "database is locked",
and WAL cannot be used). Use "Data backup" (in the settings dashboard section) to keep copies on a file share.

**Migrating from old versions (that stored data directly under `data/`):** the default storage location changed from `./data` to `./data/${instance}`, so if you just start it, past threads, persistent memory, etc. become invisible (they are not deleted). While the app is stopped, moving the files and folders directly under `data/` (`checkpoints.sqlite`, `chat_threads.sqlite`, `memory/`, `logs/`, `elements/`, `plans/`, `path_memory/`, `logs_chat/`, `temp/`, `app.lock`, etc.) to `data/default/` carries them over. If you want to keep using the old location without moving, set `[paths] common_data_dir` of the default instance to `./data` on the admin tool's settings screen.

**Migrating from old versions (that stored data in `data/` and `instances/` inside the repository):** the default storage locations changed from `./data/${instance}` and `./instances` to `../Locohane_Agent-Settings/data/${instance}` and `../Locohane_Agent-Settings/instances`. With the app and the admin tool stopped, move the `data/` and `instances/` folders at the repository root, as whole folders, under `../Locohane_Agent-Settings/` to carry them over (move `instances/` first, because the per-instance `config_overrides.json` is read from under `instances_dir`). To keep using the old locations without moving, set the environment variables `COMMON_DATA_DIR=./data/${instance}` and `INSTANCES_DIR=./instances`.

| Path | Content | When it may be deleted | How to delete |
|------|------|------------------------|----------|
| `data/checkpoints.sqlite` | LangGraph conversation state (the history of all threads) | When past conversation history is no longer needed | Delete the file (while the app is stopped) |
| `data/chat_threads.sqlite` | Metadata for the conversation thread list (left sidebar) and resuming (thread names, owners, Step history), and the ledger of monthly token usage per user (generation in `token_usage_monthly`, embeddings in `embedding_usage_monthly`; for "Usage & cost" in the settings dashboard). A separate file from `checkpoints.sqlite` (see `[thread_store]`) | When the list/resume feature is no longer needed | Delete the file (while the app is stopped; `checkpoints.sqlite` itself remains, so conversation state is not lost) |
| `data/logs/app.log` | App operation log | Any time | Delete the file |
| `data/memory/` | Persistent memory (common `user`/`feedback`/`project`/`reference` subfolders + the `MEMORY.md` index, per-user `users/<user>/`, and the catalog of what was read `users/_catalog/`) | When the accumulated memories are no longer needed | Delete the folder contents (`MEMORY.md` is regenerated on the next save, `users/_catalog/` on the next use). For one user only, delete `users/<user>/` |
| `data/<instance name>/memory_sandbox/` | Per-thread copies of memory while referring to another instance's memory (see "Persistent memory") | Normally not needed (removed with the thread and by the retention) | "Delete all thread copies" on the "Memories" screen of the settings dashboard, or stop the app and delete the folder |
| `data/vector_db/` | The vector DB's `catalog.sqlite` (collection definitions, records of ingested files), the vectors `vectors.sqlite` with `backend = sqlite_vec`, the keyword index of the text `keywords/<collection name>.sqlite` (one file per collection), and the ingestion journal `ingest_journal.sqlite` that records files left half-written by a forced termination (`[vector_db] dir`). `catalog.sqlite` also holds references to collections of other instances (the `collection_refs` table). The source documents themselves are not copied | When a collection is no longer needed | Delete the collection on the Knowledge screen of the settings dashboard (to delete the whole folder, stop the app and the admin tool's ingestion first; with `backend = qdrant` the vectors remain on the Qdrant side) |
| `data/plans/` | Detailed plan Markdown when `create_plan` is passed the `detail_markdown` argument (`[paths] plans_dir`) | When old plans are no longer needed | Delete the folder contents |
| `data/skill_drafts/<username>/` | Per-user draft skills created by skill-creator (`<skill name>/`) and their evaluation results (`_workspace/`). `[skill_creator] draft_dir`. Rejected drafts also remain as records (not shown in the list) | When there are unneeded drafts | Delete the draft folder (the creator can also delete it with `delete_draft.py` of skill-creator). Not deleted automatically |
| `data/<instance name>/skill_drafts_archive/<username>/<skill name>_<date time>/` | Where promoted drafts are moved (together with `_workspace/`; `[skill_creator] archive_dir`) | When the records are no longer needed | Delete the folder |
| `data/skill_lab/themes/<theme ID>/` | Research themes of the Skill Lab (spec, assets under development, cases, input files, records of evaluation and AI fixes `runs/`). Separated per target instance | When the theme is over and the records are no longer needed | "Delete" in the Skill Lab theme list or theme details (see "Skill Lab" below). To delete by hand, delete the theme folder (it must not be running) |
| `data/<instance name>/evals_temp/` | Temporary folders used while evaluations run (the Skill Lab loop, single trials and tryouts, `evals/run_all.py`): working folders of cases, isolated memory / path memory / plan details / draft skill locations, copies of skills and cases, backups of AI fixes. `[skill_lab] temp_dir` of the instance being evaluated. The OS temporary folder is not used | Normally removed automatically when done. Leftovers of forced exits are removed automatically once `[skill_lab] temp_retention_hours` (default 24 hours) have passed since their last update (at the start of an evaluation, when the main app starts and every `temp_cleanup_interval_hours`, and by the skill tuning worker at the same interval) | Delete the folder contents while no evaluation is running |
| `data/mcp_publish/` | Copies of the skills (without secret files) that the MCP server (`mcp_server/`) distributes as Resources (`skills_*/` and `skills_*.lock` per server). Environment variable `LOCOHANE_MCP_SKILLS_PUBLISH_DIR`. The OS temporary folder is not used | Removed when the server exits. Anything left by a forced exit is removed the next time a server starts | Delete the folder contents while no MCP server is running |
| `data/<instance name>/script_guard_temp/` | The write guard (`sitecustomize.py`) placed only while `run_script`/`run_script_background` runs. `[scripts] guard_temp_dir`. The OS temporary folder is not used | Removed when the script ends. Anything left by a forced exit is removed when the instance starts (only those older than the longer of `[scripts]` `timeout` and `background_max_runtime_seconds` plus 10 minutes) | Delete the folder contents while neither the instance nor an evaluation is running |
| `data/<instance name>/cad_cache/` | Cache of viewer data (JSON) the 3D viewer (`show_cad_viewer`) made from CAD files. `[cad_viewer] cache_dir`. Not included in the data backup | Any time (made again the next time the file is opened) | When the total exceeds `[cad_viewer] cache_max_mb` (default 2048), the least recently used entries are deleted automatically. Half-written temporary files (`.tmp_*`) older than 1 hour are deleted when the app starts. To delete by hand, delete the folder's contents |
| `data/<instance name>/cad_views/<user>.json` | The "Saved settings" of the 3D viewer's zebra display (named views: the camera and the zebra light and stripe settings). `[cad_viewer] views_dir`. Included in the data backup | When the saved settings are no longer needed | Delete them one by one with "Delete" in the viewer. To delete all of them, delete the user's file |
| `data/temp/_tmp_<creation time>_<short ID>/` | Intermediate output of `execute_python_code`/`run_script`, and the destination of `write_scratch_note`/`write_thread_note`. Files uploaded in the chat (`uploads/<send time>/`; here even if a working folder is specified). Only for the session itself (see `[default_workdir]`). The creation time at the start of the folder name (`YYMMDDHHMMSS`) is for sorting in creation order in a file manager. The short ID is the first 10 hex digits of the SHA-1 of the thread_id (thread_id is not used as is, to avoid exceeding the 260-character path length limit; folders in the old form `_tmp_<creation time>_<thread_id>` are also used as is when resuming) | When no longer needed after the session ends | Delete the folder contents (also deleted automatically by `[default_workdir] retention_days`/`cleanup_interval_hours`) |
| `data/elements/<thread_id>/` | Where attachments (`provide_download`, `analyze_image` with `show_in_chat=True`, etc.) and images embedded in answer text are persisted. The actual files are copied here so they can be shown after resuming a thread or restarting the process (see `[elements]`, `src/thread_store.py`) | When attachments are no longer needed | Delete the folder contents |
| `instances/_assistant_index/` | Cache of embeddings of paragraphs of config.ini, README_DETAIL.md and the API reference, used for search by the admin tool's "Ask AI" (one file per embedding endpoint/model; not under `data/`) | Any time (rebuilt on the next question; the first time takes tens of seconds) | Delete the folder |
| `.files/` | The chat screen's session file delivery directory (temporary delivery used only for live display right after sending; at the project root, not under `data/`) | Any time | Delete the folder contents |
| `data/app.lock` | Process exclusive lock preventing multiple launches on the same data directory (`src/instance_lock.py`). It only puts an OS file lock on an empty file; its content is not used | While the app is stopped, deleting it does no harm | Delete the file (cannot be deleted while the app is running) |
| `data/runtime_status.json` | Snapshot of connected sessions and threads being generated (for the monitor display of the settings dashboard, `src/runtime_status.py`). The main app updates it every few seconds and deletes it on normal exit | When left behind by an abnormal exit | Delete the file (recreated on the next startup) |
| `instances/<name>/` | Per-instance directories managed by the settings dashboard (admin tool) (`config_overrides.json`, `.env`, `settings/`, `backups/`, `app_stdout.log`, the instance-only skills and sub-agents promoted in the Skill Lab `skills/`/`agents/`, and `evals/` for regression tests. The data itself is in `data/<name>/`) | When the instance itself is no longer needed | Use the admin tool's delete function (not possible while running, or for `default`. Persistent data such as logs, threads and default_workdir is deleted together only for the items selected in the delete dialog; details in the "Settings dashboard" section) |

`data/temp/_tmp_*/` folders older than `[default_workdir] retention_days` in `config.ini` (default 7 days)
are deleted automatically, including uploaded files, every `cleanup_interval_hours` (default 1 hour). Setting `retention_days` to 0 or less
disables automatic deletion. Uploaded images are not embedded directly in the conversation; only the saved path (`@N`) is passed to the LLM,
so if you resume an old thread after this many days, the files uploaded in that thread can no longer be opened (upload them again).
The old `data/uploads/` (`[uploads]` was removed) is no longer used, so you may delete the whole folder if unneeded.
`data/elements/` is also deleted automatically in the same way with `[elements] retention_days` (default 7 days) and
`cleanup_interval_hours` (default 1 hour). `.files/` is also deleted automatically in the same way with `[locohane_files]
retention_days` (default 7 days) and `cleanup_interval_hours` (default 1 hour)
(its location is fixed, so there is no `dir` key. Unlike the others, it deletes
per directory = per session ID).

Manual full deletion (PowerShell / cmd, run while the app is stopped):

```powershell
Remove-Item -Recurse -Force .\data\*
```

A design that creates no "orphan files": saving is limited to `_save_uploads()` in `app.py` (to `data/temp/_tmp_*/uploads/`),
and conversation history to `AsyncSqliteSaver` (`data/checkpoints.sqlite`).
What is written where can be traced uniquely in the code.

---

## Setup and startup

### 1. Specifying the Python environment and installing dependencies

**Easy setup (`setup.bat`)**

Double-clicking `setup.bat` does steps 1 and 3 together. Only Windows is needed (no git, npm, Python or administrator rights).

| Order | What it does | Implementation |
|---|---|---|
| 1 | Puts Python 3.12.10 (the official NuGet version) in `runtime/python/` and verifies its SHA-256 and signature | `tools/get_python.ps1` |
| 2 | Creates the virtual environment `runtime/env/`, installs the dependencies and writes `python_env.bat` | `tools/setup_locohane.py` |
| 3 | Gets the AI models (for Knowledge and for `mesh-create`), asking for each | same (`tools/download_*_model*.py`) |
| 4 | Asks for the administrator password (`ADMIN_USERS` in `.env`) and the LLM server, saves them, and checks that the parts load | `tools/configure_locohane.py` |

- Before getting anything, it shows the name, maker, source and size and asks for consent.
- The LLM server is saved in the same place as the settings dashboard uses (`config_overrides.json` of the `default` instance), so you can change it there later.
- You can run it any number of times; finished parts are skipped. After moving the folder, run it again to rebuild the environment.
- If `python_env.bat` points to another working Python, that environment is used as is (dependencies are not installed).
- The Microsoft Visual C++ runtime that `onnxruntime` needs (`msvcp140.dll` etc.) is placed next to `python.exe`, so it works on PCs that do not have it.
- The folder path can be up to 85 characters (longer paths would exceed the Windows limit inside the packages).

**Installing on a PC without internet access (`make_offline_kit.bat`)**

1. On a connected PC (only Windows is needed), run `make_offline_kit.bat` in the folder extracted from the GitHub ZIP.
   The app, Python, the wheels of the dependencies and the AI models are collected into `dist/Locohane-<version>-offline/` (about 1.2 GB).
   You can choose whether to include each AI model (`--no-models` leaves them out without asking). A kit for an update does not need them.
2. Scan it with antivirus software and copy the folder to a short path on the offline PC (it cannot be used from a USB drive or a network folder).
3. Run `Locohane_Agent/setup.bat` there. It checks by SHA-256 that nothing broke while copying, and sets up without any communication.

The contents (names, versions, licenses, sources) are listed in `offline/CONTENTS.md`. Only the items in `APP_ITEMS` of `tools/make_offline_kit.py` are packed;
data of this PC such as `.env`, conversations and connections, and the evaluation cases, are not. The inference server and the LLM are not included either.
To replace an older version, rename the old `Locohane_Agent`, put the new one in the same place, and run `setup.bat`; it takes over `.env`, the AI models, the items changed in `config.ini`, and `header.md`, `tab_title.md` and `welcome.md` from the folder you choose (folders next to it are listed whatever their names; any other path can be entered).
Changed items are found by comparing with the original settings that `setup.bat` recorded on its first run (`runtime/defaults/<version>/`); without that record you choose from a list. The result is written to `runtime/take_over.txt`; see `tools/_take_over.py`
(conversations, settings and knowledge stay in `Locohane_Agent-Settings` next to it).

The steps below are for setting things up by hand with your own Python.

The Python virtual environment used by the project is specified in **just one place**, `PYTHON_DIR` in
`python_env.bat` at the project root. First copy `python_env.bat.example` to `python_env.bat` and rewrite
it to your actual environment (`python_env.bat` holds this machine's path, so it is not tracked by git. If it is
missing, `admin.bat`, `app.bat` and `mcp_server.bat` stop and tell you to copy it).
To debug in VS Code, likewise copy `.vscode/launch.json.example` to `.vscode/launch.json` and fix the `python` path.

```bat
set PYTHON_DIR=C:\work\venv_locohane
```

| Variable | Value to set |
|---|---|
| `PYTHON_DIR` | The directory of the Python virtual environment that runs Locohane. `admin.bat`, `app.bat` and `mcp_server.bat` (started from `.mcp.json`) `call` this file. **Each instance started from the admin tool is also started with the same Python (`sys.executable`)** (see `admin/supervisor.py`), and if `[scripts].python` in `config.ini` is empty (default), `run_script`/`execute_python_code` also use this Python |

`python_env.bat` also sets `PYTHONUTF8=1`, so that standard I/O and the default of `open()` are UTF-8 even on non-Japanese Windows (e.g. English Windows).

Next, install the dependencies into that environment (run in Command Prompt).

```cmd
call python_env.bat
python -m pip install -r requirements.txt
```

Python 3.11 and 3.12 (both 64-bit) are supported. The last 3.12 release with an official Windows installer is 3.12.10.

**Moving only the dependencies by hand to a PC without internet access**

Build the wheels of all dependencies on a PC with internet access, then move the folder. Both PCs must use
**the same Python minor version (3.11 or 3.12) on 64-bit Windows**.

1. On the PC with internet access, run this in the project root:

   ```cmd
   call python_env.bat
   python -m pip wheel -r requirements.txt -w wheels
   ```

2. Copy the `wheels` folder to the project root on the offline PC and run:

   ```cmd
   call python_env.bat
   python -m pip install --no-index --find-links wheels -r requirements.txt
   ```

Do not use `pip download`. `win_unicode_console`, which oletools needs, is published on PyPI only as source (a zip).
With `--only-binary=:all:` the dependencies cannot be resolved; without it the zip is saved as is, and the offline PC
fails because it cannot get the setuptools needed to build it. `pip wheel` converts it to a wheel as well.

### 2. Examples of starting the inference server (llama.cpp / vLLM)

The LLM endpoint can be anything OpenAI-compatible, but matching `provider` (`llama_cpp`/`vllm`/unspecified =
`openai_compatible`) in `[llm] main_url`/`sub_url` of `config.ini` to the actual server type
automatically adjusts the names and whether to send extension parameters
(`repeat_penalty`/`dry_*`/`reasoning_budget`, etc.) to each server's dialect (`src/llm/dialect.py`).

**llama-server (llama.cpp)**

Exposes an OpenAI-compatible endpoint at `http://localhost:8080/v1`:

```bash
llama-server --model C:\path\to\model.gguf --alias local-model --host 127.0.0.1 --port 8080 -c 8192
```

- `--alias` is the model name. Match it to `model` in `[llm] main_url` of `config.ini`.
- Sampling defaults (`top_p`/`top_k`/`repeat_penalty`/`frequency_penalty`/`presence_penalty`/`max_tokens`) can also be specified
  with startup CLI options such as `--repeat-penalty`, but values specified on the `[llm]` side of `config.ini`
  take precedence per request (llama-server's startup defaults are used only for unspecified = empty items).

#### PC specs and recommended model settings

A guide to PC specs for running Locohane and the models that suit them (the GPU used in development is an RTX 5060 Ti 16GB).
The 35B-A3B models are unsloth's GGUF files.

| Configuration | RAM | VRAM (dedicated GPU memory) | Inference server | Model |
|------|-----|-------------------------|--------------|--------|
| Minimum | 32GB | 16GB | llama.cpp | Qwen3.6-35B-A3B-UD-IQ2_XXS |
| Recommended | 48GB | 16GB | llama.cpp | Qwen4-35B-A3B-UD-IQ3_XXS |
| Recommended | 64GB | 8GB | llama.cpp | Qwen4-35B-A3B-UD-IQ3_XXS |
| Recommended (with knowledge search) | 64GB | 16GB | Strata | Qwen4-35B-A3B-UD-IQ3_XXS |
| Recommended (for Qwen3.8-Flash-Next) | 96GB | 16GB | Strata | Qwen3.8-Flash-Next |

In the two configurations that use Strata, you can also run the embedding model Nemotron-3.5-Embed-1B-Q8_0 (with its mmproj)
on llama-server, entirely on the CPU. This gives you high-accuracy knowledge search with vision support (document pages are also searched as images).
With 96GB of RAM, there is also ample room to work with CAD models in the 3D viewer.

```cmd
llama-server.exe --port 12440 --model D:\models\Nemotron-3.5-Embed-1B-Q8_0.gguf --mmproj D:\models\mmproj-Nemotron-3.5-Embed-1B-BF16.gguf --alias nemotron-3.5-embed-1b --embedding --pooling mean --device none --n-gpu-layers 0 --parallel 4 --kv-unified --ctx-size 8192 --batch-size 8192 --ubatch-size 8192
```

- `--device none --n-gpu-layers 0` avoids the GPU and leaves the VRAM to the chat model.
- For the `config.ini` settings, see "Preparing and configuring the embedding server" and "Ingesting pages as images (image_input)" under "Vector DB".

The recommended settings for running Qwen3.6-35B-A3B-UD-IQ2_XXS (the minimum configuration) on llama.cpp are below. For Qwen4-35B-A3B-UD-IQ3_XXS,
change `--model` and `--mmproj` to the Qwen4 files (for a split GGUF, give the `-00001-of-` file).

```
  --port 8080
  --model .\llama_cpp\models\unsloth\Qwen3.6-35B-A3B-GGUF\Qwen3.6-35B-A3B-UD-IQ2_XXS.gguf
  --mmproj .\llama_cpp\models\unsloth\Qwen3.6-35B-A3B-GGUF\mmproj-F16.gguf
  --n-cpu-moe 99
  --n-gpu-layers 99
  --threads 10
  --threads-batch 10
  --threads-http 4
  --models-max 1
  --parallel 1
  --batch-size 2048
  --ubatch-size 2048
  --ctx-size 128000
  --temp 1.0
  --top-p 0.95
  --top-k 20
  --min-p 0.0
  --presence-penalty 0
  --repeat-penalty 1.0
  --cache-type-k q8_0
  --cache-type-v q8_0
  --cache-reuse 256
  --cache-ram 8192
  --flash-attn on
  --jinja
  --load-mode none
  --reasoning-budget 4096
  --reasoning-budget-message "**Excuse me!** You have a limited reasoning budget. Prioritize the key steps and stop reasoning once you have enough evidence to answer."
  --chat-template-kwargs {"preserve_thinking": true, "reasoning_effort": "low"}
```

- `--n-cpu-moe 99` keeps all MoE experts on the CPU side (RAM) and `--n-gpu-layers 99` puts the remaining layers on the GPU.
  It runs with little VRAM, at the cost of using more RAM.
- `--mmproj` is for image, video and audio input. You can remove it if you do not use them.
- To let the model read videos (`analyze_media`), you need a llama-server build that supports video, plus `ffmpeg` and `ffprobe` (in PATH or given with `--video-ffmpeg-dir`).
  It can read wav, mp3 and flac audio. The supported inputs are listed in `architecture.input_modalities` of `/v1/models`.
- `--parallel 1` handles one request at a time. Requests from the main agent and sub-agents, or from several users,
  wait their turn.
- Adjust `--threads`/`--threads-batch` to the number of CPU cores.
- Adjust the `--model`/`--mmproj` paths to where you put the model files.
- When writing the `--chat-template-kwargs` JSON in Command Prompt (`.bat`), wrap the whole value in `"` and escape the inner `"` as `\"`
  (e.g. `--chat-template-kwargs "{\"preserve_thinking\": true, \"reasoning_effort\": \"low\"}"`).
- Sampling and thinking values set on the `[llm]` side of `config.ini` or with the toolbar's "reasoning depth" take precedence
  per request (the values above become the defaults for unspecified items).

**vLLM**

Exposes an OpenAI-compatible endpoint at `http://localhost:8000/v1`:

```bash
vllm serve /path/to/model --served-model-name local-model --host 127.0.0.1 --port 8000
```

- `--served-model-name` is the model name. Match it to `model` in `[llm] main_url` of `config.ini`.
- To use thinking (`<think>` block) models, you need to specify `--reasoning-parser`
  (e.g. `deepseek_r1`) at startup (unlike llama-server, vLLM cannot switch
  `reasoning_format` per request).
- `dry_*` (the DRY sampler), `reasoning_format` and `reasoning_budget_message` are
  not sent to vLLM (`src/llm/dialect.py` excludes them automatically).

The endpoints and model names can be switched in `config.ini` (or with the environment variables `LLM_MAIN_URL` / `LLM_SUB_URL`).
For either server, the endpoints and extension parameters can be changed after startup from the UI of the settings dashboard
(admin tool) (see the "Settings dashboard (admin tool)" section).

> **⚠️ Model licenses for commercial use**
> llama.cpp and vLLM themselves are both under MIT-based licenses, but **the licenses of the models you run
> differ per model** (they are not included in the base code).
> Always check them for commercial use.
> - Qwen2.5 family / Mistral family -> Apache 2.0 (commercial use OK, recommended)
> - Llama family -> Meta Llama Community License (commercial use OK but with its own restrictions, such as the 700 million MAU clause)
> - Gemma family -> its own Gemma Terms of Use
> When in doubt, choosing an Apache 2.0 model (Qwen2.5, etc.) is safe.

### 3. The minimum settings for environment-dependent paths

After starting the inference server (llama-server/vLLM), set the paths that always need to match
the actual values of your environment. When using the settings dashboard (admin tool),
**the LLM endpoints (`[llm] main_url`/`sub_url`) can be set from the UI after signing in**,
so there is no need to edit `config.ini` directly before starting. The Python environment was already specified in
`python_env.bat` in step 1, so the only files you need to prepare as text beforehand are the following 2.

**`.env` (the admin tool's sign-in information)**

| Key | Value to set |
|---|---|
| `ADMIN_USERS` | Pairs of username/password for signing in to the admin tool. Copy `.env.example` to create `.env` and set it (if not set, the admin tool refuses to start) |

**`admin.bat` (the admin tool's own startup settings)**

| Variable | Value to set |
|---|---|
| `ADMIN_HOST` / `ADMIN_PORT` | The host and port the admin tool itself listens on (default equivalent to `127.0.0.1:8001`). Change only if the port conflicts with something else |

With this, you can start `admin.bat`, and after signing in, go to "Instances" -> "Settings" of the target instance -> the `config.ini` tab
on the dashboard, search for `main_url`/`sub_url`, set and save them, and restart the instance
to apply them (details in the "Settings dashboard (admin tool)" section).
If you want only `run_script`/`execute_python_code` to run with another Python,
specify `[scripts].python` on the same screen (if empty, the environment of `python_env.bat`).

**The execution environment for developing and testing this project with Claude Code / Qwen Code (not needed to run the app)**

Machine-specific paths are not written in `CLAUDE.md`/`QWEN.md` (they are committed to the public repository) but only in
`python_env.bat`, which is not tracked by git. Skills and verification commands use `<PYTHON_DIR>\Scripts\python.exe`.

| Variable (`python_env.bat`) | Value to set |
|---|---|
| `PYTHON_DIR` | Same as step 1. Development and testing use the same virtual environment |
| `NODE_DIR` | Only when building or testing `frontend/` (which has package.json), the Node.js directory. If empty, it is not added to PATH (`public/build` is shipped prebuilt, so it is usually unnecessary) |

**When setting it directly with a text editor without the admin tool**

If you rewrite `[llm] main_url`/`sub_url` in `config.ini` directly (the Python environment was specified in
`python_env.bat` in step 1), you can start it standalone with
`app.bat` without the admin tool (for the meaning of each item, see "Settings reference
(config.ini)" below).

### 4. Starting the app

```cmd
admin.bat
```

The admin tool (settings dashboard) starts and automatically starts the `default` instance
(Locohane itself). For details, see the "Settings dashboard
(admin tool)" section.

To run it standalone with hot reloading during development, use one of the following.

```cmd
rem Method A: start it directly (after loading the environment of python_env.bat)
cd C:\work\Locohane_Agent
call python_env.bat
python -m src.ui app.py -w

rem Method B: app.bat (follows the host/port of instances/default/instance.json)
app.bat
```

Open it in a browser and send, for example, "summarize the contents of this Excel file";
`read_skill` (reading the body of excel-read) -> `run_script` (running `read_excel.py`) are
**visualized as steps**, and the result is streamed.

### 5. Listening over HTTPS (optional)

When you want to encrypt communication, e.g. when using it from other devices or smartphones on the LAN,
specify both the paths of the server certificate and the private key (both in PEM format) in `[admin]` of
`config.ini` (the environment variables `SSL_CERTFILE` / `SSL_KEYFILE` also work).

```ini
[admin]
ssl_certfile = ./certs/server.crt
ssl_keyfile = ./certs/server.key
```

- The admin tool (uvicorn's `ssl_certfile`/`ssl_keyfile`) and the main instances started from the admin tool and
  `app.bat` (`--ssl-cert`/`--ssl-key` of `python -m src.ui`)
  listen over HTTPS with the same certificate (it cannot be switched per instance).
  The URL becomes `https://<host>:<port>`, and HTTP can no longer connect.
- Specifying only one, or a missing file, makes startup refuse
  (it does not silently fall back to HTTP). The check is `resolve_ssl_files()` in `src/config.py`.
- The admin tool's session cookie gets the `Secure` attribute with HTTPS.
- After changing it, restart `admin.bat` (or `app.bat`). Restarting instances from the admin screen alone
  does not make the admin tool itself HTTPS.

Ideally use a certificate issued by your internal CA if you have one. Example of making a self-signed certificate
for testing (the openssl bundled with Git for Windows. Include the host names and IP addresses used to connect
in `subjectAltName`):

```cmd
openssl req -x509 -newkey rsa:2048 -nodes -days 365 ^
  -keyout certs\server.key -out certs\server.crt -subj "/CN=locohane" ^
  -addext "subjectAltName=DNS:localhost,IP:127.0.0.1,IP:192.168.1.10"
```

A self-signed certificate makes the browser show a warning, so register the certificate as trusted
on the devices that use it ("Add to Home Screen" on smartphones may not work correctly with an untrusted certificate either).
Do not commit the private key to the repository (`certs/` at the project root is in `.gitignore`).

---

## Development environment

An example of the environment actually used to develop and verify this project.

### Coding agent tools

| Tool | Details |
|--------|------|
| ClaudeCode | Claude Pro Plan |
| QwenCode | Strata (local) + Qwen4-35B-A3B-UD-IQ3_XXS |

### OS / hardware

- OS: Windows 11
- CPU: Intel(R) Core(TM) Ultra 5 225 (10 cores / 10 logical processors, base 3.30GHz)
- Memory: 96GB
- GPU: NVIDIA GeForce RTX 5060 Ti (dedicated GPU memory 16.0GB)

### Example llama-server startup command

The arguments previously used to run Qwen3.6-35B-A3B on `llama-server` with the GPU above.

```
  --model .\models\unsloth\Qwen3.6-35B-A3B-GGUF\Qwen3.6-35B-A3B-UD-Q4_K_M.gguf
  --mmproj .\models\unsloth\Qwen3.6-35B-A3B-GGUF\mmproj-F16.gguf
  --n-cpu-moe 25
  --n-gpu-layers 99
  --threads 10
  --threads-batch 10
  --threads-http 4
  --models-max 1
  --parallel 2
  --batch-size 4096
  --ubatch-size 2048
  --ctx-size 256000
  --n-predict 32000
  --temp 0.6
  --top-p 0.95
  --top-k 20
  --min-p 0.0
  --presence-penalty 0
  --repeat-penalty 1.0
  --cache-reuse 256
  --cache-ram -1
  --swa-full
  --cache-type-k q8_0
  --cache-type-v q8_0
  --flash-attn on
  --jinja
  --no-mmap
  --mlock
  --reasoning-format deepseek
  --reasoning-budget 8192
  --reasoning-budget-message "**Wait, I am overthinking this. I should answer now.**"
```

- `n-cpu-moe`/`n-gpu-layers` are MoE offload settings adjusted to fit within the GPU's dedicated memory (16GB).
- `ctx-size`/`cache-type-k`/`cache-type-v` are values balancing the context length and KV cache quantization.

---

## Bundled skills

The SKILL.md files, references and script messages of the bundled skills are written in English (the LLM answers in the user's language).

| Skill | Location | Type | Details |
|--------|----------|------|------|
| `skill-creator` | `skills/` | Runs scripts | Meta-skill for creating your own draft skills (a short first version with SKILL.md only), making improvements of existing skills, writing their bodies and checking their content. Evaluation and growing are done in the Skill Lab. Does not rewrite official skills (see "Draft skills (per user) and promotion" below). |
| `pdf-tools` | `skills/` | Runs scripts | Extracting text from PDFs, rendering pages as images (visually grasping layout/figures/scanned content), generating PDFs (Japanese supported). |
| `docx-read` | `skills/` | Runs scripts | docx read-only (getting paragraphs, tables, document properties, whether there are Track Changes and images). |
| `docx-create` | `skills/` | Runs scripts | Generating new docx (headings/paragraphs/bullets/tables/images/page setup/header and footer, etc.). |
| `docx-edit` | `skills/` | Runs scripts | Editing existing docx (find/replace, inserting and resizing images, adding/accepting/rejecting Track Changes. Cropping images is not supported). |
| `docx-render` | `skills/` | Runs scripts | Rendering Word document pages as images (visually grasping layout, tables, image placement and emphasis). |
| `excel-read` | `skills/` | Runs scripts | xlsx/xls/xlsm read-only (sheet list, cell data, whether there are images). |
| `excel-edit` | `skills/` | Runs code | Creating/editing xlsx/xlsm by writing openpyxl code with `execute_python_code` and importing the helper `xlkit` (header, borders, banding, alignment by value type, total row, column widths, wrapping, merging group columns; charts and their style; the font name and row heights set on save, backup and checks). Added images, conditional formatting and data validation are plain openpyxl too (cropping images is not supported). |
| `excel-recalc` | `skills/` | Runs scripts | Recalculating formulas of xlsx/xlsm/xls, detecting error cells. |
| `excel-vba-read` | `skills/` | Runs scripts | Reading VBA macro code of xlsm/xls only. |
| `excel-vba-edit` | `skills/` | Runs scripts | Adding/overwriting/deleting and running VBA macro code of xlsm. |
| `excel-render` | `skills/` | Runs scripts | Rendering Excel sheets as images (visually grasping borders, formatting, charts and layout). |
| `pptx-read` | `skills/` | Runs scripts | pptx read-only (extracting slide titles, body text, tables and speaker notes). |
| `pptx-create` | `skills/` | Runs scripts | Generating new pptx (16:9 template method). |
| `pptx-inspect` | `skills/` | Runs scripts | Reading the structure of existing pptx templates only (finding `shape_index` before `pptx-edit`). |
| `pptx-edit` | `skills/` | Runs scripts | Partially editing existing pptx templates (replacing, duplicating, deleting and reordering while keeping the design, adding new images/charts, cropping images). |
| `image-measure` | `skills/` | Runs scripts | Measures dimensions from images (photos, screenshots, etc.) or a video, whose sharpest frames are picked along the camera movement: box or wedge shapes (3 or more images), distances between any points of any shape (3 or more), and lengths on a flat surface with a reference of known size (1 image). For boxes it also measures details on a face (logo, window, recess) and can show the face from the front with a mm grid. It also looks for a narrower base, slopes around a recess, the depth of the recess (an estimate), and the position and size of a plug or cable on a side. When the real width becomes known later, the result is only rescaled. Images in which the object is too small or blurred are not used; if too few are left, it stops at once and says how to take new ones. The LLM is only asked, several times, where points are; the dimensions are calculated to fit all the images (uses the same `[llm]` endpoint as the chat; the model must accept images). |
| `cad-create` | `skills/` | Runs scripts | Creates STEP/STL from a dimensions JSON (from `image-measure` or written by hand). Can add the plug and cable found in the images (`--with-cable`). A model from measured images is then compared with them by `image-model-check`, and pass or fail is returned too (`--model-only` only makes the model). It refuses measurements that do not fit the images, were edited by hand, or are of another chat's images. |
| `mesh-create` | `skills/` | Runs scripts | Makes a colored mesh (STL) of an object of any shape from photos (4 or more) or a video with one command. The LLM only gives the box around the object; the cameras, the cutout and the shape come from small vision models on the CPU (Depth Anything 3 Base, SAM 2.1 small) and calculation. Photos that do not fit are left out, and the model is compared with the photos (pass or fail, overlaid images, and what was not checked). One known length is enough for the real size, and it can be changed later. An administrator downloads the models once with `python tools\download_vision_models.py` (about 310 MB, `models/vision/`; the environment variable `LOCOHANE_MESH_MODEL_DIR` changes the folder). It uses the scripts of `image-measure` to read images and ask the LLM. See `skills/mesh-create/README.md` for how it works |
| `image-model-check` | `skills/` | Runs scripts | Draws a 3D model (STEP/STL, made in any way) with the direction, color and light of each image, and judges pass or fail by the gap to the outline in the image itself (%) by whether the narrower base and the slopes around recesses are there, and by the face, position and width of a plug or cable. It also returns what was compared and what was not. Also saves the photo and the model side by side. Uses the camera positions found by `image-measure` (`measure_box.py`). |
| `pptx-render` | `skills/` | Runs scripts | Rendering PowerPoint slides as images (visually grasping layout, figures, image placement and emphasis). |
| `web-search` | `skills/` | Runs scripts | Web search with the Tavily API. Works only when TAVILY_API_KEY is set in the skill's own `scripts/.env` (no communication by default). |

`.locohane/skills/` is the place for your own skills (merged into the scan of `skills/`, same names take precedence), and currently contains only a `README.md` explaining how to use it.
`.locohane/` is shared by all instances, so skills and sub-agents you want to separate per organization or role go in the instance-only
`instances/<instance name>/skills/` and `agents/` (`[skill_lab] instance_locohane_dir`, scanned with the highest priority).
Things promoted in the admin tool's Skill Lab are placed there.

For detailed procedures and conventions of skill development, see [`skills/SKILLS_README.md`](skills/SKILLS_README.md) (Japanese).

Skills with scripts whose processing time approaches or may exceed `[scripts].timeout` (default 300 seconds)
state that (it may take time to run) in their SKILL.md (Locohane-specific tool names such as `run_script`/`run_script_background`
are not written in SKILL.md bodies; see section 4-0). Whether to use `run_script` or `run_script_background`,
based on whether the script may run long, is decided by the common conversion rules on the LLM side (the
"Conversion rules for SKILL.md call examples" section of `system_prompt/system_prompt.md` and `system_prompt/subagent_common.md`).
`run_script_background` waits automatically until completion
(unless it reaches the safety limit `[scripts].background_inline_wait_max_seconds`) and returns the same final result as `run_script` directly
(progress is notified to the chat automatically for humans, so SKILL.md does not need to instruct polling steps).
Only for very long scripts exceeding the safety limit does guidance with a `job_id` come back, so only in that case
do you need to state how to use `check_script_job`/`stop_script_job` in SKILL.md.

### Draft skills (per user) and promotion

Skills that users (not necessarily skill development experts) create with skill-creator from the chat are placed
not as official skills but as **drafts** in `<username>/<skill name>/` of `[skill_creator] draft_dir` (default `data/<instance name>/skill_drafts/`).
Key points of the design:

- **Drafts start small and grow through evaluation**: skill-creator in the chat writes a short first version with SKILL.md only
  (about 30 lines), and only checks its content with format validation (`validate_skill.py`) and a re-read. It does not run
  an evaluation loop with the local LLM. A detailed first version is hard to cut down later and tends to keep unused scripts
  and long notes, so repeated evaluation and growing ("fix only what failed, add a script only when needed") happen in the Skill Lab.
  The template (`scaffold_skill.py`) does not create `references/`, and creates `scripts/` only with `--with-script`.
  When a new draft has a long body, scripts or references/, `validate_skill.py` reports it in `warnings` (not used for pass/fail).

- **Structurally preventing them from leaking into production**: making `draft_dir` the same as, or nested with, the startup skill scan targets (`skills_dir`, `agents_dir`,
  `project_locohane_dir`) causes an error at startup (`_validate_skill_draft_dir` in `src/config.py`).
  What skill-creator can write to, limited to runs of skill-creator itself under `skills/`, is only your own draft folder
  (`_skill_creator_draft_roots` in `src/tools/_subprocess_env.py`). To fix an official skill,
  make a draft of the improvement with `fork_skill.py`, which records the original hash.
- **Usable only in the creator's conversations**: per session, drafts are added as `username/skill name`
  to the skill list of the system prompt and the choices of `read_skill` (`_apply_session_draft_skills` in `app.py`,
  `src/tools/session_tools.py`). Creating or deleting a draft or changing its description takes effect from the next message
  (`on_message` in `app.py` compares the state of drafts with the previous time on every message and rebuilds the graph if it changed).
  Users are identified by the signed-in username turned into a folder name (`draft_owner_name()` in `src/skill_drafts.py`;
  in addition to the same replacement as conversation logs, it lowercases, removes trailing dots/spaces and avoids `..` and reserved device names),
  so note that with authentication disabled, everyone shares the same `anonymous` drafts.
- **Other users' drafts are handled in 4 levels** (`[skill_creator] other_users_drafts`): `hidden` (default; not listed,
  and cannot be read from Read/Glob/Grep/execute_python_code etc.) / `listed` (only listed) / `readable` (up to reading) /
  `full` (up to running, writing and evaluating). The decision is centralized in `src/skill_drafts.py` and called from each place:
  `_safe_path`, path resolution of the `Read` family, Grep's recursive search, and the write guard of Python execution (a root where reading and listing are also forbidden,
  and a root where writing is forbidden even if the working directory contains `draft_dir`).
- **Drafts can be used directly without approval**: the scripts of drafts and of skill-creator itself
  can be run directly from the main agent without plan approval, regardless of the `[plan] plan_approval_exempt_scripts` and `[main_agent_tool_guard]` settings
  (because creators cannot edit config.ini). It is decided by the actual location of the script, not by name,
  so impersonating a skill of the same name does not get the exemption. The write destination is limited to the working directory as usual.
  With `[main_agent_tool_guard]` enabled, the `run_script`/`run_script_background` given to the main agent are
  copies whose `skill_name` is constrained to the choices of skills that can be run directly (registered in allow_entries, skill-creator, runnable drafts)
  (preventing round trips of trying uncallable skills and being refused).
- **Evaluation layers the draft on top of the production setup**: `run_isolated_eval.py` of skill-creator
  runs `evals/run_all.py --cases-dir <draft>/evals --skill-overlay <draft>`. It keeps the production skill setup, including the company's own
  `project_locohane_dir`, and layers only the draft on top with the highest priority.
  The scripts of the layered skill are evaluated with plan approval and `[main_agent_tool_guard]` exempted, the same as what is registered at promotion
  (aligning the behavior tried in conversation, the behavior evaluated and the behavior after promotion). `--repeat N` makes it a skill stabilization tryout.
- **A fix resets the pass count to 0**: a tryout fixes the draft and cases at the start in a temporary folder, evaluates all runs,
  and leaves the hash of that content in `tryout.json` (`evals/skill_tree.py`). Fixing the draft in even one place empties
  the tryout records in `_draft_meta.json`, and at promotion, tryout results whose hash does not match cannot be used.
- **Making it official is done by skill developers in the admin tool's Skill Lab** (see "Skill Lab" in "Settings dashboard" below).
  The developer imports the draft into a research theme (working on a copy made at import time, so the creator can keep editing),
  prepares the spec and cases, lets the lab's AI fix defects by itself, and makes it pass every run of the tryout (`[skill_lab] tryout_repeats` times, default 10; can be changed per theme).
  Humans check, make light manual fixes, and approve/reject. On approval, it is promoted to the location dedicated to the instance that created the draft
  (`[skill_lab] instance_locohane_dir`, default `instances/<instance name>/skills/`), and the original draft
  moves together with `_workspace` to `[skill_creator] archive_dir` (default `data/<instance name>/skill_drafts_archive/`).
  When sent back, the reason appears in the creator's skill-creator (`returned_reason` of `list_drafts.py`) (fixes made in the lab can also be copied to the draft).
- **The promotion destination is only the instance-only location**: it is not placed in the bundled `skills/`/`agents/` or the
  `project_locohane_dir` shared by all instances (`.locohane/`, etc.), to prevent it from mixing into other instances separated per organization or role.
  Improved versions of bundled/shared skills are also placed in the dedicated location with the same name, replacing them only in that instance (the original files and other instances do not change).
  The exemption settings of skills with scripts (`[plan] plan_approval_exempt_scripts`, `[main_agent_tool_guard] allow_entries`) are also
  registered only in that instance's `config_overrides.json` (with the same validation, backup and change history as the admin tool).
  Promoted skills and settings take effect after a restart.
- **Deleting a draft**: "Delete" in "User drafts (this instance)" of the Skill Lab on the settings dashboard
  (`POST /api/instances/<name>/skill-lab/drafts/delete`). The draft is not erased but moved with its `_workspace` to
  `[skill_creator] archive_dir/<user>/<skill name>_<date>/` with `status: deleted` in `_draft_meta.json` (it can be put back by
  hand). A draft imported into a research theme cannot be deleted (returning would lose its destination; delete the theme
  first). It is recorded in the change history as `skill_lab_draft_delete`.
- **Claude Code's promote-skill is also kept**: a route for judging and promoting one draft as is. The promotion destination, archiving and
  settings registration follow the same rules as the lab (`promote_helper.py install` places it only in the `--instance`'s dedicated location). Both record to `evals/promotion_log.md`.

### How to add a new skill

Just create `skills/<name>/SKILL.md` (`<name>` is the folder name = the `name` in the frontmatter).
If you do not want to touch the built-in set, you may put it in `.locohane/skills/<name>/SKILL.md`
(merged into the scan of `skills/`; if there is a skill with the same name, the `.locohane/skills` side takes precedence).
A minimal SKILL.md:

```markdown
---
name: my-skill
description: Write concretely what the skill does and when to use it.
---

# my-skill

Write the procedure here. Add scripts/ references/ assets/ if needed.
```

When writing examples in the body that call scripts under `scripts/`, write them not in Locohane's own
`run_script` JSON argument form but in the command line form `python <script>.py <args...>`
(details in section 4-0 of [`skills/SKILLS_README.md`](skills/SKILLS_README.md)).
The conversion into actual `run_script` calls is done by the common instructions on the LLM side.

Restarting the app discovers it automatically in the startup scan (no dynamic reloading).

---

## MCP server connections

Complying with Anthropic's official Model Context Protocol ([specification](https://modelcontextprotocol.io/specification)),
external MCP servers (stdio transport only) can be used dynamically as LLM tools.
The implementation is `src/mcp_client.py` (uses the official Python SDK, PyPI: `mcp`, directly).

- **Settings file**: `.locohane/settings.json` at the project root (not tracked by git because it contains this machine's paths;
  if it does not exist, copy `.locohane/settings.json.example` to create it. Without the file, MCP connections are simply skipped and startup continues).
  Modeled on the `mcpServers` settings format of Claude Code / Qwen Code.
  ```jsonc
  {
    "mcpServers": {
      "my-server": {
        "command": "npx",
        "args": ["-y", "@some/mcp-server"],
        "env": { "API_KEY": "${MY_SERVER_API_KEY}" },
        "cwd": null,
        "disabled": false
      }
    },
    "mcp": {
      "enabled": true,
      "connectTimeoutSeconds": 15,
      "callTimeoutSeconds": 60
    }
  }
  ```
  The top-level `"mcp"` block is optional and overrides the `[mcp]` section (defaults) of `config.ini`.
  Writing `${ENV_VAR_NAME}` in values of `env` expands it from `os.environ` at connection time.
  **`.locohane/settings.json` is not tracked by git, but it can still be seen in backups or when shared, so do not write secrets such as API keys directly;
  always refer to them in this `${ENV_VAR_NAME}` form.**
  If there are unresolved environment variables, only that server's connection is skipped (warning log).
- **How it connects**: at app startup (`@cl.on_app_startup`) it connects automatically to all entries in `mcpServers`.
  There is no feature to add them from the screen each time.
- **Which AI uses it (`scope`)**: each server can choose the AI that gets its tools with `"scope"`. Omitted or `"main"` = tools of the
  main AI (and sub-agents); `"cad_viewer"` = tools only of the AI in the right panel of the 3D viewer, hidden from the main AI (for
  MCP servers that connect to a CAD system and are used together with the viewer; `get_cad_viewer_mcp_tools` in `src/tools/registry.py`).
  The viewer AI calls them like Read and sees the result in the next round. A server with any other value is skipped as invalid.
  The "Used by" column of "MCP server connections" on the Monitor screen shows it.
- **Tool naming rule**: to avoid collisions, tools are exposed to the LLM as `mcp__<server name>__<tool name>`
  (normalized to 64 characters or fewer).
- **Behavior on errors**: connection failures and timeouts to individual servers only log a warning
  for that server and skip it; startup of the whole app continues. Failures of tool calls themselves
  are also returned as strings in the form `"Error: ..."` without raising exceptions.
- **Checking the connection status**: "MCP server connections" on an instance's "Monitor" screen in the settings
  dashboard shows, for each server, its state (connected / connecting / failed to connect / disconnected / skipped),
  the number of tools (hover to see their names), when it connected, the number of calls and failures, the last call,
  and any error. The instance cards in the instance list show an "MCP connected: connected / total" tile only when
  servers are configured, and name any server that failed to connect, disconnected, has an invalid definition or a
  missing environment variable, with the tile border in the warning color (servers with `disabled: true` are not counted).
  The app collects the status with `get_mcp_status()` in `src/mcp_client.py` and writes it to `runtime_status.json`,
  which the admin tool reads (the app and the admin tool do not talk to each other directly).
- **Known limitations**: there is no automatic reconnection if the server process crashes after connecting
  (when the next tool call detects the lost connection, the screen above shows "disconnected"; restart the instance to fix it).
  Only text blocks are extracted from responses (resources such as images are not supported).
- **Relationship with `[main_agent_tool_guard]`**: the names of MCP dynamic tools are only known at run time
  and cannot be registered in `allow_entries` in advance, so with the default `mode=all`
  they cannot be called from the main agent at all. To always allow them without registering in advance,
  use `mode=tools_skills_only` (for details see the comments in `config.ini`).

**MCP server connections are implemented but have not been tested, so there is no guarantee that they work properly.**

### The opposite direction: the side that distributes Locohane's skills (server)

The above is about Locohane as the side that **uses** the tools of external MCP servers (client).
Conversely, the implementation of the side (server) that distributes the SKILL.md files accumulated in Locohane's `skills/`
so that external MCP clients such as Claude Code / Claude Desktop can discover, get and **run** them
is in the `mcp_server/` package, and this side has been verified to work. The settings file is
`.mcp.json` at the project root (`command`/`args` contain full paths on this machine,
so it is not tracked by git; copy `.mcp.json.example` and fix the path to `mcp_server.bat`). For the detailed mechanism and client connection steps, see
[`mcp_server/MCP_README.md`](mcp_server/MCP_README.md).

---

## Persistent memory (memory across threads)

Equivalent to Claude Code's memory feature. Facts you want to carry over even when the conversation (thread) changes are saved
as Markdown files with YAML frontmatter under `data/memory/` (changeable with `[paths] memory_dir` in `config.ini`).
The logic is centralized in `src/memory.py`, and the 6 tools in `src/tools/memory_tools.py` (`create_memory`/`update_memory`/`delete_memory`/
`read_memory`/`search_memory`/`list_memories`) expose it as thin wrappers.

- **4 types**: `user` (the user's role and preferences) / `feedback` (corrections and confirmed
  approaches) / `project` (background of ongoing work) / `reference` (where external resources are).
  Each is saved as one file `<name>.md` (see "Per-user memories" below for where).
  Because `name` becomes the file name, it is limited to an ASCII slug (letters, digits, `-`, `_`, up to 64 characters). Write Japanese words in `description`.
  The description and content are written in the conversation's display language (`response_language_directive` in
  `src/i18n.py`; the prompt is in English, so without this English and Japanese get mixed). Existing memories in mixed
  languages can be unified with "Translate with AI" in the settings dashboard.
- **Per-user memories**: a newly saved memory belongs to the login user of the conversation and is placed in
  `data/memory/users/<user>/<type>/<name>.md` (`<user>` is the folder name normalized by the same rule as draft skills;
  with `[auth] enabled = false` everyone is `anonymous`). Memories from before memory became per user,
  `data/memory/<type>/<name>.md`, stay as **common** memories that all users can search, read and update.
  `name` is unique per owner (the same name may exist for yourself, common and other users).
- **Visibility (`visibility`)**: a user's memory has `private` (the owner only) or `shared` (all users can search and read
  it; only the owner can change or delete it) in its frontmatter. How it is decided can be changed in `[memory]` of
  `config.ini` (the "Memory" group of the settings dashboard, per instance). Since the system is meant to run locally
  inside an organization, the default is "only things about the person and their family are private; everything else
  is shared".
  - **The LLM does not choose**: `create_memory` / `update_memory` / `save_glossary_term` have no `visibility`
    argument. Every save and update by the LLM decides it from the per-type visibility and the checks below (an update
    does not keep the current value either, so a memory the LLM saved as `private` follows the settings from its
    next update). A memory a person made private on the settings dashboard gets `visibility_pinned: true` in its
    frontmatter and stays private when the LLM updates it (the list shows "Private (pinned)"; making it shared removes
    the pin). A private memory always records `visibility_pinned`; a private one without the record (saved before the
    pin existed) is treated as pinned, because it cannot be told whether a person chose it. The dashboard's edit form
    sends the visibility only when it was changed (fixing the content alone does not add or remove the pin). Glossary merging never combines a private entry with one others can see. The Memory System section of the system prompt (`{{memory_visibility}}`, built by
    `render_visibility_block` in `src/memory.py`) tells which types are private or shared, and gives the criteria
    (`shared_criteria` / `private_criteria`) as criteria for which type to save as (content to keep private is saved as a
    `private` type, `user` by default; with no `private` type it is given as "do not save these"). The criteria can be in
    any language and span several lines. "Polish with AI" on the settings screen has the LLM turn a draft into a bullet
    list in the dashboard's display language (`polish-criteria` in `admin/memories.py`; it uses the "LLM used for
    answers" of the admin settings, like "Ask AI", and does not save).
  - **Visibility per type** (`<type>_visibility`): a `private` type is always `private` (by default only `user`), a
    `shared` type is `shared` (`private` if it matches a check below).
  - **Checks that force `private`** (`force_private_checks`): if a check that is turned on matches the description,
    content or source file paths, the memory is saved as `private` regardless of the type setting. Choose from `email`,
    `phone`, `card_id` (card/ID numbers), `credential` (words such as password, bank account number, My Number),
    `confidential_label` (labels such as "confidential") and `personal_path` (personal folder paths such as
    `C:\Users\<name>\`) (`_SENSITIVE_PATTERNS` in `src/memory.py`). By default only `card_id` and `credential`.
  - **Types exempt from the checks** (`force_private_exempt_types`, default `glossary`): the visibility of these types
    follows `<type>_visibility` only. Definitions of company terms often contain words such as "password" or "API key"
    and example numbers; before, the checks made terms `private` even with `glossary_visibility = shared`, and changing
    them to shared on the settings dashboard was reverted.
  - **Chosen by a person on the settings dashboard**: editing and bulk changes in the Memories screen use the visibility
    the person chose (a `private` type or a memory matching a check stays `private`, and the message after saving tells
    why). When the AI updates that memory next, its visibility follows the settings again.
  - `load_config()` registers the rules per `memory_dir` (`memory.set_policy`), so the tools, the index and edits on the
    settings dashboard use the same rules. Changes apply after the instance restarts (edits on the settings dashboard use
    them right after saving). The `visibility` of memories already
    saved is not rewritten, but `shared` memories of a type set to `private`, or matching a check that is turned on, are
    no longer shown to other users.
  - A user's memory without a valid `visibility` is treated as `private`. The log (`create_memory: ... visibility=...
    (requested=...)`) shows both the value the LLM asked for (`None` if omitted) and the value actually saved.
- **Search and priority**: `search_memory`/`list_memories`/the index list your own memories, then common ones, then other
  users' `shared` ones (marked `(mine, ...)`, `(common)`, `(user: <user>)`). Other users' `private` memories are never
  passed to the LLM (removed mechanically by `is_visible_to` in `src/memory.py`, not left to the LLM's judgment).
  Even `shared` ones are hidden from other users if their current content has signs of personal or confidential details
  (in case they were edited by hand after saving). `read_memory(name)` reads your own memory when names collide and,
  for another user's memory, adds how to settle a conflict (without ranks, "follow your own"; with ranks, the "user
  ranks" rule below). `update_memory`/`delete_memory`
  only work on your own memory (or else the common one) and refuse other users' memories (even a higher rank cannot
  change another user's memory).
- **User ranks** (`[memory] user_ranks`, `default_rank`): a number (an integer of 0 or more; larger is more senior) so
  that, in an organization, a manager's memories take precedence over their team members'. It can also be set in the rank
  column of the "Users" screen of the settings dashboard, and is saved in `[memory] user_ranks` as `{"username": rank}`
  (unlike passwords it is not secret, so it can be set for users inherited from the project's `.env` too). No restart is needed:
  the app checks the modification time of `config_overrides.json` on every message and reloads only the ranks when it changed
  (`src/live_settings.py`; list order and the `read_memory` notes apply from the next message, the system prompt explanation from the next new conversation). Once a rank is set for anyone, lists and the index are ordered from the highest owner
  rank (within the same rank: your own, then common, then other users'), and each line shows `rank N`. Common memories
  and users not in `user_ranks` have `default_rank` (default 1). The system prompt and the note `read_memory` adds
  (showing the owner's rank and yours) tell the LLM to follow the memory whose owner has the higher rank when memories
  disagree (on equal rank, your own). If `user_ranks` is empty, your own memories take precedence as before and ranks
  are not shown.
- **Author and updater**: a memory's frontmatter records the user who created it (`author`) and the user who last changed
  its body with `update_memory` (`updated_by`), so you can tell who edited a common memory. `read_memory` shows them as
  `Author:` and `Last updated by:` when they differ from the owner. Existing user memories without `author` are treated
  as created by their owner.
- **No opening the files directly**: other users' memory folders (`data/memory/users/<other user>/`) cannot be read
  with `Read`/`Grep`/`Glob`/`execute_python_code` etc. either (`access_error`, `unreadable_dirs` etc. in
  `src/skill_drafts.py`; the same mechanism that hides other users' draft skills).
- **The index `MEMORY.md`**: `data/memory/MEMORY.md` for common memories and `data/memory/users/<user>/MEMORY.md` for each
  user. It is fully rebuilt on every create/update/delete (by design, no differential updates). The index is not put in
  the system prompt (it used to be inserted into `{{memory}}`, but it grew with the number of memories and made opening a
  chat and the first response slow).
- **Automatic search at the start of a conversation** (`[memory] recall_enabled`, default true): for the first message of a
  conversation the harness searches the related memories with its text (`relevant_memories` in `src/memory.py`: overlaps of
  ASCII words and character bigrams of Japanese etc., weighted by rarity (IDF); name and description count double;
  hiragana-only bigrams and English function words are ignored) and puts the result right after the message
  (`src/memory_recall.py`). Even if the LLM forgets to search, the corrections and approaches it remembers are always shown to
  it. It is not done for later messages of the same conversation, additional instructions during work, or when a thread is
  reopened and continued (a conversation that already has history in the checkpoint): the first result is still in the
  conversation, and doing it every time piled up unrelated memories. `recall_mode` chooses how the result goes in:
  - `explore` (default): the candidates (descriptions only) and the request are force-delegated to the explore sub-agent (the
    `dispatch_agent` tool is called as is, so progress display and the concurrency limit are the same as a normal delegation);
    explore reads them with `read_memory` and returns only the points that apply to the request. It goes in as if
    `dispatch_agent(explore)` had been called (the task in the tool_call is a short description; the candidate list does not
    stay in the conversation). No delegation when there are no candidates; if the delegation fails nothing is put in. The
    first answer is slower by the delegation.
  - `direct`: the search result goes in as is, as if `search_memory` had been called (an AIMessage tool_call plus a
    ToolMessage; a "Search memory" step appears in the chat), each hit with `recall_excerpt_chars` (default 300) characters of
    its body (none for memories shown in the system prompt, whose content is already there).

  `recall_max_results` (default 8; 0 turns the search off; the number of candidates with explore). The injected
  messages are not model responses, so the token guards, the thinking level control and the tool call loop guard skip them.
  Evaluations (`evals/run_case.py`) use the same function and mark it as `HarnessMemoryRecall` in the transcript (not counted
  by `tool_called_*`). `search_memory` matches memories containing all
  space-separated words (ignoring full/half width) and, with no exact hit, returns memories with similar words as "close".
- **Review of what to remember at the end of a task** (`[memory] review_enabled`, default true): when a task that used tools
  (at least `review_min_tool_calls` main tool calls; the automatic search is not counted) ends with a final answer and no memory
  was saved or updated during the turn (including by sub-agents; judged by whether the turn's own processing wrote one,
  `start_write_tracking` in `src/memory.py`, so dashboard edits and other conversations do not count), the harness runs a recorder (`src/memory_review.py`, system prompt
  `system_prompt/memory_review.md`). The recorder is a small loop with only the memory tools (`search_memory`/`read_memory`/
  `create_memory`/`update_memory`/`save_glossary_term`); it reads the record of the turn (request, additional instructions,
  summary of tool calls and results, final answer) and the related existing memories, and saves only what is worth keeping
  (updating instead of duplicating). It uses the `[llm] sub_url` endpoints, up to `review_max_iterations` (default 4) calls and
  `review_timeout_seconds` (default 300). It runs as a separate task after the turn's bookkeeping (final answer, chat log,
  snapshot, compaction), so the turn does not stay "generating" (the stop button does not stop it), and posts a system message such as
  "📝 Saved to memory: ...". Its exchange is not added to the conversation history, a failure does not affect the turn, and its
  tokens are added to the conversation total and the monthly usage.
- **Memories shown in the system prompt**: only memories selected on the "Memories" screen of the settings dashboard
  (frontmatter `in_system_prompt: true`) have their content put in `{{memory}}` of the system prompt every time, and the AI
  always follows them (`render_system_prompt_memories` in `src/memory.py`; only for users who can see them; beyond
  `[memory] system_prompt_max_chars` (default 6000 characters) they are only named and read with `read_memory`). The mark is
  kept through AI updates, type changes and copies. It is assembled at the start of each conversation, so changes apply from
  the next conversation. Which memories are marked is looked up in the catalog below (a mark added by hand-editing a file is
  also picked up from the next conversation).
- **Memory catalog** (`_Catalog` in `src/memory.py`): the app keeps every memory as read in its process, and on each use scans the
  folders and re-reads only files whose modification time or size changed (hand edits and deletions show up immediately). The
  catalog is also saved to `data/memory/users/_catalog/catalog.pickle` and used after a restart (if missing or broken, every file
  is read again). It is loaded in the background right after the app starts. This keeps tens of thousands of memories usable: with
  30,000 memories here, loading every memory after a restart takes about 0.4 s (about 10 s when reading every file without the
  catalog), checking the folders on each use about 0.1 s, one automatic search about 0.3 s (about 1.3 s for the first one after a
  restart, which prepares the search; it is done in the background right after startup), and building the system prompt when a
  chat opens about 0.1 s.
- **Memories with source files (`source_files`)**: when recording values, table rows or key points with page numbers
  read from files, pass those files (absolute paths or `@N`) in `source_files` of `create_memory`/`update_memory`.
  The tool records their current sha256 and size in `sources` of the frontmatter (at most 10 files; the body is
  limited to 4000 characters). `read_memory` appends "[Source files]" with the result of checking each file
  (`unchanged` / `CHANGED` / `MISSING`): a different size means changed; with the same size the sha256 is
  computed and compared (the modification time is not used). If all are `unchanged`, the LLM uses the content
  without opening the files again and cites those files as the source, so a value once looked up in the knowledge
  can be answered next time without delegating to explore. If `source_files` is omitted in `update_memory`, the
  recorded `sources` are kept; `[]` removes them. The hash only guarantees that the files have not changed since
  recording, not that the recorded content was read correctly (wrongly recorded content keeps being trusted until
  the file changes; if you notice it, fix or delete that memory file).
- Sub-agents of `dispatch_agent` get memory tools narrowed per kind (`explore` and `verifier` only the reading tools,
  `worker` all 6; `tools:` of `agents/*.md`). Sub-agents also act as the conversation's user.
- **Editing from the settings dashboard**: the "Memory" sub-tab of the instance detail lists, shows, creates, edits
  (description, type, content, visibility) and deletes the memories of all users and the common ones regardless of
  visibility (`admin/memories.py`; edits go through `edit_memory` in `src/memory.py`, which keeps `created` and `sources`
  and rebuilds the index; the visibility rules are the same as above). They can be filtered by owner, type and text (name,
  description, content) and sorted by clicking a column header; the list also shows the first 120 characters of the
  content. To handle many memories, the list is paged (50/100/200/500 per page, 100 by default). The edit, create, copy
  and draft-skill forms open as pop-ups (Esc closes them). The shown
  memories can be selected with checkboxes and deleted together (nothing is deleted if any of them is not found;
  changing the filter clears the selection). The selected memories (up to 20) can also be turned into a **draft skill**
  ("Create a draft skill from selected memories"; `draft-skill` in `admin/memories.py`): the LLM (the same endpoint as
  "Translate with AI" below) combines their content into one SKILL.md and saves it in the chosen user's draft location
  `[skill_creator] draft_dir/<user>/<skill name>/` with the same layout as skill-creator's `scaffold_skill.py`
  (`evals/`, `_draft_meta.json`; the source memories are recorded in `source_memories`). The user defaults
  to `anonymous` and can be chosen from the login users and the owners of existing drafts and memories. If the skill name
  is left empty, the LLM chooses it (names of official skills and existing drafts are rejected). The user can use the
  draft in conversations from their next message, and it is made official in the Skill Lab like other drafts. If you
  select another user's private memories, their content goes into the chosen user's draft (their names are shown after
  creation). It is recorded in the change history as `memory_draft_skill`. "Translate with AI"
  in the edit form has the LLM translate the description and content into the dashboard's display language (Japanese /
  English) and only fills the fields, without saving (check, then press "Save"). Like "Ask AI", it uses
  the `[llm]` endpoints of the "LLM used for answers" in "Admin settings" (or the instance itself if empty). The content
  before an edit or deletion is kept in `instances/<instance name>/backups/memory/<owner (_common for common)>/<memory name>/`
  up to `[admin] backup_keep` generations, and the change history records `memory_create`/`memory_update`/`memory_delete`.
  Changes take effect from the next conversation (no restart needed for a running instance).
- **Referring to another instance's memory** (`src/memory_reference.py`): for trying out a test instance with the memory of another instance (such as
  production) without keeping what is saved during tests. Choose the source under "Refer to another instance's memory (for testing)" on the "Memories"
  screen of the settings dashboard (stored in `${common_data_dir}/memory_reference.json`; it takes effect immediately, no restart needed).
  - Each conversation thread uses a copy of the source fixed when that thread first used memory (later changes to the source do not reach that
    thread; a new thread starts from the current contents). Copies are in `${common_data_dir}/memory_sandbox/<thread ID>/`. Files are not copied
    one by one: only the list of the source's memories (`users/_catalog/snapshot.pickle`) is saved, and only memories saved or updated in that thread
    are written as files (deleted ones are hidden by `tombstones.json`). Making a copy of 30,000 memories takes about a second.
  - Saves, updates and deletions in that thread (the AI's `create_memory` etc., the recorder's review) go only into the copy; neither the source nor
    this instance's own `memory_dir` changes. Reopening the same thread later continues with that thread's copy.
  - A copy is deleted together with its thread. While referring, the thread retention (`[thread_store] retention_days`) is fixed to 1 day, so threads
    older than a day and their copies are removed automatically (it returns to the setting when the reference is cleared). Changing the source or
    clearing the reference deletes all existing copies; the "Delete all thread copies" button does too.
  - Visibility and rank rules are this instance's. The source and the copies cannot be read by the AI's Read, Grep and so on (they contain other
    users' private memories).
  - The list and edits on the settings dashboard are this instance's own memory (not used in conversations while referring).

- **Glossary (`save_glossary_term`)**: when asked to "learn" a dictionary file (xlsx/csv, etc.), the LLM used to put it
  into one `reference` memory with `create_memory` and only point to the file without writing the meanings, so terms are
  saved only with a dedicated tool (`src/tools/glossary_tools.py`, logic in `src/glossary.py`; `create_memory`/`update_memory`
  with `glossary` return an error pointing to it). One file per term, named automatically from the term; the body has fixed
  headings (`**Term:**`, `**Aliases:**`, `**Translations:**`, `**Meaning:**`, `**Usage:**`, `**Related terms:**`, `**Sources:**`).
  Words of other languages (`translations`, e.g. `{"English": ["order backlog"], "German": ["Auftragsbestand"]}`) are
  written one line per language under `**Translations:**` ("`- English: order backlog / backlog`"); language names
  such as "英語" or "en" become English names (`_LANGUAGE_NAMES` in `src/glossary.py`), a saved entry gets new words
  added per language, and translated words are removed from the aliases. Entries are matched by term and aliases: terms
  that only share a translation are not merged (bilingual dictionaries often give different terms the same word; the
  result lists them), while a term or alias equal to a translation of exactly one entry is merged into it. Translations
  are split only on " / " with spaces (and "／", ";", "；"), so `I/O` and `TCP/IP` stay one word. The meaning is
  required (a text that only points to a file is rejected) and at least one source is required (files that exist are
  fingerprinted like `source_files`; a path with spaces or parentheses is found by trying the longest prefix that is an
  existing file). Aliases, related terms and sources are written one per bullet line (so an alias with a comma is not
  split when read back; older comma-separated bodies are still read). A saved entry (own first, else common) whose term
  or alias matches is updated instead of creating a new one; several matching entries are merged into one only when they
  have the same owner as that entry (a common entry is never merged into a user's entry and deleted). Merging a private
  duplicate keeps the result private, and a given `visibility` is applied to an existing own entry too. When an entry is
  updated, the fingerprints already recorded are kept as recorded (so a changed or missing file is still reported) and
  only the files passed this time are fingerprinted again. Related terms are written into both entries, except that a
  private entry's term is written only into the user's own private entries. Sources (newest 10), related terms (30) and
  `Notes` (1000 characters) are capped, and notes then old sources are trimmed so the body stays within the 4000-character
  limit of entries with source files. Saves run one at a time per memory root (a lock within the process), because
  sub-agents run tool calls of one response in parallel. Terms are also found by the automatic search at the start of a turn
  (when the request mentions them); others are found with `search_memory(query, memory_type="glossary")`.
  After saving, up to 3 passages of the knowledge that mention the term are returned so the LLM can correct the meaning.
  Older glossary memories without the headings are matched by the start of their description and rewritten with the
  headings when updated (the old body is kept in `Notes`).

The criteria for saving and deleting (what should and should not be saved) are written in
the "Memory System" section of `system_prompt/system_prompt.md`.

### Difference from thread notes

The persistent memory above is for long-term memory across threads, but separately there are
3 tools, `write_thread_note`/`list_thread_notes`/`read_thread_note`, as **temporary shared notes closed within the same thread**
(both the main agent and sub-agents (all agent_types of `dispatch_agent`) can read and write).

- They are stored not in `data/memory/` but in `_tmp_<name>/_thread_notes.md` under the working directory
  (the same temporary area as the intermediate output of `execute_python_code`/`run_script`, next to
  `_scratch_notes_<run_id>.md` used by `write_scratch_note`).
- Their purpose is "handing over the investigation results of a delegated sub-agent to other agents (the delegator or later sub-agents)
  without bloating the final answer". Unlike persistent memory, they are not carried over to later threads.
- Thread notes are not indexed automatically and not inserted into the system prompt either
  (by design, check the list of topics and character counts with `list_thread_notes` each time before reading;
  for details see `system_prompt/subagent_common.md` and `system_prompt/system_prompt.md`).
- Their lifecycle is the same as the whole `_tmp_<name>`: subject to automatic deletion by
  `retention_days`/`cleanup_interval_hours` of `[default_workdir]` (see "Settings reference" in this document),
  and they can also be deleted manually.
- When context compaction (summarization) happens, the summarizing LLM does not necessarily keep the topics already written
  in the summary, so `maybe_compact` in `src/context_compaction.py`
  mechanically reinjects the topic list (equivalent to `list_thread_notes`) independently of the summary result.
  This keeps the model from losing track of the existence and topic names of thread notes after compaction
  (the same mechanism as reinjecting the approved execution plan).

---

## Vector DB (semantic search of documents)

A feature (RAG) that ingests internal documents such as regulations, procedures and specifications per instance, so the LLM can search for passages close in meaning and use them in answers.
Disabled by default (`[vector_db] enabled = false`). The logic is centralized in `src/vector_db/`, and for the LLM,
the 3 tools in `src/tools/vector_db_tools.py` (`list_document_collections`/`search_documents`/`search_document_paths`, read-only) are exposed.
Documents are ingested not by users but by administrators from the settings dashboard.
Each time the conversation graph is built (new conversation or resume; `_rebuild_graph` in `app.py`), the list of collections
(name, description, number of documents) is inserted into `{{document_collections}}` in the "Knowledge" section of the main agent's
system prompt (`system_prompt.md`), which instructs it to use `search_documents` before the working directory or web search
when looking for facts, figures or document contents (when disabled or nothing is ingested, "(none: ...)" is inserted).

- **Collections**: a group of documents corresponding to one source folder. All users in the instance can search them. Names are half-width letters, digits, `_` and `-`
  (48 characters or fewer), and a description (in any language) goes in the "description" field (also shown to the LLM by `list_document_collections`).
  Definitions (including the times and weekdays of automatic ingestion) and records of ingested files (size, modification time, SHA-256, number of chunks) are placed,
  regardless of the storage, in `catalog.sqlite` of `[vector_db] dir` (default `data/<instance name>/vector_db/`) (`src/vector_db/catalog.py`).
- **Storage** (`[vector_db] backend`): `sqlite_vec` (default; stored in a `vec0` virtual table of sqlite-vec in `vectors.sqlite` in the same folder,
  no server needed, `src/vector_db/sqlite_vec_store.py`) or `qdrant` (a Qdrant server, `src/vector_db/qdrant_store.py`).
  Guidelines for the number of chunks they can handle (total within the instance, for the 1024-dimensional bge-m3): sqlite-vec is **comfortable up to 100,000,
  with 300,000 as the practical limit** (it has no index and compares against everything on every search, so with 300,000 one search takes about 1 second), and Qdrant is
  **up to 1 million** with `qdrant_preset = none`, and **1 to 10 million** with `1m`-`10m` (see "Using Qdrant"). With
  `chunk_size = 800`, chunks are roughly 1-2 per densely written A4 page; page images with `image_input = true` add one per page, and file paths (for `search_document_paths`) add one per file separately.
  Both compare by cosine similarity. Regardless of the storage, text chunks are also put in `keywords/<collection name>.sqlite` (SQLite FTS5; one file per collection,
  so search and writes do not depend on the size of other collections) in the same folder for keyword search (`src/vector_db/keyword_index.py`).
  The single `keywords.sqlite` of 0.4.8 and earlier (all collections in one file) is not read, so "Rebuild" each collection after updating (you may delete `keywords.sqlite` by hand after rebuilding).
- **Ingestion** (`src/vector_db/ingest.py`): the supported formats are `.pdf` (per page), `.docx`, `.xlsx`/`.xlsm` (per sheet), `.pptx`
  (per slide, including notes) and `.md`/`.txt`/`.csv` (can be narrowed with `[vector_db] include_extensions`; Office temporary files `~$*` are excluded).
  Application-specific extensions whose content is text (`.step`, `.igs`, AutoForm material files `.mat`, etc.) can be ingested as text like `.txt`
  by listing them in `[vector_db] text_extensions` (also list them in `include_extensions`; if the content is binary (contains NUL), only the file path is registered).
  For Office files, besides body paragraphs, cells and shape text, the following are also extracted as text (`src/vector_db/extract.py`):
  - `.docx`: text boxes, headers/footers, footnotes/endnotes and comments (listed after the body with labels such as `[Text box]` and `[Header]`).
    The body is read in document order (paragraphs and tables), including text inside content controls and text inserted with tracked changes (deleted text is not included).
  - `.xlsx`/`.xlsm`: text of shapes (text boxes, AutoShapes, shapes inside groups), chart titles (for titles that refer to a cell, the cell's value) and
    comments (both threaded comments and legacy "notes").
    Shapes are inserted after the row of their anchor (the cell their top-left corner sits on) and comments after the row of their cell, as `[Shape C5] …` and
    `[Comment B3] …`, so that they land in the same chunk as nearby cells (shapes placed by position rather than by cell, or whose position cannot be read,
    go at the end of the sheet). Chart sheets are ingested as a sheet segment holding their chart titles. Legacy form buttons (VML) are not read.
    Numeric cells stacked inside tables (cells whose neighbor directly above or below in the same column is also numeric, such as monthly quantities or amounts)
    are not ingested, since they do not help search and only add chunks. Text such as headers and item names, numbers in columns whose header looks like
    an ID (No, ID, 番号, 品番, コード, etc.), single-row "label + value" pairs, and dates/times are still ingested.
  - `.csv`: read as rows and columns; like `.xlsx`, numeric cells stacked inside tables are dropped, and each row becomes one line with its cells joined by tabs
    (files that cannot be read as CSV are ingested as plain text).
  - `.pptx`: text inside grouped shapes (including nested groups) and chart titles.
  The text is split into chunks of at most `chunk_size` characters (preferring paragraph and line breaks, overlapping neighbors by `chunk_overlap` characters),
  and the embedding of each chunk is saved. From the second time on, **only the differences** are processed (files with the same size and modification time are not reread,
  and those with the same content are not re-embedded; chunks of files gone from the folder are deleted). Unreadable files (broken, password-protected, etc.) and
  files over `max_file_mb` are listed in the failure list and ingestion continues (`max_file_mb` is Locohane's limit, not llama-server's; if there are files over it, the Knowledge screen shows guidance to "increase `max_file_mb` and ingest again". Failed files are retried on the next ingestion).
  Files whose content cannot be embedded (image-only PDFs without text, and image files `.png`, `.jpg`, `.heic`, etc. with `image_input = false`)
  are not treated as failures; **only their file paths are registered** (the content is not read or embedded), so they can be found by file and folder names
  with `search_document_paths` (the Knowledge screen's result shows the count; they are recorded with 0 chunks and re-ingested when `image_input` is switched).
  With `[vector_db] image_input = true`, PDFs and Office files also embed page images in addition to the text, and image files are embedded as images
  (see "Ingesting pages as images (image_input)").
  Symbolic links and junctions to folders inside the source folder are followed, but not those pointing inside the source, to folders containing the source,
  or to the same target as an already followed link (to avoid loops and duplicates of the same files).
- **Fixing the embedding model**: a collection records the embedding model name and dimensions at creation. Changing the model of `embedding_url`
  makes vectors incomparable, so that collection is excluded from search (the reason is returned to the LLM), and ingestion also gives an error
  asking for a "rebuild" (deleting all vectors and ingesting again). The `document_prefix` used for ingestion is also recorded, and if it differs from the setting,
  it is treated the same (collections from old versions without the record are not checked).
- **Search** (`search_documents`, `src/vector_db/search.py`): when `collection` is omitted, all collections are searched. The following searches are done
  separately per collection, merged by rank rather than score, and the top `top_k` are returned (Reciprocal Rank Fusion: sorted by the sum of
  `weight / (60 + r)` for the rank r in each list. The weights are `rrf_weight_text`, `rrf_weight_keyword` and `rrf_weight_image`; 0 disables one).
  - **Text embeddings**: chunks close in meaning (similarity of `min_score` or more).
  - **Text keywords**: chunks containing the words of the search term, in order of BM25. Picks up exact matches of model numbers, part numbers and numbers, which embeddings are bad at.
    Japanese is indexed without splitting into words, by cutting runs of kanji/kana into 2-character pieces (bigrams) (2-character pieces of hiragana only are excluded
    as particles/endings); alphanumerics are indexed per word in lowercase, and full-width/half-width are normalized with NFKC.
  - **Page images**: when `image_input = true` (see "Ingesting pages as images (image_input)").

  Each list takes 4 times `top_k` candidates. Results are **merged into one per file and location (page, sheet, slide; for `.md`/`.txt`/`.csv`,
  the whole file)**. Within one list only the top chunk at the same location is counted, so even if a page has
  many chunks its score does not grow with the number of chunks, and locations matched by several searches (text, keyword, image) come out on top.
  Embeddings and indexes stay per chunk (`chunk_size`); the excerpt uses the best-matching chunk, and other chunks matched at the same location
  are only counted. Each result states which searches it matched (`matched: text/keyword`, etc.) and carries the source file path with path memory (`@N`), so the original
  can be checked by passing `@N` to `Read` (the main agent delegates to `explore`). The whole result is truncated to `max_result_chars` characters.
  Results are kept small, so the main agent itself can call it directly (registered in `[main_agent_tool_guard] allow_entries`).
  Among sub-agents, `explore`, `worker` and `verifier` have it.
- **Search by file and folder names** (`search_document_paths`, `search_paths()` in `src/vector_db/search.py`): even files whose content cannot be read,
  such as photos, drawings and scanned images, often have their content written in their file or folder names, so
  ingestion embeds, one per file, each file's **path relative to the source folder** (e.g. `ProductA/exterior_photos/weld_NG_example.jpg`; parts above the source
  are common to all files and not useful as clues, so they are not included) (with `document_prefix`, sent at the end of the same request as the text chunks),
  and puts them in a separate collection `<collection name>.path`. The same relative paths also go into the keyword index
  (a table separate from the text in `keywords/<collection name>.sqlite`, so it does not mix with the keyword search of the text)
  (extensions such as `pdf` and `jpg` would match all files of the same format, so they are not included as index words; relative paths in results include extensions).
  Search looks separately with path embeddings (similarity of `path_min_score` or more) and path keywords (BM25; picks up exact matches of model numbers, part numbers, dates, etc.;
  words are split the same way as the keyword search of the text), merges the ranks with the same formula as `search_documents` (weight 1.0 for embeddings,
  `rrf_weight_path_keyword` for keywords; 0 disables keywords), and returns the top `top_k` with which search matched
  (`matched: meaning/keyword`, etc.), the source path (`@N`) and the relative path (not mixed into the results of `search_documents`). When a path changes (renaming or moving files/folders), it is
  re-ingested as a different file, so the path vectors follow too. Ingestion covers files of the supported formats; PDFs without text and image files with `image_input = false`
  also get their paths in (files that could not be read and are in the failure list do not). Even without text chunks, a collection with files
  is searched (a collection with only image files can still be searched; `search_documents` excludes that collection as having "no documents with text"). Collections ingested before this feature was introduced
  get only their paths embedded on the next "ingest (differential)" without re-embedding the content
  (decided by `path_indexed` in the records of ingested files; paths missing from the keyword index are filled in by the same ingestion).

### Built-in embeddings (CPU)

Without starting an external embedding server, leaving `[vector_db] embedding_url` empty (`[]`, the default) runs an ONNX embedding model on the CPU
inside the Locohane process (`src/vector_db/local_embeddings.py`; computed with onnxruntime + tokenizers, pooled by CLS / mean according to
`1_Pooling/config.json` and L2-normalized; no network access). The model is not in the repository, so download it once first (`models/` is in `.gitignore`):

```cmd
call python_env.bat
python tools\download_embedding_model.py
```

The default model is [ibm-granite/granite-embedding-97m-multilingual-r2](https://huggingface.co/ibm-granite/granite-embedding-97m-multilingual-r2)
(Apache 2.0, 97M parameters, 384 dimensions, up to 32,768 tokens, multilingual including Japanese; about 400MB as fp32 ONNX), saved to
`models/embedding/granite-embedding-97m-multilingual-r2/`, which is also the default of `local_embedding_model`.
Its multilingual retrieval score (Multilingual MTEB Retrieval, 18 tasks) is 60.3, higher than `multilingual-e5-small` of the same size (50.9).
For higher accuracy, download `--model 311m` (granite-embedding-311m-multilingual-r2, 768 dimensions, about 1.2GB, 65.2; slower on the CPU accordingly)
and point `local_embedding_model` to that folder. Other sentence-transformers models with `onnx/model.onnx` and `tokenizer.json` can also be downloaded
with `--model <org>/<name>` (check the license in `README.md` of the folder).
In a fully offline environment, copy the folder downloaded on a PC with network access to the same place.

- If `embedding_url` is written, it is used instead (the built-in embeddings are not used). With `enabled = true` and neither `embedding_url` nor the built-in model, startup fails with an error.
- The embedding endpoint is treated as one entry `local://<folder name>`, and collections record the folder name as the embedding model name
  ("rebuild" the collections after changing the model). `auto` prefixes are also decided from the folder name (granite has no prefix).
- Text only. It cannot be combined with `image_input = true` (startup error).
- **Where to compute** (`local_embedding_device`): `cpu` (default), `cuda` (NVIDIA), `directml` (DirectX 12 GPU of Windows; NVIDIA, AMD, Intel),
  `auto` (the first usable of cuda -> directml -> cpu). GPUs need another onnxruntime package, and only one can be installed in an environment
  (`onnxruntime`, `onnxruntime-gpu` and `onnxruntime-directml` install the same `onnxruntime` module):

  ```cmd
  :: cuda (about 2GB; the CUDA and cuDNN DLLs are installed by pip too)
  python -m pip uninstall -y onnxruntime onnxruntime-directml
  python -m pip install "onnxruntime-gpu[cuda,cudnn]==1.31.1"
  :: directml
  python -m pip uninstall -y onnxruntime onnxruntime-gpu
  python -m pip install onnxruntime-directml==1.24.4
  ```

  Running `pip install -r requirements.txt` after installing a GPU package overwrites it with the CPU package, so run the 2 lines above again in that case.
  If `cuda` or `directml` is chosen but cannot be used (wrong package, the driver or CUDA DLLs cannot be loaded), it errors out instead of silently switching
  to the CPU (the CPU is an order of magnitude slower and ingestion would take long without anyone noticing; only `auto` switches to the CPU and logs it).
  With several GPUs, choose one with `local_embedding_device_id`. Measured on the development PC (Core Ultra 5 225, RTX 5060 Ti; fp32 97m, chunks of about 600-700 tokens):

  | Where | Speed | Vectors |
  |---|---|---|
  | `cpu` (5 threads = default / 10 threads) | about 9 / 11 chunks per second | — |
  | `directml` (RTX 5060 Ti) | about 80-90 chunks per second | same as the CPU (cosine 1.00000) |
  | `cuda` (RTX 5060 Ti) | about 130 chunks per second | same as the CPU (cosine 1.00000) |

- **CPU threads** (`local_embedding_threads`): 0 (default) means half the number of physical cores (rounded up), to share the CPU with ingestion preparation
  (reading PDF and Office files) and chat responses. Measured on 10 cores, half the cores gives about 80% of the speed of all cores, and more barely helps.
- **Parallelism**: one model computes one request at a time (requests arriving together wait their turn), so raising `ingest_embed_requests` does not make it faster.
  In measurements, CUDA was not faster in parallel (one computation already uses the whole GPU), the CPU was only about 17% faster with 4 in parallel, and DirectML
  crashed the process when computing in parallel. Because it is one at a time, the memory peak is set by a single computation (the memory limits below apply as is).
- **Memory limits** (`local_embedding_ram_limit_mb` = RAM with cpu, `local_embedding_vram_limit_mb` = VRAM with cuda / directml; default 4096, 0 means no limit, which is not recommended because it can use tens of GB when long texts are mixed in):
  the memory of one computation is mostly "model weights + count x tokens squared" (the attention of ModernBERT grows with the square of the tokens).
  It is estimated from `config.json` of the model (heads, width) and the size of the weights (`estimate_memory()`); to stay within the limit, texts that are too long are
  truncated (to a length that does not exceed the limit by itself), and texts of similar length are grouped and computed in counts that fit (`plan_batches()`, which also reduces padding).
  The coefficients are set a little above the peaks measured with 97m.
  - With CUDA the limit is also passed to onnxruntime (`gpu_mem_limit`), so that even if the estimate is off it stops with an error instead of overflowing VRAM and running
    tens of times slower in shared memory (RAM) (in a measurement without a limit, 16 texts x 4096 tokens overflowed the 16GB VRAM, used 21GB of RAM and became about 40 times slower).
  - DirectML keeps the VRAM it allocated for each input shape (count x tokens; it does not grow for the same shape, but piles up each time another length comes), so
    lengths are rounded up to multiples of 512 tokens and computations are planned with half the limit (so fewer texts per computation and slower than CUDA).
  - Even on the GPU, onnxruntime etc. use about 1-2GB of RAM.
  - Measured peaks with the worst input (16 long texts over 8192 tokens and 64 chunks of about 700 tokens):

    | Where | Limit | Max tokens per text | Peak |
    |---|---|---|---|
    | `cpu` | 2048 / 4096 MB | about 3,000 / about 4,900 | RAM about 1,700-1,900 / 3,500 MB (whole process) |
    | `cuda` | 2048 / 4096 MB | about 2,900 / about 4,800 | VRAM about 1,600 / 3,200 MB |
    | `directml` | 2048 / 4096 MB | 1,536 / 2,560 | VRAM about 900 / 2,400 MB |

  When sharing the GPU with the chat inference server, leave the VRAM it uses.
- The quantized version (`onnx/model_quint8_avx2.onnx`) drifts to a cosine of about 0.96 from fp32 and gives different results for the same text depending on the batch,
  so the fp32 version (`onnx/model.onnx`) is used by default (other `*.onnx` files are used only when `onnx/model.onnx` is missing).
- They cost nothing, so they are not counted in the embedding tokens of "Usage & cost".

### Preparing and configuring the embedding server

Embeddings are computed with OpenAI-compatible `/v1/embeddings` by starting, with llama-server, an embedding model separate from the chat model
(`src/vector_db/embeddings.py`). For documents including Japanese, use a multilingual model (e.g. `bge-m3`, `multilingual-e5-large`).

```cmd
llama-server.exe -m D:\models\bge-m3-Q8_0.gguf --alias bge-m3 --embedding --pooling cls --port 12440 -c 8192 -b 8192 -ub 8192
```

- Match `--pooling` to the model (`cls` for `bge-m3`, `mean` for the `multilingual-e5` family). With `none`, per-token vectors are returned,
  and ingestion gives an error asking you to start it with `--pooling` other than none.
- Embedding processes one chunk at a time, so make `-ub` (the physical batch) larger than the number of tokens in one chunk.

Enable it in `config.ini` (or the config.ini tab of the dashboard; the "vector DB" preset shows only the related keys):

```ini
[vector_db]
enabled = true
embedding_url = [{"base_url": "http://localhost:12440/v1", "api_key": "dummy-not-used", "model": "bge-m3", "provider": "llama_cpp"},]
```

`embedding_url` has the same format as `[llm] main_url`; so that vectors do not change per endpoint, all must have the same `model`, and
`start`/`end` cannot be specified. How to choose when several are given is decided by `embedding_routing_strategy` (the same
`round_robin` (default), `random` and `priority_failover` as `[llm] main_routing_strategy`). With `round_robin` and `priority_failover`, it checks whether an endpoint is free before sending,
and moves on to the next endpoint if it is full (`provider = "llama_cpp"` counts the free slots with GET /slots, subtracting the requests this process is sending;
`provider = "vllm"` checks whether `vllm:num_requests_waiting` of GET /metrics is 0; other providers, and cases where it cannot be checked, are treated as free).
When all endpoints are full, ingestion waits until one is free (it can be stopped with "Stop"; waiting requests use free slots in the order they started waiting, and are rechecked as soon as a request of this process returns, otherwise every `[llm] round_robin_busy_poll_interval_seconds` seconds, at most 0.5 seconds because an embedding is short),
and search sends to the first in the order without waiting. The timeout of the check is `[llm] round_robin_slots_probe_timeout_seconds`. With any strategy, when it cannot connect or
a non-200 HTTP is returned, the same request is resent to the next endpoint, and with `priority_failover` an endpoint that returned an error is put at the back for 60 seconds.
When all endpoints error, it waits `embedding_retry_interval_seconds` (default 10) seconds and tries all endpoints again, repeating this
up to `embedding_max_retries` (default 3) times for ingestion. With `embedding_max_retries = 0` it repeats indefinitely until it succeeds
(for waiting for the embedding server to restart; it can be stopped with "Stop" on the Knowledge screen, and the files that were waiting are not recorded and are left for the next ingestion).
Search (embedding the search term of `search_documents`) has no way to be stopped, so it uses a separate limit of `search_embedding_max_retries` (default 2),
where `0` means "do not retry" (unlimited cannot be specified). If only 4xx errors other than 408/429 are returned (mistakes in input or settings that waiting will not fix),
it errors without retrying (`_embed_batch()` in `src/vector_db/embeddings.py`).

Some embedding models lose accuracy unless fixed markers (prefixes) are added to the beginning of search terms and documents. If `query_prefix` and `document_prefix` are
the default `auto`, they are decided automatically from the `model` name (`auto_embedding_prefixes()` in `src/config.py`). The values actually added are shown on the Knowledge screen.

| `model` name | Search term (`query_prefix`) | Document (`document_prefix`) |
| --- | --- | --- |
| `multilingual-e5` family (contains `e5`) | `query: ` | `passage: ` |
| `multilingual-e5-*-instruct` | `Instruct: Given a web search query, retrieve relevant passages that answer the query\nQuery: ` | none |
| `ruri-v3` family | `検索クエリ: ` | `検索文書: ` |
| `ruri` (v1, v2) family | `クエリ: ` | `文章: ` |
| `nomic-embed` family | `search_query: ` | `search_document: ` |
| Nemotron embedding family (contains `nemotron` and `embed`) | `query: ` | `passage: ` |
| Others (`bge-m3`, etc.) | none | none |

For models not in the table, or when `model` has an alias and automatic detection does not hit, write the value directly (if empty, nothing is added;
to keep trailing spaces, enclose it in double quotes, e.g. `query_prefix = "query: "`). When `document_prefix` changes, existing
collections are excluded from search and ask for a "rebuild" (a change of only `query_prefix` does not need a rebuild).

How closeness between vectors is measured (the distance function) is chosen with `distance` (`Cosine` default / `Euclid` / `Manhattan` / `Dot`).
In sqlite-vec, `Euclid` corresponds to vec0's `l2` and `Manhattan` to `l1`, and `Dot` is not supported (`Qdrant` only).
`Euclid` and `Manhattan` are closer the smaller the value, so the similarity in search results is converted to `1 / (1 + distance)` before
being compared with `min_score`, `image_min_score` and `path_min_score` (the values come out differently from `Cosine`, so adjust the lower limits).
**The distance function is fixed when a collection is created, so after changing it, "rebuild" all existing collections**
(differential ingestion before rebuilding gives an error saying the distance differs, and searches keep using the distance function the collection was created with).

### Ingesting pages as images (image_input)

With `[vector_db] image_input = true`, the formats in `[vector_db] image_input_extensions` (default `.pdf`;
`.docx`, `.pptx` and `.xlsx`/`.xlsm` can also be chosen) also embed an image of each page in addition to the text chunks (`src/vector_db/render.py`).
Text is strong at fine terms such as model numbers and numbers, and images at content whose text cannot be extracted,
such as figures, tables, photos and scanned PDFs, so having both lets them complement each other. Office files not in `image_input_extensions`
(by default `.docx`, `.pptx`, `.xlsx`/`.xlsm`) embed, in addition to the text chunks, each image (photo, figure) inside the file
(`embedded_images`; see "Images inside Office files" below). `.md`/`.txt`/`.csv` embed only the text as before.

Office files are not rendered as pages by default because that takes the longest in ingestion. They are exported to PDF with Office, so a file takes
several seconds (Excel measured at 0.2-1 seconds per sheet), and adding more Office instances levels off at about three (Office's PDF export does
not scale in parallel, and splitting into child processes (`ingest_processes`) does not change that). It also needs Windows and Microsoft Office.
The text, shape text, chart titles and comments of Office files can be extracted as text, and photos and figures that cannot be found by text
can be embedded as the images inside, so they can be found without page images (large Excel sheets shrunk to one page become too small to read,
so their page images were of little use anyway).
Image files (`.png`, `.jpg`/`.jpeg`, `.gif`, `.bmp`, `.webp`, `.tif`/`.tiff`, `.heic`/`.heif`) are also embedded as images
(with `image_input = false`, their content is not read and only their file paths are registered).

- **How they are rendered**: the same as the render skills (`docx-render`, `pptx-render`, `excel-render`): for Office files,
  Word / PowerPoint / Excel are started headless via OLE (COM) and export to PDF, and the PDF pages are turned into PNG at `image_dpi` (default 100) with pypdfium2.
  Excel exports each visible sheet with fit printing of 1 page wide x 1 page tall (changes to the print settings are not saved;
  hidden and empty sheets are excluded), and hidden PowerPoint slides are not included. Rendering Office files needs Windows and
  Microsoft Office; in environments where they cannot be used, those files are listed in the failure list.
  Pages whose long side at `image_dpi` would exceed the long side of A4 rendered at `image_dpi` (1169px at 100 DPI), such as A0 drawings,
  very wide pages, or large Excel sheets fitted to one page, are shrunk to that long side like image files
  (otherwise one side reaches tens of thousands of px and the embedding server (llama-server) fails to decode the image and returns an error).
  Macros of the source files (`Workbook_Open` of `.xlsm`, etc.) are not run (`AutomationSecurity` is set to
  `msoAutomationSecurityForceDisable`, and Excel also stops events). Password-protected files are given a dummy password
  so they do not stop at the input screen and are listed in the failure list (PowerPoint may still stop). In case it stops at an invisible dialog (password input,
  "a serious error occurred the last time it was opened", etc.), when the export to PDF exceeds `office_timeout_seconds`
  (default 180 seconds), that Office process is terminated and the file is listed in the failure list (PowerPoint has one process per PC,
  so other files being converted at the same time are retried once after starting it anew).
- **Image files**: opened with Pillow (pillow-heif for HEIC/HEIF), with EXIF rotation applied, and normalized to PNG (transparent parts are filled with white).
  The long side is shrunk to the long side of an A4 document rendered at `image_dpi` (1169px at 100 DPI); smaller images are not enlarged.
  One image is one chunk, and the source location is `image`. Multi-page TIFFs are split per page as `p.N`, and animated GIFs use only the first frame.
- **Images inside Office files** (`embedded_images = true`, the default): without starting Office, the image parts inside the file (ZIP)
  (`word/media/image1.png`, etc.) are read directly, normalized to PNG like image files, and embedded one image per chunk (`src/vector_db/embedded_images.py`).
  Only images in the Word body (including tables and text boxes), PowerPoint slides (including shape fills and backgrounds) and Excel sheets are read;
  images in slide masters, layouts and headers (logos, etc.) are not. Images whose width or height is smaller than `embedded_image_min_px`
  (default 128px; icons, bullet symbols, etc.) and second and later copies of the same image are not embedded. Images linked to external files and formats
  Pillow cannot open (SVG, etc.; SVG comes with a PNG fallback, which is read instead) are skipped.
  The source location is `Slide N image (ppt/media/image2.png)` for PowerPoint, `Sheet: name C5 image (xl/media/image1.png)` for Excel
  (the cell under the top-left of the image) and `image (word/media/image1.png)` for Word. The text excerpt of the results has the alt text of the image (`[Image] ...`)
  and the surrounding text (the text of the slide for PowerPoint; the paragraph with the image and the nearest paragraphs with text before and after it for Word).
  To check the content, take that part out of the Office file (it is a ZIP) and look at it with `analyze_image`, or render that slide/sheet with a render skill.
- **Alt text of images**: regardless of `image_input`, the alt text goes into the text as `[Image: alt text]` at the position of the image for Word,
  `[Image] alt text` for PowerPoint and `[Image C5] alt text` on the row of the cell for Excel (nothing is added for images without alt text).
- **Chunks**: the text is chunked the same as with `image_input = false`. A page image is one chunk per page (one sheet for Excel),
  and the source location is `p.N` for PDF/Word, `Slide N` for PowerPoint and `Sheet: name` for Excel. For the text excerpt of page image results,
  the text of that page taken from the PDF's text layer (up to `chunk_size` characters) is used.
- **Storage**: text and images give similarities differently (search terms are text, so similarity with images comes out lower), so page image
  vectors go into a separate collection `<collection name>.image` (with the prefix in Qdrant). Page image PNGs are written only during ingestion
  to a temporary folder (`locohane_vdb_pages_*` under `[vector_db] ingest_temp_dir`, `%TEMP%` by default), read one by one when embedding, and deleted once the files are written
  (so that even a 400-page PDF does not keep all page images in memory; they are also deleted at the end of ingestion when it ends by stop or error).
  The source is only the original file and page position; to check the content of figures and tables, render that page as an image
  with a render skill (`pdf-tools`, `docx-render`, etc.) and look at it with `analyze_image` (for image files, pass the source `@N` as is to `analyze_image`).
- **Merging in search**: page images at or above `image_min_score` are merged by rank with the results of text embeddings and keywords
  (see "Search" in "Vector DB (semantic search of documents)"). If the same page matches in both text and image, they are merged into one and summed.
- **Embedding model**: start a multimodal embedding model that supports image input (e.g. Qwen3-VL-Embedding) on llama-server with
  `--mmproj`. Images are sent one at a time, regardless of `embedding_batch_size`, in the image input format of llama-server's `/v1/embeddings`
  (`{"input": [{"content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,..."}}]}]}`) (without `document_prefix`).
  Search terms are embedded as text, so the same model must be able to embed text and images into the same vector space. Text-only models (`bge-m3`, etc.) cannot be used.

```cmd
llama-server.exe -m D:\models\Qwen3-VL-Embedding-2B-Q8_0.gguf --mmproj D:\models\mmproj-Qwen3-VL-Embedding-2B-f16.gguf --alias qwen3-vl-embedding --embedding --pooling last --port 12440 -c 8192 -b 8192 -ub 8192
```

- **Switching**: the records of ingested files also keep how they were embedded (`text` / `text+image` / `text+embedded`), so switching `image_input` / `image_input_extensions` / `embedded_images` and
  pressing "Ingest (differential)" re-ingests only the files of the affected formats with the new method, even if their content has not changed
  (going back to false removes the page image vectors, and image files become path-only registrations).
  If you also changed the embedding model, a "rebuild" is needed as before.

### Ingesting documents ("Knowledge" of the settings dashboard)

Operate it from the "Knowledge" button on the instance card (or the "Knowledge" sub tab of the instance details)
(`admin/knowledge.py`, `admin/static/knowledge.js`).

1. In "Add collection", enter the collection name, description and source folder (an absolute path visible from the admin tool's PC; UNC paths of
   shared folders are also OK) and add it. Write one source folder per line to specify several; the documents in all of them are ingested into the
   one collection (saved newline-separated in the `source_folder` column of `catalog.sqlite`). When "Also ingest subfolders" is on, a folder inside
   another source folder cannot be specified (so the same file is not ingested twice). If even one source folder cannot be seen (the shared folder
   is unreachable, etc.), ingestion does not start and reports an error, so the documents of that folder are not deleted.
   Files and folders whose names start with `.` or that have Windows' hidden attribute (`.git`, etc.) are
   not ingested (the source folder itself may be hidden).
   With "Exclusion keywords" (one per line; saved newline-separated in the `exclude_keywords` column of `catalog.sqlite`), anything whose
   path below the source folder (including folder and file names) contains a keyword is not ingested (case-insensitive, and half-width
   katakana, full-width alphanumerics and CJK compatibility ideographs match their ordinary forms (compared after NFKC; only a full-width
   "／" in a name stays distinct from the `/` separator); a matching folder is not traversed). Surround a keyword with `/` like `/old/` to exclude only folders named exactly `old` (`\` also works as the separator).
   A keyword starting with `*.` like `*.xlsx` is an extension: only files whose names end with it are excluded (not names merely
   containing `.xlsx`, nor folders).
   The path of the source folder itself is not compared. After adding a keyword, already ingested files that now match it are removed
   ("deleted") at the next ingestion.
   Conversely, with "Target keywords" (one per line; the `include_keywords` column), only files whose path below the source folder
   contains one of them are ingested (all if empty). They are written like the exclusion keywords (case-insensitive, `/` around a name,
   `*.pdf` for an extension). They apply to files only (a folder name containing one makes the files inside match; folders are still
   traversed). Files that also match an exclusion keyword are not ingested (exclusion wins). Already ingested files that are no longer
   targeted are also removed at the next ingestion.
2. Pressing "Ingest (differential)" starts ingestion in the ingest worker (see below), and the progress (number of files processed, file being processed) and
   results (counts of added, updated, unchanged, deleted and failed, with failure reasons) appear in the table. During ingestion it can be interrupted with "Stop"
   (unprocessed files are processed in the next ingestion and are not treated as deleted). During ingestion, the instance list card also shows
   the collection name, the number of files processed and a progress bar (click it to open the Knowledge screen).
   Ingestion and copying run, for all instances and collections together, in a child process (the ingest worker, `admin/ingest_worker.py`,
   `python -m admin.ingest_worker`) that the admin tool starts at the first ingestion. Ingestion runs many CPU-bound threads, so in the
   admin tool's own process they would compete with the dashboard for Python's GIL and delay its responses by seconds (when many
   collections are ingested at once). The admin tool process keeps only the job records, the queueing, the scheduled ingestion and deletion,
   and exchanges progress, stop requests, slot status and logs with the ingest worker over a named pipe (with a per-start authentication key;
   the worker's logs appear in the admin tool log with the thread name `ingest-worker/…`). If the ingest worker crashes, the running jobs
   become errors (the admin tool stays up) and it is restarted at the next ingestion. Exiting the admin tool also ends the ingest worker.
3. After adding or updating documents, press "Ingest (differential)" again, or set up the automatic ingestion below. When you change the embedding model or `document_prefix`, "Rebuild".

#### Scheduled automatic ingestion

In the add form or the "Edit" dialog of a collection, check "Ingest (differential) automatically at scheduled times" and specify times (24-hour,
comma-separated, up to 24, like `02:00` or `07:30, 19:00`) and weekdays (every day if none selected); at those times
the same processing as "Ingest (differential)" starts automatically. The "Automatic ingestion" column of the list shows the setting and the next scheduled date and time, and ingestion started automatically
is shown with a status like "Done (automatic)".

- It is run by a scheduler inside the admin tool's (`admin.bat`) process (`IngestScheduler` in `admin/knowledge.py`),
  which works only while the admin tool is running. Times missed while the admin tool was stopped are not run retroactively after startup
  (when the check is delayed, e.g. by the PC sleeping, it runs if the delay is within 10 minutes).
- If that collection is being ingested (manually or automatically) at that time, that run is skipped.
- It does not run for instances with `[vector_db] enabled = false`. Rebuilds are never done automatically.
- The settings are saved in the `collections` table of `catalog.sqlite` (`schedule_enabled`, `schedule_times`, `schedule_weekdays`)
  (columns are added automatically to `catalog.sqlite` of old versions). The start of automatic ingestion is recorded in the change history (audit log) with the operator `scheduler`.

Ingestion proceeds in `_Pipeline` of `src/vector_db/ingest.py` through scan -> prepare -> embed -> write.

- **Scan**: each differential ingestion reads all folders of the source to find changed files. `[vector_db] scan_workers` (default 8)
  threads read several folders at the same time (folders on file servers have a large round-trip latency per folder).
  If the files found exceed `max_files_per_collection` (default 1 million), only files up to the limit are ingested, and the Knowledge screen shows
  a warning (the number found, the number not ingested, and that the limit can be changed with `max_files_per_collection` in "Admin settings").
  `scan_workers` and `max_files_per_collection` are shared by all instances and changed in "Admin settings" (so are `max_file_mb`, `office_timeout_seconds` and `ingest_temp_dir`).
  Already ingested files take priority, and the remaining slots are filled from the start of the new files in path order, so the selection does not change between ingestions.
  Files not ingested because of the limit are not treated as deleted as long as they are in the folder. During ingestion the target files and the records of ingested files
  are kept in memory (a few GB for 1 million), so for large document sets, split collections per source folder.
- **Prepare** (reading files, extracting text, rendering pages): done in parallel with `[vector_db] ingest_workers` (default 1) threads.
  With `ingest_processes` (default 0) set to 1 or more, it is done with that many child processes (extraction and rendering use the CPU, and Python threads
  only make progress on one at a time, so it gets faster when there are many PDFs, Excel files, etc. and CPU cores to spare; starting child processes takes a few seconds).
  When a child process crashes (PDFium fell over on a broken PDF, etc.), the files being prepared at that time are prepared again one by one in new child processes,
  and files that crash even alone are listed in the failure list and ingestion continues (when preparing in threads = `ingest_processes = 0`,
  the whole ingest worker goes down and every running ingestion fails, so for sources with many files of unknown origin, 1 or more is safer).
  Files with the same size and modification time as last time are not read, and changed files are read once and used both to compute SHA-256 and to extract text.
  When `ingest_workers` or `ingest_processes` is 2 or more, larger files are started first. PDF text and page rendering use pypdfium2,
  one at a time within the same process (PDFium cannot be called from several threads at the same time). For Office files with `image_input = true`,
  each thread (child process) starts one Word / PowerPoint / Excel, reuses it during ingestion, and closes it when done.
- **Embed**: the texts of several files (text chunks and file paths) are grouped into batches of `embedding_batch_size` and
  up to `ingest_embed_requests` (default 0 = same as `ingest_workers`) are sent at the same time (chunks of a large file are also sent as several batches at the same time;
  images one at a time; a file is split into several requests, so this may be larger than the number of files). When an embedding
  slot is free, batches are sent even if not full, split evenly over the free slots, so the embedding server is never left idle,
  and the more embedding falls behind, the larger the batches. As many connections to the embedding server as requests sent at the same time are kept open
  and reused (closing and reopening them keeps exhausting the socket buffers on Windows, causing WinError 10055). Sending at the same time only gets faster if the inference server can process several
  requests at the same time; for llama-server, start it with `--parallel` (`-np`) at or above `ingest_embed_requests`.
  Embeddings are received as float32 bytes with `embedding_encoding_format = base64` (default) (smaller and faster to parse than numeric JSON;
  endpoints that do not support it switch to numeric arrays automatically).
- **Write**: writes to the catalog, the vectors (sqlite-vec / Qdrant) and the keyword index are done on a dedicated writer thread one file at a time
  (the main thread keeps sending embeddings without waiting for writes or Qdrant responses; when writing falls behind, up to 256 files are queued before it waits),
  committed together about every 2 seconds (or 500 files) (SQLite uses WAL and `synchronous=NORMAL`; Qdrant sends deletes and additions together with `points/batch`).
  Commits go in the order vectors -> keyword index -> catalog, so even if it stops midway, the vectors of files recorded in the catalog
  are always saved (files not recorded are processed in the next ingestion).
  Writes to SQLite (the catalog, the keyword index and sqlite-vec) are not done on the spot; at each commit they are written together in one short transaction per DB.
  The write lock is held only while writing, not while sending to Qdrant or waiting for embeddings (so that
  ingestion of another collection running at the same time, or editing collections on the settings dashboard, does not fail with "database is locked").
  Writes to the DBs of the same instance are serialized within the process (`instance_write_lock` in `src/vector_db/sqlite_batch.py`),
  and the SQLite busy timeout is 120 seconds. When a write fails because of another process's lock, it is retried at intervals for up to 10 minutes.
- **Files with many chunks**: a file with more than 256 text chunks (business data such as CSVs or logs with hundreds of thousands of lines) does not wait
  for all of its vectors; the chunks are added to the storage as soon as their numbers are complete in order (`_Job.stream` in `src/vector_db/ingest.py`).
  Vectors are not accumulated in memory, so even a single file with 200,000 chunks uses memory almost independent of the file size (only up to about
  1024 vectors waiting for earlier numbers are kept; while a batch with earlier numbers does not return because of retries etc., later batches of that file are not sent).
  The old chunks are deleted when writing starts, so the half-written chunks of that file appear in searches during ingestion. Files with 256 chunks or fewer
  are still replaced at once after everything is complete. Copying ("Copying between instances") also reads and writes the vectors and keyword index a few hundred at a time.
  Text extraction and chunking are done for the whole file, so the text (a few hundred MB for 200,000 chunks) is kept in memory.
- **Consistency after a forced termination**: Qdrant sends updates every 256 points without waiting for the commit, and files with many chunks are written in parts,
  so a forced termination of the process or a PC shutdown can leave half-written (or rewritten) chunks in the storage while the catalog still has the previous record
  (or no record for a new file). Therefore, before writing to the storage, the file is recorded immediately in the ingestion journal
  (`ingest_journal.sqlite` in `[vector_db] dir`, `src/vector_db/journal.py`) and removed after its catalog record is committed.
  Files left there at the start of the next ingestion are always ingested again if the catalog has a record (a file whose content was reverted is not left
  half-written as "same content"), and are removed from the storage and keyword index if there is no record (they do not remain even if the file was deleted from the folder).
  Rebuilding and deleting a collection also record "deleting" before deleting the storage and clear it after the catalog is deleted. A collection that stopped midway
  is rebuilt by the next "Ingest (diff)" (a deletion is completed by running it again).
- **Retrying requests to Qdrant**: when Qdrant cannot be reached, closes the connection, times out or returns a temporary error (5xx, 408, 429),
  the same request is sent again after waiting `[vector_db] qdrant_retry_interval_seconds` (default 10) seconds, up to
  `qdrant_max_retries` times (default 5; `-1` retries without limit until it succeeds, `0` does not retry; both the count and the interval are shared by all instances and changed in "Admin settings").
  "Stop" also works while waiting for a retry; it then stops without an error, discarding what was not committed (processed in the next ingestion).
  Updates to Qdrant are idempotent so that a retry does not change the result (point IDs are derived from the file path and chunk number,
  deletes filter by file path, and if creating a collection is retried after a timeout and returns "already exists", it checks that it was created).
  Searches cannot be stopped and would leave the AI without a response, so they are retried at most once (with an interval of at most 1 second) regardless of this setting.
  Deleting a collection cannot be stopped once started, so with `-1` it keeps waiting until Qdrant is back (consistency is kept as above even if the admin tool is stopped).
- **Stop**: pressing "Stop" starts no new files or batches (even after preparation of all files has started, the remaining embeddings are not sent),
  waits for the embeddings in flight to return, records only the files whose embedding finished, and stops (the button becomes "Stopping…" when pressed).
- **Shared parallelism**: `ingest_workers`, `ingest_processes` and `ingest_embed_requests` are shared by all instances (they cannot be overridden per instance; change
  them in "Admin settings" of the settings dashboard or in `config.ini`), and ingestion from the settings dashboard runs preparation and embedding at most this many **in total** across all
  instances and collections (ingesting several collections at once puts the same load on the embedding server and the PC as one).
  The rest waits for a free worker, and freed workers go to the ingestion using the fewest workers of that kind (preparation or embedding) first, so that they are split evenly
  among the collections being ingested (when no other ingestion is waiting, one ingestion can use them all. `IngestSlots` in `src/vector_db/ingest.py`).
  A change of the parallelism takes effect from the next ingestion started (no need to restart the admin tool).
- **Worker display**: the top of the Knowledge screen shows the ingestion state shared by all instances for "Prepare" and "Embed".
  One icon is one file (idle preparation worker = gray ring, preparing = spinning blue ring, waiting = blinking dotted ring; files of
  ingestions of other instances are dimmed; hover an icon to see the file being processed). A file being embedded is a dot filled green by the
  share already embedded, pulsing while requests are in flight. A file with requests in flight that has not progressed for 60 seconds or more
  blinks yellow and is shown as an icon ahead of other files (to find stuck files). The number of embedding icons is the ingestion
  parallelism (`ingest_workers`; idle ones are gray rings), and the number of embedding requests in flight ("Requests 7/32") is also shown.
  The "Status" column of each collection and the instance cards show only that ingestion.
- **Queued deletion**: while ingestions or copies are running in the same instance, deleting a collection becomes "Waiting to delete" and runs
  after they finish (the keyword index, catalog, etc. are shared by the collections of an instance, so deleting during an ingestion causes
  "database is locked"). Ingestions of the same instance started while a deletion waits start after the deletion ("Waiting").
  A waiting deletion can be cancelled with "Cancel deletion".

Ingestion uses the settings of the target instance (with `config_overrides.json` layered; only the parallelism is the shared value of `config.ini`).
Ingestion and search can run at the same time even while the main instance is running, and the main instance does not need a restart.
Creating, ingesting and deleting collections are recorded in the change history (audit log), and the progress of ingestion and deletion (start, end,
counts, failed files, error details) is written to the admin tool's log `instances/_admin_logs/admin_*.log`.
The same operations can also be done from the command line (create the collection on the dashboard first; command-line ingestion does not
share the admin tool's workers and runs up to the parallelism of config.ini on its own):

```cmd
python -m src.vector_db.ingest --instance default --collection manuals
python -m src.vector_db.ingest --instance default --collection manuals --rebuild
```

#### Copying and referencing between instances

To use the same documents in another instance without re-ingesting them, use one of the following (Skill Lab instances are excluded).

- **Copy** (the "Copy" button of a collection): choose the destination instance and collection name (the default is the source name; it cannot
  be the same as a collection or reference in the destination), and the vectors (text, page images and file paths), the keyword index and the
  records of ingested files are duplicated (`src/vector_db/collection_copy.py`). The destination can search it right away without re-embedding,
  and later "Ingest (diff)" runs process only changed files. The backend (`sqlite_vec` / `qdrant`) may differ from the source.
  - The vectors can be used only when the destination's embedding model (`model` of `embedding_url`), `document_prefix` and `distance` are the
    same as the source collection's. Otherwise only the definition (description, source folder, whether to include subfolders) is copied, and
    you run "Ingest (diff)" in the destination (the dialog shows the reason).
  - The scheduled ingestion settings are not copied by default (so that two instances do not ingest the same folder automatically; selectable in the dialog).
  - The copy runs as a job of the destination collection in the ingest worker, and the progress is shown in the destination's
    Knowledge screen. While copying, the source collection cannot be ingested (manually or on schedule) or deleted. "Stop" ends it keeping
    the files copied so far (the rest is filled in by "Ingest (diff)" in the destination). It is recorded in the change history as `knowledge_collection_copy`.
- **Reference** ("Reference knowledge of other instances" at the bottom of the Knowledge screen): adds a collection of another instance to the
  search targets of this instance without copying it. The reference name (the collection name in this instance, also shown to the LLM) cannot
  be the same as a collection or another reference in this instance. The same source collection cannot be referenced twice under different
  names either (the search results would only overlap; already referenced collections are not offered in the add form). The reference is stored in the `collection_refs` table of this instance's
  `catalog.sqlite`, and every search reads the backend and keyword index of the source instance's settings (config.ini +
  `instances/<source>/config_overrides.json`) directly (`src/vector_db/references.py`, `src/vector_db/search.py`).
  - Ingestion and updates are done in the source instance; the referencing side only reads. Re-ingestion in the source is reflected as is.
  - The query is embedded with this instance's embedding model, so the source collection must be ingested with the same embedding model and
    `document_prefix` as this instance. If they differ, the source instance or collection does not exist, or the source has
    `[vector_db] enabled = false`, the reference is excluded from the search and the reason is returned to the LLM (also shown in the status
    column of the Knowledge screen). Thresholds (`min_score`, etc.), RRF weights and `top_k` use this instance's settings.
  - For the source's Qdrant API key, `QDRANT_API_KEY` in the source's `instances/<source>/.env` is used if present. Other environment variable
    overrides (`VECTOR_DB_DIR`, etc.) come from the referencing process, so specify the source's storage location in config.ini or the
    settings screen rather than with environment variables.
  - When deleting a referenced collection, the confirmation dialog lists the referencing instances (it can still be deleted, and the
    referencing side excludes it from the search as "the source does not exist"). Adding and removing references are recorded in the change
    history as `knowledge_reference_add` and `knowledge_reference_delete`.

### Using Qdrant

With `[vector_db] backend = qdrant` and `qdrant_url = http://localhost:6333`, vectors are saved on a Qdrant server
(the REST API is called directly with httpx, so no additional package is needed). For servers that need an API key, write `QDRANT_API_KEY` in that instance's `.env`
("Environment variables" on the dashboard).

- Collection names on Qdrant are `qdrant_collection_prefix` (default `locohane_${instance}_`) + the collection name.
  Collections that do not start with this prefix are never touched, so the same Qdrant server can be shared with other uses.
  The prefix differs per instance, so documents of different instances do not mix either.
- Collection definitions and records of ingested files are placed not in Qdrant but in `catalog.sqlite` of `[vector_db] dir`.
  When switching `backend`, "rebuild" each collection to ingest it again into the new storage.
- `[vector_db] distance = Dot` (dot product) can be used only with Qdrant (sqlite-vec does not support it). For how to choose the distance function,
  see "Preparing and configuring the embedding server".
- `[vector_db] qdrant_preset` chooses collection settings matched to the expected scale of the number of chunks (body text or images of one collection)
  (the contents are `QDRANT_PRESETS` in `src/vector_db/qdrant_store.py`). The default `none` specifies nothing (Qdrant's default; all vectors
  are kept in RAM). All of `1m`-`10m` search a copy of the vectors scalar-quantized to int8 kept in RAM, and rescore the top candidates with the original
  vectors (the chunk text payload is on disk). The RAM guidelines are for 1024 dimensions and grow in proportion to the dimensions.
  Disk is about 8GB per 1 million (SSD recommended).

  | `qdrant_preset` | Expected count | HNSW `m` / `ef_construct` | `hnsw_ef` when searching | Original vectors | Segments | Rescoring oversampling | RAM guideline (recommended server) |
  | --- | --- | --- | --- | --- | --- | --- | --- |
  | `none` | up to 1M | Qdrant's default (16 / 100) | Qdrant's default | RAM | Qdrant's default | none (no quantization) | about 4GB per 1M + index |
  | `1m` | up to 1M | 16 / 128 | 128 | RAM | 4 | 1.5 | about 6GB (8GB or more) |
  | `2m` | up to 2M | 16 / 200 | 160 | Disk (mmap) | 6 | 2.0 | about 3GB + disk cache (8GB or more) |
  | `3m` | up to 3M | 24 / 256 | 200 | Disk (mmap) | 8 | 2.0 | about 4GB + disk cache (16GB or more) |
  | `4m` | up to 4M | 32 / 256 | 256 | Disk (mmap) | 8 | 2.5 | about 5GB + disk cache (16GB or more) |
  | `5m` | up to 5M | 32 / 320 | 288 | Disk (mmap) | 10 | 2.5 | about 6GB + disk cache (16GB or more) |
  | `6m` | up to 6M | 40 / 320 | 320 | Disk (mmap) | 10 | 2.5 | about 8GB + disk cache (32GB or more) |
  | `7m` | up to 7M | 40 / 384 | 352 | Disk (mmap) | 12 | 3.0 | about 9GB + disk cache (32GB or more) |
  | `8m` | up to 8M | 48 / 384 | 384 | Disk (mmap) | 12 | 3.0 | about 11GB + disk cache (32GB or more) |
  | `9m` | up to 9M | 48 / 448 | 416 | Disk (mmap) | 16 | 3.0 | about 13GB + disk cache (32GB or more) |
  | `10m` | up to 10M | 64 / 512 | 448 | Disk (mmap) | 16 | 3.0 | about 15GB + disk cache (32GB or more) |

  New collections get the settings when created, and existing collections get them updated when the next "Ingest (differential)" starts (even if
  no files changed) (`PATCH /collections/{name}`; no re-embedding needed, and search keeps working while Qdrant rebuilds the index and quantization in the background).
  Going back to `none` does not revert the settings of existing collections (rebuild to revert). Beyond 10 million,
  consider a Qdrant cluster (sharding) (there are no settings on the Locohane side).
- Deleting an instance only removes `catalog.sqlite` in its data folder; the collections on Qdrant remain.
  If unneeded, delete the collections on the Knowledge screen first, or delete `locohane_<instance name>_*` on the Qdrant side.

---

## 3D viewer (CAD)

The `show_cad_viewer` tool (`src/tools/cad_viewer.py`) shows a 3D viewer in the chat, lets the user rotate and zoom the shape,
and returns to the LLM the information of the faces, edges, vertices or parts the user clicked. Use it when the user wants to point at
part of a shape ("make a hole in this face", "round this edge"), or wants to look inside a CAD file.

**Plan approval**: the viewer opens only after a plan has been approved (`create_plan`/`approve_plan`; automatic by default), even just to show a file.
The AI in the right panel uses `Write`, `Edit` and skills (`run_script` etc.), and this keeps it from being stopped by Plan Mode after the viewer is open.
Without approval the tool returns `Error: the 3D viewer opens only after the plan has been approved ...`, and the main AI makes a plan such as
"open the 3D viewer and ..." and gets it approved.

**Where the shape comes from** (exactly one):

- `file_path`: a CAD file (absolute path or `@N`).
- `code`: CadQuery Python code. Put the shape in a variable named `result` or call `show_object(shape)` (as in CQ-editor; several calls are shown together).
  It runs arbitrary code, so it is treated like `execute_python_code`: it needs `[scripts] code_execution_enabled`,
  and it can write only to the working directory and the session's `_tmp_` folder. Files the code writes (`.step` etc.) are registered as `@N`.

**Supported file formats** (by extension, case-insensitive):

| Format | Extensions | How it is read | Selectable elements |
|------|--------|-------------|-----------|
| STEP | `.step` `.stp` | OCP's XCAF (`STEPCAFControl_Reader`); keeps assembly parts, names, placements and colors | faces, edges, vertices, parts |
| IGES | `.iges` `.igs` | OCP's XCAF (`IGESCAFControl_Reader`; CadQuery itself cannot read IGES); faces are sewn together | faces, edges, vertices, parts |
| BREP | `.brep` `.brp` | CadQuery `importers.importBrep` | faces, edges, vertices |
| Binary BREP | `.bin` | CadQuery `importers.importBin` | faces, edges, vertices |
| DXF (2D) | `.dxf` | ezdxf + CadQuery's DXF conversion. Closed outlines become faces, open lines free curves, POINTs free points, layers parts | faces, edges, vertices, parts |
| STL | `.stl` | Own reader (numpy only; ASCII, binary and colored binary). STL has no B-rep, so adjacent triangles with the same direction and color form a "face" (planar region), and borders between faces are "edges" | faces, edges |
| Viewer data | `.json` | Written by this tool before; shows the same shape again without rebuilding it | same as the original |

For colored STL, the color in the 2 attribute bytes of each triangle of a binary STL is read. Both the VisCAM / SolidView convention (bit15=1 means colored, red in the high bits) and
the Materialise Magics convention (`COLOR=` in the header is the default color, bit15=0 means colored, red in the low bits) are handled.
STL can be shown without cadquery (the other formats and running code need cadquery).

**What is returned to the LLM**: for each confirmed element, its type (`PLANE`/`CYLINDER`/`LINE`/`CIRCLE`, etc.), area or length, center, normal, radius, axis, bounding box,
the IDs of neighbouring elements, the path and color of its part (assembly), whether it is a free curve or point (`free`), whether it is a seam of a cylinder etc. (`seam`),
and the CadQuery selectors verified to pick exactly that one element (`>Z`, `%CYLINDER`, `>Z[1]`, etc.).
IDs follow the order of CadQuery's `Workplane().add(shape).faces().vals()` (0-based; the same for edges and vertices), so code can refer to them directly.
A large CAD model has thousands of faces and hundreds of thousands of triangles, and select all / box selection can pick many of them, so the selected
elements are not put in the return value, not even as a list of IDs. Everything is written to `cad_selection_*.json` in the session's `_tmp_` folder
(one entry per element under `selected`, color changes under `color_changes`) and registered as an `@N`. The return value is a JSON summary whose size does
not depend on the selection: the number selected (`selected_count`, and `selected_by_kind` per kind), the number of color changes (`color_change_count`),
the `@N` of the selection file (`selection_file`; the LLM reads only the fields it needs with `json_query`), and a model summary (`model`).
Besides format, size and element counts, `model` has the shape check (`check`), the hole / boss summary (`features`), the digest (`digest`) and the STEP summary (`step`) (see below).
The answer left in the chat (saved in the conversation as the user's message) is also only the counts per kind, such as "Selected 12 Face(s)".
It also returns an `@N` of the viewer data (`viewer_data`); passing it as `file_path` shows the same shape again at once.

**How it works**: reading the shape, tessellating it and computing the information run in a subprocess (`src/cad/run_cad.py`, Python is `[scripts] python`), not in the app itself,
and the resulting viewer data (JSON) is put in the session's `_tmp_` folder. The viewer is shown, like the multiple choice of `ask_user_choice`, with
`cl.AskElementMessage` + `CustomElement` (name `CadViewer`), and drawn by `frontend/src/components/CadViewerBar.tsx` in the frontend.
three.js is loaded only when a viewer opens (`frontend/src/components/cad/CadScene.ts`; it is not part of the main chat bundle).
In the viewer, left-drag to rotate, middle-drag (or Ctrl + left-drag) to pan, use the wheel to zoom toward the cursor (close to CQ-Editor; nothing is assigned to the right button, and the right-click menu is not shown over the viewer), Shift + middle-click to set the rotation center, click to select / deselect, and switch the kind of element with the buttons at the top (every kind the model has is shown; a `select` given by the AI only sets the kind the viewer opens in and what the AI wants, and the user can still switch).
The viewer opens expanded to fill the screen; "Restore" shrinks it into the chat and "Expand" fills the screen again (Esc does not restore it). After that it opens in the size last used (shared by all models, kept in the browser's localStorage). As with the other question tools, it can be answered on the screen you come back to after switching conversations.
The viewer data is not put in the element's props (for an STL with many curved surfaces it is hundreds of MB, and sending it as one message, one string, goes over the string length a browser can handle). The backend writes a package in the form sent to the browser (`src/cad/viewer_package.py`: triangle positions and indices as raw bytes, the face / edge lists split into JSON chunks of 20,000 items; with `[cad_viewer] package_compression` (default true) the header and the chunks of 64 KB or more are deflated with zlib (level 1, chunks in parallel) as version 2, which the browser inflates with `DecompressionStream`; a 750k-triangle STL goes from about 290 MB to about 90 MB, shortening the transfer when the viewer is opened from another PC over the LAN) to the `_tmp_` folder and puts only `data_id` in the props. The browser fetches it with `GET /locohane/cad/data/{data_id}` (`app.py`) and reads it with `parseCadPackage` in `frontend/src/components/cad/cadData.ts` (without making one huge string). It is returned only while the viewer is shown and only for a thread the same owner is generating, and the package is deleted once the answer arrives. If the browser cannot load it, the reason is returned to the LLM (no auto-save). The `viewer_data` JSON that the LLM reads is unchanged. The viewer element is not saved in the conversation history (`chat_threads.sqlite`, `elements/`; `EPHEMERAL_CUSTOM_ELEMENTS` in `src/thread_store.py`; leftovers from earlier versions are removed by `purge_ephemeral_elements` at startup, followed by VACUUM). "Close" shows a busy indicator at once and stop further input, and the backend sends the close signal first and then does the auto-save and selection writing in a worker thread.
Rotation uses three.js `ArcballControls` and, as in CAD software, is relative to the screen (a vertical drag rotates only around the screen's horizontal axis
and does not stop at the top or bottom; in exchange, the up direction is not kept, and dragging near the edge of the view also rolls around the screen's depth axis). Wheel zoom moves toward the cursor.

- **Views**: `XY+` `YZ+` `ZX+` `XY-` `YZ-` `ZX-`. The first axis of the plane points right and the second up; `+` looks from the positive side of the normal
  (first × second), `-` from the back side (e.g. `XY+` looks from +Z with X right and Y up, `ZX+` from +Y with Z right and X up). The viewer opens with an iso view.
- **Box selection**: "Box: inside" selects the elements fully inside the left-dragged box, "Box: inside + crossing" also those crossing it (solid / dashed box).
  Elements hidden behind others are included. Hold Ctrl (⌘) while dragging to deselect. Middle-drag pan and wheel zoom still work in box mode.
- **Select all / Deselect all**: "Select all" selects every visible element of the current kind; "Deselect all" deselects everything, of any kind.
- **Same color / Same part / layer**: adds to the selection every visible element of the current kind that has the same color as, or belongs to the same part
  (layer in DXF) as, a selected element of any kind (e.g. click one face, then "Same color" selects every face of that color; switch to edges and
  "Same part / layer" selects every edge of that layer). Colors are compared after your changes; edges and vertices, which have no color of their own,
  use the color of their part / layer. "Same part / layer" appears only for models with parts.
- **Panel (left sidebar)**: show / hide faces, edges and vertices; see and change the color (RGB) of the selected faces / parts; the part structure tree
  (STEP/IGES assemblies) or the layers (DXF: color, linetype, off / frozen / locked). Each part or layer can be hidden and recolored, and clicking its name selects it.
  Drag the edge next to the 3D view (or use the arrow keys) to change the panel width and double-click it to reset (`SidebarResizer.tsx`;
  remembered in the browser, not available in the phone layouts).
  The tree lists parts only: elements that are just one surface, curves or points (such as IGES files split face by face) are left out, a
  subassembly holding only such elements becomes one row, and a model with a single part shows no tree (`partTree.ts`).
  DXF layers that are off or frozen start hidden. Hidden elements are not picked by clicking, box selection or select all.
  Changed colors are not written to the original CAD file; they reach the LLM as `color_changes` (`{kind, id, from, to}`) in the selection file (the return value has only their count).
- **Close**: "Close" under the viewer returns the selection, color changes and measurements to the main AI and closes the viewer (not an error; there is no Cancel).
  **Only the user closes the viewer**; the AI never closes it on its own. For a request the AI in the right panel cannot do, it selects the target and
  proposes a handoff to the main AI with the `handoff` op, which shows a card in the panel (the request can be edited there). "Hand over and close"
  passes it on with the selection and closes the viewer; "Keep working here" leaves the viewer open (texts: `cad.handoff.*` in `messages.ts`).
  With "Hand over without asking" at the bottom of the panel on, no card is shown (off by default; it lasts until that viewer is closed, also across
  reopened models). The request comes first in the return value as `user_instruction` and stays in the chat with the selection (up to 4000 characters).
  With a `message` (and `[cad_viewer].screenshot_enabled` true), the viewer screen at the moment of closing (selected elements highlighted) is captured as a PNG whose long side is
  `[cad_viewer].screenshot_long_side_pixels` (default 512), saved to `cad_screenshot_<date time>.png` in this thread's `_tmp_` folder and registered as an `@N`.
  The return value has that `@N` as `screenshot`, and the image is shown to the LLM the same way as `analyze_image` (an image message right after the tool result).
  Nothing is captured without a `message` or when the setting is 0 or less.
  When the user presses "Close", there is no request for the main AI (the button has no field for one), so even with a selection the turn ends
  there without calling the main AI (also when the main AI opened the viewer to have the user pick elements; to have something done with the
  selection, ask the viewer's AI for it, or close and ask in the next message). The tool result stays in the conversation (`next_step` says the
  turn ended because the user pressed Close, and to use the result as context when the next message refers to it).
  The main AI continues when the user accepted a handoff (the browser adds `closed_by_ai`, or `ai_task_done` for the card that returns the result of
  a delegated instruction), or when the data could not be loaded.
  `_closed_without_request` in `src/tools/cad_viewer.py` marks the result's artifact with `end_turn`, and `_ends_turn_after_tool` in `app.py`'s
  on_tool_end ends the turn the same way as a denied plan (commits the ToolMessage to the checkpoint, then closes the stream).
  "Close" while the data is still loading records (not as an error) that nothing was selected, and also ends the turn.
- **Menu over the 3D view** (except on phones): to give the 3D view more room, the top menu, the operation hint and the bottom buttons are laid over it
  (`.cad-viewer-stage` / `.cad-viewer-overlaid` in `CadViewerBar.tsx`). Always shown at the top are undo / redo, hide / show, "Select: Face / Normal" and
  "View / analysis" on the left, and AI, Panel and expand on the right. "Select" and "View / analysis" open below while the mouse is over them; a click
  marks them with 📌 and keeps them open until the next click (passing over them while dragging the view does not open them, and they stay open while a
  choice or input field inside is in use). A dot on "View / analysis" shows that a measure, section, normals, align or surface analysis tool is in use.
  The operation hint and model size are to the right of the axes at the bottom left; screenshot, save and close are at the bottom right.
- **Top menu layout**: "Select" holds (kind of element / box selection mode /
  value labels / select all, same color, connected faces and other operations). "View / analysis" holds the view (view buttons,
  fit all, rotation center, origin axes) / measure, section, normals and align / surface analysis (PMI, difference, zebra, curvature,
  deviation, 3-point gauge, stoning) / split. Each group of buttons is framed. Value labels (only
  while a color map is shown) and the selection modes (kind, box selection) are exclusive, so the side not in use folds into one button
  ("Value labels ▸", "Select (Hole / Normal) ▸") that switches to it and unfolds it. The "Hole" and
  "Outline" conditions (Normal ±, Size ±, Sew ±) appear tinted right next to the kind buttons in the same frame. In the right panel, input
  fields and check boxes are laid out one per line (name on the left, field on the right), and setting groups are separated by thin lines.
- **Undo / Redo**: undoes or redoes changes to the selection, colors, hidden parts, per-kind display and attribute edits one at a time (buttons and
  Ctrl+Z / Ctrl+Y, Ctrl+Shift+Z; the keys work only while the pointer is over the viewer or the focus is inside it, and inside text fields the browser's
  own undo is used). Typing in an attribute field within 1 second counts as one change. The view (rotation, zoom) is not undone. Up to 200 steps are kept
  in browser memory as references to each state (the shape data is not copied), so it is small.
  The viewer data auto-saved on confirm / cancel (or by "Save") also holds the history without the selection in `viewState.history`, so reopening that
  `viewer_data` lets you keep undoing past what you did when it was open before (`frontend/src/components/cad/editHistory.ts`). Since the saved data
  has the color and attribute changes baked in, the history keeps the original colors (`null` = no color) and attributes of the changed faces / parts
  in `base`, and on reopening turns each step into overrides on the new data (a `null` color override means "back to no color", reported to the AI as
  `to: null`). History JSON over about 2 MB drops its oldest steps. Opening the original CAD file starts with an empty history.
- **Fit all**: keeps the current direction and fits the whole visible model (hidden parts excluded) in the view. The rotation center returns to its center (a point set with "Rotation center" is kept).
- **Rotation center**: after pressing it, the point you click on a face / edge / vertex becomes the rotation center (once; press it again to stop;
  clicking empty space clears it). **Shift + middle-click** sets or clears it the same way without the button (`CadScene.handlePivotShortcut`).
  The view moves in parallel, without turning, so that the point is in the middle of the view, and a red dot marks it. The point stays the rotation
  center until you clear it: through panning and zooming (ArcballControls moves its internal gizmo, the rotation center, together with the camera in
  these operations, so it is put back on the chosen point after each one: `CadScene.restoreFixedPivot`), and also through the view buttons,
  "Fit all", zooming to PMI or list items, switching the coordinate system and applying a saved setting without a center (before, these reset it
  to the model center).
- **AI (right panel)**: the toolbar's "AI" opens a conversation window and an input box at the top of the right panel (Enter sends, Shift+Enter
  starts a new line). Files can be attached to the input box as in the main chat (the paper clip button, pasting an image with Ctrl+V, or drag and
  drop onto the panel; attachments alone can be sent). On sending, the action_callback `cad_viewer_ai_attach` (`app.py`) saves them to
  `uploads/<send time>/` of the conversation's work folder, like the main chat's attachments, and the saved locations with `@N`
  (`_build_user_llm_text`) are appended to the instruction for the AI (which opens them with Read / analyze_image; the conversation window shows only
  the file names). Write something like "color all ⌀5 holes red and show them from the top" and the AI runs the viewer operations. While the
  viewer is open the main agent is waiting for `show_cad_viewer`'s answer, so this AI calls the LLM by itself from the viewer through the
  action_callback `cad_viewer_ai` (`viewer_ai_step` in `src/tools/cad_viewer.py`; prompt and validation in `src/cad/viewer_ai.py`; the connection is
  `[cad_viewer] ai_model_role`).
  - **Loop**: the browser runs it. It sends the request, a summary of the model and the conversation so far → the LLM calls the function
    `viewer_step` once and returns operations (`actions`), a message for the user (`reply`) and whether it is finished (`done`) → the browser runs the
    operations and adds one result line per operation (counts, measured values, errors) to the conversation → if not `done`, it sends again. The
    limit is `[cad_viewer] max_iterations` (default 100, counted like a sub-agent's `[subagent] max_iterations`). "Stop" stops it at any time, and an ambiguous request ends with a question. llama-server
    ignores a `tool_choice` that names a function, so the tools are narrowed to that one function with `tool_choice="required"` (if the model writes
    JSON in the text instead of calling it, the text is read).
  - **No element lists are sent**: there can be thousands to hundreds of thousands of faces, so the LLM only gets a summary of the model (format,
    size, element counts, face / edge type counts, colors, part names (up to 60), holes and bosses grouped by shape and size, local axes) and of the
    current state (selection count and the first few, hidden counts, analysis display, measurements, saved view names) (`buildAiContext` in
    `frontend/src/components/cad/aiOps.ts`). The LLM returns conditions for what to select (`where`: geometry type, radius, diameter, area, length,
    depth, normal, axis direction, part name, color, hole shape, through, IDs, the N largest / smallest), and the browser finds the elements by a
    fixed procedure (`filterIds`). To look closer, `query` returns the values of up to 50 matching elements as a result.
  - **Operations**: select by condition (`select`; `select_features` for the faces of holes / bosses of solids), select all, clear, same color /
    same part, connected faces, click mode; hide (selection, part names), hide everything but the selection, show all; colors (`#rrggbb` or a color
    name), reset colors; face / edge / vertex display; views, fit all, fit the selection, rotation about a screen axis, expand; origin axes, local
    axes, PMI labels; zebra, curvature, deviation, 3-point gauge, stoning; saved (zebra) views; measuring by elements (R, distance between 2 elements,
    point to edge, between planes) and opening the measuring mode; undo / redo; sewing, alignment, compared model display and saving. Every number,
    on/off switch and choice of the panels and the toolbar can be set too: zebra (`zebra`: light type, direction, pitch (degrees for the dome) and width of stripes,
    rotation, base point and position of the plane light, sizes, fixed to the view / model, gloss, softness, frozen projection, boundary lines,
    light reset), curvature (`curvature`: kind, range), deviation (`deviation`: tolerance, range), 3-point gauge / stoning (`panel_check`: length,
    width, direction (also as a direction vector instead of 2 clicked points), side, reference, selected faces only, edge shrink, threshold, range; computed after it is applied), color maps
    (`colormap`: out-of-range colors, zebra overlay, value labels), selection settings (`selection_settings`: hole grouping angle and size tolerance,
    bend angle of connected faces, box selection mode), display (`display`: difference from the previous version, left panel, alignment settings),
    compared models (`compare`: opacity, split, visibility, edges, colors, model per pane), alignment settings (`align`: target model, datum mode,
    pad R), and saving / deleting saved views. Fields left out keep their current value. The current values are in `state.settings` of the
    summary, so requests such as "double the stripes" work. Only what needs a click on a point of the model (rotation center, datum points, the 2
    points of a gauge line) is left to the user: the AI opens the mode and asks the user to click. The function definition (`tool_schema`) is an
    `anyOf` with the fields and types of each operation, and llama-server constrains the output to it, so even a small model rarely mixes up
    operations and fields. Unknown fields and values of the wrong type are dropped and the reasons go back to the AI in the results. The operations
    are checked both by the backend (`validate_actions`: unknown operations and ones without a required argument are dropped, and the reasons go back
    to the LLM in the results) and by the browser. No operation runs code.
  - **Changing the shape (`open_model {path, compare}`)**: asked for a hole etc., this AI writes the changed model to a new file with
    `execute_python_code` (or one of its skills) and reopens the same viewer with it as ①. `compare=true` also shows the difference from the version
    before (STEP, IGES, BREP, BIN). When code execution is disabled it hands the request over with `handoff` (`_EDIT_NOTE` / `_NO_EDIT_NOTE` in `viewer_ai.py`).
    - The model is loaded before the viewer closes (`_prepare_open_model`); if it cannot be read, the viewer stays as it is and the AI gets the reason.
    - The conversation goes on: the browser keeps it (`frontend/src/components/cad/aiCarry.ts`), and server state such as its summary is copied with
      `_Reopen`. The AI gets the result of reopening (shape check, difference) and carries on. The same applies to `reorder_models`.
    - Compared models ② ③ ④ are kept if their files still exist. The selection is cleared (face numbers change).
    - "Previous model" in the toolbar goes back to the model shown before, with its colors and display (up to 20 models back; `open_previous_model`).
  - **Memory**: with `[cad_viewer] ai_memory_enabled` (default true) the AI has the same persistent memory as the main AI (`search_memory`,
    `read_memory`, `list_memories`, `create_memory`, `update_memory`; not `delete_memory`). For requests that depend on the user's preferences (usual
    display, colors, views, light, tolerance rules) or say "as usual", it searches first, and it saves what it is asked to remember (`{{memory}}` in
    `system_prompt/cad_viewer_ai_tools.md`). An action_callback runs outside the context of the message handling, so `on_cad_viewer_ai` in `app.py`
    sets this conversation's memory root with `_bind_memory_root` (the thread's copy when the instance refers to another instance's memory).
  - **Scripts that take long**: the AI also has `run_script_background`. Until the script ends, the server answers without calling the LLM and the
    browser waits again (one answer takes at most `_AI_JOB_WAIT_SECONDS` seconds). The result then goes to the AI as the tool result of that round.
    The limit is `[scripts] background_max_runtime_seconds`. "Stop", a new request and closing the viewer stop the script too.
  - **What it knows about the chat**: this AI cannot see the main conversation, so what the user wrote in the chat (the first request and the newest
    ones, up to 8), the paths of attached files, the measurement JSON files of `image-measure`, and the topics and path of the thread notes are given
    in `{{chat}}` of `system_prompt/cad_viewer_ai_tools.md` (`chat_note` in `src/cad/viewer_ai.py`).
  - **Result of the check against the images**: when a model made in a chat with attached images or a video is opened, the result of the check
    (passed, failed or not done) and the overlay image are shown in the chat before the viewer (`_show_image_check` in `src/tools/cad_viewer.py`), so
    it is seen even if the AI skips the check or does not mention it. It is read from `<model>_check.json` written by `image-model-check`; if the
    model was changed after the check, it says "not done".
  - **MCP for the viewer AI only**: tools of MCP servers with `"scope": "cad_viewer"` in `.locohane/settings.json` (`mcp__<server>__<tool>`; see
    "MCP server connections"), for future links to CAD systems. Explained by `{{mcp}}`.
  - **Conversation record**: every round, the new request, the operations of the round (op list and arguments), tool results, the reply, `done` and
    failures are kept in the `viewer_ai_log` table of the thread store (`chat_threads.sqlite`; `_record_viewer_ai_step` in `src/tools/cad_viewer.py`,
    `add_viewer_ai_log` in `src/thread_store.py`). They are not shown in the chat (a separate table, because Steps are replayed when the
    conversation is reopened). The conversation view of the settings dashboard (`thread_detail` in `admin/monitor.py`) merges them in time order:
    requests as "Request in the 3D viewer", replies of finished rounds as "3D viewer AI" (intermediate rounds and the operation details with
    "Also show tool runs, thinking and UI control messages"). They are deleted with the thread.
  - **Stale pages**: after the app is updated or restarted, an open tab reconnects without reloading, so an old page may not know newer
    operations. The browser sends the operations it can run (`CLIENT_OPS` in `aiOps.ts`); if any of `_OPS` is missing, the AI is not called and
    the user is asked to reload (F5).
  - Selection, color and display changes of one step are applied together, so one "Undo" usually reverts them (a view change, a server operation or
    an undo in between splits them).
  - **With Close**: on "Close" or a handoff, the conversation with the AI (up to 30 entries, 600 characters each) goes to the main agent as `viewer_ai_log`,
    with a note that the selection and display already include those operations and must not be redone. `open_model` and `handoff` go last in the list
    of operations (operations after them are not run).
  - **Delegation from the main agent**: the main agent can hand viewer operations to this AI with `viewer_ai_instruction` of `show_cad_viewer`
    (like delegating to a sub-agent). The instruction goes to the browser as the prop `ai_instruction` and runs once, as soon as the viewer is ready, in the
    same loop as a request the user sends (the chat window shows it as from "Main AI"). With `viewer_ai_return_result=true`, when the AI ends with `done`
    a card asks the user whether to return the result to the main AI; if accepted, the viewer closes (`ai_task_done`) and the result has
    `status: "done_by_viewer_ai"` and a `next_step` telling the main agent to check the result and continue. Without it no card is shown and the viewer
    stays open until the user closes it. If the AI cannot be reached, is stopped or reaches the round limit, no card is shown
    and the user continues or closes the viewer. With `[cad_viewer] ai_enabled=false`, an instruction makes the tool return an error without showing the viewer.
    A viewer reopened by swapping ① and a compared model does not repeat the instruction.
- **Measure (📏)**: opens a row of five measuring tools; while one is on, clicks measure instead of selecting (math in `frontend/src/components/cad/measure.ts`).
  - **R / ⌀**: click a cylindrical, spherical, conical (radius at the clicked height) or fillet (torus, the tube radius) face, or a circle / arc edge.
  - **Point distance**: click 2 points; shows the distance and ΔX / ΔY / ΔZ.
  - **Point-edge distance**: click a point and then an edge; shows the normal (perpendicular) distance from the point to the edge. Lines use the straight line
    through the B-rep start and end, circles and arcs the full circle, so the value is exact (`on_extension: true` when the foot is outside the segment or arc).
    Other curves and STL borders use the nearest point on the display polyline ("≈"). The AI gets it as `point_edge_distance` (distance, `foot`, `delta`).
  - **Plane distance**: click 2 planar faces; shows the distance if they are parallel (along the first face's normal), otherwise the angle between them (0-90°).
  - **3-point arc**: click 3 points on an arc; shows the radius and diameter of the circle through them (works for STL and DXF arcs, which have no B-rep radius).

  Radii and plane directions come from the B-rep values in the viewer data (`radius`, `axisOrigin`, `axisDirection`, `circleCenter`, `normal`, ...), not the mesh.
  Points are picked from the nearest vertex, then section line (when section lines are shown, of any of ① ② ③ ④; they come from the display
  triangles, so values are marked "≈", and the element is returned to the AI as `{kind: "section_line"}`, with the model mark for ② and later), then edge, then face, and snap to the exact point on vertices, straight edges, circle edges, planes,
  cylinders and spheres (`CadScene.measurePointAt`; a light blue dot shows the point that a click would take). Points on other curves and surfaces lie
  on the display triangles, so values using them are marked "≈" (approximate). Dimension lines and points are drawn in purple on top of the shape, and
  the values as numbered labels (also in the screenshot taken when confirming with an instruction). The results are listed below the viewer
  (× removes one, "Clear measurements" removes all), and Esc drops the points picked so far. On confirm they are returned to the AI as
  `measurements` (up to 50; per type the values, center, axis, points, the `{kind, id}` of the elements used, and `approximate`), and the chat answer
  only says "N measurement(s)". Measurements are not part of undo / redo.
- **Colors**: selected elements are orange (`#ff7a00`; the selection tags and the part tree use the same color), and the element under the pointer is light blue.
- **Phones (width 768px or less, or landscape with height 500px or less)**: to leave room for the 3D view, the viewer always opens full screen (no "Expand" button).
  The top menu fits on one row (undo / redo, "Select" and "View / analysis", Panel); tapping "Select" or "View / analysis" shows only that group's buttons below it.
  The side panel starts closed ("Panel" opens it). In portrait the side panels are stacked below the 3D view (scroll inside the viewer); in landscape they sit
  to the left and right of the 3D view. Rotating the phone switches between the two. Rotate, pan and zoom with one- and two-finger touch.
- **Section** (toolbar "Section", `frontend/src/components/cad/sectionPlane.ts`): cuts the model with a virtual plane perpendicular to X, Y or Z (it can be tilted) and
  draws only one side (three.js clipping planes; ① and ② ③ ④, faces, edges and color maps are all cut by the same plane). The plane is shown as a
  translucent board with the same handles as the zebra (tube) light gizmo at its center (constant size on the screen, drawn on top so they can be grabbed
  even behind faces): left-drag the arrow along the normal (colored like the axis) to move the plane by the drag along the arrow as drawn on the screen
  (up / down when the arrow points into the screen). The board itself is not grabbed (clicks and drags on it select and rotate as usual).
  The right panel sets the direction (X/Y/Z; switching returns the plane to the middle of the model), the position (slider and number), "Flip" (keep
  the other side), "View normal" (look at the cut straight on from the removed side, zoomed to fit), "Section lines" (the cut outline, colored per model:
  ① magenta, ② cyan, ③ orange, ④ purple; with compared models, colored marks are shown next to it) and "Show plane".
  The plane can be tilted: left-drag one of the two rings at the center of the board (about the two in-plane axes, colored like those axes) to tilt
  it about that ring's axis, or use the "About X (°)" fields in the right panel (applied in axis order, up to ±80 degrees) and "Reset tilt". A tilted
  plane crosses the line through the center of ①'s bounding box parallel to the axis at "Position" (the tilt center), and dragging the arrow moves
  it along the tilted normal. A ring can be turned all the way round: past 60 degrees from the current axis it switches to the axis nearest the
  normal (only the way direction, position and kept side are written changes; the plane and the kept side stay; `sectionAfterRotate`). The position range (slider and arrow drag) reaches until the tilted plane touches a corner of the
  bounding boxes of ① and the compared models (moved into ① by the initial alignment; `sectionOffsetRange`). The handles
  are hit-tested directly (`gizmoHits`), not through the hit filter that drops hits on the cut-away side. Switching the direction resets the tilt to 0.
  Faces on the cut-away side are not hit by selection, measurement or value pop-ups. It only changes the display, not the model data.
- **Origin axes**: draws XYZ axes (X red, Y green, Z blue, labeled) at the origin (0, 0, 0) of the space (shown by default; the button shows / hides them).
  They are half the model size long and drawn on top so that the shape does not hide them. The small axes at the bottom left show only the direction; these show where the origin is.
- **Holes (open surfaces / meshes)**: for a shape whose faces are not closed (an open shell, an IGES of faces only, DXF faces, an open STL), the viewer looks for
  holes inside the faces and offers "Hole" as a kind to select (not shown when there are none). In the "Hole" mode hole borders are drawn in pink; moving the
  mouse over a hole (near its border or inside it) highlights in light blue the holes whose normal differs from it by up to the "Normal ±" angle
  (default `[cad_viewer] hole_normal_angle_deg` = 3 degrees, at most 90), and a click selects them together (or deselects them together when all are selected). The normal
  faces the front side of the surface around the hole, but faces that are not sewn may disagree on which side is the front, so directions are compared regardless
  of front or back (`holeGroup` in `cadData.ts`; holes that looked the same way used not to group because their normals were 180° apart).
  With "Size ±" (hole size tolerance, default ±0.3, `[cad_viewer] hole_size_tolerance`; the checkbox turns it off) only holes whose border, seen along the normal of
  the hole under the mouse, stays within that range of the border seen along their own normal are grouped (the largest difference of the distance from the center;
  a hole of radius R tilted by θ shifts by R(1 − cos θ), so large holes drop out at smaller tilts). Box selection and select all work too, and selected hole borders stay
  orange in other modes. Selected holes are in `selected` of the selection file (`kind: "hole"`) with center, normal, mean diameter, area, perimeter,
  `circularity` (1 for a circle), `planarity` (distance from a plane), the faces around it and, for B-rep, its border edge IDs (`edges`).
  Detection (`src/cad/topology.py`, called by the `run_cad.py` subprocess after making the viewer data) works on the display triangles: the two triangles on
  each edge are paired (by vertex numbers inside a face, and across faces by edges at the same position whose triangles lie on opposite sides), and unpaired
  edges are borders. Where two nearly identical faces overlap (such as data without fillets lying on the filleted data) the triangles lie on the same side,
  so they are not paired and each overlapping face keeps its own borders (before, everything looked connected and neither outer boundaries nor holes were found).
  Parallel borders facing each other within the topology tolerance (`[cad_viewer] hole_topology_tolerance`, default 0.1 mm) with faces on opposite sides are
  treated as connected and removed (seams of unsewn faces, seams split differently on each side; slits narrower than the tolerance and smaller holes are not
  holes either). The remaining borders are joined into loops (ends within the tolerance are bridged; where several borders leave one point, the one of the same
  face is followed first). For each group of connected faces (from the pairing and matching above; shared B-rep edges are not used) the loop that reaches the
  most ends of the group's bounding box (at least 2 on axes with thickness) and has the largest bounding box is the outer boundary, and the others are holes
  (for a tube open at both ends one opening becomes the outer boundary; when the outer border does not close, or a box has only one hole in one face, no outer
  boundary is made rather than turning a hole into one). `model.holes` has the hole count, tolerance, number of outer boundaries and counts grouped by diameter
  and normal (up to 12 groups). In the viewer data they are `holeList` (hole info), `holes` (border segments and `ranges`) and `faceComponents` (the group
  number of each face; also for closed shapes, used by "Connected faces"), plus `faceAdjacency` (`{"faces": [face a, face b, …], "angles": [degrees, …]}`:
  the pairs of neighboring faces and the bend at their seam, from the vertex normals in `analysis.normals` when present, otherwise from the triangles at the seam,
  as the median over the seam edges; used by "Bend ≤" of "Connected faces").
- **Outer boundaries**: the borders found as outer boundaries above (one per group of connected faces) can be checked with the "Outer boundary" kind (next to
  "Hole"). In that mode they are drawn in dark yellow; hovering near a line turns it light blue and a click selects / deselects one at a time (no grouping by
  direction). Faces whose gap is within the topology tolerance are surrounded by one outer boundary, so you can see whether they were judged connected.
  Selected ones are in the selection file as `kind: "outer"` with the same fields as holes (center, perimeter, faces around it, border edges for B-rep, etc.).
  In the viewer data they are `outerList` and `outers`.
- **Holes and outer boundaries of solids and closed meshes**: closed shapes have no border edges, so the rims of the mouths of recognized holes (`features`,
  see "Non-round holes and holes of closed meshes") are holes and the outer border of each flat face with hole mouths is an outer boundary, selectable in the
  same "Hole" and "Outer boundary" modes (`closedShape: true`, listed after those of open shapes). A through hole has two mouths; where they overlap on
  screen the nearer one is picked. Hole mouths carry shape and size (`diameter` for round, otherwise `shape`, `width`, `height`, ...), `feature` (the hole
  ID) and `through`, and hovering shows e.g. "Hole □20×10 through". For B-rep, the edges on the mouth or border are attached (`edges`). Picking one as a
  datum hole takes the hole with its shape.
- **Sew**: in the "Hole" and "Outer boundary" modes, enter a sewing tolerance in "Sew ±" (default `[cad_viewer] sew_tolerance` = 0.5 mm) and press "Sew" to find
  holes, outer boundaries and face groups again with the matching above widened up to the sewing tolerance, only between borders of different faces (gaps between
  unsewn faces stop being holes or outer boundaries; holes and slits inside one face are kept even when smaller; loops left across several faces no wider than the
  sewing tolerance are dropped as gaps). The model file itself is not sewn (face / edge IDs and the shape written by "Save" do not change). The app's
  action_callback `cad_viewer_sew` (`sew_viewer_data` in `src/tools/cad_viewer.py`) runs it in the subprocess (`src/cad/run_cad.py --topology`) on the viewer data
  from when the viewer opened and sends only the new holes, outer boundaries and face groups to the browser. Hole and outer IDs change, so selected or hidden
  holes and outer boundaries are dropped (also from the undo history). "Unsew" goes back to tolerance 0. After sewing, confirming or closing saves the viewer data
  automatically (`viewer_data`) and `model.holes` has `sew_tolerance`. The tolerance is limited to 1/10 of the model diagonal.
  With `[cad_viewer] sew_on_open = true` it sews when the viewer opens (part of the cache key).
- **Connected faces**: in the face mode, "Connected faces" selects every visible face connected to the selected faces (or to the faces around selected holes /
  outer boundaries, or of selected parts): faces with the same `faceComponents`, connected through edges, the topology tolerance or sewing. Older viewer data
  without `faceComponents` follows faces sharing edges. With "Bend ≤" checked, only the next faces whose seam bends by that angle or less are followed
  (degrees; 0 = smooth, 90 = a right angle; `faceAdjacency`), for example to select only fillets and tangent surfaces. The initial value is
  `[cad_viewer] connected_face_angle_deg` (default 0 = unchecked at first, so all connected faces are selected regardless of the angle). Older viewer data
  without `faceAdjacency` does not show the field.
- **Show PMI**: when the STEP has PMI, "Show PMI" (on by default; the last state is restored per model set) shows dimensions, geometric tolerances and datums as 3D labels (dimensions blue, tolerances green, datums brown).
  Each label sits on a leader line out from the average of the face centers, edge middles or part face centers it points to, away from the model center, and
  follows rotation and zoom (`CadScene.setPmiLabels`; HTML text and SVG lines on top). Labels whose elements are all hidden are not shown. Clicking a label
  selects and zooms to its elements like the PMI list in the panel. They are also in the screenshot taken when confirming with an instruction. The dimension
  lines, arrows and frames (the presentation geometry of the PMI) are not drawn.
  PMI with no values and only graphics (notes NX writes in AP214, whose text and leaders are POLYLINE segments) is drawn as those segments. OCCT turns a
  POLYLINE into one degree-1 B-spline edge, so it is converted to a polyline through every knot (= original vertex) (`_graphic_params` in
  `src/cad/step_xcaf.py`). Before, it was split into 16 equal parts that missed the vertices, so the glyph corners were rounded off and the text unreadable.
- **Coordinates (local AXIS)**: when the model has straight lines of length 100, 200 and 300 (`[cad_viewer] local_axis_lengths`, in X, Y, Z order) running at
  right angles from one point, they are found as a local coordinate system (the shared end is the origin, the directions to the far ends are X', Y', Z'), and
  "Coordinates" in the toolbar switches between it and World. Lengths and the shared end are checked within `local_axis_length_tolerance` (default 0.1), and
  right angles within `local_axis_angle_tolerance_deg` (default 0.5 degrees). It looks at straight edges, so it works for B-rep (STEP, IGES, BREP, DXF, CadQuery
  code; STL has no lines). Collinear lines joined end to end count as one line (sewing IGES faces cuts
  a 100 line into 50 + 50 where another overlapping line ends, and it is still found). In local coordinates the viewer draws X', Y', Z' axes at the origin, and the view buttons (`XY+'` etc.), the axes at the bottom left,
  the coordinates shown on hover / for the selection and the ΔX', ΔY', ΔZ' of measurements use that system. On confirm the result has `local_axis` (origin,
  unit vectors and the formula local = [x·(p−o), y·(p−o), z·(p−o)]), and each element in the selection file and each measurement gets `local` with its points
  and directions in local coordinates (the world values stay as they are). A left-handed set is marked "(left-handed)" and the AI is warned. In comparison mode, systems given by three lines in a compared model (② ③ ④) are
  also listed after them as "② Local #1" etc., moved into the coordinates of ① with the current alignment (on confirm `local_axis` has `model`; the viewer
  sends the moved origin and directions as `local_axis_def`). The systems found
  are also in `model.local_axes` (up to 5).
- **Save (💾)**: opens a small window to choose the model (① or a compared model ②③④) and the format ("Cancel", Esc or a click outside closes it without exporting), then "Export" writes
  `<original file name>_edited_<date time>.<ext>` (`_aligned_` for ②③④, `_export_` when not aligned) in the working folder (or this thread's `_tmp_`
  folder if it is not writable), registers it as an `@N`, and posts its download button in the chat (without waiting for the LLM's `provide_download`;
  a `cl.File` keeps the content at the time it is sent, so it is posted again after each overwrite). The viewer stays open, and the same choice (model,
  format, alignment) overwrites the same file. For STEP, the "STEP version" (Auto, AP203, AP214, AP242; default `[cad_viewer] step_write_schema`)
  can be chosen; anything but Auto adds the version to the file name (e.g. `_edited_<time>_AP214.step`, a separate file per version). The formats depend on the original (`export_formats` in `src/cad/export_model.py`, run in the subprocess
  `src/cad/run_cad.py --export`): B-rep (STEP, IGES, BREP, BIN, CadQuery code) → STEP, IGES, STL; DXF → DXF, STL; STL → STL only (a mesh has no exact
  surfaces, so it cannot become STEP or IGES; the reason is returned if asked). IGES writes the XCAF document with `IGESCAFControl_Writer` (colors and
  names; no PMI). STL uses the display triangles (without hidden parts; face colors in VisCAM / SolidView style). With "Write at the aligned position"
  (on by default) ②③④ are written moved by their current alignment (that model → ①): STEP / IGES as one placement of the whole model, STL by moving
  the vertices (DXF cannot be moved). Color and display changes of ②③④ are not written. The default formats (no format chosen, and the AI's `save`):
  - STEP, IGES, BREP, binary BREP and CadQuery code → **STEP**. The shape is read again from the original file (for code, from the `.brep` written next to the
    viewer data when it was made), with part names, part colors and face colors (only faces whose color differs from their part). Hidden parts are left out.
  - DXF → **DXF**. A copy of the original file with the layer colors changed and hidden layers turned off (shown layers are turned on and thawed).
    DXF cannot hold per-face colors, so face color changes are not written.
  - STL → **colored binary STL** (VisCAM / SolidView style, one color per face = planar region; faces without a color stay uncolored).
  The `@N` of the exported file reaches the LLM in the `notes` of the tool's return value. The exported file can be passed as `file_path` to open it again.
  The button calls the app's action_callback `cad_viewer_save` (`save_viewer_edits` in `src/tools/cad_viewer.py`), which is accepted only while that viewer waits for an answer.
- **Normals (front / back of faces)**: "Normals" in the toolbar opens "Flip", "Unify" and "Color back faces" in the right panel, which change the front / back of faces of the models (① the base model and the compared
  models ②③④; B-rep faces and STL planar regions are the units). "Flip" reverses all faces of the models you clicked (a model counts when any of its
  faces, edges, parts, etc. is selected). "Unify" works on every readable model (①②③④ each) and reverses faces so that neighboring faces face the same way: the
  edges between faces are compared by the direction the triangles on both sides run along them (consistent faces run along a shared edge in opposite
  directions; edges across gaps within the topology tolerance, and the sewing tolerance when sewn, are paired too), a vote weighted by edge length
  decides "same / opposite" per pair of faces, and the most certain pairs fix the direction inside each group of connected faces first
  (`src/cad/normals.py`). The selection is not used: closed shapes face outward (positive signed volume) and open ones follow the larger area.
  If a model ends up facing the wrong way, click it and press "Flip". "Color back faces" draws the back side of faces (opposite to the normal) in gray (the viewer draws both sides,
  so this shows which way the normals face). Back faces keep this gray even while an analysis display (zebra, curvature, deviation, etc.) is shown. A flip is applied to the
  triangle winding, vertex normals, principal curvatures (sign and order), the face normals and `concave` of cylinders, and recorded in
  `edits.normal_flips` of the viewer data (faces reversed against the original file). "Save" writes STL with the triangle winding and STEP / IGES
  with the B-rep face orientation (`TopAbs_Orientation`) reversed (for a STEP source the XCAF part definition shape is replaced; a part used several
  times changes in every copy). A file where only some faces of a closed solid or sewn shell are reversed may be oriented consistently again by the
  reader's healing (Open CASCADE and many CAD systems); reversing or unifying a whole shell is kept. Deviations and the curvature "difference to ①"
  use the new direction the next time they are computed. The buttons call the app's action_callback `cad_viewer_normals` (`normals_viewer_data` in
  `src/tools/cad_viewer.py`). The AI in the right panel can do the same with `normals {mode: flip|unify, models: [0-3]}` (models = the models to flip, 0 = ①, 1-3 = ②③④; omitted = the models of the selected elements) and `back_faces {on}`.
- **Screenshot**: "Screenshot" at the bottom saves the current view (with the PMI, measurement and value callout labels) as a PNG at screen size
  (long side up to 4096 pixels) to `<original file name>_screenshot_<date time>.png` in the working folder (the thread's `_tmp_` folder if it cannot be
  written), registers it as `@N` and puts a download button in the chat (the viewer stays open). When the viewer is confirmed or closed, the list
  (`@N` and notes) reaches the LLM in the `notes` of the tool's return value, for reports and explanations. The AI in the right panel can set up the
  view and take one with `screenshot {label}` (label says what it shows). The button calls the app's action_callback `cad_viewer_screenshot`
  (`save_viewer_screenshot` in `src/tools/cad_viewer.py`). Up to 200 per viewer.
- **Restoring the previous state** (`frontend/src/components/cad/viewerMemory.ts`): the view, the analysis display and its settings (zebra,
  curvature, deviation, 3-point gauge, stoning, color maps, value callouts), split view and pane models, visibility / colors / opacity of compared
  models, face / edge / vertex display, origin axes, PMI, the left panel, the selection kind, hole and connected-face settings, alignment panel
  settings and the AI panel are kept per set of models (files of ① and ②③④) in the browser's localStorage (0.6 s after a change, every 3 s, on
  closing and when leaving the page), and restored once the same set is drawn again (so closing by mistake does not lose the setup). When the shape
  summary (size and element counts) is the same, datums, the local coordinate system, "selected faces only" and the alignment (only models moved from
  their opening position; placed again with method `transform` of the backend's `cad_viewer_align`, which recomputes the deviations) are restored too.
  Selection, color changes and hidden elements are not restored (they would go to the AI on confirm). Up to 40 sets (oldest removed). Shapes made by
  CadQuery code are not kept.
- **Drawing large models**: frames are drawn only when the view or display changes. When the shown models have more than 1.5 million triangles in
  total (750,000 for zebra / color maps), the drawing resolution (pixel ratio) is lowered to 1 (0.75 above 6 million) only while the view moves, and
  restored and redrawn 0.2 s after it stops. Hover hit tests (three.js's Raycaster checks every triangle) run at most once per frame for the last
  position, and after the mouse rests for 80 ms when the previous test took over 30 ms. Colors changed by hover / selection are sent to the GPU only for
  the vertex ranges of the changed faces (`DirtyRanges` in `CadScene.ts`; before, all 800k vertex colors were sent each time).
- **Automatic save of the viewer data**: when you "Close" after changing colors, hidden parts or the per-kind display, the viewer data
  with those changes is written automatically to `cad_view_edited_<date time>.json` in this thread's `_tmp_` folder and passed to the LLM as
  `viewer_data` in the return value (after the error message when closed). Colors go into both the faces' `color` and the triangle vertex colors,
  hidden parts into `viewState`, and the list of changes into `edits.color_changes`, so passing it as `file_path` reopens the model as you left it.

**Checking the shape with numbers**: in earlier AI CAD tools (agentcad, build123d-mcp and a survey comparing them), the most dangerous failure
was reporting success for a wrong shape, and checking pictures agreed with people less often than exact B-rep checks while costing more tokens.
So for B-rep shapes the tool returns numbers before pictures.

- **Shape check** (`model.check`, `check_shape` in `src/cad/export_mesh.py`): numbers of solids and shells, whether the B-rep is valid
  (`BRepCheck_Analyzer`), edges that belong to only one face (`openEdges`; 0 for a closed solid; degenerated edges and seams are not counted),
  volume, surface area, and warnings (invalid B-rep, a solid that is not closed, several solids in a single part = a union did not fuse them, etc.).
  The validity check is skipped for loaded CAD files with more than 5000 faces (`BREP_CHECK_MAX_FILE_FACES`), returning `valid: null` and
  `validSkipped` (the reason), because it takes about 10 seconds per 10,000 faces. Shapes made by CadQuery code are always checked.
- **Load time of large files**: the conversion runs in a subprocess (`src/cad/run_cad.py`); meanwhile the chat shows "Preparing the 3D viewer data…",
  which is removed before the viewer appears. A STEP with 190 parts and 17,000 faces (65 MB) takes about 70 seconds (about 30 of them reading the STEP
  in OCCT's Transfer). The slow steps use fast methods: edge/vertex adjacency (reverse lookup from small per-face/per-edge maps, `_adjacency`), face area
  and centroid (one integration for both), the size that sets the tessellation density (vertex bounding box above 2000 faces, `_diag`), the surface area
  (sum of the faces) and matching PMI targets (the contents of the referenced shape are listed once). For an STL (a mesh with many faces, such as a scan),
  welding vertices (a per-column lexsort instead of `np.unique(axis=0)`, `src/cad/unique_rows.py`), grouping planar regions, rounding numbers and
  collecting region borders are computed in bulk. Reading and writing the viewer data JSON, which can be hundreds of MB (written by the subprocess, read
  back by the app, packaged for the browser), uses meteorjson (a compatible fork of orjson) when available (`src/cad/fastjson.py`; a Python without it writes the same values with the
  standard json). For a 750k-triangle scanned STL, the conversion went from about 30 s to about 20 s and packaging from about 3.5 s to about 1 s.
  Reloading the page during the conversion can keep the viewer from reaching the new page.
- **Cache** (`src/cad/viewer_cache.py`): viewer data made from a CAD file is kept in `[cad_viewer] cache_dir` (default `${common_data_dir}/cad_cache`),
  and opening the same file with the same settings again uses it without reading the shape again (it is copied to the conversation's `_tmp_` folder
  first, so the auto-save never changes the cache). The key is the file's absolute path, size and modification time, the tessellation settings, the
  same information for the `compare_with` file, and a hash of the conversion code (`src/cad/*.py`); if any of them changes, the data is made again.
  When the total exceeds `cache_max_mb` (default 2048), the least recently used entries are deleted (0 or less disables the cache). Shapes made by
  CadQuery code are not cached. The fine triangles of ① used to measure deviations with compared models (see "Deviation from the base model" below)
  are kept in the same place as `.npz`. With compared models, the viewer data with ① ② ③ ④ aligned and the deviations added is also kept there (the key
  is the key of ① plus the path, size and modification time of the compared files, the alignment method and the deviation settings), so opening the
  same set again starts no subprocess at all. The key uses size and modification time rather than a hash of the content (reading a file of hundreds of MB
  on every open alone takes seconds, and a changed file normally has a new modification time).
  Edge polylines are not split into segments shorter than the mesh size hint (`min_mesh_size`, the minimum length of `GCPnts_TangentialDeflection`).
  On a plate with 692 faces and 682 holes the viewer data went from 162 MB to 5.2 MB and the first conversion from 17 s to 9 s (edge coordinates had been 157 MB).
- **Holes and bosses** (`model.features`, `src/cad/features.py`): inward cylinders (`concave` on the face info) are holes and outward ones are bosses;
  faces on the same axis with the same radius that share edges are grouped (only full cylinders, so fillets are not counted). A hole is blind when the
  face beyond its end circle fits inside the circle (a bottom or a drill point), otherwise through. The summary groups them by type, diameter, depth and
  through/blind (up to 12 groups); each feature (axis, faces) is under `features` in the viewer data and faces have `feature` (e.g. `hole:3`).
  The viewer shows e.g. "Hole ⌀5 through" when hovering a face.
- **Non-round holes and holes of closed meshes** (`src/cad/profile_holes.py`): for solids (B-rep) and closed STL alike, an inner outline of a flat face
  is a hole mouth, and the walls parallel to the mouth normal are followed (only walls facing the axis; bosses are not reported). The outline is
  classified as round (`circle`, `diameter`), rectangle (`rectangle`, `width` ≥ `height`), rounded rectangle (`roundedRectangle`, `cornerRadius`),
  regular 5- to 8-gon (`polygon`, `sides`, `acrossFlats`, `acrossCorners`) or other (`other`, size of the bounding rectangle), with `shape`,
  `xDirection` (the x direction of the shape) and `inscribedDiameter` (the largest circle at the center). A face inside the outline beyond the walls
  makes it blind. B-rep round holes stay with the cylinder recognition above (not reported twice). The summary groups by shape and size, and the viewer
  shows e.g. "Hole □20×10 through" or "Hole ⬡6 S13.856 through". Chamfered or tapered mouths (walls not parallel to the axis) are not handled.
- **Digest** (`model.digest`): a 16-character value made from the order and geometry of faces, edges and vertices. Element IDs are positions, so after
  the shape changes the same ID can point at another element; the LLM is told that IDs are valid only for the shape with this digest.

**Comparing with the previous version** (`compare_with`, `src/cad/compare.py`): give the previous version (STEP, IGES, BREP, BIN, or viewer data of
one; viewer data of CadQuery code uses the `.brep` kept next to it) and the result has `diff`: common, added (new − old) and removed (old − new)
volumes by exact B-rep booleans (with a note when common + added != new), holes and bosses added or removed (changed groups only), changes in solid
count, size and element counts, whether IDs still apply (`ids_unchanged`), and warnings (exactly the same volume = the edit had no effect, the solid
count changed, the new shape is not a valid B-rep, etc.). The viewer shows added material in green and removed material in red ("Changes" button);
the triangles of the overlay are not in the result for the LLM. STL and DXF cannot be compared.
The tool description tells the LLM to (1) ask the user (`ask_user_choice`) instead of guessing a missing size, (2) after changing a model with code,
compare with the previous version and check `model.check` and `diff` before saying the edit is done, and (3) fix an unintended change at most twice,
then ask the user.

**Surface analysis (zebra, curvature)** (`src/cad/analysis.py`, `frontend/src/components/cad/surfaceShading.ts`): "Zebra" and "Curvature" on the toolbar
switch the face display (press again for the normal display). Drawing is done by a shader in the browser; the result for the AI does not change
(only a summary in `model.curvature`).

- **Zebra**: black-and-white stripes from where the reflected view ray hits virtual lights. Lights are "Dome" (parallel stripes painted on a dome; the usual
  zebra), "Cylinder" (tube lights inside a cylinder around the model, radius 3 × the model radius) and "Plane" (parallel tube lights on a square panel
  with side 8 × the model radius). For the cylinder and plane, "Horizontal" / "Vertical" sets which way the tubes run. The horizontal cylinder is the
  ceiling and walls of a sideways tunnel (the tube-light reflection used in car-body inspection; ±30 degrees around straight down is a dark floor), the
  vertical cylinder a ring of upright tubes. Every reflection from inside the cylinder hits it, so faces facing any direction get stripes; with the plane,
  reflections that miss the panel are dark. Where stripes are denser than a pixel they fade to the average brightness.
  "Soft" blurs the borders between white and black into a gradual shading (like tube lights seen through frosted glass; the stripes stay where they are).
  "Softness" (0.05–1) sets the width of the change at each border as a fraction of the narrower of the bright and dark bands (at 1 the change reaches the
  middle of the bands; with width 0.5 it is close to a sine wave).
  Pitch, width (share of the light part) and rotation about X / Y / Z (degrees, applied X then Y then Z; the dome and cylinder turn about the
  model center, the plane about its anchor (panel center or bottom tube)) can be changed, and the lights can be fixed to the view (stripes move as you rotate; the rotation axes
  are screen right / up / toward you) or to the model (room lights with world +Z up and −Y in front; the rotation axes are world X / Y / Z). The plane panel's
  anchor is placed at the X / Y / Z distance (model units, same axes as rotation) from a base point. The base point is the origin by default; press "Base point"
  and click on a face, edge or vertex to move it there (the same operation as setting the rotation center; "Origin" puts it back, Esc stops).
  The anchor is chosen with two radio buttons, "Panel center" (default) and "Bottom tube" (the center of the lowest tube; the lower end of the tubes, i.e. the middle of
  the panel's bottom edge, when they run vertically), which makes it easy to place the lights by height above the floor. The tubes are laid out by pitch
  (spacing), not count: for plane and cylinder lights in model units from the base tube (the plane's anchor = panel center or bottom tube, the bottom
  tube sitting half a pitch above the panel's lower edge; for the cylinder the ceiling when horizontal, the front when vertical), measured around the
  tube (radius 3R) for the cylinder; for the dome in degrees of latitude from one at the equator. Defaults: the default plane panel height divided by
  12, and 15° for the dome. Settings saved by older versions (a count) are converted when read (`migrateZebra` in `surfaceShading.ts`).
  The default distance is 3 × the model radius toward you (−Y when fixed to the model, view Z when fixed to the view). The panel faces along the lights'
  front direction. "Reset lights" puts the rotation, base point and distance back to these defaults (the light shape and stripe settings are kept).
  **Saved settings** (the first row of the zebra settings): "Save" stores the current view (camera direction, position, zoom, rotation center, the point set with
  "Rotation center", and the camera pose of "Freeze projection") together with all the zebra settings (light shape, stripes, rotation, base point, distance, size,
  fixing, gloss, blur, boundary lines) under a name, and choosing one from the list goes back to it ("Apply" goes back to the chosen one again, "Delete" removes it;
  saving under an existing name asks before overwriting). The viewer's elements are not kept in the conversation history, so the settings are not chat files or files in
  the working folder: they are kept on the server in one file per user, `<user>.json` in `[cad_viewer] views_dir` (default `${common_data_dir}/cad_views`). The browser lists,
  saves and deletes them with the action `cad_viewer_views` (`app.py` → `viewer_views` in `src/tools/cad_viewer.py`, storage in `src/cad/saved_views.py`) without going
  through the AI (no download is needed). The list is your own and is kept across conversations and working folders (up to 200 per user, names up to 80 characters).
  Positions and lengths are stored with the model center and radius at the time of saving and are converted to the current model's center and radius when applied
  (`frontend/src/components/cad/savedViews.ts`): on the same model they come back exactly, and on another model they give the same direction and the same lighting in
  proportion to the model size (the base point also moves in proportion from the center). The list also shows the model's file name.
  The lights are fixed to the model by default.
  While "Drag to adjust" is on, a gizmo with the X / Y / Z axes of the rotation and position fields (red, green, blue) is shown at the center the lights
  turn about (the anchor for the plane, the model center for the dome and cylinder; it also turns "Show lights" on; Esc stops). Dragging a ring turns the
  lights about that axis (rotation X / Y / Z fields); for the plane light, dragging an arrow moves it along that axis (X / Y / Z from the base point fields).
  The amount follows the mouse at the grabbed point. Dragging or clicking outside the gizmo moves the view or selects as usual; choosing box select,
  the rotation center or a measurement ends it (`frontend/src/components/cad/zebraGizmo.ts`, `CadScene.setZebraLightDragging`, `surfaceShading.dragZebraLight`).
  Broken stripes = a step (G0 break), kinked = a tangent break (G1), a sudden change of bend = a curvature break (G2).
  "Show lights" (the checkbox on the line above "Drag to adjust") draws the lights in 3D (`ZebraLightGuide`): their shape (a sphere of radius 3R for the dome, a tube of radius 3R and ±4R along the axis
  for the cylinder, a panel with side 8R for the plane; R is the model radius; the shape itself is very faint), the center line of each tube (bright
  stripe) on it and the axis (arrow; for the plane, from the panel toward the model; the plane also gets a mark at the base point and a line from it to the panel center). The lines use the same shader formula as the model (with
  `ZEBRA_LINES` defined to draw center lines instead of bands; wide bands would hide the model), so pitch, width, rotation, position and the
  view / model fixing show up as they are. Zoom out to see all of it. Lines on the near side are drawn faint
  and the far wall strong so the stripes on the model stay visible.
  "Freeze" remembers the camera orientation at that moment and keeps computing the stripe reflection (and lights fixed to the view) from it, so the
  stripes stay stuck to the surface when you rotate the view (shading and the gloss highlight still follow the current view; `frozenQ` of
  `updateSurfaceUniforms`, `uReflEye` in the shader). Turning it off goes back to the current view.
  The gloss key light (fixed to the view, upper left toward you by default) can be turned about the view axis through the screen center with
  "Gloss light °" (degrees counterclockwise from the default position, -180 to 180; its distance from the model center and tilt toward you stay
  the same). "Gloss light tilt °" (0 to 85, default 49) sets how far it is tilted from the line of sight. The highlight appears on faces facing
  halfway between the light and the line of sight, so turning never changes how faces facing the screen shine; lower the tilt to put the
  highlight on flat faces facing the screen (0 shines straight on from behind you). The AI uses `gloss_light_tilt_deg`.
  "Gloss diffuse" (0 to 1, default 0.4; AI: `gloss_diffuse`) brightens faces turned toward the light gradually, like a lamp (the mirror highlight
  only appears on faces that bounce the light into your eye, so broad slanted faces change through this; darker areas get more so the stripes keep
  their contrast; 0 leaves only the mirror highlight). With gloss on and "Show lights" or "Drag to adjust", an outer
  circle (35% of the shorter side of the 3D view, the same size whatever the tilt; a 2 px orange band over a dark outline so it shows on light backgrounds and on the model) and the light (a yellow ball) are drawn at the center of the screen
  (the light is fixed to the view, so they do not follow the model). The ball sits on the sphere the light can move on: on screen its direction
  from the center is the turn and its distance from the center is the tilt (the ratio to the circle radius is the sine). While "Drag to adjust" is
  on, dragging the ball changes both (like a trackball: center = straight on, near the circle = from the side; `GlossLightGizmo`). The viewer AI sets the same angle with `gloss_light_deg` of the `zebra` op.
  Right of the circle a vertical line (a blue band) with a blue ball (bottom = 0, top = 1) is drawn; while "Drag to adjust" is on, dragging the ball up / down changes
  the gloss diffuse strength separately from the direction.
  When a split pane shows ② ③ ④, "Overlay ① borders" appears. It draws that pane, clears the depth, draws only the depth of ①'s surface and then draws
  the borders between ①'s white and black stripes at the same depth ("Line color", red by default; "Line width (px)" in CSS pixels, 0.5–10, default 0.5,
  shared with the borders overlaid on color maps; `ZebraBaseLines`, with `ZEBRA_EDGES` defined in the
  shader to draw borders instead of bands). The lines of ①'s visible surface appear whether ① is behind or in front of ② ③ ④, so the offset between
  the lines and the stripes shows how the surfaces differ.
- **Zebra overlay**: "Zebra overlay" on the settings row of the curvature, deviation, 3-point gauge and stoning color maps overlays zebra stripes on the
  color map. "Stripes" darkens the dark bands (read the colors in the bright bands); "Borders" draws black lines on the borders between white and black.
  The lights, pitch, width, rotation, freezing and so on come from the zebra settings (`ScalarDisplay.zebraOverlay`). "Freeze" is also shown while overlaid.
- **Curvature**: mean, Gaussian, max / min principal curvature and curvature magnitude (max |k|) as a rainbow color map with a legend at the bottom right.
  The sign is "convex toward the outward normal = positive" (+1/R on the outside of a sphere, −1/R inside a hole). The range can be typed in Min / Max, and
  "Auto" sets it again from 2-98% of the values (centered on 0 except for the magnitude). The value and radius of curvature under the mouse are shown below.
  Values (legend, callouts, value under the mouse) have 4 significant digits and use exponents below 0.0001 (`2.5e-7`), so surface-defect-level
  curvatures are not rounded to 0.
- **Out-of-range colors**: in every color map (curvature, deviation, 3-point gauge, stoning), "Out-of-range colors" in the settings row (on by default)
  paints values above the maximum bright magenta and values below the minimum very dark blue (change the colors with "Below" / "Above"; when off
  they keep the end colors of the range). The legend gets small boxes of those colors at both ends.
- **How the values are made**: when the subprocess makes the viewer data, it adds per-vertex normals (int16) and principal curvatures k1 ≥ k2 (float32)
  as `analysis` (14 bytes per vertex). For B-rep, exact values are evaluated per face with OCP's `BRepLProp_SLProps` at the UV of each triangle vertex
  (normal and curvature sign flipped on reversed faces), and only singular points (sphere poles etc.) are estimated from the mesh (`method` `exact` / `mixed`).
  For STL, vertices at the same position are merged and curvature is estimated from the differences of vertex normals (Rusinkiewicz 2004, `method: mesh`).
  The display normals of an STL average only the connected triangles within 40 degrees of each other (creases such as box corners stay flat).
  `[cad_viewer] surface_analysis = false` turns it off (the buttons are not shown). It takes about 6 seconds for a 1-million-triangle STL, and B-rep
  tessellation becomes 10-20% slower.
- **Opening large assemblies faster**: for repeated parts (the same shape at another placement) the face and edge information, triangles and
  volumes are computed once and moved for the others (`_Repeats` in `src/cad/export_mesh.py`; scaled or mirrored placements are computed
  directly). The product attributes of a STEP file are read by scanning the text with a regular expression and keeping only the entities needed
  (`_ProductEntities` in `src/cad/step_p21.py`). A CAD file with 2,000 faces or more (`_DEFER_TOPOLOGY_FACES` in `src/tools/cad_viewer.py`; no compared
  models, no `compare_with`) opens before its holes, outer boundaries, connected faces and local axes (`src/cad/topology.py`) are found
  (`topologyDeferred` in the viewer data). Another process (`complete` of `run_cad.py --topology`) finds them right after opening, and the viewer
  receives them through `cad_viewer_topology`. Until then the bar at the bottom says so, and selecting holes and outer boundaries, Sew, connected
  faces and local axes are not available (everything else is). Confirming waits for them; closing stops the search. The completed data goes
  into the cache, so the next opening has everything from the start. When `select` asks for holes or outer boundaries, they are found before opening.
  The log shows the conversion time per step (`converted a … MB file in … s (seconds per step: …)`, `src/cad/timing.py`): `transfer` is the time
  OCCT takes to build the shapes, `mesh_retry` the time to tessellate again more coarsely when the triangles exceed `max_triangles`.
- **CAD makes it when chosen** (`[cad_viewer] surface_analysis_on_open = false`, the default): a CAD file (STEP, IGES, BREP, BIN) opens with the display
  tessellation (`angular_deflection_deg`) only, without the fine zebra triangles (`analysis_angular_deflection_deg`) and the per-vertex normals and
  curvatures (`analysisDeferred` in the viewer data). In assemblies with many parts the fine triangles are several to ten times the display ones, and
  their normals and curvatures, the hole search, and writing and sending the viewer data took most of the opening time (an assembly of 8,800 faces and
  800 parts: 2.1 million → 0.3 million triangles, conversion subprocess 36 s → 15 s, viewer data 101 MB → 28 MB). When zebra, curvature, 3-point gauge or
  stoning is first chosen in the viewer (button, viewer AI or restoring the last state), `cad_viewer_analysis` (`surface_analysis_viewer_data` in
  `src/tools/cad_viewer.py`) makes the viewer data from the file again with the fine tessellation (kept in the cache, so it is quick the next time),
  replaces the data and package of the open viewer, and the browser fetches the same `data_id` again and rebuilds the scene. The viewer stays usable
  meanwhile, with a note in the bottom bar (zebra uses the normals of the display triangles until the data arrives). Face, edge, vertex and part IDs
  do not depend on the tessellation, so selection, colors, hidden items and attribute edits stay, and reversed normals (`edits.normal_flips`) and the
  sewing tolerance are applied to the new data. Holes and outer boundaries come from the triangles and may get new IDs, so, as with sewing, selected
  or hidden holes and boundaries are dropped. Views with compared models (`compare_models`) or a previous version (`compare_with`), and STL (computed
  on the display triangles), make it when opening. `surface_analysis_on_open = true` makes it when opening for all (the earlier behavior).

**Outer panel surface defects (3-point gauge, stoning)** (`frontend/src/components/cad/panelInspection.ts`): reproduces on the display triangles the
appearance check of car outer panels (doors, hoods, ...) where a pressed part is checked with a 3-point gauge or a stone (the same idea as the Surface
Defect Map of ZEISS INSPECT, formerly GOM Inspect, and Three Point Gauging / virtual stoning of AutoForm and JSTAMP). Open it with "3-point gauge" or
"Stoning" on the toolbar; values are drawn as a color map (green within ± threshold, lows = negative light blue to blue, highs = positive yellow to red).
It does not change the return value to the AI (the screenshot taken when confirming with an instruction shows it). Range, value callouts and
"values of all models" work as for curvature and deviation.

- **Apply / Cancel**: changing a setting does not compute; values are computed when "Apply" is pressed (while settings are changed but not computed,
  "Apply" is highlighted and "Settings changed" is shown; the previous result stays until then). "Cancel" stops a running computation. The AI's
  `panel_check` applies automatically after setting the values.
- **Parallel computation** (`frontend/src/components/cad/panelCompute.ts`, `panelWorker.ts`): the computation runs in Web Workers off the page's thread;
  CPU count − 1 workers (at most 6, 3 on low-memory devices) are split among ① ② ③ ④ so ② ③ ④ are computed at the same time, and the analysis points
  of one model are handed out 1500 at a time to the workers of its group (cancel stops handing out the next batch). Workers keep the mesh index, so it
  is not rebuilt the second time; closing the analysis stops the workers and frees their memory.
- **Cache**: results are kept by the combination of shape (an id made from vertices and triangles), alignment transform, settings and region, in the
  browser's memory and in IndexedDB (`locohane-cad-panel`; above 512 MB in total the least recently used are removed). The same combination is read
  without computing, also after switching kinds, setting values back or reopening the viewer ("saved result" is shown in the status).
- **Selected faces only**: when on, values are computed only on the selected faces of ①, and on ② ③ ④ only where the matching point of ① (found as in
  "Diff to ①" below) lies on those faces (faster than the whole surface). Without selected faces it asks to select faces of ① first. Turning it on with faces
  selected remembers those faces, clears the selection and returns the selection mode to Normal (so the selection color does not hide the color map).
  Pressing "Apply" with faces selected does the same.
- **CAD faces (STEP, IGES, ...)**: flat and gently curved CAD faces are shown as large triangles with vertices only at their corners. Heights inside
  them are found through a triangle index (large triangles go to a 16× coarser grid), and a hit on a far part of a large slanted triangle is
  searched again near the point. When ① is measured alone ("Shape"), the triangles of the measured faces longer than 1/8 of the pitch are split into
  an n × n patch (`buildPatch`, up to about 60,000 vertices) whose vertices get values too; the viewer draws it over the faces of ① (value callouts and
  the range maximum read the patch). Before, values and colors were per vertex, so the middle of a flat face had no value and the large value read
  at its corners (next to a bend) colored the whole face.

- **3-point gauge**: a rule with the given pitch (distance between the two end pins) rests on the surface; value = center height − mean height of the
  ends (along the outward normal). Convex = positive, concave (low) = negative. For a sphere of radius R it is pitch² / 8R.
- **Stoning**: a flat stone of the given length and width is pressed from outside, centered on the point; the depth the stone does not touch (low;
  the difference to the upper convex hull of the section at the center) is shown as a negative value. "Detect: High" is the height found from the back
  (positive), "Both" the larger one. With a width, the lines at ±width/2 across the direction are read too and the stone rests on the higher one from
  the front and the lower one from the back (tilt across the width is ignored). On convex surfaces, as with a real stone, shallow lows are hidden by
  the curvature of the surface.
- **Direction**: X, Y, Z (world axes), "Two points" ("Click 2 points" picks two points on the model and uses that line; Esc stops; the line is drawn
  in purple), or "Auto (worst)" (0, 45, 90 and 135 degrees; the stone is symmetric so this equals 8 directions; the gauge takes the most concave and
  the stone the deepest value). Every direction is projected onto each tangent plane; compared models get the rotation of their alignment so the
  direction matches ①. An axis nearly parallel to the normal gives no value. Initially the gauge uses X and the stone Auto.
- **Single / Diff to ①**: "Single" measures each model's shape as it is (design curvature is included). "Diff to ①" (available, and initially
  selected, when compared models have deviations from ①) finds, for each point p of a compared model, the matching point q on ①, applies the same rule
  or stone in the same direction and length to both shapes, and uses the difference of the section heights (② − ①). q is found by moving p into ①'s
  coordinates, stepping back by its deviation from ①, and casting the normal line of p onto ①'s triangles (also the opposite way for meshes with
  flipped normals; only where the normals agree with cos ≥ 0.7; no value where ① has no matching point). The direction on ① is ②'s direction moved
  into ①'s coordinates and projected onto ①'s tangent plane. The gauge equals actual minus nominal gauge value and the stone acts as if the nominal
  shape were flattened, so design curvature does not count (① gets no value and is gray); the gap and tilt between the models cancel out in the
  difference of the sections. Earlier versions used the closest-point deviation of each vertex as the section height, so values were disturbed where
  ② runs past the edge of ① (the closest point sticks to the edge and gives a slanted distance), between the two skins of a ① with thickness, and by
  the chord error of ①'s triangles, which gave patterns unrelated to surface defects for models with a gap such as before / after springback. Shrink at
  edges uses the shorter of ② and ①. Values follow re-alignment. A change of the overall bend (curvature changed by springback) is a real difference
  in shape and stays in the values; to see only local dents, use the stone in "Single" (shallow bends do not touch on convex surfaces).
- **Reading a section**: from point p with normal n along direction d, it steps outward (4 steps per side for the gauge, 12 for the stone), predicts
  the next height from the previous two, and reads the height where the line through that point parallel to n crosses the triangles sharing the
  nearby vertices (looked up in a hashed uniform grid), so it follows curved surfaces. Triangles whose normal differs from n by 72 degrees or more
  (back side of thin sheets, walls) are not used. Points beyond the surface edge cannot be read. The display data has vertices per face (per planar
  region for STL), duplicated where faces meet, so the computation first merges vertices closer than 1e-4 of the edge length with similar normals
  (otherwise triangles across those borders cannot be reached).
  For CAD (B-rep with face numbers: STEP, IGES, ...) it only reads faces continuing from the previous point: the difference from the predicted
  height must be within 0.35 times the step (or half the edge length, whichever is larger) and the hit triangle's normal within 40 degrees of the
  previous point's normal (`TRACE_JUMP` and `TRACE_NORMAL_DOT` in `panelInspection.ts`). Steps that cannot be read (gaps between unsewn faces) are
  skipped up to 2 in a row and their heights interpolated linearly (`TRACE_MAX_MISS`). Before, on IGES files with small faces and gaps, the line left its
  own face and hit another face across a gap, a side wall or the back face, so the color map showed height steps between faces instead of curvature
  (meshes are continuous and were not affected). Interpolation to vertices also uses only analysis points on the same face when there are any.
- **Shrink at edges** (on by default): outer panels are often checked near their edges, so where the rule or stone would run off the edge, the
  pitch/length is shortened symmetrically around the center to 98% of the shorter distance to the edge (each side found by bisecting 6 times between
  the last readable step and the next). Where it would be under 10% of the set length (within 5 mm of the edge for pitch 100) there is no value.
  In "Single" the shorter pitch gives smaller values (pitch² / 8R on a sphere), but "Diff to ①" compares as is. When off, the gauge skips directions
  whose ends are off the surface and the stone uses what it reads if each side reaches a quarter of the length.
- **Progress**: while computing, a progress bar is shown at the top left of the 3D view (in split view, under the file name of each pane, for that
  pane's model). When done, the status shows the number of points, the spacing and the seconds taken.
- **Spacing (automatic)**: values are computed at one vertex per grid cell (and rough normal direction) of the spacing; other vertices are filled from
  points within 1.5 spacings weighted by distance (with "Selected faces only", a vertex whose nearest analysis point has no value gets none, so the
  border is sharp). The spacing is not entered but chosen automatically: 1/25 of the length, widened for large areas so a model has about 60,000
  analysis points (never finer than half the edge length). The indexes (merging coincident vertices, grids) use integer hash tables instead of
  string keys. Default threshold 0.01, default 3-point gauge pitch 25, default stoning length 100 (a quarter of the diagonal for models with a diagonal below 400). On a surface with
  800k vertices (one thread) the gauge (X) takes about 1 s and auto stoning with width 20 about 24 s (divided by the number of workers).

**Deviation from the base model, alignment and split view** (`compare_models`, `align`, `src/cad/reference.py`, `src/cad/align.py`): the shape of
`file_path` (or `code`) is **① the base model** (the nominal CAD etc.). Give up to 3 models to compare (scanned STLs, other versions; STEP, IGES, BREP, BIN,
STL or viewer data) as `compare_models` (**② ③ ④**), and the tool computes, for each of ② ③ ④, the signed distance from every vertex to the surface of ①
(deviation; positive = on the side of ①'s outward normal = extra material), and the toolbar gets "Deviation" and "Align". Every feature that needs a
comparison (deviation, alignment, deviation per selected face) always uses ① as the base, however many models there are; ② ③ ④ are never compared with
each other. Unlike `compare_with` (B-rep booleans with the previous version), it works between STLs and between STL and CAD.

- **Loading**: the viewer data of ① ② ③ ④ and the fine triangles of ① used to measure deviations (when ① is a STEP, IGES, BREP or BIN file;
  tessellated with `[cad_viewer] reference_deflection_ratio`; `run_cad.py --base-surface`) are made in separate subprocesses, up to
  `[cad_viewer] parallel_loads` (default 3) at a time, so the wait is about that of the slowest one. The fine triangles of ① are cached too and passed to
  the deviation / alignment step (`run_cad.py --compare`) as `base_surface_file`, so the CAD file of ① is not read twice (before, ① ② ③ ④ were read one
  after another and ① was read again while computing deviations). When they are not passed (① from CadQuery code etc.), `--compare` makes them.
  First open with ① a STEP (1,940 faces) and ② an IGES: about 147 s to about 70 s. A large IGES or STEP can use several GB of memory each; lower
  `parallel_loads` when memory runs short (1 loads them one at a time, as before).

- **Deviation display**: "Deviation" draws on ② ③ ④ the values within the tolerance (±, `[cad_viewer] deviation_tolerance`, default 0.1, editable) in green,
  material outside in yellow to red and inside in cyan to blue (the range and tolerance are shared by all models). The range is the min / max fields or
  "Auto" (1–99% of the values of all models, at least 3 × the tolerance). While overlaid, the faces of ① are not drawn (so the parts inside ① are not
  hidden; the edges are drawn), and the deviation under the mouse is shown like "② deviation +0.12".
- **Split view**: "Split view" in the toolbar splits the view left / right into 2–4 panes, top / bottom into 2–4 panes, or into 2 × 2 panes (only layouts
  with no more panes than models are offered). The field at the top left of each pane chooses the model shown in it (① ② ③ ④; ①②③④ in order at first).
  The view (rotation, pan, zoom, view buttons) is shared by all panes: dragging in any pane moves them all. Like ①, faces, edges,
  vertices, holes and outer boundaries (and parts) of ② ③ ④ can be selected by clicking and box selection, and measurements (R, distance, plane distance,
  3-point arc; values in ①'s coordinates), the rotation center and the zebra base point can be picked on them. In a split pane the pane's model is used;
  when overlaid, the lower-numbered model wins (① → ② → ③ → ④; if it has nothing there, the next model; box selection takes the first model with elements
  in the box; hidden models are skipped). Tags and descriptions of selected elements carry the mark ②③④. Datum picking, hiding elements, color changes,
  same color / part, connected faces and select all are for ① only. Measurement texts go over the pane last clicked for measuring.
  How: ② ③ ④ use the same drawing, picking and highlighting code as ①, with the per-model state (`MODEL_FIELDS` in `CadScene`) swapped in by
  `withModel`; picking runs in that model's coordinates (`withPick`: the group transform is removed and the camera is placed in that model's frame).
  Selected elements carry `model` (1–3). Zebra and curvature are shown on ② ③ ④ with the same lights, range and colors as ① (curvature from each model's principal curvatures; "Auto" uses the values of all models). Compared models are drawn opaque in split panes. Drawing
  splits one canvas per pane (scissor) and separates the models by three.js layers (① = 0, ② ③ ④ = 1–3; `CadScene.setSplit`). ArcballControls gets
  the position within the pane where the pointer went down (`getCursorNDC` is replaced). Measurement texts and PMI labels are put over the first pane showing ①.
- **Alignment**: `align` is `none` (default, keep the coordinates) or `bestfit` (best fit each of ② ③ ④ to ① when opening). In the viewer's "Align" (right
  panel), choose "Align" (All, ②, ③, ④) and then "Best fit" (the whole compared model onto the surface of ① by point-to-plane ICP; it tries the current
  position and 4 placements matching the centroid and principal axes and refines the best; the candidates are compared by a robust score, the mean distance
  capped at 2% of the diagonal with orientation mismatches counted at the cap, and the current position is kept when it is within 10% of the best, so a
  near-symmetric shape does not jump to a 180° turned candidate). "① faces" next to it chooses which faces of ① the compared model is fitted to: "By
  orientation" (default, request `bestfit_side: "auto"`) uses only the faces of ① whose orientation matches the compared surface (a 6D index of position and
  normal, normal dot product 0.5 or more), so a one-sided scan or FEM result fits the front face instead of snapping to the back of the sheet. The side of
  the compared surface is taken from the current position when 70% or more of the points near ① (within 1% of the diagonal) agree (or all disagree), and
  otherwise from the triangle winding of the file; if fewer than 30% of the points find a matching face it falls back to both sides. "Both sides"
  (`"both"`) ignores orientation (previous behavior). The result's `surface_side` (`front`, `back`, `both`) and `side_by` (`current`, `file`, `fallback`)
  tell which was used and how. A compared model that starts near the back of ① is judged reversed (start from a rough alignment). `align: bestfit` when
  opening also uses "By orientation". "Fit selected faces" (local best fit with only the selected
  faces of ①, from the current position; when ① is CAD such as STEP, IGES or BREP, it selects triangles of the mesh the viewer made for ① instead of
  surfaces: a normal click selects all triangles of that face, a box selection only the triangles inside the box, and the selected triangles are
  overlaid in the selection color; only those triangles (`triangles`) are used for the fit), "Align by datums" with datums A, B, C and an optional D (best fit roughly first), "Position when opened" (the aligned position if aligned on opening) or
  "File coordinates" (the coordinates as written in the file). The coordinates of ① do not move; the compared model is moved by its transform (that model → ①), so selection, measurement and
  box selection coordinates stay the same. The selected faces and the datums are given on ①, so those two compute the transform that puts ① onto the
  surface of the compared model and invert it.
  - The datums are the point datums A–D (D optional) and, in separate slots, the datum holes "Hole 1" and "Hole 2" (optional, up to 2). Press the button and
    click ① (A–D pick a point, Hole 1 / Hole 2 pick a hole; Esc stops; the datums are shown as named marks). A **point** puts the surface around the clicked
    point ("Pad R"; default `[cad_viewer] datum_pad_radius`, 0 = 1/50 of the diagonal), only the part connected to the point, onto the surface of the compared
    model (a checking-fixture pad). A **datum hole** takes the center, axis and measured diameter of a clicked hole rim (a hole of an open shape), circular edge
    or cylindrical face, and stands a round pin ("pin ⌀"; the hole diameter at first) on the axis of the same hole of the compared model. Like the hole
    selection, the corresponding hole is found by detecting holes one by one on the compared model too (`find_hole_candidates` and
    `fit_reference_hole` in `src/cad/align.py`): around the predicted center (within 3 hole diameters or 2% of the model size perpendicular to the
    axis), each connected open edge (an opening without walls, as in sheet-metal surfaces and scan STLs) and each cluster of wall points parallel to the
    axis gets an outlier-robust circle fit (geometric fit with Tukey weights, `_robust_circle`); those within 25% in diameter, with residuals within 12%
    of the radius and covering at least 6 of 8 directions become candidates, and the one with the nearest center is used. Jagged edges of ATOS-like
    scans and small scan gaps nearby do not shift the center. Before, all wall and edge points within 2.5 radii were fitted with one circle, so a nearby
    opening or edge could shift the center by several mm (more than the pin clearance) and the alignment rotated or shifted badly. Within the clearance ((hole − pin) / 2) the hole can move; beyond it the rim is pushed onto the pin. A pin larger
    than the hole aligns the centers without clearance. The result shows the offset of the hole center from the pin axis, the clearance and the diameter of
    the hole of the compared model. Rectangular, rounded-rectangle and regular-polygon holes (and round holes of closed meshes) are taken with their shape
    by clicking the hole wall or rim. The first pin diameter is the thickest pin that fits (the short side of a rectangle, across flats of a polygon); within
    the hole shape shrunk by the pin radius the hole can move (the clearance differs by direction), and beyond it is pushed back. The hole center on the
    compared model is found like a round hole: the holes around are found one by one, the same shape (oriented as the target hole) is fitted robustly
    (`_robust_profile_center`), and the nearest hole whose shape fits is used (if none is found, all nearby points are fitted together). A slot with
    straight sides (not an ellipse) is taken as a rounded rectangle whose corner radius is half its width; a round pin as thick as the width fixes only
    the width direction and can slide along the slot (with a round hole and a slot, the slot pin fixes only the rotation about z). The marks draw the pin
    circle and the hole outline.
  - "Priority" (default): Hole 1 (round pin) fixes 2 and Hole 2 (second pin) 1 degree of freedom; then the pads A, B and C, in this order, each push
    at one point along their normal (1 each; like a checking fixture or the RPS of GOM Inspect, the pins locate the part before it rests on the clamps).
    Degrees of freedom still free after that are fixed by the tilt of the pad of A (2) and of B (1) (so A fixes up to 3, B 2 and C 1). Prioritized least
    squares: directions fixed by an earlier stage do not move later. Two holes and three clamps seat the part on all three points (before, A fixed 3 by
    the local tilt of its pad, so B and C floated on a warped part); without holes and with A, B and C on different faces it is the 3-2-1 (plane, line,
    point); with A, B and C on one face and no holes the rest stays where it is. D joins the last stage with a lower weight
    (`[cad_viewer] datum_d_weight`, default 0.3) and does not move what earlier stages fixed. In each stage, directions weaker than 1% of the strongest
    direction of that stage alone (leftovers of rows that nearly repeat directions already fixed, such as B after two holes and A, or a pin touching
    the end of a slot) are not fixed (`PRIORITY_MIN_SHARE`; before, they were divided by nearly zero eigenvalues, the part turned far, and the holes
    left the search range with a "no hole was found" error). One iteration moves at most 0.05 rad and 2% of the diagonal.
    While a round pin touches the hole edge, it is held not only in the push-back direction but also along the edge (`_pin_lock_rows`).
    Fixing only the push-back direction let later stages (hole 2, pads) use the direction along the edge, and in a round hole with a small
    clearance a small move along the curved edge digs the pin in a lot; this repeated without settling, and hole 1 could turn red while pads
    A and B matched. For hole 2, the push-back becomes a least-squares fit of what the rotation can move (no over-rotation when the distance
    between the holes does not match).
  - A datum hole without a matching hole on the compared model is not an error: the alignment goes on with the other datums (as far as the priority
    allows) and the result says the hole was not found within N of the pin (`unused_datums`, `found` and `search` of each hole). Only when no datum can
    be used is it an error (which hole was not found within which distance of the pin).
  - **Pins & clamps** (on by default, remembered per set of models): draws the round pins in the datum holes (a cylinder of the pin diameter with a
    collar) and the clamps of the datums (a disc of the pad radius and a stem along the outward normal of ①) as shapes in the coordinates of ①.
    Those the alignment could not hold are red (a hole without a match, or a hole center farther from the pin axis than the clearance plus the
    deviation tolerance; a point whose mean pad deviation exceeds the tolerance; `datumFailed` in `cadData.ts`). In split view each pane shows the
    result of its model (no color on the pane of ①); in a single view one is red if any compared model failed it, and its name shows which models
    (✕②③) (`CadScene.buildFixtures`: per-model sets on layers 0–3, the single-view set on layer 7). The result list shows those datums in red too.
    Pressing the button of a datum that is already set removes only that datum.
    "Average": all datums get the same weight in one 6-DOF least squares (averaging). The weight of a datum does not depend on its number of points.
  The computation is app.py's action_callback `cad_viewer_align` (`align_viewer_model`; `models` in the payload chooses the models; numpy and scipy's
  cKDTree in a thread of the app). The deviation values of each model are written to `_tmp_` as float32 and the browser fetches them by
  `GET /locohane/cad/data/{id}` (deleted when the viewer closes). Outlier correspondences (missing scan data, fixtures in the scan, etc.) beyond 3 × the
  median residual (MAD) are dropped.
- **Overlay**: the compared models are overlaid on ① translucently from the start (also toggled by "Overlay compared models" in "Align" in the right
  panel, with an opacity field).
- **Compared models (sidebar)**: ① the base model and ② ③ ④ the compared models are listed like assembly parts to show / hide (also all at once) and
  recolor. At first ① green, ② red, ③ blue, ④ yellow. ①'s color replaces the file colors and the default color; per-face / per-part colors and the selection /
  hover colors still show. Hiding ① also removes it from picking and box selection. A compared model that could not be read is shown with ⚠ and the reason.
  Colors and visibility are not returned to the AI (`CompareSection` in `CadSidebar.tsx`). ② ③ ④ have only triangles, so the creases of 20° or
  more and the boundary are drawn as their edges (with "Edges" on, also over the faces, in the theme's edge color like the edges of ①). Unchecking "Faces" shows ② ③ ④ as wireframes too (only the lines, in the model's color). Checking "Hide edges of ② ③ ④" (in the sidebar while a compared model is shown; off at first) hides the edges of ② ③ ④ and leaves only the edges of ① (also in every split pane; `CadVisibility.compareEdges`). In split view, "Show edges of ① in the ② ③ ④ panes" also appears; checking it overlays the edges of ① on the ② ③ ④ panes (edges behind the faces of ① stay hidden, as in the ① pane) and also checks "Hide edges of ② ③ ④" (`CadVisibility.baseEdges`; the in-viewer AI uses `compare {base_edges}`). "Make ①" on a compared model reopens the viewer with
  that model as the base model ① and the current ① as the compared model in its place (②, ③ or ④); deviations are recomputed against the new ①, and if the
  models had been aligned they are aligned again by best fit; selection and color changes start over. When ① has no original file (CadQuery code etc.),
  its viewer data becomes the compared model. The AI's result says that the models were swapped and gives the current ① ② ③ ④ (`swap_models` in
  `cad_viewer.py`; the viewer sends the compared model's position 0–2). The in-viewer AI can put ① ② ③ ④ in any order and reopen the viewer with
  `reorder_models {order}` (order[k] = the current model to put at the new k-th place, 0 = ①; e.g. [1, 0, 2] swaps ① and ②, [2, 0, 1] gives ③, ①, ②;
  the viewer sends the order to `swap_models` as a list).
- **Edge colors in wireframe**: when "Faces" is unchecked, edges are drawn in the color of the adjacent face (file color, changed color, or ①'s color).
- **Closest points**: sample points on ①'s triangles (1/400 of the diagonal apart, up to 4 million) in a KD-tree give 8 candidates, and the exact closest
  point on those triangles (Ericson's method) gives the distance. When the closest point is on an edge or corner, the sign comes from the triangle whose
  normal agrees best with the offset, or else from the pseudo-normal of the corner. When ① is CAD (the original file, or the `.brep` next to it for
  CadQuery code), the surface of ① used for deviation is tessellated finer than for display (`[cad_viewer] reference_deflection_ratio`, default
  0.0002 × the diagonal; the chord error becomes deviation error) and kept as `baseSurface` in the viewer data (not sent to the browser). The deviation of a compared
  model is measured at the vertices of its display triangles (they lie on the shape; `base_chord_tolerance` in the result). With 1 million triangles: index 2.5 s, best fit
  2 s, deviation of all vertices about 3 s.
- **Elements selected on ②③④**: `selected_count` in the result counts all models and `selected_by_kind` counts ①; when anything is selected on
  ②③④, `selected_by_model` (`{"①": {...}, "②": {"face": 2}}`) is added. `selected` in the selection file lists the elements of ②③④ too, with `model`
  (②③④); their data (center, normal etc.) is in that model's own coordinates and `to_base_transform` is the 4×4 matrix to ①'s coordinates. `items` of
  measurements also carry `model` for elements of ②③④.
- **Returned to the AI**: `comparison` in the result has the file of ① (`base`), the tolerance and `models` per compared model (`model` = ②③④, file,
  alignment [method, RMS, inlier ratio, translation, rotation angle, 4×4 transform = that model → ①], deviation statistics [area-weighted min, max,
  mean, σ, RMS, 95th percentile of |deviation|, area ratios within / outside / inside the tolerance; the tolerance is the viewer field's value], and the
  deviation per selected face of ① [up to 50 faces; triangle centroids of the compared model whose nearest point on ① is on that face]; `error` for a model
  that could not be read). A re-aligned position and deviation are also kept in `comparisons[i].deviation` of the automatically saved viewer data
  (reopening starts from that position).
- **How it works**: each compared model is read the same way as ① (`_viewer_data_from_file`: subprocess `run_cad.py --file` and the cache); after ①
  is turned into viewer data, another subprocess (`run_cad.py --compare`) adds their positions aligned to ① and the deviations (that result is also kept in the "Cache" above and used when the same set is opened with the same
  settings; not when ① is viewer data or CadQuery code, or when a model could not be read).
  The viewer data's `comparisons` (in the order ② ③ ④; `{source, inputPath, error}` for one that could not be read) has each model's viewer data (mesh,
  edges, vertices, faces, edgeList, vertexList, parts, holes, outers, analysis etc., the same form as ①), the given file `inputPath` and `deviation` (values,
  transform, record, statistics). CAD compared models have exact B-rep normals and principal curvatures like ①. In the package for the browser, their
  arrays and lists are split into bytes and chunks like ①'s. If a compared model cannot be read, the shape is still shown and that model's `error` tells it. A DXF (2D) cannot
  be a compared model. Viewer data of an earlier version with `reference` / `deviation` (deviation on ①'s vertices, the opposite direction) does not use them.

**STEP attributes and PMI** (`src/cad/step_xcaf.py`, `src/cad/step_p21.py`): for a STEP file the viewer data has `step`, and `model.step` has a summary
(AP and edition, originating system, PMI counts and up to 20 PMI texts, attribute counts and names, materials, layers, warnings).

- **Header**: AP203 (`CONFIG_CONTROL_DESIGN`), AP203 ed2, AP214 (`AUTOMOTIVE_DESIGN`) or AP242 from `FILE_SCHEMA`, and the AP242 edition
  (schema version 1 = ed1, 3 = ed2, 4 = ed3); author, organization, originating system etc. from `FILE_NAME`.
- **Products and attributes**: product id, name and description, and the `PROPERTY_DEFINITION`s on its `PRODUCT_DEFINITION` (the CAx-IF User Defined
  Attributes way; strings, numbers and numbers with a unit), materials (`material property`) and validation properties (`geometric validation
  property`; `step.warnings` tells when the volume written in the file differs from the geometry). In an assembly they are copied to the parts
  (`parts[].product`, `attributes`, `material`). OCCT cannot list user-defined attributes from Python and does not write them, and it takes any string
  attribute on a product as its material, so these are read from the P21 text directly (standard library only).
- **PMI**: dimensions (type, value, upper and lower tolerances, tolerance class), geometric tolerances (type, value, material condition, datums) and datums
  are read with OCCT's XCAF (`SetGDTMode`), and the faces, edges and parts they are on are converted to viewer IDs (`pmi` on the face info, e.g. `dim:0`).
  Texts look like `⌀10 +0.1/-0.05`. OCCT 7.9 does not convert dimension values (it does convert tolerances) in STEP files whose length unit is inch etc.,
  so when the ratio between diameter / radius dimensions on cylinders or spheres and the geometry agrees, length dimensions are converted to mm
  (`step.pmi_units_note`; nothing is converted when no dimension can be checked).
- **Layers**: layer names and the parts and faces on them.
- **Text**: `\X2\`, `\X4\`, `\X\` and `\S\` encodings are decoded (Japanese names and attributes). Files that write non-ASCII as raw UTF-8 are also read,
  and Japanese names in STEP files written by CadQuery (double UTF-8) are repaired.

The viewer's side panel shows the STEP AP and edition, originating system and warnings, the PMI list (click to select the faces etc. a dimension or
tolerance is on and zoom to them in the current direction, with the rotation center there), and the attributes and material of the product of the selected part (or the only product). Attributes can be edited, added and deleted,
and are returned on confirm, close and save (`attribute_change_count` in the result, `attribute_changes` (`{product, name, from, to}`) in the selection
file, and in the viewer data saved automatically).

**Saving STEP**: when the original is STEP, the original file is read again into an XCAF document with the same settings, the viewer's colors and hidden
parts are applied (hidden parts are removed as instances, and definitions no longer used are removed too) and it is written. OCCT writes PMI, layers and
validation properties; user-defined attributes (as edited), materials and the original header's author, organization, originating system and
authorization, which OCCT does not write, are added to the P21 text (preprocessor `Locohane 3D viewer (Open CASCADE)`). Non-ASCII characters are written
as `\X2\`, so the text is ASCII only. The schema is `[cad_viewer] step_write_schema` (`auto` = the same as the original, AP214 when the original is not STEP or its version is unknown).
PMI can only be written in AP242; when writing AP203 / AP214, or when OCCT cannot write the PMI (some PMI written by real CAD systems, such as NIST CTC-01),
the file is written without PMI and `notes` says so (the original file keeps its PMI). Saving from other sources (IGES, BREP, CadQuery code) follows the
same schema setting.

**Settings**: `[cad_viewer]` (`enabled`, `timeout_seconds`, `max_triangles`, `linear_deflection_ratio`, `angular_deflection_deg`, `min_mesh_size`, `analysis_angular_deflection_deg`, `stl_region_angle_deg`, `screenshot_enabled`, `screenshot_long_side_pixels`, `step_write_schema`, `cache_dir`, `cache_max_mb`, `hole_topology_tolerance`, `sew_tolerance`, `sew_on_open`, `hole_normal_angle_deg`, `hole_size_tolerance`, `local_axis_lengths`, `local_axis_length_tolerance`, `local_axis_angle_tolerance_deg`, `surface_analysis`, `surface_analysis_on_open`, `reference_deflection_ratio`, `deviation_tolerance`, `datum_pad_radius`, `datum_d_weight`, `datum_hole_edge_fit`, `datum_hole_edge_sigma`, `align_prewarm`, `package_compression`, `parallel_loads`).
It is registered in `[main_agent_tool_guard] allow_entries` so the main agent can call it directly.

**Timeout**: the viewer waits for "Close" for `[cad_viewer] timeout_seconds` (a timeout only for the 3D viewer, default 43200 seconds = 12 hours); after it the viewer
closes and the AI is told the time ran out (color and display changes are not saved automatically). If the user closes the browser without closing the viewer,
the reply being generated keeps waiting this long, so no limit (0 or less) is not recommended (the old default was no limit, and waiting work piled up). The viewer
shows the remaining time when less than 5 minutes are left. When it is shown again on a screen the user comes back to after switching conversations, it waits
at most this long once more from then (`_ask_relay_helper.py`). The conversion before the viewer opens (the subprocess that makes the viewer data) and the export of "Save"
are also cut off after this many seconds (never shorter than `[scripts] timeout`). The old `[user_response_timeouts] show_cad_viewer_seconds` is used only when `timeout_seconds` is missing.
It is not given to sub-agents (it shows something on the screen).

**Out of scope**: CadQuery's own assembly files (`.xml`, `.xbf`), other mesh formats such as OBJ, glTF, PLY and 3MF, selecting vertices of STL,
the STEP AP242 XML format (ISO 10303-3001; the JAMA standard attributes are defined in it, and OCCT cannot read it), compressed STEP (`.stpZ`),
drawing the dimension lines, arrows and note frames of PMI (its presentation geometry; the viewer shows text labels only) and editing PMI, user-defined attributes on faces (shape aspects), and per-instance face colors in an
assembly that uses the same part several times (they go on the definition, so they apply to every copy).

## Automatic tuning loop for prompt assets (evals/)

A mechanism that automatically evaluates the "prompt assets passed to the LLM", such as `system_prompt.md`, `SKILL.md` and tool docstrings,
by running the real local LLM (llama.cpp server), and if there are failures, fixes and re-evaluates them.
Run it from Claude Code, like `/tune-prompt system_prompt`, following the procedure in `.claude/skills/tune-prompt/SKILL.md`.

- Evaluation cases are `evals/cases/<target>/*.yaml`.
  Rule-based judging (`expect`: whether specific tools were called, whether the response contains strings, etc.) and
  free-text `judge` (judging pass/fail by reading the transcript) can be combined.
- `python evals/run_all.py system_prompt` runs all cases serially, and results go to
  `evals/results/<target>/<timestamp>/` (in `.gitignore`, regenerable data).
- With `--instance <instance name>`, it evaluates with the settings of an instance of the settings dashboard
  (`config_overrides.json` and the per-instance `.env`) (`default` if omitted).
- Evaluation runs outside a chat session, so the response language instruction for the default language (Japanese) is added to the system prompt (`evals/run_case.py`).
- **Skill stabilization tryout**: with `--repeat N`, each case is run N times serially, and
  the end of the summary and `tryout.json` show the pass count and verdict per case (passes if every case is N/N; for cases with judge,
  judge by reading the judge of every run). It is for confirming that one pass was not a coincidence,
  and is mandatory for promoting draft skills (promote-skill). The cases and the skills of `--skill-overlay` are copied to a temporary folder
  and fixed at the start, and their hashes (`cases_sha256`, `skill_overlays[].sha256`) are also left in `tryout.json`
  (`tryout.json` is output even with `--repeat 1`).
- `--cases-dir <folder>` runs cases other than `evals/cases/<target>/` (a draft's `evals/`, etc.),
  `--skill-overlay <skill folder>` layers skills on top of the production skill setup with the highest priority,
  and `--results-dir` changes the output location of results.
- `evals/run_case.py` replaces the chat screen calls with stubs in `evals/headless_ui.py`
  and `ainvoke`s the graph of `src/graph.py` directly (no need to start the chat screen server).
- When tuning, snapshots before editing are saved in `evals/history/<target>/`, and
  the changes and reasons are appended to `evals/tuning_log.md`. No commits to git are made.
- Reusing the same mechanism, there is also a `config_timeouts` target that tunes the timeout settings of `config.ini`
  (`request_timeout_seconds`, etc.) by measurement according to the specs of the execution environment
  (`evals/analyze_timing.py` computes recommended values; applying them is manual).

For details, see [`evals/README.md`](evals/README.md) (Japanese).

---

## Settings reference (config.ini)

The comments in config.ini are written in Japanese (authoritative). The settings dashboard shows English descriptions from `admin/ini_catalog_en.py` when displayed in English.

| Section | Key | Meaning | Corresponding environment variable |
|-----------|------|------|------------------|
| `[llm]` | `main_url` | List of LLM endpoints for the main agent (a JSON/Python-style list `[{"base_url":...,"api_key":...,"model":...}]`; several allowed. Each element can optionally add `start`/`end` (the time range it can be used; the unit is hours, minutes as decimals, always specified as a pair) and `provider` (`openai_compatible` default/`llama_cpp`/`vllm`; the kind of inference server, adjusting extension parameter names and thinking field names to the server (`src/llm/dialect.py`); `llama_cpp` also becomes a target of checking free slots with GET /slots before the `round_robin`/`priority_failover` strategies choose it). The list as a whole needs at least one always-available endpoint with both `start`/`end` omitted) | `LLM_MAIN_URL` |
| `[llm]` | `main_routing_strategy` | How to choose when `main_url` has several entries (`round_robin`/`random`/`priority_failover`. `round_robin`/`priority_failover` check free slots with GET /slots before choosing an endpoint with provider="llama_cpp", skip to the next if none, and wait if all are full. Between choosing and the first send, the free slot is reserved so other calls being chosen at the same time do not use it) | `LLM_MAIN_ROUTING_STRATEGY` |
| `[llm]` | `sub_url` | List of LLM endpoints for sub-agents (`dispatch_agent`). Same format as `main_url`. Empty by default (`main_url` is used as is) | `LLM_SUB_URL` |
| `[llm]` | `sub_routing_strategy` | How to choose when `sub_url` has several entries. Same format as `main_routing_strategy`. When a sub-agent has a model specified (`model` of `agents/*.md` / the `model` argument of `dispatch_agent`), only endpoints of that model are candidates under this rule (if none match, `sub_default_model`; if that is not available either, the specification is ignored) | `LLM_SUB_ROUTING_STRATEGY` |
| `[llm]` | `sub_default_model` | The model name used when a sub-agent has no model specified (or there is no endpoint of the specified model, or all are out of their time range) (matched case-insensitively against `model` of `sub_url`). Prevents delegations without a model from being sent randomly when `sub_url` mixes lightweight and high-performance models. If empty, endpoints are chosen without looking at model names as before (ignored if no endpoint matches or all are out of their time range; a wrong name logs a WARNING once at startup). **Also effective when `sub_url` is not set (the setting that inherits the main endpoints): if the main agent is using an endpoint of another model, it is not inherited, and an endpoint of this model is chosen from `main_url`** | `LLM_SUB_DEFAULT_MODEL` |
| `[llm]` | `temperature` | Randomness of generation | `LLM_TEMPERATURE` |
| `[llm]` | `top_p` | Sample only from the top cumulative probability (not specified if empty) | `LLM_TOP_P` |
| `[llm]` | `top_k` | Sample only from the top k candidates (llama.cpp/vLLM extension; not specified if empty) | `LLM_TOP_K` |
| `[llm]` | `repeat_penalty` | Suppress recent tokens from reappearing (llama.cpp extension; sent as `repetition_penalty` to `provider=vllm`; not specified if empty). Effective for suppressing loops of the same wording in thinking | `LLM_REPEAT_PENALTY` |
| `[llm]` | `frequency_penalty` | Uniform penalty on all tokens that have appeared (not specified if empty) | `LLM_FREQUENCY_PENALTY` |
| `[llm]` | `presence_penalty` | Uniform penalty on tokens that have appeared even once (not specified if empty) | `LLM_PRESENCE_PENALTY` |
| `[llm]` | `max_tokens` | Maximum tokens generated per request (unlimited if empty) | `LLM_MAX_TOKENS` |
| `[llm]` | `dry_multiplier` | Strength of the DRY sampler (llama.cpp extension; `dry_*` are not sent to `provider=vllm`; disabled if empty). Works on phrase-level repetition | `LLM_DRY_MULTIPLIER` |
| `[llm]` | `dry_base` | Exponential growth rate of the DRY sampler's penalty with repetition length (not specified if empty) | `LLM_DRY_BASE` |
| `[llm]` | `dry_allowed_length` | Threshold below which the DRY sampler allows repetitions (not specified if empty) | `LLM_DRY_ALLOWED_LENGTH` |
| `[llm]` | `dry_penalty_last_n` | Number of tokens the DRY sampler looks back for repetition detection (not specified if empty) | `LLM_DRY_PENALTY_LAST_N` |
| `[llm]` | `dry_sequence_breakers` | Separators that reset the DRY sampler's repetition detection (list form; an empty list `[]` uses the defaults) | `LLM_DRY_SEQUENCE_BREAKERS` |
| `[llm]` | `enable_thinking` | Turns the thinking (reasoning, `<think>` block) mode of Qwen3-family models on/off (common to llama.cpp/vLLM, sent in `chat_template_kwargs`; if empty, not specified and left to the model/llama-server default) | `LLM_ENABLE_THINKING` |
| `[llm]` | `reasoning_format` | Output format of thinking blocks (`none`/`deepseek`/`deepseek-legacy`; llama.cpp extension, not sent to `provider=vllm`; if empty, not specified and left to llama-server's default `auto`) | `LLM_REASONING_FORMAT` |
| `[llm]` | `reasoning_budget` | Upper limit on tokens usable for thinking (`-1` = unlimited, `N>0` = the limit. Sent as `reasoning_budget_tokens` to llama-server and `thinking_token_budget` to vLLM. llama-server ignores `0` in requests, so to stop thinking use `reasoning_effort=none` or `enable_thinking=false`; if empty, not specified and left to llama-server's default `-1`) | `LLM_REASONING_BUDGET` |
| `[llm]` | `reasoning_budget_message` | Message inserted right before the end-of-thinking tag when `reasoning_budget` above is used up (not sent to `provider=vllm`; nothing inserted if empty) | `LLM_REASONING_BUDGET_MESSAGE` |
| `[llm]` | `reasoning_effort` | Reasoning effort level passed to the chat template (`none`/`default`/`minimal`/`low`/`medium`/`high`/`xhigh`/`max`; llama.cpp extension, common to llama.cpp/vLLM. `none` disables thinking (also sends `enable_thinking=false`, taking precedence over `enable_thinking=true`), `default` is the same as not sending. Accepted values depend on the model's template, and unsupported ones give request errors; if empty, not specified and left to the server default) | `LLM_REASONING_EFFORT` |
| `[llm]` | `reasoning_preserve` | Whether to keep the thinking of past assistant messages in the history sent (sent with `preserve_reasoning`/`preserve_thinking` in `chat_template_kwargs`. When `true`, the thinking of kept past responses is also included in requests (field names: `llama_cpp` = `reasoning_content`, `vllm` = `reasoning`, `openai_compatible` = both); if empty, not specified and left to the llama-server default) | `LLM_REASONING_PRESERVE` |
| `[llm]` | `track_token_usage` | Enables getting token usage (reflected in the chat screen and eval results) | `LLM_TRACK_TOKEN_USAGE` |
| `[llm]` | `request_timeout_seconds` | Timeout in seconds waiting for responses from the LLM server (read/write/pool) | `LLM_REQUEST_TIMEOUT_SECONDS` |
| `[llm]` | `stream_chunk_timeout_seconds` | Timeout in seconds when no chunk arrives during streaming | `LLM_STREAM_CHUNK_TIMEOUT_SECONDS` |
| `[llm]` | `max_concurrent_requests` | Upper limit on concurrent requests to the inference server. 1 or more guards with Semaphore(N) (default 1 = fully serialized); 0 or less is unlimited. Counted across all sessions, occupying a slot only during one generation. Even if `max_parallel` of `[graph]`/`[subagent]` is larger than this value, the excess just waits right before calling the LLM, without errors (waiting time is not counted toward timeouts) | `LLM_MAX_CONCURRENT_REQUESTS` |
| `[llm]` | `round_robin_slots_probe_timeout_seconds` | Timeout in seconds of the GET /slots query itself, sent before the `round_robin`/`priority_failover` strategies choose an endpoint with provider="llama_cpp" (default 3; fail-safe that considers it free if it cannot be checked) | `LLM_ROUND_ROBIN_SLOTS_PROBE_TIMEOUT_SECONDS` |
| `[llm]` | `round_robin_busy_poll_interval_seconds` | Seconds to wait before rechecking when none of the candidate endpoints had free slots under the `round_robin`/`priority_failover` strategies (default 2) | `LLM_ROUND_ROBIN_BUSY_POLL_INTERVAL_SECONDS` |
| `[llm]` | `retry_slot_wait_max_seconds` | Maximum seconds to wait for a free slot when retrying after a communication error or timeout with the LLM (default 300; 0 or less waits indefinitely). After that the app stops retrying and shows an error. Does not apply to the normal wait for a free slot | `LLM_RETRY_SLOT_WAIT_MAX_SECONDS` |
| `[paths]` | `common_data_dir` | Common base directory for the various data storage paths (default `../Locohane_Agent-Settings/data/${instance}`). Writing `${common_data_dir}` in the values of `checkpoint_db`/`memory_dir`/`plans_dir` of this section and the `dir` keys of `[log]`/`[default_workdir]`/`[path_memory]`/`[chat_log]` replaces it with this value (not configparser's standard interpolation but config.py's own replacement). In `common_data_dir` itself and these keys, `${instance}` is replaced with the instance name (the environment variable `LOCOHANE_INSTANCE`, `default` if not set). Local disk only (no UNC paths or network drives) | `COMMON_DATA_DIR` |
| `[paths]` | `skills_dir` | Skills folder | `SKILLS_DIR` |
| `[paths]` | `agents_dir` | Agent kind definitions folder (`agent_type` of `dispatch_agent`) | `AGENTS_DIR` |
| `[paths]` | `project_locohane_dir` | Project-specific extension directories (equivalent to Claude Code's `.claude/`). Automatically detects `skills/` (merged into the scan of `skills_dir`, same names take precedence), `agents/` (merged into the scan of `agents_dir`, same names take precedence) and `LOCOHANE.md` (project-specific instructions; no error if missing) under it. Several directories can be specified in the same list form as `nudge_messages`. Writing an element as a dict `{"dir": ..., "python": ...}` starts only the `.py` scripts under that directory's `skills/` with a dedicated Python environment (takes precedence over `[scripts].python`) | `PROJECT_LOCOHANE_DIR` |
| `[paths]` | `system_prompt_path` | Template of the system prompt for the main agent | `SYSTEM_PROMPT_PATH` |
| `[paths]` | `bin_path` | List of directories where external binary executables are placed (the same list form as `project_locohane_dir`). Lets skills that call bare command names call them even if not registered in the OS PATH (see `src/tools/_subprocess_env.py`) | `BIN_PATH` |
| `[paths]` | `checkpoint_db` | Conversation state SQLite | `CHECKPOINT_DB` |
| `[paths]` | `memory_dir` | Storage root of persistent memory | `MEMORY_DIR` |
| `[paths]` | `plans_dir` | Where the detailed plan Markdown is saved when `create_plan` is passed `detail_markdown` | `PLANS_DIR` |
| `[paths]` | `help_path` | Path of the help Markdown returned by the `help` tool | `HELP_PATH` |
| `[locohane_files]` | `retention_days` | Retention in days of the chat screen's session file directory (`.files/<session ID>/`) (0 or less disables automatic deletion). Deleted per directory | `LOCOHANE_FILES_RETENTION_DAYS` |
| `[locohane_files]` | `cleanup_interval_hours` | Interval (hours) of the automatic deletion check | `LOCOHANE_FILES_CLEANUP_INTERVAL_HOURS` |
| `[elements]` | `dir` | Where attachments and images embedded in answer text are persisted (to show them after resuming a thread or restarting the process) | `ELEMENTS_DIR` |
| `[elements]` | `retention_days` | Retention in days of the above (0 or less disables automatic deletion) | `ELEMENTS_RETENTION_DAYS` |
| `[elements]` | `cleanup_interval_hours` | Interval (hours) of the automatic deletion check | `ELEMENTS_CLEANUP_INTERVAL_HOURS` |
| `[images]` | `max_long_side_pixels` | Upper limit on the long side in pixels when shrinking images before passing them to the LLM (`0` for no shrinking) | `IMAGE_MAX_LONG_SIDE_PIXELS` |
| `[images]` | `jpeg_quality` | JPEG quality (1-95) when re-encoding after shrinking | `IMAGE_JPEG_QUALITY` |
| `[images]` | `inline_preview_max_long_side_pixels` | Upper limit on the long side in pixels of image previews embedded directly in answer text (Markdown table cells, etc.). Delivered through the same session file route as `show_in_chat=True` of `analyze_image`, so it can be smaller than the vision setting, and a separate small value is used to save display bandwidth and disk usage | `IMAGE_INLINE_PREVIEW_MAX_LONG_SIDE_PIXELS` |
| `[images]` | `inline_preview_jpeg_quality` | Re-encoding quality (1-95) of the above previews | `IMAGE_INLINE_PREVIEW_JPEG_QUALITY` |
| `[images]` | `inline_preview_min_long_side_pixels` | Lower limit on the long side in pixels of the above previews. Smaller images are enlarged to this value before embedding (`0` for no enlarging) | `IMAGE_INLINE_PREVIEW_MIN_LONG_SIDE_PIXELS` |
| `[media]` | `max_file_mb` | Size limit (MB, default 50) of one video/audio file passed to the LLM with `analyze_media` (`0` or less for unlimited) | `MEDIA_MAX_FILE_MB` |
| `[scripts]` | `timeout` | Timeout in seconds shared by `run_script`/`execute_python_code` | `SCRIPT_TIMEOUT` |
| `[scripts]` | `python` | Python used to run `.py`. If empty, the Python running the main app (`PYTHON_DIR` of `python_env.bat`) | `SCRIPT_PYTHON` |
| `[scripts]` | `code_execution_enabled` | Enables/disables the `execute_python_code` tool itself | `CODE_EXECUTION_ENABLED` |
| `[scripts]` | `guard_temp_dir` | Folder where `run_script`/`run_script_background` put the write guard (`sitecustomize.py`) only while a script runs (default `${common_data_dir}/script_guard_temp`). Removed when the script ends; anything left by a forced exit is removed when the instance starts (only those older than the longer of `timeout` and `background_max_runtime_seconds` plus 10 minutes). The OS temporary folder is not used | `SCRIPT_GUARD_TEMP_DIR` |
| `[scripts]` | `background_max_runtime_seconds` | Upper limit in seconds before a `run_script_background` job is forcibly terminated | `SCRIPT_BACKGROUND_MAX_RUNTIME_SECONDS` |
| `[scripts]` | `background_job_retention_seconds` | Seconds a finished `run_script_background` job may remain unfetched by `check_script_job` | `SCRIPT_BACKGROUND_JOB_RETENTION_SECONDS` |
| `[scripts]` | `background_min_poll_interval_seconds` | Minimum interval in seconds before `check_script_job` can be called again on the same job (0 or less disables it) | `SCRIPT_BACKGROUND_MIN_POLL_INTERVAL_SECONDS` |
| `[scripts]` | `background_min_poll_message` | Template of the message returned to the LLM when called before the above interval (`{wait_remaining}`/`{job_id}`/`{min_interval}` can be embedded). The default text if empty | `SCRIPT_BACKGROUND_MIN_POLL_MESSAGE` |
| `[scripts]` | `background_inline_wait_max_seconds` | Upper limit in seconds that `run_script_background`/`execute_python_code_background` wait for job completion on the code side without going through the LLM. Only when exceeded is the `job_id` returned and control given back to the LLM | `SCRIPT_BACKGROUND_INLINE_WAIT_MAX_SECONDS` |
| `[scripts]` | `background_progress_push_interval_seconds` | Interval (seconds) at which the elapsed seconds and the end of stdout/stderr are sent directly to the chat for humans while waiting | `SCRIPT_BACKGROUND_PROGRESS_PUSH_INTERVAL_SECONDS` |
| `[scripts]` | `background_job_output_tail_chars` | Maximum characters of stdout/stderr/progress notes when the progress display and `check_script_job`/`stop_script_job`/`read_thread_note` show only the end (shared by the same kind of display under `[subagent]`) | `SCRIPT_BACKGROUND_JOB_OUTPUT_TAIL_CHARS` |
| `[file_tools_limits]` | `search_time_limit_seconds` | Maximum processing time (seconds) of one Glob or Grep call, one sequential Read of a large file, and listing files for a dispatch_agent_batch pattern. When exceeded, the scan stops and the partial result is returned with a note (`scan_stopped`) (default 120) | `FILE_TOOLS_SEARCH_TIME_LIMIT_SECONDS` |
| `[file_tools_limits]` | `grep_max_files` | Maximum number of files whose contents one Grep call examines (default 20000) | `FILE_TOOLS_GREP_MAX_FILES` |
| `[file_tools_limits]` | `grep_max_file_mb` | Maximum size (MB) of one file whose contents Grep examines. Larger files are skipped, and their count and examples are put in the result (default 10) | `FILE_TOOLS_GREP_MAX_FILE_MB` |
| `[file_tools_limits]` | `regex_timeout_seconds` | Maximum time (seconds) the Grep regular expression may spend on one line. When exceeded, that file is skipped (default 2) | `FILE_TOOLS_REGEX_TIMEOUT_SECONDS` |
| `[file_tools_limits]` | `full_read_max_mb` | Maximum size (MB) of a file that Read loads whole and whose lines Glob counts. For larger files, Read reads sequentially up to the lines needed (at most 1,000,000 characters per call, within search_time_limit_seconds) and Glob does not count the lines (default 20) | `FILE_TOOLS_FULL_READ_MAX_MB` |
| `[file_tools_duplicate_guard]` | `enabled` | Enables/disables the guard preventing repeated calls of Read/Glob/Grep/json_query with the same arguments | `FILE_TOOLS_DUPLICATE_GUARD_ENABLED` |
| `[file_tools_duplicate_guard]` | `max_calls` | Number of calls allowed with the same signature (default 1) | `FILE_TOOLS_DUPLICATE_GUARD_MAX_CALLS` |
| `[file_tools_duplicate_guard]` | `carry_over_to_main` | Whether the call history within sub-agents carries over to the main agent's checks | `FILE_TOOLS_DUPLICATE_GUARD_CARRY_OVER` |
| `[main_agent_tool_guard]` | `mode` | Mode of the guard limiting how many times the main agent itself can call built-in tools and skill scripts under `run_script` directly (sub-agents under `dispatch_agent` are not covered). `false` = disabled, `tools_skills_only` = always allow only MCP dynamic tools (`mcp__server__tool` form) and limit everything else, `all` (default) = limit everything including MCP dynamic tools. Prevents hitting the token limit by hammering heavy tools with large token consumption | `MAIN_AGENT_TOOL_GUARD_MODE` |
| `[main_agent_tool_guard]` | `visibility_mode` | Visibility mode when `mode!=false`. Covers the skill list and the notice of built-in tool names that cannot be called (MCP dynamic tool names can be mixed in with `mode=all`). `strict` (default) removes uncallable tools and skills from the lists entirely (if skills were removed, an instruction to have explore choose one from the catalog and delegate running it to worker is added at the end of the list, and the catalog, the names and descriptions of the removed skills, is put only in explore's prompt via `{{skill_catalog}}`, so the main prompt does not grow with the number of skills); `hint` lists them, but shows only the first sentence of the description plus a note to delegate to dispatch_agent for those that cannot be run directly (without knowing what a skill is for, the model does not notice when to use it) | `MAIN_AGENT_TOOL_GUARD_VISIBILITY_MODE` |
| `[main_agent_tool_guard]` | `allow_entries` | Allow list (whitelist). A list of elements `["tool name", max_calls]` or `[["skill name","script file name"], max_calls]`; unregistered tools and skill scripts cannot be called at all from the main agent while `mode=all` (or except MCP with `tools_skills_only`). `max_calls`: `0` = registered but completely blocked, `-1` = unlimited, `1` or more = allowed up to that many times (note that the meanings of 0/-1 are the reverse of the other guards) | `MAIN_AGENT_TOOL_GUARD_ALLOW_ENTRIES` |
| `[graph]` | `implementation` | Implementation of the ReAct loop (`handwritten` or `prebuilt`) | `GRAPH_IMPL` |
| `[graph]` | `recursion_limit` | Maximum iterations of the main ReAct loop (agent -> tools transitions). A cutoff message is shown when exceeded | `GRAPH_RECURSION_LIMIT` |
| `[graph]` | `connection_error_max_retries` | When a communication error with the LLM server (connection failure, 5xx, etc.) is detected, the number of times to put the most recent endpoint on a temporary cooldown, rebuild the graph and retry the same iteration automatically (for the main agent; `0` does not retry, notifies the communication error and aborts) | `GRAPH_CONNECTION_ERROR_MAX_RETRIES` |
| `[graph]` | `max_parallel` | Upper limit on concurrent tool calls of the main agent (ImageAwareToolNode). 1 or more guards with Semaphore(N); 0 or less disables the guard. `dispatch_agent`/`dispatch_agent_batch` do not use these slots (`[subagent].max_parallel` guards them, and while waiting they are shown on screen as waiting) | `GRAPH_TOOL_MAX_PARALLEL` |
| `[graph]` | `token_guard_enabled` | Enables/disables the main agent's token guard (switching to the handoff prompt when the most recent response reaches the threshold) | `GRAPH_TOKEN_GUARD_ENABLED` |
| `[graph]` | `token_guard_soft_threshold` | Token threshold at which the above guard fires. Measured: without this mechanism, tokens per request grew monotonically from 24,833 to 128,000 and stopped at the context limit | `GRAPH_TOKEN_GUARD_SOFT_THRESHOLD` |
| `[graph]` | `handoff_prompt_path` | Path of the Markdown file inserted when the above guard fires, instructing the procedure for handing off to a new chat | `GRAPH_HANDOFF_PROMPT_PATH` |
| `[subagent]` | `max_iterations` | Maximum iterations of the internal ReAct loop of `dispatch_agent` | `SUBAGENT_MAX_ITERATIONS` |
| `[subagent]` | `max_parallel` | Upper limit on concurrent real LLM calls of `dispatch_agent`. 1 or more guards with Semaphore(N); 0 or less disables the guard | `SUBAGENT_MAX_PARALLEL` |
| `[subagent]` | `batch_max_groups` | Upper limit on the number of groups (sub-agents) `dispatch_agent_batch` may start at once. When exceeded, an error is returned without starting jobs. Not the number running at the same time. 0 or less is unlimited | `SUBAGENT_BATCH_MAX_GROUPS` |
| `[subagent]` | `batch_stop_after_unreachable_groups` | In `dispatch_agent_batch`, when the number of groups cut off because LLM timeouts/communication errors continued after retries reaches this number, groups not yet started are not started and are returned as "not started". 0 or less disables it | `SUBAGENT_BATCH_STOP_AFTER_UNREACHABLE_GROUPS` |
| `[subagent]` | `lookup_files_per_agent` | In information lookups (investigations that open files to answer a question), the number of source files one sub-agent may open by itself (default 2; below 1 is treated as 1). When the files to open found by a knowledge search, Grep, etc. exceed this, the sub-agent returns the file list without reading them, and the main agent assigns them with `dispatch_agent_batch(files=...)` to other explore agents, this many each. Referenced from the prompts as `${subagent_lookup_files_per_agent}` | `SUBAGENT_LOOKUP_FILES_PER_AGENT` |
| `[subagent]` | `token_guard_enabled` | Enables/disables the sub-agents' token usage guard | `SUBAGENT_TOKEN_GUARD_ENABLED` |
| `[subagent]` | `token_guard_soft_threshold` | Token threshold for the soft warning (injecting a warning message) | `SUBAGENT_TOKEN_GUARD_SOFT_THRESHOLD` |
| `[subagent]` | `token_guard_hard_threshold` | Token threshold for the hard cutoff | `SUBAGENT_TOKEN_GUARD_HARD_THRESHOLD` |
| `[subagent]` | `token_guard_soft_warning_text` | Text of the warning message injected when the soft warning is reached (urges writing to `write_thread_note` without forbidding tool calls themselves) | `SUBAGENT_TOKEN_GUARD_SOFT_WARNING_TEXT` |
| `[subagent]` | `empty_response_max_retries` | Number of retries on empty responses | `SUBAGENT_EMPTY_RESPONSE_MAX_RETRIES` |
| `[subagent]` | `background_job_retention_seconds` | Seconds a `dispatch_agent` job may remain after finishing without ever being fetched by `check_dispatch_agent_job` | `SUBAGENT_BACKGROUND_JOB_RETENTION_SECONDS` |
| `[subagent]` | `background_min_poll_interval_seconds` | Minimum interval in seconds between consecutive calls of `check_dispatch_agent_job`. 0 or less disables it | `SUBAGENT_BACKGROUND_MIN_POLL_INTERVAL_SECONDS` |
| `[subagent]` | `background_min_poll_message` | Template of the message returned to the LLM when called before the above interval (`{wait_remaining}`/`{job_id}`/`{min_interval}` can be embedded). The default text if empty | `SUBAGENT_BACKGROUND_MIN_POLL_MESSAGE` |
| `[subagent]` | `background_inline_wait_max_seconds` | Upper limit in seconds that `dispatch_agent` waits for job completion on the code side without going through the LLM. Only when exceeded is the `job_id` returned and control given back to the LLM | `SUBAGENT_BACKGROUND_INLINE_WAIT_MAX_SECONDS` |
| `[subagent]` | `background_progress_push_interval_seconds` | Interval (seconds) at which the elapsed seconds, number of iterations and progress notes are sent directly to the chat for humans while waiting. After the first display, when the current activity ([Thinking], etc.) changes, it is rewritten without waiting for the interval (at least 1 second apart) | `SUBAGENT_BACKGROUND_PROGRESS_PUSH_INTERVAL_SECONDS` |
| `[subagent]` | `background_llm_timeout_max_retries` | Maximum number of times to rebuild the model and retry the same iteration when a running LLM call times out | `SUBAGENT_BACKGROUND_LLM_TIMEOUT_MAX_RETRIES` |
| `[subagent]` | `agent_type_run_script_allowlist` | Whitelist narrowing the skills/scripts callable with `run_script` per `agent_type` of `dispatch_agent` (`[[agent_type, target], ...]` form, where the target is `"skill name"` or `["skill name","script file name"]`; the 19 defaults if empty. For `agent_type`s with entries, the list of `{{skills}}` is also narrowed to the registered skills (to avoid narrowing, use `{{all_skills}}` instead of `{{skills}}`)) | `SUBAGENT_AGENT_TYPE_RUN_SCRIPT_ALLOWLIST` |
| `[user_response_timeouts]` | `approval_seconds` | Seconds to wait for a user response to `approve_plan` / the individual confirmation of `run_script`/`execute_python_code`. `0` waits indefinitely. For `approve_plan`, used only when `[plan] auto_approve = false` (manual approval) | `APPROVAL_TIMEOUT_SECONDS` |
| `[user_response_timeouts]` | `ask_user_question_seconds` | Seconds to wait for a user response to `AskUserQuestion` (free-text questions; a single input when `labels` is omitted, a multi-item form when given). `0` waits indefinitely | `ASK_USER_QUESTION_TIMEOUT_SECONDS` |
| `[user_response_timeouts]` | `ask_user_choice_seconds` | Seconds to wait for a user response to `ask_user_choice` (multiple-choice questions). `0` waits indefinitely | `ASK_USER_CHOICE_TIMEOUT_SECONDS` |
| `[user_response_timeouts]` | `show_cad_viewer_seconds` | The old waiting time of the 3D viewer. Used only when `[cad_viewer] timeout_seconds` is missing (removed from config.ini). The environment variable `SHOW_CAD_VIEWER_TIMEOUT_SECONDS` still wins over `timeout_seconds` in config.ini when `CAD_VIEWER_TIMEOUT_SECONDS` is not set | `SHOW_CAD_VIEWER_TIMEOUT_SECONDS` |
| `[cad_viewer]` | `enabled` | Whether the 3D viewer (`show_cad_viewer`) can be used. With `false` the tool returns an error | `CAD_VIEWER_ENABLED` |
| `[cad_viewer]` | `max_triangles` | Upper limit of triangles sent to the viewer (default 3000000). A B-rep shape over it is tessellated again more coarsely, and it is an error if still over (STL is an error as soon as it is over). 0 or less means no limit. A curved STL with 1,000,000 triangles makes about 500 MB of data, and its conversion takes about 40 seconds and 3-4 GB of memory. If you raise it, check the conversion time (cut off after `timeout_seconds`) and that there is enough memory | `CAD_VIEWER_MAX_TRIANGLES` |
| `[cad_viewer]` | `linear_deflection_ratio` | Tolerance when splitting curved surfaces into triangles (ratio to the diagonal length of the shape, default 0.005) | `CAD_VIEWER_LINEAR_DEFLECTION_RATIO` |
| `[cad_viewer]` | `angular_deflection_deg` | Angular tolerance when splitting curved surfaces into triangles (degrees, default 20). It applies regardless of face size, so use it with `min_mesh_size` | `CAD_VIEWER_ANGULAR_DEFLECTION_DEG` |
| `[cad_viewer]` | `min_mesh_size` | Minimum triangle edge length when splitting a CAD file into triangles (model units, default 1). Keeps a fine angle from multiplying the triangles of small holes and fillets. Capped at 1% of the model diagonal (so a small part keeps its holes). 0 or less does not use it | `CAD_VIEWER_MIN_MESH_SIZE` |
| `[cad_viewer]` | `surface_analysis_on_open` | With `surface_analysis = true`, whether to make the zebra and curvature data of a CAD file (STEP, IGES, BREP, BIN: the fine triangles of `analysis_angular_deflection_deg` and the per-vertex normals and principal curvatures) when opening (default false). false opens faster with the display tessellation only and makes the data when zebra or curvature is first chosen in the viewer, replacing the viewer data (kept in the cache). Views with compared models make it when opening | `CAD_VIEWER_SURFACE_ANALYSIS_ON_OPEN` |
| `[cad_viewer]` | `analysis_angular_deflection_deg` | With `surface_analysis = true`, the angular tolerance for splitting the curved surfaces of a CAD file into triangles (degrees, default 0.1), to keep the display `angular_deflection_deg` coarse and still keep zebra stripes from bending at triangle edges. No effect when it is `angular_deflection_deg` or larger. Falls back to `angular_deflection_deg` when it exceeds `max_triangles` | `CAD_VIEWER_ANALYSIS_ANGULAR_DEFLECTION_DEG` |
| `[cad_viewer]` | `stl_region_angle_deg` | Upper limit of the angle between normals when grouping STL triangles into one face (planar region) (degrees, default 1) | `CAD_VIEWER_STL_REGION_ANGLE_DEG` |
| `[cad_viewer]` | `screenshot_enabled` | Whether to capture the viewer screen and show it to the LLM when confirming with an instruction (default `true`; `false` for a model that cannot read images or when the numbers are enough) | `CAD_VIEWER_SCREENSHOT_ENABLED` |
| `[cad_viewer]` | `screenshot_long_side_pixels` | Long side (pixels) of the viewer screenshot captured and shown to the LLM when confirming with an instruction (default 512; 0 or less captures nothing) | `CAD_VIEWER_SCREENSHOT_LONG_SIDE_PIXELS` |
| `[cad_viewer]` | `step_write_schema` | Schema of the STEP file written by "Save": `auto` (the same as the original STEP, AP214 when the original is not STEP or its version is unknown; default), `AP203`, `AP214` or `AP242`. PMI can only be written in AP242 | `CAD_VIEWER_STEP_WRITE_SCHEMA` |
| `[cad_viewer]` | `cache_dir` | Folder for the cache of viewer data made from CAD files (default `${common_data_dir}/cad_cache`). The same file with the same settings is shown without reading the shape again | `CAD_VIEWER_CACHE_DIR` |
| `[cad_viewer]` | `cache_max_mb` | Upper limit of the cache's total size (MB, default 2048). Least recently used entries are deleted beyond it. 0 or less disables it | `CAD_VIEWER_CACHE_MAX_MB` |
| `[cad_viewer]` | `timeout_seconds` | Timeout only for the 3D viewer: seconds to wait for "Close" (default 43200 = 12 hours). After it the viewer closes. Also the limit of the conversion before opening and of the "Save" export (subprocesses; never shorter than `[scripts] timeout`). No limit (0 or less) is not recommended, so that work does not keep waiting after the browser is closed | `CAD_VIEWER_TIMEOUT_SECONDS` |
| `[cad_viewer]` | `hole_topology_tolerance` | Topology tolerance for finding holes in open surfaces / meshes (model units, default 0.1). Borders with a gap up to it count as connected. 0 or less does not look for holes | `CAD_VIEWER_HOLE_TOPOLOGY_TOLERANCE` |
| `[cad_viewer]` | `sew_tolerance` | Sewing tolerance for sewing faces (model units, default 0.5). Borders of different faces within it are sewn together. First value of the viewer's "Sew" field | `CAD_VIEWER_SEW_TOLERANCE` |
| `[cad_viewer]` | `sew_on_open` | Whether to sew with `sew_tolerance` when the viewer opens (default `false`; "Sew" in the viewer can do it later) | `CAD_VIEWER_SEW_ON_OPEN` |
| `[cad_viewer]` | `hole_normal_angle_deg` | Angle between normals for grouping holes as facing the same way (degrees, default 3; front or back alike; can be changed in the viewer) | `CAD_VIEWER_HOLE_NORMAL_ANGLE_DEG` |
| `[cad_viewer]` | `hole_size_tolerance` | Hole size tolerance for grouping holes (model units, default 0.3; 0 or less starts with it off; the viewer's "Size ±" changes it) | `CAD_VIEWER_HOLE_SIZE_TOLERANCE` |
| `[cad_viewer]` | `connected_face_angle_deg` | Largest bend at a seam that "Connected faces" spreads over (degrees, default 0, at most 180; 0 or less starts with it off; the viewer's "Bend ≤" changes it) | `CAD_VIEWER_CONNECTED_FACE_ANGLE_DEG` |
| `[cad_viewer]` | `datum_pad_radius` | In "Align by datums", the radius around a point datum picked on ① that is put onto the surface of the compared model (model units, default 5; 0 = 1/50 of the diagonal; the viewer's "Pad R" changes it) | `CAD_VIEWER_DATUM_PAD_RADIUS` |
| `[cad_viewer]` | `datum_d_weight` | Weight of datum D under "Priority" (A, B and C count as 1; default 0.3; not used by "Average") | `CAD_VIEWER_DATUM_D_WEIGHT` |
| `[cad_viewer]` | `datum_hole_edge_fit` | Which edge of the hole shape fitted to a datum hole's edge the pin meets (0 = the tips, 0.5 = the fitted shape, 1 = the deepest points; default 0; "Edge" in the viewer) | `CAD_VIEWER_DATUM_HOLE_EDGE_FIT` |
| `[cad_viewer]` | `datum_hole_edge_sigma` | Edge points used for the datum hole fit (within this many standard deviations of the fit; default 3, 0 = all points; changeable in the viewer) | `CAD_VIEWER_DATUM_HOLE_EDGE_SIGMA` |
| `[cad_viewer]` | `package_compression` | Whether to deflate the 3D data sent to the browser (default true; about 1/3 of the size, a shorter transfer over the LAN; false is fine when the browser runs on the same PC) | `CAD_VIEWER_PACKAGE_COMPRESSION` |
| `[cad_viewer]` | `parallel_loads` | In a viewer with compared models, how many of ① ② ③ ④ and the fine triangles of ① for deviations are made at the same time (default 3; lower it when memory runs short; 1 makes them one at a time) | `CAD_VIEWER_PARALLEL_LOADS` |
| `[cad_viewer]` | `ai_enabled` | Whether to show the "AI" in the viewer's right panel (the AI runs the operations you ask for in the viewer; default true) | `CAD_VIEWER_AI_ENABLED` |
| `[cad_viewer]` | `ai_model_role` | The connection that AI uses (`main` = `[llm] url`, `sub` = `[llm] sub_url`, the same as url if not set; default sub) | `CAD_VIEWER_AI_MODEL_ROLE` |
| `[plan]` | `allow_badge_unlock` | Whether to allow switching the Plan Mode badge both ways | `PLAN_ALLOW_BADGE_UNLOCK` |
| `[plan]` | `reset_approval_on_recreate` | Whether to reset `plan_approved` unconditionally back to Plan Mode when `create_plan` is called again in the approved (Edit Automatically) state. If `false`, only the steps are replaced while keeping the approval | `PLAN_RESET_APPROVAL_ON_RECREATE` |
| `[plan]` | `reset_approval_on_new_message` | Whether to reset `plan_approved` unconditionally back to Plan Mode on every new user message. If `false`, the approval is kept across messages (after `thinking_loop_guard` reaches its retry limit, re-approval is not needed even when the user sends a message to continue) | `PLAN_RESET_APPROVAL_ON_NEW_MESSAGE` |
| `[plan]` | `auto_approve` | Whether to approve the plan automatically when `approve_plan` is called. With `true` (the default in the bundled `config.ini`), the work goes straight on without a confirmation. With `false`, approve/reject buttons are shown and write tools do not run until the user approves manually. Either way, write tools are blocked while the plan is not approved (if the key itself is missing, it is treated as `false`) | `PLAN_AUTO_APPROVE` |
| `[plan]` | `plan_approval_exempt_scripts` | Whitelist of read-only scripts exempted from plan approval (Plan Mode) for `run_script`/`run_script_background` (`[["skill name","script file name"], ...]` form; the 7 defaults if empty). The exemption covers only approval; the restriction on direct calls from the main agent by `[main_agent_tool_guard]` is separate | `PLAN_APPROVAL_EXEMPT_SCRIPTS` |
| `[default_workdir]` | `dir` | Base of the agent's default working directory. Actual writes and the cwd of `run_script` are limited to the session's own subdirectory `_tmp_<name>` under it (writing directly under `dir` is not allowed) | `DEFAULT_WORKDIR` |
| `[default_workdir]` | `allow_sandbox_dir` | List of additional directories where writing is always allowed outside session separation (`[{"dir": "path", "allow_entries": [["skill name","script file name"], "execute_python_code", ...]}, ...]` form). It applies to the tools with the write sandbox guard: `run_script`/`run_script_background`, `execute_python_code`/`execute_python_code_background` and `Write`/`Edit` (before, only `run_script` was covered, and `execute_python_code` etc. were blocked even when registered). `allow_entries` takes tool names (the synchronous name also applies to the background version) or `[skill name, script file name]` (only that script). Making an element's `allow_entries` an empty list allows unlimited writing to that directory regardless of the target. Note that registered directories are always writable regardless of thread (empty list and disabled by default) | `ALLOW_SANDBOX_DIR` |
| `[default_workdir]` | `retention_days` | Retention in days of files under `dir` above (0 or less disables automatic deletion) | `DEFAULT_WORKDIR_RETENTION_DAYS` |
| `[skill_creator]` | `draft_dir` | Location of per-user draft skills (default `${common_data_dir}/skill_drafts`). Overlapping with the skill scan targets is an error at startup | `SKILL_DRAFT_DIR` |
| `[skill_creator]` | `other_users_drafts` | Handling of other users' drafts. `hidden` (default) / `listed` / `readable` / `full` (see "Draft skills (per user) and promotion") | `SKILL_OTHER_USERS_DRAFTS` |
| `[skill_creator]` | `archive_dir` | Where promoted drafts are moved (default `${common_data_dir}/skill_drafts_archive`). Overlapping with the skill scan targets or `draft_dir` is an error at startup | `SKILL_ARCHIVE_DIR` |
| `[skill_lab]` | `tryout_repeats` | Default number of runs of the skill stabilization tryout (on promotion to an official skill, by the Skill Lab or promote-skill, each case is repeated this many times and passes if every run passes; default 10). In the Skill Lab it can be changed per theme in "Theme settings" (empty means this value). It used to be in `[skill_creator]` (old `config_overrides.json` entries and the environment variable `SKILL_TRYOUT_REPEATS` are still read) | `SKILL_LAB_TRYOUT_REPEATS` |
| `[skill_lab]` | `temp_dir` | Where evaluations (`evals/run_all.py`, `run_case.py`, including the Skill Lab loop, single trials and tryouts) create temporary folders while they run (default `${common_data_dir}/evals_temp`). The value of the instance being evaluated is used. The OS temporary folder is not used. Not included in `[data_backup]` | `SKILL_LAB_TEMP_DIR` |
| `[skill_lab]` | `temp_retention_hours` / `temp_cleanup_interval_hours` | Temporary folders left by forced exits are deleted automatically once this many hours have passed since their last update, including the files inside (default 24; folders being evaluated keep being updated, so they are kept; 0 or less disables it), checked every `temp_cleanup_interval_hours` (default 1) | `SKILL_LAB_TEMP_RETENTION_HOURS` / `SKILL_LAB_TEMP_CLEANUP_INTERVAL_HOURS` |
| `[skill_lab]` | `record_thinking_chars` | Maximum characters of the assistant's thoughts kept in the evaluation records (results.json) per LLM call (default 4000; 0 does not keep them). Used by the Skill Lab's AI fixes and AI judge to analyze why the assistant acted as it did | `SKILL_LAB_RECORD_THINKING_CHARS` |
| `[skill_lab]` | `copy_memory_types` | Memory types copied from the production memory when an evaluation starts (comma-separated, default `glossary`). The evaluation memory starts empty every time (to prevent carrying answers over), but without the in-house glossary the assistant cannot interpret words as in production. Only memories anyone can read in production are copied (common ones and each user's shared ones; ones with personal or confidential markers are excluded). Empty copies nothing | `SKILL_LAB_COPY_MEMORY_TYPES` |
| `[skill_lab]` | `verify_timeout_seconds` | Time limit (seconds) of a case's `verify_script` (a script that checks the files in the working folder after the conversation; default 120) | `SKILL_LAB_VERIFY_TIMEOUT_SECONDS` |
| `[skill_lab]` | `instance_locohane_dir` | The instance-only extension directory, the promotion destination of the Skill Lab and promote-skill (default `${instance_dir}` = `instances/<instance name>`; holds `skills/`, `agents/` and `evals/<theme ID>/` for regression tests). The value of the promotion destination (target) instance is used. Like `project_locohane_dir`, the main app also detects `skills/`, `agents/` and `LOCOHANE.md` here, and always scans it after (with priority over) all of them (it is not dropped even if `project_locohane_dir` is overridden) | `INSTANCE_LOCOHANE_DIR` |
| `[skill_lab]` | `max_iterations` | Maximum iterations of the skill tuning loop (default 8). The value of the research theme's target instance is used (not the settings of the worker in charge). Resuming counts again from zero. Can be overridden per theme in "Advanced settings" | `SKILL_LAB_MAX_ITERATIONS` |
| `[skill_lab]` | `max_hours` | Maximum time one iteration (1 evaluation + 1 fix on failure) may use (default 0 = no limit: finishing matters more than speed; when set, an evaluation that exceeds it is cut off). The target instance's value is used, and it can be overridden per theme | `SKILL_LAB_MAX_HOURS` |
| `[skill_lab]` | `case_timeout_seconds` | Seconds the conversation of one evaluation case may use (default 14400 = 4 hours, 0 = no limit). A safety net for runs that really hang; a case's longer `timeout_seconds` wins (it never shortens this). When exceeded, it returns "timeout" with the record so far | `SKILL_LAB_CASE_TIMEOUT_SECONDS` |
| `[skill_lab_worker]` | `poll_interval_seconds` | Interval at which the worker looks for themes waiting to be processed (default 10 seconds). This section appears only on the settings screen of skill tuning workers (not on main instances). The other items can be overridden per theme in the Skill Lab under "Theme settings" → "Advanced settings" (empty means the worker's value) | `SKILL_LAB_POLL_INTERVAL_SECONDS` |
| `[skill_lab_worker]` | `fixer_max_file_chars` | Maximum characters per asset file passed to the AI (default 20000) | `SKILL_LAB_FIXER_MAX_FILE_CHARS` |
| `[skill_lab_worker]` | `transcript_excerpt_chars` | Maximum characters of the excerpt of the execution record passed to the AI (per run, default 20000) | `SKILL_LAB_TRANSCRIPT_EXCERPT_CHARS` |
| `[skill_lab_worker]` | `excerpt_user_chars` / `excerpt_thinking_chars` / `excerpt_ai_text_chars` / `excerpt_ai_note_chars` / `excerpt_tool_args_chars` / `excerpt_tool_result_chars` / `excerpt_subagent_args_chars` / `excerpt_subagent_result_chars` | Maximum characters of each item in the excerpt above (user instruction 2048, thoughts 4000 (from the end; 0 does not pass them), final text 4000, text written with a tool call 1000, tool arguments 2000, results 3000, arguments inside sub-agents 1000, results 1000) | `SKILL_LAB_EXCERPT_*` |
| `[skill_lab_worker]` | `judge_spec_chars` / `judge_answer_chars` / `judge_checks_chars` / `judge_criteria_chars` | Maximum characters of the spec (12000), final answer (8000), failed checks (6000) and the case's judge (4000) passed to the AI judge and the rule review | `SKILL_LAB_JUDGE_*` |
| `[skill_lab_worker]` | `fixer_failed_runs_per_case` / `fixer_history_iterations` | Number of failed runs shown per case (default 2) and of past iterations (the fixes tried and the cases that still failed after them; default 6) when asking for a fix | `SKILL_LAB_FIXER_FAILED_RUNS_PER_CASE` / `SKILL_LAB_FIXER_HISTORY_ITERATIONS` |
| `[skill_lab_worker]` | `eval_parallel_runs` | Runs an evaluation (loop, tryout, trial of an AI fix) runs at the same time (default 1). Match it to the inference server's parallel slots (e.g. llama.cpp `-np`) to finish evaluations with many runs sooner (`evals/run_all.py --jobs`) | `SKILL_LAB_EVAL_PARALLEL_RUNS` |
| `[skill_lab_worker]` | `fixer_agent` / `fixer_agent_max_steps` / `fixer_agent_max_trials` / `fixer_agent_trial_repeats` / `fixer_agent_read_chars` / `fixer_agent_context_chars` | Whether an agent does the AI fix (investigates the records and tries candidate fixes; default true, false = one LLM call), its maximum steps (default 40), trial evaluations per fix (default 3; 0 = none), runs per case in a trial (default 3), characters read at once (default 12000), and the conversation size above which older results are shortened (default 150000) | `SKILL_LAB_FIXER_AGENT` etc. |
| `[skill_lab_worker]` | `fixer_max_files_per_fix` / `fixer_max_reverts` | Number of files one AI fix may change (default 2; 0 means no limit), and how many reverts of fixes that broke passing cases stop the loop (default 3; 0 never stops) | `SKILL_LAB_FIXER_MAX_FILES_PER_FIX` / `SKILL_LAB_FIXER_MAX_REVERTS` |
| `[skill_lab_worker]` | `tryout_stop_on_first_failure` / `evaluate_baseline` / `restore_best_state` / `report_ai_summary` | Stop a tryout at the first failure, evaluate the version before the changes first, restore the best content when stopping, and have the AI write the end-of-loop report (all default true) | `SKILL_LAB_TRYOUT_STOP_ON_FIRST_FAILURE` etc. |
| `[default_workdir]` | `cleanup_interval_hours` | Interval (hours) of the default_workdir automatic deletion check | `DEFAULT_WORKDIR_CLEANUP_INTERVAL_HOURS` |
| `[log]` | `dir` | Log output location | `LOG_DIR` |
| `[log]` | `level` | Log verbosity. `info` (the current behavior; only summaries of tool calls) / `debug` (records all arguments and results of tool calls, LLM response text and thinking) / `none` (creates no log at all) | `LOG_LEVEL` |
| `[log]` | `clear_on_startup` | Whether to empty `app.log` before writing on every startup (`false` = append as before) | `LOG_CLEAR_ON_STARTUP` |
| `[log]` | `max_lines` | Maximum lines of app_*.log (rotated when exceeded) | `LOG_MAX_LINES` |
| `[log]` | `retention_days` | Retention in days of rotated app_*.log | `LOG_RETENTION_DAYS` |
| `[log]` | `cleanup_interval_hours` | Interval (hours) of the app_*.log automatic deletion check | `LOG_CLEANUP_INTERVAL_HOURS` |
| `[thinking_loop_guard]` | `enabled` | Enables/disables loop detection, the loop guard and retries | `THINKING_LOOP_GUARD_ENABLED` |
| `[thinking_loop_guard]` | `target` | What loop detection monitors (`all`: both thinking and the body / `content_only`: monitors only the body, leaving thinking loops to the cutoff by `[llm].reasoning_budget` / `thinking_only`: monitors only thinking, not the body. A warning at startup with `content_only` if the thinking budget is unlimited). Comparison happens within the same channel (thinking / body), so copying the thinking into the body as is is not judged a loop | `THINKING_LOOP_GUARD_TARGET` |
| `[thinking_loop_guard]` | `window_chars` | Window size in characters of the most recent text checked for loops | `THINKING_LOOP_GUARD_WINDOW_CHARS` |
| `[thinking_loop_guard]` | `check_interval_chars` | Recheck every time it grows by this many characters | `THINKING_LOOP_GUARD_CHECK_INTERVAL_CHARS` |
| `[thinking_loop_guard]` | `confirm_count` | Number of consecutive times the condition must hold before a loop is confirmed (prevents false positives) | `THINKING_LOOP_GUARD_CONFIRM_COUNT` |
| `[thinking_loop_guard]` | `max_history_chars` | Upper limit in characters of the past history compared in repetition detection | `THINKING_LOOP_GUARD_MAX_HISTORY_CHARS` |
| `[thinking_loop_guard]` | `match_ratio_threshold` | Threshold above which the longest match ratio with the most recent window is considered a loop candidate | `THINKING_LOOP_GUARD_MATCH_RATIO_THRESHOLD` |
| `[thinking_loop_guard]` | `max_retries` | Maximum number of retries injecting a warning message after a loop is detected | `THINKING_LOOP_GUARD_MAX_RETRIES` |
| `[thinking_loop_guard]` | `empty_response_max_retries` | Maximum number of retries when an empty response of the main agent (neither tool_calls nor content) is detected | `THINKING_LOOP_GUARD_EMPTY_RESPONSE_MAX_RETRIES` |
| `[thinking_loop_guard]` | `nudge_messages` | Warning messages injected after a loop is detected (several allowed) | `THINKING_LOOP_GUARD_NUDGE_MESSAGES` |
| `[read_volume_guard]` | `enabled` | When the working directory has many files to read (images, PDF, Office, md/txt/csv/json; not under the session temp folders `_tmp_…`), asks the user "read all / read only representative files per folder / stop", saying that it takes a long time (no time estimate is shown), before anything is read (`src/tools/_read_volume_guard.py`): right after the survey explore returns (counting under the folders it listed with Glob, and appending the answer to its result), or, without a survey, before a reading delegation runs (two or more explore/worker calls in one response, or `dispatch_agent_batch`), whichever comes first. The code asks once per session and reuses the answer. On timeout it reads only representative files (a rough read) and continues | `READ_VOLUME_GUARD_ENABLED` |
| `[read_volume_guard]` | `threshold_files` | Ask when the number of files is above this (default 30) | `READ_VOLUME_GUARD_THRESHOLD_FILES` |
| `[read_volume_guard]` | `ask_timeout_seconds` | Seconds to wait for the answer (default 30); after that it reads only representative files and continues. Applies even when `[user_response_timeouts] ask_user_choice_seconds` is 0 (no limit). 0 means no limit | `READ_VOLUME_GUARD_ASK_TIMEOUT_SECONDS` |
| `[read_volume_guard]` | `sample_files_per_folder` | Files read per folder with "representative files only" (default 2) | `READ_VOLUME_GUARD_SAMPLE_FILES_PER_FOLDER` |
| `[tool_loop_guard]` | `enabled` | Enables/disables detecting loops that repeat exactly the same response (the body and the names/arguments of tool calls) consecutively (`src/tool_loop_guard.py`). Tool results and whether they are errors are not compared. When detected, with the same mechanism as `[thinking_loop_guard]`, it removes the repeated responses and their results from the conversation history (if left, the model keeps copying the same call), retries with a warning message plus "what was repeated", and stops at `max_retries` (combined with thinking loops), notifying the user. Sub-agents return their progress so far and stop at the limit. `tool_choice`, which forces tool calls on the model, does not work with Qwen3.6, so it is not used | `TOOL_LOOP_GUARD_ENABLED` |
| `[tool_loop_guard]` | `max_repeats` | How many consecutive identical responses count as a loop (1 or less disables it) | `TOOL_LOOP_GUARD_MAX_REPEATS` |
| `[tool_loop_guard]` | `nudge_messages` | Warning messages injected after a loop is detected (several allowed; used in order of a count kept separately from thinking loops, with what was repeated appended automatically at the end) | `TOOL_LOOP_GUARD_NUDGE_MESSAGES` |
| `[tool_loop_guard]` | `exclude_tools` | Responses calling only these tools are not counted (polling to check state, etc.; list form, default `["check_script_job", "check_dispatch_agent_job"]`) | `TOOL_LOOP_GUARD_EXCLUDE_TOOLS` |
| `[thinking_control]` | `enabled` | Enables/disables the whole feature that, at each step of the ReAct loop, chooses the thinking level (`off`/`low`/`medium`/`high`/`xhigh`) by rules from the shape of the preceding history and switches it per request (`src/llm/thinking_control.py`). `off` is `enable_thinking=false` and the others are expressed by the size of the thinking budget, so the beginning of the prompt does not change and the KV cache is not missed (`reasoning_effort` changes the system prompt depending on the template, so it is not used for switching). If `false`, the requests are exactly the same as before. It does not work if thinking is disabled on the `[llm]` side. Decisions can be checked in the `thinking_control:` lines of the app log (level, reason, thinking characters of the previous step, cutoff by the budget, leaks into the body) | `THINKING_CONTROL_ENABLED` |
| `[thinking_control]` | `apply_to_main` / `apply_to_sub` | Whether to apply it to the loop of the main agent / sub-agents (never applied to LLM calls for summarizing/compaction) | `THINKING_CONTROL_APPLY_TO_MAIN` / `THINKING_CONTROL_APPLY_TO_SUB` |
| `[thinking_control]` | `rule_user_turn` / `rule_tool_error` / `rule_consecutive_cap` / `rule_after_tools` | The level used when each of decision rules 1-4 applies (`off`-`xhigh`; `false` disables that rule. 1: the last message is a user message or nudge (excluding image follow-ups), 2: the previous tool errored, 3: the previous `max_consecutive_reduced` steps were all below this level, 4: all tools called in the previous step are in `after_tools`). The first of rules 1 -> 4 that applies is used, and `default_level` if none applies. Defaults are `high`/`high`/`high`/`low` | `THINKING_CONTROL_RULE_USER_TURN` etc. |
| `[thinking_control]` | `default_level` | The level when no rule applies | `THINKING_CONTROL_DEFAULT_LEVEL` |
| `[thinking_control]` | `budget_low` / `budget_medium` / `budget_high` / `budget_xhigh` | Thinking budget of each level (-1 = unlimited; if empty, `[llm].reasoning_budget`). The smaller, the more cutoffs by the budget, and the more likely thinking leaks into the body | `THINKING_CONTROL_BUDGET_LOW` etc. |
| `[thinking_control]` | `after_tools` | List of tools covered by rule 4 (list form `["Read", "Grep"]`). Nonexistent tool names are warned about at startup | `THINKING_CONTROL_AFTER_TOOLS` |
| `[thinking_control]` | `error_prefixes` | Leading strings of tool results considered errors by rule 2 (list form, default `["Error"]`; `ToolMessage.status="error"` is also covered) | `THINKING_CONTROL_ERROR_PREFIXES` |
| `[thinking_control]` | `max_consecutive_reduced` | Number of consecutive steps before rule 3 works (0 or less disables it) | `THINKING_CONTROL_MAX_CONSECUTIVE_REDUCED` |
| `[context_compaction]` | `enabled` | Enables/disables automatic summarization and compaction of the conversation history (equivalent to Claude Code's compact) | `CONTEXT_COMPACTION_ENABLED` |
| `[context_compaction]` | `token_threshold` | Condition to compact when the main agent's cumulative token count (reset to 0 each time compaction fires) exceeds this value (not a per-request limit) | `CONTEXT_COMPACTION_TOKEN_THRESHOLD` |
| `[context_compaction]` | `single_request_token_threshold` | Condition to compact when the total_tokens of the most recent LLM call exceeds this value (OR with the cumulative condition) | `CONTEXT_COMPACTION_SINGLE_REQUEST_TOKEN_THRESHOLD` |
| `[context_compaction]` | `keep_recent_iterations` | Number of most recent iterations kept whole when compacting (1 iteration = one round of the ReAct loop = one LLM call). Separately, an internal limit "always keep everything from the last `HumanMessage` onward verbatim" is applied on top (not applied when it would leave nothing to compact, since the chance to compact would be lost altogether) | `CONTEXT_COMPACTION_KEEP_RECENT_ITERATIONS` |
| `[context_compaction]` | `min_messages_to_compact` | Safety valve: do not compact if the whole conversation has fewer messages than this | `CONTEXT_COMPACTION_MIN_MESSAGES_TO_COMPACT` |
| `[context_compaction]` | `compaction_prompt_path` | Path of the prompt text (Markdown) instructing the summary | `CONTEXT_COMPACTION_PROMPT_PATH` |
| `[context_compaction]` | `summary_source_max_chars` | Number of characters to which old `ToolMessage`s being summarized are truncated before being passed to the summarizing LLM | `CONTEXT_COMPACTION_SUMMARY_SOURCE_MAX_CHARS` |
| `[context_compaction]` | `skill_reattach_max_chars_per_skill` | Maximum characters per skill when reattaching `read_skill` results (skill bodies) that fell within the summarized part after the summary (shared by sub-agents) | `CONTEXT_COMPACTION_SKILL_REATTACH_MAX_CHARS_PER_SKILL` |
| `[context_compaction]` | `skill_reattach_total_max_chars` | Maximum characters of the whole reattachment above. Older skills that do not fit are only listed by name | `CONTEXT_COMPACTION_SKILL_REATTACH_TOTAL_MAX_CHARS` |
| `[context_compaction]` | `pre_note_threshold` | Threshold of the total_tokens of the most recent LLM call at which, before compaction fires, a warning message urging writing to `write_thread_note` is injected (0 or less disables it) | `CONTEXT_COMPACTION_PRE_NOTE_THRESHOLD` |
| `[context_compaction]` | `pre_note_warning_text` | Text of the warning message injected when the above threshold is reached | `CONTEXT_COMPACTION_PRE_NOTE_WARNING_TEXT` |
| `[memory]` | `user_visibility` / `feedback_visibility` / `project_visibility` / `reference_visibility` | Visibility of persistent memories per type. A `private` type is always private; for a `shared` type the LLM chooses by the criteria (by default only `user` is `private`; see "Persistent memory") | `MEMORY_<TYPE>_VISIBILITY` |
| `[memory]` | `shared_criteria` / `private_criteria` | Criteria given to the LLM (any language, line breaks allowed; the default wording if empty; "Polish with AI" on the settings dashboard turns them into a bullet list in the display language) | `MEMORY_SHARED_CRITERIA` / `MEMORY_PRIVATE_CRITERIA` |
| `[memory]` | `recall_enabled` / `recall_mode` / `recall_max_results` / `recall_excerpt_chars` | Automatic memory search at the start of a conversation (first message only) on/off (default true), how it goes in (default `explore` = delegated to the explore sub-agent, only the points that apply; `direct` = the search result as is), the maximum number of hits (default 8) and the length of the body excerpt (default 300; 0 shows only the description; direct only). See "Persistent memory" | `MEMORY_RECALL_ENABLED` / `MEMORY_RECALL_MODE` / `MEMORY_RECALL_MAX_RESULTS` / `MEMORY_RECALL_EXCERPT_CHARS` |
| `[memory]` | `review_enabled` / `review_min_tool_calls` / `review_max_iterations` / `review_timeout_seconds` | Review of what to remember at the end of a task on/off (default true), the minimum number of tool calls to review (default 1; 0 reviews every turn), the maximum model calls of the recorder (default 4) and its time limit (default 300 seconds; 0 or less means no limit). See "Persistent memory" | `MEMORY_REVIEW_ENABLED` / `MEMORY_REVIEW_MIN_TOOL_CALLS` / `MEMORY_REVIEW_MAX_ITERATIONS` / `MEMORY_REVIEW_TIMEOUT_SECONDS` |
| `[memory]` | `system_prompt_max_chars` | The total limit of the bodies of memories set to "Show in the system prompt" on the settings dashboard (default 6000 characters) | `MEMORY_SYSTEM_PROMPT_MAX_CHARS` |
| `[memory]` | `user_ranks` / `default_rank` | User ranks used to prioritize memories (`{"username": rank}`; an integer of 0 or more, larger is more senior; when memories disagree, the higher rank is followed; can also be set on the "Users" screen of the settings dashboard), and the rank of users without one and of common memories (default 1). See "Persistent memory" | `MEMORY_USER_RANKS` / `MEMORY_DEFAULT_RANK` |
| `[memory]` | `force_private_checks` | List of checks that force `private` regardless of the type setting (`email` / `phone` / `card_id` / `credential` / `confidential_label` / `personal_path`; default `["card_id", "credential"]`) | `MEMORY_FORCE_PRIVATE_CHECKS` |
| `[memory]` | `force_private_exempt_types` | Memory types not checked by `force_private_checks` (comma separated; default `glossary`; empty checks every type) | `MEMORY_FORCE_PRIVATE_EXEMPT_TYPES` |
| `[path_memory]` | `dir` | Where the registry files (`<thread_id>.json`) of path memory are saved | `PATH_MEMORY_DIR` |
| `[path_memory]` | `retention_days` | Retention in days of the path memory registry files | `PATH_MEMORY_RETENTION_DAYS` |
| `[path_memory]` | `cleanup_interval_hours` | Interval (hours) of the path memory automatic deletion check | `PATH_MEMORY_CLEANUP_INTERVAL_HOURS` |
| `[path_memory]` | `max_entries` | Maximum number of path memory registrations per conversation | `PATH_MEMORY_MAX_ENTRIES` |
| `[path_memory]` | `search_min_score` | Lower limit of the similarity (0.0-1.0) shown in path memory similarity search results (`search_path_memory`, candidates presented on "not found" errors) (default 0.3) | `PATH_MEMORY_SEARCH_MIN_SCORE` |
| `[vector_db]` | `enabled` | Enables/disables the vector DB (semantic search of internal documents) (default false). While false, `search_documents`/`list_document_collections` return that it is disabled, and ingestion from the dashboard cannot be done either (see "Vector DB (semantic search of documents)") | `VECTOR_DB_ENABLED` |
| `[vector_db]` | `backend` | Where vectors are stored (`sqlite_vec` default / `qdrant`) | `VECTOR_DB_BACKEND` |
| `[vector_db]` | `distance` | Distance function of collections (`Cosine` default / `Euclid` / `Manhattan` / `Dot`; `Dot` only with `backend = qdrant`). **Existing collections need a rebuild after changing it**. The similarity of `Euclid`/`Manhattan` is converted to `1 / (1 + distance)` | `VECTOR_DB_DISTANCE` |
| `[vector_db]` | `dir` | Where `catalog.sqlite` (collection definitions, records of ingested files), `vectors.sqlite` with `sqlite_vec`, and the keyword index `keywords/` (one `.sqlite` per collection) are saved (default `${common_data_dir}/vector_db`) | `VECTOR_DB_DIR` |
| `[vector_db]` | `qdrant_url` | URL of the Qdrant server with `backend = qdrant` (e.g. `http://localhost:6333`). The API key is `QDRANT_API_KEY` in `.env` | `VECTOR_DB_QDRANT_URL` |
| `[vector_db]` | `qdrant_collection_prefix` | Prefix of collection names on Qdrant (default `locohane_${instance}_`). Collections without this prefix are not touched | `VECTOR_DB_QDRANT_COLLECTION_PREFIX` |
| `[vector_db]` | `qdrant_timeout_seconds` | Timeout in seconds per request to Qdrant (default 120) | `VECTOR_DB_QDRANT_TIMEOUT_SECONDS` |
| `[vector_db]` | `qdrant_max_retries` | Number of retries when Qdrant cannot be reached, closes the connection, times out or returns 5xx, 408 or 429 (default 5; `-1` is unlimited, `0` does not retry; ingestion and copying can be stopped with "Stop" while waiting for a retry; searches are retried at most once regardless). **Shared by all instances** (cannot be overridden per instance; can be changed in "Admin settings" of the settings dashboard) | `VECTOR_DB_QDRANT_MAX_RETRIES` |
| `[vector_db]` | `qdrant_retry_interval_seconds` | Interval in seconds between the retries above (default 10; at most 1 for searches). **Shared by all instances** (cannot be overridden per instance; can be changed in "Admin settings" of the settings dashboard) | `VECTOR_DB_QDRANT_RETRY_INTERVAL_SECONDS` |
| `[vector_db]` | `qdrant_preset` | Settings of Qdrant collections by scale of chunk count (`none` default = Qdrant's default / `1m` / `2m` / ... / `10m` = for up to 1-10 million. HNSW, int8 quantization, putting vectors on disk, number of segments, `hnsw_ef` when searching). Applied to existing collections on the next ingestion (no rebuild needed). See "Using Qdrant" | `VECTOR_DB_QDRANT_PRESET` |
| `[vector_db]` | `embedding_url` | Endpoints that compute embeddings (`/v1/embeddings`). Same format as `[llm] main_url`; all elements must have the same `model`, and `start`/`end` cannot be specified. If empty (`[]`), the built-in embeddings (`local_embedding_model`) are used; an error if neither exists with `enabled = true` | `VECTOR_DB_EMBEDDING_URL` |
| `[vector_db]` | `local_embedding_model` | Folder of the built-in embedding model (CPU) used when `embedding_url` is empty (`onnx/model.onnx`, `tokenizer.json`; default `models/embedding/granite-embedding-97m-multilingual-r2`; empty disables it; see "Built-in embeddings (CPU)") | `VECTOR_DB_LOCAL_EMBEDDING_MODEL` |
| `[vector_db]` | `local_embedding_device` | Where the built-in embeddings are computed (`cpu` default / `cuda` / `directml` / `auto`; GPUs need another onnxruntime package) | `VECTOR_DB_LOCAL_EMBEDDING_DEVICE` |
| `[vector_db]` | `local_embedding_device_id` | Number of the GPU used with `cuda` / `directml` (default 0) | `VECTOR_DB_LOCAL_EMBEDDING_DEVICE_ID` |
| `[vector_db]` | `local_embedding_threads` | CPU threads of the built-in embeddings (default 0 = half the physical cores; with `cpu`) | `VECTOR_DB_LOCAL_EMBEDDING_THREADS` |
| `[vector_db]` | `local_embedding_ram_limit_mb` | Upper limit of RAM for one computation with `cpu` (MB, default 4096, 0 = no limit). Long texts are truncated and counts split to fit | `VECTOR_DB_LOCAL_EMBEDDING_RAM_LIMIT_MB` |
| `[vector_db]` | `local_embedding_vram_limit_mb` | Upper limit of VRAM for one computation with `cuda` / `directml` (MB, default 4096, 0 = no limit) | `VECTOR_DB_LOCAL_EMBEDDING_VRAM_LIMIT_MB` |
| `[vector_db]` | `local_embedding_max_tokens` | Tokens a chunk is truncated to by the built-in embeddings (default 8192) | `VECTOR_DB_LOCAL_EMBEDDING_MAX_TOKENS` |
| `[vector_db]` | `embedding_routing_strategy` | How to choose when `embedding_url` has several entries (`round_robin` default / `random` / `priority_failover`; `round_robin` and `priority_failover` check for free capacity with GET /slots for llama_cpp and GET /metrics for vllm, and skip full endpoints). With any strategy, an error makes it resend to the next endpoint (see "Preparing and configuring the embedding server") | `VECTOR_DB_EMBEDDING_ROUTING_STRATEGY` |
| `[vector_db]` | `embedding_max_retries` | Number of retries when all endpoints error during ingestion (default 3). `0` repeats indefinitely until it succeeds. No retry if only 4xx other than 408/429 | `VECTOR_DB_EMBEDDING_MAX_RETRIES` |
| `[vector_db]` | `search_embedding_max_retries` | Number of retries likewise for search (`search_documents`) (default 2). `0` does not retry (unlimited cannot be specified) | `VECTOR_DB_SEARCH_EMBEDDING_MAX_RETRIES` |
| `[vector_db]` | `embedding_retry_interval_seconds` | Interval of the retries above (seconds, default 10; shared by ingestion and search) | `VECTOR_DB_EMBEDDING_RETRY_INTERVAL_SECONDS` |
| `[vector_db]` | `embedding_batch_size` | Number of chunks per embedding request (default 16; ingestion groups chunks of several files) | `VECTOR_DB_EMBEDDING_BATCH_SIZE` |
| `[vector_db]` | `embedding_encoding_format` | How embeddings are received (`base64` default, `float`). `base64` gives smaller responses that parse faster. Endpoints that do not support it (returning 400/422) switch to `float` automatically | `VECTOR_DB_EMBEDDING_ENCODING_FORMAT` |
| `[vector_db]` | `embedding_timeout_seconds` | Timeout in seconds per embedding request (default 120) | `VECTOR_DB_EMBEDDING_TIMEOUT_SECONDS` |
| `[vector_db]` | `query_prefix` / `document_prefix` | Strings added to the beginning of search terms/documents (default `auto`, decided from the `model` name; empty adds nothing; any other value adds that value. To keep trailing spaces, enclose in double quotes. Changing `document_prefix` needs a rebuild. See "Preparing and configuring the embedding server") | `VECTOR_DB_QUERY_PREFIX` / `VECTOR_DB_DOCUMENT_PREFIX` |
| `[vector_db]` | `chunk_size` / `chunk_overlap` | Maximum characters per chunk (default 800) and characters overlapped between adjacent chunks (default 100, less than `chunk_size`) | `VECTOR_DB_CHUNK_SIZE` / `VECTOR_DB_CHUNK_OVERLAP` |
| `[vector_db]` | `include_extensions` | Extensions to ingest (comma-separated. Supported formats are `.pdf .docx .xlsx .xlsm .pptx .md .txt .csv` and image files `.png .jpg .jpeg .gif .bmp .webp .tif .tiff .heic .heif`. Image files register only their paths if `image_input = false`) | `VECTOR_DB_INCLUDE_EXTENSIONS` |
| `[vector_db]` | `text_extensions` | Extensions read as text like `.txt`, in addition to the supported formats (comma-separated; empty by default; e.g. `.step, .igs, .mat`). To ingest them, also list them in `include_extensions`. Files whose content is binary (contains NUL) register only their paths. Extensions of the supported formats and image files are still read in their own way | `VECTOR_DB_TEXT_EXTENSIONS` |
| `[vector_db]` | `max_file_mb` | Size limit of one ingested file (MB, default 50; larger files are listed in the failure list). **Shared by all instances** (cannot be overridden per instance; can be changed in "Admin settings" of the settings dashboard) | `VECTOR_DB_MAX_FILE_MB` |
| `[vector_db]` | `image_input` | Whether to input images to the embeddings (default false). If true, the formats in `image_input_extensions` (default `.pdf`) also embed per-page images in addition to the text, other Office files embed the images inside them (`embedded_images`), and image files (`.png .jpg .heic`, etc.) are embedded as images too. Needs an embedding model that supports image input, and Windows and Microsoft Office for Office files (see "Ingesting pages as images (image_input)") | `VECTOR_DB_IMAGE_INPUT` |
| `[vector_db]` | `image_input_extensions` | Document formats whose page images are also embedded with `image_input = true` (default `.pdf`; choose from `.pdf .docx .pptx .xlsx .xlsm`; if empty, none are rendered). Office files not included are embedded as their text and the images inside (`embedded_images`). Image files are embedded as images regardless of this setting | `VECTOR_DB_IMAGE_INPUT_EXTENSIONS` |
| `[vector_db]` | `embedded_images` | With `image_input = true`, whether to take out the images (photos, figures) inside Office files (`.docx .pptx .xlsx .xlsm`) not rendered as pages and embed each as an image (default true; Office is not started; see "Ingesting pages as images (image_input)") | `VECTOR_DB_EMBEDDED_IMAGES` |
| `[vector_db]` | `embedded_image_min_px` | Lower limit (px, default 128) of the width and height of images taken out by `embedded_images`. Images smaller in either (icons, etc.) are not embedded. 0 means no size filter | `VECTOR_DB_EMBEDDED_IMAGE_MIN_PX` |
| `[vector_db]` | `image_dpi` | Resolution at which pages are rendered as images with `image_input = true` (DPI, default 100) | `VECTOR_DB_IMAGE_DPI` |
| `[vector_db]` | `office_timeout_seconds` | Limit in seconds for one export of an Office file to PDF with `image_input = true` (default 180). When exceeded (stuck on an invisible dialog, etc.), that Office process is terminated and the file is listed in the failure list. **Shared by all instances** (cannot be overridden per instance; can be changed in "Admin settings" of the settings dashboard) | `VECTOR_DB_OFFICE_TIMEOUT_SECONDS` |
| `[vector_db]` | `ingest_temp_dir` | Folder for temporary files used only during ingestion (page image PNGs, images extracted from files, PDFs exported from Office). Empty (default) means the system temporary folder (`%TEMP%`). Relative paths are based on the project root (`${common_data_dir}` and `${instance}` cannot be used). It is created if missing; a folder for each ingestion run (`locohane_vdb_pages_*`) is created under it and deleted when the run ends. Specify another drive when the system drive is low on free space. **Shared by all instances** (cannot be overridden per instance; can be changed in "Admin settings" of the settings dashboard) | `VECTOR_DB_INGEST_TEMP_DIR` |
| `[vector_db]` | `ingest_workers` | Ingestion parallelism (default 1): the number of files prepared in parallel (the value of `ingest_processes` when it is 1 or more). The number of embedding requests sent at the same time is `ingest_embed_requests`. Parallel embedding also needs concurrent processing on the inference server (llama-server's `--parallel`) (see "Ingesting documents"). **Shared by all instances** (cannot be overridden per instance; can be changed in "Admin settings" of the settings dashboard; ingestion from the settings dashboard runs at most this many in total across all instances and collections) | `VECTOR_DB_INGEST_WORKERS` |
| `[vector_db]` | `scan_workers` | Number of folders read at the same time when scanning the source folder (threads, default 8). Effective for folders on file servers. **Shared by all instances** (cannot be overridden per instance; can be changed in "Admin settings" of the settings dashboard) | `VECTOR_DB_SCAN_WORKERS` |
| `[vector_db]` | `max_files_per_collection` | Maximum number of files ingested per collection (default 1000000). The excess is not ingested and a warning is shown on the Knowledge screen (already ingested files take priority, and the rest are chosen from the start in path order; see "Ingesting documents"). **Shared by all instances** (cannot be overridden per instance; can be changed in "Admin settings" of the settings dashboard) | `VECTOR_DB_MAX_FILES_PER_COLLECTION` |
| `[vector_db]` | `ingest_processes` | Number of child processes that extract text and render pages during ingestion (default 0 = no child processes; done in the `ingest_workers` threads). Set to 2 or more when there are CPU cores to spare and many PDFs, Excel files, etc. **Shared by all instances** (cannot be overridden per instance) | `VECTOR_DB_INGEST_PROCESSES` |
| `[vector_db]` | `ingest_embed_requests` | Number of embedding requests sent at the same time during ingestion (default 0 = same as `ingest_workers`). A file is sent in several requests, so this may be larger than the number of files. Also needs concurrent processing on the inference server (llama-server's `--parallel`). **Shared by all instances** (cannot be overridden per instance; can be changed in "Admin settings" of the settings dashboard) | `VECTOR_DB_INGEST_EMBED_REQUESTS` |
| `[vector_db]` | `top_k` | Number of results `search_documents`/`search_document_paths` return by default (default 5) | `VECTOR_DB_TOP_K` |
| `[vector_db]` | `max_result_chars` | Maximum characters of the whole result of `search_documents`/`search_document_paths` (default 6000) | `VECTOR_DB_MAX_RESULT_CHARS` |
| `[vector_db]` | `min_score` | Lower limit of the similarity (0.0-1.0, cosine similarity) of text chunks shown in results (default 0.3) | `VECTOR_DB_MIN_SCORE` |
| `[vector_db]` | `image_min_score` | Lower limit of the similarity of page images embedded with `image_input` (default 0.1). The similarity between search terms and images comes out lower than for text, so it is kept separately from `min_score` | `VECTOR_DB_IMAGE_MIN_SCORE` |
| `[vector_db]` | `path_min_score` | Lower limit of the similarity of file paths shown in `search_document_paths` results (default 0.3). Paths are short strings, so if the values come out differently from text, adjust it separately from `min_score` | `VECTOR_DB_PATH_MIN_SCORE` |
| `[vector_db]` | `rrf_weight_text` | Weight of the text embedding results when merging search results by rank (default 1.0; 0 disables it) | `VECTOR_DB_RRF_WEIGHT_TEXT` |
| `[vector_db]` | `rrf_weight_keyword` | Likewise, weight of the text keyword search (BM25) results (default 1.0; 0 disables it) | `VECTOR_DB_RRF_WEIGHT_KEYWORD` |
| `[vector_db]` | `rrf_weight_path_keyword` | In `search_document_paths`, the weight used when merging the file path keyword search (BM25) results by rank with the file path embedding results (weight 1.0) (default 1.0; 0 disables it) | `VECTOR_DB_RRF_WEIGHT_PATH_KEYWORD` |
| `[vector_db]` | `rrf_weight_image` | Likewise, weight of the page image (`image_input`) results (default 1.0; 0 disables it) | `VECTOR_DB_RRF_WEIGHT_IMAGE` |
| `[path_memory]` | `search_filename_weight` | When the search term is a full path, the weight given to the file name part in the similarity calculation (default 0.7; the rest is the similarity between folder parts) | `PATH_MEMORY_SEARCH_FILENAME_WEIGHT` |
| `[auth]` | `enabled` | Turns sign-in authentication on/off (`false` = no sign-in needed, as now) | `AUTH_ENABLED` |
| `[auth]` | `require_password` | With authentication on, whether a matching password is required (`false` = passes with the username only) | `AUTH_REQUIRE_PASSWORD` |
| `[chat_log]` | `enabled` | Enables/disables recording conversation logs (user messages, AI final responses) in text files | `CHAT_LOG_ENABLED` |
| `[chat_log]` | `dir` | Root directory where conversation logs are saved | `CHAT_LOG_DIR` |
| `[thread_store]` | `enabled` | Enables/disables the conversation thread list (left sidebar) and resuming | `THREAD_STORE_ENABLED` |
| `[thread_store]` | `db` | SQLite file where the thread list and step history are saved (a separate file from `data/checkpoints.sqlite`) | `THREAD_STORE_DB` |
| `[thread_store]` | `retention_days` | Retention in days of the thread list (default 90; 0 or less = kept indefinitely). The same threads' LangGraph conversation state (checkpoints.sqlite) and attachments are deleted with them | `THREAD_STORE_RETENTION_DAYS` |
| `[thread_store]` | `cleanup_interval_hours` | Interval (hours) of the automatic deletion check above | `THREAD_STORE_CLEANUP_INTERVAL_HOURS` |
| `[chat_starters]` | `prompts` | Canned prompt buttons shown when a chat starts (clicking sends it as is; several allowed) | `CHAT_STARTER_PROMPTS` |
| `[chat_starters]` | `prompts_en` | Canned prompt buttons used in sessions displayed in English (same format as `prompts`; if empty, `prompts` is used) | `CHAT_STARTER_PROMPTS_EN` |
| `[chat_starters]` | `max_buttons` | Upper limit of canned prompts laid out as buttons (default 4). When the display language has more, they are chosen from a list opened with a "Choose a canned prompt (N)" button instead (`frontend/src/components/StarterPrompts.tsx`; passed as `starter_max_buttons` of `/locohane/ui-config`). 0 or less always shows buttons | `CHAT_STARTER_MAX_BUTTONS` |
| `[checkpointer]` | `op_timeout_seconds` | Timeout in seconds per operation (aget_tuple/aput_writes, etc.) on LangGraph's conversation state SQLite (`[paths].checkpoint_db`). Falls back to rebuilding the checkpointer when exceeded | `CHECKPOINTER_OP_TIMEOUT_SECONDS` |
| `[checkpointer]` | `close_timeout_seconds` | Timeout in seconds for closing the old DB connection when rebuilding the checkpointer | `CHECKPOINTER_CLOSE_TIMEOUT_SECONDS` |
| `[checkpointer]` | `shutdown_drain_timeout_seconds` | Maximum seconds to wait for pending asynchronous tasks to finish at app shutdown | `CHECKPOINTER_SHUTDOWN_DRAIN_TIMEOUT_SECONDS` |
| `[mcp]` | `enabled` | Enables/disables automatic connection to MCP servers (the default; `"mcp"."enabled"` in `.locohane/settings.json` takes precedence if present) | `MCP_ENABLED` |
| `[mcp]` | `settings_path` | Path of `.locohane/settings.json` | `MCP_SETTINGS_PATH` |
| `[mcp]` | `connect_timeout_seconds` | Timeout in seconds for starting one server (process start + initialize + tools/list) | `MCP_CONNECT_TIMEOUT_SECONDS` |
| `[mcp]` | `call_timeout_seconds` | Timeout in seconds per MCP tool call (tools/call) | `MCP_CALL_TIMEOUT_SECONDS` |
| `[admin]` | `host` | Host the settings dashboard (admin tool) itself listens on. Not subject to override by `instances/<name>/config_overrides.json` | `ADMIN_HOST` |
| `[admin]` | `port` | Port the admin tool itself listens on | `ADMIN_PORT` |
| `[admin]` | `ssl_certfile` / `ssl_keyfile` | Paths of the server certificate and private key (PEM) for HTTPS. When both are given, the admin tool and the main instances listen over HTTPS. If both are empty, HTTP (default). See "5. Listening over HTTPS (optional)" | `SSL_CERTFILE` / `SSL_KEYFILE` |
| `[admin]` | `session_timeout_minutes` | Lifetime (minutes) of sign-in sessions to the admin tool | `ADMIN_SESSION_TIMEOUT_MINUTES` |
| `[admin]` | `backup_keep` | Number of generations of settings backups kept per instance | `ADMIN_BACKUP_KEEP` |
| `[admin]` | `stop_apps_on_exit` | Whether to also stop the main instances started as child processes when the admin tool exits | `ADMIN_STOP_APPS_ON_EXIT` |
| `[admin]` | `user_summary_refresh_time` | Time of day (HH:MM, default 03:00) to re-aggregate "Usage by user" on the monitor's "Conversations" tab every day. Empty disables automatic aggregation (only the "Aggregate / refresh" button aggregates) | `ADMIN_USER_SUMMARY_REFRESH_TIME` |
| `[admin]` | `assistant_enabled` | Whether to enable "Ask AI" (the admin assistant) at the top right of the dashboard. false hides the button and the API returns 404 | `ADMIN_ASSISTANT_ENABLED` |
| `[admin]` | `assistant_llm_instance` | Name of the instance to take the LLM endpoints for the admin assistant's answers from. If empty, the `[llm]` of the instance being asked about. Can be changed in "Admin settings" of the settings dashboard (not per instance) | `ADMIN_ASSISTANT_LLM_INSTANCE` |
| `[admin]` | `assistant_max_keys` | Maximum number of config.ini keys close to the question passed to the AI | `ADMIN_ASSISTANT_MAX_KEYS` |
| `[admin]` | `assistant_max_docs` | Maximum number of paragraphs of README_DETAIL.md and the API reference close to the question passed to the AI (0 passes none) | `ADMIN_ASSISTANT_MAX_DOCS` |
| `[admin]` | `assistant_use_embedding` | Whether to use embeddings (`[vector_db] embedding_url`) to choose the keys and paragraphs close to the question. If false, character 2-grams only | `ADMIN_ASSISTANT_USE_EMBEDDING` |
| `[admin]` | `assistant_embedding_instance` | Name of the instance to take the embedding endpoints from. If empty, it is searched automatically | `ADMIN_ASSISTANT_EMBEDDING_INSTANCE` |
| `[admin]` | `assistant_max_history_messages` | Maximum number of recent conversation messages passed to the AI | `ADMIN_ASSISTANT_MAX_HISTORY_MESSAGES` |
| `[admin]` | `assistant_reasoning_effort` | The reasoning depth used for "Ask AI" answers (same values as `[llm] reasoning_effort`; default `low`). A consultation only advises based on the settings and explanations found, so it thinks shallowly to answer quickly. If empty, the `[llm] reasoning_effort` of the instance whose LLM is used for answers. It is used only when it is shallower than the instance setting (the instance setting stays when the instance uses `none`, `enable_thinking=false`, `default`, empty, or a shallower value). Unsupported values can cause errors with some models | `ADMIN_ASSISTANT_REASONING_EFFORT` |
| `[admin]` | `instances_dir` | Root of the per-instance directories (default `../Locohane_Agent-Settings/instances`). Also used as the location the default instance's `.env` and `config_overrides.json` are read from when started directly with app.bat. When changed, move the existing contents by hand | `INSTANCES_DIR` |
| `[data_backup]` | `enabled`, `dest_dir`, `times`, `weekdays`, `keep`, `exclude_workdir`, `exclude_logs`, `exclude` | Defaults of the data backup (see "Data backup"). Shared by all instances (cannot be overridden per instance). Values saved on the settings dashboard (`<instances_dir>/data_backup.json`) take precedence | - |
| `[ui]` | `default_language` | Default display language (`auto` = the browser's language / `ja` / `en`). When a user chooses a language on screen, that takes precedence. The AI also answers in the chosen language (the "Language switching (Japanese / English)" section) | `UI_DEFAULT_LANGUAGE` |
| `[ui]` | `max_display_messages` | Maximum number of messages drawn on the chat screen (display-only thinning; `0` is unlimited) | `UI_MAX_DISPLAY_MESSAGES` |
| `[ui]` | `max_display_side_steps` | Maximum number of steps such as tool calls drawn in the side panel (display-only thinning; `0` is unlimited). Opening a thread from the history also sends only `max_display_messages` and this number of items (`src/thread_display.py`), and the screen thins the steps to the same numbers while generating. Scrolling the conversation to the top loads earlier messages `max_display_messages` at a time (`GET /locohane/threads/{id}/older`; off-screen messages are not rendered) | `UI_MAX_DISPLAY_SIDE_STEPS` |
| `[ui]` | `max_step_content_chars` | Maximum number of characters of each input / output of a side-panel step; the rest is neither sent to the screen nor saved in the thread history (default `20000`, `0` does not cut; what is passed to the LLM and the conversation logs are not cut) | `UI_MAX_STEP_CONTENT_CHARS` |
| `[ui]` | `paste_as_attachment_threshold_chars` | Pasting text of this many characters or more into the input box makes it a "pasted text" card (a `pasted-text-*.txt` attachment) instead of expanding it in the input box. When sent, it is passed to the LLM as text, not as a path (`0` or less disables it) | `UI_PASTE_AS_ATTACHMENT_THRESHOLD_CHARS` |
| `[ui]` | `max_input_chars` | Maximum characters per send (the input box + pasted text in total). While over, sending is not possible, and the backend also refuses (`0` or less is unlimited) | `UI_MAX_INPUT_CHARS` |
| `[ui]` | `token_usage_warn_threshold` | When the total tokens of a "per request" row of the token usage card (one row each for the main agent and running sub-agents / batch delegation groups; summarizing calls for context compaction appear as a "compaction (most recent)" row and are also added to the conversation total; judged per row) reach this value or more, it is shown in bold orange (`0` or less disables it) | `UI_TOKEN_USAGE_WARN_THRESHOLD` |
| `[ui]` | `token_usage_alert_threshold` | Same as above, bold red at this value or more (takes precedence over `token_usage_warn_threshold`; `0` or less disables it) | `UI_TOKEN_USAGE_ALERT_THRESHOLD` |
| `[persona]` | `name` | The name of this instance's AI. Inserted into the Identity of the system prompt (`{{persona}}` in `system_prompt.md`, `render_persona_block` in `src/config.py`) and used when it introduces itself. Blank means not inserted (with all three blank, the default, it behaves as Locohane as before). Can also be changed in the instance's "Display settings" tab of the settings dashboard (section "Display settings (shared + per instance)"). Takes effect after a restart | `PERSONA_NAME` |
| `[persona]` | `gender` | Same as above, the AI's gender (blank means not inserted) | `PERSONA_GENDER` |
| `[persona]` | `personality` | Same as above, the AI's personality and speaking style (may span lines). Applied not only to tone and wording but also to attitude and reactions (unmotivated, refuses to proceed until convinced, short-tempered, etc.), with an instruction not to fall back to a polite default voice. A short reminder (`render_persona_reminder`) is also appended to the end of the system prompt. Procedures, delegation rules and the approval flow are still followed when it works | `PERSONA_PERSONALITY` |
| `[websocket]` | `ping_interval_seconds` | Interval in seconds of liveness pings of the WebSocket (Socket.IO) between the browser and the server. A different layer from `[llm].stream_chunk_timeout_seconds` (communication with the LLM server) | `WEBSOCKET_PING_INTERVAL_SECONDS` |
| `[websocket]` | `ping_timeout_seconds` | If no response to the latest ping is received after waiting this many seconds, the connection is considered disconnected. Too short a value tends to disconnect wrongly during periods when the event loop tends to block waiting for LLM responses (such as long `dispatch_agent` runs) | `WEBSOCKET_PING_TIMEOUT_SECONDS` |

If an environment variable is set, it takes precedence over the value in `config.ini` (for details see `src/config.py`).

For the table of reasoning parameters per `provider`, see `build_extra_body()` in `src/llm/dialect.py`. The table has been verified with `tools/probe_reasoning_dialect.py` (llama-server b10437 / Qwen3.8, vLLM 0.30.0 / Qwen3.5-9B-AWQ). When you change the server version or model, you can check with `python tools/probe_reasoning_dialect.py --base-url <URL>/v1 --model <model name> --provider <llama_cpp|vllm>`.

## Configuring sign-in authentication

With `[auth] enabled = true`, a sign-in screen is shown, and signing in with a username/password
is required. The actual usernames and passwords, and the JWT signing key,
**are secrets, so they are not put in config.ini but managed in `.env` (environment variables)**.

1. Run `python -m src.ui create-secret` and set the output value in
   `LOCOHANE_AUTH_SECRET` of `.env` (required with `[auth] enabled = true`;
   if not set, it stops with an error at startup).
2. Register the pairs of usernames/passwords that can sign in in `AUTH_USERS` of `.env`
   in Python list form `[["username","password"], ...]`
   (see `.env.example` for the format and examples). To split it over several lines for readability,
   enclose the whole value in single quotes (`'`) (by python-dotenv's specification,
   unquoted values cannot span several lines). Example:
   ```
   AUTH_USERS='[
       ["alice", "password1"],
       ["bob", "password2"]
   ]'
   ```
3. Set `enabled` / `require_password` in `[auth]` of `config.ini`.
   With `require_password = false`, the password does not matter as long as the username
   is registered in `AUTH_USERS`.
4. The sign-in form is implemented in our own frontend (`frontend/`), so
   if you change the frontend, rebuild it with `cd frontend && npm run build`
   to reflect it in `public/build`.

**Never commit `.env`** (it is .gitignored, but be careful with how the values are handled).

## Recording conversation logs

With `[chat_log] enabled = true`, user messages and the AI's final responses (not including the details of tool runs
or thinking) are recorded in text files without using a database.

- Location: written under `[chat_log].dir` (default `./data/logs_chat`) in the structure
  `<username>/<date time>_<thread_id>.log` (the date time includes seconds).
- The username is the identifier of the signed-in user (see `[auth]`). When not signed in with `[auth] enabled = false`,
  they are grouped as `anonymous`.
- One conversation (thread_id) keeps appending to one file (the file does not change
  even across days). When a thread is resumed from the left sidebar, appending continues to the existing file
  of the same thread_id (it is not split into a new file).
  The moment it was resumed is recorded in the file as a separator line `----- resumed YYYY-MM-DD HH:MM:SS -----`.

## Tutorial (chat screen)

When a user opens the chat screen for the first time (including, once, users who already have conversations from versions before the tutorial), a tutorial appears (`frontend/src/components/ChatTutorial.tsx`).
The explanation card is shown near the highlighted place (below, above, right or left, whichever side fits on the screen without covering it). The first step with no target (welcome) is shown in the center of the screen; steps with no side that fits show it at the bottom right. At mobile width (768px or less), the card becomes a full-width band docked to the edge opposite the highlighted place (top or bottom), with its height fitted to the free space (the text scrolls inside the card; for large targets such as the whole conversation area it is docked to the top). Places inside a drawer, such as the conversation list and the run details, are shown on mobile by highlighting the button that opens them, with explanations reworded for mobile.
Going on with "Next" following the explanation card, it highlights and explains, in order: welcome → input field → attachments → working folder → reasoning depth →
starter buttons (only if there are any) → run details → display settings. Then it puts an example instruction in the input field; when the user presses "Send",
it moves on automatically to "The AI is thinking", when the answer arrives it explains how to correct answers (a hello world). Then the user actually operates the conversation list:
press "New chat" → on the new conversation, open this conversation from the list → the conversation is open (the whole conversation area is highlighted; renaming and deleting) →
continue a conversation (the input field is highlighted) → press "New chat" again →
the closing explanation on a new conversation (center of the screen). "New chat" and clicking the list reload the page, so the next step is kept in sessionStorage
(`la-chat-tutorial-resume`, this tab only) and the tutorial resumes from it after the reload. The conversation list steps appear only with `[thread_store] enabled = true`. Whether to include the starter step is decided when it starts (so the step numbers do not shift when sending hides the starter buttons).
The steps waiting for the send, for the answer and for a click move on automatically when the message is sent, the answer starts to appear or the item is pressed; meanwhile "Next" and "Back" cannot be pressed
(the button shows “Press "Send" to go on” etc.). When the answer starts to appear, it switches to "The answer has arrived", where "Next" cannot be pressed until the answer is finished (the button shows "Available when the answer is done"). The card of the send step is placed above the whole input field so it does not hide the example instruction.
It does not cover the screen, so you can operate it while reading. The tutorial texts do not contain the app name (the display settings may set it to your company's AI name).
The first heading has no name either; it is just "Welcome".

- **When it appears automatically**: a new chat is open (no conversation in the URL), nothing has been sent on this screen yet, and the user has not finished it yet.
  The number of conversations is not checked (users who already have conversations see it once too). It also appears with `[thread_store] enabled = false` (without the conversation list steps).
- After finishing with "Done" or "Skip", it does not appear automatically again. The marker is kept per user on the server
  (`chat_tutorial_done_at` in `metadata_json` of the `users` table in the conversation DB `[thread_store] db`;
  `GET /locohane/tutorial` and `POST /locohane/tutorial/done`), so it does not appear in another browser or PC either. In anonymous mode, everyone shares one marker.
  Only with `[thread_store] enabled = false` is the browser's localStorage (`la-chat-tutorial-done:<username>`) used.
  Right after startup, when the server is not ready yet (503), it asks again after a while; if it cannot get an answer, it does not appear automatically. If the page is closed midway, it appears again the next time.
- It can be started at any time with "Start the tutorial" in the display settings (palette icon).
- Parts in closed drawers at mobile width (conversation list, run details) are not highlighted; only the explanation is shown.

### Attaching files

Besides the input field's paper clip button and pasting an image into the input field with Ctrl+V, files can be attached by dragging and dropping
them onto the chat screen (the column with the conversation and the input field; `frontend/src/components/Composer.tsx`; the whole column is
outlined with a dashed line while dragging). Drops on the conversation list, run details and the 3D viewer are not accepted (the 3D viewer AI's input
box takes its own), and the browser is kept from opening the file and leaving the page there. Folders are not attached. Nothing is accepted while
the input field cannot be used (for example while the AI is asking for a file).

The size limit per file is `max_size_mb` in `[features.spontaneous_file_upload]` of `src/ui/config.toml` (default 500; a change takes effect after
a restart). Files over it are refused before uploading, and the name and reason of each file that could not be attached are shown above the input field.

## Conversation thread list and resuming (left sidebar)

With `[thread_store] enabled = true` (default), a list of past conversations is shown in a sidebar
on the left of the screen, and choosing one resumes it together with LangGraph's conversation state
(like ChatGPT/Claude). The implementation is `src/thread_store.py` (a lightweight in-house store implementing `src/ui`'s
`BaseDataLayer`, `data/chat_threads.sqlite`) and
`frontend/src/components/Sidebar.tsx`.

- **How owners are separated**: with `[auth] enabled = false` (default), all conversations are
  grouped into one bucket, `anonymous`, and shown as a single list
  (the same behavior as `[chat_log]`). With `[auth] enabled = true`, each signed-in user
  sees only their own threads.
- **Listing, renaming, deleting**: uses our own `GET/PUT/DELETE /locohane/threads*`
  endpoints (`app.py`).
- **How resuming works**: the thread ID held by the screen's session (`cl.context.session.thread_id`)
  is used as is as LangGraph's checkpoint separation key (`on_chat_start`).
  The same ID is passed when resuming, so the conversation state on the LangGraph side is carried over automatically.
  `@cl.on_chat_resume` is a lightweight version of `on_chat_start` and does not resend the welcome message etc.
  (past messages are replayed automatically on resume).
- **While loading**: until `resume_thread` arrives for the opened conversation (`?thread=<id>`), the message area shows
  "Loading the conversation…" instead of "No messages yet" (`useResumingThread` in `frontend/src/components/MessageThread.tsx`:
  loading lasts until `frontend/src/chat/connection.ts` sets `currentThreadId` on resume_thread or `resumeThreadError` on failure, at most 60 seconds).
- **Enabling resume in anonymous mode**: in anonymous mode, `resume_thread()` in `src/ui/socket.py`
  resumes the conversation as one of the shared `anonymous` user.
- **Persisting attachments and embedded images**: attachments such as `provide_download`/`analyze_image` with
  `show_in_chat=True`, and images embedded directly in answer text,
  are copied to `data/elements/` (see `[elements]`) so they can be shown in resumed threads and
  after restarting the process (`create_element`/`get_element`/`delete_element` in `src/thread_store.py`,
  `_embed_local_images_as_session_urls` in `app.py`). However, calling `analyze_image` with
  `show_in_chat=False` (default) does not show anything in the chat UI, so
  it has nothing to do with this persistence.
- **Updating the "generating" display (polling)**: whether another tab or PC is generating does not arrive live, so each open tab
  asks the server (the sidebar list, the state of the open conversation, and whether another conversation of the same user is
  generating). With many users the number of requests becomes server load directly, so the interval changes with the situation
  (`frontend/src/utils/adaptivePolling.ts`). With nothing generating it is 20 seconds; once something is generating it starts at
  3 seconds and grows the longer it keeps generating, stopping at 15 seconds (because a turn can stay "generating" for a long
  time while waiting for an approval, an answer or the 3D viewer). In the sidebar list, threads waiting for the user
  (`isWaitingForUser`) do not count as generating. Hidden tabs do not ask; when a tab becomes visible it asks once right away.
  Noticing that generation started elsewhere can take up to 20 seconds, but parallel sending by the same user is refused by the
  main app (`on_message`).
- **Concurrent access to the conversation DB**: `[thread_store] db` is opened with the WAL journal (`init_db` in
  `src/thread_store.py`). Reads such as the admin tool's aggregation do not make the main app's writes (saving messages) wait.
  When writes collide, it waits up to 10 seconds (`BUSY_TIMEOUT_MS`). The main app shares one connection to this DB in the
  whole process, so while it waits, everyone's list and conversation loading stops.
- **Retention**: threads not updated for `[thread_store] retention_days` (default 90 days) are deleted automatically, together
  with the same threads' LangGraph conversation state (`checkpoints.sqlite`) and attachments. The same happens when a user
  deletes a thread from the list (`_delete_thread_checkpoints` in `app.py`).

---

## Switching the working directory (toolbar)

The working directory that `run_script`/`execute_python_code` read and write is by default
`_tmp_<name>` under the sandboxed `[default_workdir]`
(see "Where data is stored" above), but from the folder icon on the toolbar of the chat input box
(`frontend/src/components/WorkDirButton.tsx`), it can be switched per conversation (thread)
to the user's own real project folder etc. with an absolute path.

- **Input method**: not the OS-native folder selection dialog but a popover where the absolute path string is
  typed directly (when the server and browser are on different machines, the native dialog appeared only on the server side
  and the client looked frozen). "Reset to default" goes back to the setting based on
  `[default_workdir].dir` of `config.ini`.
- **When it can be changed**: only while no message has been sent in a new chat,
  or in a resumed thread with nothing sent yet. In chats where messages have been sent, the icon is
  disabled (changing the working folder after sending makes the behavior hard to understand).
- **Validation and fallback**: when set, the server actually tries listing the directory and
  creating/writing/deleting a temporary file to judge whether it can read and write
  (`probe_workdir_access` in `src/tools/check_work_dir_status.py`). If it is judged nonexistent,
  unreadable, or (where writing is needed) unwritable, it automatically falls back to `default_workdir`
  so that it errs on the safe side even if the LLM neglects to check.
  The result can also be checked with the `check_work_dir_status` tool.
- **Scope**: it is only saved in `cl.user_session` (per conversation);
  `config.ini` itself is not changed. Other conversations and other users are not affected.

---

## Switching the reasoning depth (toolbar)

The gauge icon in the chat input toolbar (`frontend/src/components/ReasoningEffortButton.tsx`) lets each user
override `[llm].reasoning_effort`.

- **Choices**: "config.ini setting" (default; uses `[llm].reasoning_effort` as is), `none`, `minimal`, `low`,
  `medium`, `high`, `xhigh`, `max`. Which values are accepted depends on the model template, and unsupported values make
  the request fail (see `reasoning_effort` in "Configuration reference").
- **How it is applied**: the chosen value is saved in the browser's localStorage (`la-reasoning-effort`) and sent with every
  message in its metadata (`reasoning_effort`). `on_message` in `app.py` detects the change and rebuilds the graph
  (`with_reasoning_effort()` in `src/config.py`). It applies to the main agent and to `dispatch_agent` subagents, not to
  the summaries of context compaction.
- **When it can be changed**: the icon is disabled while generating (including while waiting for an `askUser` answer).
  The turn is fixed to the value at the time of sending, so it never switches in the middle of a turn.
- **Scope**: saved per browser; `config.ini` itself is not changed.

---

## Additional instructions during work (interjection)

You can keep typing in the input box while the AI is working; sending passes the text on as an additional instruction
without stopping the work (the same behavior as typing an instruction while ClaudeCode is processing). While generating,
an "Add instruction" button appears next to the stop button instead of the send button (Enter also works).

- **When it is passed on**: right before the main agent's model is called next (the point where the results of all running
  tool calls are in). Running tools and `dispatch_agent` subagents are not interrupted; the instruction is passed on after they
  finish (it does not reach subagents directly). An instruction sent while the final answer is being generated is processed
  right after the answer as the next message. An instruction sent while waiting for plan approval (the `approve_plan` buttons)
  is passed on at the step after approval or rejection.
- **What you see**: after sending, "Will be passed at the next step" is shown above the input box, and once it enters the
  conversation it appears in the chat as your message (it remains when the thread is resumed). An instruction that could not be
  accepted because the turn was ending is shown as "Will be sent when the work ends" and is sent as a normal message after the
  turn. When you stop the turn with the stop button, instructions not passed on yet are not put back in the input box; they are sent
  as a normal message after the stop cleanup and the work continues (while a sub-agent runs, instructions are not passed on until it
  finishes, so stopping passes them on first). If you send a message yourself right after stopping (before they are resent), they are
  put in front of your message and sent together. If a resent instruction is not accepted (the wait for the cleanup passed
  `_STOP_WAIT_SECONDS`, or another conversation is generating), it is put back in the input box (the notice of the rejection has the
  rejected message's ID in its metadata; `REJECTED_MESSAGE_METADATA_KEY` in `app.py`). Instructions not passed on because the turn
  was interrupted by an error, and instructions not known to have been accepted because of a communication error, are put back in
  the input box. For instructions discarded without being passed on, the attachment copies made on acceptance are deleted
  (`_discard_injection_files` in `app.py`).
- **What can be sent**: text and attachments (attachments alone are fine). The length limit is `[ui] max_input_chars`
  (including pasted text). Attachments are copied, when accepted, to the same per-thread folder as a normal send
  (`_tmp_<…>/uploads/<send time>/`), and the text for the LLM (saved locations with `@N`, expanded pasted text) is built at
  that point as well (`_build_injection` in `app.py`). The instruction enters the conversation later, but it is not affected
  even if the uploading session is gone and the temporary files have been deleted by then. The chat shows the text together
  with the attachments. Attachments must have been uploaded in a session of the same owner and the same conversation.
  It can also be sent from a screen that moved to another conversation while generating and came
  back (where the original session is the one generating). Several instructions arriving together are passed to the LLM as one
  message (they are shown one by one on screen).
- **Relation to subagents**: only the main agent's graph takes instructions; they never enter the subagent loop
  (`src/subagent.py`). An instruction sent while `dispatch_agent` runs enters after its result has returned to the main agent.
- **Stop and failures**: pressing the stop button (on your own screen or on a screen you came back to) closes the queue at once,
  and instructions not yet in the conversation are discarded in the backend (the screen resends them as a normal message after the
  turn ends; `stopWithPending` in `Composer.tsx`). Instructions that entered the
  conversation without being shown are removed. Retries after loop detection or communication errors and in-turn context
  compaction neither lose instructions that already entered nor duplicate them (`tests/test_user_injection_failures.py`).
  If a normal message arrives while the same conversation is still generating, it is not processed and a notice is returned
  (a second turn is never run in parallel). Right after the stop button (e.g. resending the instructions that were not passed on), the turn waits up to 120 seconds for the stopped turn and the stop cleanup (killing sub-agents and background jobs,
  force-closing the LLM connections, rebuilding the graph) to finish ("Waiting for the stopped task to finish cleaning up..."
  is shown; `_wait_for_stopped_turn` in `app.py`). Before, the cleanup also closed the new turn's LLM connections and
  sub-agents so generation failed, or the end signal of the old turn arrived after the start of the new one and the screen
  looked frozen. After waiting, the "generating" state is sent again.
- **Relation to context compaction**: compaction protects "everything from the last user message on" from being summarized, but
  a mid-turn additional instruction is not used as that starting point (otherwise the request itself would be summarized away;
  `find_last_user_message_cut_index` in `src/message_history.py`). The instruction comes after the request, so it stays verbatim.
- **How it works**: the frontend (`frontend/src/components/Composer.tsx`) posts to `POST /locohane/threads/{id}/inject`
  (unlike the other `/locohane/threads*` routes, it is registered even with `[thread_store] enabled = false`), and
  `src/user_injection.py` puts it in a per-thread queue (accepting only while a turn runs; 409 when closed). Right before the
  graph calls the model (the `inject` node before `agent` in the handwritten implementation, `pre_model_hook` in the prebuilt one),
  the queue is drained and added to the conversation history as a `HumanMessage` (with a preface telling the LLM that it arrived
  during the work), and the custom event `user_injection_applied` tells `app.py` to show it in the chat. Anything left after the
  final answer is drained by `_on_message_impl` in `app.py` at the end of the turn. The chat log (`[chat_log]`) records it as
  `[additional instruction]`.

---

## Language switching (Japanese / English)

The chat screen, the settings dashboard and the AI's responses can be switched between Japanese and English per user.

- **How to choose**: on the chat screen, the display settings at the top right (palette icon) -> "言語 / Language", or the bottom of the sign-in screen.
  On the settings dashboard, the selector at the top right (the bottom on the sign-in screen) (switching reloads the page). The chosen language is saved
  in the browser's localStorage (`la-language`). The chat screen and the settings dashboard are on different ports (different origins),
  so choose in each.
- **Default**: for users who have not chosen yet, `[ui] default_language` (with `auto`, the browser's language: English if English, Japanese otherwise).
  It can be changed with a selector on the config.ini screen of the settings dashboard.
- **Texts for the LLM are English-based**: the prompts under `system_prompt/`, `agents/*.md`, tool docstrings and return values
  (the error prefix is `Error:`, script output uses `[exit code]`, `[stdout]` and `[stderr]`), the bundled skills (SKILL.md,
  references, script messages) and the prompts of the admin assistant and the Skill Lab are written in English.
- **The AI's response language**: according to the session's display language, a response language instruction is added to the end of `system_prompt.md`
  (`response_language_directive()` in `src/i18n.py`; added for both Japanese and English) and the graph is rebuilt. When switched mid-conversation,
  it takes effect from the next send (a response being generated stays as is). Likewise, the admin assistant answers in the dashboard's display language
  (`response_language_instruction()` in `admin/i18n.py`). evals run outside a session, so the instruction for the default language (Japanese) is added.
- **Logs are in English**: the app logs (`app_*.log`) and the admin tool's logs are written in English. The monitor can also read the Japanese log format from before rotation.
- **config.ini descriptions**: the authoritative version is the Japanese comments in config.ini. When the settings dashboard is displayed in English, the descriptions and
  group headings of the English catalog (`admin/ini_catalog_en.py`) are returned. When you add config.ini keys or change descriptions, update the catalog
  too (`tests/test_admin_ini_catalog_en.py` checks that every key has an English translation).
- **Not translated**: messages already sent (they stay in the language at the time of sending), developer-facing code comments and Python
  docstrings, and developer documents such as `skills/SKILLS_README.md`.
- **Welcome message and help**: `public/settings/welcome.md` and `system_prompt/help.md` have no per-language files;
  there is only one English file each (the LLM relays help in the user's language). To make it Japanese, rewrite welcome.md in "Display settings"
  of the settings dashboard. The English canned prompt buttons are `[chat_starters] prompts_en`.

### Where texts live and how to add translations

| Target | Location | How to write |
|------|----------|--------|
| Chat screen (React) | `frontend/src/i18n/messages.ts` | Write `ja` and `en` per key (`'composer.placeholder'`, etc.), and use `useI18n().t('key')` in components. Run `npm run build` after changes |
| System notices, buttons and Step names of the chat (Python) | `MESSAGES` in `src/i18n.py` | Write `ja` and `en` per key, and use `i18n.t("key")`. The session's language is `lang` in `cl.user_session` |
| Settings dashboard (screens) | `admin/static/i18n_en.js` | The Japanese original text itself is the key. In JS use `_t("original")` (variable parts like `_t("{0} を停止します", name)`); templates in `index.html` are translated automatically by `clone()` |
| Settings dashboard (server errors) | `EN` in `admin/i18n.py` | The Japanese original text is the key: `_t("インスタンス {0!r} が見つかりません。", name)`. The language comes from the `X-Locohane-Lang` header (added by `api()` in `admin.js`) |

Texts whose translation was forgotten are shown in Japanese (nothing breaks). `tests/test_i18n.py`, `tests/test_admin_i18n.py`
and `tests/test_admin_ini_catalog_en.py` check that keys have English translations and that the placeholders (`{0}`, etc.) match.

Message prefixes such as `🔢 トークン使用量` (`*_PREFIX` in `app.py` and `frontend/src/utils/messageTree.ts`) and
`SUBAGENT_MESSAGE_AUTHOR` are markers for telling message kinds apart, so they are not translated (the frontend translates their display).

---

## Settings dashboard (admin tool)

A separate admin tool (the `admin/` package, `http://127.0.0.1:8001` by default) that lets you change `config.ini` (all sections except `[admin]`),
`public/settings/` (header, tab title, welcome message, icon) and sign-in users
from a browser UI without a text editor. It runs as a separate process on a separate port from Locohane itself
(`app.py`, `http://127.0.0.1:8000` by default).

In addition, it can **start, stop and restart Locohane as several instances at the same time**
(e.g. adding a second instance that runs with another model and other endpoints). Each instance is completely separated
in its data such as conversation history, persistent memory and uploads, its settings override diff, and its sign-in users.

![Dashboad](admin/Dashboad_01.png)

The left sidebar of the `config.ini` tab has preset buttons that narrow the display to frequently changed keys
(press again to clear). The target keys are defined in `CONFIG_PRESETS` of
`admin/static/admin.js`.

- **Parallelism**: `[llm] max_concurrent_requests`, `[graph] max_parallel`, `[subagent] max_parallel`
- **Token control**: `[graph] token_guard_soft_threshold`, `[subagent] token_guard_soft_threshold`, `token_guard_hard_threshold`, `[context_compaction] enabled`, `token_threshold`, `single_request_token_threshold`, `pre_note_threshold`
- **Chat starters**: `prompts` (Japanese), `prompts_en` (English) and `max_buttons` of `[chat_starters]`. At the top, a table shows the
  Japanese and English starter prompts side by side by position; a row that exists in only one language can be translated into the other
  with "AI translate" (per row) or "AI translate all missing ones" (`POST /api/instances/{name}/config/translate-starters` in
  `admin/memories.py`; the LLM is the same as for memory translation, "LLM for answers" in the admin settings; it only fills the fields and
  does not save)
- **Skills**: `[paths] project_locohane_dir`, `[subagent] agent_type_run_script_allowlist`, `[main_agent_tool_guard] allow_entries`, `[plan] plan_approval_exempt_scripts`, each key of `[skill_creator]`, `[skill_lab] instance_locohane_dir`
- **Vector DB**: `enabled`, `backend`, `distance`, `qdrant_url`, `qdrant_preset`, `embedding_url`, `local_embedding_model`, `local_embedding_device`, `local_embedding_device_id`, `local_embedding_ram_limit_mb`, `local_embedding_vram_limit_mb`, `local_embedding_threads`, `local_embedding_max_tokens`, `embedding_routing_strategy`, `embedding_max_retries`, `search_embedding_max_retries`, `embedding_retry_interval_seconds`, `embedding_encoding_format`, `query_prefix`, `document_prefix`, `image_input`, `image_input_extensions`, `embedded_images`, `embedded_image_min_px`, `image_dpi`, `office_timeout_seconds`, `ingest_temp_dir`, `ingest_workers`, `ingest_processes`, `ingest_embed_requests`, `scan_workers`, `max_files_per_collection`, `chunk_size`, `chunk_overlap`, `max_file_mb`, `top_k`, `max_result_chars`, `min_score`, `image_min_score`, `path_min_score`, `rrf_weight_text`, `rrf_weight_keyword`, `rrf_weight_image`, `rrf_weight_path_keyword` of `[vector_db]`

Presets consisting only of keys not shown for that kind of instance are not shown (skill tuning workers show few keys, so they have no presets).
When the dashboard is displayed in English, the description of each key comes from the English catalog `admin/ini_catalog_en.py` (the Japanese comments in config.ini are authoritative).

### How to start

```cmd
admin.bat
```

When started, `instances/default/` is created automatically if missing (the same
`127.0.0.1:8000` as `app.bat`), and instances with `autostart=true` (by default
only `default`) are started as child processes. Sign in to the admin tool from
`http://127.0.0.1:8001` (see "Sign-in" below).

The host and port the admin tool itself listens on are specified with `ADMIN_HOST`/
`ADMIN_PORT` in `admin.bat` (they take precedence over the `[admin]` section of `config.ini`.
To change them, open `admin.bat` in a text editor and rewrite these 2 lines).

#### Getting started tutorial

On the first start (when `instances/` does not exist and `default` is created) and when you create a new app (chat) instance,
the dashboard shows a getting started tutorial (`admin/static/setup_guide.js`). As you go on with "Next" following the explanation card (shown near the highlighted place: below, above, right or left, whichever fits on the screen
without covering it; in the center for steps with no target; at the bottom right when nothing fits; on a narrow screen (900px or less), a full-width band docked to the top or bottom edge opposite the target, with the target scrolled toward the top; beside an open dialog whose contents are not the target, or behind it if it does not fit), the tutorial opens the screens and highlights the places to look at. In the config.ini steps, only the settings of
that step are shown.

1. Instance list: welcome → the instance list (what an instance is) → the card (display name, address, state) → card status → card buttons →
   "+ Add instance" → press "Settings" on that instance's card (moves on when the settings screen opens) → how to read the config.ini screen
2. config.ini: `[llm] main_url` → `[graph] token_guard_soft_threshold` → the three keys of the "Concurrency" preset → `[paths] common_data_dir` →
   `[paths] project_locohane_dir` → `[subagent] agent_type_run_script_allowlist` → `[main_agent_tool_guard] allow_entries` →
   `[plan] plan_approval_exempt_scripts` → `[vector_db] enabled` → `backend`, `qdrant_url`, `qdrant_preset` →
   `include_extensions`, `text_extensions`, `image_input_extensions` → `embedding_url` → `embedded_images` →
   `[auth] enabled`, `require_password` → saving the changes ("Review changes" → "Save these changes"; if there are unsaved changes, it asks before going on)
3. The "Users" tab → the "Display settings" tab → the "Knowledge" tab → the "Memory" tab → the "Admin settings" tab at the top (ingest concurrency → child processes for text extraction and rendering →
   embedding request concurrency → source folder scan concurrency → maximum files per collection → maximum file size →
   Office PDF export time limit → temporary files for imports → Qdrant resend count → "LLM used for answers" of Ask AI →
   choose "default" (moves on when chosen) → press "Check connection" (moves on when the result appears) → on ✗, what to check (moves on when ✓) / on ✓, connected →
   "embedding for finding related settings", highlighting one item at a time, then "Save"; if there are unsaved changes, it asks before going on)
4. Back at the instance list, it asks you to press "Restart" ("Start" if stopped) on that instance's card so the saved settings take effect
5. Actually using "Ask AI": press "Ask AI" at the top right (moves on when the panel opens) → the consultation target (this instance is chosen) → an example consultation is put in the input field and sent
   ("Next" cannot be pressed until it is sent) → waiting for the answer (moves on when finished) → how to read the answer → press "Clear conversation" (moves on when cleared). If no answer was obtained, it explains how to fix
   "LLM used for answers" in the admin settings (choose again → check connection → save → send again) and moves on when an answer arrives. Meanwhile the explanation card is placed
   to the left of the consultation panel. Skipped when "Ask AI" is disabled
6. It asks you to press "Open" on that instance's card (the tutorial ends when you press it)

You can end it at any time with "Skip". Once finished or skipped, it is not shown automatically again. You can run it again at any
time with "Getting started tutorial" in the middle of the heading row of the instance list (it guides you with default, or the first app instance if there is none). Whether to show it is decided by whether
`instances/<instance name>/.tutorial_pending` exists (`admin/instances.py`; `tutorial_pending` of the list API), and finishing or
skipping removes it with `POST /api/instances/{name}/tutorial/done` (`tutorial_done` in the change history). It is not shown for skill tuning workers.

You can still start the `default` instance standalone with `app.bat` as before
(it follows the host/port of `instances/default/instance.json`). But
in that case the admin tool shows it as "Running externally", and it cannot be
restarted or stopped from there (a constraint of the exclusive lock
`src/instance_lock.py`, which prevents data corruption from multiple launches).

### Sign-in

Signing in to the admin tool uses a namespace separate from the sign-in users of Locohane itself (described below),
and **a password is always required** (not affected by the main app's `[auth].require_password`
setting). Set it in `.env` at the project root in the form

```
ADMIN_USERS=[["admin", "change-this"]]
```

(the same `[["username","password"], ...]` form as `AUTH_USERS`) (see `.env.example`).
If not set, the admin tool refuses to start. When sign-in failures from the same IP reach 5 (default), it is temporarily locked out.

### Priority and storage of settings

**config.ini is treated as the defaults, and the admin tool never rewrites config.ini itself.** Values changed in the UI are recorded per instance in
`instances/<instance name>/config_overrides.json`
(JSON `{"<section>": {"<key>": "<a string in the same form as written in config.ini>"}}`;
it does not exist until something is saved with the admin tool).

Priority (highest first): **environment variables > `config_overrides.json` > config.ini (defaults)**

(The `"mcp"` block of `.locohane/settings.json` separately further overrides
the effective values of the `[mcp]` section, as the highest-priority setting from before)

`load_config()` in `src/config.py` resolves this priority at startup
(the path of `config_overrides.json` can also be specified explicitly with the `CONFIG_OVERRIDES_PATH` environment variable;
if omitted, `instances/default/config_overrides.json`). Only the `[admin]` section (the admin tool's own settings)
is not subject to overrides and always uses the value in config.ini.

Before saving, values are actually validated by the type conversion and validation of `load_config()` itself,
and values that fail are not saved. On every save, the content before the change is backed up to
`instances/<name>/backups/` (keeping up to `[admin].backup_keep` generations), and it can be restored from the UI.

### Instances

Under `<instance name>/` of `[admin] instances_dir` (default `../Locohane_Agent-Settings/instances`; written as `instances/` below), each instance has the following.

```
instances/
├── default/                     # default instance (cannot be deleted)
│   ├── instance.json            # display name, host, port, whether to autostart
│   ├── config_overrides.json    # diff from config.ini (created on the first save)
│   ├── .env                     # instance-only sign-in users etc. (optional)
│   ├── settings/                # instance-only display settings (optional; see below)
│   ├── backups/                 # snapshots before saving/restoring
│   ├── .tutorial_pending     # marker that the getting started tutorial has not been finished yet (removed when finished or skipped)
│   └── app_stdout.log           # stdout of the main process
├── <other instance name>/
│   └── ... (same as above)
├── aws_cost.json                # AWS cost settings shared by all instances, entered in "Usage & cost" of the settings dashboard (see "Usage & cost")
├── admin_ai_usage.sqlite        # monthly token usage of the admin tool's AI use (Skill Lab, Ask AI) (see \"Usage & cost\")
├── admin_settings.json          # settings shared by all instances saved in "Admin settings" of the settings dashboard (see "Admin settings")
├── data_backup.json             # data backup settings saved on the settings dashboard (see "Data backup")
├── _admin_logs/                 # admin tool log (admin_*.log: progress of knowledge ingestion/deletion, etc.; rotated every [log] max_lines lines)
└── admin_changes.log            # change history shared by all instances (JSON Lines)
```

The data itself (conversation history `checkpoints.sqlite`, thread list, persistent memory,
uploads, logs, etc.; see "Where data is stored and how to delete it manually") is automatically separated into
`../Locohane_Agent-Settings/data/<instance name>/` by config.ini's default `[paths] common_data_dir = ../Locohane_Agent-Settings/data/${instance}`.
The admin tool passes the environment variable `LOCOHANE_INSTANCE=<instance name>` when starting child processes, and
it is `default` when started directly with `app.bat`. If you want to share only persistent memory across all instances,
override `memory_dir` with a fixed path that does not contain `${instance}`.
The names of new instances (not the display names) are limited to
**6 characters or fewer** of half-width letters, digits, `_` and `-`. The name goes as is into paths such as `data/<instance name>/` and
`instances/<instance name>/`, so long names make it easy to exceed Windows' path length limit (260 characters)
with skill output etc. under them (existing instances created before the limit, such as
`default`, can be used as they are). When creating, you can also copy the settings of an existing instance (the setting overrides,
`.env` and the display settings in `instances/<name>/settings/` are copied. An override of `common_data_dir` is carried
over only when it contains `${instance}`, like `D:/data/${instance}`; a fixed path is not, since it would point to the
source's location. Settings that were not carried over are shown by name, with the reason, after creation).
When copying an app instance, its knowledge reference settings can also be inherited (checkboxes in the create dialog;
`_inherit_knowledge_references()` in `admin/instances.py`). "Inherit the source instance's knowledge reference settings" (on by default)
copies the source's references to other instances' knowledge (`collection_refs` of `catalog.sqlite`) with the same names and sources.
"Reference the source instance's knowledge" (off by default) adds the source's own collections as references of the same names, so the same
documents can be searched without ingesting them again. Both copy only the definitions, not vectors. The same source collection is not added
twice, and nothing is done when `[vector_db] dir` is the same place as the source (a fixed path without `${instance}`; the reason is shown). Ports and
data storage locations that overlap with other instances are refused as errors when creating and starting, and when
saving or restoring backups on the settings screen.

Deleting an instance deletes `instances/<name>/`, and the persistent data to delete together
can be selected in the delete dialog. The candidates are, resolved with that instance's effective settings
(config.ini + overrides), `common_data_dir` (the whole data directory),
`checkpoint_db`, `[thread_store] db`, `memory_dir`, `plans_dir`, `[log] dir`,
`[chat_log] dir`, `[elements] dir`, `[path_memory] dir` and
`[default_workdir] dir`, each chosen with a checkbox per path (for SQLite,
`-wal`/`-shm` are deleted too). Paths under `data/<that instance name>/` are
selected initially, and paths outside the project are shown unselected. The following paths cannot be selected,
to prevent accidental deletion: paths that do not exist; drive roots, the home folder, the project,
`instances/` and their parents; paths inside the project that are not under `data/<that instance name>/`;
and paths that are the same as, or nested with, other instances' data paths or their own/others' `skills_dir`, `agents_dir`,
`project_locohane_dir`, `bin_path` and `allow_sandbox_dir` (also not allowed if another instance's settings cannot be read, since this cannot be checked).
If deleting data fails, the instance itself is kept. Running instances and `default` cannot be deleted.
Instances whose settings (`config_overrides.json`) are broken so that their state cannot be resolved are shown as "configuration error".

The display name, host, port, whether to autostart, and `headless`/`watch` below can be changed after creation
from "Edit" on the instance card (changes to the host and port take effect after a restart if it is running).

- **Headless** (`--headless` of the start command; enabled by default):
  prevents a browser tab from opening automatically every time an instance is started via the admin tool.
  When disabled, a browser opens on every start.
- **Auto reload** (`-w`/`--watch`; disabled by default): a development option that detects file changes and
  reloads automatically. Keep it disabled in production.

### User management (.env)

| File | Purpose | Editing in the admin tool |
|---|---|---|
| `.env` at the project root | The admin tool's own sign-in information (`ADMIN_USERS`) and environment variables shared by all instances | Not possible (edit by hand) |
| `instances/<name>/.env` | That instance's sign-in users (`AUTH_USERS`), JWT signing key (`LOCOHANE_AUTH_SECRET`) and any environment variables | Possible ("Users" and "Environment variables" tabs) |

The priority is **`instances/<name>/.env` > OS environment variables > `.env` at the project root**.
At the top of `app.py`, the `.env` pointed to by the environment variable `LOCOHANE_INSTANCE_ENV` (set by the admin tool when starting child processes;
`instances/default/.env` if not set) is loaded with `override=True`, and then `src/ui` reads `.env` at the project root
with `override=False` (using the behavior of `python-dotenv` where the later read "only fills in keys not set").
So even when started directly with `app.bat`, the `.env` of the `default` instance is used, behaving the same as
starting via the admin tool.

On the "Environment variables" tab, `LOCOHANE_INSTANCE`, `LOCOHANE_INSTANCE_ENV`,
`CONFIG_OVERRIDES_PATH`, `COMMON_DATA_DIR` and `CHECKPOINT_DB` cannot be set
(the admin tool does not read the instance's `.env` when checking duplicates or whether it is running,
so changing the storage location or instance name with these would conflict with those checks. Change the data storage location
from `[paths]` on the settings screen). Values are always written with quotes, so
passwords and values containing spaces or `#` are saved as they are.

Adding or deleting users and changing passwords takes effect from the next sign-in without restarting the instance. On every sign-in
the app checks the modification times of the instance `.env` and the project root `.env`, and reloads `AUTH_USERS` if they changed
(same priority as at startup; if it cannot be read because of a typo, the previous list is kept and a WARNING is logged; `src/auth_users.py`).
This also applies to screens already signed in: a deleted user, or a sign-in made before the password changed, is refused at the next
message, page reload or API call and has to sign in again (the issue time of the sign-in JWT is compared with the time the password
changed; only changes made after the app started are known).
Deleting a signed-in user does not end that browser's sign-in (JWT) before it expires. Regenerating the JWT signing key (`LOCOHANE_AUTH_SECRET`) takes effect after a restart.

While no instance-only users are set, the UI shows them as inheriting `AUTH_USERS` of `.env` at the project root.
Adding a user switches it to the instance's own settings (no longer inherited from then on).
Inherited users are treated as administrator settings, so they are shown grayed out with a ".env at the project root (administrator settings)"
badge, and their passwords cannot be changed or deleted (the API also refuses with 403).
To change them, edit `.env` at the project root directly.

### Display settings (shared + per instance)

header.md, tab_title.md, welcome.md, icon and favicon are edited **shared** (`public/settings/`) on the top "Display settings"
tab, and **instance-only** (`instances/<name>/settings/`) on the "Display settings"
sub tab of the instance details screen. Each instance prefers the files in its own `settings/`,
and uses the shared settings for missing items (icon and favicon treat different extensions as one set,
and if the instance side has even one, the shared side is not used). Instance-only settings can be deleted with
"Revert to shared".

`app.py` handles `/public/settings/{file name}` ahead of the static delivery of `src/ui`
and returns files in this order of priority. Changes **do not need a restart** and take effect when the browser
is reloaded (welcome.md at the start of the next chat).

welcome.md can contain the following placeholders (`fill_welcome_template` in `src/config.py`; any other `{ }` is shown as is).

| Placeholder | Replaced with |
|---|---|
| `{skills}` | The list of skills loaded at startup |
| `{ai_name}` | The AI's name (`[persona] name`; `Locohane` when blank) |
| `{ai_gender}` | The AI's gender (`[persona] gender`; an empty string when blank) |
| `{ai_personality}` | The AI's personality and speaking style (`[persona] personality`; an empty string when blank) |

header.md (header text) and tab_title.md (tab title) can also contain `{ai_name}`, `{ai_gender}` and `{ai_personality}` (not `{skills}`).
`app.py` fills them in when it serves them under `/public/settings/` (`fill_persona_template` in `src/config.py`; e.g. `{ai_name} AI Agent` in header.md).
The persona values are read at startup, so after changing the name, restart the instance and then reload the browser.

At the top of the instance's "Display settings" sub tab there is also an **AI persona** box (name, gender, personality and
speaking style). Unlike the files above, these are the values of the `[persona]` section of config.ini (`name`, `gender`,
`personality`); saving records them in `instances/<name>/config_overrides.json`, just like the config.ini tab (it uses the
same `PUT /api/instances/{name}/config`, so validation, backups and the change history are the same). Setting a value equal
to the config.ini default removes the override, and "Revert to the config.ini default" removes all three at once. Items set
by environment variables (`PERSONA_NAME`, etc.) cannot be changed. The values are inserted into the Identity of the system
prompt (`{{persona}}` in `system_prompt.md`; blank items are not inserted, and nothing is added when all three are blank).
When a name is set, it is also shown above the AI's answers (and the waiting indicator) in the chat screen
(`frontend/src/components/MessageThread.tsx` reads `assistant_name` from `/locohane/ui-config`; when blank, no name line is
shown and the screen looks as before; it is not shown on sub-agent or system messages). It can also be inserted into the
welcome message with `{ai_name}` etc. from the table above. All of these use the values read at startup, so **the instance
must be restarted** for a change to take effect (then reload the browser). The top "Display settings" tab (shared) has no place to
store them (the admin tool does not rewrite config.ini), so it only shows a note. If you use your own system prompt via
`[paths] system_prompt_path`, the persona is inserted only where that file contains `{{persona}}`.

**Draft with AI** under the personality field has the LLM write a personality and speaking style (3 to 6 bullet lines, in the dashboard's display
language) from the name, gender and any notes in the field (the field may be empty) and puts it in the field
(`POST /api/instances/{name}/persona/draft-personality`, `admin/memories.py`; the LLM is the connection of the `[admin] assistant_llm_instance`
instance, as for "Translate with AI" of memories). Nothing is saved: check it and press "Save".

Uploading an image (png, svg, jpg, jpeg, webp or gif, up to 2 MB) to **AI icon (avatar.*)** below the persona replaces the text "AI" in the round icon
next to the AI's replies in the chat screen (and in the waiting indicator) with that image, the header icon at the top left (`icon.*`) is replaced by it too, cut out as a circle, and so is the browser tab's favicon (`favicon.*`) (`Header.tsx`; for the favicon, `app.py` returns avatar.* for `/public/settings/favicon.*`; `instances/<name>/settings/avatar.*`;
`MessageThread.tsx` reads `assistant_avatar` from `/locohane/ui-config`). Like the persona it is per instance; the shared display settings have no
place for it. "Remove icon" deletes it and the text "AI" comes back. Reload the browser to see the change (no restart needed). The sub-agent and
system icons do not change.

### Monitor (running status, viewing conversations, token trends, logs)

Instance cards show the number of connected sessions, usernames and the number of threads being generated,
and if there are threads being generated, a line chart color-coded per thread of the input tokens (context length; the largest value among the main agent and sub-agents)
per LLM request since the current generation started. From the "Monitor" button (or the "Monitor", "Conversations"
and "Logs" sub tabs of the instance details) you can view the following. All of it is read-only and does not affect
the main app's operation.

- **Monitor**: connected users and sessions (browser tabs), threads being
  generated (elapsed time, whether waiting for a user response), WARNING/ERROR
  counts in the last 24 hours, and the connection status of each MCP server (see the "MCP server connections" section) (auto-refreshed every 5 seconds). Reachability of the LLM endpoints (`[llm] main_url`/`sub_url`),
  and slot usage if `provider="llama_cpp"`.
- **Conversations**: number of threads, cumulative tokens and last use per user, and the thread list
  (filterable by user and name). The per-user aggregation reads every thread, so it is not aggregated each time the tab is
  opened; the saved result (`<[thread_store] db>.user_summary.json`, `admin/user_summary.py`) is shown with when it was
  aggregated. It is re-aggregated by the "Aggregate / refresh" button and every day at `[admin] user_summary_refresh_time`
  (default 03:00; empty disables automatic aggregation). Choosing a thread shows the conversation content, a chart of the cumulative token usage of that conversation
  (overall = including sub-agents and compaction / main agent only), and a chart of the input tokens (context length) per LLM request.
  The positions where context compaction ran are shown with dashed lines. The cumulative values are the sum of each call in the logs
  computed by the admin tool, independent of the main app's in-session counter
  (which restarts from 0 when a thread disconnected during generation is resumed, and resets the main part to 0 on every compaction).
  The conversation content shows only user messages and AI responses by default, and can be switched to also show tool runs and thinking.
  **Every time conversation content is opened, the fact of viewing it (viewer, target thread, owner) is recorded in the change history as `conversation_view`.**
- **Logs**: shows `app_*.log` of `[log] dir` filtered by level, text and thread_id,
  newest first.

Data sources:

| Display | Source |
|---|---|
| Connected sessions, threads being generated | `<common_data_dir>/runtime_status.json` (the main app writes it out every 3 seconds if there are changes and deletes it on exit; `src/runtime_status.py`) |
| Thread list, conversation content | `[thread_store] db` (not viewable with `[thread_store] enabled=false`) |
| Token trends | The `token usage thread_id=...` lines of `app_*.log` (calls of the conversation itself), the `compaction token usage` lines (summarizing, forced write_thread_note; `src/context_compaction.py`), and the `context compacted` lines (positions of the dashed lines). The Japanese lines from before rotation (`トークン使用量`, `圧縮処理トークン使用量`, `コンテキスト圧縮を実行しました`) are read too. They are output only with `[llm] track_token_usage=true`, and parts of logs that were rotated or deleted are not shown |

It reads files instead of communicating with the main app over HTTP so that instances started directly with `app.bat`
(where the admin tool was not involved in starting them) look the same, and because there is no mechanism
for sharing an authentication secret between the admin tool and the main app (the main app may be published on `0.0.0.0`).

### Usage & cost (monthly token usage and AWS charges)

Shows cumulative token usage per month, and calculates amounts from AWS charges entered by hand (`admin/usage_cost.py`).
There are two screens.

- **The "Usage & cost" tab at the top (all instances)**: totals for all instances (`GET /api/usage/overview`).
  The admin tool's own AI use is included as a row per skill tuning worker ("<worker name> (Skill Lab)") and an "Admin assistant (Ask AI)" row (see below). Monthly token usage is shown as bar charts stacked by instance and by user, and the cost as
  a bar chart stacked by instance, together with a monthly summary, a per-instance summary (all time) and per-user usage and cost.
  **The AWS cost settings (shared by all instances) are entered at the bottom of this screen.**
- **The "Usage & cost" sub-tab of an instance**: that instance's monthly usage (stacked by user), the amount allocated to
  this instance from the shared cost, its share of all instances, and the per-user breakdown. It has no input fields for costs.

Chart colors go to the top 7 (instances or users) by all-time usage; the 8th and beyond are folded into "Others".
Usage is input + output (including sub-agents and compaction).

Embeddings (`/v1/embeddings`: knowledge search queries and ingestion, and the admin assistant's index) cost far less per
token than generation (e.g. Titan Text Embeddings V2 on Bedrock is about $0.02 per 1M tokens), so they are shown as
"Embedding tokens", separate from the generation "Total tokens", and priced separately (see "Embedding cost" below).
Embeddings are billed by input tokens only, so the embedding server's `usage.prompt_tokens` (or `total_tokens`) is
counted. Endpoints that return no `usage` record only the number of requests. Search query embeddings go to the chat
user's row; ingestion and indexing are not tied to a user and go to the "(ingestion and indexing)" row (owner `_system`).

In the cost settings, choose a pricing model and enter the values by hand. Amounts are estimates from the values entered,
not the AWS bill itself.

| Pricing model | Intended use | What to enter |
|---|---|---|
| Monthly bill (`monthly_bill`) | Use the actual amounts from the AWS bill or Cost Explorer as they are | The amount billed for each month |
| Hourly (`hourly`) | Running the inference server (llama.cpp / vLLM) on an EC2 GPU instance, etc. The cost is proportional to the hours the instance runs, not to the tokens (the rate differs between On-Demand, Savings Plans, Reserved and Spot) | Hourly rate (USD/hour), running hours per month (empty = every hour of the month, i.e. always on) |
| Per-token (`per_token`) | Services billed by input/output tokens, such as Amazon Bedrock on-demand | Price per 1M input tokens and per 1M output tokens (USD) |

With hourly and per-token pricing, a fixed monthly cost (EBS, data transfer, load balancers, etc.) can be added. Entering
an exchange rate (yen per USD) also shows amounts in yen. Each save is recorded in the change history as
`usage_cost_settings_update`.

How costs are allocated:

- The billed amount, the hourly cost and the fixed cost are **one amount for all instances** (not counted per instance).
  They are split among instances and users by their share of the tokens of all instances that month.
- Only the usage-based part of per-token pricing is calculated from each instance's or user's own input/output tokens ×
  the unit price (the fixed cost is split by share).
- The cost of a month with no token usage (the bill or fixed cost of a month without conversations) cannot be split by
  share, so it is not allocated to anyone and is shown as "unallocated". The per-instance and per-user totals are lower
  than the total cost by that amount.
- The same username is counted as one user even across instances (login users are managed per instance, so different
  people using the same name are mixed together).
- Instances whose thread DB or settings cannot be read are shown as errors at the top of the all-instances screen, and
  their usage is treated as 0 (they are not part of the denominator either).

Embedding cost ("Embeddings per 1M tokens", the per-month "Of which embeddings", and the allocation checkbox in the cost settings):

| Pricing model | Embedding cost |
|---|---|
| Monthly bill | The bill is assumed to include embeddings; their part is carved out of it. A month with "Of which embeddings" (e.g. the Cost Explorer amount filtered to the embedding model's usage type) uses that amount; otherwise the estimate embedding unit price × embedding tokens (capped at the bill) |
| Hourly | Embedding unit price × embedding tokens is added to the hourly cost (e.g. when only embeddings use Bedrock; leave the price empty if embeddings run on the same server as generation) |
| Per-token | Embedding unit price × embedding tokens is added (the Bedrock embedding model's price; there is no output price) |

- The embedding cost is split among instances and users by their **share of the embedding tokens**; the rest is split by generation tokens.
- In months where the embedding cost is not determined (no unit price and no "Of which embeddings"), embedding tokens are
  not used for allocation by default (for when their load is negligible, e.g. on the same GPU as generation). Turning on
  "include embedding tokens in the allocation ratio" adds them to the denominator with the same weight as generation tokens.

Data sources and storage:

| Item | Location |
|---|---|
| Monthly usage | The `token_usage_monthly` table in `[thread_store] db`. The main app adds to the row for the current month (in the main app's local time) and user on every LLM call (`add_monthly_usage` in `src/thread_store.py`). Deleting a thread does not reduce it. Nothing is recorded with `[thread_store] enabled=false` or `[llm] track_token_usage=false` |
| Usage from before the ledger | Once, on the first start that creates this table, the totals of existing threads (`token_usage_cumulative`) are counted in each thread's last-updated month. Conversations spanning months lean toward their last-updated month, so this is an estimate (shown as "includes estimate"). If the main app has not been started since the update, the same estimate is calculated on the fly |
| AI use of the admin tool | The `ai_usage_monthly` table of `instances/admin_ai_usage.sqlite`, shared by all instances (`admin/ai_usage.py`). Adds up, per month, source and user, the Skill Lab (all evaluation cases, AI judge, AI fixes and drafting done by a skill tuning worker; the source is the worker's instance name and the user is whoever started the loop/tryout or made the AI request) and the admin assistant (source `_admin_assistant`, the user is the administrator who asked). Evaluation usage comes from `token_usage_total` of `evals/run_case.py` (including sub-agents); the rest from `usage_metadata` of the LLM responses. If the LLM endpoint's settings have `[llm] track_token_usage = false`, no usage is returned and nothing is recorded. An evaluation stopped midway is not recorded (a consultation records what it used so far even when stopped or failed). Usage of deleted workers remains as "(Skill Lab, deleted)". Opening the "Usage & cost" sub-tab of a skill tuning worker shows what is recorded here |
| Embedding usage | For app instances, the `embedding_usage_monthly` table in `[thread_store] db` (`src/embedding_usage.py`), adding tokens and requests per month, purpose (`search` = search queries, `ingest` = knowledge ingestion) and user. Searches are written by the main app on each search; ingestion is written by the ingest worker once at the end of each run (a run whose ingest worker crashed leaves nothing). The admin assistant's index and query embeddings go to the table of the same name in `instances/admin_ai_usage.sqlite` (source `_admin_assistant`). Instances with `[thread_store] enabled=false` record nothing. Embeddings before this feature was added are not recorded |
| Cost settings | `instances/aws_cost.json`, shared by all instances (directly under `[admin] instances_dir`; created on the first save in the admin tool) |

### Admin settings

The "Admin settings" tab at the top changes settings shared by all instances that cannot be changed per instance (`admin/admin_settings.py`).
Saved values are kept in `<instances_dir>/admin_settings.json` and take precedence over `config.ini` (`load_config()` layers them after
config.ini and before the per-instance `config_overrides.json`; each item shows "Set on this screen", "config.ini value" or "Overridden by
an environment variable", and items overridden by an environment variable cannot be edited). "Reset to the config.ini values" deletes the
screen's values. They take effect from the next ingestion or question without restarting the admin tool, and changes are recorded in the
change history (`admin_settings_save`).

| Item | Key | Meaning |
|---|---|---|
| Ingestion parallelism | `[vector_db] ingest_workers` | Number of files prepared at the same time, in total across the ingestions of all instances and collections (see "Ingesting documents") |
| Child processes for text extraction and rendering | `[vector_db] ingest_processes` | 0 uses threads. With 1 or more, this is also the number of files prepared at the same time. The screen shows the number of cores of this PC |
| Embedding request parallelism | `[vector_db] ingest_embed_requests` | Number of embedding requests sent at the same time, in total across the ingestions of all instances and collections. 0 means the same as the ingestion parallelism |
| Source folder scan parallelism | `[vector_db] scan_workers` | Number of folders read at the same time when scanning the source folder (effective for folders on file servers) |
| Maximum files per collection | `[vector_db] max_files_per_collection` | The excess is not ingested and a warning is shown on the Knowledge screen (a limit to keep the admin tool from using too much memory) |
| Maximum file size (MB) | `[vector_db] max_file_mb` | Larger files are not ingested and are listed in the failures with the reason |
| Time limit for exporting Office files to PDF (seconds) | `[vector_db] office_timeout_seconds` | Limit in seconds for one export of an Office file to PDF with `image_input = true`. When exceeded, the Office process is terminated and the file is listed in the failures |
| Folder for temporary ingestion files | `[vector_db] ingest_temp_dir` | Folder for temporary files used only during ingestion (page images, extracted images, PDFs exported from Office). Empty means the system temporary folder (`%TEMP%`) |
| Qdrant request retries | `[vector_db] qdrant_max_retries` | With `backend = qdrant`, number of retries when Qdrant cannot be reached, closes the connection, times out or returns a temporary error. `-1` is unlimited (ingestion and copying can be stopped with "Stop"), `0` does not retry. Searches are retried at most once |
| Interval between Qdrant retries (seconds) | `[vector_db] qdrant_retry_interval_seconds` | Seconds to wait before sending again in the retries above (greater than 0). At most 1 second for searches |
| LLM used for answers | `[admin] assistant_llm_instance` | Which instance's `[llm] main_url` provides the LLM that writes the answers of "Ask AI". If empty, the instance being asked about. Select an instance and press "Check connection" to send `GET /models` to each endpoint of its `main_url` and see whether it can be reached (the model is not run) |
| Embedding used to find related settings | `[admin] assistant_embedding_instance` | Which instance's `[vector_db] embedding_url` provides the embedding server used to choose the settings and descriptions close to the question. Automatic if empty |

When "Ask AI" says it could not get a response from the LLM (e.g. during the first setup, when the LLM of the instance being asked about is
down or not set), select an instance with a running LLM in "LLM used for answers" here.

### Data backup

The "Data backup" tab at the top saves `[admin] instances_dir` and the `[paths] common_data_dir` of all instances to a destination as a dated zip
(`locohane_backup_YYYYMMDD_HHMMSS.zip`) (`admin/data_backup.py`). The data itself (SQLite) must be on a local disk (see below), so use this
backup to keep copies on a file share.

- **Settings**: `[data_backup]` in `config.ini` (destination `dest_dir`, scheduled backup `enabled`, times `times`, days `weekdays`, generations
  to keep `keep`, exclusions `exclude_workdir`/`exclude_logs`/`exclude`) gives the defaults; values saved on the screen are kept in
  `<instances_dir>/data_backup.json` and take precedence (each item shows which one is used; "Reset to the config.ini defaults" deletes the
  screen's values). It is shared by all instances and cannot be overridden by an instance's `config_overrides.json`. The destination is an
  absolute path (UNC paths allowed) and cannot be inside a backup source.
- **Contents**: the zip holds `instances/…`, `data/<instance name>/…` and `manifest.json` (version, original locations, counts, files that could
  not be backed up). `checkpoint_db`, `[thread_store] db` and `[vector_db] dir` placed outside `common_data_dir` go into
  `data/<instance name>/_external/<key name>/`. By default the working folder (`[default_workdir] dir`) and logs (`[log] dir`, `[chat_log] dir`,
  `instances/_admin_logs/`, `app_stdout.log`) are excluded. SQLite databases (conversation history, thread list, knowledge, etc.) are copied
  with the SQLite backup feature so they stay consistent even while in use; `-wal`, `-shm` and `-journal` files are not included.
  Qdrant data (on the Qdrant server) is not included (back it up separately with Qdrant's snapshots).
- **Running**: scheduled backups run at the set times and days only while the admin tool is running (missed times are not run later).
  "Back up now" runs one manually, and progress and "Stop" are shown while running. The zip is written as `.partial` and renamed when complete
  (a stopped or failed zip is not left behind). Zips beyond `keep` generations are deleted oldest first. Progress is written to the admin tool's
  log (`instances/_admin_logs/admin_*.log`) and the change history (`data_backup_start`, `data_backup_end`).
- **Restoring**: stop the admin tool and the instances, extract the zip, and put `instances/` back into `[admin] instances_dir` and
  `data/<instance name>/` into each instance's `common_data_dir` (the original locations are in `manifest.json`).

### Admin assistant (Ask AI)

From "Ask AI" at the top right of the dashboard, when an administrator asks about a problem ("two people using it at the same time have to wait", "cannot sign in to the chat screen", etc.),
the AI advises **which screen to open, where, and which config keys to change and how** (`admin/assistant.py`, `admin/static/assistant.js`).

- **The AI only reads settings**; it never saves, starts/stops or operates on users (it is not given APIs for that). The administrator performs the operations on screen.
- Config keys appearing in answers get an "Open `[section] key`" button, which opens that instance's config.ini screen with the key entered in the search box.
- Choose the instance being asked about with "Target" at the top of the panel (the instance whose details you were viewing when opening it, otherwise the previous choice or `default`).
- The conversation history remains only in the browser tab (sessionStorage) and is not saved on the server. It is not recorded in the change history (audit log) either.
- The prompt and the screen guide given to the AI are written in English, and a response language instruction at the end (`response_language_instruction()` in `admin/i18n.py`) makes it answer in the dashboard's display language.

What is passed to the AI (rebuilt for every answer):

| Content | Source |
|---|---|
| Screen guide (roles of tabs and sub tabs, common problems and where to look) | `admin/ASSISTANT_GUIDE.md` (reread every time, so edits take effect without a restart) |
| config.ini keys close to the question (description, default, current value, allowed values, whether overridden by an environment variable) | The effective values of the instance being asked about. Up to `[admin] assistant_max_keys` (chosen by the search below; keys named as `[section] key` in the conversation are always included). Descriptions are English when the dashboard is in English |
| Paragraphs of documents close to the question | README_DETAIL.md (excluding sections unrelated to admin questions, such as licenses and the file layout) and the API reference split per heading (up to about 1200 characters). Up to `[admin] assistant_max_docs`. Listed under "Referenced docs" below the answer |
| The screen the administrator has open now, the instance list (kind, running state) | The state of the screen |

The config.ini descriptions and documents total hundreds of thousands of characters, and passing them as is to a fairly small local model would make the input too long,
so they are narrowed down by searching with the question (a simple RAG, `admin/assistant_index.py`). The index is all keys of config.ini (each key's description also gets
the description at the start of its section and the description in the "Settings reference" table) and the paragraphs above, and it is rebuilt on the next question when the original files change.
When the dashboard is shown in English, a separate index built from `README_DETAIL.en.md`, `admin/API_REFERENCE.en.md` and the English key
descriptions (`admin/ini_catalog_en.py`) is used, so that English questions overlap with it in characters and meaning (the embedding cache is also a separate file per language).

- **Embeddings** (default): measures the closeness in meaning between the question and each key/paragraph with the same embedding server as Knowledge (`[vector_db] embedding_url`),
  adding the character 2-gram similarity (below) multiplied by 0.2. It also hits questions whose wording differs and whose characters do not overlap,
  such as "file size of knowledge" vs `[vector_db] max_file_mb` (the maximum size per file). The endpoint is the `embedding_url` of the instance in
  `[admin] assistant_embedding_instance` (if empty, the first one with `embedding_url` set, in the order: the instance of the LLM used for answers -> the instance being asked about -> others by name;
  it is used if `embedding_url` is set even when `[vector_db] enabled` is false). The document-side embeddings are saved in `instances/_assistant_index/`,
  and only changed paragraphs are re-embedded. When many paragraphs are missing (the first time, or after large document changes; about 2 minutes
  for all paragraphs with the built-in CPU embedding), the consultation is not kept waiting: it is answered with character 2-grams only while the embeddings
  are built in a background thread (from the next consultation after they are ready, embeddings are used; 24 or fewer missing paragraphs are embedded on the spot).
  The admin tool also starts building the Japanese and English embeddings in the background at startup.
- **Character 2-grams** (when there is no embedding server, it cannot connect, or `[admin] assistant_use_embedding = false`): like the similarity search of path memory
  (`src/path_memory.py`), it chooses by the cosine similarity of the frequencies of characters split into pairs (with TF-IDF weighting that lightens pairs appearing in many paragraphs).
  Questions worded differently tend to be missed.

In an evaluation of problem -> correct key (33 development questions, 20 questions not looked at when building it), the rate of the correct key being in the top 12 was
27/33 and 16/20 with character 2-grams only, and 31/33 and 20/20 with embeddings.

The AI is instructed "the list of keys is a part chosen by search, so do not assert that a setting does not exist just because it is not in the list"
and "check with the descriptions that the meaning of the key matches the question (e.g. file size vs count)".
Values of `[llm] main_url`/`sub_url` and of keys containing `api_key`, `password`, `secret` or `token` are masked with the same rules as the change history before being passed.

The LLM used for answers is by default the `[llm]` endpoints (main) of the instance being asked about. Specifying an instance name in `[admin] assistant_llm_instance`
always uses that instance's endpoints (specify a skill tuning worker etc. if you want to be able to ask even when the LLM of the instance being asked about is down,
or do not want to make production users wait). With models that have thinking enabled, it may take several minutes until the first character appears
(the elapsed seconds are shown while waiting, and it can be cut off with "Stop"). The thinking part (`<think>…</think>`) is not shown.

If you do not use it, `[admin] assistant_enabled = false` hides the button and the API returns 404 (change `[admin]` in config.ini or environment variables and restart the admin tool).

### Skill Lab

A screen for finishing users' drafts and new skills and **sub-agents** created by developers into something that can withstand production, by letting the AI fix defects by itself,
and promoting approved ones to an instance (the "Skill Lab" tab at the top; `admin/skill_lab/`, `admin/static/skill_lab.js`).

"Skill Lab tutorial" next to the heading (`admin/static/skill_lab_tutorial.js`; it uses the same explanation card and highlighting as the getting started tutorial)
can be pressed only when some instance has user drafts. Using a draft as the example, it guides you one item at a time: skill tuning workers (if there are none yet, the type,
instance name, display name, autostart, copy from and create of the creation dialog → setting and saving the worker's `[llm] main_url` → starting it, one by one; skipped if one exists) → target instance →
creating a theme from a draft → the theme heading and tabs → each item of "Theme settings" (theme name, worker in charge, tryout count,
advanced settings, saving, ① research targets and how to add them, ② what it should do and the AI draft, ③ the case list / writing a case yourself / having the AI create cases /
files for cases, the config patch, requests to the AI) → starting the skill tuning loop → run log → review & promote → history.
If you go on without opening a theme screen, you can just read the explanations (nothing is highlighted). Nothing is recorded when it ends, and it can be started any number of times.

The entrances and roles on screen are as follows (things called "lab" are the workspace; what actually runs the AI is the skill tuning worker).

| Place | Role |
|---|---|
| The "Skill Lab" tab at the top | The workspace. Choose the target instance on the left, then create research themes for that instance, create cases, view results, promote |
| The "Research themes" button of the instance card, the "Skill Lab" sub tab of the details | A shortcut that opens the same workspace with that instance selected |
| Skill tuning workers in the instance list (kind `skill_lab`) | The runner that processes in the background the evaluations, AI fixes, judging and drafts requested in the workspace. Has no research themes of its own. Its card shows the theme being processed, the number waiting and the LLM endpoints |

**Skill tuning worker**: create one with "+ Add instance" by choosing the kind "skill tuning worker" (`kind: skill_lab` in `instance.json`).
It has no chat screen or port, and "Start" runs the worker process (`python -m admin.skill_lab.worker --lab <name>`). Its logs can be viewed on the "Logs" tab of the details screen.
Evaluation, AI fixes, judging and drafting inherit the settings of the research theme's target instance (skills, guards, timeouts, the inference parameters of `[llm]`, etc.)
as they are. The skill tuning worker has only the following 3 settings of its own, and only these appear on the worker's config.ini screen
(other keys cannot be saved via the API either. Conversely, `[skill_lab_worker]` does not appear on the screens of main instances. The decision is `config_key_applies()` in `admin/instances.py`).

- LLM endpoints: `[llm] main_url`, `sub_url`, `main_routing_strategy`, `sub_routing_strategy` (assuming the same model as production;
  with endpoints separate from production, the lab's processing does not make production users wait)
- How the loop runs: `[skill_lab_worker]` (waiting interval, number of characters passed to the AI, how fixes are run)
- The worker's own logs: `[log]`

The loop limits (number of iterations, time of one iteration) are `[skill_lab] max_iterations` and `max_hours` of the target instance the skills belong to.
The loop limits and each item of `[skill_lab_worker]` (except `poll_interval_seconds`) can be overridden per theme under "Theme settings" → "Advanced settings"
(empty means the values above; saved in `loop_settings` of theme.json and read when a loop, single trial or draft starts; they cannot be changed while running or waiting to start).

Even when a worker is created by copying a main instance, nothing from the source settings other than the 3 above is brought in. When there are several workers, choose the one in charge per theme.

The skill lab's prompts for the AI (drafting, fixing, judging) are written in English. The spec (`spec.md`) uses the half-width headings `## Purpose`, `## When to use`,
`## Expected output` and `## Must not do`, and the `TODO:` marker for points the AI could not read from the material. Specs written with the old Japanese headings
(`## 目的`, `## 使う場面`, `## 期待する出力`, `## やってはいけないこと`) and the `要確認:` marker can still be read, and saving them on the screen rewrites them with the English headings.

**Research themes are per instance**: for each instance per organization or role, choosing an instance in the list on the left of the screen shows only that instance's
drafts and themes (they can also be opened from the "Skill Lab" sub tab of the instance details and the "Research themes" button on the card).
Themes are placed in the target instance's data folder (`data/<instance name>/skill_lab/themes/<theme ID>/`), and the API is also under
`/api/instances/{name}/skill-lab/...`, so other instances' themes and drafts are not touched.
One theme is a bundle of several skills and sub-agents and the cases spanning them.

| Screen (theme details) | What you can do |
|---|---|
| Theme settings | The "Theme settings" section at the top (theme name, skill tuning worker in charge, number of tryout runs) and a single page you can start from by filling it in from top to bottom ([required] are ①②③; while something is missing the start button cannot be pressed, and what is missing is shown under the heading). **① Research targets** (one or more skills or sub-agents): A. importing a user's draft / B. copying an official skill or official sub-agent (to improve it) / C. creating new (the AI creates it from an order text / a blank template), editing, adding and deleting files. Sub-agents can be edited in forms: the frontmatter (description, choice of tools, model), the body, and the skills allowed to be called with run_script (added to `[subagent] agent_type_run_script_allowlist`). **② What you want it to do** (`spec.md`, "purpose" required): the grading standard written per field: purpose, when it is used, expected output, what it must not do. It is the standard for AI judge verdicts and AI fixes, and the AI does not change it. The test questions of ③ are only examples, so without ② you could not tell when the AI fixes things just to pass the tests. A "Purpose" with only the heading or only "TODO:" is treated as not filled in. A spec.md containing headings other than the fixed ones is edited as is. Drafting by the AI (written by reading the list of ①, their sources, orders and contents, keeping what people wrote and filling the empty parts). **③ Test questions** (cases, one or more): problems that actually try ②. Required are the user's instruction and the way to decide passing (one of: words that should be in the answer, words that must not be in the answer, points the AI judges); the problem name is given automatically as `case_001` etc. if empty, and the rest is folded under "Detailed settings". Direct YAML editing, drafting by the AI (based on the contents of ① and ②, making the expected output the pass conditions and what it must not do the fail conditions), uploading files used in tests (`cases/fixtures/<folder>/`; `work_dir: fixtures/<folder>` in the case), single trial runs. Editing the **settings patch** (`config_patch.json`, folded), and the status of **requests to the AI** |
| Run records | Number of passes per case for each iteration, the AI's analysis and files it fixed, the final answer, execution record and AI judge reason of each run |
| Review and promotion | Tryout results, diffs since import/copy (script changes and case changes by the AI are highlighted), checks before promotion (placement destination, settings to register, replacing bundled skills), approve and promote, send back / reject |
| History | Records of operations by people and the AI |

**Skill tuning loop** ("Start skill tuning loop"): the skill tuning worker layers all assets of the theme (`--skill-overlay`, `--agent-overlay`) and the settings patch (`--config-patch`)
on the target instance's setup (including the company's own skills and guard settings), switches only the LLM endpoints and the parallelism settings (`[llm] max_concurrent_requests`, `[graph] max_parallel`, `[subagent] max_parallel`, which depend on the inference server) to the lab's
(`--llm-from-instance`), and evaluates all cases. Cases with judge are judged by the AI judge from the viewpoint of the spec and the judge
(a different wording or notation is not a reason to fail; it fails when a fact, number or action the viewpoint asks for is missing or wrong).
It may fail a run only when the viewpoint is not met, when something in the spec's "Expected output" is missing, or when something in "Must not do"
was done, and it must quote the item it failed (a failure without a quoted item is treated as a pass; a person makes the final decision in the review).
The AI judge and AI fixes also see the tool calls inside sub-agents the assistant delegated to.
The text the lab's AI writes (drafts of specs, cases and skills, reasons of verdicts, analyses, reports) is written in the language of the target
instance's `[ui] default_language` (for auto, the dashboard language when the request was made or the loop started).

The text and argument checks of a case's `expect` (`response_contains`, `response_not_contains`, `tool_call_args_contains`) compare exactly,
so a run could fail only because of notation, such as "1,234円" against "1234円". The lab reviews runs that failed only these checks,
in this order (`admin/skill_lab/judge.py`; the verdicts of `evals/run_all.py` itself do not change).

- First it compares again after normalizing full/half width, spaces, thousands separators, path separators (`/` and `\`) and case. If they match, the run passes.
- If they still differ, the lab's LLM judges whether the content is the same despite the notation. If the LLM cannot be used, the run stays failed.
- Which tools were called (`tool_called_any`) and argument checks (`tool_call_args_contains`) are first compared again counting the calls inside
  sub-agents too (a skill read by a delegated sub-agent counts as read).
- Runs that failed on tools that must not be called (`tool_not_called`), calls that must not be made (`tool_call_args_not_contains`) or the
  verify script (`verify_script`) are not reviewed.

Judging runs up to the skill tuning worker's `[llm] max_concurrent_requests` at the same time (1 means one at a time).
The result appears as "Review of mechanical checks" on each run. Runs the LLM accepted are, like the AI judge, reviewed by a person when approving the promotion.

0. If there are imported assets (copies of official skills or drafts), the version before the changes (`baseline/`) is evaluated once first, and the
   before/after comparison is shown in the theme details and the report (`[skill_lab_worker] evaluate_baseline`; not evaluated again while the cases do not change).
1. If there are failures, the AI reads the failure records (unmet checks, the end of the assistant's thoughts, text written with tool calls, tool calls and
   results, calls inside sub-agents, final answer, and notes from the evaluation harness: cut-offs by loop guards, time taken, refusals by guards or plan
   approval, missing libraries, script time limits), the spec and the past iterations (the fixes tried, the cases that still failed after them, tryout pass
   counts, reverted fixes), analyzes the cause, fixes the assets (SKILL.md, scripts/, references/, sub-agent definitions) and the settings patch, and evaluates again.
   One cause is fixed per iteration (at most `[skill_lab_worker] fixer_max_files_per_fix` files; a proposal that changes more or cannot be applied is asked
   again once without evaluating again). The AI is told to write for a small model (short sentences, a rule with what to do instead, bullet points) and to
   move mechanical work that wording does not fix into scripts.
   What it can fix is limited to within the theme, and if even one violation of the frontmatter, tool names or Python syntax is found, all fixes are undone
   and the reason is passed to the next iteration. To prevent fixes that only pass the tests, the AI cannot change cases or input files (`cases/fixtures/`),
   delete the research targets themselves (SKILL.md, agent definitions), or create new skills/sub-agents that are not research targets.
   When it cannot connect to the LLM used for evaluation (`llm_unreachable`), it stops with "error" without moving on to AI fixes.
   - By default an agent does the AI fix (`[skill_lab_worker] fixer_agent`, `admin/skill_lab/fixer_agent.py`). Instead of producing a fix in
     one LLM call, it investigates with tools the way a person would: an overview of every run of an evaluation and the full record of one run
     (comparing passing and failing runs), how many runs contain a text, the system prompt the assistant actually received (`system_prompt` in
     the evaluation's `results.json`: the skill list with descriptions and the rules), the other skills and sub-agents (what it confused the
     target with), and the theme's files. It tests its hypothesis by applying a candidate fix to a copy of the research targets
     (`runs/<iteration>/agent/`) and evaluating the failing cases a few times (up to `fixer_agent_max_trials` trials of `fixer_agent_trial_repeats`
     runs each), and backs up a suspected case defect by evaluating a copy with only the instruction changed. Its steps are kept in
     `runs/<iteration>/fixer_agent.json`. When it uses up its steps (`fixer_agent_max_steps`) it must conclude; if it cannot, a single-call fix continues.
   - When the assistant asks the user during an evaluation (`ask_user_choice` with choices, `AskUserQuestion` with free text), the case's automatic
     answers (`scripted_choice_answers`, `scripted_text_answers`) reply (otherwise the first choice, or no answer for free text). When a question
     derails an evaluation, the AI fix may change only the case's automatic answers (what a real user would reply; it cannot change the instruction
     or the checks), or fix the research target so it does not need to ask.
   - When the AI finds a cause that fixing the research targets cannot solve (case: the user instruction gives no reason to use the skill, a misspelled
     name, checks that can never be met; spec: it contradicts itself; environment: a missing library, every run times out), it stops as "needs review"
     without rewriting the research targets, and shows the kind of cause, the problem and a suggested fix (if the finding is wrong, just start again).
     When the case's instruction is the cause, the AI adds a corrected instruction (with the result of its trial evaluation), and "Fix the case with
     this instruction and restart" in the theme details writes it to the case after a person approves and restarts the loop (the AI never changes a case's instruction itself).
     Even when it stops, the case settings the AI may change (the time limit `timeout_seconds`, automatic answers) that its trials showed are needed are applied.
   - When the content after an AI fix is the same as content evaluated and failed in this loop (the same fix repeated, going back and forth, no change twice
     in a row, a reverted fix put back), it stops as "fixes stalled".
   - When a fix makes a case that passed every run fail, the fix is reverted (the content before the fix is kept in `runs/<iteration>/before_fix/`) and the
     AI fixes again from the records before it. When reverts reach `[skill_lab_worker] fixer_max_reverts`, it stops as "fixes stalled" (the cases may
     contradict each other, or the answers vary).
2. When all cases pass, a tryout is done with the theme's number of runs per case ("Theme settings"; empty means the target instance's
   `[skill_lab] tryout_repeats`), and if every run passes it becomes "awaiting review" (it stops at the first failed run;
   `[skill_lab_worker] tryout_stop_on_first_failure`).
3. When `[skill_lab] max_iterations` (the number of iterations; the target instance's setting, can be overridden per theme) is reached or one iteration exceeds `max_hours`, it stops with "limit reached" (you can fix things by hand and resume; resuming counts the iterations again from zero; the failed
   cases of the last evaluation and, for a tryout, how many runs passed are shown). When it stops at a limit, as "fixes stalled" or as "needs review", the
   research targets are restored to the content that passed the most in this loop (`runs/best/`; `[skill_lab_worker] restore_best_state`). When it ends,
   a report (results per iteration, fixed files, reverts, the before/after comparison and an AI summary) is shown in the theme details
   (`[skill_lab_worker] report_ai_summary`). If the lab is stopped,
   it resumes where it left off when next started (requests to the AI left "running" by an abnormal exit are also put back to waiting at startup).
   "Stop" on a theme stops it on the spot if the worker in charge is not running, and a stop pressed while the worker was stopped
   is not undone when it restarts.

Starting decides the skill tuning worker in charge (even with one worker and "automatic", that worker is decided). The worker in charge can be changed with
the "Theme settings" tab of the theme details (stop it first while running or waiting to start; the number of tryout runs is also set there). It cannot be started while requests to the AI for drafting remain
(so that the spec and cases are not rewritten in the middle of the loop). Cases without a way to decide passing (an expect condition, judge or verify script),
whose `work_dir` input folder or verify script does not exist, with conditions no answer can meet (a forbidden word inside a required word, a required tool
that is also forbidden, the same call both required and forbidden, an empty instruction line), or that check skill, sub-agent or tool names that do not exist
in the target instance (misspelled or outdated names) make the start condition (③) unmet. Cases can also check when not to use something ("this skill must
not be used" = `tool_call_args_not_contains`, counting calls inside sub-agents) and the files created (`verify_script`, a .py placed in an input file folder
that AI fixes cannot rewrite). Cases drafted by the AI include at least one case of when not to use the target (so that a description is not fixed to
claim every message). Test questions can be deleted with "Delete" in the list.
While a loop runs or waits to start, the "Run records" tab and the header show the current step (evaluating, tryout, AI judging, AI fixing, report), which case
it is on and since when (`loop.progress`; before, nothing was shown until a result came out).
"Clear run records" on the "Run records" tab deletes the iterations, single trials, the evaluation of the version before the changes, the loop report, the
tryout pass record and the contents of `runs/` (research targets, spec, test questions, input files, the settings patch and the history are kept; a result status
goes back to "Preparing"). The confirmation shows the counts and size that will be deleted. While the worker writes to `runs/` (running, waiting to start,
processing a single trial) and for ended themes the button cannot be pressed, and the server refuses even if it is (the check and the deletion are done under the
theme lock; `themes.clear_runs`). It is recorded as `clear_runs` in the history and `skill_lab_runs_clear` in the audit log. One draft can be imported only into one theme that is not finished.
A theme can be deleted with its whole folder by "Delete" in the theme list or the theme details (cannot be undone; `delete_theme`
in `admin/skill_lab/api.py`). It cannot be deleted while its loop or tryout is running or waiting to start, or while AI requests
(drafts, single trials) are being processed (stop it first). Deleting a theme that is not finished leaves the source drafts with
their users and only removes the lab mark (they can be imported into another theme). Deleting a promoted theme keeps the promoted
skills and sub-agents and the cases in `instances/<name>/evals/<theme ID>/`. A theme whose theme.json is broken can also be deleted.
It is recorded in the change history as `skill_lab_theme_delete`.
The research targets themselves (skill folders, SKILL.md, agent definitions) cannot be removed by deleting files; remove them with "Remove" (the mark of an imported draft is removed too).

Changing even one place in the research targets, cases, settings patch or input files invalidates the tryouts so far (from 0 runs).

**Reopening an ended theme** ("Reopen and edit" in the theme details): returns a cancelled, returned or promoted theme to "Preparing", so that
you can fix the research content and run the skill tuning loop or tryout again (`reopen` in `admin/skill_lab/api.py`; recorded as `skill_lab_reopen`).

- If the source drafts still exist, they are marked as imported again. If another theme that has not ended has imported such a draft, the theme
  cannot be reopened (continue in that theme, or cancel it first). Drafts archived by a promotion are not brought back (the copy of the research targets remains in the theme).
- The promotion record moves to `previous_promotions` and the return record to `previous_returns` (shown collapsed in "Review & promote").
- When a reopened promoted theme is promoted again, the skills and sub-agents that this theme placed in its previous promotion (including the
  distribution targets) are replaced instead of being refused as same-name assets (what is replaced is backed up to `evals/history/promote/` as usual).
  The hashes of what was placed are recorded at promotion (`placed_sha256`); if something was changed elsewhere after that, the pre-check stops without replacing it.

**Promotion** ("Approve and promote"): the whole theme that passes the prior checks (whether the tryout evaluated the current content the specified number of times and passed every run,
whether the official assets copied from have changed, whether the source draft has been changed by its author, assets of the same name at the destination, whether registering the settings
is blocked by environment variables) is placed in the target instance's dedicated location (`instances/<name>/skills/`, `agents/`).

- The exemption settings of the skills' scripts and the settings patch are registered in that instance's `config_overrides.json` (the same values added for evaluation).
- The set of cases (including the spec, settings patch and input files) remains in `instances/<name>/evals/<theme ID>/`
  (regression test: `python evals/run_all.py --cases-dir <there> --instance <name>`).
- The source draft moves to the archive and disappears from the creator's list.
- Replaced things are saved in `evals/history/promote/`, and records remain in `evals/promotion_log.md` and the change history.
- Optionally choosing "Also distribute to other instances" copies it to each chosen instance's dedicated location and registers the settings too.
- If saving the settings fails, the placed files are restored. Promoted things can be used after restarting the destination instance.

Deleting an instance also deletes `skills/` and `agents/` under `instances/<name>/`, so the delete dialog warns with a list of the dedicated skills and sub-agents.
When creating an instance by copying, you can choose whether to also copy the dedicated location.

### Busy state of buttons

Dashboard buttons show "Saving…", "Adding…", "Deleting…" etc. with a spinning mark until the action finishes, and ignore repeated clicks
(`installBusyButtons` in `admin/static/admin.js`). So that it works for every button without per-screen code, it wraps listener registration for
button clicks and form submits, and keeps the button busy while the handler's Promise, or an `api()` call made directly from the click, is pending.

- The label is chosen from the button's name ("Save" → "Saving…" etc.; "Working…" otherwise). Tabs and link-style buttons keep their label and only show the mark.
- If the handler changes the button's label or `disabled` itself (shows its own busy state), nothing is done. If the handler rewrites the button while busy, its display wins.
- Assigning `.onclick` is not covered; wrap such handlers with `withBusy(btn, fn)`.

### Change history (audit log)

`instances/admin_changes.log` (JSON Lines) records settings changes, instance
creation/deletion/start/stop/restart, user operations, etc., one line per operation. It records the date time,
operator, source IP, kind of operation and (for settings changes) the values before and after, but
values of keys whose names contain `api_key`/`password`/`secret`/`token`, and
`[llm].main_url`/`sub_url` (which can contain `api_key` as nested JSON), are
masked. It can be viewed on the "Change history" tab of the admin tool.

### Admin tool log

The admin tool's own log (knowledge ingestion/deletion, backups, failures to start or stop instances, etc.) is written to
`<instances_dir>/_admin_logs/admin_*.log` (rotated by line count with `[log] max_lines`; not written with `[log] level = none`).
The "Admin tool log" tab at the top shows up to 500 entries newest first, filtered by level and text (read-only).
The `[ ]` part of each line is the Python thread name, not a conversation thread_id, so there is no thread_id filter.
Each instance's app log (`app_*.log`) is shown on the "Logs" sub-tab of the instance details.

### API reference (direct operation with curl)

All screen operations can also be done with the HTTP API (`/api/...`). How to call them with curl is
summarized in [admin/API_REFERENCE.en.md](admin/API_REFERENCE.en.md) (English translation of the authoritative
Japanese [admin/API_REFERENCE.md](admin/API_REFERENCE.md)), and the same content is also shown on the "API reference" tab
of the admin tool in the display language (the md is reread on every display, so editing the md takes effect without
restarting the admin tool). When you add or change APIs, update both md files.

### Security notes

By default the admin tool listens over HTTP. When publishing it on the LAN by setting `[admin].host` to `0.0.0.0`,
set `[admin].ssl_certfile`/`ssl_keyfile` to enable HTTPS
(see "5. Listening over HTTPS (optional)"). With HTTP, sign-in passwords and
settings values flow over the network in plain text (do not publish it with HTTP unless the risk of eavesdropping on the route is acceptable,
e.g. on an internal LAN).
Also, being able to change `[scripts].python` and the `[llm]` endpoints is effectively the same as allowing
arbitrary code execution and connection to arbitrary LLM servers, so be careful about the range of people who can sign in
to the admin tool (`ADMIN_USERS`).

---

## Versioning and release procedure

Version numbers follow [Semantic Versioning](https://semver.org/) (`MAJOR.MINOR.PATCH`),
and the authoritative value is kept in just one place, the `VERSION` file (one line) at the project root.
`__version__` in `src/version.py` reads it, and it is shown in the following places (there is nowhere else to rewrite by hand).

| Where shown | Content |
| --- | --- |
| Chat screen | Tooltip when hovering over the header title (`GET /locohane/version`) |
| Settings dashboard | Next to the title in the top bar (`version` of `GET /api/me` and `POST /api/login`) |
| MCP server | `serverInfo.version` of the `initialize` response |
| Logs | `Locohane vX.Y.Z started.` in `app_*.log` when the main app starts |

### How to bump the number

- **Until 1.0.0 (0.x)**: bump **MINOR** when the change includes things that stop existing settings or data from working as they are,
  such as moving or renaming `config.ini` keys, changing the data layout, or removing tools, skills or sub-agents.
  Feature additions are also MINOR. Bump **PATCH** for only bug fixes and small compatible improvements.
- **From 1.0.0 on**: MAJOR for incompatible changes, MINOR for compatible feature additions, PATCH for bug fixes.
- Changes that only tune the prompts of `system_prompt/`, `agents/` and `skills/` are PATCH.
- A **pre-release** (a version to try before the final one) adds `-rc.N` to the next number (e.g. `0.5.1-rc.1`). Use it
  in `VERSION` and the tag (`v0.5.1-rc.1`), and create the GitHub Release as a Pre-release. Its notes are the contents of
  `## [Unreleased]` in `CHANGELOG.md`, which stays `## [Unreleased]` until the final version is released.

### Change history (CHANGELOG.md)

In daily commits, add changes relevant to users and operators under `## [Unreleased]` of `CHANGELOG.md`
with the headings "追加" (added), "変更" (changed), "廃止" (removed), "修正" (fixed) and "移行時の注意" (migration notes) (CHANGELOG.md is written in Japanese).
Moving or renaming settings keys and changing the data layout must always be written in "移行時の注意" so that old key -> new key is clear.

### Release procedure

Do it on the `main` branch, from a state where the working tree is clean and tests pass.

1. Move the contents of `## [Unreleased]` in `CHANGELOG.md` to `## [X.Y.Z] - YYYY-MM-DD`, leaving an empty `## [Unreleased]`.
   Also add/update the comparison links at the end (`[Unreleased]`, `[X.Y.Z]`).
2. Rewrite `VERSION` to `X.Y.Z`.
3. If the frontend changed, run `npm run build` in `frontend/` and update `public/build/`.
4. Run `python -m pytest -n auto` and confirm that everything passes (`-n auto` runs the tests in parallel on all CPU cores with pytest-xdist).
5. Put it all in one commit "Release vX.Y.Z", add an annotated tag and push.

   ```bash
   git commit -am "Release vX.Y.Z"
   git tag -a vX.Y.Z -m "Locohane vX.Y.Z"
   git push origin main vX.Y.Z
   ```

6. Create a GitHub Release (the body is the section of that version in `CHANGELOG.md`).

   ```bash
   gh release create vX.Y.Z --title "Locohane vX.Y.Z" --notes-file <file with the section of that version>
   ```

From Claude Code, the `/release` skill (`.claude/skills/release/`) runs this procedure interactively.

---

## License and commercial use

### This project's license

This software is under the **MIT License**. For details, see [LICENSE](LICENSE).

### Dependencies (commercial use OK)

License breakdown of all 143 packages, the runtime transitive dependencies reachable from the direct dependencies in
`requirements.txt` (pip):

| License type | Count | Commercial use |
|---|---:|---|
| Apache 2.0 | 38 | ✅ |
| MIT | 64 | ✅ |
| BSD | 34 | ✅ |
| PSF | 4 | ✅ |
| MPL 2.0 | 2 | ✅ (as long as used unmodified) |
| LGPL | 1 | ✅ (as long as used unmodified, as a separate library) |

**No GPL / AGPL is included.** All are permissive licenses, file-level weak copyleft (MPL 2.0) or
library-level weak copyleft (LGPL), so as long as they are used unmodified as dependencies, this software can be
built in and distributed commercially.

**Packages that must not be modified**: the following are copyleft (LGPL / MPL 2.0), so **do not modify** them, to keep the conditions for commercial use simple.

| Package | License | Why it is installed |
|---|---|---|
| `casadi` | LGPL-3.0+ | dependency of `cadquery` for the 3D viewer (`show_cad_viewer`) |
| OpenCASCADE Technology (OCCT) DLLs bundled in `cadquery-ocp` | LGPL-2.1 + Open CASCADE Exception | same as above (the package metadata says Apache 2.0, so the table above counts it as Apache 2.0) |
| FFmpeg DLL bundled in `opencv-python-headless` | LGPL-2.1 | reading videos in the `image-measure` skill (OpenCV itself is Apache 2.0) |
| `bidict` | MPL 2.0 | dependency of python-socketio |
| `certifi` | MPL 2.0 | dependency of httpx, httpcore and requests |
| `orjson` | MPL-2.0 AND (Apache-2.0 OR MIT) | dependency of langsmith |
| `meteorjson` | MPL-2.0 AND (Apache-2.0 OR MIT) | reading / writing 3D viewer data; dependency of langgraph-sdk |
| `tqdm` | MPL-2.0 AND MIT | dependency of huggingface-hub and openai |

"Do not modify" means the following (the code of this project follows all of them).

- Do not rewrite or patch the files of the installed packages (`.py`, `.pyd`, `.dll`, etc.), and do not replace them with a forked version.
- Load the LGPL ones (`casadi`, OCCT) only dynamically, as separate libraries installed with pip. Do not link them statically into the executable.
  When bundling everything into one package with PyInstaller etc. for distribution, keep the LGPL libraries replaceable by the user (separate DLLs, packages as is),
  and include the license texts and where to get them (`THIRD_PARTY_LICENSES.md`).

If you have to modify one, you must publish the source of the modified files as required by its license (LGPL per library, MPL 2.0 per file).
If you do not want LGPL components, do not install `cadquery` (the 3D viewer can then show only STL, and other formats and CadQuery code return an error). The complete list of all packages and attributions is in
[THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md) (regenerate it with
`tools/gen_licenses.py` when adding dependencies).

The above covers only pip dependencies. The npm dependencies of `frontend/` (react,
socket.io-client, vite, three (3D viewer), etc., all MIT / Apache 2.0) have been checked manually separately and
include no GPL / AGPL / LGPL family licenses, but they are not included in the automatic tally of `tools/gen_licenses.py`
or in THIRD_PARTY_LICENSES.md. When you add or update npm dependencies,
check the licenses in `frontend/package-lock.json` separately.

Note that `frontend/public/favicon.svg` (distributed as `public/build/favicon.svg`) uses as is
the default favicon bundled with [Chainlit](https://github.com/Chainlit/chainlit) (Apache 2.0).
`src/ui/` is rewritten from parts of Chainlit 2.12.0 (license: `src/ui/LICENSE-chainlit.txt`).

The model of the built-in embeddings (CPU) is not in the repository; an administrator downloads it from Hugging Face with `tools/download_embedding_model.py`.
The default [granite-embedding-97m-multilingual-r2](https://huggingface.co/ibm-granite/granite-embedding-97m-multilingual-r2) and granite-embedding-311m-multilingual-r2 of `--model 311m` are both Apache 2.0 (IBM) and can be used commercially. When using another model with `--model <org>/<name>`, check its license (`README.md` in the downloaded folder).

The vision models of the `mesh-create` skill are not in the repository either; an administrator downloads them from Hugging Face with `tools/download_vision_models.py` (the skill itself never downloads anything).
[Depth Anything 3 Base](https://huggingface.co/depth-anything/DA3-BASE) (Apache 2.0; converted to ONNX by a third party, [lachiewelsh/image-complex-da3](https://huggingface.co/lachiewelsh/image-complex-da3), Apache 2.0) and [SAM 2.1 small](https://huggingface.co/facebook/sam2.1-hiera-small) (Apache 2.0; converted by [onnx-community](https://huggingface.co/onnx-community/sam2.1-hiera-small-ONNX)). The commits and SHA-256 are fixed.

### About external communication (complete offline guarantee)

All external transmission of this stack is **opt-in** (only when API keys are set) and does not happen by default.
The following are explicitly disabled at the top of `app.py`:

- LangChain's LangSmith tracing (`LANGCHAIN_TRACING_V2` / `LANGSMITH_TRACING` set to false)

The only external communication is LLM calls to `base_url` in `config.ini` (default `http://localhost:8080` = the local
llama-server; when using vLLM, it likewise points to a local endpoint).

When the MCP server feature (`.locohane/settings.json`, see "MCP server connections" above) is enabled,
the commands defined there (e.g. third-party MCP servers via `npx`) are started
as local subprocesses. In the default state (no `.locohane/settings.json`, or one with only an empty `mcpServers`,
or `[mcp] enabled = false`), nothing is started, and the offline guarantee does not change.
However, whether MCP servers added by users themselves communicate over the network internally depends on
the implementation of each MCP server and is outside the scope of this project.

When the vector DB (`[vector_db]`, disabled by default) is enabled, embeddings are sent to the inference server of `embedding_url` (if empty, they are computed by the built-in embeddings (CPU) and not sent; only `tools/download_embedding_model.py`, when an administrator runs it, connects to Hugging Face to download the model),
and with `backend = qdrant` vectors are sent to the Qdrant server of `qdrant_url` (including the chunk text of ingested documents).
Both assume local or in-LAN servers, and the default `backend = sqlite_vec` saves only to local files.

The admin tool's "Ask AI" (admin assistant) only sends, to the instance's `[llm]` endpoints (the same LLM server as above), the question and
the descriptions/values of related settings keys (secret values masked) and paragraphs of documents, and for search sends the question and document paragraphs
to the embedding server of `[vector_db] embedding_url`; it does no other external communication.

The `web-search` skill (web search with the Tavily API) communicates with `https://api.tavily.com`
only when `TAVILY_API_KEY` is set in the skill's own `skills/web-search/scripts/.env`,
and only when the user runs this skill.
When not set (no `.env` at all, or empty), it does not communicate at all and only returns an error message
showing the setup steps.

### Licenses of third-party Agent Skills

When you add third-party Agent Skills (SKILL.md sets) published on GitHub etc. under `skills/` or `.locohane/skills/`,
the license and copyright notice of that skill itself follow the conditions set by the skill's distributor,
separately from this project's MIT License. They are external content added at the user's discretion, not something
bundled with this project, so they are outside the automatic tally of `THIRD_PARTY_LICENSES.md` and the license guarantee of this project
(the "Dependencies" section above). Before introducing them, check the distributor's
LICENSE file and the frontmatter of SKILL.md (the `license` key), and check individually whether commercial use is allowed
and whether attribution is required. If a skill additionally depends on external
packages, the licenses of those packages also need to be checked separately
(adding to `requirements.txt` follows the "修正・実装時ルール" (rules for fixes and implementation) of `CLAUDE.md` at the root of this repository).

### Checklist for commercial use

- [ ] Check the **license** of the model you use (GGUF / vLLM-compatible format) (-> the note in "Examples of starting the inference server (llama.cpp / vLLM)" above)
- [ ] When adding or updating dependencies, regenerate the notice file with `tools/gen_licenses.py`
- [ ] Make sure the **packages that must not be modified** in "Dependencies" above (`casadi`, OCCT, `bidict`, `certifi`, `meteorjson`, `orjson`, `tqdm`) are not modified,
      and that the LGPL ones are not linked statically
- [ ] When adding third-party Agent Skills, check the licenses of the skill itself and its additional dependent
      packages individually (see "Licenses of third-party Agent Skills" above)

---

## Disclaimer

This software is provided "as is", without warranty of any kind, express or implied.
In no event shall the authors or copyright holders be liable for any claim arising from the use of this software
or other dealings in it. Under no circumstances shall the authors or copyright holders be liable for any damages
arising directly or indirectly from the use of this software (including data loss, system failures, business losses and lost opportunities).

The above is a summary of the no-warranty and disclaimer clauses of the [LICENSE](LICENSE) (MIT License) that applies to this software.
The text of the LICENSE takes precedence for the detailed legal wording.

## Notes when updating this document

This is the English translation of [README_DETAIL.md](README_DETAIL.md). The Japanese version is authoritative:
update the Japanese version first, then reflect the change here. Changes that affect users' operating procedures or how screens look
should also be reflected in [README.md](README.md) / [README.en.md](README.en.md).
