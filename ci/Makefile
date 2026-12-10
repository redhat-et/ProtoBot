# ProtoBot CI tasks. Run from the repository root:
#
#   make -f ci/Makefile TARGET
#
# The GitHub workflow files bind their jobs to these targets so the
# check logic lives in reviewed ci/ scripts, not inline workflow code.

PYTHON ?= python3

export PROTOBOT_SPLIT_GATE_BASE
export GITHUB_BASE_SHA
export GITHUB_EVENT_NAME
export PR_TITLE
export PR_BODY
export COMMIT_MESSAGES
export GHERKIN_REPORT
export EVIDENCE_REPORT
export GATE_PYTHON
export GATE_PRE_COMMIT
export PROTOBOT_GO_MODULE
export PROFILE
export REF
export DEFAULT_BRANCH
export EVENT_NAME
export BEFORE
export NEEDS_JSON

.PHONY: help classify profile lint validate test evidence rehearse-gate discover go-module aggregate non-closing run-specification run-implementation

help:
	@printf '%s\n' \
	  'ProtoBot CI tasks. Run from the repository root:' \
	  '' \
	  '  make -f ci/Makefile classify            Print changed paths grouped by taxonomy class' \
	  '  make -f ci/Makefile profile             Print the selected check profile' \
	  '  make -f ci/Makefile lint                Run scripts/lint.py over all files' \
	  '  make -f ci/Makefile validate            Run scripts/check_spec_validator.py' \
	  '  make -f ci/Makefile test                Run scripts/run_gherkin_tests.py' \
	  '  make -f ci/Makefile evidence            Run scripts/generate_evidence_report.py' \
	  '  make -f ci/Makefile rehearse-gate       Check the gate invariant, then rehearse the gate' \
	  '  make -f ci/Makefile discover            Discover the Go module matrix' \
	  '  make -f ci/Makefile go-module           Run the shared Go module checks' \
	  '  make -f ci/Makefile aggregate           Evaluate the ci-success aggregate gate' \
	  '  make -f ci/Makefile non-closing         Reject closing issue references in pull-request text' \
	  '  make -f ci/Makefile run-specification   Run lint and validate' \
	  '  make -f ci/Makefile run-implementation  Run lint, validate, and evidence' \
	  '' \
	  'Environment: PROTOBOT_SPLIT_GATE_BASE or GITHUB_BASE_SHA (profile, classify, non-closing);' \
	  'GITHUB_EVENT_NAME, PR_TITLE, PR_BODY, COMMIT_MESSAGES (non-closing);' \
	  'GHERKIN_REPORT (test); EVIDENCE_REPORT (evidence);' \
	  'GATE_PYTHON and GATE_PRE_COMMIT (rehearse-gate);' \
	  'PROTOBOT_GO_MODULE (go-module);' \
	  'PROFILE, REF, DEFAULT_BRANCH, EVENT_NAME, BEFORE, NEEDS_JSON (aggregate).'

classify:
	@$(PYTHON) ci/run.py classify

profile:
	@$(PYTHON) ci/run.py profile

lint:
	@$(PYTHON) ci/run.py lint

validate:
	@$(PYTHON) ci/run.py validate

test:
	@$(PYTHON) ci/run.py test

evidence:
	@$(PYTHON) ci/run.py evidence

rehearse-gate:
	@$(PYTHON) ci/run.py rehearse-gate

discover:
	@$(PYTHON) ci/run.py discover

go-module:
	@$(PYTHON) ci/run.py go-module

aggregate:
	@$(PYTHON) ci/run.py aggregate

non-closing:
	@$(PYTHON) ci/run.py non-closing

run-specification: lint validate

run-implementation: lint validate evidence
