#!/bin/bash
# ==============================================================================
# Run the VirtualBox live deployment suite (required_packages only)
# ==============================================================================
# Composes tests/deployment topologies with providers/virtualbox.yml, then:
#   spa validate / spa deploy --yes / spa run verification/... / spa destroy --yes
#
# This script does not create VirtualBox VMs by itself; pytest live steps do.
# Default -n is the suite topology count (one worker per topology).
# Pass -n 1 for serial.
# The umbrella skips this suite unless SPA_DEPLOYMENT_VBOX=1.
#
# Usage:
#   ./run_deployment_vbox_tests.sh                      # -n <topology count> --dist=loadgroup
#   ./run_deployment_vbox_tests.sh -k required_packages # one topology
#   ./run_deployment_vbox_tests.sh -n 1                 # serial
#   ./run_deployment_vbox_tests.sh -s                   # show spa stdout
# ==============================================================================

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

echo -e "${GREEN}=== Splunk Platform Automator - VirtualBox deployment suite ===${NC}"

if [[ "${SPA_DEPLOYMENT_VBOX:-}" != "1" ]]; then
    echo -e "${YELLOW}NOTE: SPA_DEPLOYMENT_VBOX is not 1; this dedicated runner still runs the suite.${NC}"
fi

source "$SCRIPT_DIR/run_deployment_common.sh"
# Pass -- so pytest -k args are not inherited as pip package specs.
source "$SCRIPT_DIR/run_venv.sh" --

parse_worker_args "$@"
PYTEST_ARGS=("$@")
apply_suite_worker_defaults virtualbox

echo -e "${GREEN}Running VirtualBox suite...${NC}"
SPA_TEST_SUITE=virtualbox pytest -m aws tests/test_deployment.py --deployment-suite virtualbox "${PYTEST_ARGS[@]}"

echo -e "${GREEN}=== VirtualBox deployment suite complete ===${NC}"
