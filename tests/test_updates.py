import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

from scripts.update_config import load_generic_updates, load_specialized_updates
from scripts.validate import CatalogError, actual_consumers, catalog_consumers


ROOT = Path(__file__).resolve().parents[1]
CATALOG_PATH = ROOT / "boilerplates.yml"
UPDATER_PATH = ROOT / "scripts" / "update-dependencies.sh"
SPECIALIZED_UPDATER_PATH = ROOT / "scripts" / "update-specialized.sh"
WORKFLOW_PATH = ROOT / ".github" / "workflows" / "update.yml"

EXPECTED_BOILERPLATES = {
    "angular",
    "aspnetcore",
    "astro",
    "django",
    "expressjs",
    "fastapi",
    "flask",
    "go",
    "laravel",
    "nextjs",
    "nuxt",
    "php-package",
    "python",
    "rails",
    "react",
    "ruby",
    "rust",
    "slack-inviter",
    "strapi",
    "sveltekit",
    "symfony",
    "tanstack-start",
    "vue",
}

EXPECTED_SPECIALIZED_BOILERPLATES = {
    "drupal-cms",
    "drupal-vanilla",
    "wordpress-vanilla",
}

EXPECTED_DEPENDENCY_FILES = {
    "bundler": ["Gemfile.lock"],
    "cargo": ["Cargo.lock"],
    "composer": ["composer.json", "composer.lock"],
    "go": ["go.mod", "go.sum"],
    "npm": ["package-lock.json"],
    "nuget": ["*.csproj", "*.fsproj", "Directory.Packages.props", "packages.lock.json", "*/packages.lock.json"],
    "uv": ["uv.lock"],
}

EXPECTED_PROFILES = {
    "aspnetcore",
    "django",
    "expressjs",
    "go",
    "node-check",
    "npm-build",
    "phpunit",
    "pytest",
    "python",
    "rails",
    "ruby",
    "rust",
}


class BoilerplateUpdateConfigTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = yaml.safe_load(CATALOG_PATH.read_text())
        cls.entries = load_generic_updates(CATALOG_PATH)
        cls.specialized_entries = load_specialized_updates(CATALOG_PATH)

    def test_inventory_is_complete_and_unique(self):
        names = [entry["name"] for entry in self.entries]

        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(set(names), EXPECTED_BOILERPLATES)

    def test_entries_use_supported_profiles_and_dependency_files(self):
        for entry in self.entries:
            with self.subTest(boilerplate=entry["name"]):
                expected_repository = {
                    "slack-inviter": "wodby/slack-inviter",
                }.get(entry["name"], f"wodby/{entry['name']}-boilerplate")
                self.assertEqual(entry["repo"], expected_repository)
                self.assertIn(entry["ecosystem"], EXPECTED_DEPENDENCY_FILES)
                self.assertIn(entry["profile"], EXPECTED_PROFILES)
                self.assertEqual(
                    entry["allowed_changes"],
                    EXPECTED_DEPENDENCY_FILES[entry["ecosystem"]],
                )
                self.assertTrue(entry["update_image"].startswith("wodby/"))
                self.assertGreaterEqual(len(entry["validation_images"]), 2)

    def test_update_ownership_matches_mode(self):
        for entry in self.catalog["boilerplates"]:
            updates = entry.get("dependency_updates")
            if not updates:
                continue
            with self.subTest(boilerplate=entry["name"]):
                self.assertEqual(updates["repository"], "wodby/boilerplates")

    def test_service_consumers_use_canonical_boilerplate_key(self):
        _, consumers = catalog_consumers(self.catalog)

        self.assertEqual(len(consumers), 43)
        for entry in self.catalog["boilerplates"]:
            for service in entry["services"]:
                self.assertIn("boilerplate", service)
                self.assertNotIn("template", service)

    def test_workflow_matrix_comes_from_catalog(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "update_config.py"), "matrix"],
            capture_output=True,
            text=True,
            check=True,
        )
        workflow = WORKFLOW_PATH.read_text()

        self.assertEqual(set(json.loads(result.stdout)), EXPECTED_BOILERPLATES)
        self.assertIn(
            "fromJSON(needs.checks.outputs.boilerplates)",
            workflow,
        )

    def test_specialized_workflow_matrix_comes_from_catalog(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "update_config.py"), "specialized-matrix"],
            capture_output=True,
            text=True,
            check=True,
        )
        workflow = WORKFLOW_PATH.read_text()

        self.assertEqual(
            {entry["name"] for entry in self.specialized_entries},
            EXPECTED_SPECIALIZED_BOILERPLATES,
        )
        self.assertEqual(set(json.loads(result.stdout)), EXPECTED_SPECIALIZED_BOILERPLATES)
        self.assertIn(
            "fromJSON(needs.checks.outputs.specialized)",
            workflow,
        )


