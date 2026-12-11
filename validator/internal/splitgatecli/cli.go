// Package splitgatecli is the command line of split-gate:
//
//	split-gate --target PATH --base REF [--allow-self-comparison] [--pull-request]
//	split-gate --target PATH --base REF [--allow-self-comparison] --batch
//	split-gate --paths PATH [--paths PATH ...]
//	split-gate --help
//	split-gate -h
//
// The process is deterministic and network-free. It either reads the
// paths that changed between the merge base of --base and HEAD at
// --target, or classifies the paths given with --paths directly. With
// --pull-request on a merge-commit HEAD (a synthetic pull request merge
// commit), it reads the paths changed by the pull request itself
// (HEAD^1 against HEAD) instead of the merge-base diff. With --batch, it
// diffs verified merge commits along the first-parent spine between
// --base and HEAD against their own first parent and runs of consecutive
// plain (non-merge) commits as combined ranges from their baseline, so
// a push that delivers more than one independently reviewed pull request
// in a single event (for example, through GitHub Merge Queue or
// concurrent fast merges) is not falsely reported as Mixed
// (redhat-et/ProtoBot#963); see splitgate.EvaluateBatch. It classifies
// the resulting paths with the
// shared taxonomy, reports the split gate decision and the selected
// check profile as one JSON object on standard output, and never
// contacts a tracker, a network service, or a daemon.
package splitgatecli

import (
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"strings"

	"github.com/redhat-et/protobot/validator/internal/splitgate"
	"github.com/redhat-et/protobot/validator/internal/taxonomy"
)

// Exit statuses.
const (
	exitOK      = 0
	exitFailure = 1
	exitUsage   = 2
)

const usage = `usage:
  split-gate --target PATH --base REF [--allow-self-comparison] [--pull-request]
  split-gate --target PATH --base REF [--allow-self-comparison] --batch
  split-gate --paths PATH [--paths PATH ...]
  split-gate --help
  split-gate -h

  --target PATH              checkout directory to read changed paths from
  --base REF                 comparison base; the merge base with HEAD is used
  --allow-self-comparison    allow --base to resolve to the target checkout HEAD
  --pull-request             isolate the pull request diff (HEAD^1 against HEAD)
                             when HEAD is a merge commit
  --batch                    evaluate the first-parent spine between --base and
                             HEAD (merge commits independently, plain runs as
                             combined ranges), for a push that may deliver more
                             than one pull request
  --paths PATH               classify PATH directly; repeat for several paths
`

type options struct {
	target              string
	base                string
	allowSelfComparison bool
	pullRequest         bool
	batch               bool
	paths               pathList
}

type pathList []string

func (paths *pathList) String() string {
	return strings.Join(*paths, ",")
}

func (paths *pathList) Set(value string) error {
	*paths = append(*paths, value)
	return nil
}

// classification is the JSON document written to standard output. The
// three class fields are always present; an absent class is an empty
// array, never null. Commit is present only for a --batch run whose
// Decision.Mixed is true, naming the offending commit.
type classification struct {
	Mixed   bool       `json:"mixed"`
	Profile string     `json:"profile"`
	Paths   classPaths `json:"paths"`
	Commit  string     `json:"commit,omitempty"`
}

type classPaths struct {
	Specification  []string `json:"specification"`
	Process        []string `json:"process"`
	Implementation []string `json:"implementation"`
}

// Run executes the split-gate command line and returns the exit status.
func Run(args []string, stdout, stderr io.Writer) int {
	opts, help, err := parseArgs(args)
	if err != nil {
		return usageError(stderr, err.Error())
	}
	if help {
		_, _ = io.WriteString(stdout, usage)
		return exitOK
	}

	if len(opts.paths) > 0 {
		if opts.target != "" || opts.base != "" || opts.pullRequest || opts.batch {
			return usageError(stderr, "--paths cannot be combined with --target, --base, --pull-request, or --batch")
		}
		return report(opts.paths, stdout, stderr)
	}

	if message := validateDiffOptions(opts); message != "" {
		return usageError(stderr, message)
	}
	return runDiff(opts, stdout, stderr)
}

