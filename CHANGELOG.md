# Changelog

All notable changes to Cedric are documented here.

## 2.1.0

### Security

- Replaced `python-jose` in FastAPI projects with PyJWT. `python-jose` and its
  dependencies have known vulnerabilities without fixes.
- Flask `/auth/me` and `/auth/refresh` now require a valid token. They were stubs
  that answered every caller, and users were kept only in memory.
- Access and refresh tokens are now distinct, expire separately, and are not
  interchangeable. Access tokens last 15 minutes instead of 60.
- Removed the `change-me` signing key. Cedric writes a unique key to a private
  `.env`, and apps do not start without a key of at least 32 characters.
- Django defaults to `DEBUG` off, explicit allowed hosts, HTTPS-only cookies,
  password validators, and authenticated API routes.
- Development servers and Compose ports bind to localhost only. Docker images run
  a production server as a non-root user.
- Generated CI checks dependencies for known vulnerabilities, uses read-only
  permissions, and pins actions to commits. Dependabot is configured.

### Fixed

- FastAPI projects crashed at startup when `.env` was copied from `.env.example`.
- Django projects could not run `migrate`, and did not start with Postgres.
- Turso projects used an archived driver and could not connect.
- Docker Compose could not reach Postgres, and images failed to use `uv.lock`.
- Generated docs no longer mention removed `cedric doctor` and `cedric add` commands.
- Project names that `uv` cannot install are rejected before anything is written.

### Changed

- `cedric init` now runs `uv sync`, so projects start with current dependencies and
  a `uv.lock`. Use `--no-sync` to skip it.
- Generated projects use Python 3.15 and current releases: Django 6.1, FastAPI
  0.168, Flask 3.1, and SQLAlchemy 2.1. Turso projects use Python 3.13 because its
  driver does not support newer versions.
- `/auth/refresh` takes the refresh token as the bearer token in all frameworks.
- Generated tests cover the full auth flow.
- Cedric requires Python 3.11 or newer. Python 3.10 is no longer supported upstream.
- PyPI publishing now happens before the GitHub Release is created.

### Removed

- Django with Turso. It has no maintained database backend and never worked.

## 2.0.3

### Fixed

- Updated published README and release instructions to match the `cedric init` CLI.

## 2.0.2

### Added

- Added a guided `cedric init` workflow with audience-specific generated README sections.
- Added local run instructions for Django, FastAPI, and Flask projects.
- Added a local reinstall smoke script that builds, reinstalls, generates, and HTTP-tests FastAPI auth.

### Fixed

- Fixed generated FastAPI auth for `bcrypt` 5 by replacing Passlib with direct bcrypt hashing.
- Switched generated FastAPI Swagger auth to HTTP Bearer tokens.
- Stored generated FastAPI users in SQLite-backed SQLAlchemy tables instead of process memory.
- Updated generated FastAPI OpenAPI docs to declare Bearer auth on protected endpoints.
- Updated GitHub sanity workflow to use `cedric init`.

## 2.0.1

### Fixed

- Fixed `cedric --version` so it prints the CLI version without requiring a subcommand.

## 2.0.0

### Added

- New `cedric` CLI built with Typer and Rich.
- Project generation for Django, FastAPI, and Flask.
- Database presets for SQLite, Turso/libSQL, local Postgres, Neon, and AWS RDS.
- JWT authentication scaffolding with documented auth endpoints.
- OpenAPI documentation for generated projects.
- Docker, Docker Compose, GitHub Actions CI, tests, and `uv` project files.
- `.cedric/project.json` metadata for lifecycle commands and AI agents.
- `cedric doctor` validation command.
- `cedric add db`, `cedric add auth`, `cedric add docker`, and `cedric add ci`.

### Changed

- Replaced the legacy Django-only `src` package with the v2 `cedric` package.
- Replaced `setup.py` packaging with `pyproject.toml`.
- Deprecated `cedric-setup` in favor of `cedric new <name>`.

### Removed

- Removed hard-coded database credentials from generated projects.
- Removed unsafe shell-based Django project mutation from the old scaffolder.
