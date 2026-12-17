// This file drives `.fullsend/scripts/pre-protobot-coordinator.sh` -- the
// coordinator's trusted preflight (Architecture.md, "Appendix C:
// Coordinator execution contract") -- end to end against a real git
// checkout and a hermetic fake `gh` CLI, the same approach
// scripts/test_pre_protobot_coordinator.py already uses at the Python unit
// test layer (its `FAKE_GH` fixture is mirrored here verbatim as
// fakeGHScript so both layers dispatch identically on request path). These
// steps exercise the real production script, not a reimplementation, to
// demonstrate REQ-COORD-00001, REQ-COORD-00002, REQ-COORD-00003,
// REQ-COORD-00007, and REQ-COORD-00029.
package steps

import (
	"archive/zip"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"

	"github.com/cucumber/godog"
)

const preflightScriptRelPath = ".fullsend/scripts/pre-protobot-coordinator.sh"

// preflightScriptDependencies are the sibling scripts
// pre-protobot-coordinator.sh invokes or that its invoked modules import at
// module load time (mirrors scripts/test_pre_protobot_coordinator.py's
// COVERS tuple); all must be present in the fixture's scripts/ directory
// for the real script to run end to end.
var preflightScriptDependencies = []string{
	"verify_harness_digest.py",
	"verify_evidence_artifact.py",
	"verify_source_exclusions.py",
	"verify_source_requirements.py",
	"validate_coordinator_proposal.py",
	"coordinator_admission.py",
	"coordinator_mutations.py",
	"parse_managed_issue_scope.py",
}

// fakeGHScript mirrors scripts/test_pre_protobot_coordinator.py's FAKE_GH
// fixture verbatim: a hermetic `gh` stub that dispatches on the request
// path and serves canned responses from FAKE_GH_*_FILE environment
// variables, so both the Python unit tests and these Gherkin scenarios
// drive the same real pre-script against identical fixture shapes.
const fakeGHScript = `#!/usr/bin/env bash
set -euo pipefail
search_page=1
search_query=""
if [ -n "${FAKE_GH_LOG:-}" ]; then
  printf '%s\n' "$*" >> "${FAKE_GH_LOG}"
fi
if [ "${1:-}" != "api" ]; then
  echo "fake gh: unsupported subcommand: ${1:-}" >&2
  exit 1
fi
shift
path=""
while [ $# -gt 0 ]; do
  case "$1" in
    -X|--method|-F|--raw-field|--jq|-H|--header)
      shift 2
      ;;
    -f|--field)
      case "${2:-}" in
        page=*) search_page="${2#page=}" ;;
        q=*) search_query="${2#q=}" ;;
      esac
      shift 2
      ;;
    --paginate|--slurp)
      shift
      ;;
    --*)
      shift
      ;;
    *)
      if [ -z "${path}" ]; then
        path="$1"
      fi
      shift
      ;;
  esac
done
case "${path}" in
  search/issues)
    if [ -n "${FAKE_GH_MERGED_PRS_FAIL:-}" ]; then
      echo "fake gh: simulated merged pull request search failure" >&2
      exit 1
    fi
    if [ -f "${FAKE_GH_MERGED_PRS_FILE}" ]; then
      cat "${FAKE_GH_MERGED_PRS_FILE}"
    fi
    ;;
  repos/*/commits/main)
    cat "${FAKE_GH_MAIN_SHA_FILE}"
    ;;
  repos/*/issues/*/comments\?*)
    cat "${FAKE_GH_STATUS_COMMENTS_FILE}"
    ;;
  repos/*/issues/[0-9]*)
    cat "${FAKE_GH_STATUS_ISSUE_FILE}"
    ;;
  repos/*/issues\?*)
    cat "${FAKE_GH_OPEN_ISSUES_FILE}"
    ;;
  repos/*/pulls/comments\?*)
    cat "${FAKE_GH_REVIEW_COMMENTS_FILE}"
    ;;
  repos/*/pulls/comments/[0-9]*)
    if [ ! -s "${FAKE_GH_LINKED_REVIEW_COMMENT_FILE}" ]; then
      exit 1
    fi
    cat "${FAKE_GH_LINKED_REVIEW_COMMENT_FILE}"
    ;;
  repos/*/issues/comments/[0-9]*)
    if [ ! -s "${FAKE_GH_LINKED_ISSUE_COMMENT_FILE}" ]; then
      exit 1
    fi
    cat "${FAKE_GH_LINKED_ISSUE_COMMENT_FILE}"
    ;;
  repos/*/pulls/[0-9]*/reviews/[0-9]*)
    if [ ! -s "${FAKE_GH_LINKED_REVIEW_FILE}" ]; then
      exit 1
    fi
    cat "${FAKE_GH_LINKED_REVIEW_FILE}"
    ;;
  repos/*/collaborators/*/permission)
    cat "${FAKE_GH_COLLABORATOR_PERMISSION_FILE}"
    ;;
  repos/*/pulls\?*)
    cat "${FAKE_GH_OPEN_PRS_FILE}"
    ;;
  repos/*/actions/runs\?*status=in_progress*)
    cat "${FAKE_GH_LIVE_RUNS_FILE}"
    ;;
  repos/*/actions/runs\?*status=queued*)
    cat "${FAKE_GH_QUEUED_RUNS_FILE}"
    ;;
  repos/*/actions/runs\?*)
    cat "${FAKE_GH_LIVE_RUNS_FILE}"
    ;;
  repos/*/actions/workflows/*/runs\?*)
    cat "${FAKE_GH_RUNS_FILE}"
    ;;
  repos/*/actions/runs/*/artifacts)
    cat "${FAKE_GH_ARTIFACTS_FILE}"
    ;;
  repos/*/actions/artifacts/*/zip)
    cat "${FAKE_GH_ARTIFACT_ZIP_FILE}"
    ;;
  *)
    echo "fake gh: unhandled path: ${path}" >&2
    exit 1
    ;;
esac
`

