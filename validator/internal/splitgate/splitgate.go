// Package splitgate implements the always-running split gate and
// deterministic check-profile selector described in the "Check profiles"
// and "Appendix B: Reference checks" sections of ProtoBotV2.md. It reads
// the paths that changed against a comparison base, classifies them with
// the shared path taxonomy (internal/taxonomy), and either fails the gate
// -- a diff containing both Specification-class and Implementation-class
// paths -- or deterministically selects the specification or
// implementation profile. Process-class paths may accompany either class
// and never cause the gate to fail or affect profile selection.
//
// The package is deterministic and network-free, like the rest of the
// validator: ChangedPaths only invokes a local Git command against the
// given checkout.
package splitgate

import (
	"bytes"
	"fmt"
	"strings"

	"github.com/redhat-et/protobot/validator/internal/gitcmd"
	"github.com/redhat-et/protobot/validator/internal/taxonomy"
)

// Profile identifies which downstream check profile a diff selects. The
// zero value is not a valid profile; it appears only on a Decision whose
// Mixed field is true, where the split gate fails and no profile is
// selected.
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

// Decision is the outcome of evaluating one diff's changed paths against
// the split gate.
type Decision struct {
	// Mixed is true when the diff contains both Specification-class and
	// Implementation-class paths. The split gate fails immediately in
	// that case, before any profile-specific check runs, and Profile is
	// the zero value: a diff that fails the gate selects no profile.
	Mixed bool
	// Profile is the deterministically selected check profile. It is set
	// only when Mixed is false.
	Profile Profile
}

// Decide evaluates paths with the shared taxonomy (taxonomy.Evaluate) and
// returns the split gate decision: immediate failure for a Mixed diff, or
// the deterministically selected profile.
//
// Callers must supply paths read with rename detection disabled over the
// merge-base diff, covering both sides of the comparison -- see
// taxonomy.Evaluate's doc comment for why: it is what lets a path renamed
// across the Specification/Implementation boundary be detected as Mixed
// from either side. ChangedPaths produces paths in this form.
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

// ChangedPaths returns the paths that differ between base and HEAD at dir,
// read with rename detection disabled (git diff-tree --no-renames) so a
// renamed file is reported as its separate old and new path rather than
// one renamed pair -- the form Decide (and the taxonomy.Evaluate it
// calls) requires.
//
// dir must be the root of a Git working tree, and base and HEAD must
// resolve to commits already present in that checkout. ChangedPaths
// compares committed state only: it does not inspect the index or
// uncommitted working-tree edits, matching the committed merge-base diff
// a CI checkout presents. ChangedPaths does not fetch or otherwise use
// the network.
//
// Pass the merge base of the comparison branches as base, not a branch
// tip: comparing against a branch tip would also report paths changed
// upstream of the fork point, which is not the "changed paths" the split
// gate evaluates.
func ChangedPaths(dir, base string) ([]string, error) {
	if strings.TrimSpace(base) == "" {
		return nil, fmt.Errorf("splitgate: base revision is required")
	}
	commit, err := resolveCommit(dir, base)
	if err != nil {
		return nil, fmt.Errorf("splitgate: comparison base %q is not a commit in %q: %w", base, dir, err)
	}
	out, err := gitOutput(dir, "diff-tree", "-r", "--name-only", "--no-commit-id", "--no-renames", "-z", commit, "HEAD")
	if err != nil {
		return nil, fmt.Errorf("splitgate: cannot diff against %q: %w", base, err)
	}
	return splitNULTerminated(out), nil
}

// Evaluate is the convenience entry point: it reads the changed paths
// between base and HEAD at dir (see ChangedPaths) and returns the split
// gate Decision for them.
func Evaluate(dir, base string) (Decision, error) {
	paths, err := ChangedPaths(dir, base)
	if err != nil {
		return Decision{}, err
	}
	return Decide(paths), nil
}

func resolveCommit(dir, ref string) (string, error) {
	out, err := gitOutput(dir, "rev-parse", "--verify", "--end-of-options", ref+"^{commit}")
	if err != nil {
		return "", err
	}
	commit := strings.TrimSpace(string(out))
	if commit == "" {
		return "", fmt.Errorf("not a commit")
	}
	return commit, nil
}

func splitNULTerminated(out []byte) []string {
	trimmed := bytes.TrimRight(out, "\x00")
	if len(trimmed) == 0 {
		return nil
	}
	parts := bytes.Split(trimmed, []byte{0})
	paths := make([]string, 0, len(parts))
	for _, part := range parts {
		paths = append(paths, string(part))
	}
	return paths
}

func gitOutput(dir string, args ...string) ([]byte, error) {
	cmd := gitcmd.Command(append([]string{"-C", dir}, args...)...)
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	out, err := cmd.Output()
	if err != nil {
		if msg := strings.TrimSpace(stderr.String()); msg != "" {
			return nil, fmt.Errorf("%w: %s", err, msg)
		}
		return nil, err
	}
	return out, nil
}
