package specvalidation

import (
	"strings"
	"testing"

	"github.com/redhat-et/protobot/validator/internal/layout"
	"github.com/redhat-et/protobot/validator/internal/records"
	"github.com/redhat-et/protobot/validator/internal/revision"
	"github.com/redhat-et/protobot/validator/internal/testutil"
)

// invalidIDGuidanceSuffix is the remediation guidance that the validator
// appends to every "invalid requirement ID" diagnostic message. Table rows
// below reuse this constant instead of repeating the literal so that a
// wording change only requires updating the message in identifiers.go and
// this constant, not every table row.
const invalidIDGuidanceSuffix = "with an uppercase scope starting with a letter and consisting of hyphen-separated alphanumeric segments and a five-digit sequence."

func TestValidateRequirementIDs(t *testing.T) {
	cases := []struct {
		name         string
		ids          []idPath
		wantCodes    []string
		wantIDs      []string
		wantMessages []string
	}{
		{
			name: "compliant ids",
			ids: []idPath{
				{path: "spec/requirements/REQ-CORE-00001.yaml", id: "REQ-CORE-00001"},
				{path: "spec/requirements/REQ-API-00042.yaml", id: "REQ-API-00042"},
			},
		},
		{
			name: "lowercase scope",
			ids: []idPath{
				{path: "spec/requirements/bad.yaml", id: "REQ-api-00001"},
			},
			wantCodes: []string{CodeInvalidID},
			wantIDs:   []string{"REQ-api-00001"},
			wantMessages: []string{
				`Requirement ID "REQ-api-00001" is invalid. Use REQ-<SCOPE>-<NNNNN> ` + invalidIDGuidanceSuffix,
			},
		},
		{
			name: "missing prefix",
			ids: []idPath{
				{path: "spec/requirements/bad.yaml", id: "API-00001"},
			},
			wantCodes: []string{CodeInvalidID},
			wantIDs:   []string{"API-00001"},
			wantMessages: []string{
				`Requirement ID "API-00001" is invalid. Use REQ-<SCOPE>-<NNNNN> ` + invalidIDGuidanceSuffix,
			},
		},
		{
			name: "incorrect digit count",
			ids: []idPath{
				{path: "spec/requirements/bad.yaml", id: "REQ-API-42"},
			},
			wantCodes: []string{CodeInvalidID},
			wantIDs:   []string{"REQ-API-42"},
			wantMessages: []string{
				`Requirement ID "REQ-API-42" is invalid. Use REQ-<SCOPE>-<NNNNN> ` + invalidIDGuidanceSuffix,
			},
		},
		{
			name: "empty id",
			ids: []idPath{
				{path: "spec/requirements/empty.yaml", id: ""},
			},
			wantCodes: []string{CodeInvalidID},
			wantIDs:   []string{""},
			wantMessages: []string{
				`Requirement ID "" is invalid. Use REQ-<SCOPE>-<NNNNN> ` + invalidIDGuidanceSuffix,
			},
		},
		{
			name: "duplicate ids",
			ids: []idPath{
				{path: "spec/requirements/REQ-API-00001.yaml", id: "REQ-API-00001"},
				{path: "spec/requirements/copy.yaml", id: "REQ-API-00001"},
			},
			wantCodes: []string{CodeDuplicateID, CodeDuplicateID},
			wantIDs:   []string{"REQ-API-00001", "REQ-API-00001"},
			wantMessages: []string{
				`Requirement ID "REQ-API-00001" is declared more than once (spec/requirements/REQ-API-00001.yaml, spec/requirements/copy.yaml).`,
				`Requirement ID "REQ-API-00001" is declared more than once (spec/requirements/REQ-API-00001.yaml, spec/requirements/copy.yaml).`,
			},
		},
		{
			name: "invalid id is not indexed as a duplicate",
			ids: []idPath{
				{path: "spec/requirements/a.yaml", id: "bad"},
				{path: "spec/requirements/b.yaml", id: "bad"},
			},
			wantCodes: []string{CodeInvalidID, CodeInvalidID},
			wantIDs:   []string{"bad", "bad"},
			wantMessages: []string{
				`Requirement ID "bad" is invalid. Use REQ-<SCOPE>-<NNNNN> ` + invalidIDGuidanceSuffix,
				`Requirement ID "bad" is invalid. Use REQ-<SCOPE>-<NNNNN> ` + invalidIDGuidanceSuffix,
			},
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			if len(tc.wantIDs) != len(tc.wantCodes) || len(tc.wantMessages) != len(tc.wantCodes) {
				t.Fatalf("test case %q: slice length mismatch: wantCodes=%d, wantIDs=%d, wantMessages=%d", tc.name, len(tc.wantCodes), len(tc.wantIDs), len(tc.wantMessages))
			}
			diagnostics := Validate(snapshotFromIDs(tc.ids))
			got := identifierDiagnostics(diagnostics)
			if len(got) != len(tc.wantCodes) {
				t.Fatalf("diagnostics=%v, want %d", got, len(tc.wantCodes))
			}
			for i, code := range tc.wantCodes {
				if got[i].Code != code {
					t.Errorf("code=%q, want %q", got[i].Code, code)
				}
				if !identifiesID(got[i].Message, tc.wantIDs[i]) {
					t.Errorf("message %q does not identify %q", got[i].Message, tc.wantIDs[i])
				}
				if got[i].Field != "id" {
					t.Errorf("field=%q, want id", got[i].Field)
				}
				if got[i].Message != tc.wantMessages[i] {
					t.Errorf("message=%q, want %q", got[i].Message, tc.wantMessages[i])
				}
			}
			if len(tc.wantCodes) == 2 && tc.wantCodes[0] == CodeDuplicateID {
				if !strings.Contains(got[0].Message, "REQ-API-00001.yaml") || !strings.Contains(got[0].Message, "copy.yaml") {
					t.Errorf("duplicate diagnostic %q omitted conflicting paths", got[0].Message)
				}
			}
		})
	}
}

