# Predator Grid

A brutalist, zero-bloat, local-first intelligence pipeline for physical commodity arbitrage.

## Requirements
- `uv`
- `fabric` CLI configured and in PATH
- Supported tmpfs configuration

## Run Parameters
```bash
export BROWSER_PROFILE_PATH="/path/to/brave/profile"
export LOGSEQ_GRAPH_PATH="/path/to/logseq/graph"
# Optional: PREDATOR_DB_PATH="/dev/shm/predator_grid.db"

uv run main.py
```
