import importlib.util
import sys
import zipfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "package_responder.py"

spec = importlib.util.spec_from_file_location("package_responder_under_test", SCRIPT)
pkg = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = pkg
spec.loader.exec_module(pkg)


def make_zip(path, entries):
    with zipfile.ZipFile(path, "w") as zf:
        for name, content in entries.items():
            zf.writestr(name, content)

    return path


def good_entries():
    return {name: "x" for name in pkg.REQUIRED_ENTRIES}


# --- application files --------------------------------------------------------------


def names_of(files):
    return [name for _, name in files]


def test_the_handler_is_at_the_zip_root():
    names = names_of(pkg.collect_app_files())

    assert names[0] == "lambda_function.py"
    assert names.count("lambda_function.py") == 1


def test_the_package_contains_the_code_the_lambda_imports_lazily():
    names = names_of(pkg.collect_app_files())

    for needed in (
        "responder_lambda/config.py",
        "responder_lambda/ai/graph.py",
        "responder_lambda/ai/nodes.py",
        "responder_lambda/evidence/collector.py",
        "responder_lambda/integrations/delivery.py",
        "responder_lambda/integrations/slack/client.py",
        "responder_lambda/integrations/jira/client.py",
        "responder_lambda/integrations/common/http.py",
        "responder_lambda/prompts/analyze_v1.md",
    ):
        assert needed in names


def test_the_package_leaves_out_placeholders_caches_and_the_duplicate_handler():
    names = names_of(pkg.collect_app_files())

    assert "responder_lambda/handler.py" not in names
    assert "responder_lambda/lambda_function.py" not in names
    assert not any("__pycache__" in n or n.endswith(".pyc") for n in names)
    assert not any(n.startswith("tests/") for n in names)


def test_every_listed_file_exists_and_names_are_unique():
    files = pkg.collect_app_files()

    assert all(path.is_file() for path, _ in files)
    assert len(set(names_of(files))) == len(files)


def test_the_real_source_tree_passes_the_app_part_of_validation(tmp_path):
    files = pkg.collect_app_files()
    output = tmp_path / "app.zip"
    pkg.write_archive(files, output)

    problems = pkg.validate_archive(output, required=())

    assert problems == []


def test_junk_in_the_source_tree_is_skipped(tmp_path):
    root = tmp_path / "responder_lambda"

    for directory in pkg.APP_DIRECTORIES:
        (root / directory).mkdir(parents=True)

    (root / "lambda_function.py").write_text("x")
    (root / "config.py").write_text("x")
    (root / "ai" / "good.py").write_text("x")
    (root / "ai" / "stale.pyc").write_text("x")
    (root / "ai" / "__pycache__").mkdir()
    (root / "ai" / "__pycache__" / "good.cpython-313.pyc").write_text("x")

    names = names_of(pkg.collect_app_files(root))

    assert "responder_lambda/ai/good.py" in names
    assert not any("pyc" in n or "__pycache__" in n for n in names)


# --- dependencies -------------------------------------------------------------------


def test_the_install_command_is_pinned_to_the_lambda_platform_and_wheels_only(tmp_path):
    seen = []

    pkg.install_dependencies(
        tmp_path,
        "manylinux2014_aarch64",
        requirements=Path("reqs.txt"),
        run=lambda command, check: seen.append((command, check)),
    )

    command, check = seen[0]

    assert check is True
    assert command[command.index("--platform") + 1] == "manylinux2014_aarch64"
    assert command[command.index("--python-version") + 1] == "3.13"
    assert command[command.index("--implementation") + 1] == "cp"
    assert command[command.index("--target") + 1] == str(tmp_path)
    assert command[command.index("-r") + 1] == "reqs.txt"
    assert "--only-binary=:all:" in command


def test_a_failed_install_stops_the_build(tmp_path):
    def failing(command, check):
        raise RuntimeError("pip failed")

    with pytest.raises(RuntimeError):
        pkg.build(
            "manylinux2014_x86_64",
            tmp_path / "out.zip",
            run=failing,
        )

    assert not (tmp_path / "out.zip").exists()


def test_runtime_provided_packages_and_caches_are_pruned(tmp_path):
    for name in (
        "boto3",
        "botocore",
        "s3transfer",
        "jmespath",
        "boto3-1.44.11.dist-info",
        "botocore-1.44.11.dist-info",
        "bin",
        "pydantic",
        "pydantic-2.14.4.dist-info",
        "pydantic/__pycache__",
    ):
        (tmp_path / name).mkdir(parents=True, exist_ok=True)
        (tmp_path / name / "f.py").write_text("x")

    pkg.prune_dependencies(tmp_path)

    left = sorted(p.name for p in tmp_path.iterdir())

    assert left == ["pydantic", "pydantic-2.14.4.dist-info"]
    assert not (tmp_path / "pydantic" / "__pycache__").exists()


