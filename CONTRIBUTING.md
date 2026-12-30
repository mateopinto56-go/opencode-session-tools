# Contributing

Thanks for your interest in improving opencode-session-tools. Small, focused changes are the easiest to review and merge.

## Requirements

- Python 3.8 or newer (CI uses 3.8 and 3.12)
- Bash

## Setup

```bash
git clone https://github.com/mateopinto56-go/opencode-session-tools.git
cd opencode-session-tools
```

## Running the tests

```bash
bash tests/run.sh
```

The same command runs in CI on every pull request. Please make sure it passes before you open one.

## Finding something to work on

If you want to take an open issue, leave a comment there first, so nobody duplicates work. For anything else, open an issue with your idea.

## Pull requests

1. Create a branch from `main`.
2. Keep each pull request to one change, and add or update a test when behaviour changes.
3. Write a short description of what changed and why, and link the issue (`Closes #12`).
4. Make sure the tests pass locally.

Bug reports are welcome too. Please include the command you ran, what you expected and what happened.
