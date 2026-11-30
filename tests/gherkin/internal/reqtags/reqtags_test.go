package reqtags

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
)

func writeFile(t *testing.T, dir, relPath, content string) {
	t.Helper()
	full := filepath.Join(dir, filepath.FromSlash(relPath))
	if err := os.MkdirAll(filepath.Dir(full), 0o755); err != nil {
		t.Fatalf("mkdir: %s", err)
	}
	if err := os.WriteFile(full, []byte(content), 0o644); err != nil {
		t.Fatalf("write: %s", err)
	}
}

func TestExtractFeatureTagsReadsFeatureLevelTag(t *testing.T) {
	dir := t.TempDir()
	writeFile(t, dir, "health.feature", `@req:REQ-API-00001
Feature: Health endpoint

  Scenario: Returns ok
    Given a request
`)

	tags, err := ExtractFeatureTags(dir)
	if err != nil {
		t.Fatalf("ExtractFeatureTags: %s", err)
	}
	if len(tags) != 1 {
		t.Fatalf("tags=%v", tags)
	}
	if got := tags[0].RequirementIDs; len(got) != 1 || got[0] != "REQ-API-00001" {
		t.Fatalf("RequirementIDs=%v", got)
	}
	if tags[0].Name != "Health endpoint" {
		t.Fatalf("Name=%q", tags[0].Name)
	}
}

func TestExtractFeatureTagsIgnoresScenarioLevelTag(t *testing.T) {
	dir := t.TempDir()
	writeFile(t, dir, "health.feature", `Feature: Health endpoint

  @req:REQ-API-00001
  Scenario: Returns ok
    Given a request
`)

	tags, err := ExtractFeatureTags(dir)
	if err != nil {
		t.Fatalf("ExtractFeatureTags: %s", err)
	}
	if len(tags) != 1 || len(tags[0].RequirementIDs) != 0 {
		t.Fatalf("Scenario-level tag must not count as Feature-level: %v", tags)
	}
}

func TestExtractFeatureTagsRejectsMultipleReqTags(t *testing.T) {
	dir := t.TempDir()
	writeFile(t, dir, "multi.feature", `@req:REQ-API-00002 @req:REQ-API-00001
Feature: Multiple associations
`)

	_, err := ExtractFeatureTags(dir)
	if err == nil {
		t.Fatalf("ExtractFeatureTags: expected error for multiple @req tags, got nil")
	}
}

func TestExtractFeatureTagsRejectsDuplicateReqTags(t *testing.T) {
	dir := t.TempDir()
	writeFile(t, dir, "dup.feature", `@req:REQ-API-00001 @req:REQ-API-00001
Feature: Duplicate associations
`)

	_, err := ExtractFeatureTags(dir)
	if err == nil {
		t.Fatalf("ExtractFeatureTags: expected error for duplicate @req tags, got nil")
	}
}

func TestExtractFeatureTagsIgnoresMalformedAndEmptyReqTag(t *testing.T) {
	dir := t.TempDir()
	writeFile(t, dir, "empty.feature", `@req:
Feature: Empty tag

  Scenario: Returns ok
    Given a request
`)
	writeFile(t, dir, "mixed.feature", `@req: @req:REQ-API-00001
Feature: Mixed empty and valid tag

  Scenario: Returns ok
    Given a request
`)

	tags, err := ExtractFeatureTags(dir)
	if err != nil {
		t.Fatalf("ExtractFeatureTags: %s", err)
	}
	if len(tags) != 2 {
		t.Fatalf("tags=%v, want 2 feature files", tags)
	}
	if len(tags[0].RequirementIDs) != 0 {
		t.Fatalf("empty.feature RequirementIDs=%v, want empty", tags[0].RequirementIDs)
	}
	if got := tags[1].RequirementIDs; len(got) != 1 || got[0] != "REQ-API-00001" {
		t.Fatalf("mixed.feature RequirementIDs=%v, want [REQ-API-00001]", got)
	}
}

func TestExtractFeatureTagsURIMatchesRunnerConvention(t *testing.T) {
	dir := t.TempDir()
	writeFile(t, dir, "nested/health.feature", `@req:REQ-API-00001
Feature: Health endpoint
`)

	tags, err := ExtractFeatureTags(dir)
	if err != nil {
		t.Fatalf("ExtractFeatureTags: %s", err)
	}
	wantSuffix := "nested/health.feature"
	if len(tags) != 1 || tags[0].URI == "" || tags[0].URI[len(tags[0].URI)-len(wantSuffix):] != wantSuffix {
		t.Fatalf("URI=%q, want suffix %q", tags[0].URI, wantSuffix)
	}
}

func TestParseCucumberReportComputesWorstStepStatus(t *testing.T) {
	path := filepath.Join(t.TempDir(), "report.json")
	if err := os.WriteFile(path, []byte(`[
		{
			"uri": "features/health.feature",
			"name": "Health endpoint",
			"elements": [
				{
					"name": "Passing",
					"type": "scenario",
					"steps": [{"result": {"status": "passed"}}]
				},
				{
					"name": "Failing",
					"type": "scenario",
					"steps": [
						{"result": {"status": "passed"}},
						{"result": {"status": "failed"}},
						{"result": {"status": "skipped"}}
					]
				},
				{
					"name": "A background, not a scenario",
					"type": "background",
					"steps": [{"result": {"status": "passed"}}]
				}
			]
		}
	]`), 0o644); err != nil {
		t.Fatalf("write report: %s", err)
	}

	statuses, err := ParseCucumberReport(path)
	if err != nil {
		t.Fatalf("ParseCucumberReport: %s", err)
	}
	if len(statuses) != 2 {
		t.Fatalf("statuses=%v (background elements must be excluded)", statuses)
	}
	if statuses[0].Scenario != "Failing" || statuses[0].Status != "failed" {
		t.Fatalf("statuses[0]=%+v, want Failing/failed", statuses[0])
	}
	if statuses[1].Scenario != "Passing" || statuses[1].Status != "passed" {
		t.Fatalf("statuses[1]=%+v, want Passing/passed", statuses[1])
	}
}