// validateDiffOptions returns a usage error message for an invalid
// --target/--base invocation, or the empty string when opts is valid.
func validateDiffOptions(opts options) string {
	if opts.target == "" {
		return "--target is required"
	}
	if opts.base == "" {
		return "--base is required"
	}
	if opts.batch && opts.pullRequest {
		return "--batch cannot be combined with --pull-request"
	}
	return ""
}

// runDiff reads the changed paths for a validated --target/--base
// invocation (see validateDiffOptions) and reports the split gate
// decision.
func runDiff(opts options, stdout, stderr io.Writer) int {
	if opts.batch {
		decision, paths, err := splitgate.EvaluateBatch(
			opts.target,
			opts.base,
			splitgate.Options{AllowSelfComparison: opts.allowSelfComparison},
		)
		if err != nil {
			return fail(stderr, err.Error())
		}
		return reportDecision(decision, paths, stdout, stderr)
	}

	paths, err := splitgate.ChangedPaths(
		opts.target,
		opts.base,
		splitgate.Options{
			AllowSelfComparison: opts.allowSelfComparison,
			IsPullRequest:       opts.pullRequest,
		},
	)
	if err != nil {
		return fail(stderr, err.Error())
	}
	return report(paths, stdout, stderr)
}

func parseArgs(args []string) (options, bool, error) {
	var opts options
	flags := flag.NewFlagSet("split-gate", flag.ContinueOnError)
	flags.SetOutput(io.Discard)
	flags.StringVar(&opts.target, "target", "", "checkout directory")
	flags.StringVar(&opts.base, "base", "", "comparison base")
	flags.BoolVar(&opts.allowSelfComparison, "allow-self-comparison", false, "allow base equal to HEAD")
	flags.BoolVar(&opts.pullRequest, "pull-request", false, "isolate the pull request diff when HEAD is a merge commit")
	flags.BoolVar(&opts.batch, "batch", false, "evaluate first-parent spine between --base and HEAD (merge commits independently, plain runs combined)")
	flags.Var(&opts.paths, "paths", "path to classify")

	if err := flags.Parse(args); err != nil {
		if errors.Is(err, flag.ErrHelp) {
			return options{}, true, nil
		}
		return options{}, false, err
	}
	if flags.NArg() > 0 {
		return options{}, false, fmt.Errorf("unexpected argument %q", flags.Arg(0))
	}
	return opts, false, nil
}

func report(paths []string, stdout, stderr io.Writer) int {
	return reportDecision(splitgate.Decide(paths), paths, stdout, stderr)
}

// reportDecision writes the classification document for decision and
// paths and returns the exit status. paths is the diagnostic path list
// backing decision: the batch union in a successful --batch run, the
// offending commit's own paths in a Mixed --batch run, or the plain
// changed-paths list otherwise.
func reportDecision(decision splitgate.Decision, paths []string, stdout, stderr io.Writer) int {
	evaluation := taxonomy.Evaluate(paths)

	document := classification{
		Mixed:   decision.Mixed,
		Profile: string(decision.Profile),
		Paths: classPaths{
			Specification:  nonNil(evaluation.Paths[taxonomy.ClassSpecification]),
			Process:        nonNil(evaluation.Paths[taxonomy.ClassProcess]),
			Implementation: nonNil(evaluation.Paths[taxonomy.ClassImplementation]),
		},
		Commit: decision.OffendingCommit,
	}
	encoded, err := json.Marshal(document)
	if err != nil {
		return fail(stderr, fmt.Sprintf("cannot encode the result: %s", err))
	}
	if _, err := fmt.Fprintf(stdout, "%s\n", encoded); err != nil {
		return fail(stderr, fmt.Sprintf("cannot write the result: %s", err))
	}

	if decision.Mixed {
		message := "split-gate: diff mixes Specification-class and Implementation-class paths"
		if decision.OffendingCommit != "" {
			message = fmt.Sprintf("%s (commit %s)", message, decision.OffendingCommit)
		}
		_, _ = fmt.Fprintln(stderr, message)
		return exitFailure
	}
	return exitOK
}

func nonNil(paths []string) []string {
	if paths == nil {
		return []string{}
	}
	return paths
}

func usageError(stderr io.Writer, message string) int {
	_, _ = fmt.Fprintf(stderr, "split-gate: %s\n", message)
	return exitUsage
}

func fail(stderr io.Writer, message string) int {
	_, _ = fmt.Fprintf(stderr, "split-gate: %s\n", message)
	return exitUsage
}
