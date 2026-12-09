// Package splitgate implements the always-running split gate and
// deterministic profile selection described in the "Check profiles" and
// "Appendix B: Reference checks" sections of ProtoBotV2.md. It reads the
// paths that changed between a comparison base and HEAD -- by default the
// merge base of the comparison base and HEAD, or, in pull-request
// first-parent mode (Options.IsPullRequest on a merge-commit HEAD), the
// first parent of HEAD itself --, classifies them with the shared path
// taxonomy (internal/taxonomy), and either reports a Mixed diff -- one
// containing both Specification-class and Implementation-class paths,
// which the caller must fail the validation job for -- or deterministically
// selects the specification or implementation profile. Process-class paths
// may accompany either class and never cause a Mixed diff or affect
// profile selection.
//
// The package is deterministic and network-free, like the rest of the
// validator: ChangedPaths only invokes local Git commands against the given
// checkout.
package splitgate

import (
	"bytes"
	"errors"
	"fmt"
	"os/exec"
	"strings"

	"github.com/redhat-et/protobot/validator/internal/gitcmd"
	"github.com/redhat-et/protobot/validator/internal/taxonomy"
)

// Profile identifies which downstream check profile a diff selects. The
// zero value is not a valid profile; it appears only on a Decision whose
// Mixed field is true, where the caller must fail the validation job and
// no profile is selected.
type Profile string

const (
	// ProfileSpecification runs when the diff has any Specification-class
	// path, optionally alongside Process-class paths, and no
	// Implementation-class path.
	ProfileSpecification Profile = "specification"
	// ProfileImplementation runs when the diff has no Specification-class
	// path. This includes a diff that is process-only (for example,
	// docs-only), process plus implementation, or implementation-only.
	ProfileImplementation Profile = "implementation"
)

// Options control comparison-base reads. It mirrors
// revision.Options: the default rejects a base that resolves to the
// target checkout HEAD commit, the same self-comparison guard, for the
// same reason -- a misconfigured merge base must not silently pass.
type Options struct {
	// AllowSelfComparison permits a base ref that resolves to the target
	// checkout HEAD commit. The default rejects that case so a
	// misconfigured comparison base cannot pass by diffing a commit
	// against itself.
	AllowSelfComparison bool
	// IsPullRequest tells ChangedPaths that HEAD may be a synthetic
	// pull request merge commit, whose first parent is the base branch
	// tip and whose second parent is the pull request head. When HEAD is
	// such a merge commit and the comparison base is an ancestor of its
	// first parent, ChangedPaths diffs HEAD^1 against HEAD, which
	// isolates the pull request changes and excludes changes that
	// landed on the base branch after the pull request forked. A
	// non-merge HEAD keeps the merge-base comparison.
	//
	// This opt-in check is deliberate defense in depth, not a misplaced
	// abstraction: the CI base-selection layers normally substitute
	// HEAD^1 themselves, but the split-gate CLI is also used standalone,
	// so the flag keeps the isolation guarantee next to the diff logic
	// instead of trusting every caller to pre-isolate the base.
	IsPullRequest bool
}

// Decision is the outcome of evaluating one diff's changed paths against
// the split gate.
type Decision struct {
	// Mixed is true when the diff contains both Specification-class and
	// Implementation-class paths. The caller must fail the validation
	// job immediately in that case, before any profile-specific check
	// runs, and Profile is the zero value: a diff with Mixed true
	// selects no profile.
	Mixed bool
	// Profile is the deterministically selected check profile. It is set
	// only when Mixed is false.
	Profile Profile
}