func TestCompareBaseRejectsDeletion(t *testing.T) {
	base := snapshotFromIDs([]idPath{
		{path: "spec/requirements/REQ-API-00001.yaml", id: "REQ-API-00001"},
	})
	target := snapshotFromIDs(nil)
	diagnostics := CompareBase(target, base, nil)
	if len(diagnostics) != 1 {
		t.Fatalf("diagnostics=%v, want 1", diagnostics)
	}
	got := diagnostics[0]
	if got.Code != CodeDeleted {
		t.Errorf("code=%q, want %q", got.Code, CodeDeleted)
	}
	if got.Path != "spec/requirements/REQ-API-00001.yaml" {
		t.Errorf("path=%q", got.Path)
	}
	if !identifiesID(got.Message, "REQ-API-00001") {
		t.Errorf("message %q omitted id", got.Message)
	}
}

func TestCompareBaseAllowsRetirement(t *testing.T) {
	base := snapshotFromIDs([]idPath{
		{path: "spec/requirements/REQ-API-00001.yaml", id: "REQ-API-00001"},
	})
	target := layout.Snapshot{
		Requirements: []layout.Document[records.Requirement]{
			testutil.ValidRequirementDocument(
				testutil.WithID("REQ-API-00001"),
				testutil.WithStatus(records.StatusRetired),
			),
		},
	}
	if diagnostics := CompareBase(target, base, nil); len(diagnostics) != 0 {
		t.Fatalf("diagnostics=%v, want none", diagnostics)
	}
}

