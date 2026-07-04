# Contributing

SuperQueue is intentionally small and terminal-first. Keep changes boring,
portable, and easy to inspect.

## Development Setup

```bash
git clone https://github.com/Denchyaknow/SuperQueue.git
cd SuperQueue
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
python -m pytest
```

## Expectations

- Keep the UI usable in a standard terminal.
- Do not silently mutate Git worktrees beyond `git fetch`.
- Keep GitHub API calls coarse-grained; avoid one network call per visible row.
- Add focused tests for parsing, formatting, and scheduler behavior when practical.
- Prefer clear status messages over hidden background behavior.

