import subprocess

import pytest
from typer.testing import CliRunner

from cedric import __version__, cli
from cedric.cli import app, legacy_setup

runner = CliRunner()


def test_help_lists_init_only():
    result = runner.invoke(app, ["--help"])
    normalized = " ".join(result.output.split())

    assert result.exit_code == 0
    assert "init" in normalized
    assert "doctor" not in normalized
    assert "templates" not in normalized
    assert "add" not in normalized


def test_root_command_prints_intro_and_help():
    result = runner.invoke(app, [])

    assert result.exit_code == 0
    assert "Use `cedric init` to start project setup" in result.output
    assert "Wizard navigation: `Esc`" in result.output
    assert "init" in result.output


def test_version_command():
    result = runner.invoke(app, ["--version"])

    assert result.exit_code == 0
    assert f"Cedric {__version__}" in result.output


def test_init_with_recommended_defaults(tmp_path):
    result = runner.invoke(
        app,
        [
            "init",
            "--target-dir",
            str(tmp_path),
            "--no-input",
            "--no-sync",
        ],
    )

    assert result.exit_code == 0, result.output
    assert (tmp_path / "my_api").exists()
    metadata = (tmp_path / "my_api" / ".cedric" / "project.json").read_text(encoding="utf-8")
    assert '"audience": "human-developer"' in metadata


def test_init_with_non_default_answers(tmp_path):
    result = runner.invoke(
        app,
        [
            "init",
            "--name",
            "demo-init",
            "--framework",
            "flask",
            "--database",
            "neon",
            "--audience",
            "dual",
            "--target-dir",
            str(tmp_path),
            "--no-input",
            "--no-sync",
        ],
    )

    assert result.exit_code == 0, result.output
    assert (tmp_path / "demo-init").exists()
    metadata = (tmp_path / "demo-init" / ".cedric" / "project.json").read_text(encoding="utf-8")
    assert '"audience": "dual"' in metadata


def test_wizard_back_step_logic():
    answers = iter(
        [
            "demo",
            cli.BACK_SENTINEL,
            "demo2",
            "fastapi",
            "sqlite",
            "ai-agent",
        ]
    )

    def fake_prompt(_key: str, _default: str, _current: str | None) -> str:
        return next(answers)

    original = cli._wizard_prompt
    cli._wizard_prompt = fake_prompt
    try:
        result = cli._collect_init_answers(
            no_input=False,
            name=None,
            framework=None,
            database=None,
            audience=None,
        )
    finally:
        cli._wizard_prompt = original

    assert result["name"] == "demo2"
    assert result["framework"] == "fastapi"
    assert result["database"] == "sqlite"
    assert result["audience"] == "ai-agent"


def test_legacy_setup_returns_error_code():
    assert legacy_setup() == 1


def test_legacy_new_command_shows_migration_message():
    result = runner.invoke(app, ["new", "test-app", "--framework", "django"])

    assert result.exit_code == 2
    assert "has been removed" in result.output
    assert "cedric init" in result.output
    assert "Traceback" not in result.output


def test_legacy_doctor_command_shows_migration_message():
    result = runner.invoke(app, ["doctor", "."])

    assert result.exit_code == 2
    assert "has been removed" in result.output
    assert "cedric init" in result.output
    assert "Traceback" not in result.output


def test_legacy_add_command_shows_migration_message():
    result = runner.invoke(app, ["add", "db", "postgres"])

    assert result.exit_code == 2
    assert "has been removed" in result.output
    assert "cedric init" in result.output
    assert "Traceback" not in result.output


def test_legacy_templates_command_shows_migration_message():
    result = runner.invoke(app, ["templates", "list"])

    assert result.exit_code == 2
    assert "has been removed" in result.output
    assert "cedric init" in result.output
    assert "Traceback" not in result.output


def _init(tmp_path, *extra):
    return runner.invoke(app, ["init", "--target-dir", str(tmp_path), "--no-input", *extra])


@pytest.mark.parametrize("returncode", [0, 2])
def test_init_syncs_dependencies_with_uv(tmp_path, monkeypatch, returncode):
    calls = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, returncode)

    monkeypatch.setenv("VIRTUAL_ENV", "/somewhere/else")
    monkeypatch.setattr(cli.shutil, "which", lambda _name: "/bin/uv")
    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    result = _init(tmp_path)

    [(command, kwargs)] = calls
    assert command == ["/bin/uv", "sync"]
    assert kwargs["cwd"] == (tmp_path / "my_api").resolve()
    assert "VIRTUAL_ENV" not in kwargs["env"]
    assert result.exit_code == (0 if returncode == 0 else 1)
    assert ("Dependency install failed" in result.output) == (returncode != 0)


def test_init_without_uv_still_generates_and_explains(tmp_path, monkeypatch):
    monkeypatch.setattr(cli.shutil, "which", lambda _name: None)
    result = _init(tmp_path)

    assert result.exit_code == 0
    assert "uv was not found" in result.output
    assert (tmp_path / "my_api" / "pyproject.toml").exists()


def test_init_rejects_unsupported_combination_without_touching_existing_project(tmp_path):
    existing = tmp_path / "my_api" / "keep.txt"
    existing.parent.mkdir()
    existing.write_text("keep")
    result = _init(tmp_path, "--force", "--framework", "django", "--database", "turso")

    assert result.exit_code == 1
    assert "Turso" in result.output
    assert existing.exists()