func TestCompareBaseRejectsReuse(t *testing.T) {
	base := snapshotFromIDs([]idPath{
		{path: "spec/requirements/REQ-API-00001.yaml", id: "REQ-API-00001"},
	})
	target := snapshotFromIDs([]idPath{
		{path: "spec/requirements/other.yaml", id: "REQ-API-00001"},
	})
	diagnostics := CompareBase(target, base, nil)
	if len(diagnostics) != 1 {
		t.Fatalf("diagnostics=%v, want 1", diagnostics)
	}
	got := diagnostics[0]
	if got.Code != CodeReusedID {
		t.Errorf("code=%q, want %q", got.Code, CodeReusedID)
	}
	if got.Path != "spec/requirements/other.yaml" {
		t.Errorf("path=%q", got.Path)
	}
	if !identifiesID(got.Message, "REQ-API-00001") {
		t.Errorf("message %q omitted id", got.Message)
	}
	if !strings.Contains(got.Message, "REQ-API-00001.yaml") {
		t.Errorf("message %q omitted base path", got.Message)
	}
}

func TestCompareBaseAllowsBasenameCorrection(t *testing.T) {
	base := snapshotFromIDs([]idPath{
		{path: "spec/requirements/notes.yaml", id: "REQ-CORE-00001"},
	})
	target := snapshotFromIDs([]idPath{
		{path: "spec/requirements/REQ-CORE-00001.yaml", id: "REQ-CORE-00001"},
	})
	if diagnostics := CompareBase(target, base, nil); len(diagnostics) != 0 {
		t.Fatalf("diagnostics=%v, want none (basename correction should pass CompareBase)", diagnostics)
	}
}

func TestCompareBaseRejectsNonCanonicalMove(t *testing.T) {
	base := snapshotFromIDs([]idPath{
		{path: "spec/requirements/notes.yaml", id: "REQ-CORE-00001"},
	})
	target := snapshotFromIDs([]idPath{
		{path: "spec/requirements/other.yaml", id: "REQ-CORE-00001"},
	})
	diagnostics := CompareBase(target, base, nil)
	if len(diagnostics) != 1 || diagnostics[0].Code != CodeReusedID {
		t.Fatalf("diagnostics=%v, want CodeReusedID for other.yaml", diagnostics)
	}
}

func TestCompareBaseAllowsNewIDs(t *testing.T) {
	base := snapshotFromIDs([]idPath{
		{path: "spec/requirements/REQ-API-00001.yaml", id: "REQ-API-00001"},
	})
	target := snapshotFromIDs([]idPath{
		{path: "spec/requirements/REQ-API-00001.yaml", id: "REQ-API-00001"},
		{path: "spec/requirements/REQ-API-00002.yaml", id: "REQ-API-00002"},
	})
	if diagnostics := CompareBase(target, base, nil); len(diagnostics) != 0 {
		t.Fatalf("diagnostics=%v, want none", diagnostics)
	}
}

