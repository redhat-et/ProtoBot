"""Tests for the coordinator status issue guard pre-script (issue #710)."""

from __future__ import annotations

import hashlib
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

if __package__:
    from scripts import host_tool
else:
    import host_tool

REPO_ROOT = Path(__file__).resolve().parent.parent
GUARD = REPO_ROOT / ".fullsend" / "scripts" / "pre-coordinator-guard.sh"
HARNESS_DIR = REPO_ROOT / ".fullsend" / "harness"

ISSUE_URL = "https://github.com/example/repo/issues/42"
STUB_UPSTREAM = '#!/usr/bin/env bash\necho ran > "${MARKER}"\nexit "${STUB_EXIT:-0}"\n'
FAKE_GH = '#!/usr/bin/env bash\nif [ -n "${GH_FAIL:-}" ]; then exit 1; fi\nprintf "%s" "${GH_LABELS:-}"\n'
FAKE_CURL = (
    "#!/usr/bin/env bash\n"
    'while [ "$#" -gt 0 ]; do\n'
    '  if [ "$1" = "--output" ]; then cp "${STUB_UPSTREAM}" "$2"; fi\n'
    "  shift\n"
    "done\n"
)


class GuardTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        bin_dir = root / "bin"
        bin_dir.mkdir()
        for tool in ("bash", "cat", "cp", "grep", "mktemp", "rm", "sha256sum"):
            (bin_dir / tool).symlink_to(host_tool.require_host_binary(tool))
        for name, body in (("gh", FAKE_GH), ("curl", FAKE_CURL)):
            path = bin_dir / name
            path.write_text(body)
            path.chmod(0o755)
        self.upstream = root / "upstream.sh"
        self.upstream.write_text(STUB_UPSTREAM)
        self.marker = root / "marker"
        self.output = root / "prescript-output"
        self.bin_dir = bin_dir

    def run_guard(
        self, kind: str = "code", sha: str | None = None, **extra: str
    ) -> subprocess.CompletedProcess[str]:
        digest = sha or hashlib.sha256(self.upstream.read_bytes()).hexdigest()
        script = GUARD.read_text()
        key = "CODE_SHA256" if kind == "code" else "TRIAGE_SHA256"
        script = re.sub(
            rf'^{key}="[0-9a-f]+"', f'{key}="{digest}"', script, flags=re.MULTILINE
        )
        patched = Path(self.tmp.name) / "guard.sh"
        patched.write_text(script)
        env = {
            "PATH": str(self.bin_dir),
            "COORDINATOR_GUARD_UPSTREAM": kind,
            "ISSUE_URL": ISSUE_URL,
            "STUB_UPSTREAM": str(self.upstream),
            "MARKER": str(self.marker),
            "FULLSEND_PRESCRIPT_OUTPUT": str(self.output),
        }
        env.update(extra)
        return subprocess.run(
            [host_tool.require_host_binary("bash"), str(patched)],
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )

    def test_status_label_skips_without_running_upstream(self) -> None:
        for kind in ("code", "triage"):
            with self.subTest(kind=kind):
                result = self.run_guard(kind, GH_LABELS="bug\ncoordinator-status\n")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("skipped=true", self.output.read_text())
                self.assertFalse(self.marker.exists())
                self.output.unlink()

    def test_status_issue_number_skips_without_label_lookup(self) -> None:
        result = self.run_guard(FULLSEND_COORDINATOR_STATUS_ISSUE="42", GH_FAIL="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("skipped=true", self.output.read_text())
        self.assertFalse(self.marker.exists())

    def test_other_issue_runs_upstream(self) -> None:
        result = self.run_guard(
            GH_LABELS="bug\n", FULLSEND_COORDINATOR_STATUS_ISSUE="7"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.marker.exists())
        self.assertFalse(self.output.exists())

    def test_upstream_failure_propagates(self) -> None:
        result = self.run_guard(STUB_EXIT="3")
        self.assertEqual(result.returncode, 3)

    def test_label_lookup_failure_fails_closed(self) -> None:
        result = self.run_guard(GH_FAIL="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.marker.exists())

    def test_missing_output_protocol_fails_closed(self) -> None:
        result = self.run_guard(
            GH_LABELS="coordinator-status\n", FULLSEND_PRESCRIPT_OUTPUT=""
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.marker.exists())

    def test_hash_mismatch_stops_run(self) -> None:
        result = self.run_guard(sha="0" * 64)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("hash mismatch", result.stderr)
        self.assertFalse(self.marker.exists())

    def test_bad_selector_or_url_fails(self) -> None:
        self.assertNotEqual(self.run_guard(kind="other").returncode, 0)
        self.assertNotEqual(self.run_guard(ISSUE_URL="not-a-url").returncode, 0)


class PinTest(unittest.TestCase):
    def test_tag_matches_harness_bases_and_wiring(self) -> None:
        tag = re.search(
            r'^UPSTREAM_TAG="([^"]+)"', GUARD.read_text(), re.MULTILINE
        ).group(1)
        for name, kind in (("triage", "triage"), ("code", "code")):
            text = (HARNESS_DIR / f"{name}.yaml").read_text()
            self.assertIn(f"/fullsend-ai/agents/{tag}/", text)
            self.assertIn("pre_script: scripts/pre-coordinator-guard.sh", text)
            self.assertIn(f"COORDINATOR_GUARD_UPSTREAM: {kind}", text)


if __name__ == "__main__":
    unittest.main()
