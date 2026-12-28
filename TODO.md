# TODO

File and line references are checked against `src/swarmdeck/`. Tick items rather than renumbering. The O numbers (O1 to O12) are stable item ids.

## backlog

- [ ] make the grid rows and detail titles more consistent i.t.o. mouse interaction. clicking on the agent or status should take you to it, clicking on the title should show the detailed page, clicking on the back arrow should exact detailed view.
- [ ] add a button to rerender the popup in a wider view so that the rows and details both show
- [ ] find a better icon that the hourglass. it is quite ugly and big, same for the inprogress play button style icon
- [ ] when multiple agent are on one window, could each tmux pane hold its face/status similar to the tabs?
- [ ] improve colours, especially hourglass
- [ ] help button bottom right, explain symbols and keys and some important notes
- [ ] keys footer?

## Bugs

- [ ] A session opened from agent view does not get the tab of the pane that shows it (seen on 0.2.0, Claude 2.1.358, tmux 3.7b, macOS). The dashboard and the tile do count it
  - to reproduce: start `claude` in a pane, press the left arrow on the empty session, open another background session from agent view. Claude stops the empty one
  - result: the tab has no face or state at all. If the first job is still alive, the tab should stay on that one instead, so it shows the wrong session (so far only in a test)
  - cause: Claude does not update `parkedJobId` in `sessions/<pid>.json` when the viewer opens another job, so `bg_claude.adopt` finds no viewer for it, and `_attached` only knows `claude attach <id>`. Once the first job ends, no record holds the pane
  - for a fix: the pane title was the job's `name` (`jobs/<id>/state.json`), which could tie them when the pane's claude has a `parkedJobId` and exactly one job has that name. `settle` also has to stop trusting `view_pid` alone, as that process stays the same

- [ ] An exited session does not show the face of its repo. Sessions of one repo get different faces, and sessions of different repos the same one
  - to reproduce: let a background session in a repo exit, then look under `exited` in the dashboard. Reproduced with 5 of 5 exited rows, while the live sessions of the same repo were right
  - cause: `harness.exited` builds its rows without `repo`, `home` or `face`, so `faces.of` falls through to `free_face(id)`: a face nobody holds, picked by session id. With few left in the chosen set, most rows get the same one
  - for a fix: set `home` and `face` in `lifecycle._exited`, which already looks up the git facts of each folder: `{"repo": name}` in a repo, else `faces.folder(home)`. Not through `home.pin`, which saves a face for every old folder
  - test: an exited row and a live one in the same repo draw the same face, also for a folder outside git and one in the "other" group

## Headless and background sessions

- [ ] Background sessions, what is left
  - not checked: stopping a session that a pane shows, and Enter on an exited one
  - `s`, `x` and `r` are keys only: no tap target on a phone
  - not checked: `claude --bg` without a prompt, and versions before 2.1.355. Without `parkedJobId` nothing is adopted and the old tab stays frozen
  - `claude attach <name>` is not matched to its pane, only `claude attach <id>`

## Subagents in the dashboard

Show what each subagent is for, where it works and how long it has been at it. The popup is 56 by 20 inside, which leaves 16 rows for the list or the drill-in.

- Now: the list has a row per subagent with title, type and timer, and cuts titles at 31 columns. The drill-in only says `4 subagents working`
- Two rows for every subagent do not fit: a drill-in with a plan of 6 steps and 3 follow-ups already fills all 16
- The list answers "who needs me?", the drill-in "what is it doing?"

### Drill-in

- [ ] One row per subagent under the current step, in place of `4 subagents working`: state, title, worktree, timer. The worktree shows only when it is not the parent's, and in full: the title is what gets cut

```text
 ‹ ◆ Add CSV export to the reports page         20%   4m
    webshop ⑂ main

  ┃ ✓ Agree on the columns
  ┃ ◑ Build the export, the button and the tests
  ┃   ⠹ Write the CSV serialiser and it…  csv-core    3m
  ┃   ⠹ Add the export button  csv-ui                 3m
  ┃   ⠹ Check the date formats                        2m
  ┃   ⠹ Update the docs for the new end…  csv-docs   40s
  │ ○ Wire the button to the endpoint
  │ ○ Run the full suite
  │ ○ Try it on a large report
  │ ○ Merge the branches

  (facts)
  (facts)
```

- [ ] Short of rows, the follow-ups go first, then the later steps fold into `+N more`, then the done ones fold as they do now. At most 5 rows for subagents, the most urgent first and the last one `+N more`

```text
  ┃ ◑ Build the export, the button and the tests
  ┃   ? Add the export button  csv-ui                12s
  ┃   ⠹ Write the CSV serialiser and it…  csv-core    3m
  ┃   ⠹ Check the date formats                        2m
  ┃   ⠹ Update the docs for the new end…  csv-docs   40s
  ┃     +4 more
  │ ○ Wire the button to the endpoint
  │   +3 more
```

