// Command extract-req-tags deterministically associates Gherkin feature
// files under a features directory with the requirement IDs their
// Feature-level @req:<ID> tags name, and, when given a Cucumber JSON
// execution report from cmd/run-features, with each associated
// scenario's recorded status. See tests/gherkin/README.md.
package main

import (
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"os"

	"github.com/redhat-et/protobot/tests/gherkin/internal/reqtags"
)

func main() {
	os.Exit(run(os.Args[1:], os.Stdout, os.Stderr))
}

func run(args []string, stdout, stderr io.Writer) int {
	set := flag.NewFlagSet("extract-req-tags", flag.ContinueOnError)
	set.SetOutput(stderr)
	featuresPath := set.String("features", "features", "directory or .feature file to scan (relative paths resolve from tests/gherkin)")
	reportPath := set.String("report", "", "optional Cucumber JSON execution report from run-features --report")
	if err := set.Parse(args); err != nil {
		return 2
	}

	features, err := reqtags.ExtractFeatureTags(*featuresPath)
	if err != nil {
		_, _ = fmt.Fprintln(stderr, err)
		return 1
	}

	var statuses []reqtags.ScenarioStatus
	if *reportPath != "" {
		statuses, err = reqtags.ParseCucumberReport(*reportPath)
		if err != nil {
			_, _ = fmt.Fprintln(stderr, err)
			return 1
		}
	}

	associations := reqtags.Build(features, statuses)
	encoder := json.NewEncoder(stdout)
	encoder.SetIndent("", "  ")
	if err := encoder.Encode(associations); err != nil {
		_, _ = fmt.Fprintln(stderr, err)
		return 1
	}
	return 0
}
