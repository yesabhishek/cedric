from __future__ import annotations

import json
import re
import secrets
import shutil
from pathlib import Path

from jinja2 import Environment
from rich.progress import Progress, SpinnerColumn, TextColumn

from cedric.catalog import DATABASES, PYTHON_VERSIONS, UV_VERSION
from cedric.console import console
from cedric.models import ProjectSpec

env = Environment(
    autoescape=False,
    keep_trailing_newline=True,
    trim_blocks=True,
    lstrip_blocks=True,
)

FRAMEWORK_LABELS = {
    "django": "Django",
    "fastapi": "FastAPI",
    "flask": "Flask",
}


class GenerationError(RuntimeError):
    pass


def render(template: str, spec: ProjectSpec, secret_key: str = "") -> str:
    return env.from_string(template).render(
        spec=spec,
        package=spec.normalized_package(),
        framework_label=FRAMEWORK_LABELS[spec.framework],
        db=DATABASES[spec.database],
        database_url=DATABASES[spec.database]["url"],
        python_version=python_version(spec),
        uv_version=UV_VERSION,
        secret_key=secret_key,
    )


def python_version(spec: ProjectSpec) -> str:
    return PYTHON_VERSIONS.get(spec.database, PYTHON_VERSIONS["default"])


def check_supported(spec: ProjectSpec) -> None:
    if spec.framework == "django" and spec.database == "turso":
        raise GenerationError(
            "Django does not have a maintained Turso/libSQL database backend. "
            "Choose another database, or use FastAPI or Flask with Turso."
        )
    requirements = runtime_dependencies(spec) + dev_dependencies(spec)
    names = {_distribution_name(re.split(r"[\[>=<]", item)[0]) for item in requirements}
    if _distribution_name(spec.name) in names:
        raise GenerationError(
            f"`{spec.name}` is also the name of a package the project depends on. "
            "Choose a different project name."
        )


def _distribution_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def generate_project(spec: ProjectSpec, target_dir: Path, force: bool = False) -> Path:
    check_supported(spec)
    root = spec.project_dir(target_dir)
    if root.exists():
        if not force:
            raise GenerationError(f"{root} already exists. Use --force to replace it.")
        shutil.rmtree(root)

    files = project_files(spec)
    with Progress(
        SpinnerColumn(style="cedric.logo"),
        TextColumn("[cedric.ok]{task.description}"),
        console=console,
        transient=True,
    ) as progress:
        task = progress.add_task("forging project structure", total=None)
        for relative_path, content in files.items():
            destination = root / relative_path
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(render(content, spec), encoding="utf-8")
            if relative_path == "scripts/dev.sh":
                destination.chmod(0o755)
        # A ready-to-run local .env. It is gitignored and holds a unique signing key.
        env_file = root / ".env"
        env_file.touch(mode=0o600)
        env_file.write_text(
            render(ENV_EXAMPLE, spec, secret_key=secrets.token_urlsafe(48)), encoding="utf-8"
        )
        progress.update(task, description="project generated")

    return root


def add_module(project_root: Path, module: str, value: str | None = None) -> list[Path]:
    metadata_path = project_root / ".cedric" / "project.json"
    if not metadata_path.exists():
        raise GenerationError(
            "This does not look like a Cedric v2 project. Missing .cedric/project.json."
        )

    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    metadata.setdefault("audience", "human-developer")
    spec = ProjectSpec(
        name=metadata["name"],
        framework=metadata["framework"],
        database=value if module == "db" and value else metadata["database"],
        auth="jwt",
        audience=metadata.get("audience", "human-developer"),
        package_name=metadata.get("package_name"),
        include_docker=metadata.get("enabled_modules", {}).get("docker", True),
        include_ci=metadata.get("enabled_modules", {}).get("ci", True),
    )

    changed: list[Path] = []
    if module == "db":
        metadata["database"] = spec.database
        for relative, content in database_files(spec).items():
            path = project_root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(render(content, spec), encoding="utf-8")
            changed.append(path)
    elif module == "auth":
        metadata["auth"] = "jwt"
        metadata.setdefault("enabled_modules", {})["auth"] = True
        path = project_root / "docs" / "auth.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(render(AUTH_DOC, spec), encoding="utf-8")
        changed.append(path)
    elif module == "docker":
        metadata.setdefault("enabled_modules", {})["docker"] = True
        for relative, content in docker_files(spec).items():
            path = project_root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(render(content, spec), encoding="utf-8")
            changed.append(path)
    elif module == "ci":
        metadata.setdefault("enabled_modules", {})["ci"] = True
        path = project_root / ".github" / "workflows" / "ci.yml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(render(CI_YML, spec), encoding="utf-8")
        changed.append(path)
    else:
        raise GenerationError(f"Unsupported module: {module}")

    metadata_path.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    changed.append(metadata_path)
    return changed


def project_files(spec: ProjectSpec) -> dict[str, str]:
    files: dict[str, str] = {
        ".cedric/project.json": json.dumps(spec.metadata(), indent=2) + "\n",
        ".env.example": ENV_EXAMPLE,
        ".gitignore": GITIGNORE,
        "AGENTS.md": AGENTS_MD,
        "README.md": GENERATED_README,
        "docs/auth.md": AUTH_DOC,
        "docs/openapi.yaml": OPENAPI_YAML,
        "docs/database.md": DATABASE_DOC,
        "docs/development.md": DEVELOPMENT_DOC,
        "docs/deployment.md": DEPLOYMENT_DOC,
        "migrations/.gitkeep": "",
        "config/settings.example.toml": SETTINGS_TOML,
        "scripts/dev.sh": DEV_SCRIPT,
        "tests/test_smoke.py": SMOKE_TEST,
        "tests/test_auth.py": AUTH_TEST,
    }
    files.update(project_pyproject(spec))
    files.update(database_files(spec))
    files.update(docker_files(spec))
    if spec.include_ci:
        files[".github/workflows/ci.yml"] = CI_YML
        files[".github/dependabot.yml"] = DEPENDABOT_YML

    if spec.framework == "fastapi":
        files.update(fastapi_files())
    elif spec.framework == "flask":
        files.update(flask_files())
    elif spec.framework == "django":
        files.update(django_files())
    return files


def runtime_dependencies(spec: ProjectSpec) -> list[str]:
    deps = {
        "fastapi": [
            "fastapi>=0.168.4",
            "uvicorn[standard]>=0.58.0",
            "pydantic-settings>=2.16.4",
            "sqlalchemy>=2.1.10",
            "alembic>=1.20.1",
            "pyjwt>=2.15.1",
            "bcrypt>=5.1.0",
            "email-validator>=2.4.0",
        ],
        "flask": [
            "flask>=3.1.3",
            "flask-smorest>=0.47.0",
            "marshmallow>=4.4.0",
            "sqlalchemy>=2.1.10",
            "alembic>=1.20.1",
            "pyjwt>=2.15.1",
            "bcrypt>=5.1.0",
            "python-dotenv>=1.2.4",
            "gunicorn>=27.0.1",
        ],
        "django": [
            "django>=6.1.4",
            "djangorestframework>=3.18.3",
            "djangorestframework-simplejwt>=5.5.1",
            "drf-spectacular>=0.30.0",
            "django-environ>=0.14.0",
            "whitenoise>=6.12.0",
            "gunicorn>=27.0.1",
        ],
    }[spec.framework]
    if spec.database == "turso":
        deps.append("sqlalchemy-libsql>=0.2.0")
    elif spec.database != "sqlite":
        deps.append("psycopg[binary]>=3.3.11")
    return deps


