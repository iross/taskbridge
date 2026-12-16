# TaskBridge

Python/Typer CLI integrating Todoist, Obsidian, Google Calendar, Jira, and bartib time tracking.

## Install

```bash
uv venv
source .venv/bin/activate
uv pip install -e ".[test,dev]"
```

Commands can also be run without activating, via `uv run taskbridge ...`.

## Configure

```bash
taskbridge config todoist    # sets todoist_token
taskbridge config obsidian   # sets obsidian_vault_path / obsidian_vault_name
taskbridge config jira       # sets jira_base_url / jira_email / jira_api_token
taskbridge config gcal       # sets up Google Calendar OAuth2 credentials
```

Config is stored at `~/.taskbridge/config.yaml`.

## Setting up a Todoist project in Obsidian

`project setup` creates the Obsidian side of a project that already exists in Todoist:

```bash
taskbridge project setup                          # pick one or more not mapped yet
taskbridge project setup "My Project" --dry-run   # preview
taskbridge project setup "My Project"             # preview, then confirm (-y skips the question)
taskbridge project setup "My Project" --client CHTC --folder "PATh/My Project"
taskbridge project setup "My Project" --no-tasks  # folder, overview and mapping only
```

It creates `10 Projects/<folder>/`, an overview note named after the folder from the vault's
`templates/projects.md`, and a note for every open task that has none, with a comment on the
Todoist task linking to it. Existing notes are left alone, so it is safe to re-run. Time tracking
is not started.

Without a project name it opens an fzf picker of the Todoist projects that have no saved mapping
(inboxes excluded). Projects with no folder in `10 Projects/` come first; 📁 marks ones that
already have a folder, e.g. made by hand or by `task note`. Mark several with `x` to set them up
together after one preview and confirmation; `--client` then applies to all of them, and `--folder`
is refused.

The client and folder are saved as the project's mapping. Without `--client` / `--folder` they come
from the existing mapping, else the top-level parent project and the project name. A folder already
at `10 Projects/<parent project>/<project>/` is used instead of making a second one. If several
projects share a name, pass the project ID.

Of the template's Templater code, only `tp.file.title` and
`tp.date.now("YYYY-MM-DD HH:mm:ss")` are supported; anything else stops with an error.

(`project create` is for new projects: it always creates one in Todoist.)

## 🌲 projects

Ongoing projects are named `🌲 X` in Todoist. Their notes live in `10 Projects/11 🌲/X/`, without the
emoji, and link to `[[X]]`. Every command that creates or opens notes follows this; time tracking
still uses the project name.

## Archiving projects

```bash
taskbridge project archive                          # pick any number of projects (x marks)
taskbridge project archive "ML RCF Hire" PATh/Sage  # or name them
taskbridge project archive --source obsidian        # only move folders; or --source todoist
taskbridge project archive --dry-run                # preview
```

Top-level Todoist projects (those without a parent) and their folders are never archived, and
neither is anything with 🌲 in its own name or in a sub-project or folder inside it. They are not
listed and can't be named either. Projects nested under a 🌲 one can be archived,
but the folders directly in `11 🌲/` are the 🌲 projects themselves. Todoist is read even with `--source obsidian`, to know what is top level.

The picker lists every other Todoist project with its Obsidian folder, then folders with no active Todoist
project, labelled `todoist+obsidian`, `todoist` or `obsidian`. Archiving covers every place a
project exists unless `--source` limits it: the Todoist project is archived and the folder moves
from `10 Projects/` to the same path in `40 Archive/`.

A preview comes first and warns when a parent has sub-projects or nested folders that would go with
it. If `40 Archive/` already has a folder of that name, it stops before changing anything, unless the one
in `10 Projects/` has no files: that project is already archived, so its folder is skipped.

## Unified inbox report (ADR-002 / ADR-003)

Reports outstanding items across Obsidian folders and the Todoist Inbox project from one command,
gated by a per-machine profile so work-only sources (e.g. Mail, once built) stay off at home.

There's no CLI command yet for the config keys below — add them to `~/.taskbridge/config.yaml` by
hand:

```yaml
inbox_folders:
  - label: inbox
    path: "00 Inbox" # relative to obsidian_vault_path
  - label: literature
    path: "30 Resources/37 Literature"
default_profile: home
profiles:
  home:
    enabled_modules: [obsidian_inbox, todoist_inbox]
  work:
    enabled_modules: [obsidian_inbox, todoist_inbox, mail, drafts]
```

Usage:

```bash
taskbridge inbox report                 # uses default_profile
taskbridge inbox report --profile work  # preview another profile without editing config
taskbridge inbox open <index>           # launch the item's native URI (obsidian://, todoist showTask link, ...)
```

`inbox open` shells out to the macOS `open` command, so it only works on a Mac.

## Linking backlog tasks to Todoist tasks (ADR-004)

