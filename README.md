# SuperQueue

SuperQueue is a terminal-first GitHub issue queue for scheduling agent work.
It lists open issues from selected repositories, shows GitHub Project status
and comment counts, and lets you start or schedule GPT/Codex and Claude Code
runs from a keyboard-driven interface.

SuperQueue is built for developers who keep work in GitHub Issues and want a
small local control panel for handing tasks to coding agents.

## What It Does

- Lists open GitHub issues from repositories you choose.
- Polls repositories from the logged-in GitHub account and shows issue counts.
- Restores local GitHub clones discovered under your home directory.
- Displays Project board status beside issues, for example `(TODO)` or `(INPROGRESS)`.
- Displays GitHub comment counts as `xN`.
- Starts an issue immediately with GPT/Codex or Claude Code.
- Schedules issue work through cron with simple time inputs.
- Shows scheduled items as dimmed with `(Scheduled)`.
- Provides a slash-command palette for repo management, sorting, refresh, and cron cleanup.

## Requirements

- Linux or another POSIX-like system with `cron` and `curses`.
- Python 3.10 or newer.
- Git.
- GitHub CLI, authenticated with `gh auth login`.
- At least one supported coding agent CLI:
  - `gpt` or `codex` for GPT/Codex workflows.
  - `claude` for Claude Code workflows.

SuperQueue was first built on ARM64 Linux. It is pure Python and should be
portable to standard 64-bit Linux installs as long as the external CLIs are
available.

## Install

The easiest install is with `pipx`:

```bash
python3 -m pip install --user pipx
python3 -m pipx ensurepath
pipx install git+https://github.com/Denchyaknow/SuperQueue.git
```

Or install into the current Python environment:

```bash
python3 -m pip install git+https://github.com/Denchyaknow/SuperQueue.git
```

For development:

```bash
git clone https://github.com/Denchyaknow/SuperQueue.git
cd SuperQueue
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
python -m pytest
```

## Launch

Any of these commands launch the same app:

```bash
SuperQueue
SuperQue
SuQu
SQ
```

## First Run

Fresh installs start with no visible repositories.

1. Run `gh auth login` if the GitHub CLI is not authenticated.
2. Launch `SuperQueue`.
3. Press `/`.
4. Choose `/add repo-name` to list repositories from your GitHub account.
5. Select a repo with `Enter`.
6. Press `r` or run `/refresh-now`.

Use `/add-detected` when you want to add a local clone discovered under your
home directory. Use `/remove owner/repo` to hide a repository from the issue
list.

## Keyboard Controls

| Key | Action |
| --- | --- |
| `Up/Down`, `k/j` | Move through issues |
| `Enter` | Open the task menu for the selected issue |
| `/` | Open the command palette |
| `r` | Refresh issues |
| `a` | Toggle target agent between GPT/Codex and Claude Code |
| `s` | Cycle sort mode |
| `q` or `Esc` | Quit or close the active popup |

## Slash Commands

```text
/refresh 20m
/refresh-now
/agent gpt
/agent claude
/scheduler on
/scheduler off
/clear-crons
/add owner/repo
/add repo-name
/add-detected
/remove owner/repo
/sort date
/sort repo
/sort title
/sort created
/repos
```

The command palette captures keyboard input while it is open. Type to filter,
use `Up/Down` to highlight a command, press `Tab` to autocomplete the selected
command, and press `Enter` to execute it.

## Scheduling Formats

Select an issue and press `Enter`.

- `n`: start now with the current agent.
- `s`: schedule the default one-shot run for four hours from now.
- `c`: enter a custom schedule.

Examples:

```text
4h              one-shot, four hours from now
30m             one-shot, thirty minutes from now
90s             one-shot, roughly ninety seconds from now
1d              one-shot, one day from now
daily 09:00     recurring every day at 09:00
hourly          recurring every hour at minute 00
hourly :15      recurring every hour at minute 15
*/20 * * * *    raw five-field cron expression
```

Cron has minute-level granularity. Second-based inputs are accepted, but values
under a minute are rounded up.

## Data And Logs

SuperQueue stores local state in standard user directories:

```text
~/.config/superqueue/config.json
~/.local/share/superqueue/issues.json
~/.local/share/superqueue/jobs/
~/.local/share/superqueue/logs/
```

Cron entries created by SuperQueue are tagged with `# SUPERQUEUE:<job_id>`.
The `/clear-crons` command lists only SuperQueue-owned cron entries and deletes
only the highlighted entry.

## Safety Notes

- SuperQueue runs `git fetch --all --prune` for configured local clones, but it
  does not merge, checkout, reset, or overwrite worktrees.
- Scheduled jobs run local agent CLIs with the prompt generated from the GitHub
  issue. Review your agent CLI configuration before scheduling unattended work.
- GitHub Project statuses are shown only when the GitHub CLI token can read
  project item metadata.

## License

SuperQueue is released under the MIT License. See [LICENSE](LICENSE).