def test_pruning_does_not_remove_similarly_named_packages(tmp_path):
    for name in ("boto3_stubs", "botocore_extras", "jmespath_x"):
        (tmp_path / name).mkdir()

    pkg.prune_dependencies(tmp_path)

    assert len(list(tmp_path.iterdir())) == 3


# --- archive writing ----------------------------------------------------------------


def make_files(tmp_path, entries):
    files = []

    for name, content in entries.items():
        path = tmp_path / "src" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        files.append((path, name))

    return files


def test_the_archive_holds_exactly_the_given_files(tmp_path):
    files = make_files(tmp_path, {"lambda_function.py": "a", "pkg/mod.py": "b"})
    output = tmp_path / "out" / "x.zip"

    pkg.write_archive(files, output)

    with zipfile.ZipFile(output) as zf:
        assert zf.namelist() == ["lambda_function.py", "pkg/mod.py"]
        assert zf.read("pkg/mod.py") == b"b"


def test_the_same_inputs_give_identical_bytes(tmp_path):
    files = make_files(tmp_path, {"b.py": "2", "a.py": "1"})

    pkg.write_archive(files, tmp_path / "one.zip")
    pkg.write_archive(list(reversed(files)), tmp_path / "two.zip")

    assert (tmp_path / "one.zip").read_bytes() == (tmp_path / "two.zip").read_bytes()


def test_file_permissions_are_readable_and_shared_libraries_executable(tmp_path):
    files = make_files(tmp_path, {"a.py": "1", "lib/x.so": "2"})

    pkg.write_archive(files, tmp_path / "x.zip")

    with zipfile.ZipFile(tmp_path / "x.zip") as zf:
        modes = {i.filename: i.external_attr >> 16 for i in zf.infolist()}

    assert modes["a.py"] == 0o644
    assert modes["lib/x.so"] == 0o755


def test_duplicate_entries_are_refused(tmp_path):
    files = make_files(tmp_path, {"a.py": "1"})

    with pytest.raises(ValueError, match="Duplicate"):
        pkg.write_archive(files + files, tmp_path / "x.zip")


def test_the_build_combines_app_and_dependencies_and_prunes(tmp_path):
    def fake_pip(command, check):
        target = Path(command[command.index("--target") + 1])
        (target / "pydantic").mkdir()
        (target / "pydantic" / "__init__.py").write_text("p")
        (target / "boto3").mkdir()
        (target / "boto3" / "__init__.py").write_text("b")

    output = pkg.build("manylinux2014_x86_64", tmp_path / "r.zip", run=fake_pip)

    with zipfile.ZipFile(output) as zf:
        names = zf.namelist()

    assert "lambda_function.py" in names
    assert "responder_lambda/ai/graph.py" in names
    assert "pydantic/__init__.py" in names
    assert "boto3/__init__.py" not in names


# --- validation ---------------------------------------------------------------------


def test_a_complete_package_is_valid(tmp_path):
    archive = make_zip(tmp_path / "ok.zip", good_entries())

    assert pkg.validate_archive(archive) == []


@pytest.mark.parametrize("missing", pkg.REQUIRED_ENTRIES)
def test_each_required_entry_is_enforced(tmp_path, missing):
    entries = good_entries()
    del entries[missing]

    problems = pkg.validate_archive(make_zip(tmp_path / "x.zip", entries))

    assert problems == [f"Missing required entry: {missing}"]


@pytest.mark.parametrize(
    "bad",
    [
        "tests/test_x.py",
        "responder_lambda/handler.py",
        "responder_lambda/ai/__pycache__/x.cpython-313.pyc",
        "a.pyc",
        ".env",
        "pkg/.env",
        "server.pem",
        "id.key",
        "boto3/__init__.py",
        "botocore/x.py",
    ],
)
def test_forbidden_entries_are_rejected(tmp_path, bad):
    entries = good_entries()
    entries[bad] = "x"

    problems = pkg.validate_archive(make_zip(tmp_path / "x.zip", entries))

    assert f"Forbidden entry: {bad}" in problems


