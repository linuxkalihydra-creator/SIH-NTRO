#!/usr/bin/env bash
# Start the Bitcoin Investigation Platform (API + dashboard) on this machine.
#
#   bash run.sh              start on http://127.0.0.1:8000
#   bash run.sh --demo       analyse the bundled synthetic capture first, so the dashboard opens on results
#   bash run.sh --neo4j      also start the optional Neo4j graph database with Docker Compose
#   HOST=0.0.0.0 PORT=9000 bash run.sh
#
# Nothing here needs the internet once the dependencies are installed (see README, "Going offline").
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-8000}"
UV_VERSION=0.14.0                # fetched only when this machine has no suitable Python, see private_python
DEMO=0
NEO4J=0
for argument in "$@"; do
  case "$argument" in
    --demo) DEMO=1 ;;
    --neo4j) NEO4J=1 ;;
    -h|--help) sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $argument (try --help)" >&2; exit 2 ;;
  esac
done

say() { printf '\033[1m==>\033[0m %s\n' "$*"; }

# The first Python that is new enough: PYTHON when it is set, else python3, else a newer one installed next to it.
PYTHON_BIN="${PYTHON:-python3}"
suitable() { "$1" -c 'import sys; sys.exit(sys.version_info < (3, 12))' >/dev/null 2>&1; }
if [ -z "${PYTHON:-}" ]; then
  for candidate in python3 python3.12 python3.13 python3.14; do
    if suitable "$candidate"; then PYTHON_BIN="$candidate"; break; fi
  done
fi
need_python() {
  suitable "$PYTHON_BIN" || { echo "Python 3.12 or newer is required${1:-} (found: $("$PYTHON_BIN" --version 2>&1 || echo none))." >&2; exit 1; }
}

# An environment counts only when it is complete: an interrupted installation leaves a Python without the packages.
complete() {
  "$@" -c 'import sys; from importlib.util import find_spec
names = ("dotenv", "fastapi", "geoip2", "neo4j", "pandas", "python_multipart", "sklearn", "uvicorn")
sys.exit(sys.version_info < (3, 12) or any(find_spec(name) is None for name in names))' >/dev/null 2>&1
}

not_installed() {
  echo "The dependencies could not be installed, see above. Start again once the connection is back, or use the offline bundle (README, \"Going offline\")." >&2
  exit 1
}

room() {  # said before the installation: a full disk otherwise shows up later as an error that is hard to read
  local free; free="$(df -Pm . | awk 'NR == 2 {print $4}')"
  [ "$free" -ge 800 ] || echo "Warning: only $free MB are free here. The first start needs about 800 MB and may fail." >&2
}

download() {  # address, file: with whatever this machine has
  if command -v curl >/dev/null 2>&1; then curl -fsSL --retry 3 -o "$2" "$1"
  elif command -v wget >/dev/null 2>&1; then wget -q -O "$2" "$1"
  elif command -v python3 >/dev/null 2>&1; then python3 -c 'import sys, urllib.request; urllib.request.urlretrieve(*sys.argv[1:])' "$1" "$2"
  else echo "curl or wget is needed for the first start." >&2; return 1; fi
}

# For a machine whose Python is too old, missing, or without the venv module (Ubuntu 22.04, Debian 12, RHEL 9 ...): uv and
# a Python of its own, both inside ./.tools. No sudo, and nothing outside this folder changes. The archive is checked
# against the checksum of its release.
private_python() {
  local target sum archive
  case "$(uname -m)" in
    x86_64)        target=x86_64;  sum=faea6f7a44be208b108a0356a889cad02491e558920276c8622cf8c9d2caca08 ;;
    aarch64|arm64) target=aarch64; sum=b2e6fd5c9810c7a510850c23d53b673c46c38cbdf88c20c20a4e2f2fcc6c699c ;;
    *) echo "No ready-made Python for $(uname -m). Install Python 3.12 or newer with its venv module." >&2; return 1 ;;
  esac
  target="uv-$target-unknown-linux-musl"     # the static build: runs with any C library
  if [ ! -x .tools/uv ]; then
    say "The Python of this machine is missing, too old or incomplete: fetching a private one into ./.tools (once, no sudo)"
    mkdir -p .tools
    archive=".tools/$target.tar.gz"
    download "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/$target.tar.gz" "$archive" || return 1
    echo "$sum  $archive" | sha256sum -c - >/dev/null || { echo "The download of uv is damaged." >&2; rm -f "$archive"; return 1; }
    tar -xzf "$archive" -C .tools && mv ".tools/$target/uv" .tools/uv || return 1
    rm -rf "$archive" ".tools/$target"
  fi
  rm -rf .venv
  UV_PYTHON_INSTALL_DIR="$ROOT/.tools/python" UV_CACHE_DIR="$ROOT/.tools/cache" UV_PYTHON_PREFERENCE=only-managed \
    .tools/uv sync --no-dev --no-install-project --python 3.12 || return 1
  rm -rf .tools/cache
}

