#!/usr/bin/env bash
set -euo pipefail

case "${1:-}" in
  '') ;;
  --check) ;;
  -h|--help)
    printf 'Usage: %s [--check]\n' "$0"
    exit 0
    ;;
  *)
    printf 'Usage: %s [--check]\n' "$0" >&2
    exit 2
    ;;
esac
if (( $# > 1 )); then
  printf 'Usage: %s [--check]\n' "$0" >&2
  exit 2
fi

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
export PATH="$root/.tools/bin:$root/.tools/ollama/bin:$PATH"

required_missing=0
for tool in git python3; do
  if ! command -v "$tool" >/dev/null; then
    printf 'Required command missing: %s\n' "$tool" >&2
    required_missing=1
  fi
done
if (( required_missing )); then
  exit 1
fi

if [[ ! -e "$root/.venv" && ! -L "$root/.venv" && "${1:-}" != --check ]]; then
  if ! python3 -m venv "$root/.venv"; then
    printf 'Virtual environment creation failed. Check Python venv support and inspect %s/.venv before retrying.\n' "$root" >&2
    exit 1
  fi
fi

printf 'Phase 00 tool inventory\n'
git --version
python3 --version
for tool in docker podman kind kubectl helm terraform aws ollama; do
  if path=$(command -v "$tool"); then
    printf '  %-10s %s\n' "$tool" "$path"
  else
    printf '  %-10s %s\n' "$tool" 'unavailable'
  fi
done

if [[ -x "$root/.venv/bin/python" ]] &&
   "$root/.venv/bin/python" -c 'import sys; sys.exit(sys.prefix == sys.base_prefix)' &&
   "$root/.venv/bin/python" -m pip --version >/dev/null; then
  printf 'Virtual environment ready. To activate it in your shell:\n'
  printf '  source %q\n' "$root/.venv/bin/activate"
elif [[ ! -e "$root/.venv" && ! -L "$root/.venv" ]]; then
  printf 'Virtual environment absent. Run the bootstrap without --check to create it.\n'
else
  printf 'Invalid or incomplete virtual environment at %s/.venv. Inspect it before retrying.\n' "$root" >&2
  exit 1
fi
