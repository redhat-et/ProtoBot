// Command run-features is the Gherkin test runner for tests/gherkin. It
// executes tagged .feature files with godog and, when --report is given,
// records per-scenario execution status as a Cucumber JSON report that
// cmd/extract-req-tags consumes to build the requirement association
// report. See tests/gherkin/README.md for conventions and commands.
package main

import (
	"flag"
	"fmt"
	"io"
	"os"

	"github.com/cucumber/godog"

	"github.com/redhat-et/protobot/tests/gherkin/internal/steps"
)

func main() {
	os.Exit(run(os.Args[1:], os.Stdout, os.Stderr))
}

func run(args []string, stdout, stderr io.Writer) int {
	defer steps.Cleanup()

	set := flag.NewFlagSet("run-features", flag.ContinueOnError)
	set.SetOutput(stderr)
	featuresPath := set.String("features", "features", "directory or .feature file to run (relative paths resolve from tests/gherkin)")
	reportPath := set.String("report", "", "optional path to write a Cucumber JSON execution report")
	tags := set.String("tags", "", `godog tag filter expression, e.g. "@req:REQ-VALIDATOR-00028"`)
	if err := set.Parse(args); err != nil {
		return 2
	}

	format := "pretty"
	if *reportPath != "" {
		format = "pretty,cucumber:" + *reportPath
	}

	suite := godog.TestSuite{
		TestSuiteInitializer: steps.InitializeTestSuite,
		ScenarioInitializer:  steps.InitializeScenario,
		Options: &godog.Options{
			Format: format,
			Paths:  []string{*featuresPath},
			Tags:   *tags,
			Output: stdout,
			Strict: true,
		},
	}

	status := suite.Run()
	if status != 0 {
		_, _ = fmt.Fprintf(stderr, "run-features: suite reported failures (exit %d)\n", status)
	}
	return status
}