func TestCompareBaseValidatesBaseIDs(t *testing.T) {
	// A working-tree fix of historically invalid or duplicate base IDs must pass
	// CompareBase, while still failing deletion of valid base IDs and reuse.
	base := snapshotFromIDs([]idPath{
		{path: "spec/requirements/bad.yaml", id: "not-an-id"},
		{path: "spec/requirements/dup1.yaml", id: "REQ-DUP-00001"},
		{path: "spec/requirements/dup2.yaml", id: "REQ-DUP-00001"},
		{path: "spec/requirements/valid.yaml", id: "REQ-VAL-00001"},
	})
	// Target fixed the invalid ID, resolved duplicate to one valid ID, and kept valid.yaml
	target := snapshotFromIDs([]idPath{
		{path: "spec/requirements/bad.yaml", id: "REQ-FIX-00001"},
		{path: "spec/requirements/dup1.yaml", id: "REQ-DUP-00001"},
		{path: "spec/requirements/valid.yaml", id: "REQ-VAL-00001"},
	})
	if diagnostics := CompareBase(target, base, nil); len(diagnostics) != 0 {
		t.Fatalf("diagnostics=%v, want none (working-tree fixes should pass CompareBase)", diagnostics)
	}

	// Deletion of a valid base ID must still fail
	targetDeleted := snapshotFromIDs([]idPath{
		{path: "spec/requirements/bad.yaml", id: "REQ-FIX-00001"},
		{path: "spec/requirements/dup1.yaml", id: "REQ-DUP-00001"},
	})
	delDiags := CompareBase(targetDeleted, base, nil)
	if len(delDiags) != 1 || delDiags[0].Code != CodeDeleted || delDiags[0].Path != "spec/requirements/valid.yaml" {
		t.Fatalf("delDiags=%v, want CodeDeleted for valid.yaml", delDiags)
	}

	// Deletion of an invalid base ID must also fail
	targetDeletedBad := snapshotFromIDs([]idPath{
		{path: "spec/requirements/dup1.yaml", id: "REQ-DUP-00001"},
		{path: "spec/requirements/valid.yaml", id: "REQ-VAL-00001"},
	})
	delBadDiags := CompareBase(targetDeletedBad, base, nil)
	if len(delBadDiags) != 1 || delBadDiags[0].Code != CodeDeleted || delBadDiags[0].Path != "spec/requirements/bad.yaml" {
		t.Fatalf("delBadDiags=%v, want CodeDeleted for bad.yaml", delBadDiags)
	}
	if !identifiesID(delBadDiags[0].Message, "not-an-id") {
		t.Fatalf("delBadDiags[0].Message %q omitted invalid id", delBadDiags[0].Message)
	}

	// Reuse of a valid base ID at a different path must still fail
	targetReused := snapshotFromIDs([]idPath{
		{path: "spec/requirements/bad.yaml", id: "REQ-FIX-00001"},
		{path: "spec/requirements/other.yaml", id: "REQ-VAL-00001"},
		{path: "spec/requirements/dup1.yaml", id: "REQ-DUP-00001"},
	})
	reuseDiags := CompareBase(targetReused, base, nil)
	if len(reuseDiags) != 1 || reuseDiags[0].Code != CodeReusedID || reuseDiags[0].Path != "spec/requirements/other.yaml" {
		t.Fatalf("reuseDiags=%v, want CodeReusedID for other.yaml", reuseDiags)
	}
}

func TestCompareBaseRejectsDeletedInvalidBaseID(t *testing.T) {
	base := snapshotFromIDs([]idPath{
		{path: "spec/requirements/bad.yaml", id: "REQ-api-00001"},
	})
	target := snapshotFromIDs(nil)
	diagnostics := CompareBase(target, base, nil)
	if len(diagnostics) != 1 {
		t.Fatalf("diagnostics=%v, want 1", diagnostics)
	}
	got := diagnostics[0]
	if got.Code != CodeDeleted {
		t.Errorf("code=%q, want %q", got.Code, CodeDeleted)
	}
	if got.Path != "spec/requirements/bad.yaml" {
		t.Errorf("path=%q", got.Path)
	}
	if !identifiesID(got.Message, "REQ-api-00001") {
		t.Errorf("message %q omitted id", got.Message)
	}
}

func TestCompareBaseRejectsInPlaceIDEdit(t *testing.T) {
	base := snapshotFromIDs([]idPath{
		{path: "spec/requirements/REQ-API-00001.yaml", id: "REQ-API-00001"},
	})
	target := snapshotFromIDs([]idPath{
		{path: "spec/requirements/REQ-API-00001.yaml", id: "REQ-API-00002"},
	})
	diagnostics := CompareBase(target, base, nil)
	if len(diagnostics) != 1 {
		t.Fatalf("diagnostics=%v, want 1", diagnostics)
	}
	got := diagnostics[0]
	if got.Code != CodeDeleted {
		t.Errorf("code=%q, want %q", got.Code, CodeDeleted)
	}
	if got.Path != "spec/requirements/REQ-API-00001.yaml" {
		t.Errorf("path=%q", got.Path)
	}
	if !identifiesID(got.Message, "REQ-API-00001") {
		t.Errorf("message %q omitted id", got.Message)
	}
}