- [ ] Without a plan (estimator off, or no estimate yet) there is room: a second row with the worktree and the running tool, if it fits for all of them

```text
 ‹ ◆ Add CSV export to the reports page           -   4m
    webshop ⑂ main

    ⠹ Write the CSV serialiser and its tests          3m
      csv-core · bash 1m
    ⠹ Check the date formats                          2m
      read
```

- [ ] In the one-row form the running tool shows only after a minute, when it may be stuck. No percentage per subagent: each would cost an estimator call of its own

### List

- [ ] Drop the type, and give the title the count slot when no subagent of that parent has a count: 39 columns instead of 31 (`layout._kids`)
- [ ] Fold the finished ones into one row. One that waits or failed always keeps its own

```text
▌◆ ⠹ Add CSV export to the reports page
     webshop ⑂ main                             20%   4m
     ├ ⠹ Write the CSV serialiser and its tests       3m
     ├ ⠹ Add the export button                        3m
     └ ○ 2 finished
 ● ○ Plan the image cache
     gallery ⑂ dev                                   49s
```

### Where it works

- [ ] `cwd` cannot tell. Seen on 26 Dec 2026 with Claude: 4 subagents all reported the parent's checkout, while the paths in their tool calls put 3 of them in other worktrees
  - for a fix: a new optional field for `swd emit`, say `work_dir`, that an adapter sends with `tool_start`. The core looks up its git facts and compares the worktree with the parent's. `ui/app.py` skips that lookup for any record with a `parent` today
  - not through `cwd`: the first one fixes the face
  - not checked: what `cwd` says for a subagent that Claude itself starts in a worktree (`isolation: "worktree"`)

### For every harness, pi included

The core and the layout name no harness: the rows are drawn from the fields in CONVENTIONS.md (`parent`, `label`, `tool`, `progress` and the new one), never from `source`. A field that is missing leaves its place empty, and each adapter fills in what it can.

| | Claude | pi |
| --- | --- | --- |
| which ones show | all | background runs of pi-subagents and `pi -p`. A foreground run stays invisible, so the parent only shows its `subagent` tool |
| title | the Agent call's `description` | the session name, which a child often lacks: then every row reads `subagent` |
| `work_dir` | from `tool_input` in `hook_claude.py` | from `event.args` at `tool_execution_start` in `swarmdeck.js` |

- [ ] A title for pi children, such as the agent's name or the start of its task. Not checked: what a background run can read of either
- [ ] An adapter sends only the folder, never the arguments themselves. `test_hook_pi.py` checks that none get out, and that has to stay so
- [ ] Add the field to CONVENTIONS.md, for other adapters
- [ ] Tests: the same family of records with `source` `claude` and `pi` draws the same rows, on both tiers, also without `label` and `work_dir`

## Features

- [ ] O2, lazy roadmap: call haiku only once a chat's detail is opened, plus a key to force a plan or summary for one session (this covers the on-demand "where is this at?" estimate). Open: what counts as "opened" (selected row, drill-in or pane focus), roadmap only or also a one-line summary, and how stats show the saving
- [x] O4, face picker: `swd faces`, `f` or the `faces` chip. Five glyph sets, a set for new repos, dealing it to all again, folders outside git hidden or in one group
  - possible later: a set per parent folder, or one glyph per worktree
  - not checked: taps from a phone
- [ ] O5, popup fit-to-content (on hold): tmux cannot resize an open popup, so a `swd popup-size` subcommand would size it before `display-popup`
- [ ] O7, pulse reports to swd: `swd emit` from the pulse task runner, guarded by `command -v swd`, shows as headless
- [ ] Compaction details

## Checks (do last)

- [ ] O8, popup border title `swd` sometimes missing (paused). tmux draws the border; your guess is the Claude pane behind repainting. Test over a pane that repaints constantly
- [ ] O9, phone probes from a phone SSH client: bell, OSC 9 banner and focus over ssh (`swd alert --test`), and the `prefix a` popup at 62 columns with taps
- [ ] O10, watch the 15 Dec estimator and layout changes in real use: drift only after 2 grades, goal context for short prompts, sticky done steps, the denser drill-in

## Release

- [ ] For the notes of the next release: `install.sh --pi` needs that release (v0.2.0 has no pi extension), the todo list is gone, and with `estimator 1` the text of pi sessions now goes to the model in `estimator_model_pi` too

## Closed, do not reopen

Resume cost (`--resume` keeps the session id and restores `total_cost_usd`); the ledger writes the day file before the index on purpose; a PreToolUse blocked by a deny rule keeps the agent running until Stop; `kill-window` and `kill-session` fire no hook (reaped at the next tick); `WIDE_CLI` stays 90.

