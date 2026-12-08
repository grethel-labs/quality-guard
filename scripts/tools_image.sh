#!/bin/sh
# Build the tools image, or run the tests that need it.
#   scripts/tools_image.sh build
#   scripts/tools_image.sh test [pytest arguments]
#   scripts/tools_image.sh scan CHECKOUT HOUSE_RULES [scan arguments]
set -eu

root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
engine=${CONTAINER_ENGINE:-podman}
image=${TOOLS_IMAGE:-localhost/quality-guard-tools:dev}

case ${1:-} in
    build)
        if [ "$engine" = podman ]; then
            exec podman --cgroup-manager=cgroupfs build -t "$image" \
                -f "$root/container/tools/Containerfile" "$root"
        fi
        exec "$engine" build -t "$image" -f "$root/container/tools/Containerfile" "$root"
        ;;
    test)
        shift
        # The checkout is read-only; the environment for the tests is built inside.
        limits=
        [ "$engine" = podman ] && limits=--cgroups=disabled
        exec "$engine" run --rm $limits \
            -v "$root:/src:ro" -w /src \
            -e UV_PROJECT_ENVIRONMENT=/tmp/venv -e UV_CACHE_DIR=/tmp/uv-cache \
            -e PYTHONDONTWRITEBYTECODE=1 \
            "$image" sh -c '
                python -m venv /tmp/uv && /tmp/uv/bin/pip install -q uv==0.13.10 &&
                /tmp/uv/bin/uv sync --locked -q &&
                exec /tmp/venv/bin/pytest -p no:cacheprovider -m tools "$@"' sh "$@"
        ;;
    scan)
        [ $# -ge 3 ] || { echo "usage: $0 scan CHECKOUT HOUSE_RULES [arguments]" >&2; exit 2; }
        checkout=$(CDPATH='' cd -- "$2" && pwd)
        house=$(CDPATH='' cd -- "$3" && pwd)
        shift 3
        limits=
        [ "$engine" = podman ] && limits=--cgroups=disabled
        volume=quality-guard-venv
        # Install quality-guard once with network access; the scan itself gets none.
        "$engine" run --rm $limits --user 0 \
            -v "$root:/src:ro" -v "$volume:/venv" -w /src \
            -e UV_PROJECT_ENVIRONMENT=/venv/env -e UV_CACHE_DIR=/tmp/uv-cache \
            "$image" sh -c '
                python -m venv /tmp/uv && /tmp/uv/bin/pip install -q uv==0.13.10 &&
                /tmp/uv/bin/uv sync --locked --no-dev --no-editable --reinstall-package quality-guard -q'
        exec "$engine" run --rm $limits --network=none \
            -v "$checkout:/work:ro" -v "$house:/house:ro" -v "$volume:/venv:ro" \
            -e GIT_CONFIG_COUNT=1 -e GIT_CONFIG_KEY_0=safe.directory -e GIT_CONFIG_VALUE_0=/work \
            -e PYTHONDONTWRITEBYTECODE=1 \
            "$image" /venv/env/bin/quality-guard scan /work --house /house "$@"
        ;;
    *)
        echo "usage: $0 build|test|scan" >&2
        exit 2
        ;;
esac
