// Package reqtags deterministically associates Gherkin feature files with
// the requirement IDs they demonstrate and, when a test-execution report
// is available, with the recorded status of each associated scenario.
//
// Tag extraction reads the Feature-level tag block directly from each
// .feature file (one requirement per file, per
// docs/architecture/ProtoBotV2.md "Tests and requirement evidence
// report"), independent of any one Gherkin runner's own tag bookkeeping.
// Execution status comes from a Cucumber JSON report produced by
// cmd/run-features --report, matched back to each association by feature
// URI.
package reqtags

import (
	"bufio"
	"encoding/json"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"sort"
	"strings"
)

// StatusMissing marks an association with no recorded test execution: no
// report was supplied, or the report has no entry for the feature's URI.
// ProtoBotV2.md treats a missing test as an untested implementation gap.
//
// Note: StatusMissing currently conflates a feature with no test execution
// report with a feature that has an execution report but no matching scenarios.
// The evidence-report contract in ProtoBotV2.md separates these concepts;
// distinguishing them in the report is tracked in issue #379.
const StatusMissing = "missing"

// FeatureTags is one feature file's Feature-level @req:<ID> association,
// read structurally from the file itself.
type FeatureTags struct {
	URI            string   // path to the .feature file, relative to the features root
	Name           string   // text after "Feature:"
	RequirementIDs []string // sorted, de-duplicated @req:<ID> values
}

// ScenarioStatus is one scenario's recorded execution status, read from a
// Cucumber JSON report.
type ScenarioStatus struct {
	URI      string
	Scenario string
	Status   string
}

// Association is one requirement ID's connection to one collected
// scenario (or, with StatusMissing, to a feature with no recorded
// execution) and its status.
type Association struct {
	RequirementID string `json:"requirement_id"`
	Feature       string `json:"feature"`
	URI           string `json:"uri"`
	Scenario      string `json:"scenario,omitempty"`
	Status        string `json:"status"`
}

// ExtractFeatureTags walks dir for *.feature files, sorted by path, and
// reads each one's Feature-level @req:<ID> tags. A feature file with no
// @req tag is returned with an empty RequirementIDs slice so callers can
// still see it was scanned.
//
// Each FeatureTags.URI is dir joined with the file's path under dir (for
// example, "features/cli_validate.feature" for dir "features"), matching
// the URI a Cucumber JSON report produced by running godog against the
// same dir records, so Build can join on it directly.
func ExtractFeatureTags(dir string) ([]FeatureTags, error) {
	var paths []string
	err := filepath.WalkDir(dir, func(path string, entry fs.DirEntry, walkErr error) error {
		if walkErr != nil {
			return walkErr
		}
		if entry.IsDir() {
			return nil
		}
		if filepath.Ext(entry.Name()) == ".feature" {
			paths = append(paths, path)
		}
		return nil
	})
	if err != nil {
		return nil, fmt.Errorf("reqtags: cannot walk %s: %w", dir, err)
	}
	sort.Strings(paths)

	tags := make([]FeatureTags, 0, len(paths))
	for _, path := range paths {
		uri := filepath.ToSlash(filepath.Clean(path))
		tag, scanErr := scanFeatureFile(path, uri)
		if scanErr != nil {
			return nil, scanErr
		}
		tags = append(tags, tag)
	}
	return tags, nil
}

// scanFeatureFile reads the Feature-level tag block: the run of lines
// starting with "@" immediately preceding the "Feature:" keyword line.
// Tags on any other line (Scenario-level, Examples-level) are not
// Feature-level and are ignored, matching one-requirement-per-file
// convention.
func scanFeatureFile(path, uri string) (FeatureTags, error) {
	file, err := os.Open(path)
	if err != nil {
		return FeatureTags{}, fmt.Errorf("reqtags: cannot read %s: %w", uri, err)
	}
	defer func() { _ = file.Close() }()

	scanner := bufio.NewScanner(file)
	scanner.Buffer(make([]byte, 0, 64*1024), 1<<20)

	seen := map[string]struct{}{}
	var ids []string
	var pendingTagLines []string
	name := ""
	for scanner.Scan() {
		trimmed := strings.TrimSpace(scanner.Text())
		switch {
		case trimmed == "":
			continue
		case strings.HasPrefix(trimmed, "@"):
			pendingTagLines = append(pendingTagLines, trimmed)
		case strings.HasPrefix(trimmed, "#"):
			continue
		case strings.HasPrefix(trimmed, "Feature:"):
			name = strings.TrimSpace(strings.TrimPrefix(trimmed, "Feature:"))
			var rawReqTags []string
			for _, line := range pendingTagLines {
				for _, field := range strings.Fields(line) {
					id, ok := strings.CutPrefix(field, "@req:")
					// Malformed or empty tags (e.g. "@req:" with no ID) are
					// intentionally ignored here as a scoping decision; structural
					// validation of requirement tags lives in validator/internal/testtags.
					if !ok || id == "" {
						continue
					}
					rawReqTags = append(rawReqTags, field)
					if _, dup := seen[id]; dup {
						continue
					}
					seen[id] = struct{}{}
					ids = append(ids, id)
				}
			}
			if len(rawReqTags) > 1 {
				return FeatureTags{}, fmt.Errorf("reqtags: %s: feature carries multiple @req tags (%s); under the Gherkin MVP a Feature carries exactly one @req:<ID> tag", uri, strings.Join(rawReqTags, ", "))
			}
			// The Feature-level tag block ends at the Feature line; stop
			// scanning so Scenario-level tags are never mistaken for it.
			sort.Strings(ids)
			if err := scanner.Err(); err != nil {
				return FeatureTags{}, fmt.Errorf("reqtags: cannot scan %s: %w", uri, err)
			}
			return FeatureTags{URI: uri, Name: name, RequirementIDs: ids}, nil
		default:
			// A non-tag, non-blank, non-comment line before any "Feature:"
			// keyword means the pending tags (if any) are not at Feature
			// level after all; reset so they are not misattributed.
			pendingTagLines = nil
		}
	}
	if err := scanner.Err(); err != nil {
		return FeatureTags{}, fmt.Errorf("reqtags: cannot scan %s: %w", uri, err)
	}
	return FeatureTags{URI: uri, Name: name, RequirementIDs: ids}, nil
}

