# XentinelOps

Phase 00 establishes the local development environment and records the CPU smoke test for Ollama.

From the repository root, run the bootstrap with Make, Bash, Git, and Python 3 with virtual environment support available.

```bash
make bootstrap
make check
source .venv/bin/activate
```

The bootstrap reuses an existing Python environment or creates one with `python3 -m venv`. It checks for optional project tools under `.tools` and on your existing `PATH`. Use `make check` to validate the script and inspect the environment without creating it.

See the [Phase 00 setup and verification guide](docs/phase-00.md) for the observed tool versions and Ollama smoke test.

See [project status](PROJECT_STATUS.md) for readiness and remaining validation, and the [changelog](CHANGELOG.md) for the Phase 00 changes.