func TestCompareBaseSuppressesDeletionWhenFileStillPresentOnDisk(t *testing.T) {
	base := snapshotFromIDs([]idPath{
		{path: "spec/requirements/REQ-API-00001.yaml", id: "REQ-API-00001"},
	})
	target := layout.Snapshot{}
	targetDiags := []layout.Diagnostic{
		{Code: layout.CodeParseFailed, Path: "spec/requirements/REQ-API-00001.yaml", Message: "yaml: parse error"},
	}
	diagnostics := CompareBase(target, base, targetDiags)
	if len(diagnostics) != 0 {
		t.Fatalf("diagnostics=%v, want none (file still present in target diagnostics)", diagnostics)
	}
}

func TestCompareBaseRejectsDeletedUnparsedBaseFile(t *testing.T) {
	base := layout.Snapshot{}
	target := layout.Snapshot{}
	baseDiags := []layout.Diagnostic{
		{Code: layout.CodeParseFailed, Path: "spec/requirements/broken.yaml", Message: "yaml: malformed"},
	}
	diagnostics := CompareBase(target, base, nil, baseDiags...)
	if len(diagnostics) != 1 {
		t.Fatalf("diagnostics=%v, want 1 deleted diagnostic", diagnostics)
	}
	got := diagnostics[0]
	if got.Code != CodeDeleted {
		t.Errorf("code=%q, want %q", got.Code, CodeDeleted)
	}
	if got.Path != "spec/requirements/broken.yaml" {
		t.Errorf("path=%q, want %q", got.Path, "spec/requirements/broken.yaml")
	}
	wantMsg := "Requirement ID could not be read from comparison base and file was removed (yaml: malformed)."
	if got.Message != wantMsg {
		t.Errorf("got message %q, want %q", got.Message, wantMsg)
	}
}

func TestCompareBaseSuppressesDeletionForRepairedUnparsedBaseFile(t *testing.T) {
	base := layout.Snapshot{}
	target := snapshotFromIDs([]idPath{
		{path: "spec/requirements/broken.yaml", id: "REQ-FIX-00001"},
	})
	baseDiags := []layout.Diagnostic{
		{Code: layout.CodeParseFailed, Path: "spec/requirements/broken.yaml", Message: "yaml: malformed"},
	}
	diagnostics := CompareBase(target, base, nil, baseDiags...)
	if len(diagnostics) != 0 {
		t.Fatalf("diagnostics=%v, want none (unparsed base file was repaired in target)", diagnostics)
	}
}

func TestCompareBaseSuppressesDeletionForNonCanonicalUnparsedBaseFileReplacedByCanonicalRecord(t *testing.T) {
	base := layout.Snapshot{}
	target := snapshotFromIDs([]idPath{
		{path: "spec/requirements/REQ-FIX-00001.yaml", id: "REQ-FIX-00001"},
	})
	baseDiags := []layout.Diagnostic{
		{Code: layout.CodeParseFailed, Path: "spec/requirements/broken.yaml", Message: "yaml: malformed"},
	}
	diagnostics := CompareBase(target, base, nil, baseDiags...)
	if len(diagnostics) != 0 {
		t.Fatalf("diagnostics=%v, want none (non-canonical unparsed base file was replaced by canonical record)", diagnostics)
	}
}

func TestCompareBaseSuppressesDeletionForNonCanonicalInvalidBaseIDReplacedByCanonicalRecord(t *testing.T) {
	base := snapshotFromIDs([]idPath{
		{path: "spec/requirements/bad.yaml", id: "not-an-id"},
	})
	target := snapshotFromIDs([]idPath{
		{path: "spec/requirements/REQ-FIX-00001.yaml", id: "REQ-FIX-00001"},
	})
	diagnostics := CompareBase(target, base, nil)
	if len(diagnostics) != 0 {
		t.Fatalf("diagnostics=%v, want none (non-canonical invalid base id was replaced by canonical record)", diagnostics)
	}
}

