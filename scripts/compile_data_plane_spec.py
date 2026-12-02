#!/usr/bin/env python3

"""Compile the agent data-plane TypeSpec into the Swagger the generator reads.

``specification/app/data-plane/Microsoft.App/SreAgent/main.tsp`` describes the
agent's own API. Its ``tspconfig.yaml`` emits it with
``@azure-tools/typespec-autorest`` as Swagger 2.0 into
``specification/app/data-plane/Microsoft.App/<status>/<version>/threads.json``,
which ``scripts/generate_sre_extension.py`` reads. ``client.tsp``, next to it,
imports ``main.tsp`` and adds customizations that only client generators read.
The Swagger never comes from it, but both runs below also compile it, emitting
nothing, and fail if it doesn't compile, so a change to ``main.tsp`` can't
leave it broken. The compiler and emitter versions are pinned in
``package.json`` and ``package-lock.json``: install them once with ``npm ci``
in the repository root, with a Node.js version every locked package supports
(``engines`` in ``package.json``). Never edit the Swagger by hand.

Usage::

    python scripts/compile_data_plane_spec.py           # rewrite the Swagger
    python scripts/compile_data_plane_spec.py --check   # fail if it is stale
"""

import argparse
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path


TYPESPEC_PROJECT = Path("specification") / "app" / "data-plane" / "Microsoft.App" / "SreAgent"
# The Swagger comes from main.tsp alone. client.tsp imports it and adds what
# only client generators read, such as renamed types.
SWAGGER_ENTRYPOINT = TYPESPEC_PROJECT / "main.tsp"
CLIENT_ENTRYPOINT = TYPESPEC_PROJECT / "client.tsp"
# tspconfig.yaml sets the emitter's output directory to the project's parent.
OUTPUT_ROOT = TYPESPEC_PROJECT.parent
EMITTER = "@azure-tools/typespec-autorest"
# The installed versions of these decide what compiles and what's emitted, so they must match package.json.
PINNED_PACKAGES = (
    "@typespec/compiler", "@typespec/http", "@typespec/openapi",
    "@azure-tools/typespec-client-generator-core", EMITTER,
)
# The Node.js versions every package in package-lock.json supports, as package.json's engines field says
# (^22.18.0 || >=24.11.0). On an older one the compiler fails with a JavaScript syntax error.
NODE_VERSIONS = "Node.js 22.18 or a later 22 release, or 24.11 or later"


def repository_root() -> Path:
    return Path(__file__).resolve().parents[1]


def node_supported(version: str) -> bool:
    """Whether a `node --version` output, such as v24.11.0, names a version in NODE_VERSIONS."""
    match = re.fullmatch(r"v(\d+)\.(\d+)\.\d+", version.strip())
    if not match:
        return False
    major, minor = int(match.group(1)), int(match.group(2))
    return (major == 22 and minor >= 18) or (major, minor) >= (24, 11)


def tsp_command(root: Path) -> list:
    """Check that the pinned toolchain is installed, and return the compile command without an entrypoint."""
    node = shutil.which("node")
    if not node:
        raise SystemExit(f"Compiling the data-plane TypeSpec needs {NODE_VERSIONS} on PATH.")
    version = subprocess.run([node, "--version"], capture_output=True, text=True, check=False).stdout.strip()
    if not node_supported(version):
        raise SystemExit(
            f"Compiling the data-plane TypeSpec needs {NODE_VERSIONS}, which every package in package-lock.json "
            f"supports, but {node} is {version or 'an unknown version'}."
        )
    pins = json.loads((root / "package.json").read_text(encoding="utf-8"))["devDependencies"]
    for name in PINNED_PACKAGES:
        manifest = root / "node_modules" / name / "package.json"
        installed = json.loads(manifest.read_text(encoding="utf-8"))["version"] if manifest.is_file() else None
        if installed != pins[name]:
            raise SystemExit(
                f"{name} {pins[name]} isn't installed (found {installed or 'none'}). Run 'npm ci' in {root}."
            )
    tsp = root / "node_modules" / "@typespec" / "compiler" / "cmd" / "tsp.js"
    return [node, str(tsp), "compile"]


def compile_spec(tsp: list, entrypoint: Path, output_dir=None) -> None:
    command = [*tsp, str(entrypoint), "--warn-as-error"]
    if output_dir is not None:
        command += ["--option", f"{EMITTER}.emitter-output-dir={output_dir}"]
    print("+ " + " ".join(command), flush=True)
    if subprocess.run(command).returncode != 0:
        raise SystemExit(f"{entrypoint.name} doesn't compile; see the errors above.")


def compile_client_customizations(tsp: list, entrypoint: Path) -> None:
    """Compile client.tsp without emitting anything, and fail on any error or warning."""
    command = [*tsp, str(entrypoint), "--warn-as-error", "--no-emit"]
    print("+ " + " ".join(command), flush=True)
    if subprocess.run(command).returncode != 0:
        raise SystemExit(
            f"{entrypoint.name} doesn't compile; see the errors above. "
            "It holds the client-generator customizations of main.tsp, so update it to match main.tsp."
        )


def _text(path: Path) -> str:
    # A Windows checkout may have CRLF line endings; the emitter writes LF.
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def stale_files(emitted: Path, committed: Path) -> list:
    """Return the Swagger files under committed that don't match what the TypeSpec emitted.

    That's an emitted file whose committed copy is missing or differs, or a
    committed Swagger file the TypeSpec no longer emits.
    """
    produced = {path.relative_to(emitted) for path in emitted.rglob("*") if path.is_file()}
    if not produced:
        raise SystemExit("The TypeSpec compiled, but it emitted no files.")
    stale = {
        relative for relative in produced
        if not (committed / relative).is_file() or _text(committed / relative) != _text(emitted / relative)
    }
    stale |= {path.relative_to(committed) for path in committed.rglob("*.json")} - produced
    return sorted(relative.as_posix() for relative in stale)


def main() -> None:
    parser = argparse.ArgumentParser(description="Compile the agent data-plane TypeSpec into its Swagger.")
    parser.add_argument(
        "--check", action="store_true", help="Fail if the committed Swagger doesn't match the TypeSpec."
    )
    args = parser.parse_args()
    root = repository_root()
    tsp = tsp_command(root)
    if not args.check:
        compile_spec(tsp, root / SWAGGER_ENTRYPOINT)
        compile_client_customizations(tsp, root / CLIENT_ENTRYPOINT)
        return
    with tempfile.TemporaryDirectory() as scratch:
        compile_spec(tsp, root / SWAGGER_ENTRYPOINT, scratch)
        stale = stale_files(Path(scratch), root / OUTPUT_ROOT)
    if stale:
        raise SystemExit(
            f"The data-plane Swagger doesn't match its TypeSpec: {', '.join(stale)} under {OUTPUT_ROOT.as_posix()}. "
            "Run 'python scripts/compile_data_plane_spec.py', delete any file it no longer emits, and commit."
        )
    compile_client_customizations(tsp, root / CLIENT_ENTRYPOINT)
    print("The data-plane Swagger matches its TypeSpec, and client.tsp compiles.")


if __name__ == "__main__":
    main()