def dev_dependencies(spec: ProjectSpec) -> list[str]:
    extra = {
        "fastapi": ["httpx2>=2.18.2"],
        "flask": [],
        "django": ["pytest-django>=4.14.0"],
    }[spec.framework]
    return ["pytest>=9.2.0", "ruff>=0.17.8", *extra]


def project_pyproject(spec: ProjectSpec) -> dict[str, str]:
    dependency_lines = "\n".join(f'  "{dep}",' for dep in runtime_dependencies(spec))
    dev_lines = "\n".join(f'  "{dep}",' for dep in dev_dependencies(spec))
    # The Turso driver has no wheels for Python 3.14 or newer.
    requires_python = ">=3.12,<3.14" if spec.database == "turso" else ">=3.12"
    django_pytest = (
        '\nDJANGO_SETTINGS_MODULE = "app.settings_test"' if spec.framework == "django" else ""
    )
    migration_lint = (
        '\n[tool.ruff.lint.per-file-ignores]\n"*/migrations/*.py" = ["E501"]\n'
        if spec.framework == "django"
        else ""
    )
    return {
        ".python-version": "{{ python_version }}\n",
        "pyproject.toml": f"""[project]
name = "{{{{ spec.name }}}}"
version = "0.1.0"
description = "Generated by Cedric."
readme = "README.md"
requires-python = "{requires_python}"
dependencies = [
{dependency_lines}
]

[dependency-groups]
dev = [
{dev_lines}
]

[tool.uv]
package = false

[tool.pytest.ini_options]
testpaths = ["tests"]
pythonpath = ["."]{django_pytest}

[tool.ruff]
line-length = 100
target-version = "py312"

[tool.ruff.lint]
select = ["E", "F", "I", "UP", "B"]
{migration_lint}""",
    }


def database_files(spec: ProjectSpec) -> dict[str, str]:
    return {
        ".env.example": ENV_EXAMPLE,
        "docs/database.md": DATABASE_DOC,
        "config/database.py": DATABASE_CONFIG,
    }


def docker_files(spec: ProjectSpec) -> dict[str, str]:
    return {
        "Dockerfile": DOCKERFILE,
        ".dockerignore": DOCKERIGNORE,
        "docker-compose.yml": DOCKER_COMPOSE,
    }


def fastapi_files() -> dict[str, str]:
    return {
        "app/__init__.py": "",
        "app/main.py": FASTAPI_MAIN,
        "app/config.py": FASTAPI_CONFIG,
        "app/auth.py": FASTAPI_AUTH,
        "app/db.py": SQLALCHEMY_DB,
        "tests/conftest.py": TEST_CONFTEST,
    }


def flask_files() -> dict[str, str]:
    return {
        "app/__init__.py": FLASK_INIT,
        "app/config.py": FLASK_CONFIG,
        "app/auth.py": FLASK_AUTH,
        "app/db.py": SQLALCHEMY_DB,
        "tests/conftest.py": TEST_CONFTEST,
        "wsgi.py": FLASK_WSGI,
    }


def django_files() -> dict[str, str]:
    return {
        "manage.py": DJANGO_MANAGE,
        "app/__init__.py": "",
        "app/asgi.py": DJANGO_ASGI,
        "app/settings.py": DJANGO_SETTINGS,
        "app/settings_test.py": DJANGO_SETTINGS_TEST,
        "app/urls.py": DJANGO_URLS,
        "app/wsgi.py": DJANGO_WSGI,
        "authentication/__init__.py": "",
        "authentication/apps.py": DJANGO_AUTH_APPS,
        "authentication/models.py": DJANGO_AUTH_MODELS,
        "authentication/serializers.py": DJANGO_AUTH_SERIALIZERS,
        "authentication/views.py": DJANGO_AUTH_VIEWS,
        "authentication/urls.py": DJANGO_AUTH_URLS,
        "authentication/migrations/__init__.py": "",
        "authentication/migrations/0001_initial.py": DJANGO_AUTH_MIGRATION,
    }


ENV_EXAMPLE = """APP_NAME={{ spec.name }}
APP_ENV=local
# Required, at least 32 characters. Generate one with:
#   uv run python -c "import secrets; print(secrets.token_urlsafe(48))"
SECRET_KEY={{ secret_key }}
DATABASE_URL={{ database_url }}
{% if spec.database == "turso" %}
TURSO_AUTH_TOKEN=
{% endif %}
JWT_EXPIRES_MINUTES=15
JWT_REFRESH_DAYS=7
{% if spec.framework == "django" %}
DEBUG=true
ALLOWED_HOSTS=localhost,127.0.0.1
# Set to true, or remove, wherever the app is served over HTTPS.
HTTPS_ONLY=false
{% endif %}
"""

GITIGNORE = """.venv/
__pycache__/
*.py[cod]
.env
.env.*
!.env.example
.pytest_cache/
.ruff_cache/
data/
staticfiles/
dist/
build/
"""