const preflightRepoSlug = "octo/example"
const preflightStatusIssue = "705"

// preflightFixture is a disposable target checkout plus a fake `gh` CLI and
// the default passing fixture files the real pre-script needs to run end
// to end. One is built per scenario by the "Given" step and torn down by
// the registered After hook.
type preflightFixture struct {
	root      string
	target    string
	binDir    string
	fixtures  string
	prescript string
	commitSHA string
}

type preflightRunResult struct {
	stdout, stderr  string
	exitCode        int
	prescriptOutput string
	ghLog           string
	runErr          error
}

type preflightWorldState struct {
	fixture *preflightFixture
	result  preflightRunResult
}

var preflightWorld preflightWorldState

func resetPreflightWorld(ctx context.Context, _ *godog.Scenario) (context.Context, error) {
	preflightWorld = preflightWorldState{}
	return ctx, nil
}

func cleanupPreflightWorld(ctx context.Context, _ *godog.Scenario, err error) (context.Context, error) {
	if preflightWorld.fixture != nil {
		_ = os.RemoveAll(preflightWorld.fixture.root)
		preflightWorld.fixture = nil
	}
	return ctx, err
}

func registerCoordinatorPreflightSteps(ctx *godog.ScenarioContext) {
	ctx.Before(resetPreflightWorld)
	ctx.After(cleanupPreflightWorld)

	ctx.Given(`^a coordinator preflight checkout aligned at its committed commit$`, aPreflightCheckoutAligned)
	ctx.Given(`^a coordinator preflight checkout whose evidence artifact digest does not match the one the GitHub API reports$`, aPreflightCheckoutWithBadArtifactDigest)
	ctx.Given(`^a coordinator preflight checkout that already staged a snapshot and recorded its digest on the status issue$`, aPreflightCheckoutWithRecordedDigest)
	ctx.Given(`^a coordinator preflight checkout with persisted Git credentials, an extraheader, and host credential files$`, aPreflightCheckoutWithPersistedCredentials)
	ctx.Given(`^a coordinator preflight checkout with a harness digest pin that does not match the materialized files$`, aPreflightCheckoutWithMismatchedHarnessDigest)

	ctx.When(`^trusted preflight runs$`, trustedPreflightRuns)
	ctx.When(`^trusted preflight runs with caller GITHUB_SHA "([^"]*)"$`, trustedPreflightRunsWithCallerSHA)
	ctx.When(`^trusted preflight runs again with no state change$`, trustedPreflightRunsAgain)
	ctx.When(`^the GitHub API reports latest main has advanced past the checkout$`, theAPIReportsAdvancedMain)

	ctx.Then(`^preflight exits successfully$`, preflightExitsSuccessfully)
	ctx.Then(`^preflight defers citing a SHA mismatch$`, preflightDefersCitingSHAMismatch)
	ctx.Then(`^preflight defers citing the staged state is unchanged$`, preflightDefersCitingUnchanged)
	ctx.Then(`^preflight fails closed reporting an evidence artifact integrity failure$`, preflightFailsClosedOnArtifactIntegrity)
	ctx.Then(`^preflight fails closed reporting a harness digest mismatch$`, preflightFailsClosedOnHarnessDigestMismatch)
	ctx.Then(`^preflight made no GitHub API call before failing$`, preflightMadeNoGitHubAPICall)
	ctx.Then(`^the staged snapshot carries the verified evidence report$`, theStagedSnapshotCarriesTheEvidenceReport)
	ctx.Then(`^no persisted Git credential remains in the checkout$`, noPersistedGitCredentialRemains)
	ctx.Then(`^the credential-free snapshot is staged$`, theCredentialFreeSnapshotIsStaged)
}