A [backlog.md](https://github.com/MrLesk/Backlog.md) task can name the Todoist task it is part of.
The link is the Todoist task URL in the backlog task's `references`, so it survives `backlog task
edit` and many backlog tasks can share one parent.

```bash
taskbridge backlog link                          # pick backlog tasks (x marks several), then the parent
taskbridge backlog link TASK-49 50               # name the tasks, pick the parent
taskbridge backlog link 49 50 --to 6gRPQ6W25287Ccx7  # or give the parent's ID or pasted URL
taskbridge backlog link 49 --repo ~/projects/other
```

The backlog picker lists the repo's tasks newest first with status and a 🔗 on ones already
linked, and previews each task. The parent picker shows which backlog tasks you are linking and
lists the Todoist task you are currently time-tracking first.

Both pickers open in browse mode: `j`/`k` move, `x` marks tasks (backlog picker), `/` opens the
search box, Enter selects. `Esc` leaves search (keeping the filter) or, while browsing, cancels.

Linking replaces any earlier Todoist link and keeps other references. It also works on tasks in
`backlog/completed/`, which the backlog CLI itself cannot edit.

Archiving appends linked tasks to the parent Todoist task's Obsidian note (creating the note if
needed), so the note collects the design and implementation notes of everything done for it:

```bash
taskbridge backlog archive --done --dry-run   # show where each Done task would go
taskbridge backlog archive --done             # append every Done task
taskbridge backlog archive TASK-45 TASK-46    # or name tasks
taskbridge backlog archive TASK-45 --force    # replace a section archived earlier
```

Each task becomes a `## <repo> <TASK-ID> — <title>` section between `<!-- backlog:<repo>/<ID> -->`
marker comments; re-runs skip it unless `--force`. The note's frontmatter gets `backlog_tasks`
(`<repo>/<ID>` entries) and the tags `backlog` and `backlog/<repo>`. Unlinked tasks are skipped
and listed. Repo files are never changed. A note whose project was moved to `40 Archive/` is
still found there.

Each section also gets a **Provenance** list of the commits whose messages mention the task ID
(`task-9`, `TASK-09`, `(task-9)` all count; `task-90` and `task-9.1` don't), oldest first, plus
any GitHub pull requests containing them. Merges and commits that only touch `backlog/` are left
out. Commits link to GitHub once pushed; PRs need the `gh` CLI. Put the task ID in commit
messages (e.g. `Add archive command (task-45)`) for this to find them.

## Time reports

```bash
taskbridge time report                    # today
taskbridge time report --week             # current Mon–Sun week
taskbridge time report --month            # current month
taskbridge time report --month 10         # most recent October (not in the future)
taskbridge time report --month 2025-10    # an exact month
taskbridge time report --from 2026-10-05 --to 2026-10-09
taskbridge time report --week --email     # compact summary for pasting into email
```

A bare month number is the latest such month not after the current one: in November 2026, `10` is
October 2026 and `12` is December 2025. `--month` cannot be combined with the other range options.
Multi-day reports start with a per-day total and flag past days with no time logged.

`--email` works with any range and prints a plain-text summary instead: the total time, each
client's share of it, each project's share of its client, and the task names under each project
(no durations, tags or per-day totals):

```
2026-11-09 – 2026-11-15 (10h 29m)

CHTC 0.86
  - LLMs: 0.33
    - Switch to LiteLLM as the model gateway Oct 15
  - Other: 0.25
    - Email & task management
```

## Merging similar task names in time history

Time entries for one piece of work often drift into slightly different descriptions ("Review PR",
"Review PRs", "review pr"), which splits them into separate rows in `time report`. `time cleanup`
finds those and rewrites the bartib log (`$BARTIB_FILE`) so they report as one task:

```bash
taskbridge time cleanup               # review each group, then confirm a summary
taskbridge time cleanup --dry-run     # same review, never writes
taskbridge time cleanup --threshold 0.92   # stricter matching (default 0.85, range 0.5-1.0)
```

Names are compared within one client/project, ignoring case, punctuation and `#tags`. Names that
differ only in numbers ("Sprint 12" / "Sprint 13") are never proposed. Each group lists its
variants with entry counts and tracked time, suggesting the one with the most time as the name to
keep. Per group: `y` merge, `n` (or Enter) skip, `1`-`N` keep that variant's name, `e` type a new
name, `s` merge only some variants, `q` stop reviewing.

Nothing is written until you confirm the final summary. Rewritten entries keep their own `#tags`,
times and project; only the description changes. The log is copied to
`<file>.bak-<timestamp>` first. Decisions are not remembered, so a rejected group is offered
again on the next run.

### Merging by hand

String similarity cannot find duplicates that were worded differently ("Fabaid Sync with Tony and
Nova" / "Fabaid chat with Nova and Tony"). After the suggestions, `time cleanup` offers to browse
every task name by hand; `--manual` skips the suggestions and goes straight there:

```bash
taskbridge time cleanup --manual
```

Three fzf pickers, with the same keys as the `backlog link` pickers (`j`/`k` move, `x` marks,
`/` searches, Enter selects, `Esc` goes back):

1. **Project**: projects with more than one task name, biggest tracked time first. `Esc` here ends
   the browsing and goes to the summary.
2. **Same task**: every name in the project, alphabetical so similar names sit together, with entry
   count, tracked time and last-used date. Mark all names that are the same task.
3. **Keep name**: pick which marked name to use, or type a new one (no `#tags`; each entry keeps
   its own).

You return to the project list after each merge to do more. Names reflect merges already accepted
in the same run. Everything is applied through the same summary, confirmation, `--dry-run` and
backup as suggested merges.

## Development

```bash
just test        # unit tests
just test-all     # unit + integration tests
just lint         # ruff check
just format       # ruff format
just typecheck    # ty check
```

See `CLAUDE.md` for the Backlog.md task workflow and `backlog/decisions/` for architecture decisions.