@pytest.mark.parametrize("name", ["../evil.py", "a/../../evil.py"])
def test_unsafe_entry_names_are_rejected(tmp_path, name):
    entries = good_entries()
    entries[name] = "x"

    problems = pkg.validate_archive(make_zip(tmp_path / "x.zip", entries))

    assert f"Unsafe entry name: {name}" in problems


def test_the_zipped_size_limit_is_enforced(tmp_path):
    archive = make_zip(tmp_path / "x.zip", good_entries())

    problems = pkg.validate_archive(archive, max_zip_bytes=10)

    assert any("ZIP is" in p for p in problems)


def test_the_unzipped_size_limit_is_enforced(tmp_path):
    entries = good_entries()
    entries["big.bin"] = "x" * 5000
    archive = make_zip(tmp_path / "x.zip", entries)

    problems = pkg.validate_archive(archive, max_unzipped_bytes=1000)

    assert any("Unzipped size" in p for p in problems)


def test_a_size_exactly_at_the_limit_passes(tmp_path):
    archive = make_zip(tmp_path / "x.zip", good_entries())
    size = archive.stat().st_size
    unzipped = sum(len(v) for v in good_entries().values())

    assert (
        pkg.validate_archive(archive, max_zip_bytes=size, max_unzipped_bytes=unzipped)
        == []
    )


def test_a_missing_archive_is_reported(tmp_path):
    assert pkg.validate_archive(tmp_path / "none.zip") == [
        f"Archive not found: {tmp_path / 'none.zip'}"
    ]


def test_a_file_that_is_not_a_zip_is_reported(tmp_path):
    path = tmp_path / "x.zip"
    path.write_text("not a zip")

    assert pkg.validate_archive(path) == ["Not a valid ZIP file"]


def test_the_default_limits_leave_headroom_below_lambdas_limits():
    assert pkg.MAX_ZIP_BYTES < 50 * 1024 * 1024
    assert pkg.MAX_UNZIPPED_BYTES < 250 * 1024 * 1024


# --- smoke test ---------------------------------------------------------------------


def smoke_zip(tmp_path, body="VALUE = 1\n"):
    return make_zip(
        tmp_path / "s.zip",
        {
            "lambda_function.py": body,
            "responder_lambda/ai/nodes.py": (
                "from pathlib import Path\n"
                "PROMPT_PATH = Path(__file__).resolve().parent.parent / 'prompts' / 'p.md'\n"
            ),
            "responder_lambda/prompts/p.md": "a prompt",
            "dep/__init__.py": "",
        },
    )


def test_a_package_whose_modules_import_passes_the_smoke_test(tmp_path):
    archive = smoke_zip(tmp_path)

    assert pkg.smoke_test(archive, modules=("lambda_function", "dep")) == []


def test_a_module_missing_from_the_zip_fails_even_if_installed_here(tmp_path):
    # pytest is installed in this environment but absent from the ZIP.
    archive = smoke_zip(tmp_path)

    problems = pkg.smoke_test(archive, modules=("lambda_function", "pytest"))

    assert len(problems) == 1
    assert "Smoke test failed" in problems[0]
    assert "pytest" in problems[0]


def test_an_import_error_inside_the_code_fails_the_smoke_test(tmp_path):
    archive = smoke_zip(tmp_path, body="import not_a_real_module_xyz\n")

    problems = pkg.smoke_test(archive, modules=("lambda_function",))

    assert "not_a_real_module_xyz" in problems[0]


def test_a_missing_prompt_file_fails_the_smoke_test(tmp_path):
    archive = make_zip(
        tmp_path / "s.zip",
        {
            "lambda_function.py": "",
            "responder_lambda/ai/nodes.py": (
                "from pathlib import Path\n"
                "PROMPT_PATH = Path(__file__).resolve().parent.parent / 'prompts' / 'p.md'\n"
            ),
        },
    )

    problems = pkg.smoke_test(archive, modules=("lambda_function",))

    assert "prompt file missing" in problems[0]


def test_the_runtime_provided_boto_modules_are_stubbed(tmp_path):
    archive = make_zip(
        tmp_path / "s.zip",
        {
            "lambda_function.py": (
                "import boto3\nfrom botocore.exceptions import ClientError\n"
            ),
            "responder_lambda/ai/nodes.py": (
                "from pathlib import Path\n"
                "PROMPT_PATH = Path(__file__).resolve().parent.parent / 'prompts' / 'p.md'\n"
            ),
            "responder_lambda/prompts/p.md": "a prompt",
        },
    )

    assert pkg.smoke_test(archive, modules=("lambda_function",)) == []


