// This file drives scripts/verify_source_exclusions.py's `verify`
// subcommand directly -- the real production module the trusted preflight
// (`.fullsend/scripts/pre-protobot-coordinator.sh`, step 6b) invokes to
// judge a fetched source-ask exclusion candidate -- to demonstrate
// REQ-COORD-00031. The candidate JSON fed to `verify` is exactly the shape
// the pre-script assembles after fetching the linked review or comment and
// the author's repository permission (see verify_source_exclusions.py's
// `verify_candidate` docstring).
package steps

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"

	"github.com/cucumber/godog"
)

const exclusionExpectedOwner = "octo"
const exclusionExpectedRepo = "example"

type exclusionVerdict struct {
	verified bool
	reason   string
}

type exclusionWorldState struct {
	candidate map[string]any
	verdict   exclusionVerdict
}

var exclusionWorld exclusionWorldState

func resetExclusionWorld(ctx context.Context, _ *godog.Scenario) (context.Context, error) {
	exclusionWorld = exclusionWorldState{}
	return ctx, nil
}

func registerCoordinatorExclusionSteps(ctx *godog.ScenarioContext) {
	ctx.Before(resetExclusionWorld)

	ctx.Given(`^a pull request #(\d+) source-ask exclusion claim for "([^"]+)" linked to a review comment whose author type is "([^"]+)" and permission is "([^"]+)", with comment body "([^"]+)"$`,
		aSourceAskExclusionClaim)
	ctx.When(`^trusted preflight verifies the exclusion claim$`, trustedPreflightVerifiesTheExclusionClaim)
	ctx.Then(`^the exclusion claim is verified and staged$`, theExclusionClaimIsVerifiedAndStaged)
	ctx.Then(`^the exclusion claim is rejected, citing "([^"]+)"$`, theExclusionClaimIsRejectedCiting)
}

func aSourceAskExclusionClaim(pullRequest int, askID, authorType, permission, commentBody string) error {
	exclusionWorld.candidate = map[string]any{
		"pull_request":    pullRequest,
		"source_issue":    50,
		"ask_id":          askID,
		"ask_text":        "Support bulk import",
		"exclusion_url":   fmt.Sprintf("https://github.com/%s/%s/pull/%d#issuecomment-999", exclusionExpectedOwner, exclusionExpectedRepo, pullRequest),
		"link_kind":       "issue_comment",
		"link_owner":      exclusionExpectedOwner,
		"link_repo":       exclusionExpectedRepo,
		"link_number":     pullRequest,
		"link_id":         999,
		"post_merge_edit": false,
		"comment_body":    commentBody,
		"author_login":    "reviewer1",
		"author_type":     authorType,
		"permission":      permission,
	}
	return nil
}

// runExclusionVerification writes candidate as a single-item candidates
// file, runs the real verify_source_exclusions.py `verify` subcommand
// against it, and returns the parsed verified and rejected entry lists.
func runExclusionVerification(candidate map[string]any) (verified, rejected []map[string]any, err error) {
	root, err := repoRoot()
	if err != nil {
		return nil, nil, err
	}
	dir, err := os.MkdirTemp("", "protobot-gherkin-exclusion-")
	if err != nil {
		return nil, nil, fmt.Errorf("steps: creating exclusion work dir: %w", err)
	}
	defer func() { _ = os.RemoveAll(dir) }()

	candidatesPath := filepath.Join(dir, "candidates.json")
	data, err := json.Marshal([]map[string]any{candidate})
	if err != nil {
		return nil, nil, fmt.Errorf("steps: marshaling exclusion candidate: %w", err)
	}
	if err := os.WriteFile(candidatesPath, data, 0o644); err != nil {
		return nil, nil, fmt.Errorf("steps: writing exclusion candidate: %w", err)
	}
	verifiedPath := filepath.Join(dir, "verified.json")
	rejectedPath := filepath.Join(dir, "rejected.json")

	cmd := exec.Command("python3", filepath.Join(root, "scripts", "verify_source_exclusions.py"),
		"verify", candidatesPath,
		"--expected-owner", exclusionExpectedOwner,
		"--expected-repo", exclusionExpectedRepo,
		"--out", verifiedPath,
		"--rejected-out", rejectedPath,
	)
	cmd.Dir = root
	if output, runErr := cmd.CombinedOutput(); runErr != nil {
		return nil, nil, fmt.Errorf("steps: running verify_source_exclusions.py: %w: %s", runErr, output)
	}

	data, err = os.ReadFile(verifiedPath)
	if err != nil {
		return nil, nil, fmt.Errorf("steps: reading verified exclusions output: %w", err)
	}
	if err := json.Unmarshal(data, &verified); err != nil {
		return nil, nil, fmt.Errorf("steps: unmarshaling verified exclusions output: %w", err)
	}
	data, err = os.ReadFile(rejectedPath)
	if err != nil {
		return nil, nil, fmt.Errorf("steps: reading rejected exclusions output: %w", err)
	}
	if err := json.Unmarshal(data, &rejected); err != nil {
		return nil, nil, fmt.Errorf("steps: unmarshaling rejected exclusions output: %w", err)
	}
	return verified, rejected, nil
}

func trustedPreflightVerifiesTheExclusionClaim() error {
	verified, rejected, err := runExclusionVerification(exclusionWorld.candidate)
	if err != nil {
		return err
	}
	if len(verified) > 0 {
		exclusionWorld.verdict = exclusionVerdict{verified: true}
		return nil
	}
	if len(rejected) > 0 {
		reason, _ := rejected[0]["reason"].(string)
		exclusionWorld.verdict = exclusionVerdict{verified: false, reason: reason}
		return nil
	}
	return fmt.Errorf("steps: verify_source_exclusions.py produced neither a verified nor a rejected entry")
}

func theExclusionClaimIsVerifiedAndStaged() error {
	if !exclusionWorld.verdict.verified {
		return fmt.Errorf("expected the exclusion claim to be verified and staged, but it was rejected: %s", exclusionWorld.verdict.reason)
	}
	return nil
}

func theExclusionClaimIsRejectedCiting(expectedSubstring string) error {
	if exclusionWorld.verdict.verified {
		return fmt.Errorf("expected the exclusion claim to be rejected, but it was verified and staged")
	}
	if !strings.Contains(exclusionWorld.verdict.reason, expectedSubstring) {
		return fmt.Errorf("expected the rejection reason to mention %q, got: %s", expectedSubstring, exclusionWorld.verdict.reason)
	}
	return nil
}