# Said now, and not after the demo has been analysed.
if timeout 2 bash -c 'exec 3<>"/dev/tcp/$0/$1"' "$HOST" "$PORT" 2>/dev/null; then
  echo "Port $PORT is in use. If that is the platform, open http://$HOST:$PORT/. Otherwise take another port: PORT=8001 bash run.sh" >&2
  exit 1
fi

# 1. Python environment. In order: an environment from an earlier run; uv with the lock file; python3 -m venv
#    with pip (from ./wheelhouse when it exists, so no network); on a machine without the venv module, a plain
#    install next to the code using the pip wheel that the offline bundle carries; and without a suitable Python
#    a private one.
DEPS_PATH="$ROOT/.deps${PYTHONPATH:+:$PYTHONPATH}"
if complete .venv/bin/python; then
  PY=(.venv/bin/python)
elif [ -d .deps ] && complete env "PYTHONPATH=$DEPS_PATH" "$PYTHON_BIN"; then
  PY=(env "PYTHONPATH=$DEPS_PATH" "$PYTHON_BIN")
elif command -v uv >/dev/null 2>&1 && [ ! -d wheelhouse ]; then
  room
  say "Creating .venv with uv (locked dependencies)"
  uv sync --no-dev --no-install-project || not_installed
  PY=(.venv/bin/python)
elif [ -d wheelhouse ]; then
  need_python ", of the version that the offline bundle was built with"
  room
  if "$PYTHON_BIN" -m venv .venv >/dev/null 2>&1; then
    say "Installing dependencies into .venv from ./wheelhouse (no network)"
    .venv/bin/python -m pip install --quiet --no-index --find-links wheelhouse -r requirements.txt || not_installed
    PY=(.venv/bin/python)
  else
    rm -rf .venv
    say "This Python has no venv module: installing dependencies into ./.deps with the bundled pip (no network)"
    "$PYTHON_BIN" "$(ls wheelhouse/pip-*.whl | head -n 1)/pip" install --quiet --no-index --find-links wheelhouse --target .deps -r requirements.txt || not_installed
    PY=(env "PYTHONPATH=$DEPS_PATH" "$PYTHON_BIN")
  fi
else
  [ -z "${PYTHON:-}" ] || need_python     # chosen by hand: say that it does not fit instead of taking another
  room
  if suitable "$PYTHON_BIN" && "$PYTHON_BIN" -m venv --clear .venv >/dev/null 2>&1; then
    say "Installing dependencies into .venv from PyPI"
    # Wheels only: compiling numpy or scipy needs compilers and an hour. A Python too new for the wheels gets the private one.
    .venv/bin/python -m pip install --quiet --disable-pip-version-check --only-binary=:all: -r requirements.txt || private_python || not_installed
  else
    private_python || not_installed
  fi
  PY=(.venv/bin/python)
fi

# 2. Configuration.
[ -f .env ] || { cp .env.example .env; say "Created .env from .env.example"; }

# 3. Dashboard: a committed/bundled build is used as is; otherwise build it when Node.js is available.
if [ ! -f frontend/dist/index.html ]; then
  if command -v npm >/dev/null 2>&1; then
    say "Building the dashboard (one-time)"
    (cd frontend && { [ -d node_modules ] || npm ci --no-audit --no-fund; } && npm run build)
  else
    say "frontend/dist is missing and Node.js is not installed: starting the API only (see README)"
  fi
fi

# 4. GeoIP: the DB-IP Lite databases ship with the project (data/geoip/*.mmdb.xz) and are read in place.
if ! compgen -G 'data/geoip/*.mmdb*' >/dev/null; then
  say "No GeoIP database in data/geoip/: country/ASN will come from the dataset's own columns."
fi

# 5. Optional Neo4j.
if [ "$NEO4J" -eq 1 ]; then
  if command -v docker >/dev/null 2>&1; then
    say "Starting Neo4j (docker compose)"
    docker compose up -d neo4j
  else
    say "Docker is not installed: continuing without Neo4j (the link graph is served from the stored analysis)"
  fi
fi

# 6. Optional demo data.
if [ "$DEMO" -eq 1 ]; then
  say "Analysing the bundled synthetic capture"
  if [ "$NEO4J" -eq 1 ]; then "${PY[@]}" scripts/load_demo.py --neo4j; else "${PY[@]}" scripts/load_demo.py; fi
fi

say "Dashboard:  http://$HOST:$PORT/"
say "API docs:   http://$HOST:$PORT/docs"
exec "${PY[@]}" -m uvicorn backend.api.main:app --host "$HOST" --port "$PORT"
