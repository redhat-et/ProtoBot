// Package splitgatecli is the command line of split-gate:
//
//	split-gate --target PATH --base REF [--allow-self-comparison] [--pull-request]
//	split-gate --paths PATH [--paths PATH ...]
//	split-gate --help
//	split-gate -h
//
// The process is deterministic and network-free. It either reads the
// paths that changed between the merge base of --base and HEAD at
// --target, or classifies the paths given with --paths directly. With
// --pull-request on a merge-commit HEAD (a synthetic pull request merge
// commit), it reads the paths changed by the pull request itself
// (HEAD^1 against HEAD) instead of the merge-base diff. It
// classifies them with the shared taxonomy, reports the split gate
// decision and the selected check profile as one JSON object on
// standard output, and never contacts a tracker, a network service, or
// a daemon.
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
  split-gate --paths PATH [--paths PATH ...]
  split-gate --help
  split-gate -h

  --target PATH              checkout directory to read changed paths from
  --base REF                 comparison base; the merge base with HEAD is used
  --allow-self-comparison    allow --base to resolve to the target checkout HEAD
  --pull-request             isolate the pull request diff (HEAD^1 against HEAD)
                             when HEAD is a merge commit
  --paths PATH               classify PATH directly; repeat for several paths
`

type options struct {
	target              string
	base                string
	allowSelfComparison bool
	pullRequest         bool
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
// array, never null.
type classification struct {
	Mixed   bool       `json:"mixed"`
	Profile string     `json:"profile"`
	Paths   classPaths `json:"paths"`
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
		if opts.target != "" || opts.base != "" || opts.pullRequest {
			return usageError(stderr, "--paths cannot be combined with --target, --base, or --pull-request")
		}
		return report(opts.paths, stdout, stderr)
	}

	if opts.target == "" {
		return usageError(stderr, "--target is required")
	}
	if opts.base == "" {
		return usageError(stderr, "--base is required")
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
	evaluation := taxonomy.Evaluate(paths)
	decision := splitgate.Decide(paths)

	document := classification{
		Mixed:   decision.Mixed,
		Profile: string(decision.Profile),
		Paths: classPaths{
			Specification:  nonNil(evaluation.Paths[taxonomy.ClassSpecification]),
			Process:        nonNil(evaluation.Paths[taxonomy.ClassProcess]),
			Implementation: nonNil(evaluation.Paths[taxonomy.ClassImplementation]),
		},
	}
	encoded, err := json.Marshal(document)
	if err != nil {
		return fail(stderr, fmt.Sprintf("cannot encode the result: %s", err))
	}
	if _, err := fmt.Fprintf(stdout, "%s\n", encoded); err != nil {
		return fail(stderr, fmt.Sprintf("cannot write the result: %s", err))
	}

	if decision.Mixed {
		_, _ = fmt.Fprintln(stderr, "split-gate: diff mixes Specification-class and Implementation-class paths")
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