GENERATED_README = """# {{ spec.name }}

This project was generated by Cedric for {{ framework_label }} with
{{ db.label }} and JWT authentication.

## Requirements

- `uv` for dependency management. It installs Python {{ python_version }} if needed.
- Docker, if you plan to use the generated Compose setup.

## Quick Start

```bash
uv sync
{% if spec.framework == "django" -%}
uv run python manage.py migrate
{% endif -%}
./scripts/dev.sh
```

Cedric created a local `.env` with a unique `SECRET_KEY`. It is gitignored. On a
fresh clone, run `cp .env.example .env` and set `SECRET_KEY`; the app does not
start without one.

Commit `uv.lock`. CI and Docker builds install exactly what it records.

To run the production image locally:

```bash
docker compose up --build
```

{% if spec.framework == "django" -%}
Manual run command:

```bash
uv run python manage.py runserver
```

Open Swagger UI at `/api/docs/` or the schema at `/api/schema/`.
{% elif spec.framework == "fastapi" -%}
Manual run command:

```bash
uv run uvicorn app.main:app --reload
```

Open Swagger UI at `/docs` or the schema at `/openapi.json`.
{% else -%}
Manual run command:

```bash
uv run flask --app app run --debug
```

Open the schema at `/openapi.json`.
{% endif %}

## Common Commands

```bash
uv sync
uv run pytest
uv run ruff check .
uv lock --upgrade
uv audit --preview-features audit-command
{% if spec.framework == "django" -%}
uv run python manage.py makemigrations
{% elif spec.framework == "fastapi" -%}
uv run uvicorn app.main:app --reload
{% else -%}
uv run flask --app app run --debug
{% endif -%}
./scripts/dev.sh
```

## Project Layout

```text
.
|-- .cedric/project.json
|-- .env.example
|-- AGENTS.md
|-- app/
|-- config/
|-- docs/
|-- migrations/
|-- scripts/
|-- tests/
`-- pyproject.toml
```

## Authentication API

- `POST /auth/register`
- `POST /auth/login`
- `POST /auth/refresh`
- `POST /auth/logout`
- `GET /auth/me`
- `POST /auth/password-reset`

Users are stored in the selected database. See `docs/auth.md` for token behavior
and what to add before production.

## OpenAPI

{% if spec.framework == "django" -%}
Schema endpoint: `/api/schema/`
{% elif spec.framework == "fastapi" -%}
Schema endpoint: `/openapi.json`
{% else -%}
Schema endpoint: `/openapi.json`
{% endif %}

The concise auth contract is also documented in `docs/openapi.yaml`.

Additional guides:

- `docs/auth.md`
- `docs/database.md`
- `docs/development.md`
- `docs/deployment.md`

## Database

Selected database: {{ db.label }}

```text
{{ database_url }}
```

{% if spec.database == "sqlite" -%}
Setup note: SQLite is local file storage. Back up `./data` if needed.
{% elif spec.database == "turso" -%}
Setup note: Set both `DATABASE_URL` and `TURSO_AUTH_TOKEN` in `.env`.
{% else -%}
Setup note: Use provider-managed credentials and SSL; keep `DATABASE_URL` in secrets.
{% endif %}

See `docs/database.md` before deployment. Keep real credentials in `.env` or in
your deployment platform secrets.

{% if spec.audience == "human-developer" -%}
## Day-1 Workflow (Human Developer)

```bash
uv sync
./scripts/dev.sh
```

Use `AGENTS.md` if you delegate edits to coding agents.
{% elif spec.audience == "ai-agent" -%}
## Agent Workflow

Deterministic command order:

```bash
uv sync
uv run ruff check .
uv run pytest
./scripts/dev.sh
```

Follow edit boundaries and contracts in `AGENTS.md`.
{% else -%}
## Day-1 Workflow (Human Developer)

```bash
uv sync
./scripts/dev.sh
```

## Agent Workflow

Deterministic command order:

```bash
uv sync
uv run ruff check .
uv run pytest
./scripts/dev.sh
```

Follow edit boundaries and contracts in `AGENTS.md`.
{% endif %}

## Cedric Metadata

Cedric stores framework, database, auth, audience, and enabled module information in
`.cedric/project.json`. Update it when you change any of them.
"""

AGENTS_MD = """# Agent Guide

This project was generated by Cedric.

## Project Contract

- Framework: `{{ spec.framework }}`
- Database preset: `{{ spec.database }}`
- Auth module: `{{ spec.auth }}`
- Template version: `{{ spec.template_version }}`

## Commands

- Install: `uv sync`
- Test: `uv run pytest`
- Lint: `uv run ruff check .`
- Upgrade dependencies: `uv lock --upgrade`
- Vulnerability check: `uv audit --preview-features audit-command`
- Dev server: `./scripts/dev.sh`

## Architecture Notes

- Application code belongs in the framework source package.
- Environment-specific values belong in `.env`, never in source files.
- Database configuration starts in `config/database.py` and `.env.example`.
- Auth endpoint behavior is documented in `docs/auth.md` and `docs/openapi.yaml`.

## Boundaries

- Keep framework code inside the generated application package.
- Update `.cedric/project.json` when changing Cedric-managed modules.
- Preserve OpenAPI compatibility for the auth endpoints documented in `README.md`.
- Run `uv run pytest` after structural changes.
"""

AUTH_DOC = """# Authentication

The generated auth module uses email and password JWT authentication and stores
users in the selected database. Emails are compared without regard to case.

Send tokens as `Authorization: Bearer <token>`. Access tokens last 15 minutes and
refresh tokens last 7 days; change this with `JWT_EXPIRES_MINUTES` and
`JWT_REFRESH_DAYS`. Refresh tokens are accepted only by `/auth/refresh`, and access
tokens only by the other routes.

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/auth/register` | Create an account |
| POST | `/auth/login` | Return access and refresh tokens |
| POST | `/auth/refresh` | Exchange a refresh token for a new token pair |
| POST | `/auth/logout` | Client-side logout hook |
| GET | `/auth/me` | Return the current user |
| POST | `/auth/password-reset` | Stub for email-based reset flow |

## Production Notes

- Confirm user storage, password reset behavior, and audit needs before production.
- Tokens are stateless. Logout and refresh do not revoke tokens already issued;
  add a server-side denylist if you need that.
- Keep JWT secrets in a secret manager or deployment environment variables.
- Add rate limits to login and password reset endpoints.
- Connect password reset to an email provider before enabling it for users.
- Keep OpenAPI responses aligned with `docs/openapi.yaml`.
"""

DATABASE_DOC = """# Database

Selected database: {{ db.label }}

```text
{{ database_url }}
```

Notes: {{ db.notes }}

## Configuration

- Local defaults are stored in `.env.example`.
- Runtime configuration should be stored in `.env` or deployment secrets.
- Cedric-managed metadata is stored in `.cedric/project.json`.

## Switching Presets

To move between Postgres providers, change `DATABASE_URL`. To move to a different
kind of database, also add its driver with `uv add`, for example
`uv add "psycopg[binary]"`.
"""

OPENAPI_YAML = """openapi: 3.1.0
info:
  title: {{ spec.name }} API
  version: 0.1.0
paths:
  /auth/register:
    post:
      summary: Register user
      requestBody:
        required: true
        content:
          application/json:
            schema:
              $ref: "#/components/schemas/RegisterRequest"
      responses:
        "201":
          description: Created
          content:
            application/json:
              schema:
                $ref: "#/components/schemas/User"
        "409":
          description: Email already registered
  /auth/login:
    post:
      summary: Login user
      requestBody:
        required: true
        content:
          application/json:
            schema:
              $ref: "#/components/schemas/LoginRequest"
      responses:
        "200":
          description: Token response
          content:
            application/json:
              schema:
                $ref: "#/components/schemas/TokenResponse"
        "401":
          description: Invalid credentials
  /auth/refresh:
    post:
      summary: Refresh tokens
      description: Send the refresh token as the bearer token.
      security:
        - BearerAuth: []
      responses:
        "200":
          description: Token response
          content:
            application/json:
              schema:
                $ref: "#/components/schemas/TokenResponse"
        "401":
          description: Invalid token
  /auth/logout:
    post:
      summary: Logout
      security:
        - BearerAuth: []
      responses:
        "204":
          description: Logged out
  /auth/me:
    get:
      summary: Current user
      security:
        - BearerAuth: []
      responses:
        "200":
          description: Current user
          content:
            application/json:
              schema:
                $ref: "#/components/schemas/User"
  /auth/password-reset:
    post:
      summary: Request password reset
      responses:
        "200":
          description: Password reset flow accepted
components:
  securitySchemes:
    BearerAuth:
      type: http
      scheme: bearer
      bearerFormat: JWT
  schemas:
    RegisterRequest:
      type: object
      required: [email, password, name]
      properties:
        email:
          type: string
          format: email
        password:
          type: string
          minLength: 8
          maxLength: 72
        name:
          type: string
    LoginRequest:
      type: object
      required: [email, password]
      properties:
        email:
          type: string
          format: email
        password:
          type: string
          maxLength: 72
    TokenResponse:
      type: object
      properties:
        access_token:
          type: string
        refresh_token:
          type: string
        token_type:
          type: string
          example: bearer
    User:
      type: object
      properties:
        email:
          type: string
          format: email
        name:
          type: string
"""

