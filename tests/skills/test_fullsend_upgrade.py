from __future__ import annotations

import contextlib
import hashlib
import importlib
import io
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

_REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
_HELPER_SCRIPTS = (
    _REPOSITORY_ROOT / ".agents" / "skills" / "upgrade-fullsend" / "scripts"
)
sys.path.insert(0, str(_REPOSITORY_ROOT))
sys.path.insert(0, str(_HELPER_SCRIPTS))
try:
    updater = importlib.import_module("update_fullsend_pins")
    setup_preview = importlib.import_module("show_fullsend_setup_diff")
    checker = importlib.import_module("scripts.check_harness_integrity")
finally:
    sys.path.remove(str(_HELPER_SCRIPTS))
    sys.path.remove(str(_REPOSITORY_ROOT))


_TEST_HARNESS_URL = (
    "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/harness/review.yaml"
)

_BASE_HARNESS_STALE = (
    'base: "https://raw.githubusercontent.com/fullsend-ai/agents/'
    f'v0.9.0/harness/review.yaml#sha256={"a" * 64}"\n'
)
_WORKFLOW_STALE = (
    "uses: fullsend-ai/fullsend/.github/workflows/reusable-ci.yml@"
    f"{'b' * 40} # v0.9.0\n"
)
_BASE_HARNESS_BODY = b"updated harness content\n"
_UPSTREAM_IMAGE_DIGEST = "e" * 64
_UPSTREAM_HARNESS_BODY = (
    b"role: retro\n"
    b"image: ghcr.io/fullsend-ai/fullsend-sandbox@sha256:"
    + _UPSTREAM_IMAGE_DIGEST.encode("ascii")
    + b"\n"
)
_POLICY_BODY = b"upstream policy content\n"
_POLICY_SHA256 = hashlib.sha256(_POLICY_BODY).hexdigest()


def _standalone_harness(
    *, image_digest: str, version: str, policy_sha: str, quote: str = '"'
) -> str:
    return (
        "role: retro\n"
        f"policy: {quote}https://raw.githubusercontent.com/fullsend-ai/agents/"
        f"{version}/policies/base.yaml#sha256={policy_sha}{quote}\n"
        f"image: ghcr.io/fullsend-ai/fullsend-sandbox@sha256:{image_digest}\n"
    )


def _stale_standalone_harness(quote: str = '"') -> str:
    return _standalone_harness(
        image_digest="d" * 64, version="v0.58.0", policy_sha="f" * 64, quote=quote
    )


def _fake_fetch(
    upstream_harness: bytes = _UPSTREAM_HARNESS_BODY,
    policy_body: bytes = _POLICY_BODY,
):
    def fake_fetch(url: str, timeout: float) -> bytes:
        if url.endswith("/harness/review.yaml"):
            return _BASE_HARNESS_BODY
        if url.endswith("/harness/retro.yaml"):
            return upstream_harness
        if url.endswith("/policies/base.yaml"):
            return policy_body
        raise AssertionError(f"unexpected fetch URL: {url}")

    return fake_fetch


def _new_image_pin() -> str:
    return f"ghcr.io/fullsend-ai/fullsend-sandbox@sha256:{_UPSTREAM_IMAGE_DIGEST}"


def _new_policy_url() -> str:
    return (
        "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/"
        f"policies/base.yaml#sha256={_POLICY_SHA256}"
    )


class _FakeResponse(io.BytesIO):
    def __init__(self, content: bytes, response_url: str) -> None:
        super().__init__(content)
        self._response_url = response_url
        self.read_sizes: list[int] = []
        self.bytes_read = 0
        self.socket_timeouts: list[float] = []
        self.fp = SimpleNamespace(
            raw=SimpleNamespace(
                _sock=SimpleNamespace(settimeout=self.socket_timeouts.append)
            )
        )

    def geturl(self) -> str:
        return self._response_url

    def read1(self, size: int = -1) -> bytes:
        self.read_sizes.append(size)
        content = self.read(size)
        self.bytes_read += len(content)
        return content


class FullsendPinUpdaterTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.root = Path(temporary_directory.name).resolve()
        self.harness = self.root / ".fullsend" / "harness" / "review.yaml"
        self.workflow = self.root / ".github" / "workflows" / "review.yml"
        self.harness.parent.mkdir(parents=True)
        self.workflow.parent.mkdir(parents=True)

    def _write_pin_fixture(self, standalone_body: str) -> Path:
        self.harness.write_text(_BASE_HARNESS_STALE, encoding="utf-8")
        self.workflow.write_text(_WORKFLOW_STALE, encoding="utf-8")
        standalone = self.root / ".fullsend" / "harness" / "protobot-coordinator.yaml"
        standalone.write_text(standalone_body, encoding="utf-8")
        return standalone

    def _write_wrapper(self, tag: str = "v0.9.0", sha: str = "a" * 64) -> Path:
        wrapper = self.root / ".fullsend" / "scripts" / "pre-fix-branch-sync.sh"
        wrapper.parent.mkdir(parents=True, exist_ok=True)
        wrapper.write_text(
            "#!/usr/bin/env bash\n"
            f'UPSTREAM_TAG="{tag}"\n'
            f'UPSTREAM_SHA256="{sha}" # pragma: allowlist secret\n'
            "echo body\n",
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        return wrapper

    def _run_wrapper_fixture(
        self, *extra: str, reset: bool = True
    ) -> tuple[int, str, str]:
        if reset:
            self.harness.write_text(_BASE_HARNESS_STALE, encoding="utf-8")
            self.workflow.write_text(_WORKFLOW_STALE, encoding="utf-8")
        pre_fix = b"upstream pre-fix script\n"

        def fetch(url: str, timeout: float) -> bytes:
            if url.endswith("/scripts/pre-fix.sh"):
                return pre_fix
            return _BASE_HARNESS_BODY

        with (
            patch.object(updater, "fetch_bytes", side_effect=fetch),
            patch.object(updater, "resolve_workflow_sha", return_value="c" * 40),
            contextlib.redirect_stdout(io.StringIO()) as out,
            contextlib.redirect_stderr(io.StringIO()) as err,
        ):
            result = updater.main(
                ["--version", "1.2.3", "--root", str(self.root), *extra]
            )
        return result, out.getvalue(), err.getvalue()

    def test_branch_sync_wrapper_dry_run_and_check_do_not_write(self) -> None:
        wrapper = self._write_wrapper()
        original = wrapper.read_bytes()
        digest = hashlib.sha256(b"upstream pre-fix script\n").hexdigest()

        result, out, _ = self._run_wrapper_fixture()
        self.assertEqual(0, result)
        self.assertIn("pre-fix-branch-sync.sh: v0.9.0 -> v1.2.3", out)
        self.assertIn(f"{'a' * 64} -> {digest}", out)

        result, _, err = self._run_wrapper_fixture("--check")
        self.assertEqual(1, result)
        self.assertIn("Fullsend pins are stale.", err)
        self.assertEqual(original, wrapper.read_bytes())

    def test_branch_sync_wrapper_write_updates_pins_and_keeps_mode(self) -> None:
        wrapper = self._write_wrapper()
        digest = hashlib.sha256(b"upstream pre-fix script\n").hexdigest()

        result, _, _ = self._run_wrapper_fixture("--write", "--skip-lock-refresh")

        self.assertEqual(0, result)
        self.assertEqual(
            "#!/usr/bin/env bash\n"
            'UPSTREAM_TAG="v1.2.3"\n'
            f'UPSTREAM_SHA256="{digest}" # pragma: allowlist secret\n'
            "echo body\n",
            wrapper.read_text(encoding="utf-8"),
        )
        self.assertEqual(0o755, wrapper.stat().st_mode & 0o777)
        result, _, _ = self._run_wrapper_fixture("--check", reset=False)
        self.assertEqual(0, result)

    def test_branch_sync_wrapper_current_pins_report_all_match(self) -> None:
        digest = hashlib.sha256(b"upstream pre-fix script\n").hexdigest()
        self._write_wrapper(tag="v1.2.3", sha=digest)
        self.harness.write_text(
            _BASE_HARNESS_STALE.replace("v0.9.0", "v1.2.3").replace(
                "a" * 64, hashlib.sha256(_BASE_HARNESS_BODY).hexdigest()
            ),
            encoding="utf-8",
        )
        self.workflow.write_text(
            _WORKFLOW_STALE.replace("b" * 40, "c" * 40).replace("v0.9.0", "v1.2.3"),
            encoding="utf-8",
        )
        with (
            patch.object(
                updater,
                "fetch_bytes",
                side_effect=lambda u, t: (
                    b"upstream pre-fix script\n"
                    if u.endswith("/scripts/pre-fix.sh")
                    else _BASE_HARNESS_BODY
                ),
            ),
            patch.object(updater, "resolve_workflow_sha", return_value="c" * 40),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            result = updater.main(
                ["--version", "1.2.3", "--root", str(self.root), "--check"]
            )
        self.assertEqual(0, result)

    def test_branch_sync_wrapper_absent_is_skipped(self) -> None:
        result, out, err = self._run_wrapper_fixture("--check")
        self.assertEqual(1, result)  # harness and workflow pins are still stale
        self.assertNotIn("pre-fix-branch-sync.sh", out)
        self.assertNotIn("ERROR", err)

    def test_branch_sync_wrapper_without_pins_returns_error(self) -> None:
        wrapper = self.root / ".fullsend" / "scripts" / "pre-fix-branch-sync.sh"
        wrapper.parent.mkdir(parents=True)
        wrapper.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
        result, _, err = self._run_wrapper_fixture()
        self.assertEqual(2, result)
        self.assertIn("ERROR:", err)
        self.assertIn("UPSTREAM_TAG", err)

    def test_written_branch_sync_wrapper_passes_integrity_check(self) -> None:
        fix = self.root / ".fullsend" / "harness" / "fix.yaml"
        fix.write_text(
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/'
            f'v0.9.0/harness/fix.yaml#sha256={"a" * 64}"\n',
            encoding="utf-8",
        )
        wrapper = self._write_wrapper()
        self.workflow.write_text(_WORKFLOW_STALE, encoding="utf-8")
        with (
            patch.object(updater, "fetch_bytes", return_value=b"body\n"),
            patch.object(updater, "resolve_workflow_sha", return_value="c" * 40),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            result = updater.main(
                [
                    "--version",
                    "1.2.3",
                    "--root",
                    str(self.root),
                    "--write",
                    "--skip-lock-refresh",
                ]
            )
        self.assertEqual(0, result)
        self.assertEqual([], checker.check_branch_sync_pin(self.root, online=False))
        self.assertIn(
            hashlib.sha256(b"body\n").hexdigest(), wrapper.read_text(encoding="utf-8")
        )

    def test_dry_run_and_check_report_transformed_pins_without_writing(self) -> None:
        harness_original = (
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/'
            f'v0.9.0/harness/review.yaml#sha256={"a" * 64}"\n'
            "timeout_minutes: 15\n"
        )
        workflow_original = (
            "jobs:\n  check:\n    uses: "
            "fullsend-ai/fullsend/.github/workflows/reusable-ci.yml@"
            f"{'b' * 40} # v0.9.0\n"
        )
        self.harness.write_text(harness_original, encoding="utf-8")
        self.workflow.write_text(workflow_original, encoding="utf-8")
        harness_body = b"updated harness content\n"
        harness_digest = hashlib.sha256(harness_body).hexdigest()
        workflow_sha = "c" * 40
        expected_harness_pin = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/"
            f"harness/review.yaml#sha256={harness_digest}"
        )
        expected_workflow_pin = (
            "fullsend-ai/fullsend/.github/workflows/reusable-ci.yml@"
            f"{workflow_sha} # v1.2.3"
        )

        with (
            patch.object(updater, "fetch_bytes", return_value=harness_body),
            patch.object(updater, "resolve_workflow_sha", return_value=workflow_sha),
            contextlib.redirect_stdout(io.StringIO()) as dry_run_output,
        ):
            dry_run_result = updater.main(
                ["--version", "1.2.3", "--root", str(self.root)]
            )

        self.assertEqual(0, dry_run_result)
        self.assertIn(expected_harness_pin, dry_run_output.getvalue())
        self.assertIn(expected_workflow_pin, dry_run_output.getvalue())
        self.assertEqual(harness_original, self.harness.read_text(encoding="utf-8"))
        self.assertEqual(workflow_original, self.workflow.read_text(encoding="utf-8"))

        with (
            patch.object(updater, "fetch_bytes", return_value=harness_body),
            patch.object(updater, "resolve_workflow_sha", return_value=workflow_sha),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()) as check_error,
        ):
            check_result = updater.main(
                ["--version", "1.2.3", "--root", str(self.root), "--check"]
            )

        self.assertEqual(1, check_result)
        self.assertIn("Fullsend pins are stale.", check_error.getvalue())
        self.assertEqual(harness_original, self.harness.read_text(encoding="utf-8"))
        self.assertEqual(workflow_original, self.workflow.read_text(encoding="utf-8"))

    def test_write_applies_all_resolved_pins(self) -> None:
        harness_original = (
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/'
            f'v0.9.0/harness/review.yaml#sha256={"a" * 64}"\n'
        )
        workflow_original = (
            "uses: fullsend-ai/fullsend/.github/workflows/reusable-ci.yml@"
            f"{'b' * 40} # v0.9.0\n"
        )
        self.harness.write_text(harness_original, encoding="utf-8")
        self.workflow.write_text(workflow_original, encoding="utf-8")
        harness_body = b"new harness content\n"
        digest = hashlib.sha256(harness_body).hexdigest()
        workflow_sha = "c" * 40

        with (
            patch.object(updater, "fetch_bytes", return_value=harness_body),
            patch.object(updater, "resolve_workflow_sha", return_value=workflow_sha),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            result = updater.main(
                [
                    "--version",
                    "v1.2.3",
                    "--root",
                    str(self.root),
                    "--write",
                    "--skip-lock-refresh",
                ]
            )

        self.assertEqual(0, result)
        self.assertIn(
            f"v1.2.3/harness/review.yaml#sha256={digest}",
            self.harness.read_text(encoding="utf-8"),
        )
        self.assertIn(
            f"@{workflow_sha} # v1.2.3",
            self.workflow.read_text(encoding="utf-8"),
        )

    def test_dry_run_reports_standalone_image_and_policy_pins(self) -> None:
        standalone = _stale_standalone_harness()
        standalone_path = self._write_pin_fixture(standalone)

        with (
            patch.object(updater, "fetch_bytes", side_effect=_fake_fetch()),
            patch.object(updater, "resolve_workflow_sha", return_value="c" * 40),
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            result = updater.main(["--version", "v1.2.3", "--root", str(self.root)])

        self.assertEqual(0, result)
        printed = output.getvalue()
        self.assertIn(_new_image_pin(), printed)
        self.assertIn(_new_policy_url(), printed)
        self.assertEqual(standalone, standalone_path.read_text(encoding="utf-8"))

    def test_check_reports_stale_standalone_pins(self) -> None:
        standalone = _stale_standalone_harness()
        standalone_path = self._write_pin_fixture(standalone)

        with (
            patch.object(updater, "fetch_bytes", side_effect=_fake_fetch()),
            patch.object(updater, "resolve_workflow_sha", return_value="c" * 40),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()) as error,
        ):
            result = updater.main(
                ["--version", "v1.2.3", "--root", str(self.root), "--check"]
            )

        self.assertEqual(1, result)
        self.assertIn("Fullsend pins are stale.", error.getvalue())
        self.assertEqual(standalone, standalone_path.read_text(encoding="utf-8"))

    def test_write_applies_standalone_image_and_policy_pins(self) -> None:
        standalone_path = self._write_pin_fixture(_stale_standalone_harness())

        with (
            patch.object(updater, "fetch_bytes", side_effect=_fake_fetch()),
            patch.object(updater, "resolve_workflow_sha", return_value="c" * 40),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            result = updater.main(
                [
                    "--version",
                    "v1.2.3",
                    "--root",
                    str(self.root),
                    "--write",
                    "--skip-lock-refresh",
                ]
            )

        self.assertEqual(0, result)
        written = standalone_path.read_text(encoding="utf-8")
        self.assertIn(f"image: {_new_image_pin()}\n", written)
        policy_line = next(
            line for line in written.splitlines() if line.startswith("policy: ")
        )
        self.assertEqual(f'policy: "{_new_policy_url()}"', policy_line)
        fragment = re.search(r"#sha256=([0-9a-f]{64})\"$", policy_line)
        self.assertIsNotNone(fragment)
        self.assertEqual(_POLICY_SHA256, fragment.group(1) if fragment else None)

    def test_standalone_pins_already_current_reports_all_match(self) -> None:
        current = _standalone_harness(
            image_digest=_UPSTREAM_IMAGE_DIGEST,
            version="v1.2.3",
            policy_sha=_POLICY_SHA256,
        )
        self._write_pin_fixture(current)
        current_base_digest = hashlib.sha256(_BASE_HARNESS_BODY).hexdigest()
        self.harness.write_text(
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/'
            f'v1.2.3/harness/review.yaml#sha256={current_base_digest}"\n',
            encoding="utf-8",
        )
        self.workflow.write_text(
            "uses: fullsend-ai/fullsend/.github/workflows/reusable-ci.yml@"
            f"{'c' * 40} # v1.2.3\n",
            encoding="utf-8",
        )

        with (
            patch.object(updater, "fetch_bytes", side_effect=_fake_fetch()),
            patch.object(updater, "resolve_workflow_sha", return_value="c" * 40),
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            result = updater.main(["--version", "v1.2.3", "--root", str(self.root)])

        self.assertEqual(0, result)
        self.assertIn(
            "All discovered Fullsend pins already match the target release.",
            output.getvalue(),
        )

    def test_standalone_policy_pin_preserves_single_quotes(self) -> None:
        standalone_path = self._write_pin_fixture(_stale_standalone_harness(quote="'"))

        with (
            patch.object(updater, "fetch_bytes", side_effect=_fake_fetch()),
            patch.object(updater, "resolve_workflow_sha", return_value="c" * 40),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            result = updater.main(
                [
                    "--version",
                    "v1.2.3",
                    "--root",
                    str(self.root),
                    "--write",
                    "--skip-lock-refresh",
                ]
            )

        self.assertEqual(0, result)
        policy_line = next(
            line
            for line in standalone_path.read_text(encoding="utf-8").splitlines()
            if line.startswith("policy: ")
        )
        self.assertEqual(f"policy: '{_new_policy_url()}'", policy_line)

    def test_double_quoted_image_pin_is_rewritten_and_keeps_double_quotes(
        self,
    ) -> None:
        stale_digest = "d" * 64
        standalone_path = self._write_pin_fixture(
            _stale_standalone_harness().replace(
                f"image: ghcr.io/fullsend-ai/fullsend-sandbox@sha256:{stale_digest}",
                f'image: "ghcr.io/fullsend-ai/fullsend-sandbox@sha256:{stale_digest}"',
            )
        )

        with (
            patch.object(updater, "fetch_bytes", side_effect=_fake_fetch()),
            patch.object(updater, "resolve_workflow_sha", return_value="c" * 40),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            result = updater.main(
                [
                    "--version",
                    "v1.2.3",
                    "--root",
                    str(self.root),
                    "--write",
                    "--skip-lock-refresh",
                ]
            )

        self.assertEqual(0, result)
        image_line = next(
            line
            for line in standalone_path.read_text(encoding="utf-8").splitlines()
            if line.startswith("image: ")
        )
        self.assertEqual(f'image: "{_new_image_pin()}"', image_line)

    def test_single_quoted_image_pin_is_rewritten_and_keeps_single_quotes(
        self,
    ) -> None:
        stale_digest = "d" * 64
        standalone_path = self._write_pin_fixture(
            _stale_standalone_harness().replace(
                f"image: ghcr.io/fullsend-ai/fullsend-sandbox@sha256:{stale_digest}",
                f"image: 'ghcr.io/fullsend-ai/fullsend-sandbox@sha256:{stale_digest}'",
            )
        )

        with (
            patch.object(updater, "fetch_bytes", side_effect=_fake_fetch()),
            patch.object(updater, "resolve_workflow_sha", return_value="c" * 40),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            result = updater.main(
                [
                    "--version",
                    "v1.2.3",
                    "--root",
                    str(self.root),
                    "--write",
                    "--skip-lock-refresh",
                ]
            )

        self.assertEqual(0, result)
        image_line = next(
            line
            for line in standalone_path.read_text(encoding="utf-8").splitlines()
            if line.startswith("image: ")
        )
        self.assertEqual(f"image: '{_new_image_pin()}'", image_line)

    def test_trailing_comment_on_image_and_policy_survives_rewrite(self) -> None:
        stale_policy = (
            'policy: "https://raw.githubusercontent.com/fullsend-ai/agents/'
            f'v0.58.0/policies/base.yaml#sha256={"f" * 64}"'
        )
        stale_image = f"image: ghcr.io/fullsend-ai/fullsend-sandbox@sha256:{'d' * 64}"
        standalone_path = self._write_pin_fixture(
            "role: retro\n"
            f"{stale_policy} # upstream policy pin\n"
            f"{stale_image} # upstream image pin\n"
        )

        with (
            patch.object(updater, "fetch_bytes", side_effect=_fake_fetch()),
            patch.object(updater, "resolve_workflow_sha", return_value="c" * 40),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            result = updater.main(
                [
                    "--version",
                    "v1.2.3",
                    "--root",
                    str(self.root),
                    "--write",
                    "--skip-lock-refresh",
                ]
            )

        self.assertEqual(0, result)
        written = standalone_path.read_text(encoding="utf-8")
        self.assertIn(f'policy: "{_new_policy_url()}" # upstream policy pin\n', written)
        self.assertIn(f"image: {_new_image_pin()} # upstream image pin\n", written)

    def test_crlf_file_is_rewritten_and_keeps_crlf(self) -> None:
        standalone_path = self._write_pin_fixture(_stale_standalone_harness())
        standalone_path.write_bytes(
            standalone_path.read_bytes().replace(b"\n", b"\r\n")
        )

        with (
            patch.object(updater, "fetch_bytes", side_effect=_fake_fetch()),
            patch.object(updater, "resolve_workflow_sha", return_value="c" * 40),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            result = updater.main(
                [
                    "--version",
                    "v1.2.3",
                    "--root",
                    str(self.root),
                    "--write",
                    "--skip-lock-refresh",
                ]
            )

        self.assertEqual(0, result)
        written = standalone_path.read_bytes()
        self.assertEqual(written.count(b"\n"), written.count(b"\r\n"))
        self.assertIn(f"image: {_new_image_pin()}\r\n".encode(), written)
        self.assertIn(f'policy: "{_new_policy_url()}"\r\n'.encode(), written)

    def test_bom_file_with_stale_image_pin_is_rewritten(self) -> None:
        bom_body = (
            "\ufeff"
            f"image: ghcr.io/fullsend-ai/fullsend-sandbox@sha256:{'d' * 64}\n"
            "role: retro\n"
            f'policy: "https://raw.githubusercontent.com/fullsend-ai/agents/'
            f'v0.58.0/policies/base.yaml#sha256={"f" * 64}"\n'
        )
        standalone_path = self._write_pin_fixture(bom_body)

        with (
            patch.object(updater, "fetch_bytes", side_effect=_fake_fetch()),
            patch.object(updater, "resolve_workflow_sha", return_value="c" * 40),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            result = updater.main(
                [
                    "--version",
                    "v1.2.3",
                    "--root",
                    str(self.root),
                    "--write",
                    "--skip-lock-refresh",
                ]
            )

        self.assertEqual(0, result)
        written_bytes = standalone_path.read_bytes()
        # Strict decode: the rewrite must stay valid UTF-8.
        written = written_bytes.decode("utf-8")
        self.assertIn(f"image: {_new_image_pin()}\n", written)
        self.assertIn(f'policy: "{_new_policy_url()}"\n', written)
        self.assertNotIn("d" * 64, written)

    def test_unparseable_image_line_raises_update_error(self) -> None:
        self._write_pin_fixture(
            _stale_standalone_harness().replace(
                f"image: ghcr.io/fullsend-ai/fullsend-sandbox@sha256:{'d' * 64}",
                "image: not-a-pin",
            )
        )

        with (
            patch.object(updater, "fetch_bytes", side_effect=_fake_fetch()),
            patch.object(updater, "resolve_workflow_sha", return_value="c" * 40),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()) as error,
        ):
            result = updater.main(["--version", "v1.2.3", "--root", str(self.root)])

        self.assertEqual(2, result)
        self.assertTrue(error.getvalue().startswith("ERROR:"))
        self.assertIn("image", error.getvalue())

    def test_unparseable_policy_line_raises_update_error(self) -> None:
        self._write_pin_fixture(
            _stale_standalone_harness().replace(
                'policy: "https://raw.githubusercontent.com/fullsend-ai/agents/'
                f'v0.58.0/policies/base.yaml#sha256={"f" * 64}"',
                "policy: not-a-pin",
            )
        )

        with (
            patch.object(updater, "fetch_bytes", side_effect=_fake_fetch()),
            patch.object(updater, "resolve_workflow_sha", return_value="c" * 40),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()) as error,
        ):
            result = updater.main(["--version", "v1.2.3", "--root", str(self.root)])

        self.assertEqual(2, result)
        self.assertTrue(error.getvalue().startswith("ERROR:"))
        self.assertIn("policy", error.getvalue())

    def test_standalone_harness_missing_role_returns_error(self) -> None:
        self._write_pin_fixture(
            _stale_standalone_harness().replace("role: retro\n", "")
        )

        with (
            patch.object(updater, "fetch_bytes", side_effect=_fake_fetch()),
            patch.object(updater, "resolve_workflow_sha", return_value="c" * 40),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()) as error,
        ):
            result = updater.main(["--version", "v1.2.3", "--root", str(self.root)])

        self.assertEqual(2, result)
        self.assertTrue(error.getvalue().startswith("ERROR:"))
        self.assertIn("role", error.getvalue())

    def test_dotdot_role_is_rejected(self) -> None:
        for role in ("..", "."):
            with self.subTest(role=role):
                standalone_body = _stale_standalone_harness().replace(
                    "role: retro\n", f"role: {role}\n"
                )
                standalone = self._write_pin_fixture(standalone_body)
                harness_before = self.harness.read_text(encoding="utf-8")
                workflow_before = self.workflow.read_text(encoding="utf-8")
                standalone_before = standalone.read_text(encoding="utf-8")

                with (
                    patch.object(updater, "fetch_bytes", side_effect=_fake_fetch()),
                    patch.object(
                        updater, "resolve_workflow_sha", return_value="c" * 40
                    ),
                    contextlib.redirect_stdout(io.StringIO()),
                    contextlib.redirect_stderr(io.StringIO()) as error,
                ):
                    result = updater.main(
                        [
                            "--version",
                            "v1.2.3",
                            "--root",
                            str(self.root),
                            "--write",
                            "--skip-lock-refresh",
                        ]
                    )

                self.assertEqual(2, result)
                self.assertTrue(error.getvalue().startswith("ERROR:"))
                self.assertIn("single path segment", error.getvalue())
                self.assertEqual(
                    harness_before, self.harness.read_text(encoding="utf-8")
                )
                self.assertEqual(
                    workflow_before, self.workflow.read_text(encoding="utf-8")
                )
                self.assertEqual(
                    standalone_before, standalone.read_text(encoding="utf-8")
                )

    def test_upstream_harness_without_image_returns_error(self) -> None:
        self._write_pin_fixture(_stale_standalone_harness())

        with (
            patch.object(
                updater,
                "fetch_bytes",
                side_effect=_fake_fetch(upstream_harness=b"role: retro\n"),
            ),
            patch.object(updater, "resolve_workflow_sha", return_value="c" * 40),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()) as error,
        ):
            result = updater.main(["--version", "v1.2.3", "--root", str(self.root)])

        self.assertEqual(2, result)
        self.assertTrue(error.getvalue().startswith("ERROR:"))
        self.assertIn("harness/retro.yaml", error.getvalue())

    def test_base_harness_file_is_not_double_rewritten(self) -> None:
        combined = (
            _BASE_HARNESS_STALE
            + "role: retro\n"
            + _stale_standalone_harness().replace("role: retro\n", "")
        )
        self.harness.write_text(combined, encoding="utf-8")
        self.workflow.write_text(_WORKFLOW_STALE, encoding="utf-8")

        plan = updater.update_standalone_harness_file(self.harness, "v1.2.3", {}, 5.0)

        self.assertIsNone(plan)
        with (
            patch.object(updater, "fetch_bytes", side_effect=_fake_fetch()),
            patch.object(updater, "resolve_workflow_sha", return_value="c" * 40),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            result = updater.main(
                [
                    "--version",
                    "v1.2.3",
                    "--root",
                    str(self.root),
                    "--write",
                    "--skip-lock-refresh",
                ]
            )

        self.assertEqual(0, result)
        written = self.harness.read_text(encoding="utf-8")
        self.assertIn(
            f"image: ghcr.io/fullsend-ai/fullsend-sandbox@sha256:{'d' * 64}", written
        )
        self.assertIn(f"policies/base.yaml#sha256={'f' * 64}", written)
        self.assertIn("v1.2.3/harness/review.yaml", written)

    def test_standalone_harness_with_nested_base_pin_is_not_base_owned(self) -> None:
        nested_base = (
            "env:\n"
            "  default:\n"
            '    base: "https://raw.githubusercontent.com/fullsend-ai/agents/'
            f'v9.9.9/harness/retro.yaml#sha256={"a" * 64}"\n'
        )
        standalone_path = self._write_pin_fixture(
            nested_base + _stale_standalone_harness()
        )

        with patch.object(updater, "fetch_bytes", side_effect=_fake_fetch()):
            plan = updater.update_standalone_harness_file(
                standalone_path, "v1.2.3", {}, 5.0
            )

        self.assertIsNotNone(plan)
        with (
            patch.object(updater, "fetch_bytes", side_effect=_fake_fetch()),
            patch.object(updater, "resolve_workflow_sha", return_value="c" * 40),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            result = updater.main(
                [
                    "--version",
                    "v1.2.3",
                    "--root",
                    str(self.root),
                    "--write",
                    "--skip-lock-refresh",
                ]
            )

        self.assertEqual(0, result)
        written = standalone_path.read_text(encoding="utf-8")
        self.assertIn(f"image: {_new_image_pin()}\n", written)
        self.assertIn(f'policy: "{_new_policy_url()}"', written)
        # The nested base line survives; its pin may be refreshed by
        # update_harness_file, but it must not block the standalone edits.
        self.assertIn("harness/retro.yaml", written)

    def test_workflow_update_preserves_quoted_scalars_and_comment_formatting(
        self,
    ) -> None:
        prefix = "fullsend-ai/fullsend/.github/workflows/reusable-ci.yml@"
        single_sha = "a" * 40
        double_sha = "b" * 40
        unquoted_sha = "d" * 40
        workflow_original = (
            "jobs:\n"
            f"  single:\n    uses: '{prefix}{single_sha}' # v0.9.0\n"
            f'  double:\n    uses: "{prefix}{double_sha}"  #  v0.9.1\n'
            f"  unquoted:\n    uses: {prefix}{unquoted_sha}\n"
        )
        self.workflow.write_text(workflow_original, encoding="utf-8")
        workflow_sha = "c" * 40

        plan = updater.update_workflow_file(self.workflow, "v1.2.3", workflow_sha)

        expected = (
            "jobs:\n"
            f"  single:\n    uses: '{prefix}{workflow_sha}' # v1.2.3\n"
            f'  double:\n    uses: "{prefix}{workflow_sha}"  #  v1.2.3\n'
            f"  unquoted:\n    uses: {prefix}{workflow_sha} # v1.2.3\n"
        )
        self.assertIsNotNone(plan)
        assert plan is not None
        self.assertEqual(expected, plan.updated.decode("utf-8"))

    def test_comment_only_workflow_pin_is_not_counted_or_rewritten(self) -> None:
        harness_original = (
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/'
            f'v0.9.0/harness/review.yaml#sha256={"a" * 64}"\n'
        )
        workflow_original = (
            "# uses: fullsend-ai/fullsend/.github/workflows/reusable-ci.yml@"
            f"{'b' * 40} # v0.9.0\n"
        )
        self.harness.write_text(harness_original, encoding="utf-8")
        self.workflow.write_text(workflow_original, encoding="utf-8")

        with (
            patch.object(updater, "fetch_bytes", return_value=b"harness\n"),
            patch.object(updater, "resolve_workflow_sha", return_value="c" * 40),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()) as error,
        ):
            result = updater.main(
                [
                    "--version",
                    "v1.2.3",
                    "--root",
                    str(self.root),
                    "--write",
                    "--skip-lock-refresh",
                ]
            )

        self.assertEqual(2, result)
        self.assertIn(
            "ERROR: no Fullsend reusable workflow pins found", error.getvalue()
        )
        self.assertEqual(workflow_original, self.workflow.read_text(encoding="utf-8"))

    def test_comment_only_harness_pin_is_not_counted_or_rewritten(self) -> None:
        harness_original = f"# {_TEST_HARNESS_URL}#sha256={'a' * 64}\n"
        workflow_original = (
            "uses: fullsend-ai/fullsend/.github/workflows/reusable-ci.yml@"
            f"{'b' * 40} # v0.9.0\n"
        )
        self.harness.write_text(harness_original, encoding="utf-8")
        self.workflow.write_text(workflow_original, encoding="utf-8")

        with (
            patch.object(
                updater, "fetch_bytes", return_value=b"updated harness\n"
            ) as fetch_bytes,
            patch.object(
                updater, "resolve_workflow_sha", return_value="c" * 40
            ) as resolve_workflow_sha,
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()) as error,
        ):
            result = updater.main(
                [
                    "--version",
                    "v1.2.3",
                    "--root",
                    str(self.root),
                    "--write",
                    "--skip-lock-refresh",
                ]
            )

        self.assertEqual(2, result)
        self.assertIn("no Fullsend agents harness pins found", error.getvalue())
        fetch_bytes.assert_not_called()
        resolve_workflow_sha.assert_not_called()
        self.assertEqual(harness_original, self.harness.read_text(encoding="utf-8"))
        self.assertEqual(workflow_original, self.workflow.read_text(encoding="utf-8"))

    def test_discover_targets_only_includes_yaml_extensions(self) -> None:
        for kind, directory in (
            ("harness", self.harness.parent),
            ("workflow", self.workflow.parent),
        ):
            filenames = (
                "accepted.yaml",
                "accepted.yml",
                "ignored.yxml",
                "ignored.yaaml",
            )
            for filename in filenames:
                (directory / filename).write_text("", encoding="utf-8")
            expected = sorted(directory / filename for filename in filenames[:2])

            self.assertEqual(
                expected,
                updater.discover_targets(self.root, explicit=None, kind=kind),
            )

    def test_fetch_bytes_accepts_matching_https_response(self) -> None:
        requested_url = _TEST_HARNESS_URL
        response = _FakeResponse(b"release content", requested_url)
        with (
            patch.object(updater, "build_opener") as build_opener,
            patch.object(updater, "monotonic", return_value=0.0),
        ):
            build_opener.return_value.open.return_value = response
            content = updater.fetch_bytes(requested_url, timeout=5.0)

        self.assertEqual(b"release content", content)
        self.assertIsInstance(
            build_opener.call_args.args[0], updater._NoRedirectHandler
        )
        open_call = build_opener.return_value.open.call_args
        self.assertEqual(requested_url, open_call.args[0].full_url)
        self.assertEqual(5.0, open_call.kwargs["timeout"])
        self.assertEqual([5.0, 5.0], response.socket_timeouts)

    def test_fetch_bytes_rejects_redirects_before_following(self) -> None:
        requested_url = _TEST_HARNESS_URL
        redirected_url = "https://example.invalid/redirected.yaml"
        requested_urls: list[str] = []

        def build_redirecting_opener(
            handler: updater._NoRedirectHandler,
        ) -> object:
            class RedirectingOpener:
                def open(self, request: updater.Request, timeout: float) -> None:
                    requested_urls.append(request.full_url)
                    handler.redirect_request(
                        request, None, 302, "Found", {}, redirected_url
                    )

            return RedirectingOpener()

        with (
            patch.object(
                updater, "build_opener", side_effect=build_redirecting_opener
            ) as build_opener,
            self.assertRaisesRegex(updater.UpdateError, "redirect rejected"),
        ):
            updater.fetch_bytes(requested_url, timeout=5.0)

        self.assertEqual([requested_url], requested_urls)
        self.assertIsInstance(
            build_opener.call_args.args[0], updater._NoRedirectHandler
        )

    def test_fetch_bytes_rejects_non_https_requests(self) -> None:
        with (
            patch.object(updater, "build_opener") as build_opener,
            self.assertRaisesRegex(updater.UpdateError, "non-HTTPS"),
        ):
            updater.fetch_bytes("http://example.invalid/review.yaml", timeout=5.0)

        build_opener.assert_not_called()

    def test_fetch_bytes_rejects_an_unexpected_final_url(self) -> None:
        requested_url = _TEST_HARNESS_URL
        response = _FakeResponse(
            b"must not be read", "https://example.invalid/redirected.yaml"
        )
        with patch.object(updater, "build_opener") as build_opener:
            build_opener.return_value.open.return_value = response
            with self.assertRaisesRegex(updater.UpdateError, "final response URL"):
                updater.fetch_bytes(requested_url, timeout=5.0)

        self.assertEqual(0, response.bytes_read)

    def test_fetch_bytes_rejects_oversized_responses(self) -> None:
        requested_url = _TEST_HARNESS_URL
        response = _FakeResponse(b"x" * (updater.MAX_RESPONSE_BYTES + 1), requested_url)
        with (
            patch.object(updater, "build_opener") as build_opener,
            patch.object(updater, "monotonic", return_value=0.0),
        ):
            build_opener.return_value.open.return_value = response
            with self.assertRaisesRegex(
                updater.UpdateError,
                f"{updater.MAX_RESPONSE_BYTES}-byte limit",
            ):
                updater.fetch_bytes(requested_url, timeout=5.0)

        self.assertEqual(updater.MAX_RESPONSE_BYTES + 1, response.bytes_read)
        self.assertEqual(1, response.read_sizes[-1])

    def test_fetch_bytes_enforces_total_read_deadline(self) -> None:
        requested_url = _TEST_HARNESS_URL
        response = _FakeResponse(b"release content", requested_url)
        with (
            patch.object(updater, "build_opener") as build_opener,
            patch.object(
                updater,
                "monotonic",
                side_effect=(
                    0.0,
                    0.0,
                    updater.NETWORK_READ_DEADLINE_SECONDS + 0.1,
                ),
            ),
        ):
            build_opener.return_value.open.return_value = response
            with self.assertRaisesRegex(updater.UpdateError, "deadline"):
                updater.fetch_bytes(requested_url, timeout=5.0)

        self.assertEqual([5.0], response.socket_timeouts)

    def test_updater_errors_use_uppercase_prefix(self) -> None:
        with (
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()) as error,
        ):
            result = updater.main(
                ["--version", "not-a-version", "--root", str(self.root)]
            )

        self.assertEqual(2, result)
        self.assertTrue(error.getvalue().startswith("ERROR: invalid version"))

    def test_write_error_returns_status_two_without_multi_file_rollback(
        self,
    ) -> None:
        old_harness_digest = "a" * 64
        old_workflow_sha = "b" * 40
        harness_original = (
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/'
            f'v0.9.0/harness/review.yaml#sha256={old_harness_digest}"\n'
        )
        workflow_original = (
            "uses: fullsend-ai/fullsend/.github/workflows/reusable-ci.yml@"
            f"{old_workflow_sha} # v0.9.0\n"
        )
        self.harness.write_text(harness_original, encoding="utf-8")
        self.workflow.write_text(workflow_original, encoding="utf-8")
        harness_body = b"updated harness content\n"
        harness_digest = hashlib.sha256(harness_body).hexdigest()
        workflow_sha = "c" * 40
        real_replace = updater.os.replace

        def fail_workflow_replace(source: str, destination: str | Path) -> None:
            if Path(destination) == self.workflow:
                raise OSError("simulated replace failure")
            real_replace(source, destination)

        with (
            patch.object(updater, "fetch_bytes", return_value=harness_body),
            patch.object(updater, "resolve_workflow_sha", return_value=workflow_sha),
            patch.object(updater.os, "replace", side_effect=fail_workflow_replace),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()) as error,
        ):
            result = updater.main(
                [
                    "--version",
                    "v1.2.3",
                    "--root",
                    str(self.root),
                    "--write",
                    "--skip-lock-refresh",
                ]
            )

        self.assertEqual(2, result)
        self.assertIn(
            "ERROR: failed to write .github/workflows/review.yml: "
            "simulated replace failure",
            error.getvalue(),
        )
        self.assertIn(
            f"v1.2.3/harness/review.yaml#sha256={harness_digest}",
            self.harness.read_text(encoding="utf-8"),
        )
        self.assertEqual(workflow_original, self.workflow.read_text(encoding="utf-8"))

    def test_write_preserves_file_changed_during_network_planning(self) -> None:
        harness_original = (
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/'
            f'v0.9.0/harness/review.yaml#sha256={"a" * 64}"\n'
        )
        newer_harness = harness_original + "# changed during planning\n"
        workflow_original = (
            "uses: fullsend-ai/fullsend/.github/workflows/reusable-ci.yml@"
            f"{'b' * 40} # v0.9.0\n"
        )
        self.harness.write_text(harness_original, encoding="utf-8")
        self.workflow.write_text(workflow_original, encoding="utf-8")

        def mutate_harness_during_fetch(url: str, timeout: float) -> bytes:
            self.harness.write_text(newer_harness, encoding="utf-8")
            return b"updated harness content\n"

        with (
            patch.object(
                updater, "fetch_bytes", side_effect=mutate_harness_during_fetch
            ),
            patch.object(updater, "resolve_workflow_sha", return_value="c" * 40),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()) as error,
        ):
            result = updater.main(
                [
                    "--version",
                    "v1.2.3",
                    "--root",
                    str(self.root),
                    "--write",
                    "--skip-lock-refresh",
                ]
            )

        self.assertEqual(2, result)
        self.assertIn(
            ".fullsend/harness/review.yaml changed since planning", error.getvalue()
        )
        self.assertIn("re-run the updater to plan again", error.getvalue())
        self.assertEqual(newer_harness, self.harness.read_text(encoding="utf-8"))
        self.assertEqual(workflow_original, self.workflow.read_text(encoding="utf-8"))

    def test_explicit_target_cannot_escape_repository_root(self) -> None:
        outside = self.root.parent / f"{self.root.name}-outside.yaml"
        outside.write_text("base: unused\n", encoding="utf-8")
        self.addCleanup(outside.unlink)

        with self.assertRaisesRegex(updater.UpdateError, "escapes repository root"):
            updater.resolve_target(self.root, str(outside))

    def test_explicit_symlink_cannot_escape_repository_root(self) -> None:
        with tempfile.TemporaryDirectory(dir=self.root.parent) as outside_directory:
            outside_file = Path(outside_directory) / "secret.yaml"
            outside_file.write_text("outside data\n", encoding="utf-8")
            self.harness.symlink_to(outside_file)

            with self.assertRaisesRegex(
                updater.UpdateError, "target path escapes repository root"
            ):
                updater.resolve_target(self.root, str(self.harness))

    def test_harness_directory_symlink_cannot_escape_repository_root(self) -> None:
        with tempfile.TemporaryDirectory(dir=self.root.parent) as outside_directory:
            outside_file = Path(outside_directory) / "review.yaml"
            outside_file.write_text("outside data\n", encoding="utf-8")
            self.harness.parent.rmdir()
            self.harness.parent.symlink_to(
                outside_file.parent, target_is_directory=True
            )

            with self.assertRaisesRegex(
                updater.UpdateError, "target directory escapes repository root"
            ):
                updater.discover_targets(self.root, explicit=None, kind="harness")

    def test_resolve_workflow_sha_uses_lightweight_tag_sha(self) -> None:
        expected_sha = "a" * 40
        result = subprocess.CompletedProcess(
            args=["git", "ls-remote"],
            returncode=0,
            stdout=f"{expected_sha}\trefs/tags/v1.2.3\n",
            stderr="",
        )

        with patch.object(updater.subprocess, "run", return_value=result):
            actual_sha = updater.resolve_workflow_sha("v1.2.3", timeout=5.0)

        self.assertEqual(expected_sha, actual_sha)

    def test_resolve_workflow_sha_prefers_peeled_annotated_tag_sha(self) -> None:
        tag_sha = "a" * 40
        commit_sha = "b" * 40
        result = subprocess.CompletedProcess(
            args=["git", "ls-remote"],
            returncode=0,
            stdout=(
                f"{tag_sha}\trefs/tags/v1.2.3\n{commit_sha}\trefs/tags/v1.2.3^{{}}\n"
            ),
            stderr="",
        )

        with patch.object(updater.subprocess, "run", return_value=result):
            actual_sha = updater.resolve_workflow_sha("v1.2.3", timeout=5.0)

        self.assertEqual(commit_sha, actual_sha)

    def test_resolve_workflow_sha_rejects_missing_tag(self) -> None:
        result = subprocess.CompletedProcess(
            args=["git", "ls-remote"], returncode=0, stdout="", stderr=""
        )

        with (
            patch.object(updater.subprocess, "run", return_value=result),
            self.assertRaisesRegex(
                updater.UpdateError, "release tag v1.2.3 was not found"
            ),
        ):
            updater.resolve_workflow_sha("v1.2.3", timeout=5.0)

    def test_written_prerelease_pin_is_accepted_by_integrity_parser(self) -> None:
        version = "v1.2.3-rc.1+build.2"
        harness_original = (
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/'
            f'v0.9.0/harness/review.yaml#sha256={"a" * 64}"\n'
        )
        workflow_original = (
            "uses: fullsend-ai/fullsend/.github/workflows/reusable-ci.yml@"
            f"{'b' * 40} # v0.9.0\n"
        )
        self.harness.write_text(harness_original, encoding="utf-8")
        self.workflow.write_text(workflow_original, encoding="utf-8")
        harness_body = b"updated harness content\n"
        expected_digest = hashlib.sha256(harness_body).hexdigest()
        workflow_sha = "c" * 40

        with (
            patch.object(updater, "fetch_bytes", return_value=harness_body),
            patch.object(updater, "resolve_workflow_sha", return_value=workflow_sha),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            result = updater.main(
                [
                    "--version",
                    version,
                    "--root",
                    str(self.root),
                    "--write",
                    "--skip-lock-refresh",
                ]
            )

        self.assertEqual(0, result)
        base_value = (
            self.harness.read_text(encoding="utf-8").splitlines()[0].split('"')[1]
        )
        parsed = checker.parse_pinned_base(base_value)
        self.assertEqual(
            "https://raw.githubusercontent.com/fullsend-ai/agents/"
            f"{version}/harness/review.yaml",
            parsed.fetch_url,
        )
        self.assertEqual(expected_digest, parsed.expected_sha256)

    def test_check_detects_and_write_resyncs_stale_doc_references(self) -> None:
        old_sha = "3454a2e4ee2b667e2ed71fa9d384edc6de3d4f74"  # pragma: allowlist secret
        workflow_sha = "d" * 40
        harness_original = (
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/'
            f'v0.9.0/harness/review.yaml#sha256={"a" * 64}"\n'
        )
        workflow_original = (
            "uses: fullsend-ai/fullsend/.github/workflows/reusable-dispatch.yml@"
            f"{old_sha} # v0.45.0\n"
        )
        doc_path = self.root / "docs" / "architecture" / "ProtoBotV2.md"
        doc_path.parent.mkdir(parents=True)
        doc_original = (
            "Call `fullsend-ai/fullsend/.github/workflows/reusable-dispatch.yml` "
            "at\n"
            f"`{old_sha}` (v0.45.0), using its supported custom-poller\n"
            "`matrix` input.\n\n"
            "[fullsend-runner]: https://github.com/fullsend-ai/fullsend/blob/"
            f"{old_sha}/.github/workflows/reusable-dispatch.yml#L1673-L1878\n"
            "[harness-enumeration]: https://github.com/fullsend-ai/fullsend/blob/"
            f"{old_sha}/internal/harnessdispatch/enumerate.go#L76-L94\n"
        )
        self.harness.write_text(harness_original, encoding="utf-8")
        self.workflow.write_text(workflow_original, encoding="utf-8")
        doc_path.write_text(doc_original, encoding="utf-8")
        harness_body = b"updated harness content\n"

        with (
            patch.object(updater, "fetch_bytes", return_value=harness_body),
            patch.object(updater, "resolve_workflow_sha", return_value=workflow_sha),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()) as check_error,
        ):
            check_result = updater.main(
                ["--version", "v1.2.3", "--root", str(self.root), "--check"]
            )

        self.assertEqual(1, check_result)
        self.assertIn("Fullsend pins are stale.", check_error.getvalue())
        self.assertEqual(doc_original, doc_path.read_text(encoding="utf-8"))

        with (
            patch.object(updater, "fetch_bytes", return_value=harness_body),
            patch.object(updater, "resolve_workflow_sha", return_value=workflow_sha),
            contextlib.redirect_stdout(io.StringIO()) as write_output,
        ):
            write_result = updater.main(
                [
                    "--version",
                    "v1.2.3",
                    "--root",
                    str(self.root),
                    "--write",
                    "--skip-lock-refresh",
                ]
            )

        self.assertEqual(0, write_result)
        updated_doc = doc_path.read_text(encoding="utf-8")
        self.assertNotIn(f"`{old_sha}` (v0.45.0)", updated_doc)
        self.assertNotIn(
            f"blob/{old_sha}/.github/workflows/reusable-dispatch.yml",
            updated_doc,
        )
        self.assertNotIn("v0.45.0", updated_doc)
        self.assertIn(f"`{workflow_sha}` (v1.2.3)", updated_doc)
        self.assertIn(
            "https://github.com/fullsend-ai/fullsend/blob/"
            f"{workflow_sha}/.github/workflows/reusable-dispatch.yml#L1673-L1878",
            updated_doc,
        )
        # Source permalinks under /internal/ are not rewritten by the updater:
        self.assertIn(
            "https://github.com/fullsend-ai/fullsend/blob/"
            f"{old_sha}/internal/harnessdispatch/enumerate.go#L76-L94",
            updated_doc,
        )
        self.assertIn(str(doc_path.relative_to(self.root)), write_output.getvalue())

        with (
            patch.object(updater, "fetch_bytes", return_value=harness_body),
            patch.object(updater, "resolve_workflow_sha", return_value=workflow_sha),
            contextlib.redirect_stdout(io.StringIO()) as recheck_output,
        ):
            recheck_result = updater.main(
                ["--version", "v1.2.3", "--root", str(self.root), "--check"]
            )

        self.assertEqual(0, recheck_result)
        self.assertIn(
            "All discovered Fullsend pins already match the target release.",
            recheck_output.getvalue(),
        )

    def test_doc_discovery_is_recursive_and_optional(self) -> None:
        # No docs/ directory at all: discovery returns an empty list rather
        # than raising, unlike the required harness/workflow directories.
        self.assertEqual(
            [], updater.discover_targets(self.root, explicit=None, kind="doc")
        )

        nested = self.root / "docs" / "architecture" / "deep" / "notes.md"
        nested.parent.mkdir(parents=True)
        nested.write_text("no fullsend references here\n", encoding="utf-8")
        ignored = self.root / "docs" / "ignored.txt"
        ignored.write_text("not markdown\n", encoding="utf-8")

        self.assertEqual(
            [nested],
            updater.discover_targets(self.root, explicit=None, kind="doc"),
        )

    def test_doc_discovery_excludes_architecture_decision_records(self) -> None:
        adr_path = self.root / "docs" / "decisions" / "0001-example.md"
        adr_path.parent.mkdir(parents=True)
        adr_path.write_text("decision record\n", encoding="utf-8")
        doc_path = self.root / "docs" / "architecture.md"
        doc_path.write_text("architecture doc\n", encoding="utf-8")

        discovered = updater.discover_targets(self.root, explicit=None, kind="doc")
        self.assertEqual([doc_path], discovered)

        with self.assertRaisesRegex(
            updater.UpdateError,
            "cannot rewrite architecture decision records under docs/decisions/",
        ):
            updater.discover_targets(
                self.root,
                explicit=[str(adr_path.relative_to(self.root))],
                kind="doc",
            )

    def test_update_doc_file_ignores_non_fullsend_blob_urls(self) -> None:
        sha = "e" * 40
        doc_path = self.root / "docs" / "architecture.md"
        doc_path.parent.mkdir(parents=True)
        doc_path.write_text(
            "[other]: https://github.com/redhat-et/ProtoBot/blob/"
            f"{sha}/docs/architecture.md#section\n",
            encoding="utf-8",
        )

        plan = updater.update_doc_file(doc_path, "v1.2.3", "f" * 40)

        self.assertIsNone(plan)

    def test_update_doc_file_ignores_non_workflow_blob_urls(self) -> None:
        sha = "e" * 40
        doc_path = self.root / "docs" / "architecture.md"
        doc_path.parent.mkdir(parents=True)
        doc_path.write_text(
            "[harness-enumeration]: https://github.com/fullsend-ai/fullsend/blob/"
            f"{sha}/internal/harnessdispatch/enumerate.go#L76-L94\n",
            encoding="utf-8",
        )

        plan = updater.update_doc_file(doc_path, "v1.2.3", "f" * 40)

        self.assertIsNone(plan)

    def test_main_with_doc_file_resyncs_explicit_doc_path(self) -> None:
        old_sha = "3454a2e4ee2b667e2ed71fa9d384edc6de3d4f74"  # pragma: allowlist secret
        workflow_sha = "d" * 40
        harness_original = (
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/'
            f'v1.2.3/harness/review.yaml#sha256={"a" * 64}"\n'
        )
        workflow_original = (
            "uses: fullsend-ai/fullsend/.github/workflows/reusable-dispatch.yml@"
            f"{workflow_sha} # v1.2.3\n"
        )
        self.harness.write_text(harness_original, encoding="utf-8")
        self.workflow.write_text(workflow_original, encoding="utf-8")
        harness_body = b"harness content\n"

        explicit_doc = self.root / "custom" / "guide.md"
        explicit_doc.parent.mkdir(parents=True)
        explicit_doc_original = (
            "Call `fullsend-ai/fullsend/.github/workflows/reusable-dispatch.yml` "
            "at\n"
            f"`{old_sha}` (v0.45.0).\n\n"
            "[fullsend-runner]: https://github.com/fullsend-ai/fullsend/blob/"
            f"{old_sha}/.github/workflows/reusable-dispatch.yml#L1673-L1878\n"
        )
        explicit_doc.write_text(explicit_doc_original, encoding="utf-8")

        with (
            patch.object(updater, "fetch_bytes", return_value=harness_body),
            patch.object(updater, "resolve_workflow_sha", return_value=workflow_sha),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()) as check_error,
        ):
            check_result = updater.main(
                [
                    "--version",
                    "v1.2.3",
                    "--root",
                    str(self.root),
                    "--doc-file",
                    str(explicit_doc.relative_to(self.root)),
                    "--check",
                ]
            )

        self.assertEqual(1, check_result)
        self.assertIn("Fullsend pins are stale.", check_error.getvalue())
        self.assertEqual(
            explicit_doc_original, explicit_doc.read_text(encoding="utf-8")
        )

        with (
            patch.object(updater, "fetch_bytes", return_value=harness_body),
            patch.object(updater, "resolve_workflow_sha", return_value=workflow_sha),
            contextlib.redirect_stdout(io.StringIO()) as write_output,
        ):
            write_result = updater.main(
                [
                    "--version",
                    "v1.2.3",
                    "--root",
                    str(self.root),
                    "--doc-file",
                    str(explicit_doc.relative_to(self.root)),
                    "--write",
                    "--skip-lock-refresh",
                ]
            )

        self.assertEqual(0, write_result)
        updated_doc = explicit_doc.read_text(encoding="utf-8")
        self.assertNotIn(old_sha, updated_doc)
        self.assertNotIn("v0.45.0", updated_doc)
        self.assertIn(f"`{workflow_sha}` (v1.2.3)", updated_doc)
        self.assertIn(
            "https://github.com/fullsend-ai/fullsend/blob/"
            f"{workflow_sha}/.github/workflows/reusable-dispatch.yml#L1673-L1878",
            updated_doc,
        )
        self.assertIn(str(explicit_doc.relative_to(self.root)), write_output.getvalue())

        with (
            patch.object(updater, "fetch_bytes", return_value=harness_body),
            patch.object(updater, "resolve_workflow_sha", return_value=workflow_sha),
            contextlib.redirect_stdout(io.StringIO()) as recheck_output,
        ):
            recheck_result = updater.main(
                [
                    "--version",
                    "v1.2.3",
                    "--root",
                    str(self.root),
                    "--doc-file",
                    str(explicit_doc.relative_to(self.root)),
                    "--check",
                ]
            )

        self.assertEqual(0, recheck_result)
        self.assertIn(
            "All discovered Fullsend pins already match the target release.",
            recheck_output.getvalue(),
        )

    def test_update_doc_file_ignores_non_fullsend_inline_pins(self) -> None:
        sha = "e" * 40
        doc_path = self.root / "docs" / "architecture.md"
        doc_path.parent.mkdir(parents=True)
        doc_path.write_text(
            "Call `some-org/other-tool/.github/workflows/reusable.yml` at\n"
            f"`{sha}` (v1.0.0), using its supported matrix input.\n"
            f"Another tool pin on same line: `{sha}` (v1.0.0) without context.\n",
            encoding="utf-8",
        )

        plan = updater.update_doc_file(doc_path, "v1.2.3", "f" * 40)

        self.assertIsNone(plan)

    def test_update_doc_file_resyncs_same_line_fullsend_inline_pin(self) -> None:
        sha = "e" * 40
        workflow_sha = "f" * 40
        doc_path = self.root / "docs" / "architecture.md"
        doc_path.parent.mkdir(parents=True)
        doc_path.write_text(
            f"Reference `fullsend-ai/fullsend` pin `{sha}` (v1.0.0).\n",
            encoding="utf-8",
        )

        plan = updater.update_doc_file(doc_path, "v1.2.3", workflow_sha)

        self.assertIsNotNone(plan)
        assert plan is not None
        self.assertIn(
            f"Reference `fullsend-ai/fullsend` pin `{workflow_sha}` (v1.2.3).\n",
            plan.updated.decode("utf-8"),
        )

    def test_update_doc_file_leaves_unrelated_inline_pin_on_same_line_unchanged(
        self,
    ) -> None:
        fullsend_old_sha = (
            "3454a2e4ee2b667e2ed71fa9d384edc6de3d4f74"  # pragma: allowlist secret
        )
        unrelated_sha = "e" * 40
        workflow_sha = "f" * 40
        doc_path = self.root / "docs" / "architecture.md"
        doc_path.parent.mkdir(parents=True)
        doc_path.write_text(
            "Call `fullsend-ai/fullsend/.github/workflows/reusable-dispatch.yml` at "
            f"`{fullsend_old_sha}` (v0.45.0) and unrelated-tool `{unrelated_sha}` (v2.0.0).\n",
            encoding="utf-8",
        )

        plan = updater.update_doc_file(doc_path, "v1.2.3", workflow_sha)

        self.assertIsNotNone(plan)
        assert plan is not None
        updated = plan.updated.decode("utf-8")
        self.assertIn(f"`{workflow_sha}` (v1.2.3)", updated)
        self.assertIn(f"`{unrelated_sha}` (v2.0.0)", updated)
        self.assertNotIn(fullsend_old_sha, updated)

        # When the Fullsend pin is already current, the unrelated pin produces no plan:
        doc_path.write_text(updated, encoding="utf-8")
        recheck_plan = updater.update_doc_file(doc_path, "v1.2.3", workflow_sha)
        self.assertIsNone(recheck_plan)

    def test_update_doc_file_leaves_preceding_unrelated_inline_pin_on_same_line_unchanged(
        self,
    ) -> None:
        fullsend_old_sha = (
            "3454a2e4ee2b667e2ed71fa9d384edc6de3d4f74"  # pragma: allowlist secret
        )
        unrelated_sha = "e" * 40
        workflow_sha = "f" * 40
        doc_path = self.root / "docs" / "architecture.md"
        doc_path.parent.mkdir(parents=True)
        doc_path.write_text(
            f"Reference `fullsend-ai/fullsend`: unrelated-tool `{unrelated_sha}` (v2.0.0) "
            "before calling `fullsend-ai/fullsend/.github/workflows/reusable-dispatch.yml` at "
            f"`{fullsend_old_sha}` (v0.45.0).\n",
            encoding="utf-8",
        )

        plan = updater.update_doc_file(doc_path, "v1.2.3", workflow_sha)

        self.assertIsNotNone(plan)
        assert plan is not None
        updated = plan.updated.decode("utf-8")
        self.assertIn(f"`{workflow_sha}` (v1.2.3)", updated)
        self.assertIn(f"`{unrelated_sha}` (v2.0.0)", updated)
        self.assertNotIn(fullsend_old_sha, updated)

        # When the Fullsend pin is already current, the unrelated pin produces no plan:
        doc_path.write_text(updated, encoding="utf-8")
        recheck_plan = updater.update_doc_file(doc_path, "v1.2.3", workflow_sha)
        self.assertIsNone(recheck_plan)

    def test_update_doc_file_disambiguates_preceding_unrelated_pin_by_lineage(
        self,
    ) -> None:
        fullsend_old_sha = (
            "3454a2e4ee2b667e2ed71fa9d384edc6de3d4f74"  # pragma: allowlist secret
        )
        unrelated_sha = "e" * 40
        workflow_sha = "f" * 40
        doc_path = self.root / "docs" / "architecture.md"
        doc_path.parent.mkdir(parents=True)
        doc_path.write_text(
            f"Call `fullsend-ai/fullsend` with unrelated-tool `{unrelated_sha}` (v2.0.0) "
            f"and workflow pin `{fullsend_old_sha}` (v0.45.0).\n",
            encoding="utf-8",
        )

        plan = updater.update_doc_file(
            doc_path, "v1.2.3", workflow_sha, known_shas={fullsend_old_sha}
        )

        self.assertIsNotNone(plan)
        assert plan is not None
        updated = plan.updated.decode("utf-8")
        self.assertIn(f"`{workflow_sha}` (v1.2.3)", updated)
        self.assertIn(f"`{unrelated_sha}` (v2.0.0)", updated)
        self.assertNotIn(fullsend_old_sha, updated)

    def test_update_doc_file_skips_ambiguous_multiple_pins_in_same_context(
        self,
    ) -> None:
        sha1 = "a" * 40
        sha2 = "b" * 40
        workflow_sha = "f" * 40
        doc_path = self.root / "docs" / "architecture.md"
        doc_path.parent.mkdir(parents=True)
        doc_path.write_text(
            f"Reference `fullsend-ai/fullsend`: tool `{sha1}` (v1.0.0) and package `{sha2}` (v2.0.0).\n",
            encoding="utf-8",
        )

        plan = updater.update_doc_file(doc_path, "v1.2.3", workflow_sha)
        self.assertIsNone(plan)

    def test_update_doc_file_resyncs_inline_pin_with_preceding_paragraphs(
        self,
    ) -> None:
        fullsend_old_sha = (
            "3454a2e4ee2b667e2ed71fa9d384edc6de3d4f74"  # pragma: allowlist secret
        )
        workflow_sha = "f" * 40
        doc_path = self.root / "docs" / "architecture" / "ProtoBotV2.md"
        doc_path.parent.mkdir(parents=True)
        preceding_paragraphs = "\n\n".join(
            f"### Section {i}\n\n"
            f"Paragraph {i}: This is background prose describing architectural components "
            "and lifecycle invariants for ProtoBot V2 execution and coordination. "
            "It establishes context before any workflow pins are referenced."
            for i in range(1, 30)
        )
        doc_text = (
            "# Specification\n\n"
            f"{preceding_paragraphs}\n\n"
            "## Appendix C: Coordinator execution contract\n\n"
            "Call `fullsend-ai/fullsend/.github/workflows/reusable-dispatch.yml` at\n"
            f"`{fullsend_old_sha}` (v0.45.0), using its supported custom poller.\n"
        )
        self.assertGreater(len(doc_text), 4096)
        doc_path.write_text(doc_text, encoding="utf-8")

        plan = updater.update_doc_file(doc_path, "v1.2.3", workflow_sha, root=self.root)

        self.assertIsNotNone(plan)
        assert plan is not None
        updated = plan.updated.decode("utf-8")
        self.assertIn(f"`{workflow_sha}` (v1.2.3)", updated)
        self.assertNotIn(fullsend_old_sha, updated)

        doc_path.write_text(updated, encoding="utf-8")
        recheck_plan = updater.update_doc_file(
            doc_path, "v1.2.3", workflow_sha, root=self.root
        )
        self.assertIsNone(recheck_plan)

    def test_discover_known_shas_bounds_traversal_to_root(self) -> None:
        with tempfile.TemporaryDirectory() as outer_dir:
            outer_path = Path(outer_dir).resolve()
            outer_workflows = outer_path / ".github" / "workflows"
            outer_workflows.mkdir(parents=True)
            outer_wf = outer_workflows / "reusable.yml"
            outer_wf.write_text(
                f"uses: fullsend-ai/fullsend/.github/workflows/reusable-ci.yml@{'d' * 40}\n",
                encoding="utf-8",
            )
            repo_root = outer_path / "my_repo"
            repo_root.mkdir()
            doc_path = repo_root / "docs" / "architecture.md"
            doc_path.parent.mkdir(parents=True)
            doc_path.write_text("# Doc\n", encoding="utf-8")

            discovered = updater._discover_known_shas(doc_path, "", root=repo_root)
            self.assertEqual(discovered, set())

    def test_discover_known_shas_ignores_invalid_utf8_in_workflows(self) -> None:
        self.workflow.write_text(
            f"uses: fullsend-ai/fullsend/.github/workflows/reusable-ci.yml@{'b' * 40}\n",
            encoding="utf-8",
        )
        bad_wf = self.workflow.parent / "invalid.yml"
        bad_wf.write_bytes(b"\xff\xfe\x00\x00invalid-utf8")
        doc_path = self.root / "docs" / "doc.md"
        doc_path.parent.mkdir(parents=True, exist_ok=True)
        doc_path.write_text("# Doc\n", encoding="utf-8")

        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            discovered = updater._discover_known_shas(doc_path, "", root=self.root)
        self.assertIn("b" * 40, discovered)

    def test_discover_known_shas_warns_on_unreadable_workflow(self) -> None:
        bad_wf = self.workflow.parent / "invalid.yml"
        bad_wf.write_bytes(b"\xff\xfe\x00\x00invalid-utf8")
        doc_path = self.root / "docs" / "doc.md"
        doc_path.parent.mkdir(parents=True, exist_ok=True)
        doc_path.write_text("# Doc\n", encoding="utf-8")

        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            updater._discover_known_shas(doc_path, "", root=self.root)

        self.assertIn("WARNING: unable to read workflow", stderr.getvalue())
        self.assertIn("invalid.yml", stderr.getvalue())

    def test_discover_known_shas_climbs_without_root(self) -> None:
        self.workflow.write_text(
            f"uses: fullsend-ai/fullsend/.github/workflows/reusable-ci.yml@{'c' * 40}\n",
            encoding="utf-8",
        )
        nested_doc = self.root / "docs" / "sub" / "deep" / "doc.md"
        nested_doc.parent.mkdir(parents=True, exist_ok=True)
        nested_doc.write_text("# Doc\n", encoding="utf-8")

        discovered = updater._discover_known_shas(nested_doc, "", root=None)
        self.assertIn("c" * 40, discovered)

    def test_update_doc_file_resyncs_inline_pin_wrapped_across_multiple_lines(
        self,
    ) -> None:
        fullsend_old_sha = (
            "3454a2e4ee2b667e2ed71fa9d384edc6de3d4f74"  # pragma: allowlist secret
        )
        workflow_sha = "f" * 40
        doc_path = self.root / "docs" / "doc.md"
        doc_path.parent.mkdir(parents=True, exist_ok=True)
        doc_path.write_text(
            "Call `fullsend-ai/fullsend/.github/workflows/reusable-dispatch.yml`\n"
            "with custom parameters configured for coordinator execution across multiple lines at\n"
            f"`{fullsend_old_sha}` (v0.45.0), using its supported custom poller.\n",
            encoding="utf-8",
        )

        plan = updater.update_doc_file(doc_path, "v1.2.3", workflow_sha)

        self.assertIsNotNone(plan)
        assert plan is not None
        updated = plan.updated.decode("utf-8")
        self.assertIn(f"`{workflow_sha}` (v1.2.3)", updated)
        self.assertNotIn(fullsend_old_sha, updated)

    def test_update_doc_file_ignores_inline_pin_with_context_in_different_paragraph(
        self,
    ) -> None:
        sha = "e" * 40
        doc_path = self.root / "docs" / "doc.md"
        doc_path.parent.mkdir(parents=True, exist_ok=True)
        doc_path.write_text(
            "First paragraph references `fullsend-ai/fullsend` workflows.\n\n"
            f"Second paragraph mentions unrelated pin `{sha}` (v1.0.0).\n",
            encoding="utf-8",
        )

        plan = updater.update_doc_file(doc_path, "v1.2.3", "f" * 40)
        self.assertIsNone(plan)

    def test_build_parser_description_matches_module_docstring(self) -> None:
        parser = updater.build_parser()
        self.assertEqual(parser.description, updater.__doc__)

    def test_doc_directory_symlink_cannot_escape_repository_root(self) -> None:
        with tempfile.TemporaryDirectory(dir=self.root.parent) as outside_directory:
            outside_file = Path(outside_directory) / "notes.md"
            outside_file.write_text("outside data\n", encoding="utf-8")
            (self.root / "docs").symlink_to(
                Path(outside_directory), target_is_directory=True
            )

            with self.assertRaisesRegex(
                updater.UpdateError, "target directory escapes repository root"
            ):
                updater.discover_targets(self.root, explicit=None, kind="doc")


class FullsendLockRefreshTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.root = Path(temporary_directory.name).resolve()
        self.harness = self.root / ".fullsend" / "harness" / "review.yaml"
        self.workflow = self.root / ".github" / "workflows" / "review.yml"
        self.harness.parent.mkdir(parents=True)
        self.workflow.parent.mkdir(parents=True)
        self.harness.write_text(
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/'
            f'v0.9.0/harness/review.yaml#sha256={"a" * 64}"\n',
            encoding="utf-8",
        )
        self.workflow.write_text(
            "uses: fullsend-ai/fullsend/.github/workflows/reusable-ci.yml@"
            f"{'b' * 40} # v0.9.0\n",
            encoding="utf-8",
        )
        self.harness_body = b"updated harness content\n"
        self.workflow_sha = "c" * 40

    def run_write(self, extra_args: list[str] | None = None) -> tuple[int, str, str]:
        with (
            patch.object(updater, "fetch_bytes", return_value=self.harness_body),
            patch.object(
                updater, "resolve_workflow_sha", return_value=self.workflow_sha
            ),
            contextlib.redirect_stdout(io.StringIO()) as out,
            contextlib.redirect_stderr(io.StringIO()) as err,
        ):
            result = updater.main(
                ["--version", "v1.2.3", "--root", str(self.root), "--write"]
                + (extra_args or [])
            )
        return result, out.getvalue(), err.getvalue()

    def test_write_refreshes_lock_by_default(self) -> None:
        """Run `fullsend lock --all --update` after writing pins."""
        completed = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="Locked 2 harness(es).\n", stderr=""
        )

        with patch.object(updater.subprocess, "run", return_value=completed) as run:
            result, out, _ = self.run_write()

        self.assertEqual(0, result)
        self.assertIn("Refreshed .fullsend/lock.yaml.", out)
        run.assert_called_once()
        command = run.call_args.args[0]
        self.assertEqual(
            [
                "fullsend",
                "lock",
                "--all",
                "--update",
                "--fullsend-dir",
                str(self.root / ".fullsend"),
            ],
            command,
        )

    def test_custom_fullsend_binary_is_used_for_refresh(self) -> None:
        """Pass --fullsend-bin through instead of assuming `fullsend`."""
        completed = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="", stderr=""
        )

        with patch.object(updater.subprocess, "run", return_value=completed) as run:
            result, _, _ = self.run_write(["--fullsend-bin", "/opt/fullsend"])

        self.assertEqual(0, result)
        self.assertEqual("/opt/fullsend", run.call_args.args[0][0])

    def test_skip_lock_refresh_does_not_invoke_fullsend(self) -> None:
        """Honor --skip-lock-refresh by never shelling out to fullsend."""
        with patch.object(updater.subprocess, "run") as run:
            result, out, _ = self.run_write(["--skip-lock-refresh"])

        self.assertEqual(0, result)
        self.assertNotIn("Refreshed .fullsend/lock.yaml.", out)
        run.assert_not_called()

    def test_lock_refresh_failure_reports_status_two(self) -> None:
        """Surface a non-zero fullsend lock exit as an ERROR, not success."""
        completed = subprocess.CompletedProcess(
            args=[], returncode=1, stdout="", stderr="loading harness: boom\n"
        )

        with patch.object(updater.subprocess, "run", return_value=completed):
            result, _, err = self.run_write()

        self.assertEqual(2, result)
        self.assertIn("refreshing .fullsend/lock.yaml failed", err)
        self.assertIn("loading harness: boom", err)

    def test_lock_refresh_missing_binary_reports_status_two(self) -> None:
        """Report a missing fullsend executable instead of a raw traceback."""
        with patch.object(updater.subprocess, "run", side_effect=FileNotFoundError):
            result, _, err = self.run_write()

        self.assertEqual(2, result)
        self.assertIn("fullsend is required to refresh", err)
        self.assertIn("--skip-lock-refresh", err)

    def test_lock_refresh_oserror_reports_status_two(self) -> None:
        """Report any OS error from the refresh command without a traceback."""
        with patch.object(
            updater.subprocess, "run", side_effect=PermissionError("denied")
        ):
            result, _, err = self.run_write()

        self.assertEqual(2, result)
        self.assertIn("cannot run fullsend to refresh", err)
        self.assertIn("denied", err)

    def test_lock_refresh_timeout_reports_status_two(self) -> None:
        """Report a lock refresh timeout instead of letting it propagate."""
        with patch.object(
            updater.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(cmd=["fullsend"], timeout=30.0),
        ):
            result, _, err = self.run_write()

        self.assertEqual(2, result)
        self.assertIn("timed out after 300s refreshing .fullsend/lock.yaml", err)
        self.assertIn("--lock-timeout", err)

    def test_lock_timeout_is_separate_from_network_timeout(self) -> None:
        """Pass --lock-timeout only to the Fullsend lock subprocess."""
        completed = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="", stderr=""
        )

        with patch.object(updater.subprocess, "run", return_value=completed) as run:
            result, _, _ = self.run_write(["--lock-timeout", "5"])

        self.assertEqual(0, result)
        self.assertEqual(5.0, run.call_args.kwargs["timeout"])

    def test_lock_refresh_skipped_without_fullsend_directory(self) -> None:
        """No-op cleanly when the target has no .fullsend directory at all."""
        with tempfile.TemporaryDirectory() as root_directory:
            self.assertIsNone(
                updater.refresh_lock(Path(root_directory), "fullsend", 30.0)
            )

    def test_lock_refresh_noop_does_not_report_refresh(self) -> None:
        """Do not claim a refresh when no .fullsend directory exists to update."""
        with patch.object(updater, "refresh_lock", return_value=None):
            result, out, _ = self.run_write()

        self.assertEqual(0, result)
        self.assertNotIn("Refreshed .fullsend/lock.yaml.", out)

    def test_already_current_pins_still_refresh_lock(self) -> None:
        """Refresh the lock even when no harness/workflow pin needed updating."""
        current_harness = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/"
            f"harness/review.yaml#sha256={hashlib.sha256(self.harness_body).hexdigest()}"
        )
        self.harness.write_text(f'base: "{current_harness}"\n', encoding="utf-8")
        self.workflow.write_text(
            "uses: fullsend-ai/fullsend/.github/workflows/reusable-ci.yml@"
            f"{self.workflow_sha} # v1.2.3\n",
            encoding="utf-8",
        )
        completed = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="", stderr=""
        )

        with patch.object(updater.subprocess, "run", return_value=completed) as run:
            result, out, _ = self.run_write()

        self.assertEqual(0, result)
        self.assertIn("already match the target release", out)
        self.assertIn("Refreshed .fullsend/lock.yaml.", out)
        run.assert_called_once()

    def test_check_and_write_are_mutually_exclusive(self) -> None:
        """Reject --check --write before planning or refreshing the lock."""
        with (
            self.assertRaises(SystemExit) as error,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            updater.main(
                [
                    "--version",
                    "v1.2.3",
                    "--root",
                    str(self.root),
                    "--check",
                    "--write",
                ]
            )

        self.assertEqual(2, error.exception.code)


class FullsendSetupPreviewTests(unittest.TestCase):
    def run_preview(
        self,
        current_workflow: bytes,
        generated_workflow: bytes,
        setup_state: setup_preview.SetupState,
    ) -> tuple[int, str, str]:
        with tempfile.TemporaryDirectory() as root_directory:
            root = Path(root_directory)
            workflow_path = root / ".github" / "workflows" / "fullsend.yaml"
            workflow_path.parent.mkdir(parents=True)
            workflow_path.write_bytes(current_workflow)
            planned_file = setup_preview.PlannedFile(
                ".github/workflows/fullsend.yaml", len(generated_workflow)
            )
            stdout = io.StringIO()
            stderr = io.StringIO()

            with (
                patch.object(
                    setup_preview, "resolve_cli_version", return_value="v1.2.3"
                ),
                patch.object(
                    setup_preview,
                    "run_setup_dry_run",
                    return_value=("", [planned_file], setup_state),
                ),
                patch.object(
                    setup_preview, "resolve_workflow_sha", return_value="a" * 40
                ),
                patch.object(
                    setup_preview, "resolve_runner", return_value="ubuntu-latest"
                ),
                patch.object(
                    setup_preview,
                    "resolve_ref_comment_separator",
                    return_value=" # ",
                ),
                patch.object(
                    setup_preview,
                    "render_generated_file",
                    return_value=generated_workflow,
                ),
                patch.object(setup_preview, "list_current_variables", return_value={}),
                patch.object(setup_preview, "list_current_secrets", return_value=set()),
                contextlib.redirect_stdout(stdout),
                contextlib.redirect_stderr(stderr),
            ):
                result = setup_preview.main(
                    [
                        "example-org/example-repo",
                        "--version",
                        "v1.2.3",
                        "--root",
                        str(root),
                    ]
                )

        return result, stdout.getvalue(), stderr.getvalue()

    def test_preview_returns_zero_when_workflows_and_settings_are_in_sync(self) -> None:
        workflow = b"jobs: {}\n"

        result, _, error = self.run_preview(
            workflow,
            workflow,
            setup_preview.SetupState({}, ()),
        )

        self.assertEqual(0, result)
        self.assertNotIn("# REVIEW REQUIRED", error)

    def test_preview_rejects_target_segments_starting_with_hyphen(self) -> None:
        for target in ("--force/example-org", "example-org/--force"):
            with self.subTest(target=target):
                error = io.StringIO()
                with (
                    self.assertRaises(SystemExit) as raised,
                    contextlib.redirect_stderr(error),
                ):
                    setup_preview.main(["--version", "v1.2.3", "--", target])

                self.assertEqual(2, raised.exception.code)
                self.assertIn(
                    "target must be a GitHub owner/repository", error.getvalue()
                )

    def test_preview_returns_three_when_generated_workflow_differs(self) -> None:
        result, output, error = self.run_preview(
            b"jobs: {}\n",
            b"jobs:\n  check: {}\n",
            setup_preview.SetupState({}, ()),
        )

        self.assertEqual(3, result)
        self.assertIn("+jobs:\n", output)
        self.assertIn("# REVIEW REQUIRED", error)

    def test_preview_returns_three_when_generated_secret_is_missing(self) -> None:
        workflow = (
            b"jobs:\n  check:\n    env:\n      TOKEN: ${{ secrets.DEPLOY_TOKEN }}\n"
        )

        result, _, error = self.run_preview(
            workflow,
            workflow,
            setup_preview.SetupState({}, ("DEPLOY_TOKEN",)),
        )

        self.assertEqual(3, result)
        self.assertIn("MISSING DEPLOY_TOKEN", error)
        self.assertIn("# REVIEW REQUIRED", error)

    def test_setup_state_rejects_secret_count_mismatches_with_status_2(self) -> None:
        output = (
            "Would commit: .github/workflows/fullsend.yaml (1 bytes)\n"
            "Would commit: .github/workflows/prioritize.yml (1 bytes)\n"
            "Would commit: .github/workflows/fullsend-fork-pr.yaml (1 bytes)\n"
            "Would set repository variables:\n\n"
            "Would set 2 repository secrets:\n"
            "  DEPLOY_TOKEN"
        )
        error = io.StringIO()

        with (
            tempfile.TemporaryDirectory() as root_directory,
            patch.object(setup_preview, "resolve_cli_version", return_value="v1.2.3"),
            patch.object(setup_preview, "run_command", return_value=output),
            contextlib.redirect_stderr(error),
        ):
            result = setup_preview.main(
                [
                    "example-org/example-repo",
                    "--version",
                    "v1.2.3",
                    "--root",
                    root_directory,
                ]
            )

        self.assertEqual(2, result)
        self.assertIn("declared 2 repository secrets but listed 1", error.getvalue())

    def test_managed_workflow_symlink_cannot_escape_repository_root(self) -> None:
        generated = b"generated"
        with (
            tempfile.TemporaryDirectory() as root_directory,
            tempfile.TemporaryDirectory() as outside_directory,
        ):
            root = Path(root_directory)
            workflow = root / ".github" / "workflows" / "fullsend.yaml"
            workflow.parent.mkdir(parents=True)
            outside_file = Path(outside_directory) / "secret.yaml"
            outside_file.write_bytes(b"private outside content\n")
            workflow.symlink_to(outside_file)
            planned = setup_preview.PlannedFile(
                ".github/workflows/fullsend.yaml", len(generated)
            )
            setup_state = setup_preview.SetupState({}, ())
            error = io.StringIO()
            output = io.StringIO()

            with (
                patch.object(
                    setup_preview, "resolve_cli_version", return_value="v1.2.3"
                ),
                patch.object(
                    setup_preview,
                    "run_setup_dry_run",
                    return_value=("", [planned], setup_state),
                ),
                patch.object(
                    setup_preview, "resolve_workflow_sha", return_value="c" * 40
                ),
                patch.object(
                    setup_preview, "resolve_runner", return_value="ubuntu-latest"
                ),
                patch.object(
                    setup_preview,
                    "resolve_ref_comment_separator",
                    return_value=" # ",
                ),
                patch.object(
                    setup_preview, "render_generated_file", return_value=generated
                ),
                contextlib.redirect_stderr(error),
                contextlib.redirect_stdout(output),
            ):
                result = setup_preview.main(
                    [
                        "example-org/example-repo",
                        "--version",
                        "v1.2.3",
                        "--root",
                        str(root),
                    ]
                )

        self.assertEqual(2, result)
        self.assertIn("managed workflow path escapes repository root", error.getvalue())
        self.assertNotIn(
            "private outside content", output.getvalue() + error.getvalue()
        )

    def test_setup_dry_run_parses_generated_files_variables_and_secrets(self) -> None:
        output = (
            "Would commit: .github/workflows/fullsend.yaml (120 bytes)\n"
            "Would commit: .github/workflows/prioritize.yml (240 bytes)\n"
            "Would commit: .github/workflows/fullsend-fork-pr.yaml (360 bytes)\n"
            "Would set repository variables:\n"
            "  SERVICE_URL = https://example.invalid/api\n\n"
            "  TIMEOUT_SECONDS = 30\n\n"
            "Would set 2 repository secrets:\n"
            "  DEPLOY_TOKEN\n"
            "  CLOUD_KEY\n"
            "\n"
            "Would remove stale vendored assets at .fullsend/bin/fullsend (if present)"
        )
        root = Path("/offline/repository")
        target = "example-org/example-repo"

        with patch.object(setup_preview, "run_command", return_value=output) as run:
            clean_output, files, state = setup_preview.run_setup_dry_run(
                target, root, timeout=5.0, version="v1.2.3"
            )

        run.assert_called_once_with(
            ["fullsend", "github", "setup", target, "--dry-run"], root, 5.0
        )
        self.assertEqual(output, clean_output)
        self.assertEqual(
            [
                setup_preview.PlannedFile(".github/workflows/fullsend.yaml", 120),
                setup_preview.PlannedFile(".github/workflows/prioritize.yml", 240),
                setup_preview.PlannedFile(
                    ".github/workflows/fullsend-fork-pr.yaml", 360
                ),
            ],
            files,
        )
        self.assertEqual(
            setup_preview.SetupState(
                {
                    "SERVICE_URL": "https://example.invalid/api",
                    "TIMEOUT_SECONDS": "30",
                },
                ("DEPLOY_TOKEN", "CLOUD_KEY"),
            ),
            state,
        )

    def test_setup_dry_run_rejects_extra_generated_path_before_resolution(self) -> None:
        output = (
            "Would commit: .github/workflows/fullsend.yaml (1 bytes)\n"
            "Would commit: .github/workflows/prioritize.yml (1 bytes)\n"
            "Would commit: .github/workflows/fullsend-fork-pr.yaml (1 bytes)\n"
            "Would commit: .github/workflows/unexpected.yml (1 bytes)\n"
            "Would set repository variables:\n\n"
            "Would set 0 repository secrets:\n"
        )
        error = io.StringIO()

        with (
            tempfile.TemporaryDirectory() as root_directory,
            patch.object(setup_preview, "resolve_cli_version", return_value="v1.2.3"),
            patch.object(setup_preview, "run_command", return_value=output),
            patch.object(setup_preview, "resolve_workflow_sha") as workflow_sha,
            patch.object(setup_preview, "resolve_runner") as runner,
            patch.object(
                setup_preview, "resolve_ref_comment_separator"
            ) as comment_separator,
            patch.object(
                setup_preview, "render_generated_file"
            ) as render_generated_file,
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(error),
        ):
            result = setup_preview.main(
                [
                    "example-org/example-repo",
                    "--version",
                    "v1.2.3",
                    "--root",
                    root_directory,
                ]
            )

        self.assertEqual(2, result)
        self.assertIn("unsupported generated paths", error.getvalue())
        workflow_sha.assert_not_called()
        runner.assert_not_called()
        comment_separator.assert_not_called()
        render_generated_file.assert_not_called()

    def test_setup_dry_run_rejects_missing_required_path(self) -> None:
        output = (
            "Would commit: .github/workflows/fullsend.yaml (1 bytes)\n"
            "Would commit: .github/workflows/fullsend-fork-pr.yaml (1 bytes)\n"
            "Would set repository variables:\n\n"
            "Would set 0 repository secrets:\n"
        )

        with (
            patch.object(setup_preview, "run_command", return_value=output),
            self.assertRaises(setup_preview.UpdateError) as raised,
        ):
            setup_preview.run_setup_dry_run(
                "example-org/example-repo",
                Path("/offline/repository"),
                timeout=5.0,
                version="v1.2.3",
            )

        self.assertIn("omitted required generated paths", str(raised.exception))
        self.assertIn(".github/workflows/prioritize.yml", str(raised.exception))

    def test_setup_dry_run_does_not_require_fork_pr_stub_before_v0_58_0(self) -> None:
        output = (
            "Would commit: .github/workflows/fullsend.yaml (1 bytes)\n"
            "Would commit: .github/workflows/prioritize.yml (1 bytes)\n"
            "Would set repository variables:\n\n"
            "Would set 0 repository secrets:\n"
        )

        with patch.object(setup_preview, "run_command", return_value=output):
            _, files, _ = setup_preview.run_setup_dry_run(
                "example-org/example-repo",
                Path("/offline/repository"),
                timeout=5.0,
                version="v0.57.1",
            )

        self.assertEqual(
            {".github/workflows/fullsend.yaml", ".github/workflows/prioritize.yml"},
            {item.path for item in files},
        )

    def test_setup_dry_run_requires_fork_pr_stub_at_boundary_v0_58_0(self) -> None:
        fork_pr_stub = ".github/workflows/fullsend-fork-pr.yaml"
        output_complete = (
            "Would commit: .github/workflows/fullsend.yaml (1 bytes)\n"
            "Would commit: .github/workflows/prioritize.yml (1 bytes)\n"
            f"Would commit: {fork_pr_stub} (1 bytes)\n"
            "Would set repository variables:\n\n"
            "Would set 0 repository secrets:\n"
        )

        with patch.object(setup_preview, "run_command", return_value=output_complete):
            _, files, _ = setup_preview.run_setup_dry_run(
                "example-org/example-repo",
                Path("/offline/repository"),
                timeout=5.0,
                version="v0.58.0",
            )

        self.assertEqual(
            {
                ".github/workflows/fullsend.yaml",
                ".github/workflows/prioritize.yml",
                fork_pr_stub,
            },
            {item.path for item in files},
        )

        output_missing = (
            "Would commit: .github/workflows/fullsend.yaml (1 bytes)\n"
            "Would commit: .github/workflows/prioritize.yml (1 bytes)\n"
            "Would set repository variables:\n\n"
            "Would set 0 repository secrets:\n"
        )

        with (
            patch.object(setup_preview, "run_command", return_value=output_missing),
            self.assertRaises(setup_preview.UpdateError) as raised,
        ):
            setup_preview.run_setup_dry_run(
                "example-org/example-repo",
                Path("/offline/repository"),
                timeout=5.0,
                version="v0.58.0",
            )

        self.assertIn("omitted required generated paths", str(raised.exception))
        self.assertIn(fork_pr_stub, str(raised.exception))

    def test_supports_template_boundary_and_prerelease_semantics(self) -> None:
        target_path = ".github/workflows/fullsend-fork-pr.yaml"

        # Boundary version v0.58.0 and above support the template.
        self.assertTrue(setup_preview._supports_template("v0.58.0", target_path))
        self.assertTrue(
            setup_preview._supports_template("v0.58.0+build.1", target_path)
        )
        self.assertTrue(setup_preview._supports_template("v0.58.1-rc.1", target_path))
        self.assertTrue(setup_preview._supports_template("v1.0.0", target_path))

        # Versions below the boundary and prereleases of the boundary do not.
        self.assertFalse(setup_preview._supports_template("v0.57.1", target_path))
        self.assertFalse(setup_preview._supports_template("v0.58.0-rc.1", target_path))
        self.assertFalse(
            setup_preview._supports_template("v0.58.0-alpha.2", target_path)
        )

        # Targets without a minimum version constraint are supported for all versions.
        self.assertTrue(
            setup_preview._supports_template(
                "v0.1.0", ".github/workflows/fullsend.yaml"
            )
        )

        # Reject malformed or unanchored version strings.
        invalid_versions = ("v0.58.0extra", "0.58.0", "v0.58", "not-a-version")
        for invalid in invalid_versions:
            with (
                self.subTest(invalid=invalid),
                self.assertRaises(setup_preview.UpdateError),
            ):
                setup_preview._parse_release_tuple(invalid)

    def test_preview_succeeds_for_pre_v0_58_0_target_without_fork_pr_stub(
        self,
    ) -> None:
        workflow = b"jobs: {}\n"
        output = (
            "Would commit: .github/workflows/fullsend.yaml "
            f"({len(workflow)} bytes)\n"
            "Would commit: .github/workflows/prioritize.yml "
            f"({len(workflow)} bytes)\n"
            "Would set repository variables:\n\n"
            "Would set 0 repository secrets:\n"
        )
        error = io.StringIO()

        with tempfile.TemporaryDirectory() as root_directory:
            root = Path(root_directory)
            workflows_dir = root / ".github" / "workflows"
            workflows_dir.mkdir(parents=True)
            (workflows_dir / "fullsend.yaml").write_bytes(workflow)
            (workflows_dir / "prioritize.yml").write_bytes(workflow)

            with (
                patch.object(
                    setup_preview, "resolve_cli_version", return_value="v0.57.1"
                ),
                patch.object(setup_preview, "run_command", return_value=output),
                patch.object(
                    setup_preview, "resolve_workflow_sha", return_value="a" * 40
                ),
                patch.object(
                    setup_preview, "resolve_runner", return_value="ubuntu-latest"
                ),
                patch.object(
                    setup_preview, "resolve_ref_comment_separator", return_value=" # "
                ),
                patch.object(
                    setup_preview, "render_generated_file", return_value=workflow
                ),
                patch.object(setup_preview, "list_current_variables", return_value={}),
                patch.object(setup_preview, "list_current_secrets", return_value=set()),
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(error),
            ):
                result = setup_preview.main(
                    [
                        "example-org/example-repo",
                        "--version",
                        "v0.57.1",
                        "--root",
                        root_directory,
                    ]
                )

        self.assertEqual(0, result)
        self.assertNotIn("omitted required generated paths", error.getvalue())
        self.assertNotIn("ERROR", error.getvalue())

    def test_template_by_target_mapping_is_fully_validated_at_latest_version(
        self,
    ) -> None:
        latest_version = max(
            (
                setup_preview.MIN_VERSION_BY_TARGET.get(path, "v0.0.0")
                for path in setup_preview.TEMPLATE_BY_TARGET
            ),
            key=setup_preview._parse_release_tuple,
        )

        for path in setup_preview.TEMPLATE_BY_TARGET:
            with self.subTest(path=path):
                self.assertTrue(setup_preview._supports_template(latest_version, path))

        # Every templated path participates in validation: none is silently
        # excluded for every version once the minimum-version gate is applied.
        self.assertEqual(
            set(setup_preview.TEMPLATE_BY_TARGET),
            {
                path
                for path in setup_preview.TEMPLATE_BY_TARGET
                if setup_preview._supports_template(latest_version, path)
            },
        )

    def test_setup_state_rejects_malformed_rows_and_missing_sections(self) -> None:
        invalid_outputs = (
            (
                "malformed variable row",
                (
                    "Would set repository variables:\n"
                    "  missing delimiter\n\n"
                    "Would set 0 repository secrets:\n"
                ),
            ),
            (
                "malformed secret row",
                (
                    "Would set repository variables:\n\n"
                    "Would set 1 repository secrets:\n  BAD-NAME\n"
                ),
            ),
            (
                "missing secrets section",
                "Would set repository variables:\n",
            ),
            (
                "missing variables section",
                "Would set 0 repository secrets:\n",
            ),
        )
        for label, output in invalid_outputs:
            with (
                self.subTest(label=label),
                self.assertRaises(setup_preview.UpdateError),
            ):
                setup_preview.parse_setup_state(output)

    def test_setup_state_rejects_trailing_text_after_vendored_assets_footer(
        self,
    ) -> None:
        output = (
            "Would set repository variables:\n\n"
            "Would set 0 repository secrets:\n"
            "Would remove stale vendored assets at .fullsend/bin/fullsend (if present)\n"
            "unexpected trailing line\n"
        )

        with self.assertRaises(setup_preview.UpdateError):
            setup_preview.parse_setup_state(output)

    def test_workflow_references_are_extracted_from_github_expressions(self) -> None:
        planned = setup_preview.PlannedFile(".github/workflows/review.yml", 0)
        current = (
            b'run: echo "${{ vars.OLD_URL }} ${{ secrets.OLD_TOKEN }} '
            b'${{ vars["OLD_INDEXED_URL"] }} ${{ secrets[\'OLD_INDEXED_TOKEN\'] }}"\n'
            b"# vars.IGNORED is not an expression\n"
        )
        generated = (
            b'run: echo "${{ vars.SERVICE_URL }} ${{ secrets.DEPLOY_TOKEN }} '
            b"${{ vars['INDEXED_SERVICE_URL'] }} "
            b'${{ secrets["INDEXED_DEPLOY_TOKEN"] }}"\n'
            b"# vars.IGNORED is not an expression\n"
        )
        rendered = [(planned, current, generated)]

        self.assertEqual(
            (
                {"SERVICE_URL", "INDEXED_SERVICE_URL"},
                {"DEPLOY_TOKEN", "INDEXED_DEPLOY_TOKEN"},
            ),
            setup_preview.extract_workflow_references(rendered, generated=True),
        )
        self.assertEqual(
            (
                {"OLD_URL", "OLD_INDEXED_URL"},
                {"OLD_TOKEN", "OLD_INDEXED_TOKEN"},
            ),
            setup_preview.extract_workflow_references(rendered, generated=False),
        )

    def test_indexed_workflow_references_are_reported_as_missing(self) -> None:
        planned = setup_preview.PlannedFile(".github/workflows/review.yml", 0)
        generated = (
            b'run: echo "${{ vars[\'SERVICE_URL\'] }} ${{ secrets["DEPLOY_TOKEN"] }}"\n'
        )
        rendered = [(planned, b"", generated)]
        variables, secrets = setup_preview.extract_workflow_references(
            rendered, generated=True
        )
        changes = setup_preview.compare_variables({}, {}, variables)
        output = io.StringIO()

        with contextlib.redirect_stderr(output):
            setup_preview.print_setup_state(
                setup_preview.SetupState({}, ()),
                changes,
                variables,
                set(),
                secrets,
                set(),
                set(),
            )

        self.assertIn(
            "REVIEW SERVICE_URL: generated workflow references it",
            output.getvalue(),
        )
        self.assertIn("MISSING DEPLOY_TOKEN [generated workflow]", output.getvalue())

    def test_managed_header_names_the_upstream_file(self) -> None:
        self.assertEqual(
            "# This file is managed by fullsend. Do not edit it directly.\n"
            "# Upstream: https://github.com/fullsend-ai/fullsend/blob/main/"
            "internal/scaffold/fullsend-repo/.github/workflows/fullsend.yaml\n",
            setup_preview.managed_header(".github/workflows/fullsend.yaml"),
        )

    def test_resolve_ref_comment_separator_reads_supported_literal(self) -> None:
        with patch.object(
            setup_preview,
            "fetch_bytes",
            return_value=b'uses += " # " + opts.UpstreamTag',
        ):
            separator = setup_preview.resolve_ref_comment_separator(
                "v1.2.3", timeout=5.0
            )

        self.assertEqual(" # ", separator)

    def test_render_generated_files_for_each_template(self) -> None:
        dispatch_target = ".github/workflows/fullsend.yaml"
        prioritize_target = ".github/workflows/prioritize.yml"
        stub_target = ".github/workflows/fullsend-fork-pr.yaml"
        dispatch_template = (
            b"uses: __REUSABLE_DISPATCH__\n"
            b"ref: __FULLSEND_AI_REF__\n"
            b"runner: __GH_RUNNER__\n"
        )
        prioritize_template = (
            b"uses: __REUSABLE_WORKFLOW__\n"
            b"ref: __FULLSEND_AI_REF__\n"
            b"runner: __GH_RUNNER__\n"
        )
        stub_template = (
            b"name: fullsend-fork-pr\nref: __FULLSEND_AI_REF__\nrunner: __GH_RUNNER__\n"
        )
        version = "v1.2.3"
        workflow_sha = "a" * 40
        ref = f"{workflow_sha} # {version}"

        with patch.object(
            setup_preview,
            "fetch_bytes",
            side_effect=[dispatch_template, prioritize_template, stub_template],
        ):
            dispatch = setup_preview.render_generated_file(
                dispatch_target,
                version,
                workflow_sha,
                "ubuntu-latest",
                " # ",
                timeout=5.0,
            )
            prioritize = setup_preview.render_generated_file(
                prioritize_target,
                version,
                workflow_sha,
                "ubuntu-latest",
                " # ",
                timeout=5.0,
            )
            stub = setup_preview.render_generated_file(
                stub_target,
                version,
                workflow_sha,
                "ubuntu-latest",
                " # ",
                timeout=5.0,
            )

        expected_dispatch = (
            setup_preview.managed_header(dispatch_target)
            + "uses: fullsend-ai/fullsend/.github/workflows/"
            f"reusable-dispatch.yml@{ref}\n"
            f"ref: {ref}\n"
            "runner: ubuntu-latest\n"
        ).encode("utf-8")
        expected_prioritize = (
            setup_preview.managed_header(prioritize_target)
            + "uses: fullsend-ai/fullsend/.github/workflows/"
            f"reusable-prioritize.yml@{ref}\n"
            f"ref: {ref}\n"
            "runner: ubuntu-latest\n"
        ).encode("utf-8")
        expected_stub = (
            setup_preview.managed_header(stub_target) + "name: fullsend-fork-pr\n"
            f"ref: {ref}\n"
            "runner: ubuntu-latest\n"
        ).encode("utf-8")
        self.assertEqual(expected_dispatch, dispatch)
        self.assertEqual(expected_prioritize, prioritize)
        self.assertEqual(expected_stub, stub)

    def test_render_prioritize_retains_install_mode_for_pre_v0_56_1(self) -> None:
        # `prioritize.yml` carried `install_mode: per-org` only before
        # v0.56.1 (see references/github-setup.md); the unconditional
        # string substitution in render_generated_file is a no-op once the
        # upstream template drops the line. Cover both sides of that
        # boundary explicitly so a regression in either direction fails here
        # instead of surfacing as a stale documentation claim.
        prioritize_target = ".github/workflows/prioritize.yml"
        workflow_sha = "b" * 40

        legacy_version = "v0.50.0"
        legacy_template = (
            b"uses: __REUSABLE_WORKFLOW__\n"
            b"install_mode: per-org\n"
            b"ref: __FULLSEND_AI_REF__\n"
            b"runner: __GH_RUNNER__\n"
        )
        with patch.object(setup_preview, "fetch_bytes", return_value=legacy_template):
            legacy = setup_preview.render_generated_file(
                prioritize_target,
                legacy_version,
                workflow_sha,
                "ubuntu-latest",
                " # ",
                timeout=5.0,
            )
        legacy_ref = f"{workflow_sha} # {legacy_version}"
        expected_legacy = (
            setup_preview.managed_header(prioritize_target)
            + "uses: fullsend-ai/fullsend/.github/workflows/"
            f"reusable-prioritize.yml@{legacy_ref}\n"
            "install_mode: per-repo\n"
            f"ref: {legacy_ref}\n"
            "runner: ubuntu-latest\n"
        ).encode("utf-8")
        self.assertEqual(expected_legacy, legacy)

        modern_version = "v0.58.0"
        modern_template = (
            b"uses: __REUSABLE_WORKFLOW__\n"
            b"ref: __FULLSEND_AI_REF__\n"
            b"runner: __GH_RUNNER__\n"
        )
        with patch.object(setup_preview, "fetch_bytes", return_value=modern_template):
            modern = setup_preview.render_generated_file(
                prioritize_target,
                modern_version,
                workflow_sha,
                "ubuntu-latest",
                " # ",
                timeout=5.0,
            )
        modern_ref = f"{workflow_sha} # {modern_version}"
        expected_modern = (
            setup_preview.managed_header(prioritize_target)
            + "uses: fullsend-ai/fullsend/.github/workflows/"
            f"reusable-prioritize.yml@{modern_ref}\n"
            f"ref: {modern_ref}\n"
            "runner: ubuntu-latest\n"
        ).encode("utf-8")
        self.assertEqual(expected_modern, modern)
        self.assertNotIn(b"install_mode", modern)

    def test_prioritize_fixture_omits_install_mode_like_the_live_workflow(
        self,
    ) -> None:
        # Fixture-parity guard: the modern template fixture in
        # test_render_generated_files_for_each_template must keep matching
        # the live repository workflow it mocks. If this starts failing
        # because the live file gained install_mode back, update that
        # fixture (and the pre/post-v0.56.1 split above) to match, rather
        # than deleting this assertion.
        live_workflow = (
            _REPOSITORY_ROOT / ".github" / "workflows" / "prioritize.yml"
        ).read_text(encoding="utf-8")
        self.assertNotIn(
            "install_mode",
            live_workflow,
            "live .github/workflows/prioritize.yml gained install_mode back; "
            "update the modern template fixture in "
            "test_render_generated_files_for_each_template to match",
        )

    def test_preview_rejects_reconstructed_byte_count_mismatch(self) -> None:
        generated = b"generated"
        planned = setup_preview.PlannedFile(
            ".github/workflows/fullsend.yaml", len(generated) + 1
        )
        error = io.StringIO()

        with (
            tempfile.TemporaryDirectory() as root_directory,
            patch.object(setup_preview, "resolve_cli_version", return_value="v1.2.3"),
            patch.object(
                setup_preview,
                "run_setup_dry_run",
                return_value=("", [planned], setup_preview.SetupState({}, ())),
            ),
            patch.object(setup_preview, "resolve_workflow_sha", return_value="a" * 40),
            patch.object(setup_preview, "resolve_runner", return_value="ubuntu-latest"),
            patch.object(
                setup_preview, "resolve_ref_comment_separator", return_value=" # "
            ),
            patch.object(
                setup_preview, "render_generated_file", return_value=generated
            ),
            contextlib.redirect_stderr(error),
        ):
            result = setup_preview.main(
                [
                    "example-org/example-repo",
                    "--version",
                    "v1.2.3",
                    "--root",
                    root_directory,
                ]
            )

        self.assertEqual(2, result)
        self.assertIn(
            "reconstructed .github/workflows/fullsend.yaml is 9 bytes",
            error.getvalue(),
        )
        self.assertIn("reported 10 bytes", error.getvalue())


if __name__ == "__main__":
    unittest.main()