// newPreflightFixture builds a target git checkout carrying the real
// pre-script and its dependencies, a fake `gh` on PATH, and a full set of
// default passing fixtures (mirroring
// scripts/test_pre_protobot_coordinator.py's CoordinatorPreflightTests.setUp),
// so a scenario only needs to override what it specifically varies. Each
// setup phase is a separate helper so this constructor itself does not
// accumulate every phase's branching.
func newPreflightFixture() (*preflightFixture, error) {
	root, err := os.MkdirTemp("", "protobot-gherkin-preflight-")
	if err != nil {
		return nil, fmt.Errorf("steps: creating preflight work dir: %w", err)
	}
	f := &preflightFixture{
		root:      root,
		target:    filepath.Join(root, "target-repo"),
		binDir:    filepath.Join(root, "bin"),
		fixtures:  filepath.Join(root, "fixtures"),
		prescript: filepath.Join(root, "prescript.out"),
	}
	if err := f.scaffold(); err != nil {
		_ = os.RemoveAll(root)
		return nil, err
	}
	if err := f.initGitCheckout(); err != nil {
		_ = os.RemoveAll(root)
		return nil, err
	}
	if err := f.writeDefaultFixtures(); err != nil {
		_ = os.RemoveAll(root)
		return nil, err
	}
	return f, nil
}

// scaffold creates the fixture's directory tree and writes the real
// pre-script, its dependencies, the harness files, the fake `gh` stub, and
// an empty pre-script output file.
func (f *preflightFixture) scaffold() error {
	repoRootDir, err := repoRoot()
	if err != nil {
		return err
	}
	for _, dir := range []string{
		f.target,
		filepath.Join(f.target, ".fullsend", "harness"),
		filepath.Join(f.target, ".fullsend", "scripts"),
		filepath.Join(f.target, "scripts"),
		f.binDir,
		f.fixtures,
	} {
		if err := os.MkdirAll(dir, 0o755); err != nil {
			return fmt.Errorf("steps: creating %s: %w", dir, err)
		}
	}
	if err := f.copyProductionScripts(repoRootDir); err != nil {
		return err
	}
	return f.writeHarnessFiles()
}

// copyProductionScripts copies the real pre-script and every sibling
// module it or its invoked modules import at load time into the fixture.
func (f *preflightFixture) copyProductionScripts(repoRootDir string) error {
	if err := copyFile(
		filepath.Join(repoRootDir, preflightScriptRelPath),
		filepath.Join(f.target, ".fullsend", "scripts", "pre-protobot-coordinator.sh"),
		0o755,
	); err != nil {
		return err
	}
	for _, name := range preflightScriptDependencies {
		if err := copyFile(
			filepath.Join(repoRootDir, "scripts", name),
			filepath.Join(f.target, "scripts", name),
			0o644,
		); err != nil {
			return err
		}
	}
	return nil
}

// writeHarnessFiles writes the unregistered-agent harness and config, the
// fake `gh` stub, and the empty pre-script output file.
func (f *preflightFixture) writeHarnessFiles() error {
	files := []struct {
		path string
		data []byte
		mode os.FileMode
	}{
		{filepath.Join(f.target, ".fullsend", "harness", "protobot-coordinator.yaml"), []byte("role: retro\n"), 0o644},
		{filepath.Join(f.target, ".fullsend", "config.yaml"), []byte("version: \"1\"\n"), 0o644},
		{filepath.Join(f.binDir, "gh"), []byte(fakeGHScript), 0o755}, //nolint:gosec
		{f.prescript, nil, 0o644},
	}
	for _, file := range files {
		if err := os.WriteFile(file.path, file.data, file.mode); err != nil {
			return fmt.Errorf("steps: writing %s: %w", file.path, err)
		}
	}
	return nil
}

// initGitCheckout initializes the fixture's target repo as a git checkout
// on `main`, commits the scaffolded tree, and records the commit SHA.
func (f *preflightFixture) initGitCheckout() error {
	if _, err := runGit(f.target, "init", "-q", "-b", "main"); err != nil {
		return err
	}
	if _, err := runGit(f.target, "add", "-A"); err != nil {
		return err
	}
	if _, err := runGit(f.target, "commit", "-q", "-m", "initial"); err != nil {
		return err
	}
	sha, err := runGit(f.target, "rev-parse", "HEAD")
	if err != nil {
		return err
	}
	f.commitSHA = strings.TrimSpace(sha)
	return nil
}

// runGit runs a git command in dir under a hermetic identity and returns
// its stdout, failing on a non-zero exit code or a run error.
func runGit(dir string, args ...string) (string, error) {
	stdout, stderr, exitCode, err := runCommandWithEnv(dir, gitIdentityEnv(), "git", args...)
	if err != nil {
		return "", fmt.Errorf("steps: running git %s: %w", strings.Join(args, " "), err)
	}
	if exitCode != 0 {
		return "", fmt.Errorf("steps: git %s failed (%d): %s", strings.Join(args, " "), exitCode, strings.TrimSpace(stderr))
	}
	return stdout, nil
}

