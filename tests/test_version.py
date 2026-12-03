"""The version: semver, the same in the README, and a build id that changes with the code. Run: python -m unittest"""
import json
import unittest
from pathlib import Path

from ramhealth import version

ROOT = Path(__file__).resolve().parent.parent


class VersionTest(unittest.TestCase):
    def test_semver(self):
        self.assertRegex(version.VERSION, r"^\d+\.\d+\.\d+$")

    def test_version_on_disk_reads_this_file(self):
        self.assertEqual(version._version_on_disk(), version.VERSION)

    def test_readme_names_the_version(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn(f"Version {version.VERSION}", readme)

    def test_package_json_has_the_same_version(self):
        # the desktop app's installer takes its version from package.json
        package = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(package["version"], version.VERSION)

    def test_view_is_not_stale_at_start(self):
        v = version.view()
        self.assertEqual(v["version"], version.VERSION)
        self.assertFalse(v["stale"])
        self.assertRegex(v["build"], r"^[0-9a-f]{7}$")


if __name__ == "__main__":
    unittest.main()