DEVELOPMENT_DOC = """# Development

Use `uv` for dependency management.

## Setup

```bash
uv sync
```

On a fresh clone, also run `cp .env.example .env` and set `SECRET_KEY`.

## Daily Commands

```bash
uv run pytest
uv run ruff check .
./scripts/dev.sh
```

## Notes

- Keep local-only values in `.env`.
- Keep generated docs updated when changing public routes.
- Run `uv run pytest` after structural changes.
"""

DEPLOYMENT_DOC = """# Deployment

This project is generated with local defaults. Review configuration before
deploying it to a shared environment.

## Checklist

- Set `SECRET_KEY` to a new random value of at least 32 characters.
{% if spec.framework == "django" %}
- Set `ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS` to your domains.
- Leave `DEBUG` and `HTTPS_ONLY` unset. The defaults are the safe values.
- Set `TRUST_X_FORWARDED_PROTO=true` only if a proxy terminates HTTPS and always
  sets that header.
{% endif %}
- Set `DATABASE_URL` for the selected database provider.
- Store secrets in the deployment platform secret manager.
{% if spec.framework == "django" %}
- Run `python manage.py migrate` before serving traffic.
{% else %}
- Tables are created at startup. Set up Alembic before changing existing tables.
{% endif %}
- Review auth storage and password reset behavior.
- Confirm the OpenAPI endpoint is reachable in the target environment.

## Database

Selected preset: `{{ spec.database }}`

See `docs/database.md` for provider-specific notes.
"""

SETTINGS_TOML = """[app]
name = "{{ spec.name }}"
environment = "local"

[database]
url = "{{ database_url }}"
"""

DEV_SCRIPT = """#!/usr/bin/env sh
set -eu

# Binds to localhost only: the development servers are not safe to expose.
{% if spec.framework == "fastapi" -%}
exec uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
{% elif spec.framework == "flask" -%}
exec uv run flask --app app run --debug --host 127.0.0.1 --port 8000
{% else -%}
exec uv run python manage.py runserver 127.0.0.1:8000
{% endif -%}
"""

SMOKE_TEST = """from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_generated_metadata_exists():
    assert (ROOT / ".cedric/project.json").exists()


def test_openapi_contract_documented():
    assert (ROOT / "docs/openapi.yaml").read_text(encoding="utf-8").count("/auth/") >= 3
"""

DATABASE_CONFIG = """from __future__ import annotations

import os

DATABASE_URL = os.getenv("DATABASE_URL", "{{ database_url }}")
"""

DOCKERFILE = """FROM ghcr.io/astral-sh/uv:{{ uv_version }} AS uv

FROM python:{{ python_version }}-slim

COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \\
    UV_LINK_MODE=copy \\
    UV_PYTHON_DOWNLOADS=never \\
    PYTHONUNBUFFERED=1 \\
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

# uv.lock is created by `uv sync`. Commit it so images are reproducible.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev

COPY . .
{% if spec.framework == "django" %}
RUN SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')" \\
    python manage.py collectstatic --noinput
{% endif %}
RUN useradd --create-home app && mkdir -p data && chown app:app data
USER app

EXPOSE 8000
{% if spec.framework == "fastapi" %}
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
{% elif spec.framework == "flask" %}
CMD ["gunicorn", "wsgi:app", "--bind", "0.0.0.0:8000"]
{% else %}
CMD ["gunicorn", "app.wsgi:application", "--bind", "0.0.0.0:8000"]
{% endif %}
"""

DOCKER_COMPOSE = """services:
  app:
    build: .
    env_file: .env
    ports:
      - "127.0.0.1:8000:8000"
{% if spec.framework == "django" %}
    command: >-
      sh -c "python manage.py migrate --noinput
      && exec gunicorn app.wsgi:application --bind 0.0.0.0:8000"
{% endif %}
{% if spec.database == "sqlite" %}
    volumes:
      - app-data:/app/data

volumes:
  app-data:
{% endif %}
{% if spec.database == "postgres-local" %}
    environment:
      DATABASE_URL: postgresql+psycopg://app:app@postgres:5432/app
    depends_on:
      postgres:
        condition: service_healthy

  postgres:
    image: postgres:18
    environment:
      POSTGRES_DB: app
      POSTGRES_USER: app
      POSTGRES_PASSWORD: app
    ports:
      - "127.0.0.1:5432:5432"
    volumes:
      - postgres-data:/var/lib/postgresql
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U app -d app"]
      interval: 2s
      timeout: 3s
      retries: 30

volumes:
  postgres-data:
{% endif %}
"""

CI_YML = """name: CI

on:
  push:
  pull_request:

permissions:
  contents: read

jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      # Actions are pinned to commits. Dependabot keeps them current.
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false
      - uses: astral-sh/setup-uv@36300bab3f61b84e19f32b6bd26b7897f3c7e951 # v10.4.2
        with:
          version: "{{ uv_version }}"
      - run: uv sync --locked
      - run: uv run ruff check .
      - run: uv run pytest
      - name: Check dependencies for known vulnerabilities
        run: uv audit --locked --preview-features audit-command
"""

FASTAPI_MAIN = """from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.auth import router as auth_router
from app.db import init_db


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    init_db()
    yield


app = FastAPI(title="{{ spec.name }} API", version="0.1.0", lifespan=lifespan)
app.include_router(auth_router, prefix="/auth", tags=["auth"])


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
"""

FASTAPI_CONFIG = """from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
        hide_input_in_errors=True,
    )

    app_name: str = "{{ spec.name }}"
    database_url: str = "{{ database_url }}"
    turso_auth_token: str = ""
    # No default on purpose: the app must not start with a guessable signing key.
    secret_key: str = Field(min_length=32)
    jwt_expires_minutes: int = 15
    jwt_refresh_days: int = 7


settings = Settings()
"""