func gitIdentityEnv() []string {
	return append(gitFixtureEnv(),
		"GIT_AUTHOR_NAME=dev", "GIT_AUTHOR_EMAIL=dev@example.com",
		"GIT_COMMITTER_NAME=dev", "GIT_COMMITTER_EMAIL=dev@example.com",
	)
}

func copyFile(src, dst string, mode os.FileMode) error {
	data, err := os.ReadFile(src)
	if err != nil {
		return fmt.Errorf("steps: reading %s: %w", src, err)
	}
	if err := os.WriteFile(dst, data, mode); err != nil {
		return fmt.Errorf("steps: writing %s: %w", dst, err)
	}
	return nil
}

func writeJSON(path string, value any) error {
	data, err := json.Marshal(value)
	if err != nil {
		return fmt.Errorf("steps: marshaling %s: %w", path, err)
	}
	return os.WriteFile(path, data, 0o644)
}

// writeJSONLines writes one JSON value per line, matching `gh api --jq
// '.[]'` output -- the shape the FAKE_GH_OPEN_ISSUES_FILE-style fixtures use.
func writeJSONLines(path string, items []any) error {
	var buf bytes.Buffer
	for _, item := range items {
		data, err := json.Marshal(item)
		if err != nil {
			return fmt.Errorf("steps: marshaling line for %s: %w", path, err)
		}
		buf.Write(data)
		buf.WriteByte('\n')
	}
	return os.WriteFile(path, buf.Bytes(), 0o644)
}

// completeEvidenceReportZip builds a single-file ZIP containing a complete
// evidence report for commitSHA and returns (zipBytes, "sha256:<hex>").
func completeEvidenceReportZip(commitSHA string) ([]byte, string, error) {
	report := map[string]any{
		"schema_version": 1,
		"commit_sha":     commitSHA,
		"status":         "complete",
		"collection":     map[string]any{"status": "complete", "exit_code": 0},
		"summary": map[string]any{
			"active_requirements": 0,
			"passing":             0,
			"failing":             0,
			"skipped":             0,
			"untested":            0,
			"incomplete":          0,
		},
		"requirements": []any{},
	}
	content, err := json.Marshal(report)
	if err != nil {
		return nil, "", err
	}
	var buf bytes.Buffer
	writer := zip.NewWriter(&buf)
	entry, err := writer.Create(fmt.Sprintf("evidence-report-%s.json", commitSHA))
	if err != nil {
		return nil, "", err
	}
	if _, err := entry.Write(content); err != nil {
		return nil, "", err
	}
	if err := writer.Close(); err != nil {
		return nil, "", err
	}
	sum := sha256.Sum256(buf.Bytes())
	return buf.Bytes(), "sha256:" + hex.EncodeToString(sum[:]), nil
}

// writeDefaultFixtures writes the full set of passing fixture files the
// pre-script's `gh api` calls consume, so an unmodified run proceeds to a
// successfully staged snapshot.
func (f *preflightFixture) writeDefaultFixtures() error {
	if err := f.writeDefaultEvidenceFixtures(); err != nil {
		return err
	}
	if err := f.writeDefaultStreamFixtures(); err != nil {
		return err
	}
	return f.writeDefaultSingletonFixtures()
}

// writeDefaultEvidenceFixtures writes the SHA-aligned main commit, the
// latest completed evidence run, and a verified, complete evidence
// artifact for that commit.
func (f *preflightFixture) writeDefaultEvidenceFixtures() error {
	if err := os.WriteFile(filepath.Join(f.fixtures, "main_sha"), []byte(f.commitSHA), 0o644); err != nil {
		return fmt.Errorf("steps: writing main_sha fixture: %w", err)
	}
	if err := writeJSON(filepath.Join(f.fixtures, "status_issue.json"), map[string]any{
		"number": 705, "state": "open", "title": "Coordinator status",
	}); err != nil {
		return err
	}
	if err := writeJSON(filepath.Join(f.fixtures, "runs.json"), map[string]any{
		"workflow_runs": []any{map[string]any{
			"id": 1, "head_sha": f.commitSHA, "head_branch": "main",
			"repository": map[string]any{"full_name": preflightRepoSlug},
		}},
	}); err != nil {
		return err
	}
	zipBytes, digest, err := completeEvidenceReportZip(f.commitSHA)
	if err != nil {
		return err
	}
	if err := os.WriteFile(filepath.Join(f.fixtures, "artifact.zip"), zipBytes, 0o644); err != nil {
		return fmt.Errorf("steps: writing artifact.zip fixture: %w", err)
	}
	return writeJSON(filepath.Join(f.fixtures, "artifacts.json"), map[string]any{
		"artifacts": []any{map[string]any{
			"id": 42, "name": fmt.Sprintf("evidence-report-%s", f.commitSHA),
			"expired": false, "digest": digest,
		}},
	})
}

