#!/usr/bin/env bash
# Install once with --install, then run the same lint/type/test commands used by CI.
# The one CI step with no local equivalent is the Codecov upload of coverage.xml
# with fail_ci_if_error; this script only produces the file it uploads.
set -euo pipefail
cd "$(dirname "$0")/.."
python_bin="${CI_PYTHON:-$PWD/.venv-ci/bin/python}"
python_version="${CI_PYTHON_VERSION:-3.12}"
if [[ "${1:-}" == --install ]]; then
  UV_PROJECT_ENVIRONMENT=.venv-ci uv sync --locked --only-group build --no-install-workspace --no-install-local --no-build --python "$python_version"
  UV_PROJECT_ENVIRONMENT=.venv-ci uv sync --locked --extra dev --group build --no-build-isolation --python "$python_version"
  uv pip install --python "$python_bin" --require-hashes --only-binary=:all: -r .github/requirements-bandit-1.9.2.txt
  exit 0
fi
if [[ ! -x "$python_bin" ]]; then
  echo 'Run bash scripts/ci.sh --install first, or set CI_PYTHON to a prepared interpreter.' >&2
  exit 1
fi
if [[ "${1:-}" == security ]]; then
  "$python_bin" -m bandit -r . -lll -x ./.git/,./.venv/,./.venv-ci/,./tests/,./release-dist/,./dist/,./build/
  command -v trivy >/dev/null || { echo 'Install Trivy to run the same release dependency/secret scan locally.' >&2; exit 1; }
  trivy fs --scanners vuln,secret,misconfig --severity HIGH,CRITICAL --exit-code 1 --skip-dirs .git,.venv,.venv-ci,release-dist,dist,build .
  exit 0
fi
# A prepared interpreter must be the one .github/workflows/ci.yml tests.
"$python_bin" - "$python_version" <<'PY'
import sys

expected = sys.argv[1].split(".")
if list(map(int, sys.version_info[: len(expected)])) != list(map(int, expected)):
    sys.exit(f"scripts/ci.sh needs Python {sys.argv[1]}, found {sys.version.split()[0]}")
PY
"$python_bin" -m ruff check .
"$python_bin" -m ruff format --check .
"$python_bin" -m mypy .
"$python_bin" scripts/base_image_preflight.py
"$python_bin" -m pytest tests/ .github/workflow-tests/ .github/release-tests/ --cov=. --cov-report=xml --cov-report=term-missing --cov-fail-under=80