// cucumberReport mirrors the subset of the Cucumber JSON schema godog's
// "cucumber" formatter emits that this package needs.
type cucumberReport []struct {
	URI      string `json:"uri"`
	Name     string `json:"name"`
	Elements []struct {
		Name  string `json:"name"`
		Type  string `json:"type"`
		Steps []struct {
			Result struct {
				Status string `json:"status"`
			} `json:"result"`
		} `json:"steps"`
	} `json:"elements"`
}

// ParseCucumberReport reads a Cucumber JSON execution report and returns
// one ScenarioStatus per collected scenario (godog "scenario" elements;
// background elements are skipped, as they demonstrate no requirement on
// their own).
func ParseCucumberReport(path string) ([]ScenarioStatus, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, fmt.Errorf("reqtags: cannot read report %s: %w", path, err)
	}
	var report cucumberReport
	if err := json.Unmarshal(data, &report); err != nil {
		return nil, fmt.Errorf("reqtags: cannot parse report %s: %w", path, err)
	}

	var statuses []ScenarioStatus
	for _, feature := range report {
		for _, element := range feature.Elements {
			if element.Type != "scenario" {
				continue
			}
			statuses = append(statuses, ScenarioStatus{
				URI:      filepath.ToSlash(filepath.Clean(feature.URI)),
				Scenario: element.Name,
				Status:   scenarioStatus(element.Steps),
			})
		}
	}
	sort.SliceStable(statuses, func(i, j int) bool {
		if statuses[i].URI != statuses[j].URI {
			return statuses[i].URI < statuses[j].URI
		}
		return statuses[i].Scenario < statuses[j].Scenario
	})
	return statuses, nil
}

// statusPrecedence orders step statuses from worst to best so a
// scenario's overall status is its least favorable step: one failing
// step fails the scenario even if later steps were skipped as a result.
var statusPrecedence = []string{"failed", "ambiguous", "undefined", "pending", "skipped", "passed"}

func scenarioStatus(steps []struct {
	Result struct {
		Status string `json:"status"`
	} `json:"result"`
}) string {
	if len(steps) == 0 {
		return "undefined"
	}
	worst := len(statusPrecedence) - 1
	seenAny := false
	for _, step := range steps {
		for rank, candidate := range statusPrecedence {
			if step.Result.Status == candidate {
				seenAny = true
				if rank < worst {
					worst = rank
				}
				break
			}
		}
	}
	if !seenAny {
		return "undefined"
	}
	return statusPrecedence[worst]
}

// Build joins Feature-level tags with recorded scenario statuses into a
// deterministically ordered association list. A feature with no matching
// report entries (no report supplied, or the report has no scenarios for
// its URI) produces one Association per requirement ID with
// StatusMissing, so an untested association is still visible.
//
// Note: Build joins at feature-URI granularity. Scenarios filtered out by
// runner tag filters (e.g. --tags) do not appear in the execution report and
// therefore do not produce individual "missing" scenario entries; handling
// per-scenario filtering is deferred to issue #379.
func Build(features []FeatureTags, statuses []ScenarioStatus) []Association {
	byURI := map[string][]ScenarioStatus{}
	for _, status := range statuses {
		byURI[status.URI] = append(byURI[status.URI], status)
	}

	associations := make([]Association, 0)
	for _, feature := range features {
		for _, id := range feature.RequirementIDs {
			matches := byURI[feature.URI]
			if len(matches) == 0 {
				associations = append(associations, Association{
					RequirementID: id,
					Feature:       feature.Name,
					URI:           feature.URI,
					Status:        StatusMissing,
				})
				continue
			}
			for _, status := range matches {
				associations = append(associations, Association{
					RequirementID: id,
					Feature:       feature.Name,
					URI:           feature.URI,
					Scenario:      status.Scenario,
					Status:        status.Status,
				})
			}
		}
	}

	sort.SliceStable(associations, func(i, j int) bool {
		a, b := associations[i], associations[j]
		if a.RequirementID != b.RequirementID {
			return a.RequirementID < b.RequirementID
		}
		if a.URI != b.URI {
			return a.URI < b.URI
		}
		return a.Scenario < b.Scenario
	})
	return associations
}