// writeDefaultStreamFixtures writes every empty `gh api --jq '.[]'`-style
// stream fixture the pre-script reads for issues, pull requests, runs, and
// comments, plus the empty merged-pull-request search result.
func (f *preflightFixture) writeDefaultStreamFixtures() error {
	for _, name := range []string{"open_issues", "open_prs", "status_comments", "live_runs", "queued_runs", "review_comments"} {
		if err := writeJSONLines(filepath.Join(f.fixtures, name+".jq"), nil); err != nil {
			return err
		}
	}
	return writeJSON(filepath.Join(f.fixtures, "merged_prs.json"), map[string]any{
		"incomplete_results": false, "total_count": 0, "items": []any{},
	})
}

// writeDefaultSingletonFixtures writes the single-object fixtures the
// source-ask exclusion discovery/verification path reads when no checklist
// item links to anything.
func (f *preflightFixture) writeDefaultSingletonFixtures() error {
	for _, name := range []string{"linked_review_comment", "linked_issue_comment", "linked_review"} {
		if err := writeJSON(filepath.Join(f.fixtures, name+".json"), map[string]any{}); err != nil {
			return err
		}
	}
	return writeJSON(filepath.Join(f.fixtures, "collaborator_permission.json"), map[string]any{"permission": "none"})
}

// env builds the full environment for a pre-script run: the host process
// environment (minus ambient GitHub credentials) plus the fixture's PATH
// override and every FAKE_GH_*_FILE pointer.
func (f *preflightFixture) env(overrides map[string]string) []string {
	drop := map[string]bool{
		"GH_TOKEN": true, "GITHUB_TOKEN": true, "GITHUB_ACTIONS": true, "PATH": true,
	}
	merged := map[string]string{
		"REPO_DIR":                             f.target,
		"GITHUB_REPOSITORY":                    preflightRepoSlug,
		"GITHUB_SHA":                           f.commitSHA,
		"FULLSEND_COORDINATOR_STATUS_ISSUE":    preflightStatusIssue,
		"FULLSEND_PRESCRIPT_OUTPUT":            f.prescript,
		"FAKE_GH_MAIN_SHA_FILE":                filepath.Join(f.fixtures, "main_sha"),
		"FAKE_GH_STATUS_ISSUE_FILE":            filepath.Join(f.fixtures, "status_issue.json"),
		"FAKE_GH_RUNS_FILE":                    filepath.Join(f.fixtures, "runs.json"),
		"FAKE_GH_ARTIFACTS_FILE":               filepath.Join(f.fixtures, "artifacts.json"),
		"FAKE_GH_ARTIFACT_ZIP_FILE":            filepath.Join(f.fixtures, "artifact.zip"),
		"FAKE_GH_OPEN_ISSUES_FILE":             filepath.Join(f.fixtures, "open_issues.jq"),
		"FAKE_GH_OPEN_PRS_FILE":                filepath.Join(f.fixtures, "open_prs.jq"),
		"FAKE_GH_MERGED_PRS_FILE":              filepath.Join(f.fixtures, "merged_prs.json"),
		"FAKE_GH_STATUS_COMMENTS_FILE":         filepath.Join(f.fixtures, "status_comments.jq"),
		"FAKE_GH_LIVE_RUNS_FILE":               filepath.Join(f.fixtures, "live_runs.jq"),
		"FAKE_GH_QUEUED_RUNS_FILE":             filepath.Join(f.fixtures, "queued_runs.jq"),
		"FAKE_GH_REVIEW_COMMENTS_FILE":         filepath.Join(f.fixtures, "review_comments.jq"),
		"FAKE_GH_LINKED_REVIEW_COMMENT_FILE":   filepath.Join(f.fixtures, "linked_review_comment.json"),
		"FAKE_GH_LINKED_ISSUE_COMMENT_FILE":    filepath.Join(f.fixtures, "linked_issue_comment.json"),
		"FAKE_GH_LINKED_REVIEW_FILE":           filepath.Join(f.fixtures, "linked_review.json"),
		"FAKE_GH_COLLABORATOR_PERMISSION_FILE": filepath.Join(f.fixtures, "collaborator_permission.json"),
		"FAKE_GH_LOG":                          filepath.Join(f.root, "gh_calls.log"),
	}
	for k, v := range overrides {
		merged[k] = v
	}
	env := make([]string, 0, len(os.Environ())+len(merged)+1)
	for _, kv := range os.Environ() {
		name := strings.SplitN(kv, "=", 2)[0]
		if !drop[name] {
			env = append(env, kv)
		}
	}
	pathVal := f.binDir + string(os.PathListSeparator) + os.Getenv("PATH")
	env = append(env, "PATH="+pathVal)
	for k, v := range merged {
		env = append(env, k+"="+v)
	}
	return env
}