func TestCompareBaseRejectsDeletionWhenNonCanonicalBaseFileRemovedWithoutReplacement(t *testing.T) {
	base := snapshotFromIDs([]idPath{
		{path: "spec/requirements/bad.yaml", id: "not-an-id"},
	})
	target := snapshotFromIDs(nil)
	baseDiags := []layout.Diagnostic{
		{Code: layout.CodeParseFailed, Path: "spec/requirements/broken.yaml", Message: "yaml: malformed"},
	}
	diagnostics := CompareBase(target, base, nil, baseDiags...)
	if len(diagnostics) != 2 {
		t.Fatalf("diagnostics count=%d, want 2", len(diagnostics))
	}
	for _, diag := range diagnostics {
		if diag.Code != CodeDeleted {
			t.Errorf("diagnostic code=%q, want %q", diag.Code, CodeDeleted)
		}
	}
}

func TestCompareBaseRejectsMultipleNonCanonicalWhenReplacementsDoNotMatchExactlyOne(t *testing.T) {
	// Base has two non-canonical files needing repair (one unparsed, one invalid ID).
	// Because repair is restricted to exactly one removed file and one replacement,
	// neither is repaired and both emit requirement.deleted.
	base := snapshotFromIDs([]idPath{
		{path: "spec/requirements/bad.yaml", id: "not-an-id"},
	})
	target := snapshotFromIDs([]idPath{
		{path: "spec/requirements/REQ-FIX-00001.yaml", id: "REQ-FIX-00001"},
	})
	baseDiags := []layout.Diagnostic{
		{Code: layout.CodeParseFailed, Path: "spec/requirements/broken.yaml", Message: "yaml: malformed"},
	}
	diagnostics := CompareBase(target, base, nil, baseDiags...)
	if len(diagnostics) != 2 {
		t.Fatalf("diagnostics count=%d, want 2 (neither repaired)", len(diagnostics))
	}
	for _, diag := range diagnostics {
		if diag.Code != CodeDeleted {
			t.Errorf("code=%q, want %q", diag.Code, CodeDeleted)
		}
	}
}

func TestCompareBaseRejectsTwoRemovedFilesWithTwoAddedRecords(t *testing.T) {
	base := snapshotFromIDs(nil)
	target := snapshotFromIDs([]idPath{
		{path: "spec/requirements/REQ-FIX-00001.yaml", id: "REQ-FIX-00001"},
		{path: "spec/requirements/REQ-FIX-00002.yaml", id: "REQ-FIX-00002"},
	})
	baseDiags := []layout.Diagnostic{
		{Code: layout.CodeParseFailed, Path: "spec/requirements/broken1.yaml", Message: "yaml: malformed"},
		{Code: layout.CodeParseFailed, Path: "spec/requirements/broken2.yaml", Message: "yaml: malformed"},
	}
	diagnostics := CompareBase(target, base, nil, baseDiags...)
	if len(diagnostics) != 2 {
		t.Fatalf("diagnostics count=%d, want 2", len(diagnostics))
	}
	for _, diag := range diagnostics {
		if diag.Code != CodeDeleted {
			t.Errorf("diagnostic code=%q, want %q", diag.Code, CodeDeleted)
		}
	}
}

func TestCompareBaseRejectsNonCanonicalMoveToNonCanonicalPath(t *testing.T) {
	base := snapshotFromIDs([]idPath{
		{path: "spec/requirements/bad.yaml", id: "not-an-id"},
	})
	target := snapshotFromIDs([]idPath{
		{path: "spec/requirements/other.yaml", id: "REQ-FIX-00001"},
	})
	diagnostics := CompareBase(target, base, nil)
	if len(diagnostics) != 1 || diagnostics[0].Code != CodeDeleted {
		t.Fatalf("diagnostics=%v, want CodeDeleted for bad.yaml when moving to non-canonical path", diagnostics)
	}
}

