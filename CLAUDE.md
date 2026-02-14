# Project Command Center

## Overview
Flask web app that discovers, scans, and tracks all local projects. Runs on **port 5555**.
SQLite database (`command-center.db`), single-page frontend.

## How to Run
```bash
.venv/bin/python server.py
# → http://localhost:5555
```

## Key Files
| File | Purpose |
|---|---|
| `server.py` | Flask API server (all routes) |
| `database.py` | SQLite layer (projects, tasks, domains, pomodoro, stats) |
| `scanner.py` | Project discovery, TODO grep, production/VPS readiness checks |
| `index.html` | Single-page frontend |

## Architecture
- **Scanner** walks `~/Documents/Projects` and `~/Documents/Python/Git` for project dirs
- Auto-detects tech stack from config files (package.json, requirements.txt, etc.)
- Greps source files for `TODO`, `FIXME`, `HACK`, `XXX` markers → creates tasks
- Checks production readiness (README, Dockerfile, secrets, tests, CI/CD)
- Checks VPS readiness (docker-compose, healthchecks, resource limits)
- `SKIP_DIRS` filters `node_modules`, `.venv`, etc. but vendored `site-packages` still leaks through

## Known Issue
Scanner picks up TODO/FIXME/HACK from third-party code in `site-packages`, `lib/`, etc. — inflating task count massively. `SKIP_DIRS` needs `site-packages` and similar patterns added.

## Work Protection
- Suggest `git commit` after completing significant work
- Suggest checkpoint commit before overwriting/modifying files heavily
- Commit after each working change — don't batch

## VPS Deployment
- **IP**: 69.62.79.159
- **Docker projects**: `/opt/docker/[project-name]`
- Check port conflicts before deploying: `lsof -i :<port>`
- Never restart Docker daemon without warning