// run executes the real pre-script against this fixture with the given
// environment overrides and records the result into preflightWorld.result.
func (f *preflightFixture) run(overrides map[string]string) {
	scriptPath := filepath.Join(f.target, preflightScriptRelPath)
	cmd := exec.Command("bash", scriptPath)
	cmd.Dir = f.target
	cmd.Env = f.env(overrides)
	var outBuf, errBuf bytes.Buffer
	cmd.Stdout = &outBuf
	cmd.Stderr = &errBuf
	runErr := cmd.Run()
	exitCode := 0
	if runErr != nil {
		if exitErr, ok := runErr.(*exec.ExitError); ok {
			exitCode = exitErr.ExitCode()
			runErr = nil
		}
	}
	prescriptOutput, _ := os.ReadFile(f.prescript)
	ghLog, _ := os.ReadFile(filepath.Join(f.root, "gh_calls.log"))
	preflightWorld.result = preflightRunResult{
		stdout: outBuf.String(), stderr: errBuf.String(), exitCode: exitCode,
		prescriptOutput: string(prescriptOutput), ghLog: string(ghLog), runErr: runErr,
	}
}

func requirePreflightFixture() (*preflightFixture, error) {
	if preflightWorld.fixture == nil {
		return nil, fmt.Errorf("steps: no coordinator preflight checkout fixture is set up for this scenario")
	}
	return preflightWorld.fixture, nil
}

// --- Given steps: fixture construction --------------------------------

func aPreflightCheckoutAligned() error {
	fixture, err := newPreflightFixture()
	if err != nil {
		return err
	}
	preflightWorld.fixture = fixture
	return nil
}

func aPreflightCheckoutWithBadArtifactDigest() error {
	fixture, err := newPreflightFixture()
	if err != nil {
		return err
	}
	if err := writeJSON(filepath.Join(fixture.fixtures, "artifacts.json"), map[string]any{
		"artifacts": []any{map[string]any{
			"id": 42, "name": fmt.Sprintf("evidence-report-%s", fixture.commitSHA),
			"expired": false, "digest": "sha256:" + strings.Repeat("0", 64),
		}},
	}); err != nil {
		return err
	}
	preflightWorld.fixture = fixture
	return nil
}

func aPreflightCheckoutWithRecordedDigest() error {
	fixture, err := newPreflightFixture()
	if err != nil {
		return err
	}
	fixture.run(nil)
	first := preflightWorld.result
	if first.exitCode != 0 {
		return fmt.Errorf("steps: priming preflight run failed (%d): %s", first.exitCode, first.stderr)
	}
	digest := extractStagedDigest(first.stdout)
	if digest == "" {
		return fmt.Errorf("steps: could not find a staged digest in preflight output: %s", first.stdout)
	}
	comment := map[string]any{
		"created_at":         "2026-01-01T00:00:00Z",
		"author_association": "MEMBER",
		"body":               "state recorded\n<!-- protobot-coordinator:state-digest:" + digest + " -->",
	}
	if err := writeJSONLines(filepath.Join(fixture.fixtures, "status_comments.jq"), []any{comment}); err != nil {
		return err
	}
	preflightWorld.fixture = fixture
	return nil
}

func extractStagedDigest(stdout string) string {
	const marker = "digest sha256:"
	idx := strings.Index(stdout, marker)
	if idx == -1 {
		return ""
	}
	rest := stdout[idx+len("digest "):]
	end := strings.IndexAny(rest, ")\n ")
	if end == -1 {
		end = len(rest)
	}
	return rest[:end]
}

// writeFiles writes each path -> content pair, stopping at the first error.
func writeFiles(files map[string]string) error {
	for path, content := range files {
		if err := os.WriteFile(path, []byte(content), 0o644); err != nil {
			return fmt.Errorf("steps: writing %s: %w", path, err)
		}
	}
	return nil
}

func aPreflightCheckoutWithPersistedCredentials() error {
	fixture, err := newPreflightFixture()
	if err != nil {
		return err
	}
	configs := []struct{ key, val string }{
		{"http.https://github.com/.extraheader", "AUTHORIZATION: basic deadbeef"},
		{"credential.helper", "cache --timeout=3600"},
		{"url.https://token@github.com/.insteadOf", "https://github.com/"},
		{"url.https://token@github.com/.pushInsteadOf", "https://github.com/"},
	}
	for _, c := range configs {
		if _, err := runGit(fixture.target, "config", c.key, c.val); err != nil {
			return err
		}
	}
	for _, dir := range []string{
		filepath.Join(fixture.target, ".gh"),
		filepath.Join(fixture.target, ".config", "gh"),
	} {
		if err := os.MkdirAll(dir, 0o755); err != nil {
			return fmt.Errorf("steps: creating %s: %w", dir, err)
		}
	}
	if err := writeFiles(map[string]string{
		filepath.Join(fixture.target, ".git-credentials"):           "https://x:y@github.com\n",
		filepath.Join(fixture.target, ".netrc"):                     "machine github.com password secret\n",
		filepath.Join(fixture.target, "_netrc"):                     "machine github.com password secret\n",
		filepath.Join(fixture.target, ".git", "credentials"):        "https://x:y@github.com\n",
		filepath.Join(fixture.target, ".gh", "hosts.yml"):           "github.com:\n  oauth_token: secret\n",
		filepath.Join(fixture.target, ".config", "gh", "hosts.yml"): "github.com:\n  oauth_token: secret\n",
	}); err != nil {
		return err
	}
	if _, err := runGit(fixture.target, "remote", "add", "upstream",
		"https://x-access-token:secret123@github.com/org/repo.git"); err != nil { //nolint:gosec // pragma: allowlist secret
		return err
	}
	preflightWorld.fixture = fixture
	return nil
}

