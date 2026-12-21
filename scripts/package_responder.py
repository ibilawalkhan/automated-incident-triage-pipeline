"""Build and validate the Responder Lambda deployment package.

The Lambda handler stays `lambda_function.lambda_handler`, so the ZIP has
`lambda_function.py` at its root, the `responder_lambda/` package next to it, and
the third-party packages at the root.

Commands (standard library only, so CI needs nothing extra):

    python scripts/package_responder.py build --platform manylinux2014_x86_64 \
        --output dist/responder_lambda.zip
    python scripts/package_responder.py validate --archive dist/responder_lambda.zip --smoke

The platform has no default on purpose. It must match the Lambda's architecture
(manylinux2014_x86_64 or manylinux2014_aarch64), because packages such as
pydantic-core and orjson contain compiled code.
"""

import argparse
import fnmatch
import shutil
import subprocess
import sys
import tempfile
import zipfile
from collections.abc import Callable
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SOURCE_ROOT = REPO_ROOT / "src" / "responder_lambda"
REQUIREMENTS = REPO_ROOT / "requirements.txt"

PYTHON_VERSION = "3.13"

# Application folders and files that belong in the package. Everything else in
# src/responder_lambda (the placeholder handler.py, caches, the duplicate
# lambda_function.py) is left out.
APP_FILES = ("aws_secrets.py", "config.py")
APP_DIRECTORIES = ("ai", "evidence", "integrations", "prompts")

# The Lambda Python runtime already provides these, and AWS keeps them patched.
# Excluding them takes about 17 MB off the ZIP.
RUNTIME_PROVIDED = ("boto3", "botocore", "s3transfer", "jmespath")

# Names a valid package must contain.
REQUIRED_ENTRIES = (
    "lambda_function.py",
    "responder_lambda/aws_secrets.py",
    "responder_lambda/config.py",
    "responder_lambda/ai/openai_key.py",
    "responder_lambda/ai/graph.py",
    "responder_lambda/evidence/collector.py",
    "responder_lambda/integrations/delivery.py",
    "responder_lambda/prompts/analyze_v1.md",
    "pydantic/__init__.py",
    "langgraph/graph/__init__.py",
    "langchain_openai/__init__.py",
    "openai/__init__.py",
    "httpx/__init__.py",
)

# Patterns that must never be shipped.
FORBIDDEN_PATTERNS = (
    "*.pyc",
    "*/__pycache__/*",
    "tests/*",
    "responder_lambda/handler.py",
    ".env",
    "*/.env",
    "*.pem",
    "*.key",
    ".git/*",
    "boto3/*",
    "botocore/*",
)

# Files that match a forbidden pattern but are needed. certifi's CA bundle is what
# lets HTTPS clients trust Slack and Jira.
ALLOWED_ENTRIES = ("certifi/cacert.pem",)

# Limits: 50 MB zipped is the direct-upload limit and 250 MB unzipped is Lambda's.
# These leave headroom.
MAX_ZIP_BYTES = 45 * 1024 * 1024
MAX_UNZIPPED_BYTES = 200 * 1024 * 1024

# What the smoke test imports. These pull in the lazily imported analysis and
# delivery code, so a missing module shows up here and not in production.
SMOKE_MODULES = (
    "lambda_function",
    "responder_lambda.ai.graph",
    "responder_lambda.ai.trace",
    "responder_lambda.integrations.delivery",
    "langchain_openai",
    "langsmith",
)

# A fixed timestamp makes the ZIP bytes depend only on its contents.
FIXED_TIME = (1980, 1, 1, 0, 0, 0)


# --- collecting files -------------------------------------------------------------


def _is_junk(path: Path) -> bool:
    return "__pycache__" in path.parts or path.suffix == ".pyc"


