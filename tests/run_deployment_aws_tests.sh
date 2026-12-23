#!/bin/bash
# ==============================================================================
# Run the AWS live deployment suite
# ==============================================================================
# Composes tests/deployment topologies with providers/aws.yml, then:
#   spa validate / spa deploy --yes / spa run verification/... / spa destroy --yes
#
# Default -n is the suite topology count (one worker per topology).
# Pass -n 1 for serial.
#
# Usage:
#   ./run_deployment_aws_tests.sh                 # -n <topology count> --dist=loadgroup
#   ./run_deployment_aws_tests.sh -k single_node_itsi  # one topology
#   ./run_deployment_aws_tests.sh -n 1            # serial
#   ./run_deployment_aws_tests.sh -s              # show spa stdout
# ==============================================================================

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

echo -e "${GREEN}=== Splunk Platform Automator - AWS deployment suite ===${NC}"

if [[ -z "$AWS_ACCESS_KEY_ID" ]] || [[ -z "$AWS_SECRET_ACCESS_KEY" ]]; then
    echo -e "${YELLOW}WARNING: AWS credentials not found in environment.${NC}"
    echo "Set AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY before running tests."
fi

source "$SCRIPT_DIR/run_deployment_common.sh"
# Pass -- so pytest -k args are not inherited as pip package specs.
source "$SCRIPT_DIR/run_venv.sh" --

parse_worker_args "$@"
PYTEST_ARGS=("$@")
apply_suite_worker_defaults aws
apply_suite_output_defaults

echo -e "${GREEN}Running AWS suite...${NC}"
set +e
SPA_TEST_SUITE=aws pytest -m aws tests/test_deployment.py --deployment-suite aws "${PYTEST_ARGS[@]}"
rc=$?
set -e
if [[ "$rc" -ne 0 ]]; then
    sweep_live_aws_test_instances
fi
echo -e "${GREEN}=== AWS deployment suite complete ===${NC}"
exit "$rc"