func aPreflightCheckoutWithMismatchedHarnessDigest() error {
	fixture, err := newPreflightFixture()
	if err != nil {
		return err
	}
	fullsendDir := filepath.Join(fixture.target, ".fullsend")
	if err := os.MkdirAll(filepath.Join(fullsendDir, "agents"), 0o755); err != nil {
		return err
	}
	config := "version: \"1\"\n" +
		"agents:\n" +
		"    - name: protobot-coordinator\n" +
		"      runtime: pi\n" +
		"      harness_digest: \"sha256:" + strings.Repeat("0", 64) + "\"\n"
	if err := writeFiles(map[string]string{
		filepath.Join(fullsendDir, "agents", "protobot-coordinator.md"):       "# Coordinator agent\n",
		filepath.Join(fullsendDir, "scripts", "post-protobot-coordinator.sh"): "#!/bin/sh\nexit 0\n",
		filepath.Join(fullsendDir, "config.yaml"):                             config,
	}); err != nil {
		return err
	}
	if err := os.Chmod(filepath.Join(fullsendDir, "scripts", "post-protobot-coordinator.sh"), 0o755); err != nil { //nolint:gosec
		return err
	}
	if _, err := runGit(fixture.target, "add", "-A"); err != nil {
		return err
	}
	if _, err := runGit(fixture.target, "commit", "-q", "-m", "pin a harness digest"); err != nil {
		return err
	}
	newSHA, err := runGit(fixture.target, "rev-parse", "HEAD")
	if err != nil {
		return err
	}
	fixture.commitSHA = strings.TrimSpace(newSHA)
	if err := fixture.writeDefaultFixtures(); err != nil {
		return err
	}
	preflightWorld.fixture = fixture
	return nil
}

// --- When steps ----------------------------------------------------------

func trustedPreflightRuns() error {
	fixture, err := requirePreflightFixture()
	if err != nil {
		return err
	}
	fixture.run(nil)
	return nil
}

func trustedPreflightRunsWithCallerSHA(sha string) error {
	fixture, err := requirePreflightFixture()
	if err != nil {
		return err
	}
	fixture.run(map[string]string{"GITHUB_SHA": sha})
	return nil
}

func trustedPreflightRunsAgain() error {
	return trustedPreflightRuns()
}

func theAPIReportsAdvancedMain() error {
	fixture, err := requirePreflightFixture()
	if err != nil {
		return err
	}
	return os.WriteFile(filepath.Join(fixture.fixtures, "main_sha"), []byte(strings.Repeat("e", 40)), 0o644)
}

// --- Then steps ------------------------------------------------------------

func preflightExitsSuccessfully() error {
	r := preflightWorld.result
	if r.runErr != nil {
		return fmt.Errorf("steps: running preflight: %w", r.runErr)
	}
	if r.exitCode != 0 {
		return fmt.Errorf("preflight exited %d:\n%s", r.exitCode, r.stderr)
	}
	return nil
}

func preflightDefersCitingSHAMismatch() error {
	r := preflightWorld.result
	if r.exitCode != 0 {
		return fmt.Errorf("expected preflight to defer (exit 0), got exit %d:\n%s", r.exitCode, r.stderr)
	}
	if !strings.Contains(r.prescriptOutput, "skipped=true") {
		return fmt.Errorf("expected a deferral in the pre-script output protocol, got: %q", r.prescriptOutput)
	}
	if !strings.Contains(r.prescriptOutput, "mismatch") {
		return fmt.Errorf("expected the deferral reason to cite a mismatch, got: %q", r.prescriptOutput)
	}
	return nil
}

func preflightDefersCitingUnchanged() error {
	r := preflightWorld.result
	if r.exitCode != 0 {
		return fmt.Errorf("expected preflight to defer (exit 0), got exit %d:\n%s", r.exitCode, r.stderr)
	}
	if !strings.Contains(r.prescriptOutput, "skipped=true") {
		return fmt.Errorf("expected a deferral in the pre-script output protocol, got: %q", r.prescriptOutput)
	}
	if !strings.Contains(r.prescriptOutput, "unchanged") {
		return fmt.Errorf("expected the deferral reason to cite an unchanged state, got: %q", r.prescriptOutput)
	}
	return nil
}