func TestBuildJoinsTagsWithStatusByURI(t *testing.T) {
	features := []FeatureTags{
		{URI: "features/health.feature", Name: "Health endpoint", RequirementIDs: []string{"REQ-API-00001"}},
		{URI: "features/untested.feature", Name: "Untested requirement", RequirementIDs: []string{"REQ-API-00002"}},
	}
	statuses := []ScenarioStatus{
		{URI: "features/health.feature", Scenario: "Returns ok", Status: "passed"},
	}

	associations := Build(features, statuses)
	if len(associations) != 2 {
		t.Fatalf("associations=%v", associations)
	}
	if associations[0].RequirementID != "REQ-API-00001" || associations[0].Status != "passed" || associations[0].Scenario != "Returns ok" {
		t.Fatalf("associations[0]=%+v", associations[0])
	}
	if associations[1].RequirementID != "REQ-API-00002" || associations[1].Status != StatusMissing || associations[1].Scenario != "" {
		t.Fatalf("associations[1]=%+v, want StatusMissing with no recorded execution", associations[1])
	}
}

func TestBuildEmitsOneAssociationPerScenario(t *testing.T) {
	features := []FeatureTags{
		{URI: "features/single.feature", Name: "Single association", RequirementIDs: []string{"REQ-API-00001"}},
	}
	statuses := []ScenarioStatus{
		{URI: "features/single.feature", Scenario: "First scenario", Status: "passed"},
		{URI: "features/single.feature", Scenario: "Second scenario", Status: "passed"},
	}

	associations := Build(features, statuses)
	if len(associations) != 2 {
		t.Fatalf("associations=%v, want 2 entries", associations)
	}
	if associations[0].RequirementID != "REQ-API-00001" || associations[1].RequirementID != "REQ-API-00001" {
		t.Fatalf("associations=%v, want both associated with REQ-API-00001", associations)
	}
}

func TestParseCucumberReportNormalizesURI(t *testing.T) {
	path := filepath.Join(t.TempDir(), "report.json")
	if err := os.WriteFile(path, []byte(`[
		{
			"uri": "./features/health.feature",
			"name": "Health endpoint",
			"elements": [
				{
					"name": "Passing",
					"type": "scenario",
					"steps": [{"result": {"status": "passed"}}]
				}
			]
		}
	]`), 0o644); err != nil {
		t.Fatalf("write report: %s", err)
	}

	statuses, err := ParseCucumberReport(path)
	if err != nil {
		t.Fatalf("ParseCucumberReport: %s", err)
	}
	if len(statuses) != 1 {
		t.Fatalf("statuses=%v, want 1", statuses)
	}
	if statuses[0].URI != "features/health.feature" {
		t.Fatalf("statuses[0].URI=%q, want 'features/health.feature'", statuses[0].URI)
	}
}

func TestEndToEndSingleFeatureNonCleanPathMatchesStatus(t *testing.T) {
	dir := t.TempDir()
	origWd, err := os.Getwd()
	if err != nil {
		t.Fatalf("getwd: %s", err)
	}
	if err := os.Chdir(dir); err != nil {
		t.Fatalf("chdir: %s", err)
	}
	defer func() { _ = os.Chdir(origWd) }()

	writeFile(t, dir, "features/sample.feature", `@req:REQ-TEST-00001
Feature: Sample feature
  Scenario: Passing scenario
    Given something
`)
	reportPath := filepath.Join(dir, "report.json")
	reportContent := `[
		{
			"uri": "./features/sample.feature",
			"name": "Sample feature",
			"elements": [
				{
					"name": "Passing scenario",
					"type": "scenario",
					"steps": [{"result": {"status": "passed"}}]
				}
			]
		}
	]`
	if err := os.WriteFile(reportPath, []byte(reportContent), 0o644); err != nil {
		t.Fatalf("write report: %s", err)
	}

	features, err := ExtractFeatureTags("./features/sample.feature")
	if err != nil {
		t.Fatalf("ExtractFeatureTags: %s", err)
	}
	statuses, err := ParseCucumberReport(reportPath)
	if err != nil {
		t.Fatalf("ParseCucumberReport: %s", err)
	}
	associations := Build(features, statuses)
	if len(associations) != 1 {
		t.Fatalf("associations=%v, want 1 entry", associations)
	}
	if associations[0].Status != "passed" {
		t.Fatalf("associations[0].Status=%q, want 'passed' (not 'missing')", associations[0].Status)
	}
}

func TestBuildEmptyFeaturesReturnsEmptySliceNotNil(t *testing.T) {
	associations := Build(nil, nil)
	if associations == nil {
		t.Fatal("Build returned nil slice, want non-nil empty slice")
	}
	if len(associations) != 0 {
		t.Fatalf("associations=%v, want empty", associations)
	}
	data, err := json.Marshal(associations)
	if err != nil {
		t.Fatalf("json.Marshal: %s", err)
	}
	if string(data) != "[]" {
		t.Fatalf("json=%q, want '[]'", string(data))
	}
}