SQLALCHEMY_DB = """from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

{% if spec.framework == "fastapi" %}
from app.config import settings

DATABASE_URL = settings.database_url
{% if spec.database == "turso" %}
TURSO_AUTH_TOKEN = settings.turso_auth_token
{% endif %}
{% else %}
from app.config import Config

DATABASE_URL = Config.DATABASE_URL
{% if spec.database == "turso" %}
TURSO_AUTH_TOKEN = Config.TURSO_AUTH_TOKEN
{% endif %}
{% endif %}


class Base(DeclarativeBase):
    pass


def engine_config(url: str) -> tuple[str, dict[str, object]]:
{% if spec.database == "turso" %}
    if url.startswith("libsql://"):
        separator = "&" if "?" in url else "?"
        url = url.replace("libsql://", "sqlite+libsql://", 1) + f"{separator}secure=true"
        return url, {"auth_token": TURSO_AUTH_TOKEN}
{% endif %}
    if url.startswith("sqlite:///"):
        Path(url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
        return url, {"check_same_thread": False}
    # Providers hand out postgres:// or postgresql:// URLs; select the psycopg 3 driver.
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return url.replace(prefix, "postgresql+psycopg://", 1), {}
    return url, {}


_url, _connect_args = engine_config(DATABASE_URL)
engine = create_engine(_url, connect_args=_connect_args, pool_pre_ping=True)
SessionLocal = sessionmaker(autoflush=False, bind=engine)


def init_db() -> None:
    Base.metadata.create_all(bind=engine)
"""

FASTAPI_AUTH = """from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

import bcrypt
import jwt
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import AfterValidator, BaseModel, EmailStr, Field
from sqlalchemy import String, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.config import settings
from app.db import Base, SessionLocal

router = APIRouter()
bearer_scheme = HTTPBearer(scheme_name="BearerAuth")
JWT_ALGORITHM = "HS256"
MAX_BCRYPT_PASSWORD_BYTES = 72
TokenType = Literal["access", "refresh"]


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(255))
    password_hash: Mapped[str] = mapped_column(String(255))


def _supported_by_bcrypt(password: str) -> str:
    if len(password.encode("utf-8")) > MAX_BCRYPT_PASSWORD_BYTES:
        raise ValueError("Password must be 72 bytes or fewer")
    return password


Email = Annotated[EmailStr, Field(max_length=320), AfterValidator(str.lower)]
Password = Annotated[str, AfterValidator(_supported_by_bcrypt)]


class RegisterRequest(BaseModel):
    email: Email
    password: Annotated[Password, Field(min_length=8)]
    name: str = Field(max_length=255)


class LoginRequest(BaseModel):
    email: Email
    password: Password


class UserResponse(BaseModel):
    email: str
    name: str


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


def get_db() -> Generator[Session]:
    with SessionLocal() as db:
        yield db


DbSession = Annotated[Session, Depends(get_db)]
Credentials = Annotated[HTTPAuthorizationCredentials, Depends(bearer_scheme)]


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))


# Checked when the email is unknown, so response time does not reveal which emails exist.
DUMMY_PASSWORD_HASH = hash_password("unused")


def create_token(user: User, token_type: TokenType) -> str:
    lifetime = (
        timedelta(minutes=settings.jwt_expires_minutes)
        if token_type == "access"
        else timedelta(days=settings.jwt_refresh_days)
    )
    now = datetime.now(UTC)
    payload = {"sub": str(user.id), "type": token_type, "iat": now, "exp": now + lifetime}
    return jwt.encode(payload, settings.secret_key, algorithm=JWT_ALGORITHM)


def token_pair(user: User) -> TokenResponse:
    return TokenResponse(
        access_token=create_token(user, "access"),
        refresh_token=create_token(user, "refresh"),
    )


def user_for_token(token: str, token_type: TokenType, db: Session) -> User:
    invalid = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid token",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(
            token,
            settings.secret_key,
            algorithms=[JWT_ALGORITHM],
            options={"require": ["exp", "sub", "type"]},
        )
    except jwt.InvalidTokenError as exc:
        raise invalid from exc
    user = db.get(User, int(payload["sub"])) if payload["type"] == token_type else None
    if user is None:
        raise invalid
    return user


def current_user(credentials: Credentials, db: DbSession) -> User:
    return user_for_token(credentials.credentials, "access", db)


def refreshing_user(credentials: Credentials, db: DbSession) -> User:
    return user_for_token(credentials.credentials, "refresh", db)


CurrentUser = Annotated[User, Depends(current_user)]


@router.post("/register", status_code=201)
def register(body: RegisterRequest, db: DbSession) -> UserResponse:
    taken = HTTPException(status_code=409, detail="Email already registered")
    if db.scalar(select(User.id).where(User.email == body.email)) is not None:
        raise taken
    db.add(User(email=body.email, name=body.name, password_hash=hash_password(body.password)))
    try:
        db.commit()
    except IntegrityError as exc:  # Another request registered the same email first.
        raise taken from exc
    return UserResponse(email=body.email, name=body.name)


@router.post("/login")
def login(body: LoginRequest, db: DbSession) -> TokenResponse:
    user = db.scalar(select(User).where(User.email == body.email))
    password_hash = user.password_hash if user else DUMMY_PASSWORD_HASH
    if not verify_password(body.password, password_hash) or user is None:
        raise HTTPException(status_code=401, detail="Invalid credentials")
    return token_pair(user)


@router.post("/refresh")
def refresh(user: Annotated[User, Depends(refreshing_user)]) -> TokenResponse:
    return token_pair(user)


@router.post("/logout", status_code=204)
def logout(user: CurrentUser) -> None:
    return None


@router.get("/me")
def me(user: CurrentUser) -> UserResponse:
    return UserResponse(email=user.email, name=user.name)


@router.post("/password-reset")
def password_reset() -> dict[str, str]:
    return {"status": "password reset flow not configured"}
"""

FLASK_INIT = """from flask import Flask
from flask_smorest import Api

from app.auth import auth_blp
from app.db import init_db


def create_app() -> Flask:
    app = Flask(__name__)
    app.config.from_object("app.config.Config")
    api = Api(app)
    api.spec.components.security_scheme(
        "BearerAuth", {"type": "http", "scheme": "bearer", "bearerFormat": "JWT"}
    )
    api.register_blueprint(auth_blp, url_prefix="/auth")
    init_db()

    @app.get("/health")
    def health():
        return {"status": "ok"}

    return app
"""

FLASK_CONFIG = """import os

from dotenv import load_dotenv

load_dotenv()


def _secret_key() -> str:
    # No default on purpose: the app must not start with a guessable signing key.
    value = os.getenv("SECRET_KEY", "")
    if len(value) < 32:
        raise RuntimeError("SECRET_KEY must be set to at least 32 characters. See .env.example.")
    return value


class Config:
    API_TITLE = "{{ spec.name }} API"
    API_VERSION = "0.1.0"
    OPENAPI_VERSION = "3.1.0"
    OPENAPI_URL_PREFIX = "/"
    OPENAPI_JSON_PATH = "openapi.json"
    DATABASE_URL = os.getenv("DATABASE_URL", "{{ database_url }}")
{% if spec.database == "turso" %}
    TURSO_AUTH_TOKEN = os.getenv("TURSO_AUTH_TOKEN", "")
{% endif %}
    SECRET_KEY = _secret_key()
    JWT_EXPIRES_MINUTES = int(os.getenv("JWT_EXPIRES_MINUTES", "15"))
    JWT_REFRESH_DAYS = int(os.getenv("JWT_REFRESH_DAYS", "7"))
"""

