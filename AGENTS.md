# Repository Guide for Agents

## Layout

- `src/antigravity-remote-control/` — Primary devcontainer feature (`devcontainer-feature.json`, `install.sh`).
  - `src/antigravity-remote-control/plugins/<name>/` — Bundled Antigravity plugins (`engineering-memory/`, `mesh/`). Note that plugins live here, **not** at a top-level `plugins/` directory.
  - `src/antigravity-remote-control/devcontainer-feature.json` — Feature metadata, options schema, and semantic version.
- `src/antigravity/` — Base Antigravity language server feature (`devcontainer-feature.json`, `install.sh`).
- `bin/` — Operator and diagnostic CLI utilities (`agy-auth`, `verify-workspace-persistence`).
- `test/` — Feature test suites:
  - `test/antigravity-remote-control/test_*.py` — Python stdlib `unittest` suites.
  - `test/antigravity-remote-control/test.sh` and `test/antigravity/test.sh` — Devcontainer feature verification shell scripts.

## CI & Local Validation

- **No `.github/workflows/` directory exists** in this repository. Always run local validation before committing or opening a PR.
- Run the Python unit tests (`unittest` from stdlib):

  ```bash
  python3 -m unittest discover -s test/antigravity-remote-control -p "test_*.py" -v
  ```

- Validate shell script syntax:

  ```bash
  bash -n src/antigravity-remote-control/install.sh test/antigravity-remote-control/test.sh src/antigravity/install.sh test/antigravity/test.sh
  ```

## Publishing

Feature updates are published to the Zot OCI registry (`registry.k8s.mrv.thebends.org`) using `@devcontainers/cli`; see [README.md](README.md) for the exact command.