func preflightFailsClosedOnArtifactIntegrity() error {
	r := preflightWorld.result
	if r.exitCode == 0 {
		return fmt.Errorf("expected preflight to fail closed on a bad artifact digest, but it exited 0")
	}
	if !strings.Contains(strings.ToLower(r.stderr), "integrity") {
		return fmt.Errorf("expected an integrity-failure diagnostic, got: %s", r.stderr)
	}
	if r.prescriptOutput != "" {
		return fmt.Errorf("expected no deferral output on a hard failure, got: %q", r.prescriptOutput)
	}
	return nil
}

func preflightFailsClosedOnHarnessDigestMismatch() error {
	r := preflightWorld.result
	if r.exitCode == 0 {
		return fmt.Errorf("expected preflight to fail closed on a harness digest mismatch, but it exited 0")
	}
	if !strings.Contains(r.stderr, "MISMATCH") {
		return fmt.Errorf("expected a digest MISMATCH diagnostic, got: %s", r.stderr)
	}
	return nil
}

func preflightMadeNoGitHubAPICall() error {
	r := preflightWorld.result
	if strings.TrimSpace(r.ghLog) != "" {
		return fmt.Errorf("expected no GitHub API call before the harness digest check failed, but gh was invoked: %q", r.ghLog)
	}
	return nil
}

func theStagedSnapshotCarriesTheEvidenceReport() error {
	fixture, err := requirePreflightFixture()
	if err != nil {
		return err
	}
	reportPath := filepath.Join(fixture.target, ".fullsend-coordinator-snapshot", "evidence-report.json")
	data, err := os.ReadFile(reportPath)
	if err != nil {
		return fmt.Errorf("steps: reading staged evidence report: %w", err)
	}
	var report map[string]any
	if err := json.Unmarshal(data, &report); err != nil {
		return fmt.Errorf("steps: parsing staged evidence report: %w", err)
	}
	if report["status"] != "complete" {
		return fmt.Errorf("expected the staged report to be complete, got status %v", report["status"])
	}
	if report["commit_sha"] != fixture.commitSHA {
		return fmt.Errorf("expected the staged report's commit_sha to be the verified main commit %s, got %v", fixture.commitSHA, report["commit_sha"])
	}
	return nil
}

// requireGitConfigUnset asserts that no configuration keys match pattern in dir.
func requireGitConfigUnset(dir, pattern, label string) error {
	_, stderr, exitCode, runErr := runCommandWithEnv(dir, gitIdentityEnv(), "git", "config",
		"--name-only", "--get-regexp", pattern)
	if runErr != nil {
		return runErr
	}
	if exitCode == 0 {
		return fmt.Errorf("expected %s to be stripped, but it remains: %s", label, stderr)
	}
	return nil
}

func noPersistedGitCredentialRemains() error {
	fixture, err := requirePreflightFixture()
	if err != nil {
		return err
	}
	for _, check := range []struct{ pattern, label string }{
		{`^http\..*\.extraheader$`, "the extraheader credential entry"},
		{`^credential\.helper$`, "the credential.helper entry"},
		{`^url\..*\.(insteadOf|pushInsteadOf)$`, "url insteadOf rewrites"},
	} {
		if err := requireGitConfigUnset(fixture.target, check.pattern, check.label); err != nil {
			return err
		}
	}
	for _, name := range []string{
		".git-credentials",
		".netrc",
		"_netrc",
		filepath.Join(".git", "credentials"),
		".gh",
		filepath.Join(".config", "gh"),
	} {
		if _, statErr := os.Stat(filepath.Join(fixture.target, name)); statErr == nil {
			return fmt.Errorf("expected %s to be removed before staging, but it still exists", name)
		}
	}
	url, err := runGit(fixture.target, "remote", "get-url", "upstream")
	if err != nil {
		return fmt.Errorf("steps: reading sanitized remote url: %w", err)
	}
	if strings.TrimSpace(url) != "https://github.com/org/repo.git" {
		return fmt.Errorf("expected the embedded remote credential to be sanitized, got: %s", strings.TrimSpace(url))
	}
	return nil
}

func theCredentialFreeSnapshotIsStaged() error {
	fixture, err := requirePreflightFixture()
	if err != nil {
		return err
	}
	snapshotDir := filepath.Join(fixture.target, ".fullsend-coordinator-snapshot")
	for _, name := range []string{"evidence-report.json", "open-issues.json", "open-pull-requests.json", "live-runs.json", "review-comments.json", "state-digest.txt"} {
		if _, statErr := os.Stat(filepath.Join(snapshotDir, name)); statErr != nil {
			return fmt.Errorf("expected staged snapshot file %s to exist: %v", name, statErr)
		}
	}
	return nil
}