FLASK_AUTH = """from datetime import UTC, datetime, timedelta
from functools import wraps

import bcrypt
import jwt
from flask import current_app, g, request
from flask.views import MethodView
from flask_smorest import Blueprint, abort
from marshmallow import EXCLUDE, Schema, ValidationError, fields, validate
from sqlalchemy import String, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, SessionLocal

auth_blp = Blueprint("auth", __name__, description="Authentication")
JWT_ALGORITHM = "HS256"
MAX_BCRYPT_PASSWORD_BYTES = 72


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(255))
    password_hash: Mapped[str] = mapped_column(String(255))


def _supported_by_bcrypt(password: str) -> None:
    if len(password.encode("utf-8")) > MAX_BCRYPT_PASSWORD_BYTES:
        raise ValidationError("Password must be 72 bytes or fewer")


class UserSchema(Schema):
    class Meta:
        unknown = EXCLUDE

    email = fields.Email(required=True, validate=validate.Length(max=320))
    name = fields.String(required=True, validate=validate.Length(max=255))


class RegisterSchema(UserSchema):
    password = fields.String(
        required=True,
        load_only=True,
        validate=[validate.Length(min=8), _supported_by_bcrypt],
    )


class LoginSchema(Schema):
    class Meta:
        unknown = EXCLUDE

    email = fields.Email(required=True)
    password = fields.String(required=True, load_only=True, validate=_supported_by_bcrypt)


class TokenSchema(Schema):
    access_token = fields.String()
    refresh_token = fields.String()
    token_type = fields.String()


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))


# Checked when the email is unknown, so response time does not reveal which emails exist.
DUMMY_PASSWORD_HASH = hash_password("unused")


def create_token(user: User, token_type: str) -> str:
    lifetime = (
        timedelta(minutes=current_app.config["JWT_EXPIRES_MINUTES"])
        if token_type == "access"
        else timedelta(days=current_app.config["JWT_REFRESH_DAYS"])
    )
    now = datetime.now(UTC)
    payload = {"sub": str(user.id), "type": token_type, "iat": now, "exp": now + lifetime}
    return jwt.encode(payload, current_app.config["SECRET_KEY"], algorithm=JWT_ALGORITHM)


def token_pair(user: User) -> dict[str, str]:
    return {
        "access_token": create_token(user, "access"),
        "refresh_token": create_token(user, "refresh"),
        "token_type": "bearer",
    }


def user_for_token(token: str, token_type: str) -> User | None:
    try:
        payload = jwt.decode(
            token,
            current_app.config["SECRET_KEY"],
            algorithms=[JWT_ALGORITHM],
            options={"require": ["exp", "sub", "type"]},
        )
    except jwt.InvalidTokenError:
        return None
    if payload["type"] != token_type:
        return None
    with SessionLocal() as db:
        return db.get(User, int(payload["sub"]))


def token_required(token_type: str = "access"):
    def decorator(view):
        @wraps(view)
        def wrapper(*args, **kwargs):
            scheme, _, token = request.headers.get("Authorization", "").partition(" ")
            user = user_for_token(token, token_type) if scheme.lower() == "bearer" else None
            if user is None:
                abort(401, message="Invalid token", headers={"WWW-Authenticate": "Bearer"})
            g.user = user
            return view(*args, **kwargs)

        return auth_blp.doc(security=[{"BearerAuth": []}])(wrapper)

    return decorator


@auth_blp.route("/register")
class Register(MethodView):
    @auth_blp.arguments(RegisterSchema)
    @auth_blp.response(201, UserSchema)
    def post(self, data):
        user = {"email": data["email"].lower(), "name": data["name"]}
        with SessionLocal() as db:
            if db.scalar(select(User.id).where(User.email == user["email"])) is not None:
                abort(409, message="Email already registered")
            db.add(User(**user, password_hash=hash_password(data["password"])))
            try:
                db.commit()
            except IntegrityError:  # Another request registered the same email first.
                abort(409, message="Email already registered")
        return user


@auth_blp.route("/login")
class Login(MethodView):
    @auth_blp.arguments(LoginSchema)
    @auth_blp.response(200, TokenSchema)
    def post(self, data):
        with SessionLocal() as db:
            user = db.scalar(select(User).where(User.email == data["email"].lower()))
        password_hash = user.password_hash if user else DUMMY_PASSWORD_HASH
        if not verify_password(data["password"], password_hash) or user is None:
            abort(401, message="Invalid credentials")
        return token_pair(user)


@auth_blp.route("/refresh")
class Refresh(MethodView):
    @token_required("refresh")
    @auth_blp.response(200, TokenSchema)
    def post(self):
        return token_pair(g.user)


@auth_blp.route("/logout")
class Logout(MethodView):
    @token_required()
    @auth_blp.response(204)
    def post(self):
        return None


@auth_blp.route("/me")
class Me(MethodView):
    @token_required()
    @auth_blp.response(200, UserSchema)
    def get(self):
        return g.user


@auth_blp.route("/password-reset")
class PasswordReset(MethodView):
    def post(self):
        return {"status": "password reset flow not configured"}
"""

FLASK_WSGI = """from app import create_app

app = create_app()
"""

DJANGO_MANAGE = """#!/usr/bin/env python
import os
import sys


def main():
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "app.settings")
    from django.core.management import execute_from_command_line

    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()
"""

