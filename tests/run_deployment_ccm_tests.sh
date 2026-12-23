#!/bin/bash
# ==============================================================================
# Run the CCM live deployment suite (ES topologies plus guest-package UFs)
# ==============================================================================
# Composes tests/deployment topologies with providers/ccm.yml, then:
#   spa validate / spa deploy --yes / spa run verification/... / spa destroy --yes
#
# This script does not create CCM resources by itself; pytest live steps do.
# Default -n is the suite topology count (one worker per topology).
# Pass -n 1 for serial (debug / quota).
#
# Usage:
#   ./run_deployment_ccm_tests.sh                      # -n <topology count> --dist=loadgroup
#   ./run_deployment_ccm_tests.sh -k single_node_es    # one topology
#   ./run_deployment_ccm_tests.sh -n 1                 # serial
#   ./run_deployment_ccm_tests.sh -s                   # show spa stdout
# ==============================================================================

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

echo -e "${GREEN}=== Splunk Platform Automator - CCM deployment suite ===${NC}"

if [[ -z "${CCM_TOKEN:-}" ]]; then
    echo -e "${YELLOW}WARNING: CCM_TOKEN is not set.${NC}"
    echo "Set CCM_TOKEN before running CCM live tests."
fi

source "$SCRIPT_DIR/run_deployment_common.sh"
# Pass -- so pytest -k args are not inherited as pip package specs.
source "$SCRIPT_DIR/run_venv.sh" --

parse_worker_args "$@"
PYTEST_ARGS=("$@")
apply_suite_worker_defaults ccm
apply_suite_output_defaults

echo -e "${GREEN}Running CCM suite...${NC}"
SPA_TEST_SUITE=ccm pytest -m aws tests/test_deployment.py --deployment-suite ccm "${PYTEST_ARGS[@]}"

echo -e "${GREEN}=== CCM deployment suite complete ===${NC}"
