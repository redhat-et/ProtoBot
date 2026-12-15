package splitgate

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	"github.com/redhat-et/protobot/validator/internal/gitcmd"
)

func TestDecideFailsGateOnMixedPaths(t *testing.T) {
	tests := []struct {
		name  string
		paths []string
	}{
		{
			name:  "specification and implementation",
			paths: []string{"Vision.md", "src/main.go"},
		},
		{
			name:  "specification, implementation, and process",
			paths: []string{"spec/requirements/req.yaml", "src/main.go", "AGENTS.md"},
		},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			decision := Decide(tt.paths)
			if !decision.Mixed {
				t.Fatalf("Decide(%v).Mixed = false, want true", tt.paths)
			}
			if decision.Profile != "" {
				t.Fatalf("Decide(%v).Profile = %q, want zero value on a Mixed decision", tt.paths, decision.Profile)
			}
		})
	}
}

func TestDecideSelectsSpecificationProfile(t *testing.T) {
	tests := []struct {
		name  string
		paths []string
	}{
		{name: "specification only", paths: []string{"Vision.md"}},
		{name: "specification and process", paths: []string{"spec/requirements/req.yaml", "AGENTS.md"}},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			decision := Decide(tt.paths)
			if decision.Mixed {
				t.Fatalf("Decide(%v).Mixed = true, want false", tt.paths)
			}
			if decision.Profile != ProfileSpecification {
				t.Fatalf("Decide(%v).Profile = %q, want %q", tt.paths, decision.Profile, ProfileSpecification)
			}
		})
	}
}

func TestDecideSelectsImplementationProfile(t *testing.T) {
	tests := []struct {
		name  string
		paths []string
	}{
		{name: "implementation only", paths: []string{"src/main.go"}},
		{name: "process only, including docs", paths: []string{"AGENTS.md", "docs/overview.md"}},
		{name: "process and implementation", paths: []string{"AGENTS.md", "src/main.go"}},
		{name: "empty diff", paths: nil},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			decision := Decide(tt.paths)
			if decision.Mixed {
				t.Fatalf("Decide(%v).Mixed = true, want false", tt.paths)
			}
			if decision.Profile != ProfileImplementation {
				t.Fatalf("Decide(%v).Profile = %q, want %q", tt.paths, decision.Profile, ProfileImplementation)
			}
		})
	}
}

func TestDecideDeterministic(t *testing.T) {
	paths := []string{"src/main.go", "AGENTS.md", "spec/requirements/req.yaml"}
	first := Decide(paths)
	for i := 0; i < 10; i++ {
		if got := Decide(paths); got != first {
			t.Fatalf("Decide(%v) is not deterministic: run 0 = %+v, run %d = %+v", paths, first, i+1, got)
		}
	}
}