DJANGO_SETTINGS = """from datetime import timedelta
from pathlib import Path

import environ
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent
env = environ.Env()
environ.Env.read_env(BASE_DIR / ".env")

# No default on purpose: the app must not start with a guessable signing key.
SECRET_KEY = env("SECRET_KEY", default="")
if len(SECRET_KEY) < 32:
    raise ImproperlyConfigured("SECRET_KEY must be at least 32 characters. See .env.example.")

# Defaults are the production-safe values. Local overrides live in .env.
DEBUG = env.bool("DEBUG", default=False)
ALLOWED_HOSTS = env.list("ALLOWED_HOSTS", default=["localhost", "127.0.0.1"])
CSRF_TRUSTED_ORIGINS = env.list("CSRF_TRUSTED_ORIGINS", default=[])

HTTPS_ONLY = env.bool("HTTPS_ONLY", default=True)
SESSION_COOKIE_SECURE = HTTPS_ONLY
CSRF_COOKIE_SECURE = HTTPS_ONLY
SECURE_SSL_REDIRECT = HTTPS_ONLY
SECURE_REDIRECT_EXEMPT = [r"^health$"]
SECURE_HSTS_SECONDS = env.int("HSTS_SECONDS", default=3600) if HTTPS_ONLY else 0
# Enable only behind a proxy that always sets or strips X-Forwarded-Proto.
if env.bool("TRUST_X_FORWARDED_PROTO", default=False):
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "drf_spectacular",
    "authentication",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "app.urls"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ]
        },
    }
]
WSGI_APPLICATION = "app.wsgi.application"

# Django names its psycopg 3 backend "postgresql", without the driver suffix.
DATABASE_URL = env("DATABASE_URL", default="{{ database_url }}")
DATABASES = {"default": env.db_url_config(DATABASE_URL.replace("+psycopg://", "://", 1))}
if DATABASES["default"]["ENGINE"] == "django.db.backends.sqlite3":
    database_path = BASE_DIR / DATABASES["default"]["NAME"]
    database_path.parent.mkdir(parents=True, exist_ok=True)
    DATABASES["default"]["NAME"] = database_path

AUTH_USER_MODEL = "authentication.User"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": f"django.contrib.auth.password_validation.{name}"}
    for name in (
        "UserAttributeSimilarityValidator",
        "MinimumLengthValidator",
        "CommonPasswordValidator",
        "NumericPasswordValidator",
    )
]
LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

REST_FRAMEWORK = {
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_AUTHENTICATION_CLASSES": (
        "rest_framework_simplejwt.authentication.JWTAuthentication",
    ),
    "DEFAULT_PERMISSION_CLASSES": ("rest_framework.permissions.IsAuthenticated",),
}
SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=env.int("JWT_EXPIRES_MINUTES", default=15)),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=env.int("JWT_REFRESH_DAYS", default=7)),
}
SPECTACULAR_SETTINGS = {"TITLE": "{{ spec.name }} API", "VERSION": "0.1.0"}
"""

DJANGO_URLS = """from django.contrib import admin
from django.http import JsonResponse
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView


def health(request):
    return JsonResponse({"status": "ok"})


urlpatterns = [
    path("health", health, name="health"),
    path("admin/", admin.site.urls),
    path("auth/", include("authentication.urls")),
    path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
    path("api/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="swagger-ui"),
]
"""

DJANGO_ASGI = """import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "app.settings")
application = get_asgi_application()
"""

DJANGO_WSGI = """import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "app.settings")
application = get_wsgi_application()
"""

DJANGO_AUTH_APPS = """from django.apps import AppConfig


class AuthenticationConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "authentication"
"""

DJANGO_AUTH_MODELS = """from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.db import models


class UserManager(BaseUserManager):
    use_in_migrations = True

    def create_user(self, email, password=None, **extra_fields):
        if not email:
            raise ValueError("Email is required")
        user = self.model(email=email.lower(), **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        return self.create_user(email, password, **extra_fields)


class User(AbstractUser):
    username = None
    email = models.EmailField(unique=True)
    name = models.CharField(max_length=120, blank=True)

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []
    objects = UserManager()

    def __str__(self):
        return self.email
"""

DJANGO_AUTH_SERIALIZERS = """from django.contrib.auth import password_validation
from rest_framework import serializers

from authentication.models import User


class RegisterSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254)
    name = serializers.CharField(max_length=120)
    password = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate(self, attrs):
        user = User(email=attrs["email"], name=attrs["name"])
        password_validation.validate_password(attrs["password"], user)
        return attrs


class LoginSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True, trim_whitespace=False)


class UserSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ("email", "name")


class TokenSerializer(serializers.Serializer):
    access_token = serializers.CharField()
    refresh_token = serializers.CharField()
    token_type = serializers.CharField()
"""

DJANGO_AUTH_VIEWS = """from django.contrib.auth import authenticate
from django.db import IntegrityError, transaction
from drf_spectacular.utils import OpenApiTypes, extend_schema
from rest_framework import exceptions, permissions, status, views
from rest_framework.response import Response
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.tokens import RefreshToken

from authentication.models import User
from authentication.serializers import (
    LoginSerializer,
    RegisterSerializer,
    TokenSerializer,
    UserSerializer,
)


class EmailTaken(exceptions.APIException):
    status_code = status.HTTP_409_CONFLICT
    default_detail = "Email already registered"


class RefreshTokenAuthentication(JWTAuthentication):
    # Accepts only refresh tokens, where JWTAuthentication accepts only access tokens.
    def get_validated_token(self, raw_token):
        try:
            return RefreshToken(raw_token)
        except Exception as exc:
            raise exceptions.AuthenticationFailed("Invalid token") from exc


def token_pair(user):
    refresh = RefreshToken.for_user(user)
    return {
        "access_token": str(refresh.access_token),
        "refresh_token": str(refresh),
        "token_type": "bearer",
    }


class RegisterView(views.APIView):
    permission_classes = [permissions.AllowAny]

    @extend_schema(request=RegisterSerializer, responses={201: UserSerializer})
    def post(self, request):
        serializer = RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                user = User.objects.create_user(**serializer.validated_data)
        except IntegrityError as exc:
            raise EmailTaken from exc
        return Response(UserSerializer(user).data, status=status.HTTP_201_CREATED)


class LoginView(views.APIView):
    permission_classes = [permissions.AllowAny]

    @extend_schema(request=LoginSerializer, responses=TokenSerializer)
    def post(self, request):
        serializer = LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = authenticate(
            request,
            email=serializer.validated_data["email"].lower(),
            password=serializer.validated_data["password"],
        )
        if user is None:
            raise exceptions.AuthenticationFailed("Invalid credentials")
        return Response(token_pair(user))


class RefreshView(views.APIView):
    authentication_classes = [RefreshTokenAuthentication]

    @extend_schema(request=None, responses=TokenSerializer, auth=[{"jwtAuth": []}])
    def post(self, request):
        return Response(token_pair(request.user))


class MeView(views.APIView):
    @extend_schema(responses=UserSerializer)
    def get(self, request):
        return Response(UserSerializer(request.user).data)


class LogoutView(views.APIView):
    @extend_schema(request=None, responses={204: None})
    def post(self, request):
        return Response(status=status.HTTP_204_NO_CONTENT)


class PasswordResetView(views.APIView):
    permission_classes = [permissions.AllowAny]

    @extend_schema(request=None, responses=OpenApiTypes.OBJECT)
    def post(self, request):
        return Response({"status": "password reset flow not configured"})
"""

DJANGO_AUTH_URLS = """from django.urls import path

from authentication.views import (
    LoginView,
    LogoutView,
    MeView,
    PasswordResetView,
    RefreshView,
    RegisterView,
)

urlpatterns = [
    path("register", RegisterView.as_view(), name="register"),
    path("login", LoginView.as_view(), name="login"),
    path("refresh", RefreshView.as_view(), name="refresh"),
    path("logout", LogoutView.as_view(), name="logout"),
    path("me", MeView.as_view(), name="me"),
    path("password-reset", PasswordResetView.as_view(), name="password-reset"),
]
"""