def collect_app_files(
    source_root: Path = SOURCE_ROOT,
) -> list[tuple[Path, str]]:
    """Application files as (path on disk, name inside the ZIP) pairs."""

    files = [(source_root / "lambda_function.py", "lambda_function.py")]

    for name in APP_FILES:
        files.append((source_root / name, f"responder_lambda/{name}"))

    for directory in APP_DIRECTORIES:
        for path in sorted((source_root / directory).rglob("*")):
            if path.is_file() and not _is_junk(path):
                relative = path.relative_to(source_root).as_posix()
                files.append((path, f"responder_lambda/{relative}"))

    return files


def collect_dependency_files(dependency_dir: Path) -> list[tuple[Path, str]]:
    files = []

    for path in sorted(dependency_dir.rglob("*")):
        if path.is_file() and not _is_junk(path):
            files.append((path, path.relative_to(dependency_dir).as_posix()))

    return files


# --- installing and pruning dependencies -----------------------------------------


def install_dependencies(
    target: Path,
    platform: str,
    *,
    requirements: Path = REQUIREMENTS,
    run: Callable = subprocess.run,
) -> None:
    """Install the pinned requirements for the Lambda's platform.

    `--only-binary=:all:` means only prebuilt wheels are used, so no package can
    run build scripts during the install.
    """

    command = [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--quiet",
        "--no-compile",
        "--target",
        str(target),
        "--platform",
        platform,
        "--only-binary=:all:",
        "--python-version",
        PYTHON_VERSION,
        "--implementation",
        "cp",
        "-r",
        str(requirements),
    ]

    run(command, check=True)


def prune_dependencies(dependency_dir: Path) -> None:
    """Remove what the Lambda must not carry: runtime-provided packages and caches."""

    for name in RUNTIME_PROVIDED:
        for pattern in (name, f"{name}-*.dist-info"):
            for match in dependency_dir.glob(pattern):
                shutil.rmtree(match, ignore_errors=True)

    # pip puts console scripts here. The Lambda does not need them.
    shutil.rmtree(dependency_dir / "bin", ignore_errors=True)

    for cache in dependency_dir.rglob("__pycache__"):
        shutil.rmtree(cache, ignore_errors=True)


# --- building the archive ---------------------------------------------------------


