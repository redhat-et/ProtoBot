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
FAKE_GH = (
    "#!/usr/bin/env bash\n"
    'echo "$*" >> "${GH_LOG}"\n'
    'if [ -n "${GH_FAIL_ONCE:-}" ] && [ ! -e "${GH_LOG}.failed" ]; then\n'
    '  touch "${GH_LOG}.failed"; exit 1\n'
    "fi\n"
    'if [ -n "${GH_FAIL:-}" ]; then exit 1; fi\n'
    'printf "%s" "${GH_LABELS:-}"\n'
)
FAKE_CURL = (
    "#!/usr/bin/env bash\n"
    'echo "$*" >> "${CURL_LOG}"\n'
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
        for tool in (
            "bash",
            "cat",
            "cp",
            "grep",
            "mktemp",
            "rm",
            "sha256sum",
            "sleep",
            "touch",
        ):
            (bin_dir / tool).symlink_to(host_tool.require_host_binary(tool))
        for name, body in (("gh", FAKE_GH), ("curl", FAKE_CURL)):
            path = bin_dir / name
            path.write_text(body)
            path.chmod(0o755)
        self.upstream = root / "upstream.sh"
        self.upstream.write_text(STUB_UPSTREAM)
        self.marker = root / "marker"
        self.output = root / "prescript-output"
        self.gh_log = root / "gh.log"
        self.curl_log = root / "curl.log"
        self.bin_dir = bin_dir

    def _run(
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
            "GH_LOG": str(self.gh_log),
            "CURL_LOG": str(self.curl_log),
            "LABEL_LOOKUP_DELAY": "0",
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
                result = self._run(kind, GH_LABELS="bug\ncoordinator-status\n")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("skipped=true", self.output.read_text())
                self.assertFalse(self.marker.exists())
                self.output.unlink()

    def test_status_issue_number_skips_without_label_lookup(self) -> None:
        result = self._run(FULLSEND_COORDINATOR_STATUS_ISSUE="42", GH_FAIL="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("skipped=true", self.output.read_text())
        self.assertFalse(self.marker.exists())

    def test_other_issue_runs_upstream(self) -> None:
        for kind in ("code", "triage"):
            with self.subTest(kind=kind):
                self.marker.unlink(missing_ok=True)
                result = self._run(
                    kind, GH_LABELS="bug\n", FULLSEND_COORDINATOR_STATUS_ISSUE="7"
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(self.marker.exists())
                self.assertFalse(self.output.exists())

    def test_upstream_failure_propagates(self) -> None:
        for kind in ("code", "triage"):
            with self.subTest(kind=kind):
                result = self._run(kind, STUB_EXIT="3")
                self.assertEqual(result.returncode, 3)

    def test_label_lookup_uses_issue_labels_endpoint(self) -> None:
        self._run(GH_LABELS="bug\n")
        self.assertIn(
            "api repos/example/repo/issues/42/labels", self.gh_log.read_text()
        )

    def test_download_uses_pinned_https_upstream_script(self) -> None:
        tag = re.search(
            r'^UPSTREAM_TAG="([^"]+)"', GUARD.read_text(), re.MULTILINE
        ).group(1)
        for kind, name in (("code", "pre-code.sh"), ("triage", "pre-triage.sh")):
            with self.subTest(kind=kind):
                self.curl_log.unlink(missing_ok=True)
                self._run(kind, GH_LABELS="bug\n")
                logged = self.curl_log.read_text()
                self.assertIn(
                    f"https://raw.githubusercontent.com/fullsend-ai/agents/{tag}/"
                    f"scripts/{name}",
                    logged,
                )
                self.assertIn("--proto-redir =https", logged)
                self.assertIn("--max-redirs 3", logged)

    def test_label_lookup_failure_fails_closed(self) -> None:
        for kind in ("code", "triage"):
            with self.subTest(kind=kind):
                self.marker.unlink(missing_ok=True)
                result = self._run(kind, GH_FAIL="1")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("after 3 attempts", result.stderr)
                self.assertFalse(self.marker.exists())

    def test_transient_label_failure_is_retried(self) -> None:
        result = self._run(GH_FAIL_ONCE="1", GH_LABELS="bug\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.gh_log.read_text().splitlines()), 2)
        self.assertTrue(self.marker.exists())

    def test_missing_output_protocol_fails_closed(self) -> None:
        for kind in ("code", "triage"):
            with self.subTest(kind=kind):
                result = self._run(
                    kind, GH_LABELS="coordinator-status\n", FULLSEND_PRESCRIPT_OUTPUT=""
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("pre-script output protocol", result.stderr)
                self.assertFalse(self.marker.exists())

    def test_skip_writes_reason(self) -> None:
        self._run(GH_LABELS="coordinator-status\n")
        self.assertIn(
            "reason=issue 42 carries the coordinator-status label",
            self.output.read_text(),
        )
        self.output.unlink()
        self._run(FULLSEND_COORDINATOR_STATUS_ISSUE="42")
        self.assertIn(
            "reason=issue 42 is the coordinator status issue", self.output.read_text()
        )

    def test_hash_mismatch_stops_run(self) -> None:
        for kind in ("code", "triage"):
            with self.subTest(kind=kind):
                result = self._run(kind, sha="0" * 64)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("hash mismatch", result.stderr)
                self.assertFalse(self.marker.exists())

    def test_bad_selector_or_url_fails(self) -> None:
        self.assertNotEqual(self._run(kind="other").returncode, 0)
        self.assertNotEqual(self._run(ISSUE_URL="not-a-url").returncode, 0)

    def test_unset_issue_url_fails_closed(self) -> None:
        for kind in ("code", "triage"):
            with self.subTest(kind=kind):
                result = self._run(kind, ISSUE_URL="")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("ISSUE_URL is not an issue URL", result.stderr)
                self.assertFalse(self.marker.exists())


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
