"""Install and scan jobs must retain their own Maven plugins between runs."""

from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parent.parent


def jobs():
    for filename, name in (("ci.yml", "dependency-check"), ("release.yml", "release")):
        workflow = (ROOT / ".github" / "workflows" / filename).read_text(encoding="utf-8")
        body = re.search(rf"^  {name}:\n(.*?)(?=^  \S|\Z)", workflow, re.M | re.S)
        if body is None:
            raise AssertionError(f"Missing {name} job in {filename}")
        yield filename, body.group(1)


def step(job, name):
    match = re.search(rf"^      - name: {name}\n(.*?)(?=^      - |\Z)", job, re.M | re.S)
    if match is None:
        raise AssertionError(f"Missing workflow step {name}")
    return match.group(1)


class MavenScanCacheTest(unittest.TestCase):
    def test_install_jobs_have_distinct_caches_from_verify_only_jobs(self):
        keys = []
        for filename, job in jobs():
            with self.subTest(workflow=filename):
                self.assertNotRegex(job, r"cache: ['\"]?maven\b")
                restore = step(job, "Restore Maven scan cache")
                key = re.search(r"^\s+key: (.+)$", restore, re.M).group(1)
                keys.append(key)
                for dependency in ("runner.os", "runner.arch", "**/pom.xml",
                                   ".mvn/wrapper/maven-wrapper.properties", filename):
                    self.assertIn(dependency, key)
        self.assertEqual(len(keys), len(set(keys)), "release and scan fill different plugins")

    def test_a_new_release_tag_can_restore_the_default_branch_scan_cache(self):
        workflows = dict(jobs())
        scan = step(workflows["ci.yml"], "Restore Maven scan cache")
        scan_key = re.search(r"^\s+key: (.+)$", scan, re.M).group(1)
        prefix = scan_key[:scan_key.index("${{ hashFiles(")]
        release = step(workflows["release.yml"], "Restore Maven scan cache")
        restore_keys = re.search(r"restore-keys: \|\n((?: +[^\n]+\n)+)", release).group(1)
        self.assertIn(prefix, [line.strip() for line in restore_keys.splitlines()],
                      "a new tag cannot read a previous tag's release cache")

    def test_only_artifacts_and_wrapper_distributions_are_cached(self):
        for filename, job in jobs():
            with self.subTest(workflow=filename):
                for name in ("Restore Maven scan cache", "Save Maven scan cache"):
                    body = step(job, name)
                    paths = re.search(r"path: \|\n((?: +[^\n]+\n)+?)(?= +\w+[\w-]*:)", body)
                    self.assertIsNotNone(paths, name)
                    self.assertEqual(paths.group(1).split(),
                                     ["~/.m2/repository", "~/.m2/wrapper/dists"])

    def test_completed_downloads_are_saved_before_a_vulnerability_can_block(self):
        for filename, job in jobs():
            with self.subTest(workflow=filename):
                restore = step(job, "Restore Maven scan cache")
                save = step(job, "Save Maven scan cache")
                self.assertIn("id: maven-cache", restore)
                self.assertIn("actions/cache/restore@", restore)
                self.assertIn("actions/cache/save@", save)
                self.assertIn("success()", save)
                self.assertIn("steps.maven-cache.outputs.cache-hit != 'true'", save)
                key = re.search(r"^\s+key: (.+)$", restore, re.M).group(1)
                self.assertIn("key: " + key, save)
                scan = job.index("org.owasp:dependency-check-maven:")
                self.assertLess(job.index("name: Restore Maven scan cache"), job.index("./mvnw"))
                self.assertLess(scan, job.index("name: Save Maven scan cache"))
                gate = job.index("python3 -B scripts/vulnerability_gate.py")
                self.assertLess(job.index("name: Save Maven scan cache"), gate)
                self.assertNotIn("continue-on-error: true", job)

    def test_http_backoff_uses_the_pinned_maven_resolver_options_with_a_bound(self):
        for filename, job in jobs():
            with self.subTest(workflow=filename):
                args = re.search(r"^      MAVEN_ARGS: >-\n((?:        [^\n]+\n)+)", job, re.M)
                self.assertIsNotNone(args, "Missing job-wide Maven retry policy")
                options = dict(re.findall(r"-Daether\.connector\.http\.retryHandler\.(\w+)=(\d+)",
                                          args.group(1)))
                count = int(options["count"])
                interval = int(options["interval"])
                maximum = int(options["intervalMax"])
                self.assertTrue(1 <= count <= 3)
                self.assertTrue(30_000 <= interval <= maximum <= 120_000)
                self.assertLessEqual(interval * count * (count + 1) // 2, 300_000)


if __name__ == "__main__":
    unittest.main()