func TestCompareBaseRejectsUnexpectedBaseFileRemovalEvenWithCanonicalReplacement(t *testing.T) {
	base := layout.Snapshot{}
	target := snapshotFromIDs([]idPath{
		{path: "spec/requirements/REQ-FIX-00001.yaml", id: "REQ-FIX-00001"},
	})
	baseDiags := []layout.Diagnostic{
		{Code: revision.CodeUnexpectedFile, Path: "spec/requirements/notes.txt", Message: "unexpected file"},
	}
	diagnostics := CompareBase(target, base, nil, baseDiags...)
	if len(diagnostics) != 1 {
		t.Fatalf("diagnostics count=%d, want 1; got %v", len(diagnostics), diagnostics)
	}
	if diagnostics[0].Code != CodeDeleted {
		t.Errorf("diagnostic code=%q, want %q", diagnostics[0].Code, CodeDeleted)
	}
	if diagnostics[0].Path != "spec/requirements/notes.txt" {
		t.Errorf("diagnostic path=%q, want spec/requirements/notes.txt", diagnostics[0].Path)
	}
}

func TestCompareBaseIsDeterministic(t *testing.T) {
	base := snapshotFromIDs([]idPath{
		{path: "spec/requirements/REQ-Z-00001.yaml", id: "REQ-Z-00001"},
		{path: "spec/requirements/REQ-A-00001.yaml", id: "REQ-A-00001"},
	})
	target := snapshotFromIDs(nil)
	first := CompareBase(target, base, nil)
	second := CompareBase(target, base, nil)
	if len(first) != len(second) {
		t.Fatalf("repeated comparison changed count: %d vs %d", len(first), len(second))
	}
	for i := range first {
		if first[i] != second[i] {
			t.Fatalf("repeated comparison changed diagnostics: %+v vs %+v", first, second)
		}
	}
}

func TestTargetPathExists(t *testing.T) {
	snapshot := snapshotFromIDs([]idPath{
		{path: "spec/requirements/REQ-API-00001.yaml", id: "REQ-API-00001"},
	})
	diagnostics := []layout.Diagnostic{
		{Code: layout.CodeParseFailed, Path: "spec/requirements/REQ-API-00002.yaml", Message: "parse error"},
	}

	if !TargetPathExists(snapshot, diagnostics, "spec/requirements/REQ-API-00001.yaml") {
		t.Fatalf("expected TargetPathExists to return true for parsed document path")
	}
	if !TargetPathExists(snapshot, diagnostics, "spec/requirements/REQ-API-00002.yaml") {
		t.Fatalf("expected TargetPathExists to return true for unparsed diagnostic path")
	}
	if TargetPathExists(snapshot, diagnostics, "spec/requirements/REQ-API-00003.yaml") {
		t.Fatalf("expected TargetPathExists to return false for absent path")
	}
}

type idPath struct {
	path string
	id   string
}

// snapshotFromIDs builds minimal synthetic requirement documents that carry
// only a path and id. It exists to exercise identifier-only checks
// (format, duplicates, deletion, reuse) in isolation, filtered through
// identifierDiagnostics; other schema fields are irrelevant to those
// checks, so the canonical testutil fixtures are intentionally not used.
func snapshotFromIDs(ids []idPath) layout.Snapshot {
	docs := make([]layout.Document[records.Requirement], 0, len(ids))
	for _, item := range ids {
		docs = append(docs, layout.Document[records.Requirement]{ // nolint:fixtures
			Path: item.path,
			Record: records.Requirement{ // nolint:fixtures
				ID: item.id,
			},
		})
	}
	return layout.Snapshot{Requirements: docs}
}

func identifierDiagnostics(diagnostics []Diagnostic) []Diagnostic {
	var out []Diagnostic
	for _, diagnostic := range diagnostics {
		switch diagnostic.Code {
		case CodeInvalidID, CodeDuplicateID, CodeDeleted, CodeReusedID:
			out = append(out, diagnostic)
		}
	}
	return out
}

func identifiesID(message, id string) bool {
	if id == "" {
		return strings.Contains(message, `""`)
	}
	return strings.Contains(message, id)
}