def test_the_default_smoke_modules_cover_the_lazy_imports():
    assert "responder_lambda.ai.graph" in pkg.SMOKE_MODULES
    assert "responder_lambda.integrations.delivery" in pkg.SMOKE_MODULES
    assert "lambda_function" in pkg.SMOKE_MODULES


# --- command line -------------------------------------------------------------------


def test_the_platform_is_required_and_restricted(capsys):
    with pytest.raises(SystemExit):
        pkg.main(["build", "--output", "x.zip"])

    with pytest.raises(SystemExit):
        pkg.main(["build", "--platform", "win_amd64", "--output", "x.zip"])


def test_validate_command_reports_success(tmp_path, capsys):
    archive = make_zip(tmp_path / "ok.zip", good_entries())

    assert pkg.main(["validate", "--archive", str(archive)]) == 0
    assert "Validated" in capsys.readouterr().out


def test_validate_command_fails_with_the_problems(tmp_path, capsys):
    entries = good_entries()
    del entries["lambda_function.py"]
    archive = make_zip(tmp_path / "bad.zip", entries)

    assert pkg.main(["validate", "--archive", str(archive)]) == 1
    assert "Missing required entry: lambda_function.py" in capsys.readouterr().out


def test_the_smoke_test_is_skipped_when_validation_already_failed(
    tmp_path, monkeypatch, capsys
):
    entries = good_entries()
    del entries["lambda_function.py"]
    archive = make_zip(tmp_path / "bad.zip", entries)

    def forbidden(*args, **kwargs):
        raise AssertionError("smoke test must not run")

    monkeypatch.setattr(pkg, "smoke_test", forbidden)

    assert pkg.main(["validate", "--archive", str(archive), "--smoke"]) == 1


def test_a_smoke_failure_fails_the_command(tmp_path, monkeypatch, capsys):
    archive = make_zip(tmp_path / "ok.zip", good_entries())
    monkeypatch.setattr(pkg, "smoke_test", lambda a: ["Smoke test failed: x"])

    assert pkg.main(["validate", "--archive", str(archive), "--smoke"]) == 1
    assert "Smoke test failed: x" in capsys.readouterr().out


# --- gaps found by mutation testing --------------------------------------------------


def test_dependency_caches_are_never_collected(tmp_path):
    (tmp_path / "pkg" / "__pycache__").mkdir(parents=True)
    (tmp_path / "pkg" / "mod.py").write_text("x")
    (tmp_path / "pkg" / "old.pyc").write_text("x")
    (tmp_path / "pkg" / "__pycache__" / "mod.cpython-313.pyc").write_text("x")

    assert names_of(pkg.collect_dependency_files(tmp_path)) == ["pkg/mod.py"]


def test_a_corrupt_zip_entry_is_reported(tmp_path):
    path = tmp_path / "x.zip"

    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as zf:
        for name in pkg.REQUIRED_ENTRIES:
            zf.writestr(name, "unique-content-marker")

    raw = bytearray(path.read_bytes())
    raw[raw.index(b"unique-content-marker")] ^= 0xFF
    path.write_bytes(bytes(raw))

    problems = pkg.validate_archive(path)

    assert any(p.startswith("Corrupt entry") for p in problems)


def test_an_empty_prompt_file_fails_the_smoke_test(tmp_path):
    archive = make_zip(
        tmp_path / "s.zip",
        {
            "lambda_function.py": "",
            "responder_lambda/ai/nodes.py": (
                "from pathlib import Path\n"
                "PROMPT_PATH = Path(__file__).resolve().parent.parent / 'prompts' / 'p.md'\n"
            ),
            "responder_lambda/prompts/p.md": "   \n",
        },
    )

    problems = pkg.smoke_test(archive, modules=("lambda_function",))

    assert "prompt file is empty" in problems[0]


def test_the_ca_bundle_is_allowed_but_other_pem_files_are_not(tmp_path):
    entries = good_entries()
    entries["certifi/cacert.pem"] = "x"
    assert pkg.validate_archive(make_zip(tmp_path / "a.zip", entries)) == []

    entries["certifi/other.pem"] = "x"
    entries["private/server.pem"] = "x"
    problems = pkg.validate_archive(make_zip(tmp_path / "b.zip", entries))

    assert "Forbidden entry: certifi/other.pem" in problems
    assert "Forbidden entry: private/server.pem" in problems


def test_langgraph_is_checked_through_its_real_subpackage():
    assert "langgraph/graph/__init__.py" in pkg.REQUIRED_ENTRIES
    assert "langgraph/__init__.py" not in pkg.REQUIRED_ENTRIES
