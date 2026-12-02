import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from scripts.compile_data_plane_spec import (
    CLIENT_ENTRYPOINT, OUTPUT_ROOT, SWAGGER_ENTRYPOINT, compile_client_customizations, compile_spec,
    repository_root, stale_files, tsp_command,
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
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        (self.root / "package.json").write_text(
            json.dumps({"devDependencies": {
                "@typespec/compiler": "1.0.0", "@typespec/http": "1.0.0", "@typespec/openapi": "1.0.0",
                "@azure-tools/typespec-client-generator-core": "0.1.0", "@azure-tools/typespec-autorest": "0.1.0",
            }}),
            encoding="utf-8",
        )

    def tsp_command_error(self, node_version="v24.11.0"):
        """The message tsp_command fails with when `node --version` prints node_version."""
        ran = subprocess.CompletedProcess(["node", "--version"], 0, stdout=f"{node_version}\n")
        with mock.patch("shutil.which", return_value="node"), mock.patch("subprocess.run", return_value=ran):
            with self.assertRaises(SystemExit) as raised:
                tsp_command(self.root)
        return str(raised.exception)

    def test_missing_or_other_pinned_package_points_to_npm_ci(self):
        self.assertIn("@typespec/compiler 1.0.0 isn't installed (found none). Run 'npm ci'", self.tsp_command_error())

        manifest = self.root / "node_modules" / "@typespec" / "compiler" / "package.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text(json.dumps({"version": "1.1.0"}), encoding="utf-8")
        self.assertIn("@typespec/compiler 1.0.0 isn't installed (found 1.1.0). Run 'npm ci'", self.tsp_command_error())

    def test_node_versions_a_locked_package_doesnt_support_are_refused(self):
        # package.json's engines field: ^22.18.0 || >=24.11.0.
        for version, refused in (("v20.19.5", True), ("v22.17.1", True), ("v22.18.0", False), ("v23.11.0", True),
                                 ("v24.10.0", True), ("v24.11.0", False), ("v26.13.0", False), ("", True)):
            with self.subTest(version=version):
                error = self.tsp_command_error(version)
                self.assertEqual("needs Node.js 22.18" in error, refused, error)
                self.assertEqual("Run 'npm ci'" in error, not refused, error)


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

    def test_an_error_in_main_tsp_stops_the_run_with_a_message(self):
        main = self.copy / SWAGGER_ENTRYPOINT.relative_to(OUTPUT_ROOT)
        main.write_text(main.read_text(encoding="utf-8") + "\nmodel Broken { field: NoSuchType; }\n", encoding="utf-8")

        with tempfile.TemporaryDirectory() as output, self.assertRaises(SystemExit) as raised:
            compile_spec(TSP, main, output)

        self.assertEqual(str(raised.exception), "main.tsp doesn't compile; see the errors above.")


if __name__ == "__main__":
    unittest.main()
