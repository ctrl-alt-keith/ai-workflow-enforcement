from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import unittest

from enforcement.github_repository_identity import verify_local_repository_identity


@dataclass(frozen=True)
class Result:
    returncode: int
    stdout: str = ""
    stderr: str = ""


class RepositoryIdentityTests(unittest.TestCase):
    def test_matching_fetch_push_locator_and_provider_id_are_verified(self) -> None:
        verification = _verify()

        self.assertTrue(verification.verified)
        self.assertEqual("ctrl-alt-keith/sample", verification.observed_repository)
        self.assertEqual(7, verification.observed_repository_id)

    def test_wrong_owner_is_mismatch(self) -> None:
        verification = _verify(
            fetch="git@github.com:someone-else/sample.git",
            push="git@github.com:someone-else/sample.git",
        )

        self.assertEqual("mismatch", verification.status)

    def test_transferred_or_renamed_stale_remote_is_mismatch(self) -> None:
        verification = _verify(
            fetch="git@github.com:old-owner/old-name.git",
            push="git@github.com:old-owner/old-name.git",
        )

        self.assertEqual("mismatch", verification.status)
        self.assertEqual("old-owner/old-name", verification.observed_repository)

    def test_ambiguous_fetch_remote_is_unverified(self) -> None:
        verification = _verify(
            fetch="git@github.com:ctrl-alt-keith/sample.git\nhttps://github.com/ctrl-alt-keith/sample.git"
        )

        self.assertEqual("unverified", verification.status)

    def test_ported_github_remote_is_unverified_before_provider_lookup(self) -> None:
        for url in (
            "https://github.com:8443/ctrl-alt-keith/sample.git",
            "https://github.com:invalid/ctrl-alt-keith/sample.git",
        ):
            with self.subTest(url=url):
                provider_calls: list[tuple[str, ...]] = []
                verification = _verify(fetch=url, push=url, provider_calls=provider_calls)
                self.assertEqual("unverified", verification.status)
                self.assertEqual([], provider_calls)

    def test_malformed_bracketed_remote_is_unverified_before_provider_lookup(self) -> None:
        provider_calls: list[tuple[str, ...]] = []
        malformed = "https://[github.com/ctrl-alt-keith/sample.git"

        verification = _verify(
            fetch=malformed,
            push=malformed,
            provider_calls=provider_calls,
        )

        self.assertEqual("unverified", verification.status)
        self.assertEqual([], provider_calls)

    def test_different_effective_push_destination_blocks_provider_lookup(self) -> None:
        provider_calls: list[tuple[str, ...]] = []
        verification = _verify(
            push="git@github.com:someone-else/sample.git",
            provider_calls=provider_calls,
        )

        self.assertEqual("mismatch", verification.status)
        self.assertIn("fetch locator", verification.detail)
        self.assertEqual([], provider_calls)

    def test_multiple_effective_push_destinations_block_provider_lookup(self) -> None:
        provider_calls: list[tuple[str, ...]] = []
        verification = _verify(
            push=(
                "git@github.com:ctrl-alt-keith/sample.git\n"
                "git@github.com:someone-else/sample.git"
            ),
            provider_calls=provider_calls,
        )

        self.assertEqual("unverified", verification.status)
        self.assertIn("exactly one fetch URL and one effective push URL", verification.detail)
        self.assertEqual([], provider_calls)

    def test_unavailable_remote_blocks_provider_lookup(self) -> None:
        provider_calls: list[tuple[str, ...]] = []

        def git_runner(_path: Path, _argv: tuple[str, ...]) -> Result:
            return Result(1, stderr="remote origin unavailable")

        def provider_runner(argv: tuple[str, ...]) -> Result:
            provider_calls.append(argv)
            return Result(0, json.dumps({"id": 7, "full_name": "ctrl-alt-keith/sample"}))

        verification = verify_local_repository_identity(
            Path("/not-inspected"),
            "origin",
            "ctrl-alt-keith/sample",
            7,
            git_runner=git_runner,
            provider_runner=provider_runner,
        )

        self.assertEqual("unverified", verification.status)
        self.assertIn("configured remote is unavailable", verification.detail)
        self.assertEqual([], provider_calls)

    def test_provider_repository_id_mismatch_fails_closed(self) -> None:
        verification = _verify(provider_id=99)

        self.assertEqual("mismatch", verification.status)
        self.assertEqual(99, verification.observed_repository_id)

    def test_malformed_provider_identity_response_fails_closed(self) -> None:
        verification = _verify(provider_stdout="not-json")

        self.assertEqual("unverified", verification.status)
        self.assertIn("invalid JSON", verification.detail)

    def test_incomplete_or_non_numeric_provider_identity_fails_closed(self) -> None:
        for payload in (
            {"id": True, "full_name": "ctrl-alt-keith/sample"},
            {"id": 7},
            {"id": 7, "full_name": None},
        ):
            with self.subTest(payload=payload):
                verification = _verify(provider_stdout=json.dumps(payload))

                self.assertEqual("unverified", verification.status)
                self.assertIn("omitted numeric id or current full_name", verification.detail)


def _verify(
    *,
    fetch: str = "git@github.com:ctrl-alt-keith/sample.git",
    push: str = "git@github.com:ctrl-alt-keith/sample.git",
    fetch_result: Result | None = None,
    provider_id: int = 7,
    provider_stdout: str | None = None,
    provider_calls: list[tuple[str, ...]] | None = None,
):
    def git_runner(_path: Path, argv: tuple[str, ...]) -> Result:
        if "--push" in argv:
            return Result(0, push)
        return fetch_result or Result(0, fetch)

    def provider_runner(argv: tuple[str, ...]) -> Result:
        if provider_calls is not None:
            provider_calls.append(argv)
        return Result(0, provider_stdout or json.dumps({"id": provider_id, "full_name": "ctrl-alt-keith/sample"}))

    return verify_local_repository_identity(
        Path("/not-inspected"),
        "origin",
        "ctrl-alt-keith/sample",
        7,
        git_runner=git_runner,
        provider_runner=provider_runner,
    )


if __name__ == "__main__":
    unittest.main()
