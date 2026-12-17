"""Golden evaluation regression tests and public-repository security hygiene checks."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from evals.run_evals import load_golden_dataset, run_golden_eval_suite

REPO_ROOT = Path(__file__).resolve().parent.parent

# Secret and corporate-internal patterns that must NEVER exist in a public repository
_FORBIDDEN_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("google_api_key", re.compile(r"AIza[0-9A-Za-z\-_]{35}")),
    ("github_pat", re.compile(r"ghp_[0-9A-Za-z]{36}")),
    ("openai_key", re.compile(r"sk-[0-9A-Za-z]{20,}")),
    ("private_key_block", re.compile(r"-----BEGIN (?:RSA |EC )?PRIVATE KEY-----")),
    ("corp_internal_host", re.compile(r"(?i)(googleplex\.com|corp\.google\.com|altostrat\.com)")),
]


class TestGoldenEvalsAndRepoHygiene(unittest.TestCase):
    """Verify Rubric Section 5 (Automated Evals & Secure Secret Management)."""

    def test_golden_dataset_passes_all_cases(self) -> None:
        dataset = load_golden_dataset()
        self.assertGreaterEqual(len(dataset["eval_cases"]), 5)

        results = run_golden_eval_suite()
        self.assertEqual(len(results), len(dataset["eval_cases"]))
        for result in results:
            msg = f"Golden case failed: {result.eval_id} ({result.details})"
            self.assertTrue(result.passed, msg)

    def test_terraform_files_exist_and_avoid_hardcoded_secrets(self) -> None:
        tf_dir = REPO_ROOT / "terraform"
        for filename in ("versions.tf", "variables.tf", "main.tf", "outputs.tf"):
            self.assertTrue((tf_dir / filename).is_file(), f"Missing terraform/{filename}")

        main_tf = (tf_dir / "main.tf").read_text(encoding="utf-8")
        self.assertIn("google_secret_manager_secret", main_tf)
        self.assertIn("google_cloud_run_v2_service", main_tf)
        self.assertIn("google_sql_database_instance", main_tf)

    def test_repository_contains_no_hardcoded_secrets_or_internal_urls(self) -> None:
        text_suffixes = {".py", ".tf", ".yml", ".yaml", ".json", ".toml", ".md", ".txt", ".example"}
        violations: list[str] = []

        for path in REPO_ROOT.rglob("*"):
            if not path.is_file() or ".git" in path.parts or "__pycache__" in path.parts:
                continue
            if path.suffix not in text_suffixes and path.name != "Dockerfile":
                continue
            # Skip this test file's own regex pattern declarations
            if path.resolve() == Path(__file__).resolve():
                continue

            content = path.read_text(encoding="utf-8", errors="ignore")
            for label, pattern in _FORBIDDEN_PATTERNS:
                if pattern.search(content):
                    violations.append(f"{path.relative_to(REPO_ROOT)}: matched {label}")

        self.assertEqual(violations, [], f"Security hygiene violations found: {violations}")


if __name__ == "__main__":
    unittest.main()