// Decide evaluates paths with the shared taxonomy (taxonomy.Evaluate) and
// returns the split gate decision: Decision.Mixed true for a Mixed diff,
// which the caller must fail the validation job for immediately, or the
// deterministically selected profile.
//
// Callers must supply paths read with rename detection disabled over the
// diff the split gate evaluates -- the merge-base diff by default, or the
// HEAD^1-to-HEAD diff in pull-request first-parent mode (see ChangedPaths)
// -- covering both sides of the comparison -- see taxonomy.Evaluate's doc
// comment for why: it is what lets a path renamed across the
// Specification/Implementation boundary be detected as Mixed from either
// side. ChangedPaths produces paths in this form.
func Decide(paths []string) Decision {
	evaluation := taxonomy.Evaluate(paths)
	if evaluation.Mixed {
		return Decision{Mixed: true}
	}
	if len(evaluation.Paths[taxonomy.ClassSpecification]) > 0 {
		return Decision{Profile: ProfileSpecification}
	}
	return Decision{Profile: ProfileImplementation}
}

// ChangedPaths returns the paths that differ between the comparison base
// and HEAD, read with rename detection disabled (git diff-tree
// --no-renames) so a renamed file is reported as its separate old and new
// path rather than one renamed pair -- the form Decide (and the
// taxonomy.Evaluate it calls) requires.
//
// dir must be the root of a Git working tree, and base and HEAD must
// resolve to commits already present in that checkout. ChangedPaths
// computes the merge base of base and HEAD itself (git merge-base) and
// diffs that commit against HEAD, per Appendix B's "on both sides of the
// merge-base diff": comparing against base's branch tip directly would
// also report paths that changed upstream of the fork point, which is not
// the diff the split gate evaluates. When Options.IsPullRequest is true
// and HEAD is a merge commit (its second parent resolves) whose first
// parent descends from the comparison base, ChangedPaths instead diffs
// HEAD^1 against HEAD, which isolates the pull request changes from a
// synthetic pull request merge commit and excludes changes that landed on
// the base branch after the pull request forked. ChangedPaths compares
// committed state only: it does not inspect the index or uncommitted
// working-tree edits, matching the committed merge-base diff a CI checkout
// presents. ChangedPaths does not fetch or otherwise use the network.
//
// Matching revision.Read, a base that resolves to the same commit as HEAD
// is rejected by default as a self-comparison: a merge base computed from
// a base equal to HEAD is HEAD itself, which would silently produce an
// empty diff and select the implementation profile regardless of the
// target checkout's actual content. Set Options.AllowSelfComparison to
// permit that comparison explicitly.
//
// ChangedPaths returns an error, and never falls back to a default base,
// when base is blank, when base or HEAD does not resolve to a commit in
// dir, when HEAD is a merge commit selected for pull request isolation
// but its first parent cannot be resolved or is not a descendant of the
// comparison base, or when the merge base cannot be computed (for
// example, unrelated histories or a shallow clone).
func ChangedPaths(dir, base string, opts Options) ([]string, error) {
	if strings.TrimSpace(base) == "" {
		return nil, fmt.Errorf("splitgate: base revision is required")
	}
	if err := gitcmd.RequireCheckoutRoot(dir); err != nil {
		return nil, fmt.Errorf("splitgate: %w", err)
	}
	baseCommit, err := gitcmd.ResolveCommit(dir, base)
	if err != nil {
		return nil, fmt.Errorf("splitgate: comparison base %q is not a commit in %q: %w", base, dir, err)
	}
	headCommit, err := gitcmd.ResolveCommit(dir, "HEAD")
	if err != nil {
		return nil, fmt.Errorf("splitgate: cannot resolve target checkout HEAD: %w", err)
	}
	if baseCommit == headCommit && !opts.AllowSelfComparison {
		return nil, fmt.Errorf("splitgate: comparison base %q resolves to target checkout HEAD commit %s; distinct revision required (self_comparison)", base, headCommit)
	}
	diffBase, isolated, err := resolveDiffBase(dir, base, baseCommit, headCommit, opts)
	if err != nil {
		return nil, err
	}
	out, err := gitcmd.Output(dir, "diff-tree", "-r", "--name-only", "--no-commit-id", "--no-renames", "--no-ext-diff", "-z", diffBase, headCommit)
	if err != nil {
		if isolated {
			return nil, fmt.Errorf("splitgate: cannot diff HEAD first parent against HEAD: %w", err)
		}
		return nil, fmt.Errorf("splitgate: cannot diff merge base of %q against HEAD: %w", base, err)
	}
	return splitNULTerminated(out), nil
}

