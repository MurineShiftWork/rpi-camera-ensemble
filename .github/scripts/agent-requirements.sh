#!/usr/bin/env bash
# Hashed agent requirements of a release, as the deploy installs them on a Pi.
#   agent-requirements.sh compile WHEEL OUTDIR   one requirements file per TTL library
#   agent-requirements.sh smoke WHEEL REQS...    pinned install into a clean venv
#   agent-requirements.sh aarch64 REQS...        every pin has a wheel for the Pis
# The release publishes the compiled files; CI runs all three on every PR so a
# dependency that cannot be installed on a Pi fails there and not at release.
set -euo pipefail

# The Pis run Raspberry Pi OS on arm64 with CPython 3.11 (bookworm, glibc 2.36).
PI_PYTHON=3.11
PI_PLATFORMS=(manylinux_2_36_aarch64 manylinux2014_aarch64)

compile() {
    local wheel="$1" outdir="$2" version sha extras out
    version="$(basename "$wheel" | cut -d- -f2)"
    sha="$(sha256sum "$wheel" | cut -d' ' -f1)"
    mkdir -p "$outdir"
    # numpy and lgpio come from the Pi's apt packages (picamera2 is built against the
    # system numpy), so they are left out.
    for lib in lgpio pigpio; do
        extras=(--extra agent)
        if [ "$lib" = pigpio ]; then extras+=(--extra pigpio); fi
        out="$outdir/rpi_camera_ensemble-${version}-requirements-${lib}.txt"
        uv pip compile pyproject.toml "${extras[@]}" --universal \
            --python-version "$PI_PYTHON" --generate-hashes \
            --no-emit-package numpy --no-emit-package lgpio \
            --custom-compile-command "rpi-camera-ensemble ${version} release" \
            -o "$out"
        echo "rpi-camera-ensemble==${version} --hash=sha256:${sha}" >> "$out"
    done
    ls -l "$outdir"
}

smoke() {
    local wheel reqs venv tmp
    wheel="$(realpath "$1")"
    shift
    tmp="$(mktemp -d)"
    for reqs in "$@"; do
        venv="$tmp/$(basename "$reqs" .txt)"
        uv venv --seed --python "$PI_PYTHON" "$venv"
        grep -v '^rpi-camera-ensemble==' "$reqs" > "$tmp/deps.txt"
        "$venv/bin/python" -m pip install --require-hashes --no-deps -r "$tmp/deps.txt"
        grep '^rpi-camera-ensemble==' "$reqs" \
            | grep -q "sha256:$(sha256sum "$wheel" | cut -d' ' -f1)"
        "$venv/bin/python" -m pip install --no-deps "$wheel" numpy
        "$venv/bin/rce-agent" --help > /dev/null
        "$venv/bin/python" -c "import rpi_camera_ensemble.agent.agent, fastapi, uvicorn"
    done
    rm -rf "$tmp"
}

aarch64() {
    local reqs tmp platforms=()
    for p in "${PI_PLATFORMS[@]}"; do platforms+=(--platform "$p"); done
    tmp="$(mktemp -d)"
    uv venv --quiet --seed --python "$PI_PYTHON" "$tmp/pip"
    for reqs in "$@"; do
        grep -v '^rpi-camera-ensemble==' "$reqs" > "$tmp/deps.txt"
        "$tmp/pip/bin/python" -m pip download --disable-pip-version-check --quiet \
            --only-binary :all: "${platforms[@]}" --python-version "$PI_PYTHON" \
            --implementation cp --require-hashes --no-deps \
            -r "$tmp/deps.txt" -d "$tmp/wheels"
        echo "$(basename "$reqs"): every pin has an aarch64 wheel"
    done
    rm -rf "$tmp"
}

cmd="${1:?usage: agent-requirements.sh compile|smoke|aarch64 ...}"
shift
case "$cmd" in
    compile | smoke | aarch64) "$cmd" "$@" ;;
    *) echo "unknown command: $cmd" >&2; exit 2 ;;
esac
