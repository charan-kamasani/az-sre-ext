import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from scripts.compile_data_plane_spec import stale_files, tsp_command


class StaleFilesTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.emitted = Path(scratch.name) / "emitted"
        self.committed = Path(scratch.name) / "committed"

    def write(self, root, relative, text):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))

    def test_line_endings_alone_are_not_stale(self):
        self.write(self.emitted, "preview/v1/threads.json", '{\n  "a": 1\n}\n')
        self.write(self.committed, "preview/v1/threads.json", '{\r\n  "a": 1\r\n}\r\n')
        (self.committed / "SreAgent").mkdir()

        self.assertEqual(stale_files(self.emitted, self.committed), [])

    def test_reports_changed_missing_and_no_longer_emitted_files(self):
        self.write(self.emitted, "preview/v2/threads.json", '{"a": 2}\n')
        self.write(self.emitted, "preview/v2/other.json", '{"b": 1}\n')
        self.write(self.committed, "preview/v2/threads.json", '{"a": 1}\n')
        self.write(self.committed, "preview/v1/threads.json", '{"a": 1}\n')

        self.assertEqual(
            stale_files(self.emitted, self.committed),
            ["preview/v1/threads.json", "preview/v2/other.json", "preview/v2/threads.json"],
        )


class TspCommandTests(unittest.TestCase):
    def test_missing_pinned_package_points_to_npm_ci(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            (root / "package.json").write_text(
                json.dumps({"devDependencies": {
                    "@typespec/compiler": "1.0.0", "@typespec/http": "1.0.0", "@typespec/openapi": "1.0.0",
                    "@azure-tools/typespec-autorest": "0.1.0",
                }}),
                encoding="utf-8",
            )
            with mock.patch("shutil.which", return_value="node"):
                with self.assertRaises(SystemExit) as raised:
                    tsp_command(root)

        self.assertIn("npm ci", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