class AllowedChangesTest(unittest.TestCase):
    def run_check(self, repo: Path, allowed: list[str]) -> subprocess.CompletedProcess:
        allowed_json = json.dumps(allowed)
        script = (
            f'. "{UPDATER_PATH}"; '
            f'_assert_only_allowed_boilerplate_changes "{repo}" \'{allowed_json}\''
        )
        return subprocess.run(
            ["bash", "-c", script],
            capture_output=True,
            text=True,
            check=False,
        )

    def make_repo(self) -> Path:
        temp_dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, temp_dir)
        subprocess.run(["git", "init", "-q", str(temp_dir)], check=True)
        subprocess.run(
            ["git", "-C", str(temp_dir), "config", "user.email", "test@example.com"],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(temp_dir), "config", "user.name", "Test"],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(temp_dir), "config", "commit.gpgsign", "false"],
            check=True,
        )
        (temp_dir / "uv.lock").write_text("old\n")
        (temp_dir / "pyproject.toml").write_text("[project]\n")
        subprocess.run(["git", "-C", str(temp_dir), "add", "."], check=True)
        subprocess.run(["git", "-C", str(temp_dir), "commit", "-qm", "Initial"], check=True)
        return temp_dir

    def test_allows_configured_dependency_file(self):
        repo = self.make_repo()
        (repo / "uv.lock").write_text("new\n")

        result = self.run_check(repo, ["uv.lock"])

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_rejects_manifest_change(self):
        repo = self.make_repo()
        (repo / "pyproject.toml").write_text("[project]\nname = 'changed'\n")

        result = self.run_check(repo, ["uv.lock"])

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unexpected file", result.stderr)

    def test_patterns_allow_nuget_files_next_to_each_project(self):
        repo = self.make_repo()
        (repo / "src" / "App").mkdir(parents=True)
        (repo / "src" / "App" / "App.csproj").write_text("<Project />\n")
        (repo / "src" / "App" / "packages.lock.json").write_text("{}\n")
        nuget = EXPECTED_DEPENDENCY_FILES["nuget"]

        self.assertEqual(self.run_check(repo, nuget).returncode, 0)

        (repo / "src" / "App" / "Program.cs").write_text("// changed\n")
        result = self.run_check(repo, nuget)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("src/App/Program.cs", result.stderr)


