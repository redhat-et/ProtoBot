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
	// OffendingCommit identifies the commit along the first-parent spine
	// responsible for a Mixed result when EvaluateBatch finds one. For a
	// verified merge commit, it is the merge commit whose own diff
	// against its first parent was Mixed. For a contiguous run of plain
	// (non-merge) commits, it is the earliest commit in the run whose
	// cumulative diff from the run's baseline became Mixed (the first
	// point along the spine at which cumulative state turned Mixed).
	// It is empty outside EvaluateBatch, and empty within it when Mixed
	// is false.
	OffendingCommit string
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
// and HEAD is a merge commit (it has two or more parents) whose first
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
	baseCommit, headCommit, err := resolveComparisonCommits(dir, base, opts)
	if err != nil {
		return nil, err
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

// resolveComparisonCommits resolves base and HEAD to commits in dir and
// applies the shared self-comparison guard (Options.AllowSelfComparison):
// a base that resolves to the same commit as HEAD is rejected by default,
// since it would otherwise silently produce an empty diff. ChangedPaths
// and EvaluateBatch both start from it.
func resolveComparisonCommits(dir, base string, opts Options) (baseCommit, headCommit string, err error) {
	if strings.TrimSpace(base) == "" {
		return "", "", fmt.Errorf("splitgate: base revision is required")
	}
	if err := gitcmd.RequireCheckoutRoot(dir); err != nil {
		return "", "", fmt.Errorf("splitgate: %w", err)
	}
	baseCommit, err = gitcmd.ResolveCommit(dir, base)
	if err != nil {
		return "", "", fmt.Errorf("splitgate: comparison base %q is not a commit in %q: %w", base, dir, err)
	}
	headCommit, err = gitcmd.ResolveCommit(dir, "HEAD")
	if err != nil {
		return "", "", fmt.Errorf("splitgate: cannot resolve target checkout HEAD: %w", err)
	}
	if baseCommit == headCommit && !opts.AllowSelfComparison {
		return "", "", fmt.Errorf("splitgate: comparison base %q resolves to target checkout HEAD commit %s; distinct revision required (self_comparison)", base, headCommit)
	}
	return baseCommit, headCommit, nil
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
// and when it is, returns its first parent. Parent hashes are read from
// headCommit with a single gitcmd.ParentHashes call, not resolved from
// whatever HEAD happens to name at call time, so a HEAD that moves
// between capture and resolution cannot yield parents from different
// commits. A synthetic pull request merge commit has the base branch tip
// as its first parent, so diffing that parent against headCommit reports
// only the pull request changes. Fewer than two parents means a
// non-merge commit; the caller falls back to the merge-base comparison.
// A Git execution failure inspecting parents -- as distinct from
// headCommit simply having fewer than two parents -- is an error, so an
// unexpected failure cannot be silently misread as a non-merge commit.
func pullRequestFirstParent(dir, headCommit string) (string, bool, error) {
	parents, err := gitcmd.ParentHashes(dir, headCommit)
	if err != nil {
		return "", false, fmt.Errorf("splitgate: cannot inspect parents of %s: %w", headCommit, err)
	}
	if len(parents) < 2 {
		return "", false, nil
	}
	firstParent := parents[0]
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

// EvaluateBatch evaluates a push batch: the comparison base and HEAD may
// span more than one independently reviewed pull request delivered to
// the default branch in a single push -- for example, when GitHub Merge
// Queue or concurrent fast merges land several pull requests at once.
// Diffing the whole base..HEAD range as a single diff (as Evaluate does)
// conflates those independent pull requests and can falsely report
// Decision.Mixed even when none of them individually mixed
// Specification-class and Implementation-class paths
// (redhat-et/ProtoBot#963).
//
// EvaluateBatch walks the first-parent commit spine from base
// (exclusive) to HEAD (inclusive) -- git rev-list --first-parent
// --reverse base..HEAD. Per-commit isolation applies to verified merge
// commits (commits with a second parent, representing merged pull
// requests), diffing each against its own first parent (the same
// isolation ChangedPaths applies to a single pull-request merge commit)
// and classifying each commit's own changes independently. Runs of plain
// (non-merge) commits along the spine are evaluated as a combined diff
// from the run's baseline with the normal Mixed check, ensuring that a
// direct push of plain commits that collectively mix Specification-class
// and Implementation-class paths fails as Mixed per Appendix B.
//
// If any verified merge commit's diff or any plain non-merge run is
// Mixed, EvaluateBatch returns immediately with Decision.Mixed true and
// Decision.OffendingCommit set to the offending commit (the verified
// merge commit itself, or the earliest commit in a plain run whose
// cumulative diff from the baseline became Mixed), without evaluating the
// rest of the spine. Otherwise it returns the deterministically selected
// profile for the union of every commit's changed paths:
// ProfileImplementation if any commit touched an Implementation-class
// path, otherwise ProfileSpecification. Decide's own Mixed check is
// deliberately not reapplied to that union: independent pull requests
// merged in the same push may together span both classes without any one
// of them mixing classes itself, and that must select a profile, not
// fail the split gate.
//
// If any commit along the first-parent spine is a parentless (root)
// commit (only possible with disconnected or orphan history),
// EvaluateBatch errors and fails closed, as a parentless commit cannot
// be diffed against a first parent or resolved to a prior baseline.
//
// The returned paths are the union of every commit's changed paths across
// the batch, or, when Decision.Mixed is true, only the offending commit's
// own changed paths -- the full union is not relevant to that diagnostic.
//
// When base and HEAD produce an empty first-parent spine (base is a
// descendant of HEAD along HEAD's first-parent chain, or base equals HEAD
// with Options.AllowSelfComparison), EvaluateBatch falls back to the
// single merge-base diff Evaluate uses, so a caller is never left with a
// vacuously unmixed empty batch.
//
// EvaluateBatch applies the same base validation and self-comparison
// guard as ChangedPaths (Options.AllowSelfComparison); Options.IsPullRequest
// is passed through to ChangedPaths if EvaluateBatch falls back to a single
// diff on an empty spine.
func EvaluateBatch(dir, base string, opts Options) (Decision, []string, error) {
	baseCommit, headCommit, err := resolveComparisonCommits(dir, base, opts)
	if err != nil {
		return Decision{}, nil, err
	}
	spine, err := firstParentSpine(dir, baseCommit, headCommit)
	if err != nil {
		return Decision{}, nil, err
	}
	if len(spine) == 0 {
		paths, err := ChangedPaths(dir, base, opts)
		if err != nil {
			return Decision{}, nil, err
		}
		return Decide(paths), paths, nil
	}
	return evaluateSpine(dir, baseCommit, spine)
}

type spineSegment struct {
	isMerge bool
	base    string
	commits []string
}

// evaluateSpine evaluates commits along the first-parent spine: verified
// merge commits are evaluated independently, while contiguous runs of
// plain non-merge commits are evaluated as a combined diff.
func evaluateSpine(dir, baseCommit string, spine []string) (Decision, []string, error) {
	segments, err := partitionSpine(dir, baseCommit, spine)
	if err != nil {
		return Decision{}, nil, err
	}
	return evaluateSegments(dir, segments)
}

// partitionSpine groups the first-parent spine into isolated merge commits
// and contiguous runs of plain non-merge commits with their respective baselines.
func partitionSpine(dir, baseCommit string, spine []string) ([]spineSegment, error) {
	var segments []spineSegment
	plainStart := -1
	plainBase := baseCommit
	for i, commit := range spine {
		isMerge, err := isMergeCommit(dir, commit)
		if err != nil {
			return nil, err
		}
		if isMerge {
			if plainStart != -1 {
				segments = append(segments, spineSegment{base: plainBase, commits: spine[plainStart:i]})
				plainStart = -1
			}
			segments = append(segments, spineSegment{isMerge: true, commits: []string{commit}})
			plainBase = commit
		} else if plainStart == -1 {
			plainStart = i
		}
	}
	if plainStart != -1 {
		segments = append(segments, spineSegment{base: plainBase, commits: spine[plainStart:]})
	}
	return segments, nil
}

// isMergeCommit reports whether commit has a second parent (a merge
// commit), by inspecting commit's parent hashes with a single
// gitcmd.ParentHashes call rather than resolving ^1 and ^2 separately. If
// commit has no first parent (a root commit), it errors to fail closed.
// A Git execution failure inspecting parents -- as distinct from commit
// simply lacking a second parent -- is also an error, so an unexpected
// failure (for example, a corrupt repository or a Git subprocess error)
// cannot be silently misread as a plain, non-merge commit.
func isMergeCommit(dir, commit string) (bool, error) {
	parents, err := gitcmd.ParentHashes(dir, commit)
	if err != nil {
		return false, fmt.Errorf("splitgate: cannot inspect parents of %s: %w", commit, err)
	}
	if len(parents) == 0 {
		return false, fmt.Errorf("splitgate: cannot resolve first parent of %s: root commit", commit)
	}
	if len(parents) < 2 {
		return false, nil
	}
	return true, nil
}

// evaluateSegments processes each spine segment and unions their unmixed paths.
// If any segment produces a Mixed decision, evaluateSegments short-circuits
// on that first Mixed segment and returns its decision and paths immediately.
func evaluateSegments(dir string, segments []spineSegment) (Decision, []string, error) {
	var union []string
	for _, seg := range segments {
		decision, paths, err := evaluateSegment(dir, seg)
		if err != nil {
			return Decision{}, nil, err
		}
		if decision.Mixed {
			return decision, paths, nil
		}
		union = append(union, paths...)
	}
	deduped := deduplicateStrings(union)
	return decideUnion(deduped), deduped, nil
}

// deduplicateStrings returns a slice containing the unique elements of items,
// preserving their first-seen order.
func deduplicateStrings(items []string) []string {
	seen := make(map[string]struct{}, len(items))
	result := make([]string, 0, len(items))
	for _, item := range items {
		if _, ok := seen[item]; !ok {
			seen[item] = struct{}{}
			result = append(result, item)
		}
	}
	return result
}

// evaluateSegment evaluates an isolated merge commit or a plain non-merge run.
func evaluateSegment(dir string, seg spineSegment) (Decision, []string, error) {
	if seg.isMerge {
		return evaluateBatchCommit(dir, seg.commits[0])
	}
	return evaluatePlainRun(dir, seg.base, seg.commits)
}

// evaluatePlainRun diffs a contiguous run of plain (non-merge) commits
// from their baseline to the tip of the run and evaluates the result with
// Decide. If the combined diff is Mixed, it delegates to
// findOffendingPlainCommit to identify the earliest commit in the run
// whose cumulative diff from base turned Mixed (the first point along
// the run at which cumulative state became Mixed) as the offending commit.
func evaluatePlainRun(dir, base string, commits []string) (Decision, []string, error) {
	tip := commits[len(commits)-1]
	out, err := gitcmd.Output(dir, "diff-tree", "-r", "--name-only", "--no-commit-id", "--no-renames", "--no-ext-diff", "-z", base, tip)
	if err != nil {
		return Decision{}, nil, fmt.Errorf("splitgate: cannot diff plain spine run from %s to %s: %w", base, tip, err)
	}
	paths := splitNULTerminated(out)
	decision := Decide(paths)
	if !decision.Mixed {
		return decision, paths, nil
	}
	if len(commits) == 1 {
		return Decision{Mixed: true, OffendingCommit: commits[0]}, paths, nil
	}
	return findOffendingPlainCommit(dir, base, commits)
}

// findOffendingPlainCommit finds the earliest commit in a plain run whose
// cumulative diff from base produces a Mixed decision (the first point
// along the run at which cumulative state became Mixed).
func findOffendingPlainCommit(dir, base string, commits []string) (Decision, []string, error) {
	for _, commit := range commits {
		out, err := gitcmd.Output(dir, "diff-tree", "-r", "--name-only", "--no-commit-id", "--no-renames", "--no-ext-diff", "-z", base, commit)
		if err != nil {
			return Decision{}, nil, fmt.Errorf("splitgate: cannot diff plain commit %s against %s: %w", commit, base, err)
		}
		paths := splitNULTerminated(out)
		if Decide(paths).Mixed {
			return Decision{Mixed: true, OffendingCommit: commit}, paths, nil
		}
	}
	tip := commits[len(commits)-1]
	return Decision{}, nil, fmt.Errorf("splitgate: internal error: plain spine run from %s to %s was reported Mixed but no prefix diff was Mixed", base, tip)
}

// evaluateBatchCommit diffs commit against its own first parent and
// classifies the result, the per-commit isolation EvaluateBatch applies
// to verified merge commits along the first-parent spine.
func evaluateBatchCommit(dir, commit string) (Decision, []string, error) {
	parent, err := gitcmd.ResolveCommit(dir, commit+"^1")
	if err != nil {
		return Decision{}, nil, fmt.Errorf("splitgate: cannot resolve first parent of %s: %w", commit, err)
	}
	out, err := gitcmd.Output(dir, "diff-tree", "-r", "--name-only", "--no-commit-id", "--no-renames", "--no-ext-diff", "-z", parent, commit)
	if err != nil {
		return Decision{}, nil, fmt.Errorf("splitgate: cannot diff commit %s against its first parent: %w", commit, err)
	}
	paths := splitNULTerminated(out)
	decision := Decide(paths)
	if decision.Mixed {
		return Decision{Mixed: true, OffendingCommit: commit}, paths, nil
	}
	return decision, paths, nil
}

// decideUnion selects the profile for the union of changed paths across a
// batch whose individual commits are already known not to mix classes.
// See EvaluateBatch's doc comment for why Decide's Mixed check is not
// reapplied here.
func decideUnion(paths []string) Decision {
	evaluation := taxonomy.Evaluate(paths)
	if len(evaluation.Paths[taxonomy.ClassImplementation]) > 0 {
		return Decision{Profile: ProfileImplementation}
	}
	if len(evaluation.Paths[taxonomy.ClassSpecification]) > 0 {
		return Decision{Profile: ProfileSpecification}
	}
	return Decision{Profile: ProfileImplementation}
}

// firstParentSpine returns the commits reachable from head along its
// first-parent chain but not from base, oldest first: git rev-list
// --first-parent --reverse base..head.
func firstParentSpine(dir, base, head string) ([]string, error) {
	out, err := gitcmd.Output(dir, "rev-list", "--first-parent", "--reverse", base+".."+head)
	if err != nil {
		return nil, fmt.Errorf("splitgate: cannot list first-parent spine from %q to HEAD: %w", base, err)
	}
	trimmed := strings.TrimSpace(string(out))
	if trimmed == "" {
		return nil, nil
	}
	return strings.Split(trimmed, "\n"), nil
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
