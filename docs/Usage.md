# SuperQueue Usage

SuperQueue is a terminal issue queue for people who want GitHub issues to turn
into scheduled agent work without opening a browser.

## First Run

1. Install and authenticate the GitHub CLI.
2. Launch `SuperQueue` or one of the short aliases.
3. Press `/` and choose `/add repo-name`.
4. Pick repositories from the logged-in GitHub account.
5. Press `r` or run `/refresh-now` to fetch issues.

Fresh installs start with no visible repositories. This avoids surprising users
by scanning local clones and showing private project work before they choose it.

## Scheduling

Select an issue and press `Enter`.

- `n`: start now with the selected agent.
- `s`: schedule the default one-shot run for four hours from now.
- `c`: type a custom schedule.

Supported custom schedule examples:

```text
4h
30m
90s
1d
daily 09:00
hourly
hourly :15
*/20 * * * *
```

Cron has minute-level granularity, so second-based inputs are rounded up when
needed.

## Agents

SuperQueue currently supports:

- GPT/Codex through `gpt` when available, otherwise `codex exec`.
- Claude Code through `claude`.

Press `a`, or use `/agent gpt` and `/agent claude`, to switch the target agent.

## Data Locations

SuperQueue stores user data outside the repo:

- Config: `~/.config/superqueue/config.json`
- Cache and jobs: `~/.local/share/superqueue/`
- Logs: `~/.local/share/superqueue/logs/`

