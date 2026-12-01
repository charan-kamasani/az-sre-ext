#!/usr/bin/env python3

"""Compile the agent data-plane TypeSpec into the Swagger the generator reads.

``specification/app/data-plane/Microsoft.App/SreAgent/main.tsp`` describes the
agent's own API. Its ``tspconfig.yaml`` emits it with
``@azure-tools/typespec-autorest`` as Swagger 2.0 into
``specification/app/data-plane/Microsoft.App/<status>/<version>/threads.json``,
which ``scripts/generate_sre_extension.py`` reads. The compiler and emitter
versions are pinned in ``package.json`` and ``package-lock.json``: install them
once with ``npm ci`` in the repository root. Never edit the Swagger by hand.

Usage::

    python scripts/compile_data_plane_spec.py           # rewrite the Swagger
    python scripts/compile_data_plane_spec.py --check   # fail if it is stale
"""

import argparse
import json
import shutil
import subprocess
import tempfile
from pathlib import Path


TYPESPEC_PROJECT = Path("specification") / "app" / "data-plane" / "Microsoft.App" / "SreAgent"
# tspconfig.yaml sets the emitter's output directory to the project's parent.
OUTPUT_ROOT = TYPESPEC_PROJECT.parent
EMITTER = "@azure-tools/typespec-autorest"
# The installed versions of these decide the output, so they must match package.json.
PINNED_PACKAGES = ("@typespec/compiler", "@typespec/http", "@typespec/openapi", EMITTER)


def repository_root() -> Path:
    return Path(__file__).resolve().parents[1]


def tsp_command(root: Path) -> list:
    """Return the command that compiles the TypeSpec, after checking the pinned toolchain is installed."""
    node = shutil.which("node")
    if not node:
        raise SystemExit("Compiling the data-plane TypeSpec needs Node.js 22 or later on PATH.")
    pins = json.loads((root / "package.json").read_text(encoding="utf-8"))["devDependencies"]
    for name in PINNED_PACKAGES:
        manifest = root / "node_modules" / name / "package.json"
        installed = json.loads(manifest.read_text(encoding="utf-8"))["version"] if manifest.is_file() else None
        if installed != pins[name]:
            raise SystemExit(
                f"{name} {pins[name]} isn't installed (found {installed or 'none'}). Run 'npm ci' in {root}."
            )
    tsp = root / "node_modules" / "@typespec" / "compiler" / "cmd" / "tsp.js"
    return [node, str(tsp), "compile", str(root / TYPESPEC_PROJECT), "--warn-as-error"]


def compile_spec(command: list, output_dir=None) -> None:
    if output_dir is not None:
        command = [*command, "--option", f"{EMITTER}.emitter-output-dir={output_dir}"]
    print("+ " + " ".join(command), flush=True)
    subprocess.run(command, check=True)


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
    command = tsp_command(root)
    if not args.check:
        compile_spec(command)
        return
    with tempfile.TemporaryDirectory() as scratch:
        compile_spec(command, scratch)
        stale = stale_files(Path(scratch), root / OUTPUT_ROOT)
    if stale:
        raise SystemExit(
            f"The data-plane Swagger doesn't match its TypeSpec: {', '.join(stale)} under {OUTPUT_ROOT.as_posix()}. "
            "Run 'python scripts/compile_data_plane_spec.py', delete any file it no longer emits, and commit."
        )
    print("The data-plane Swagger matches its TypeSpec.")


if __name__ == "__main__":
    main()
