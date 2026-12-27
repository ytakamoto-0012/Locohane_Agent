# Locohane-Agent (local AI agent)

[日本語](README.md) | English

![Locohane](public/settings/icon.png)

Locohane Agent is an **AI agent that runs on your own PC or server**.
Just talk to it in the browser chat, and the AI plans and carries out tasks such as reading and creating
Excel, Word, PowerPoint and PDF files, checking images, and processing many files in a folder at once.
Your files and conversations stay in your own environment, so it is handy for personal work as well as for
trying things out together with a small team. It is also a good way to find out for yourself
how far you can hand work over to AI. Its main features are:

- **Skills tailored to your work**: just talk through your usual procedure in the chat, and a draft skill (a written work procedure)
  is created. In the admin tool's "Skill Lab", evaluation cases are used to let the AI fix its own problems, and a skill that passes
  repeated evaluations can be published as an official skill.
  You can find out which tasks the AI can take over by building skills for real work. The skills follow
  the [Agent Skills standard](https://agentskills.io/specification), so you can take them to other compatible tools
  ([Create your own skills](#create-your-own-skills)).
- **Admin dashboard**: change the AI endpoints and settings, start and stop instances for each purpose, and check the running
  status, conversations and logs in the browser
  ([For administrators: settings dashboard](#for-administrators-settings-dashboard)).
  Describe a problem in the dashboard's "Ask AI" (e.g. "it is slow when two people use it at once") and the AI tells you which
  screen and setting to change, so you can revise the settings without deep AI platform knowledge (the AI only reads
  the settings; administrators make the changes).
- **Estimating AI usage costs**: token usage is totaled by month, by instance and by user and shown in charts and
  tables. Enter your AWS pricing (monthly bill, hourly GPU instances, or per-token pricing such as Bedrock) to see an estimated
  cost (also in yen). It is also useful for estimating the cost of full-scale AI use.
- **CAD features for design work**: show CAD data such as STEP, IGES, DXF and STL in a 3D viewer in the chat, and click faces or
  parts to point at them when asking the AI. It can also make 3D models (CAD or mesh) from photos or a video of an object. It also handles numeric checks of holes and volumes, differences from the previous
  version, and STEP PMI (dimensions and tolerances) and attributes, so design work can try it out
  ([Get the results](#get-the-results)).

- **Fully offline**: The AI model also runs on your own server, so conversations and files are never sent outside.
- **Shared by a team**: Several people can use one server at the same time (with sign-in).
- **PC and smartphone**: Both the chat screen and the admin tool work in PC and smartphone browsers.
- **Stable even with smaller models**: Many safeguards against runaway behavior and mistakes let it finish
  the job without an expensive large model.
- **Learns work through "skills"**: Write a work procedure as a `SKILL.md` and the AI reads it and works the same way
  (compliant with Anthropic's [Agent Skills standard](https://agentskills.io/specification)).
- **Japanese and English**: The screens and the AI's replies can be switched between 日本語 and English per user.

Name origin: **Lo**cal (local environment) + 小羽 (**cohane**, a Japanese name meaning "small feather")

> Design details, the full list of settings and the directory layout are in
> [README_DETAIL.en.md](README_DETAIL.en.md) (for administrators and developers; English translation of [README_DETAIL.md](README_DETAIL.md)).

---

## What we value

It is designed for **specialized work where mistakes are not acceptable**, such as engineering design.
So rather than raw AI capability, it puts "**getting the same result every time (reproducibility)**" first.

- Work that can change files, such as writing or running scripts, **starts by making a plan and showing it to you**.
  By default the plan is approved automatically and the work goes straight on. By changing a setting, you can instead
  review each plan and approve it manually before it runs.
- The AI is not given a way to run arbitrary commands (such as a general-purpose shell). It can only run the scripts of
  prepared skills and Python code with safety guards.
- The AI never rewrites its own skills during a conversation with a user. Skills that users create are "draft skills"
  that only they can use. Only after a developer lets the AI fix them in the admin tool's "Skill Lab", they pass repeated
  evaluations and are approved, are they published as official skills of that instance (per purpose).

---

## What it can do

| Area | Details |
|------|------|
| Excel | Read, create and edit (formatting, charts, images, conditional formatting, etc.), recalculate formulas, render sheets as images, read/edit/run VBA macros |
| Word | Read, create and edit (find and replace, images, tracked changes), render pages as images |
| PowerPoint | Read, create, edit parts of templates, render slides as images |
| PDF | Extract text, render pages as images, create PDFs (Japanese supported) |
| Images | Look at images and describe or judge them (with a model that supports images) |
| Video and audio | Watch videos or listen to audio and describe or summarize them (with a model and an inference server that support video/audio) |
| 3D CAD | Rotate CAD files (STEP, IGES, BREP, DXF, STL including colored STL) or shapes the AI made with CadQuery in a 3D viewer in the chat, and click faces, edges, vertices or parts to tell the AI which ones you mean ("make a hole in this face", etc.). Also makes 3D models (CAD as STEP, mesh as STL) from 4 or more photos or a video |
| Many files | Apply the same processing to many files in a folder, split among several AIs in parallel |
| Memory | Remember what you asked it to remember and use it in other conversations (persistent memory) |
| Document search | Find the relevant parts of rules, manuals, etc. that the administrator ingested, and answer with sources (vector DB, when enabled by the administrator) |
| Web search | Only when a Tavily API key is set (no external communication by default) |
| Your own skills | Create your own procedures (draft skills) by consulting with the AI in chat |

For the list of bundled skills, see [README_DETAIL.en.md "Bundled skills"](README_DETAIL.en.md#bundled-skills).

---

## Requirements

- **OS**: Windows (tested on Windows 11)
- **Python**: a Python 3.11 or 3.12 (64-bit) virtual environment (not needed with `setup.bat`)
- **AI model runtime**: an inference server that provides an OpenAI-compatible endpoint
  (tested with [llama.cpp](https://github.com/ggml-org/llama.cpp)'s `llama-server`, vLLM, Strata, etc.)
  and a model file to run on it
- **GPU**: recommended (the GPU used in development is an NVIDIA GeForce RTX 5060 Ti 16GB)
- **PC specs guide**:

  | Configuration | RAM | VRAM (dedicated GPU memory) | Inference server | Model |
  |------|-----|-------------------------|--------------|--------|
  | Minimum | 32GB | 16GB | llama.cpp | Qwen3.6-35B-A3B-UD-IQ2_XXS |
  | Recommended | 48GB | 16GB | Strata | Qwen4-35B-A3B-UD-IQ3_XXS |
  | Recommended | 64GB | 8GB | Strata | Qwen4-35B-A3B-UD-IQ3_XXS |
  | Recommended (with knowledge search) | 64GB | 16GB | Strata | Qwen4-35B-A3B-UD-IQ3_XXS |
  | Recommended (for Qwen3.8-Flash-Next) | 96GB | 16GB | Strata | Qwen3.8-Flash-Next |

  In the two configurations marked "with knowledge search" and "for Qwen3.8-Flash-Next", you can also run the embedding model Nemotron-3.5-Embed-1B-Q8_0 (with its mmproj)
  on llama-server, entirely on the CPU, for high-accuracy knowledge search with vision support. With 96GB of RAM, there is also
  ample room to work with CAD models. For the startup settings, see
  [README_DETAIL.en.md "PC specs and recommended model settings"](README_DETAIL.en.md#pc-specs-and-recommended-model-settings).

> **⚠️ Check the model license**
> Licenses differ from model to model. Always check them for commercial use
> (models under Apache 2.0 are a safe choice if in doubt).

---

## Getting started

For detailed steps and options, see [README_DETAIL.en.md "Setup and startup"](README_DETAIL.en.md#setup-and-startup).
If you can use Claude Code, you can also set it up interactively with `/setup-locohane`.

### Easy setup (setup.bat)

An ordinary Windows PC is all you need. Python, git, npm and administrator rights are not required.
Details (what to enter, what is downloaded, troubleshooting) are in [SETUP_README.md](SETUP_README.md) (Japanese).

1. On the [GitHub page](https://github.com/ytakamoto-0012/Locohane_Agent), choose "Code" → "Download ZIP" and extract everything
   to a short path such as `C:\Locohane`.
2. Double-click `setup.bat` and answer the questions. Before anything is downloaded, it shows the name, maker, source and size and asks you.
   Python and the packages are placed only inside this folder; nothing is installed into Windows.
3. Start the inference server (see "2. Start the inference server" below), then double-click `admin.bat`.

Windows may show "Windows protected your PC" when you open a `.bat` file from the ZIP. Choose "More info" → "Run anyway".

**To use it on a PC without internet access**, do step 1 on a connected PC and double-click `make_offline_kit.bat`. Everything needed is collected
into one folder in `dist` (about 1.2 GB; you can choose whether to include the AI models). Scan it with your antivirus software, copy the whole folder, and run `setup.bat` on the other PC.
The inference server and the LLM are not included; prepare them separately.

The steps below are for setting things up by hand with your own Python (after the easy setup you only need 2 and 4).

### 1. Choose the Python environment and install dependencies

Copy `python_env.bat.example` in the project root to `python_env.bat` and set `PYTHON_DIR` to the folder of the Python virtual environment to use (`python_env.bat` holds this PC's path, so it is not tracked by git).

```bat
set PYTHON_DIR=C:\path\to\your\python_env
```

Then install the dependencies from the command prompt.

```cmd
call python_env.bat
python -m pip install -r requirements.txt
```

### 2. Start the inference server

Any inference server that provides an **OpenAI-compatible endpoint** (`/v1/chat/completions`) can be used.
Besides llama.cpp (llama-server), it has been tested with LLM servers such as vLLM and Strata.

Example: llama-server (listening on `http://localhost:8080/v1`)

```bash
llama-server --model C:\path\to\model.gguf --alias local-model --host 127.0.0.1 --port 8080 -c 8192
```

### 3. Prepare the admin tool sign-in

Copy `.env.example` to `.env` and set the username and password for signing in to the admin tool in `ADMIN_USERS`.

```
ADMIN_USERS=[["admin", "change-me"]]
```

### 4. Start

```cmd
admin.bat
```

The admin tool (settings dashboard) starts at `http://127.0.0.1:8001`, and Locohane itself starts automatically.

1. Sign in to the admin tool, open "Instances" → "Settings" → the `config.ini` tab, set the AI endpoint (`main_url`)
   to the inference server you started in step 2, save, and restart the instance.
2. Open `http://127.0.0.1:8000` in a browser to see the chat screen.

On the first start (and when you create a new instance), the admin tool shows a **getting started tutorial**.
It walks you step by step, with explanations, from how to read the instance list, through settings such as the AI endpoints, the data location, the vector DB and sign-in,
saving and restarting and actually using "Ask AI", to opening the chat screen (it also guides you through 1. and 2. above; you can end it with "Skip",
and run it again at any time with "Getting started tutorial" on the instance list).
When there are skills users made in the chat (drafts), **"Skill Lab tutorial"** in the "Skill Lab" tab at the top walks you through
finishing a draft into a skill usable in production (creating a theme, the theme settings, the skill tuning loop and promotion).
The chat screen also shows a **tutorial** once when each user opens it for the first time (users from earlier versions see it once too). It explains the input field,
attachments, the working folder, the conversation list and so on, and finally guides you through actually sending an example instruction
to the AI until the answer arrives (you can see it again at any time from the display settings (palette icon) at the top right →
"Start the tutorial").

To use English from the start for everyone, set `default_language = en` in the `[ui]` section of `config.ini`
(see "Display language" below).

---

## How to use

### Display language (日本語 / English)

Choose the language from **Display settings (palette icon) → 言語 / Language** at the top right of the chat screen
(or at the bottom of the sign-in screen). The choice is saved in your browser.

- Screen text, buttons, system notices and step labels switch to the chosen language.
- **The AI replies in the chosen language** (from your next message).
- Users who have not chosen a language get the default in `[ui] default_language` of `config.ini`
  (`auto` = follow the browser's language, `ja`, or `en`).
- The starter buttons for English can be set in `[chat_starters] prompts_en`.
- The admin tool also has a language selector at the top right.

### On PC or smartphone

The chat screen works in both PC and smartphone browsers. The layout adapts to the screen width.

| PC | Smartphone |
|----|--------|
| <img src="public/locohane-chat-pc.png" alt="Chat screen on PC" width="560"> | <img src="public/locohane-chat-smartphone.PNG" alt="Chat screen on a smartphone" width="240"> |

- **PC**: Conversations on the left, chat in the middle, and run details (working folder, token usage, steps) on the right.
- **Smartphone**: The chat fills the screen. Open the conversation list from the menu (☰) at the top left of the header,
  and the run details from the button at the top right.
- Add it to your home screen to open it like an app. Tapping a created file opens the share sheet,
  where you can "Save to Files" or pass it to other apps.

To use it from a smartphone, you need a network from which the phone can reach the Locohane-Agent server
(office Wi-Fi, VPN, etc.). To encrypt the traffic, you can prepare a server certificate and start it with HTTPS
(see "5. Listening over HTTPS (optional)" in [README_DETAIL.en.md](README_DETAIL.en.md#5-listening-over-https-optional)).

### Ask in the chat

Write what you want in everyday words in the chat box and send it.

- "Summarize the contents of this Excel file"
- "From the PDFs in this folder, make a table of drawing numbers and revision dates and output it to Excel"
- "Replace every 'old company name' in this Word file with 'new company name', with tracked changes"

Which skill the AI reads and which tools it uses are **shown as steps** on the screen, so you can follow the progress.
Attach files to the chat or specify them with the working folder below.

If you get stuck, ask "**How do I use this?**" and it shows an explanation.

### Check the plan

For work that creates or changes files, a checklist-style **plan** is shown before starting.
By default the plan is approved automatically and the work starts right away.

If you want to check each plan before it runs, an administrator can change the setting (`[plan] auto_approve = false` in
`config.ini`) so that "Approve" and "Reject" buttons are shown for each plan. Press "Approve" to start; press "Reject" and
nothing is changed.

### Choose the working folder

From the folder icon in the chat box, you can specify **an absolute path** of the folder the AI should read and write
(set it before sending the first message of a new conversation). If not specified, a temporary folder per conversation is used.
The AI can write only inside this working folder.

> **⚠️ When using it from a smartphone or another PC**
> Specify the working folder **as a path seen from the server PC running Locohane-Agent**.
> The AI runs on the server PC, so folders on your own phone or PC (e.g. `C:\Users\...\Desktop` on your PC)
> are invisible to it, and it answers "file not found" and the like.
> Specify a folder on the server PC or a shared folder the server PC can open (e.g. `\\fileserver\share\projectA`).
> To hand over files from your device, attach them to the chat.

### Get the results

Created or processed files appear in the chat as **download buttons**.
Images are previewed right there.

3D shapes (CAD files or shapes the AI made) appear above the input box in a **3D viewer**. Drag to rotate and use the wheel to zoom,
switch between "Face", "Edge" and "Vertex" ("Part" for an assembly), click to select, and press "Confirm" to tell the AI what you selected.
For an open surface or STL, "Hole" finds the holes inside the faces: hovering a hole highlights the holes facing the same way, and a click selects them together.
"Outer boundary" shows and selects the outer boundary of each group of connected faces.
When the model has lines of length 100, 200 and 300 at right angles from one point, "Coordinates" switches the view and the coordinates to that local system.
Up to 4 models (the base model ① plus scans or other versions ②–④) can be loaded together, overlaid or shown side by side in a split view (left / right, top / bottom or 2 × 2); ②–④ show their deviation from ① in color and can be re-aligned to ①.
"AI" in the toolbar opens a conversation window in the right panel: write something like "color all ⌀5 holes red and show them from the top" and the AI
selects, shows / hides, colors, changes the view, measures and turns on zebra and other displays for you, step by step while looking at the results.

You can also **make a 3D model from photos or a video**. Attach photos of an object from different directions (4 or more; 6 to 8 recommended)
or a video taken while moving around it, and ask "make a 3D model of this". The AI asks whether you want CAD (STEP) or a mesh (STL, with colors),
makes the model, and lays it over the photos to check that it matches. Box-shaped products are built from measured dimensions; round objects and
free shapes such as figurines work too. Tell it one real length to get the real size. Parts that are not in any photo are a guess, and shiny,
transparent or very thin objects are difficult. This needs a model that supports images, and an administrator must get the vision models once
(`python tools\download_vision_models.py`, about 310 MB).

For details, see "3D viewer (CAD)" in [README_DETAIL.en.md](README_DETAIL.en.md).

### Resume past conversations

Past conversations are listed in the left sidebar; choose one to continue where you left off.
When sign-in is enabled, only your own conversations are shown.

### Stop long work

You can interrupt at any time with the stop button. For long-running work, elapsed time and progress are shown in the chat.

### Add instructions while it works

You can type in the input box while the AI is working. Send with "Add instruction" (or Enter) and it is passed to the AI from
the next step without stopping the work (e.g. "Please give me the result as CSV"). You can attach files too. See "Additional instructions during work
(interjection)" in [README_DETAIL.en.md](README_DETAIL.en.md) for details.

### Have it remember things

Say something like "Remember that drawing numbers in this project are always written in the ○○ format",
and later conversations will take it into account.

### Create your own skills

Ask "I want to turn my usual procedure into a skill", and you can create
**your own draft skill** with the `skill-creator` skill. Drafts are usable only in their author's conversations
and are invisible to others (with the default settings). To make it an official skill for everyone,
ask the person in charge of skills to promote it (only skills that pass repeated evaluations become official).

---

## For administrators: settings dashboard

The admin tool started by `admin.bat` lets you do the following in the browser.

- Change the AI endpoints and other settings (no text editor needed)
- Add and change sign-in users
- Change the screen header, welcome message and icon
- Set the AI's name, gender and personality (speaking style) per instance (the instance's "Display settings" tab; the name is also shown in the chat screen and can be inserted into the welcome message; takes effect after a restart)
- Start, stop and restart Locohane-Agent as **multiple instances** (different models, different purposes, etc.) at the same time
- Check the running status, conversations and logs, and the change history of settings
- **Usage & cost**: total token usage by month, instance and user, and estimate the cost from the AWS pricing you enter
  (see [README_DETAIL.en.md "Usage & cost"](README_DETAIL.en.md#usage--cost-monthly-token-usage-and-aws-charges))
- **Ask AI**: describe a problem with the button at the top right and the AI suggests which screen and setting to change
  (the AI only reads settings; you make the changes. Setting keys in the answer open the settings screen with one click)
- **Skill Lab**: build user draft skills or new skills and sub-agents together with evaluation cases,
  let the AI fix their own problems until they are ready for production, and promote the approved ones to that instance
  (research themes are separate for each instance and do not mix with instances for other purposes)
- **Memory**: check, fix, delete or translate with AI (into the dashboard's display language) the persistent memory the AI saved (such as what you asked it to
  remember), per user (memory is per user; only "shared" ones such as tips for tasks are also used in other users'
  searches. Personal or confidential matters are never used for anyone but the owner). You can also have the AI draft a
  draft skill from selected memories (the user it is created for defaults to anonymous and can be chosen from a list).
  The list can be sorted by its column headers, shows the start of each content, and is paged when there are many
  memories. Editing opens in a pop-up
- **Knowledge**: register folders of your documents as collections and ingest them so the AI can search them
  (when documents are added or updated, only the differences are re-ingested. Ingested collections can also be copied to another instance
  without re-ingesting, or referenced from another instance without copying. For settings, see
  [README_DETAIL.en.md "Vector DB (semantic search of documents)"](README_DETAIL.en.md#vector-db-semantic-search-of-documents))

The admin tool also works in smartphone browsers (tabs scroll horizontally and the settings screen uses one column).

![Dashboad](admin/Dashboad_01.png)

For details, see [README_DETAIL.en.md "Settings dashboard (admin tool)"](README_DETAIL.en.md#settings-dashboard-admin-tool).
Sign-in, conversation logs, data locations and deletion, adding skills, etc. are also covered in README_DETAIL.en.md.

> The descriptions of each `config.ini` key shown in the admin tool, the bundled skills and the prompts for the AI
> are in Japanese. Only the screens and messages are translated.

---

## Data and external communication

- Conversation history, memory, uploaded files, etc. are all stored in the `data/` folder on the server.
- By default it makes no external communication at all. The only destination is the inference server you prepared.
  Only if you set an API key for the web search skill or configure external tool integration (MCP servers) yourself
  may those communicate externally.
- If you enable document search (vector DB), the contents of ingested documents are sent to the embedding
  inference server you specify and (when using Qdrant) the Qdrant server. Specify servers you run yourself for both.
  If no embedding server is specified, embeddings are computed by the app's built-in embeddings (CPU) and sent nowhere.

For details, see [README_DETAIL.en.md "About external communication (complete offline guarantee)"](README_DETAIL.en.md#about-external-communication-complete-offline-guarantee).

---

## License and disclaimer

This software is under the **MIT License** ([LICENSE](LICENSE)). All dependencies are under licenses that allow
commercial use ([THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)).

This software is provided "as is", without any express or implied warranty.
In no event shall the authors or copyright holders be liable for any damages arising from the use of this software.
For a commercial-use checklist and more, see [README_DETAIL.en.md "License and commercial use"](README_DETAIL.en.md#license-and-commercial-use).

---

## Related documents

Except README_DETAIL.en.md, these documents are currently in Japanese only.

| Document | Audience | Contents |
|-------------|------|------|
| [README_DETAIL.en.md](README_DETAIL.en.md) ([Japanese](README_DETAIL.md)) | Administrators, developers | Design, directory layout, settings reference, operational details |
| [CHANGELOG.md](CHANGELOG.md) | Everyone | Changes per version and migration steps for updates |
| [skills/SKILLS_README.md](skills/SKILLS_README.md) | Skill developers | How to write skills, conventions |
| [agents/README/AGENTS_README.md](agents/README/AGENTS_README.md) | Developers | How to define sub-agent types |
| [mcp_server/MCP_README.md](mcp_server/MCP_README.md) | Developers | How to distribute Locohane-Agent's skills as an MCP server |
| [evals/README.md](evals/README.md) | Developers | How to use the evaluation harness (skill stabilization tryout) |