DOCKERIGNORE = """.git/
.github/
.venv/
.env
.env.*
**/__pycache__/
.pytest_cache/
.ruff_cache/
data/
staticfiles/
tests/
"""

TEST_CONFTEST = """import os
import tempfile

# Set before the app is imported so tests never touch the real .env or database.
_tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["SECRET_KEY"] = "test-only-secret-key-not-for-production"
{% if spec.database == "turso" %}
os.environ["DATABASE_URL"] = f"sqlite+libsql:///{_tmp.name}/test.db"
{% else %}
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp.name}/test.db"
{% endif %}
"""

AUTH_TEST = """{% if spec.framework == "fastapi" -%}
import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture
def call():
    with TestClient(app) as client:

        def _call(method, path, json=None, token=None):
            headers = {"Authorization": f"Bearer {token}"} if token else {}
            response = client.request(method, path, json=json, headers=headers)
            return response.status_code, response.json() if response.content else None

        yield _call
{% elif spec.framework == "flask" -%}
import pytest

from app import create_app


@pytest.fixture
def call():
    client = create_app().test_client()

    def _call(method, path, json=None, token=None):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        response = client.open(path, method=method, json=json, headers=headers)
        return response.status_code, response.get_json(silent=True)

    return _call
{% else -%}
import json as jsonlib

import pytest


@pytest.fixture
def call(client, db):
    def _call(method, path, json=None, token=None):
        response = client.generic(
            method,
            path,
            data=jsonlib.dumps(json) if json is not None else "",
            content_type="application/json",
            headers={"Authorization": f"Bearer {token}"} if token else {},
        )
        return response.status_code, jsonlib.loads(response.content or "null")

    return _call
{% endif %}


def register(call, email):
    body = {"email": email, "password": "correct horse battery", "name": "Ada"}
    return call("POST", "/auth/register", body)


def login(call, email, password="correct horse battery"):
    return call("POST", "/auth/login", {"email": email, "password": password})


def test_health(call):
    assert call("GET", "/health") == (200, {"status": "ok"})


def test_auth_flow(call):
    assert register(call, "flow@example.com") == (
        201,
        {"email": "flow@example.com", "name": "Ada"},
    )
    status, tokens = login(call, "flow@example.com")
    assert status == 200
    assert call("GET", "/auth/me", token=tokens["access_token"]) == (
        200,
        {"email": "flow@example.com", "name": "Ada"},
    )
    status, refreshed = call("POST", "/auth/refresh", token=tokens["refresh_token"])
    assert status == 200
    assert call("GET", "/auth/me", token=refreshed["access_token"])[0] == 200
    assert call("POST", "/auth/logout", token=refreshed["access_token"])[0] == 204


def test_access_and_refresh_tokens_are_not_interchangeable(call):
    register(call, "types@example.com")
    _, tokens = login(call, "types@example.com")
    assert call("GET", "/auth/me", token=tokens["refresh_token"])[0] == 401
    assert call("POST", "/auth/refresh", token=tokens["access_token"])[0] == 401


def test_protected_routes_reject_missing_and_invalid_tokens(call):
    for method, path in (("GET", "/auth/me"), ("POST", "/auth/refresh"), ("POST", "/auth/logout")):
        assert call(method, path)[0] == 401
        assert call(method, path, token="not-a-token")[0] == 401


def test_duplicate_email_is_rejected_ignoring_case(call):
    assert register(call, "dupe@example.com")[0] == 201
    assert register(call, "DUPE@example.com")[0] == 409


def test_bad_credentials_and_payloads_are_rejected(call):
    register(call, "bad@example.com")
    assert login(call, "bad@example.com", "wrong password")[0] == 401
    assert login(call, "nobody@example.com")[0] == 401
    short = {"email": "short@example.com", "password": "short", "name": "Ada"}
    assert call("POST", "/auth/register", short)[0] in (400, 422)
    assert call("POST", "/auth/register", {})[0] in (400, 422)
"""

DEPENDABOT_YML = """version: 2
updates:
{% for ecosystem in ["uv", "github-actions", "docker"] %}
  - package-ecosystem: {{ ecosystem }}
    directory: /
    schedule:
      interval: weekly
    cooldown:
      default-days: 7
{% endfor %}
"""

DJANGO_SETTINGS_TEST = """import os

# Set before the real settings load so tests never touch the real .env or database.
os.environ["SECRET_KEY"] = "test-only-secret-key-not-for-production"
os.environ["DATABASE_URL"] = "sqlite://:memory:"
os.environ["HTTPS_ONLY"] = "false"

from app.settings import *  # noqa: E402, F403
"""

DJANGO_AUTH_MIGRATION = """import django.utils.timezone
from django.db import migrations, models

import authentication.models


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("auth", "0012_alter_user_first_name_max_length"),
    ]

    operations = [
        migrations.CreateModel(
            name="User",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("password", models.CharField(max_length=128, verbose_name="password")),
                (
                    "last_login",
                    models.DateTimeField(blank=True, null=True, verbose_name="last login"),
                ),
                (
                    "is_superuser",
                    models.BooleanField(
                        default=False,
                        help_text=(
                            "Designates that this user has all permissions without "
                            "explicitly assigning them."
                        ),
                        verbose_name="superuser status",
                    ),
                ),
                (
                    "first_name",
                    models.CharField(blank=True, max_length=150, verbose_name="first name"),
                ),
                (
                    "last_name",
                    models.CharField(blank=True, max_length=150, verbose_name="last name"),
                ),
                (
                    "is_staff",
                    models.BooleanField(
                        default=False,
                        help_text="Designates whether the user can log into this admin site.",
                        verbose_name="staff status",
                    ),
                ),
                (
                    "is_active",
                    models.BooleanField(
                        default=True,
                        help_text=(
                            "Designates whether this user should be treated as active. "
                            "Unselect this instead of deleting accounts."
                        ),
                        verbose_name="active",
                    ),
                ),
                (
                    "date_joined",
                    models.DateTimeField(
                        default=django.utils.timezone.now, verbose_name="date joined"
                    ),
                ),
                ("email", models.EmailField(max_length=254, unique=True)),
                ("name", models.CharField(blank=True, max_length=120)),
                (
                    "groups",
                    models.ManyToManyField(
                        blank=True,
                        help_text=(
                            "The groups this user belongs to. A user will get all "
                            "permissions granted to each of their groups."
                        ),
                        related_name="user_set",
                        related_query_name="user",
                        to="auth.group",
                        verbose_name="groups",
                    ),
                ),
                (
                    "user_permissions",
                    models.ManyToManyField(
                        blank=True,
                        help_text="Specific permissions for this user.",
                        related_name="user_set",
                        related_query_name="user",
                        to="auth.permission",
                        verbose_name="user permissions",
                    ),
                ),
            ],
            options={
                "verbose_name": "user",
                "verbose_name_plural": "users",
                "abstract": False,
            },
            managers=[
                ("objects", authentication.models.UserManager()),
            ],
        ),
    ]
"""
