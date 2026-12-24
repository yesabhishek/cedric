import pytest

from cedric.models import ProjectSpec


def test_project_spec_normalizes_package_names():
    spec = ProjectSpec(name="My-API", framework="fastapi", database="sqlite")

    assert spec.normalized_package() == "my_api"
    assert spec.metadata()["framework"] == "fastapi"
    assert spec.metadata()["audience"] == "human-developer"


def test_project_spec_rejects_invalid_names():
    for name in ("123-api", "api-", "api_", "../api", "a b", ""):
        with pytest.raises(ValueError):
            ProjectSpec(name=name, framework="fastapi")


def test_project_spec_rejects_invalid_audience():
    with pytest.raises(ValueError):
        ProjectSpec(name="api", framework="fastapi", audience="invalid")  # type: ignore[arg-type]
