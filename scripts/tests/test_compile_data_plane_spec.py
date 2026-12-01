import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

from scripts.compile_data_plane_spec import (
    CLIENT_ENTRYPOINT, OUTPUT_ROOT, compile_client_customizations, repository_root, stale_files, tsp_command,
)


def _installed_tsp():
    """Return the pinned TypeSpec compile command, or None if 'npm ci' hasn't installed it."""
    try:
        return tsp_command(repository_root())
    except SystemExit:
        return None


TSP = _installed_tsp()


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
                    "@azure-tools/typespec-client-generator-core": "0.1.0", "@azure-tools/typespec-autorest": "0.1.0",
                }}),
                encoding="utf-8",
            )
            with mock.patch("shutil.which", return_value="node"):
                with self.assertRaises(SystemExit) as raised:
                    tsp_command(root)

        self.assertIn("npm ci", str(raised.exception))


@unittest.skipIf(TSP is None, "needs Node.js and the pinned TypeSpec compiler ('npm ci')")
class ClientCustomizationTests(unittest.TestCase):
    def setUp(self):
        # TypeSpec looks for its libraries in a node_modules folder above the
        # project, so the copy goes in the repository's ignored build folder.
        build = repository_root() / "build"
        build.mkdir(exist_ok=True)
        scratch = tempfile.TemporaryDirectory(dir=build)
        self.addCleanup(scratch.cleanup)
        self.copy = Path(scratch.name)
        shutil.copytree(repository_root() / OUTPUT_ROOT, self.copy, dirs_exist_ok=True)
        self.client = self.copy / CLIENT_ENTRYPOINT.relative_to(OUTPUT_ROOT)

    def files(self):
        return {
            path.relative_to(self.copy).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in self.copy.rglob("*") if path.is_file()
        }

    def test_client_tsp_compiles_without_writing_any_file(self):
        before = self.files()

        compile_client_customizations(TSP, self.client)

        self.assertEqual(self.files(), before)

    def test_errors_and_warnings_in_client_tsp_stop_the_run(self):
        committed = self.client.read_text(encoding="utf-8")
        additions = {
            "a model main.tsp doesn't have": '@@clientName(NoSuchModel, "Renamed");\n',
            "a warning": '#deprecated "Use Thread."\nmodel OldThread {}\nmodel UsesOldThread { old: OldThread; }\n',
        }
        for problem, addition in additions.items():
            with self.subTest(problem):
                self.client.write_text(committed + "\n" + addition, encoding="utf-8")

                with self.assertRaises(SystemExit) as raised:
                    compile_client_customizations(TSP, self.client)

                self.assertIn("client.tsp", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