// resolveDiffBase returns the commit to diff headCommit against. With
// opts.IsPullRequest and a merge-commit HEAD it returns HEAD^1 and true,
// provided baseCommit is an ancestor of (or equal to) that first parent;
// otherwise it computes the merge base of baseCommit and headCommit and
// returns false.
func resolveDiffBase(dir, base, baseCommit, headCommit string, opts Options) (string, bool, error) {
	if opts.IsPullRequest {
		firstParent, isMerge, err := pullRequestFirstParent(dir, headCommit)
		if err != nil {
			return "", false, err
		}
		if isMerge {
			// Do not trust the merge-commit shape alone: the first
			// parent is the comparison base only when the base is an
			// ancestor of it (or equal). Otherwise fail closed
			// instead of diffing against an unverified commit.
			if _, err := gitcmd.Output(dir, "merge-base", "--is-ancestor", baseCommit, firstParent); err != nil {
				var exitErr *exec.ExitError
				if errors.As(err, &exitErr) && exitErr.ExitCode() == 1 {
					return "", false, fmt.Errorf("splitgate: first parent %s is not a descendant of comparison base %q", firstParent, base)
				}
				return "", false, fmt.Errorf("splitgate: cannot check whether first parent %s is a descendant of comparison base %q: %w", firstParent, base, err)
			}
			return firstParent, true, nil
		}
	}
	mergeBaseOut, err := gitcmd.Output(dir, "merge-base", baseCommit, headCommit)
	if err != nil {
		return "", false, fmt.Errorf("splitgate: cannot compute merge base of %q and HEAD: %w", base, err)
	}
	return strings.TrimSpace(string(mergeBaseOut)), false, nil
}

// pullRequestFirstParent reports whether headCommit is a merge commit,
// and when it is, returns its first parent. Both parents are resolved
// from headCommit, not from whatever HEAD happens to name at call time,
// so a HEAD that moves between capture and resolution cannot yield
// parents from different commits. A synthetic pull request merge commit
// has the base branch tip as its first parent, so diffing that parent
// against headCommit reports only the pull request changes. Any failure
// to resolve the second parent means a non-merge commit; the caller
// falls back to the merge-base comparison. A merge commit whose first
// parent cannot be resolved is an error.
func pullRequestFirstParent(dir, headCommit string) (string, bool, error) {
	if _, err := gitcmd.ResolveCommit(dir, headCommit+"^2"); err != nil {
		return "", false, nil
	}
	firstParent, err := gitcmd.ResolveCommit(dir, headCommit+"^1")
	if err != nil {
		return "", false, fmt.Errorf("splitgate: cannot resolve first parent of %s: %w", headCommit, err)
	}
	return firstParent, true, nil
}

// Evaluate is the convenience entry point: it reads the changed paths
// between the comparison base and HEAD at dir (see ChangedPaths; by
// default the merge-base diff, or the HEAD^1-to-HEAD diff in
// pull-request first-parent mode) and returns the split gate Decision
// for them.
func Evaluate(dir, base string, opts Options) (Decision, error) {
	paths, err := ChangedPaths(dir, base, opts)
	if err != nil {
		return Decision{}, err
	}
	return Decide(paths), nil
}

func splitNULTerminated(out []byte) []string {
	trimmed := bytes.TrimRight(out, "\x00")
	if len(trimmed) == 0 {
		return nil
	}
	parts := bytes.Split(trimmed, []byte{0})
	paths := make([]string, 0, len(parts))
	for _, part := range parts {
		// An empty entry would classify as Implementation-class
		// (taxonomy.Classify("")) and could create a false Mixed
		// result; drop it before classification.
		if len(part) == 0 {
			continue
		}
		paths = append(paths, string(part))
	}
	return paths
}