func TestChangedPathsDiffsAgainstMergeBase(t *testing.T) {
	root := gitRepo(t)
	writeFile(t, root, "spec/requirements/req.yaml", "id: REQ-API-00001\n")
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")
	base := gitcmdResolve(t, root, "HEAD")

	writeFile(t, root, "src/main.go", "package main\n")
	writeFile(t, root, "docs/overview.md", "notes\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "add implementation and docs")

	paths, err := ChangedPaths(root, base, Options{})
	if err != nil {
		t.Fatalf("ChangedPaths: %v", err)
	}
	if !containsAll(paths, "src/main.go", "docs/overview.md") {
		t.Fatalf("ChangedPaths = %v, want src/main.go and docs/overview.md", paths)
	}
	if containsAny(paths, "spec/requirements/req.yaml", "README.md") {
		t.Fatalf("ChangedPaths = %v, should not include unchanged base paths", paths)
	}
}

func TestChangedPathsUsesMergeBaseNotBranchTip(t *testing.T) {
	// The branch tip of base is ahead of the fork point: base itself
	// gained a Specification-class commit after the branches diverged.
	// Diffing HEAD directly against base's tip would report that
	// Specification-class path too (as a deletion relative to HEAD) and
	// falsely mix with HEAD's own Implementation-class change. Diffing
	// against the merge base must not.
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "fork point")

	git(t, root, "checkout", "-b", "feature")
	writeFile(t, root, "src/main.go", "package main\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "implementation on feature")

	git(t, root, "checkout", "main")
	writeFile(t, root, "spec/requirements/req.yaml", "id: REQ-API-00001\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "specification change on main after the fork")

	git(t, root, "checkout", "feature")

	decision, err := Evaluate(root, "main", Options{})
	if err != nil {
		t.Fatalf("Evaluate: %v", err)
	}
	if decision.Mixed {
		t.Fatalf("Evaluate(...).Mixed = true, want false: a branch-tip-ahead-of-fork-point base must not falsely mix with HEAD's own changes")
	}
	if decision.Profile != ProfileImplementation {
		t.Fatalf("Evaluate(...).Profile = %q, want %q", decision.Profile, ProfileImplementation)
	}
}

func TestChangedPathsDisablesRenameDetection(t *testing.T) {
	root := gitRepo(t)
	// Content large and distinctive enough that Git's default similarity
	// heuristic would otherwise pair the old and new path as one rename.
	content := strings.Repeat("the quick brown fox jumps over the lazy dog\n", 200)
	writeFile(t, root, "Vision.md", content)
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")
	base := gitcmdResolve(t, root, "HEAD")

	mustMkdirAll(t, root, "src")
	git(t, root, "mv", "Vision.md", "src/Vision.md")
	git(t, root, "commit", "-m", "move vision doc into src")

	paths, err := ChangedPaths(root, base, Options{})
	if err != nil {
		t.Fatalf("ChangedPaths: %v", err)
	}
	if !containsAll(paths, "Vision.md", "src/Vision.md") {
		t.Fatalf("ChangedPaths = %v, want both Vision.md and src/Vision.md reported separately (no rename pairing)", paths)
	}
}

func TestChangedPathsUnknownBase(t *testing.T) {
	root := gitRepo(t)
	_, err := ChangedPaths(root, "not-a-ref", Options{})
	if err == nil {
		t.Fatal("expected error for unknown base ref")
	}
	if !strings.Contains(err.Error(), "is not a commit") {
		t.Fatalf("error %q does not contain expected substring %q", err.Error(), "is not a commit")
	}
}

func TestChangedPathsEmptyBase(t *testing.T) {
	root := gitRepo(t)
	_, err := ChangedPaths(root, "   ", Options{})
	if err == nil {
		t.Fatal("expected error for blank base ref")
	}
	if !strings.Contains(err.Error(), "base revision is required") {
		t.Fatalf("error %q does not contain expected substring %q", err.Error(), "base revision is required")
	}
}

func TestChangedPathsNonGitTarget(t *testing.T) {
	_, err := ChangedPaths(t.TempDir(), "HEAD", Options{})
	if err == nil {
		t.Fatal("expected error for non-git target")
	}
	if !strings.Contains(err.Error(), "not a git checkout") {
		t.Fatalf("error %q does not contain expected substring %q", err.Error(), "not a git checkout")
	}
}

func TestChangedPathsSubdirectoryTarget(t *testing.T) {
	root := gitRepo(t)
	sub := filepath.Join(root, "subdir")
	if err := os.MkdirAll(sub, 0o755); err != nil {
		t.Fatal(err)
	}
	_, err := ChangedPaths(sub, "HEAD", Options{})
	if err == nil {
		t.Fatal("expected error for subdirectory target")
	}
	if !strings.Contains(err.Error(), "not the root of a git checkout") {
		t.Fatalf("error %q does not contain expected substring %q", err.Error(), "not the root of a git checkout")
	}
}

func TestChangedPathsRejectsSelfComparisonByDefault(t *testing.T) {
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")

	_, err := ChangedPaths(root, "HEAD", Options{})
	if err == nil {
		t.Fatal("expected error for base equal to HEAD")
	}
	if !strings.Contains(err.Error(), "self_comparison") {
		t.Fatalf("error %q does not contain expected substring %q", err.Error(), "self_comparison")
	}
	if !strings.Contains(err.Error(), "distinct revision required") {
		t.Fatalf("error %q does not contain expected substring %q", err.Error(), "distinct revision required")
	}
}

func TestChangedPathsAllowsSelfComparisonWhenOptedIn(t *testing.T) {
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")

	paths, err := ChangedPaths(root, "HEAD", Options{AllowSelfComparison: true})
	if err != nil {
		t.Fatalf("ChangedPaths with AllowSelfComparison: %v", err)
	}
	if len(paths) != 0 {
		t.Fatalf("ChangedPaths = %v, want no changes for a self-comparison", paths)
	}
}

func TestChangedPathsMergeBaseFailureForUnrelatedHistories(t *testing.T) {
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")
	unrelatedBase := gitcmdResolve(t, root, "HEAD")

	git(t, root, "checkout", "--orphan", "unrelated")
	git(t, root, "rm", "-rf", "--cached", ".")
	writeFile(t, root, "src/main.go", "package main\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "unrelated history")

	_, err := ChangedPaths(root, unrelatedBase, Options{})
	if err == nil {
		t.Fatal("expected error computing merge base of unrelated histories")
	}
	if !strings.Contains(err.Error(), "cannot compute merge base") {
		t.Fatalf("error %q does not contain expected substring %q", err.Error(), "cannot compute merge base")
	}
}

func TestChangedPathsReportsDeletedFiles(t *testing.T) {
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	writeFile(t, root, "Vision.md", "# Vision\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")
	base := gitcmdResolve(t, root, "HEAD")

	git(t, root, "rm", "Vision.md")
	git(t, root, "commit", "-m", "delete vision doc")

	paths, err := ChangedPaths(root, base, Options{})
	if err != nil {
		t.Fatalf("ChangedPaths: %v", err)
	}
	if !containsAll(paths, "Vision.md") {
		t.Fatalf("ChangedPaths = %v, want Vision.md in deleted paths", paths)
	}
	if containsAny(paths, "README.md") {
		t.Fatalf("ChangedPaths = %v, should not include unchanged README.md", paths)
	}
}

func TestChangedPathsIsolatesPRDiffWhenBehindMain(t *testing.T) {
	root := gitRepo(t)
	writeFile(t, root, "spec/requirements/req.yaml", "id: REQ-API-00001\n")
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")
	forkPoint := gitcmdResolve(t, root, "HEAD")

	// The pull request branch changes only Specification-class paths.
	git(t, root, "checkout", "-b", "feature-spec")
	writeFile(t, root, "spec/requirements/req.yaml", "id: REQ-API-00001\ntext: more\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "specification change")

	// The base branch advances with an Implementation-class change.
	git(t, root, "checkout", "main")
	writeFile(t, root, "src/main.go", "package main\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "implementation change on main")

	// A synthetic pull request merge commit: first parent is the base
	// branch tip, second parent is the pull request head.
	git(t, root, "merge", "--no-edit", "feature-spec")

	isolated, err := ChangedPaths(root, forkPoint, Options{IsPullRequest: true})
	if err != nil {
		t.Fatalf("ChangedPaths with IsPullRequest: %v", err)
	}
	if !containsAll(isolated, "spec/requirements/req.yaml") {
		t.Fatalf("ChangedPaths with IsPullRequest = %v, want spec/requirements/req.yaml", isolated)
	}
	if containsAny(isolated, "src/main.go") {
		t.Fatalf("ChangedPaths with IsPullRequest = %v, must not include src/main.go from the base branch", isolated)
	}

	decision, err := Evaluate(root, forkPoint, Options{IsPullRequest: true})
	if err != nil {
		t.Fatalf("Evaluate with IsPullRequest: %v", err)
	}
	if decision.Mixed {
		t.Fatalf("Evaluate with IsPullRequest.Mixed = true, want false")
	}
	if decision.Profile != ProfileSpecification {
		t.Fatalf("Evaluate with IsPullRequest.Profile = %q, want %q", decision.Profile, ProfileSpecification)
	}

	// Without the opt-in, the merge-base diff covers both sides.
	union, err := ChangedPaths(root, forkPoint, Options{})
	if err != nil {
		t.Fatalf("ChangedPaths without IsPullRequest: %v", err)
	}
	if !containsAll(union, "spec/requirements/req.yaml", "src/main.go") {
		t.Fatalf("ChangedPaths without IsPullRequest = %v, want the union of spec/requirements/req.yaml and src/main.go", union)
	}
}

func TestChangedPathsIsolationFailsClosedWhenBaseIsNotAncestorOfFirstParent(t *testing.T) {
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")

	git(t, root, "checkout", "-b", "feature")
	writeFile(t, root, "src/feature.go", "package src\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "feature commit")
	featureTip := gitcmdResolve(t, root, "HEAD")

	git(t, root, "checkout", "main")
	writeFile(t, root, "docs/notes.md", "notes\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "main commit")

	git(t, root, "merge", "--no-edit", "feature")

	// featureTip is not an ancestor of the merge commit's first parent
	// (the main tip), so the merge-commit shape cannot verify that the
	// first parent is the comparison base; fail closed.
	_, err := ChangedPaths(root, featureTip, Options{IsPullRequest: true})
	if err == nil {
		t.Fatal("ChangedPaths with IsPullRequest: expected fail-closed error, got nil")
	}
	if !strings.Contains(err.Error(), "not a descendant of comparison base") {
		t.Fatalf("ChangedPaths error = %v, want %q", err, "not a descendant of comparison base")
	}
}

func TestChangedPathsIsolationIgnoredForNonMergeHEAD(t *testing.T) {
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")
	base := gitcmdResolve(t, root, "HEAD")

	writeFile(t, root, "Vision.md", "# Vision\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "specification change")

	paths, err := ChangedPaths(root, base, Options{IsPullRequest: true})
	if err != nil {
		t.Fatalf("ChangedPaths: %v", err)
	}
	if !containsAll(paths, "Vision.md") {
		t.Fatalf("ChangedPaths = %v, want Vision.md", paths)
	}
}

func TestChangedPathsWithMergeCommitHEAD(t *testing.T) {
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")
	base := gitcmdResolve(t, root, "HEAD")

	git(t, root, "checkout", "-b", "feature")
	writeFile(t, root, "src/feature.go", "package src\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "feature commit")

	git(t, root, "checkout", "main")
	writeFile(t, root, "docs/notes.md", "notes\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "main commit")

	git(t, root, "merge", "--no-edit", "feature")

	paths, err := ChangedPaths(root, base, Options{})
	if err != nil {
		t.Fatalf("ChangedPaths: %v", err)
	}
	if !containsAll(paths, "src/feature.go", "docs/notes.md") {
		t.Fatalf("ChangedPaths = %v, want src/feature.go and docs/notes.md from merge commit HEAD", paths)
	}
	if containsAny(paths, "README.md") {
		t.Fatalf("ChangedPaths = %v, should not include unchanged README.md", paths)
	}
}

func TestChangedPathsNoChanges(t *testing.T) {
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")
	base := gitcmdResolve(t, root, "HEAD")

	git(t, root, "checkout", "-b", "feature")
	git(t, root, "commit", "--allow-empty", "-m", "empty commit, no tree changes")

	paths, err := ChangedPaths(root, base, Options{})
	if err != nil {
		t.Fatalf("ChangedPaths: %v", err)
	}
	if len(paths) != 0 {
		t.Fatalf("ChangedPaths = %v, want no changes", paths)
	}
}

func TestEvaluateFailsGateEndToEnd(t *testing.T) {
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")
	base := gitcmdResolve(t, root, "HEAD")

	writeFile(t, root, "Vision.md", "# Vision\n")
	writeFile(t, root, "src/main.go", "package main\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "mix specification and implementation")

	decision, err := Evaluate(root, base, Options{})
	if err != nil {
		t.Fatalf("Evaluate: %v", err)
	}
	if !decision.Mixed {
		t.Fatalf("Evaluate(...).Mixed = false, want true for a mixed diff")
	}
}

func TestEvaluateDetectsMixedAcrossRenameBoundary(t *testing.T) {
	root := gitRepo(t)
	content := strings.Repeat("the quick brown fox jumps over the lazy dog\n", 200)
	writeFile(t, root, "Vision.md", content)
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")
	base := gitcmdResolve(t, root, "HEAD")

	mustMkdirAll(t, root, "src")
	git(t, root, "mv", "Vision.md", "src/Vision.md")
	git(t, root, "commit", "-m", "move vision doc into src")

	decision, err := Evaluate(root, base, Options{})
	if err != nil {
		t.Fatalf("Evaluate: %v", err)
	}
	if !decision.Mixed {
		t.Fatalf("Evaluate(...).Mixed = false, want true for a rename across the Specification/Implementation boundary")
	}
	if decision.Profile != "" {
		t.Fatalf("Evaluate(...).Profile = %q, want zero value on a Mixed decision", decision.Profile)
	}
}

func TestEvaluateSelectsSpecificationProfileEndToEnd(t *testing.T) {
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")
	base := gitcmdResolve(t, root, "HEAD")

	writeFile(t, root, "Vision.md", "# Vision\n")
	writeFile(t, root, "AGENTS.md", "# Agents\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "specification plus process")

	decision, err := Evaluate(root, base, Options{})
	if err != nil {
		t.Fatalf("Evaluate: %v", err)
	}
	if decision.Mixed {
		t.Fatalf("Evaluate(...).Mixed = true, want false")
	}
	if decision.Profile != ProfileSpecification {
		t.Fatalf("Evaluate(...).Profile = %q, want %q", decision.Profile, ProfileSpecification)
	}
}

func TestEvaluateSelectsImplementationProfileEndToEnd(t *testing.T) {
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")
	base := gitcmdResolve(t, root, "HEAD")

	writeFile(t, root, "docs/overview.md", "notes\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "process-only (docs) diff")

	decision, err := Evaluate(root, base, Options{})
	if err != nil {
		t.Fatalf("Evaluate: %v", err)
	}
	if decision.Mixed {
		t.Fatalf("Evaluate(...).Mixed = true, want false")
	}
	if decision.Profile != ProfileImplementation {
		t.Fatalf("Evaluate(...).Profile = %q, want %q", decision.Profile, ProfileImplementation)
	}
}

func TestEvaluateBatchUnionsCleanMultiPRPush(t *testing.T) {
	// A GitHub Merge Queue (or two fast concurrent merges) can deliver
	// more than one independently reviewed pull request to main in a
	// single push. Each pull request here is clean on its own -- one
	// Specification-class, one Implementation-class -- but the whole
	// push range mixes both classes. EvaluateBatch must not fail the
	// gate: it evaluates each merge commit against its own first
	// parent and unions the result. See redhat-et/ProtoBot#963.
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")
	base := gitcmdResolve(t, root, "HEAD")

	git(t, root, "checkout", "-b", "pr-spec")
	writeFile(t, root, "spec/requirements/req.yaml", "id: REQ-API-00001\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "pr 1: specification only")
	git(t, root, "checkout", "main")
	git(t, root, "merge", "--no-ff", "--no-edit", "pr-spec")
	firstMerge := gitcmdResolve(t, root, "HEAD")

	git(t, root, "checkout", "-b", "pr-impl")
	writeFile(t, root, "src/main.go", "package main\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "pr 2: implementation only")
	git(t, root, "checkout", "main")
	git(t, root, "merge", "--no-ff", "--no-edit", "pr-impl")

	decision, paths, err := EvaluateBatch(root, base, Options{})
	if err != nil {
		t.Fatalf("EvaluateBatch: %v", err)
	}
	if decision.Mixed {
		t.Fatalf("EvaluateBatch(...).Mixed = true, want false for two individually clean pull requests; offending commit %s, first merge %s", decision.OffendingCommit, firstMerge)
	}
	if decision.Profile != ProfileImplementation {
		t.Fatalf("EvaluateBatch(...).Profile = %q, want %q (union includes an implementation path)", decision.Profile, ProfileImplementation)
	}
	if !containsAll(paths, "spec/requirements/req.yaml", "src/main.go") {
		t.Fatalf("EvaluateBatch(...) paths = %v, want the union of both pull requests' paths", paths)
	}
}

func TestEvaluateBatchFailsOnPlainNonMergeSpineRunMixingClasses(t *testing.T) {
	// Runs of plain (non-merge) commits along the first-parent spine
	// are evaluated as a combined diff from the run's baseline with the
	// normal Mixed check. If multiple plain commits together touch both
	// Specification-class and Implementation-class paths, the batch
	// must fail closed as Mixed per Appendix B, identifying the
	// offending commit that produced the Mixed diff.
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")
	base := gitcmdResolve(t, root, "HEAD")

	// Plain commit 1: touches only a Specification-class path.
	writeFile(t, root, "spec/requirements/req.yaml", "id: REQ-API-00001\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "plain commit 1: specification only")

	// Plain commit 2: touches only an Implementation-class path.
	writeFile(t, root, "validator/dummy.go", "package main\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "plain commit 2: implementation only")
	plainCommit2 := gitcmdResolve(t, root, "HEAD")

	decision, paths, err := EvaluateBatch(root, base, Options{})
	if err != nil {
		t.Fatalf("EvaluateBatch: %v", err)
	}
	if !decision.Mixed {
		t.Fatalf("EvaluateBatch(...).Mixed = false, want true for plain commits that collectively mix classes")
	}
	if decision.OffendingCommit != plainCommit2 {
		t.Fatalf("EvaluateBatch(...).OffendingCommit = %q, want %q", decision.OffendingCommit, plainCommit2)
	}
	if decision.Profile != "" {
		t.Fatalf("EvaluateBatch(...).Profile = %q, want zero value on a Mixed decision", decision.Profile)
	}
	if !containsAll(paths, "spec/requirements/req.yaml", "validator/dummy.go") {
		t.Fatalf("EvaluateBatch(...) paths = %v, want the mixed diff paths", paths)
	}
}

func TestEvaluateBatchPlainRunWithIntermediateRevertReportsEarliestMixedCommit(t *testing.T) {
	// In a plain (non-merge) commit run where an earlier commit introduces
	// a path that makes the cumulative diff Mixed, and an intermediate
	// commit reverts/removes it before a later commit reintroduces
	// mixing, EvaluateBatch identifies the earliest commit at which the
	// cumulative diff became Mixed as OffendingCommit.
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")
	base := gitcmdResolve(t, root, "HEAD")

	// Commit 1: Implementation-class path only.
	writeFile(t, root, "validator/dummy1.go", "package main\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "plain commit 1: implementation only")

	// Commit 2: Specification-class path introduced; cumulative diff from base is now Mixed.
	writeFile(t, root, "spec/requirements/temp_req.yaml", "id: REQ-TEMP-00001\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "plain commit 2: specification added (cumulative diff becomes mixed)")
	plainCommit2 := gitcmdResolve(t, root, "HEAD")

	// Commit 3: Revert the specification-class path; cumulative diff from base is no longer Mixed.
	git(t, root, "rm", "spec/requirements/temp_req.yaml")
	git(t, root, "commit", "-m", "plain commit 3: revert specification path")

	// Commit 4: Introduce a different Specification-class path; final diff is Mixed again.
	writeFile(t, root, "spec/requirements/final_req.yaml", "id: REQ-FINAL-00001\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "plain commit 4: specification re-introduced")

	decision, paths, err := EvaluateBatch(root, base, Options{})
	if err != nil {
		t.Fatalf("EvaluateBatch: %v", err)
	}
	if !decision.Mixed {
		t.Fatalf("EvaluateBatch(...).Mixed = false, want true for plain run mixing classes")
	}
	if decision.OffendingCommit != plainCommit2 {
		t.Fatalf("EvaluateBatch(...).OffendingCommit = %q, want earliest mixed commit %q", decision.OffendingCommit, plainCommit2)
	}
	if decision.Profile != "" {
		t.Fatalf("EvaluateBatch(...).Profile = %q, want zero value on a Mixed decision", decision.Profile)
	}
	if !containsAll(paths, "validator/dummy1.go", "spec/requirements/temp_req.yaml") {
		t.Fatalf("EvaluateBatch(...) paths = %v, want the paths of the offending commit", paths)
	}
}

func TestFindOffendingPlainCommitReturnsInternalErrorWhenNoPrefixMixed(t *testing.T) {
	// If findOffendingPlainCommit is called on a run where no prefix
	// produces a Mixed decision, it must return an internal error rather
	// than fabricating a Mixed decision.
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")
	base := gitcmdResolve(t, root, "HEAD")

	writeFile(t, root, "validator/dummy1.go", "package main\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "plain commit 1: implementation only")
	c1 := gitcmdResolve(t, root, "HEAD")

	writeFile(t, root, "validator/dummy2.go", "package main\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "plain commit 2: implementation only")
	c2 := gitcmdResolve(t, root, "HEAD")

	decision, paths, err := findOffendingPlainCommit(root, base, []string{c1, c2})
	if err == nil {
		t.Fatalf("findOffendingPlainCommit: expected internal error, got decision=%v paths=%v", decision, paths)
	}
	if !strings.Contains(err.Error(), "internal error") {
		t.Fatalf("findOffendingPlainCommit error = %q, want 'internal error'", err.Error())
	}
	if decision.Mixed {
		t.Fatalf("findOffendingPlainCommit decision.Mixed = true on error, want false")
	}
}

func TestEvaluateBatchUnionsCleanPlainNonMergeCommitsInSameClass(t *testing.T) {
	// A run of plain (non-merge) commits that collectively touches only
	// one class passes and selects that class's profile.
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")
	base := gitcmdResolve(t, root, "HEAD")

	writeFile(t, root, "validator/dummy1.go", "package main\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "plain commit 1: implementation only")

	writeFile(t, root, "validator/dummy2.go", "package main\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "plain commit 2: implementation only")

	decision, paths, err := EvaluateBatch(root, base, Options{})
	if err != nil {
		t.Fatalf("EvaluateBatch: %v", err)
	}
	if decision.Mixed {
		t.Fatalf("EvaluateBatch(...).Mixed = true, want false for clean plain commits; offending %s", decision.OffendingCommit)
	}
	if decision.Profile != ProfileImplementation {
		t.Fatalf("EvaluateBatch(...).Profile = %q, want %q", decision.Profile, ProfileImplementation)
	}
	if !containsAll(paths, "validator/dummy1.go", "validator/dummy2.go") {
		t.Fatalf("EvaluateBatch(...) paths = %v, want all changed paths", paths)
	}
}

func TestEvaluateBatchFailsOnMixedCommitAndIdentifiesIt(t *testing.T) {
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")
	base := gitcmdResolve(t, root, "HEAD")

	// A clean pull request merges first.
	git(t, root, "checkout", "-b", "pr-clean")
	writeFile(t, root, "src/clean.go", "package main\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "clean pull request")
	git(t, root, "checkout", "main")
	git(t, root, "merge", "--no-ff", "--no-edit", "pr-clean")

	// A second pull request mixes Specification-class and
	// Implementation-class paths within its own single commit.
	git(t, root, "checkout", "-b", "pr-mixed")
	writeFile(t, root, "spec/requirements/req.yaml", "id: REQ-API-00002\n")
	writeFile(t, root, "src/mixed.go", "package main\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "mixed pull request")
	git(t, root, "checkout", "main")
	git(t, root, "merge", "--no-ff", "--no-edit", "pr-mixed")
	wantOffending := gitcmdResolve(t, root, "HEAD")

	decision, paths, err := EvaluateBatch(root, base, Options{})
	if err != nil {
		t.Fatalf("EvaluateBatch: %v", err)
	}
	if !decision.Mixed {
		t.Fatalf("EvaluateBatch(...).Mixed = false, want true for a batch containing a mixed commit")
	}
	if decision.OffendingCommit != wantOffending {
		t.Fatalf("EvaluateBatch(...).OffendingCommit = %q, want %q", decision.OffendingCommit, wantOffending)
	}
	if decision.Profile != "" {
		t.Fatalf("EvaluateBatch(...).Profile = %q, want zero value on a Mixed decision", decision.Profile)
	}
	if !containsAll(paths, "spec/requirements/req.yaml", "src/mixed.go") {
		t.Fatalf("EvaluateBatch(...) paths = %v, want the offending commit's own paths", paths)
	}
	if containsAny(paths, "src/clean.go") {
		t.Fatalf("EvaluateBatch(...) paths = %v, should not include the clean pull request's path", paths)
	}
}

func TestEvaluateBatchFallsBackOnSelfComparison(t *testing.T) {
	// When base equals HEAD with AllowSelfComparison, rev-list base..HEAD
	// produces an empty first-parent spine. EvaluateBatch must fall back
	// to the merge-base diff Evaluate uses outside batch mode.
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")

	wantSelf, err := Evaluate(root, "HEAD", Options{AllowSelfComparison: true})
	if err != nil {
		t.Fatalf("Evaluate self: %v", err)
	}
	gotSelf, pathsSelf, err := EvaluateBatch(root, "HEAD", Options{AllowSelfComparison: true})
	if err != nil {
		t.Fatalf("EvaluateBatch self: %v", err)
	}
	if gotSelf != wantSelf {
		t.Fatalf("EvaluateBatch self = %+v, want %+v", gotSelf, wantSelf)
	}
	if len(pathsSelf) != 0 {
		t.Fatalf("EvaluateBatch self paths = %v, want empty", pathsSelf)
	}
}

func TestEvaluateBatchFallsBackWhenBaseIsDescendantOfHead(t *testing.T) {
	// When base is a descendant of HEAD along HEAD's first-parent chain,
	// rev-list base..HEAD produces an empty first-parent spine.
	// EvaluateBatch must fall back to the merge-base diff Evaluate uses
	// outside batch mode.
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")

	git(t, root, "checkout", "-b", "child")
	writeFile(t, root, "src/child.go", "package main\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "child commit")
	childTip := gitcmdResolve(t, root, "HEAD")

	// Switch back to main so HEAD is the base commit; childTip is a descendant.
	git(t, root, "checkout", "main")
	wantDescendant, err := Evaluate(root, childTip, Options{})
	if err != nil {
		t.Fatalf("Evaluate descendant: %v", err)
	}
	gotDescendant, _, err := EvaluateBatch(root, childTip, Options{})
	if err != nil {
		t.Fatalf("EvaluateBatch descendant: %v", err)
	}
	if gotDescendant != wantDescendant {
		t.Fatalf("EvaluateBatch descendant = %+v, want %+v", gotDescendant, wantDescendant)
	}
}

func TestEvaluateBatchPassesIsPullRequestToEmptySpineFallback(t *testing.T) {
	// When base equals HEAD on a merge-commit HEAD with AllowSelfComparison,
	// the first-parent spine is empty. EvaluateBatch falls back to ChangedPaths
	// and passes Options.IsPullRequest through. Since base (HEAD) is not an
	// ancestor of HEAD's first parent, ChangedPaths fails closed with a descendant
	// error rather than silently returning an empty merge-base diff.
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")

	git(t, root, "checkout", "-b", "feature")
	writeFile(t, root, "src/feature.go", "package main\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "feature commit")
	git(t, root, "checkout", "main")
	git(t, root, "merge", "--no-ff", "--no-edit", "feature")

	_, _, err := EvaluateBatch(root, "HEAD", Options{
		AllowSelfComparison: true,
		IsPullRequest:       true,
	})
	if err == nil {
		t.Fatalf("EvaluateBatch with IsPullRequest on empty spine: expected error, got nil")
	}
	if !strings.Contains(err.Error(), "not a descendant of comparison base") {
		t.Fatalf("EvaluateBatch error = %v, want 'not a descendant of comparison base'", err)
	}
}

func TestEvaluateBatchInterleavedSpineMergeThenPlain(t *testing.T) {
	// partitionSpine resets plainBase to the preceding merge commit when
	// encountering a merge commit on the spine. If plainBase were wrongly
	// left at the comparison base, the plain run's diff would include
	// earlier merge commits' changes, falsely producing a Mixed result.
	// An interleaved spine of [merge A (implementation-only), plain commit B
	// (specification-only)] must evaluate each segment from its proper
	// baseline and return an unmixed decision.
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")
	base := gitcmdResolve(t, root, "HEAD")

	// Merge commit A: implementation-only pull request.
	git(t, root, "checkout", "-b", "pr-impl")
	writeFile(t, root, "src/main.go", "package main\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "pr: implementation only")
	git(t, root, "checkout", "main")
	git(t, root, "merge", "--no-ff", "--no-edit", "pr-impl")

	// Plain commit B: specification-only commit directly on main.
	writeFile(t, root, "spec/requirements/req.yaml", "id: REQ-API-00001\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "plain commit: specification only")

	decision, paths, err := EvaluateBatch(root, base, Options{})
	if err != nil {
		t.Fatalf("EvaluateBatch: %v", err)
	}
	if decision.Mixed {
		t.Fatalf("EvaluateBatch(...).Mixed = true, want false for interleaved merge then plain commit; offending commit %s", decision.OffendingCommit)
	}
	if decision.Profile != ProfileImplementation {
		t.Fatalf("EvaluateBatch(...).Profile = %q, want %q", decision.Profile, ProfileImplementation)
	}
	if !containsAll(paths, "src/main.go", "spec/requirements/req.yaml") {
		t.Fatalf("EvaluateBatch(...) paths = %v, want both paths", paths)
	}
}

func TestEvaluateBatchDeduplicatesPathsAcrossSpineSegments(t *testing.T) {
	// When multiple spine segments modify the same path, EvaluateBatch
	// must deduplicate the union of changed paths rather than returning
	// duplicate entries.
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")
	base := gitcmdResolve(t, root, "HEAD")

	// Segment 1: merge commit modifying shared.go and a.go.
	git(t, root, "checkout", "-b", "pr-1")
	writeFile(t, root, "src/shared.go", "package main\n// v1\n")
	writeFile(t, root, "src/a.go", "package main\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "pr 1")
	git(t, root, "checkout", "main")
	git(t, root, "merge", "--no-ff", "--no-edit", "pr-1")

	// Segment 2: merge commit modifying shared.go and b.go.
	git(t, root, "checkout", "-b", "pr-2")
	writeFile(t, root, "src/shared.go", "package main\n// v2\n")
	writeFile(t, root, "src/b.go", "package main\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "pr 2")
	git(t, root, "checkout", "main")
	git(t, root, "merge", "--no-ff", "--no-edit", "pr-2")

	decision, paths, err := EvaluateBatch(root, base, Options{})
	if err != nil {
		t.Fatalf("EvaluateBatch: %v", err)
	}
	if decision.Mixed {
		t.Fatalf("EvaluateBatch(...).Mixed = true, want false")
	}
	if decision.Profile != ProfileImplementation {
		t.Fatalf("EvaluateBatch(...).Profile = %q, want %q", decision.Profile, ProfileImplementation)
	}
	sharedCount := 0
	for _, p := range paths {
		if p == "src/shared.go" {
			sharedCount++
		}
	}
	if sharedCount != 1 {
		t.Fatalf("path src/shared.go appeared %d times in union, want 1 (deduplicated)", sharedCount)
	}
	if len(paths) != 3 {
		t.Fatalf("paths len = %d, want 3 (deduplicated union of shared.go, a.go, b.go); got %v", len(paths), paths)
	}
}

func TestEvaluateBatchErrorsOnParentlessSpineCommit(t *testing.T) {
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")
	base := gitcmdResolve(t, root, "HEAD")

	// Create an orphan branch with a root commit (no parent).
	git(t, root, "checkout", "--orphan", "orphan-branch")
	git(t, root, "rm", "-rf", ".")
	writeFile(t, root, "orphan.txt", "orphan content\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "orphan root")

	_, _, err := EvaluateBatch(root, base, Options{})
	if err == nil {
		t.Fatalf("EvaluateBatch on parentless spine commit: expected error, got nil")
	}
	if !strings.Contains(err.Error(), "cannot resolve first parent") {
		t.Fatalf("EvaluateBatch error = %v, want 'cannot resolve first parent'", err)
	}
}

func TestEvaluateBatchRejectsBlankBase(t *testing.T) {
	root := gitRepo(t)
	_, _, err := EvaluateBatch(root, "   ", Options{})
	if err == nil {
		t.Fatal("expected error for blank base ref")
	}
	if !strings.Contains(err.Error(), "base revision is required") {
		t.Fatalf("error %q does not contain expected substring %q", err.Error(), "base revision is required")
	}
}

func TestEvaluateBatchRejectsSelfComparisonByDefault(t *testing.T) {
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")

	_, _, err := EvaluateBatch(root, "HEAD", Options{})
	if err == nil {
		t.Fatalf("EvaluateBatch(..., HEAD, {}) = nil error, want a self-comparison error")
	}
	if !strings.Contains(err.Error(), "self_comparison") {
		t.Fatalf("EvaluateBatch error = %v, want it to name self_comparison", err)
	}
}

// installFailingParentGitShim places an executable named "git" in a temporary
// directory prepended to PATH for the duration of t. The shim fails any Git
// invocation that attempts to inspect commit parents -- matching on "^2" (the
// legacy ResolveCommit pattern) or "--parents" (the ParentHashes plumbing
// pattern) -- with an exit status of 1 and a simulated execution failure message
// on stderr. All other Git commands are delegated to the host Git binary.
func installFailingParentGitShim(t *testing.T) {
	t.Helper()
	realGit, err := exec.LookPath("git")
	if err != nil {
		t.Fatalf("installFailingParentGitShim: real git not found: %v", err)
	}
	realGit, err = filepath.Abs(realGit)
	if err != nil {
		t.Fatalf("installFailingParentGitShim: abs git: %v", err)
	}
	binDir := t.TempDir()
	shimPath := filepath.Join(binDir, "git")
	script := fmt.Sprintf(`#!/bin/sh
for arg in "$@"; do
	if [ "$arg" = "--parents" ]; then
		echo "fatal: simulated git parent inspection execution failure" >&2
		exit 1
	fi
	case "$arg" in
		*^2*)
			echo "fatal: simulated git parent inspection execution failure" >&2
			exit 1
			;;
	esac
done
exec %q "$@"
`, realGit)
	if err := os.WriteFile(shimPath, []byte(script), 0o755); err != nil {
		t.Fatalf("installFailingParentGitShim: write shim: %v", err)
	}
	t.Setenv("PATH", binDir+string(os.PathListSeparator)+os.Getenv("PATH"))
}

func TestIsMergeCommitRootCommitFailsClosed(t *testing.T) {
	root := gitRepo(t)
	rootCommit := gitcmdResolve(t, root, "HEAD")

	isMerge, err := isMergeCommit(root, rootCommit)
	if err == nil {
		t.Fatalf("isMergeCommit(root commit) = (%v, nil), want a non-nil error", isMerge)
	}
	if !strings.Contains(err.Error(), "cannot resolve first parent") {
		t.Fatalf("isMergeCommit error = %v, want it to contain 'cannot resolve first parent'", err)
	}
}

func TestIsMergeCommitClassifiesPlainAndMergeCommits(t *testing.T) {
	root := gitRepo(t)
	git(t, root, "commit", "--allow-empty", "-m", "plain")
	plainCommit := gitcmdResolve(t, root, "HEAD")

	git(t, root, "checkout", "-b", "feature")
	git(t, root, "commit", "--allow-empty", "-m", "feature work")
	git(t, root, "checkout", "main")
	git(t, root, "merge", "--no-ff", "-m", "merge feature", "feature")
	mergeCommit := gitcmdResolve(t, root, "HEAD")

	if isMerge, err := isMergeCommit(root, plainCommit); err != nil || isMerge {
		t.Fatalf("isMergeCommit(plain commit) = (%v, %v), want (false, nil)", isMerge, err)
	}
	if isMerge, err := isMergeCommit(root, mergeCommit); err != nil || !isMerge {
		t.Fatalf("isMergeCommit(merge commit) = (%v, %v), want (true, nil)", isMerge, err)
	}
}

func TestIsMergeCommitPropagatesGitExecutionFailure(t *testing.T) {
	root := gitRepo(t)
	git(t, root, "commit", "--allow-empty", "-m", "plain commit")
	commit := gitcmdResolve(t, root, "HEAD")

	installFailingParentGitShim(t)

	isMerge, err := isMergeCommit(root, commit)
	if err == nil {
		t.Fatalf("isMergeCommit with failing parent git shim = (%v, nil), want a non-nil error", isMerge)
	}
	if strings.Contains(err.Error(), "root commit") {
		t.Fatalf("isMergeCommit error = %v, must not misreport a Git execution failure as a root commit", err)
	}
	if !strings.Contains(err.Error(), "cannot inspect parents") {
		t.Fatalf("isMergeCommit error = %v, want error to contain 'cannot inspect parents'", err)
	}
}

func TestPullRequestFirstParentClassifiesMergeAndPlainCommits(t *testing.T) {
	root := gitRepo(t)
	git(t, root, "commit", "--allow-empty", "-m", "base")
	plainCommit := gitcmdResolve(t, root, "HEAD")

	git(t, root, "checkout", "-b", "feature")
	git(t, root, "commit", "--allow-empty", "-m", "feature work")
	git(t, root, "checkout", "main")
	git(t, root, "merge", "--no-ff", "-m", "merge feature", "feature")
	mergeCommit := gitcmdResolve(t, root, "HEAD")

	if _, isMerge, err := pullRequestFirstParent(root, plainCommit); err != nil || isMerge {
		t.Fatalf("pullRequestFirstParent(plain commit) = (_, %v, %v), want (_, false, nil)", isMerge, err)
	}
	firstParent, isMerge, err := pullRequestFirstParent(root, mergeCommit)
	if err != nil || !isMerge {
		t.Fatalf("pullRequestFirstParent(merge commit) = (%q, %v, %v), want (_, true, nil)", firstParent, isMerge, err)
	}
	if firstParent != plainCommit {
		t.Fatalf("pullRequestFirstParent(merge commit) first parent = %s, want %s", firstParent, plainCommit)
	}
}

func TestPullRequestFirstParentPropagatesGitExecutionFailure(t *testing.T) {
	root := gitRepo(t)
	git(t, root, "commit", "--allow-empty", "-m", "base")

	git(t, root, "checkout", "-b", "feature")
	git(t, root, "commit", "--allow-empty", "-m", "feature work")
	git(t, root, "checkout", "main")
	git(t, root, "merge", "--no-ff", "-m", "merge feature", "feature")
	headCommit := gitcmdResolve(t, root, "HEAD")

	installFailingParentGitShim(t)

	_, isMerge, err := pullRequestFirstParent(root, headCommit)
	if err == nil {
		t.Fatalf("pullRequestFirstParent with failing parent git shim = (_, %v, nil), want a non-nil error", isMerge)
	}
	if !strings.Contains(err.Error(), "cannot inspect parents") {
		t.Fatalf("pullRequestFirstParent error = %v, want error to contain 'cannot inspect parents'", err)
	}
}

func TestEvaluateBatchFailsClosedOnGitExecutionFailure(t *testing.T) {
	root := gitRepo(t)
	writeFile(t, root, "README.md", "hello\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "base")
	base := gitcmdResolve(t, root, "HEAD")

	writeFile(t, root, "src/main.go", "package main\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "plain change")

	git(t, root, "checkout", "-b", "feature")
	writeFile(t, root, "src/feature.go", "package main\n")
	git(t, root, "add", ".")
	git(t, root, "commit", "-m", "feature change")

	git(t, root, "checkout", "main")
	git(t, root, "merge", "--no-ff", "-m", "merge feature", "feature")

	installFailingParentGitShim(t)

	decision, _, err := EvaluateBatch(root, base, Options{})
	if err == nil {
		t.Fatalf("EvaluateBatch with failing parent git shim = (%+v, nil error), want a non-nil error", decision)
	}
	if !strings.Contains(err.Error(), "cannot inspect parents") {
		t.Fatalf("EvaluateBatch error = %v, want error to contain 'cannot inspect parents'", err)
	}
}

func containsAll(haystack []string, wants ...string) bool {
	for _, want := range wants {
		if !containsAny(haystack, want) {
			return false
		}
	}
	return true
}

func containsAny(haystack []string, wants ...string) bool {
	for _, item := range haystack {
		for _, want := range wants {
			if item == want {
				return true
			}
		}
	}
	return false
}

func gitcmdResolve(t *testing.T, root, ref string) string {
	t.Helper()
	commit, err := gitcmd.ResolveCommit(root, ref)
	if err != nil {
		t.Fatalf("ResolveCommit(%s): %v", ref, err)
	}
	return commit
}

func gitRepo(t *testing.T) string {
	t.Helper()
	root := t.TempDir()
	git(t, root, "init", "-b", "main")
	git(t, root, "config", "user.email", "test@example.invalid")
	git(t, root, "config", "user.name", "Test User")
	git(t, root, "config", "commit.gpgsign", "false")
	git(t, root, "commit", "--allow-empty", "-m", "init")
	return root
}

func git(t *testing.T, root string, args ...string) {
	t.Helper()
	command := gitcmd.Command(append([]string{"-C", root}, args...)...)
	command.Env = append(command.Env, "GIT_CONFIG_NOSYSTEM=1", "GIT_CONFIG_GLOBAL="+os.DevNull, "GIT_CONFIG_SYSTEM="+os.DevNull, "GIT_TERMINAL_PROMPT=0")
	if output, err := command.CombinedOutput(); err != nil {
		t.Fatalf("git %v failed: %v\n%s", args, err, output)
	}
}

func mustMkdirAll(t *testing.T, root, rel string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Join(root, filepath.FromSlash(rel)), 0o755); err != nil {
		t.Fatal(err)
	}
}

func writeFile(t *testing.T, root, rel, content string) {
	t.Helper()
	path := filepath.Join(root, filepath.FromSlash(rel))
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(content), 0o600); err != nil {
		t.Fatal(err)
	}
}
