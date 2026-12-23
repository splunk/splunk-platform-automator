#!/bin/bash
# ==============================================================================
# Umbrella live deployment runner
# ==============================================================================
# Runs suite files under tests/deployment/suites/. AWS and VirtualBox always;
# CCM only when CCM_TOKEN is set (so AWS-only local runs do not compose CCM
# configs). Warns when AWS credentials or vagrant are missing.
# Default: eligible suites overlap; each suite uses one xdist worker per topology.
# Serial override: -n 1 (suites one after another, one topology at a time).
# AWS-only: ./run_deployment_aws_tests.sh
# CCM-only: ./run_deployment_ccm_tests.sh
# VirtualBox-only: ./run_deployment_vbox_tests.sh
#
# Usage:
#   ./run_deployment_tests.sh
#   ./run_deployment_tests.sh -n 1
#   ./run_deployment_tests.sh -k single_node
#   ./run_deployment_tests.sh -n 2
#   ./run_deployment_tests.sh -s
# ==============================================================================

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

echo -e "${GREEN}=== Splunk Platform Automator - Deployment Tests ===${NC}"

if [[ -z "$AWS_ACCESS_KEY_ID" ]] || [[ -z "$AWS_SECRET_ACCESS_KEY" ]]; then
    echo -e "${YELLOW}WARNING: AWS credentials not found in environment.${NC}"
    echo "Set AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY before running tests."
fi
if [[ -z "${CCM_TOKEN:-}" ]]; then
    echo -e "${YELLOW}WARNING: CCM_TOKEN is not set; skipping the ccm suite.${NC}"
fi
if ! command -v vagrant >/dev/null 2>&1; then
    echo -e "${YELLOW}WARNING: vagrant is not on PATH.${NC}"
    echo "Install Vagrant before running the virtualbox suite."
fi

source "$SCRIPT_DIR/run_deployment_common.sh"
# Pass -- so pytest -k args are not inherited as pip package specs.
source "$SCRIPT_DIR/run_venv.sh" --

shopt -s nullglob
SUITE_FILES=("$SCRIPT_DIR"/deployment/suites/*.yml)
shopt -u nullglob

if [[ ${#SUITE_FILES[@]} -eq 0 ]]; then
    echo "No suite files under tests/deployment/suites/"
    exit 1
fi

parse_worker_args "$@"
USER_ARGS=("$@")

ELIGIBLE_SUITES=()
for suite_file in "${SUITE_FILES[@]}"; do
    suite_id="$(basename "$suite_file" .yml)"
    if [[ "$suite_id" == "ccm" && -z "${CCM_TOKEN:-}" ]]; then
        echo -e "${YELLOW}Skipping ccm suite: CCM_TOKEN is not set${NC}"
        continue
    fi
    ELIGIBLE_SUITES+=("$suite_id")
done

if [[ ${#ELIGIBLE_SUITES[@]} -eq 0 ]]; then
    echo "No eligible live suites to run"
    exit 1
fi

run_suite_pytest() {
    local suite_id="$1"
    local logfile="${2:-}"
    local PYTEST_ARGS=("${USER_ARGS[@]}")
    apply_suite_worker_defaults "$suite_id"
    apply_suite_output_defaults
    echo -e "${GREEN}--- suite: ${suite_id} ---${NC}"
    if [[ -n "$logfile" ]]; then
        SPA_TEST_SUITE="$suite_id" pytest -m aws tests/test_deployment.py \
            --deployment-suite "$suite_id" "${PYTEST_ARGS[@]}" \
            > >(tee "$logfile" | prefix_suite_lines "[${suite_id}] ") 2>&1
    else
        SPA_TEST_SUITE="$suite_id" pytest -m aws tests/test_deployment.py \
            --deployment-suite "$suite_id" "${PYTEST_ARGS[@]}"
    fi
}

if [[ "$SERIAL" == true ]]; then
    for suite_id in "${ELIGIBLE_SUITES[@]}"; do
        run_suite_pytest "$suite_id"
    done
    echo -e "${GREEN}=== Deployment tests complete ===${NC}"
    exit 0
fi

LOG_DIR="$SCRIPT_DIR/.deployment_logs"
mkdir -p "$LOG_DIR"
RUN_STAMP="$(date +%Y%m%dT%H%M%S)"
PIDS=()
SUITE_FOR_PID=()
LOG_FOR_PID=()

echo -e "${YELLOW}Overlapping suites; logs:${NC}"
for suite_id in "${ELIGIBLE_SUITES[@]}"; do
    logfile="${LOG_DIR}/${suite_id}_${RUN_STAMP}.log"
    echo "  [${suite_id}] $logfile"
done

on_signal() {
    local sig="$1"
    local pid
    for pid in "${PIDS[@]}"; do
        kill -s "$sig" "$pid" 2>/dev/null || true
    done
}
trap 'on_signal INT' INT
trap 'on_signal TERM' TERM

for suite_id in "${ELIGIBLE_SUITES[@]}"; do
    logfile="${LOG_DIR}/${suite_id}_${RUN_STAMP}.log"
    PYTEST_ARGS=("${USER_ARGS[@]}")
    apply_suite_worker_defaults "$suite_id"
    apply_suite_output_defaults
    echo -e "${GREEN}--- suite: ${suite_id} ---${NC}"
    SPA_TEST_SUITE="$suite_id" pytest -m aws tests/test_deployment.py \
        --deployment-suite "$suite_id" "${PYTEST_ARGS[@]}" \
        > >(tee "$logfile" | prefix_suite_lines "[${suite_id}] ") 2>&1 &
    PIDS+=("$!")
    SUITE_FOR_PID+=("$suite_id")
    LOG_FOR_PID+=("$logfile")
done

OVERALL=0
echo -e "${GREEN}=== Deployment suite results ===${NC}"
for i in "${!PIDS[@]}"; do
    pid="${PIDS[$i]}"
    suite_id="${SUITE_FOR_PID[$i]}"
    logfile="${LOG_FOR_PID[$i]}"
    rc=0
    wait "$pid" || rc=$?
    if [[ "$rc" -eq 0 ]]; then
        echo -e "${GREEN}suite ${suite_id}: pass${NC}"
        rm -f "$logfile"
    else
        echo -e "${YELLOW}suite ${suite_id}: fail (log: ${logfile})${NC}"
        OVERALL=1
        if [[ "$suite_id" == "aws" ]]; then
            sweep_live_aws_test_instances
        fi
    fi
done

trap - INT TERM
echo -e "${GREEN}=== Deployment tests complete ===${NC}"
exit "$OVERALL"