class ValidationEnvironmentTest(unittest.TestCase):
    def run_validation(self, command: str) -> subprocess.CompletedProcess:
        script = f'''
. "{UPDATER_PATH}"
_boilerplate_run() {{
    printf '%s\\n' "$*"
}}
_boilerplate_build() {{
    printf 'build %s\n' "$*"
}}
{command}
'''
        return subprocess.run(
            ["bash", "-c", script],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_nuget_validation_tests_only_in_images_with_an_sdk(self):
        # Only the SDK image answers the SDK probe.
        result = self.run_validation(
            "_boilerplate_run() { if [[ \"$*\" == *--list-sdks* ]]; then [[ \"$1\" == *:sdk ]]; "
            "return; fi; printf '%s\\n' \"$*\"; }\n"
            "_validate_nuget_boilerplate aspnetcore aspnetcore /tmp/repo /tmp/repo "
            "'[\"wodby/dotnet:runtime\", \"wodby/dotnet:sdk\"]'"
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("build aspnetcore aspnetcore wodby/dotnet:runtime /tmp/repo", result.stdout)
        self.assertIn("build aspnetcore aspnetcore wodby/dotnet:sdk /tmp/repo", result.stdout)
        tests = [line for line in result.stdout.splitlines() if "dotnet test" in line]
        self.assertEqual(len(tests), 1, result.stdout)
        self.assertIn("wodby/dotnet:sdk", tests[0])
        self.assertIn("NUGET_PACKAGES=/tmp/nuget", tests[0])
        self.assertIn("-p:RestoreLockedMode=true", tests[0])

    def test_django_validation_supplies_secret_without_enabling_debug(self):
        result = self.run_validation(
            "_validate_uv_boilerplate django django /tmp/repo /tmp/repo "
            "'[\"wodby/python:test\"]'"
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "env DJANGO_SECRET_KEY=boilerplate-validation-only "
            "uv run python manage.py check",
            result.stdout,
        )
        self.assertIn(
            "env DJANGO_SECRET_KEY=boilerplate-validation-only "
            "uv run python manage.py test",
            result.stdout,
        )
        self.assertNotIn("DJANGO_DEBUG", result.stdout)

    def test_laravel_validation_supplies_application_key(self):
        result = self.run_validation(
            "_validate_composer_boilerplate laravel /tmp/repo "
            "'[\"wodby/php:test\"]'"
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "env APP_KEY=boilerplatevalidationkey00000000 "
            "vendor/bin/phpunit --do-not-cache-result",
            result.stdout,
        )

    def test_plain_phpunit_validation_does_not_receive_laravel_key(self):
        result = self.run_validation(
            "_validate_composer_boilerplate php-package /tmp/repo "
            "'[\"wodby/php:test\"]'"
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("APP_KEY", result.stdout)
        self.assertIn(
            "vendor/bin/phpunit --do-not-cache-result",
            result.stdout,
        )

    def test_node_check_validation_runs_checks_for_each_image(self):
        result = self.run_validation(
            "_validate_npm_boilerplate slack-inviter node-check /tmp/repo "
            "/tmp/repo '[\"wodby/node:22\",\"wodby/node:26\"]'"
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count("npm run check"), 2)
        self.assertEqual(result.stdout.count("build slack-inviter node-check"), 2)

    def test_npm_update_allows_registry_tarballs_under_npm_12(self):
        result = self.run_validation("_update_npm_boilerplate wodby/node:26 /tmp/repo")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "npm update --package-lock-only --ignore-scripts --allow-remote=all",
            result.stdout,
        )


class SpecializedUpdaterTest(unittest.TestCase):
    def test_lock_only_composer_commands_skip_project_scripts(self):
        # A lock-only run installs nothing, so a project script that calls an installed binary, as the Drupal CMS
        # post-update scripts do, would stop the update.
        commands = [
            line.strip()
            for line in SPECIALIZED_UPDATER_PATH.read_text().splitlines()
            if line.strip().startswith("composer ") and "--no-install" in line
        ]

        self.assertTrue(commands)
        for command in commands:
            self.assertIn("--no-scripts", command)


GUZZLE_ADVISORY = {
    "guzzlehttp/guzzle": [
        {
            "advisoryId": "PKSA-m2sm-vwsc-j9wy",
            "packageName": "guzzlehttp/guzzle",
            "affectedVersions": ">=7.0.0,<7.19.1|>=8.0.0,<8.8.1",
            "title": "Example Guzzle advisory",
            "cve": "CVE-2026-0001",
            "link": "https://github.com/advisories/GHSA-jxpx-53gf-mvvw",
        }
    ]
}

# Stands in for Composer: answers each audit with the next prepared report and records every other call, with the
# platform configuration the call would see.
FAKE_COMPOSER = """#!/usr/bin/env bash
set -euo pipefail
if [[ "$1" == "audit" ]]; then
  next=$(cat "${FAKE_COMPOSER_DIR}/next-audit")
  echo $((next + 1)) > "${FAKE_COMPOSER_DIR}/next-audit"
  cat "${FAKE_COMPOSER_DIR}/audit-${next}.json"
  if [[ -s "${FAKE_COMPOSER_DIR}/audit-${next}.exit" ]]; then
    exit "$(cat "${FAKE_COMPOSER_DIR}/audit-${next}.exit")"
  fi
  exit 0
fi
if [[ "$1 $2" == "config --global" ]]; then
  echo /tmp/composer-cache
  exit 0
fi
platform=$(jq -c . "${COMPOSER_HOME:-/nonexistent}/config.json" 2>/dev/null || echo none)
printf '%s|%s|%s\\n' "$*" "${platform}" "${COMPOSER_CACHE_DIR:-}" >> "${FAKE_COMPOSER_DIR}/calls"
"""


class ComposerAdvisoryTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.temp_dir)
        self.fake_dir = self.temp_dir / "fake"
        self.fake_dir.mkdir()
        bin_dir = self.temp_dir / "bin"
        bin_dir.mkdir()
        composer = bin_dir / "composer"
        composer.write_text(FAKE_COMPOSER)
        composer.chmod(0o755)
        (self.fake_dir / "next-audit").write_text("0")
        self.project = self.temp_dir / "project"
        self.project.mkdir()
        self.report = self.temp_dir / "report" / "events.jsonl"
        self.env = {
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "FAKE_COMPOSER_DIR": str(self.fake_dir),
            "BOILERPLATE_UPDATE_REPORT_FILE": str(self.report),
        }
        self.env.pop("COMPOSER_CACHE_DIR", None)

    def write_lock(self, platform_overrides=None):
        lock = {"packages": [], "packages-dev": []}
        if platform_overrides is not None:
            lock["platform-overrides"] = platform_overrides
        (self.project / "composer.lock").write_text(json.dumps(lock))

    def queue_audits(self, *reports):
        # Composer reports no advisories as an empty list and advisories as an object keyed by package, and exits
        # non-zero when it finds any.
        for index, report in enumerate(reports):
            if isinstance(report, str):
                (self.fake_dir / f"audit-{index}.json").write_text(report)
                (self.fake_dir / f"audit-{index}.exit").write_text("1")
                continue
            (self.fake_dir / f"audit-{index}.json").write_text(json.dumps({"advisories": report}))
            (self.fake_dir / f"audit-{index}.exit").write_text("1" if report else "")

    def run_function(self, function: str) -> subprocess.CompletedProcess:
        script = (
            f'. "{SPECIALIZED_UPDATER_PATH}"; '
            f'{function} "{self.project}" wodby/drupal-vanilla "Drupal 11"'
        )
        return subprocess.run(
            ["bash", "-c", script],
            capture_output=True,
            text=True,
            check=False,
            env=self.env,
        )

    def calls(self) -> list[list[str]]:
        path = self.fake_dir / "calls"
        if not path.exists():
            return []
        return [line.split("|") for line in path.read_text().splitlines()]

    def report_events(self) -> list[dict]:
        if not self.report.exists():
            return []
        return [json.loads(line) for line in self.report.read_text().splitlines()]

    def test_clean_lock_file_is_left_alone(self):
        self.write_lock({"php": "8.3.0"})
        self.queue_audits([])

        result = self.run_function("_update_composer_advisories")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls(), [])

    def test_updates_only_affected_packages_for_upstream_php_version(self):
        self.write_lock({"php": "8.3.0"})
        self.queue_audits(GUZZLE_ADVISORY, [])

        result = self.run_function("_update_composer_advisories")

        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.calls()
        self.assertEqual(len(calls), 1, calls)
        args, platform, cache_dir = calls[0]
        self.assertTrue(args.startswith("update "), args)
        self.assertTrue(args.endswith(" guzzlehttp/guzzle"), args)
        for flag in (
            "--no-install",
            "--no-scripts",
            "--with-dependencies",
            "--minimal-changes",
            "--ignore-platform-req=ext-*",
        ):
            self.assertIn(flag, args.split())
        # The PHP version comes from the global configuration, so composer.json and its hash stay as upstream's.
        self.assertNotIn("--ignore-platform-reqs", args.split())
        self.assertEqual(json.loads(platform), {"config": {"platform": {"php": "8.3.0"}}})
        self.assertEqual(cache_dir, "/tmp/composer-cache")
        self.assertEqual(self.report_events(), [])

    def test_ignores_platform_without_upstream_php_version(self):
        self.write_lock()
        self.queue_audits(GUZZLE_ADVISORY, [])

        result = self.run_function("_update_composer_advisories")

        self.assertEqual(result.returncode, 0, result.stderr)
        args, platform, _ = self.calls()[0]
        self.assertIn("--ignore-platform-reqs", args.split())
        self.assertEqual(platform, "none")

    def test_fails_when_update_leaves_an_advisory(self):
        self.write_lock({"php": "8.3.0"})
        self.queue_audits(GUZZLE_ADVISORY, GUZZLE_ADVISORY)

        result = self.run_function("_update_composer_advisories")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("guzzlehttp/guzzle (CVE-2026-0001", result.stderr)
        events = self.report_events()
        self.assertEqual(len(events), 1, events)
        self.assertEqual(events[0]["type"], "failure")
        self.assertEqual(events[0]["repo"], "wodby/drupal-vanilla")
        self.assertIn("Drupal 11", events[0]["message"])
        self.assertIn("guzzlehttp/guzzle", events[0]["message"])

    def test_assert_fails_on_advisory_and_passes_clean_lock(self):
        self.write_lock()
        self.queue_audits(GUZZLE_ADVISORY, [])

        failed = self.run_function("_assert_no_composer_advisories")
        passed = self.run_function("_assert_no_composer_advisories")

        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("security advisories", failed.stderr)
        self.assertEqual(passed.returncode, 0, passed.stderr)
        self.assertEqual(self.calls(), [])

    def test_failed_audit_is_an_error_not_a_clean_result(self):
        self.write_lock()
        self.queue_audits("https://packagist.org could not be reached")

        result = self.run_function("_assert_no_composer_advisories")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Failed to audit", result.stderr)

    def test_every_drupal_lock_file_is_fixed_and_checked_before_publishing(self):
        source = SPECIALIZED_UPDATER_PATH.read_text()
        steps = re.findall(
            r'(?ms)^  cp "\$\{recommended\}/composer\.json".*?^  _commit_and_publish [^\n]*"Update ([^"]+)"$',
            source,
        )
        self.assertEqual(set(steps), {"Drupal 10", "Drupal 11", "Drupal 12"})

        branch_steps = re.findall(
            r'(?ms)^  cp "\$\{recommended\}/composer\.json".*?^  _commit_and_publish [^\n]*$',
            source,
        )
        for step in branch_steps:
            with self.subTest(step=step.splitlines()[-1]):
                # Fix upstream's lock first, while it still carries upstream's PHP version, then check the lock file
                # again after Drush joins it.
                fix = step.index("_update_composer_advisories")
                require = step.index("composer require")
                check = step.index("_assert_no_composer_advisories")
                self.assertLess(fix, require)
                self.assertLess(require, check)

        cms = source[source.index("_update_drupal_cms() {"):]
        cms = cms[:cms.index("\n}\n")]
        self.assertLess(cms.index("composer update"), cms.index("_update_composer_advisories"))
        self.assertLess(cms.index("_update_composer_advisories"), cms.index("_commit_and_publish"))