def write_archive(files: list[tuple[Path, str]], output: Path) -> None:
    """Write a ZIP whose bytes depend only on the file names and contents."""

    names = [name for _, name in files]

    if len(names) != len(set(names)):
        duplicates = sorted({n for n in names if names.count(n) > 1})
        raise ValueError(f"Duplicate entries in package: {duplicates}")

    output.parent.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path, name in sorted(files, key=lambda pair: pair[1]):
            info = zipfile.ZipInfo(name, FIXED_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            mode = 0o755 if name.endswith(".so") else 0o644
            info.external_attr = mode << 16
            archive.writestr(info, path.read_bytes())


def build(
    platform: str,
    output: Path,
    *,
    source_root: Path = SOURCE_ROOT,
    requirements: Path = REQUIREMENTS,
    run: Callable = subprocess.run,
) -> Path:
    with tempfile.TemporaryDirectory() as work:
        dependency_dir = Path(work) / "deps"
        dependency_dir.mkdir()

        install_dependencies(
            dependency_dir, platform, requirements=requirements, run=run
        )
        prune_dependencies(dependency_dir)

        files = collect_app_files(source_root) + collect_dependency_files(
            dependency_dir
        )
        write_archive(files, output)

    return output


# --- validating the archive -------------------------------------------------------


def validate_archive(
    archive: Path,
    *,
    max_zip_bytes: int = MAX_ZIP_BYTES,
    max_unzipped_bytes: int = MAX_UNZIPPED_BYTES,
    required: tuple[str, ...] = REQUIRED_ENTRIES,
) -> list[str]:
    """Return a list of problems. An empty list means the package is valid."""

    problems = []

    if not archive.is_file():
        return [f"Archive not found: {archive}"]

    zipped = archive.stat().st_size

    if zipped > max_zip_bytes:
        problems.append(f"ZIP is {zipped} bytes, limit {max_zip_bytes}")

    try:
        with zipfile.ZipFile(archive) as zf:
            bad = zf.testzip()

            if bad is not None:
                problems.append(f"Corrupt entry: {bad}")

            infos = [i for i in zf.infolist() if not i.is_dir()]
    except zipfile.BadZipFile:
        return problems + ["Not a valid ZIP file"]

    names = [i.filename for i in infos]
    unzipped = sum(i.file_size for i in infos)

    if unzipped > max_unzipped_bytes:
        problems.append(
            f"Unzipped size is {unzipped} bytes, limit {max_unzipped_bytes}"
        )

    for name in names:
        if name.startswith("/") or ".." in Path(name).parts or "\\" in name:
            problems.append(f"Unsafe entry name: {name}")

    for needed in required:
        if needed not in names:
            problems.append(f"Missing required entry: {needed}")

    for name in names:
        if name in ALLOWED_ENTRIES:
            continue

        for pattern in FORBIDDEN_PATTERNS:
            if fnmatch.fnmatch(name, pattern):
                problems.append(f"Forbidden entry: {name}")
                break

    if len(names) != len(set(names)):
        problems.append("Duplicate entries in ZIP")

    return problems


# --- smoke test -------------------------------------------------------------------

# A stand-in for what the Lambda runtime provides. The smoke test runs without
# site-packages, so only the ZIP's own contents (plus these stubs) can satisfy an import.
_SMOKE_SCRIPT = """
import importlib, sys, types

root, modules = sys.argv[1], sys.argv[2].split(",")
sys.path.insert(0, root)

boto3 = types.ModuleType("boto3")
botocore = types.ModuleType("botocore")
exceptions = types.ModuleType("botocore.exceptions")
exceptions.BotoCoreError = type("BotoCoreError", (Exception,), {})
exceptions.ClientError = type("ClientError", (Exception,), {})
botocore.exceptions = exceptions
sys.modules.update({"boto3": boto3, "botocore": botocore, "botocore.exceptions": exceptions})

for name in modules:
    importlib.import_module(name)

from responder_lambda.ai import nodes
assert nodes.PROMPT_PATH.is_file(), "prompt file missing from the package"
assert nodes.PROMPT_PATH.read_text(encoding="utf-8").strip(), "prompt file is empty"
print("smoke ok")
"""


def smoke_test(
    archive: Path,
    *,
    modules: tuple[str, ...] = SMOKE_MODULES,
    python: str = sys.executable,
) -> list[str]:
    """Unzip into a temporary folder and import the code with nothing else available.

    `-I -S` removes the user site and site-packages, so a dependency missing from
    the ZIP fails here even though it is installed on this machine. The packages
    were built for Linux, so run this on Linux.
    """

    with tempfile.TemporaryDirectory() as work:
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(work)

        result = subprocess.run(
            [python, "-I", "-S", "-c", _SMOKE_SCRIPT, work, ",".join(modules)],
            check=False,
            capture_output=True,
            text=True,
            timeout=120,
        )

    if result.returncode != 0 or "smoke ok" not in result.stdout:
        last = (result.stderr.strip().splitlines() or ["no error output"])[-1]
        return [f"Smoke test failed: {last}"]

    return []


# --- command line -----------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)

    build_parser = commands.add_parser("build", help="Build the package")
    build_parser.add_argument(
        "--platform",
        required=True,
        choices=("manylinux2014_x86_64", "manylinux2014_aarch64"),
        help="Must match the Lambda architecture",
    )
    build_parser.add_argument("--output", required=True, type=Path)

    validate_parser = commands.add_parser("validate", help="Validate a package")
    validate_parser.add_argument("--archive", required=True, type=Path)
    validate_parser.add_argument(
        "--smoke", action="store_true", help="Also import the code from the ZIP (Linux)"
    )

    args = parser.parse_args(argv)

    if args.command == "build":
        output = build(args.platform, args.output)
        print(f"Built {output} ({output.stat().st_size / 1_048_576:.1f} MB)")
        return 0

    problems = validate_archive(args.archive)

    if args.smoke and not problems:
        problems += smoke_test(args.archive)

    for problem in problems:
        print(f"PROBLEM: {problem}")

    if problems:
        return 1

    print(f"Validated: {args.archive}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
