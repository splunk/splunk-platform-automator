#!/bin/bash
# Shared helpers for live deployment runners (AWS, CCM, umbrella).
# Source after SCRIPT_DIR is set. suite_topology_count needs PyYAML (after run_venv.sh).

_DEPLOYMENT_COMMON_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
YELLOW="${YELLOW:-\033[1;33m}"
NC="${NC:-\033[0m}"

HAS_PARALLEL=false
HAS_DIST=false
WORKER_COUNT=""
SERIAL=false
DISABLE_XDIST=false

suite_topology_count() {
    local suite_id="$1"
    local suite_file="${_DEPLOYMENT_COMMON_DIR}/deployment/suites/${suite_id}.yml"
    local count
    count="$(
        python3 -c "
import sys, yaml
from pathlib import Path
data = yaml.safe_load(Path(sys.argv[1]).read_text()) or {}
print(len(data.get('topologies') or []))
" "$suite_file"
    )"
    if [[ -z "$count" || "$count" -lt 1 ]]; then
        count=1
    fi
    printf '%s\n' "$count"
}

parse_worker_args() {
    HAS_PARALLEL=false
    HAS_DIST=false
    WORKER_COUNT=""
    SERIAL=false
    DISABLE_XDIST=false
    local args=("$@")
    local i=0
    local n=${#args[@]}
    local arg next
    while [[ $i -lt $n ]]; do
        arg="${args[$i]}"
        next="${args[$((i + 1))]:-}"
        if [[ "$arg" == "-n" ]]; then
            HAS_PARALLEL=true
            WORKER_COUNT="$next"
            i=$((i + 1))
        elif [[ "$arg" =~ ^-n(.+)$ ]]; then
            HAS_PARALLEL=true
            WORKER_COUNT="${BASH_REMATCH[1]}"
        elif [[ "$arg" == "--numprocesses" ]]; then
            HAS_PARALLEL=true
            WORKER_COUNT="$next"
            i=$((i + 1))
        elif [[ "$arg" == --numprocesses=* ]]; then
            HAS_PARALLEL=true
            WORKER_COUNT="${arg#--numprocesses=}"
        elif [[ "$arg" == "-p" && "$next" == "no:xdist" ]]; then
            HAS_PARALLEL=true
            DISABLE_XDIST=true
            SERIAL=true
            WORKER_COUNT="1"
            i=$((i + 1))
        elif [[ "$arg" == "--dist" || "$arg" == --dist=* ]]; then
            HAS_DIST=true
        fi
        i=$((i + 1))
    done
    if [[ "$WORKER_COUNT" == "0" || "$WORKER_COUNT" == "1" ]]; then
        SERIAL=true
    fi
}

apply_suite_worker_defaults() {
    local suite_id="$1"
    if [[ "$DISABLE_XDIST" == true ]]; then
        return 0
    fi
    if [[ "$HAS_PARALLEL" == false ]]; then
        local topo_count
        topo_count="$(suite_topology_count "$suite_id")"
        PYTEST_ARGS+=("-n" "$topo_count")
        echo -e "${YELLOW}Default parallel: -n ${topo_count} (one worker per topology)${NC}"
    fi
    if [[ "$HAS_DIST" == false ]]; then
        if [[ " ${PYTEST_ARGS[*]} " != *" --dist=loadgroup "* ]] && [[ " ${PYTEST_ARGS[*]} " != *" --dist loadgroup "* ]]; then
            PYTEST_ARGS+=("--dist=loadgroup")
            echo -e "${YELLOW}Parallel mode: each topology stays on one worker (loadgroup)${NC}"
        fi
    fi
}

apply_suite_output_defaults() {
    # Piped umbrella tee is not a TTY; without this, pytest buffers the session
    # summary and SIGINT leaves tests/.deployment_logs/*.log as progress chars only.
    export PYTHONUNBUFFERED=1
    local joined=" ${PYTEST_ARGS[*]} "
    local has_verbosity=false
    local arg
    for arg in "${PYTEST_ARGS[@]}"; do
        case "$arg" in
            -q|--quiet|-v|--verbose|-vv*)
                has_verbosity=true
                break
                ;;
        esac
    done
    if [[ "$has_verbosity" == false ]]; then
        PYTEST_ARGS+=("-v")
        echo -e "${YELLOW}Default live output: -v (node ids as tests finish)${NC}"
    fi
    if [[ "$joined" != *" --tb="* && "$joined" != *" --tb "* ]]; then
        PYTEST_ARGS+=("--tb=short")
    fi
}

sweep_live_aws_test_instances() {
    local py="${_DEPLOYMENT_COMMON_DIR}/.venv/bin/python"
    if [[ ! -x "$py" ]]; then
        py=python3
    fi
    PYTHONPATH="${_DEPLOYMENT_COMMON_DIR}${PYTHONPATH:+:$PYTHONPATH}" \
        "$py" -c "from conftest import terminate_live_aws_test_instances as t; n=t(); print('[TEARDOWN] AWS tag sweep terminated %s instance(s)' % n)"
}

prefix_suite_lines() {
    local prefix="$1"
    python3 -c '
import sys
prefix = sys.argv[1]
for line in sys.stdin:
    sys.stdout.write(prefix + line)
    sys.stdout.flush()
' "$prefix"
}