class ServiceManifestConsumerTest(unittest.TestCase):
    class FakeClient:
        def __init__(self, build: dict):
            self.build = build

        def get_file(self, repository: str, path: str) -> str | None:
            if repository == "wodby/service-demo" and path == "service.yml":
                return yaml.safe_dump({"name": "demo", "build": self.build})
            return None

    def test_reads_canonical_boilerplates(self):
        consumers = actual_consumers(
            self.FakeClient(
                {
                    "boilerplates": [
                        {
                            "name": "demo",
                            "repo": "https://github.com/wodby/demo-boilerplate",
                            "branch": "main",
                        }
                    ]
                }
            ),
            ["wodby/service-demo"],
        )

        self.assertIn(("wodby/service-demo", "service.yml", "demo"), consumers)

    def test_reads_legacy_templates_during_rollout(self):
        consumers = actual_consumers(
            self.FakeClient(
                {
                    "templates": [
                        {
                            "name": "demo",
                            "repo": "https://github.com/wodby/demo-boilerplate",
                            "branch": "main",
                        }
                    ]
                }
            ),
            ["wodby/service-demo"],
        )

        self.assertIn(("wodby/service-demo", "service.yml", "demo"), consumers)

    def test_rejects_canonical_and_legacy_fields_together(self):
        with self.assertRaisesRegex(CatalogError, "defines both"):
            actual_consumers(
                self.FakeClient({"boilerplates": [], "templates": []}),
                ["wodby/service-demo"],
            )


if __name__ == "__main__":
    unittest.main()
