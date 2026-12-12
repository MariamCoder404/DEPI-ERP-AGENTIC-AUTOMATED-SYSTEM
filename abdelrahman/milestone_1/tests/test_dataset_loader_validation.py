from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from abdelrahman.milestone_1.utils.dataset_loader import (
    AVAILABLE_DATASETS,
    REQUIRED_DATASET_COLUMNS,
    CSVDatasetRepository,
    DatasetFormatError,
    DatasetLoadError,
    DatasetNotFoundError,
    DatasetSchemaError,
)
from abdelrahman.milestone_1.utils import (
    DatasetFormatError as PublicDatasetFormatError,
    DatasetLoadError as PublicDatasetLoadError,
    DatasetNotFoundError as PublicDatasetNotFoundError,
    DatasetSchemaError as PublicDatasetSchemaError,
)


PROJECT_ROOT = Path(__file__).resolve().parents[3]


def test_default_repository_uses_complete_main_dataset_and_all_headers():
    repo = CSVDatasetRepository()
    assert repo.dataset_dir == PROJECT_ROOT / "dataset"
    assert set(REQUIRED_DATASET_COLUMNS) == set(AVAILABLE_DATASETS)

    for dataset_name, filename in AVAILABLE_DATASETS.items():
        assert repo.resolve_path(dataset_name).name == filename
        assert set(REQUIRED_DATASET_COLUMNS[dataset_name]).issubset(
            repo.get_columns(dataset_name)
        )


@pytest.mark.parametrize("dataset_name", ["quotation_lines", "reservations"])
def test_valid_header_only_main_datasets_are_allowed(dataset_name):
    repo = CSVDatasetRepository()
    assert repo.get_columns(dataset_name)
    assert repo.get_records(dataset_name) == []


def test_explicit_dataset_directory_is_used_without_per_file_legacy_fallback(tmp_path):
    explicit_dir = tmp_path / "explicit"
    explicit_dir.mkdir()
    employees = PROJECT_ROOT / "dataset" / "employees.csv"
    shutil.copyfile(employees, explicit_dir / "employees.csv")

    repo = CSVDatasetRepository(explicit_dir)
    assert repo.dataset_dir == explicit_dir
    assert repo.get_records("employees")

    with pytest.raises(DatasetNotFoundError, match="policies.csv"):
        repo.get_records("policies")


def test_missing_requested_file_has_distinct_loader_error(tmp_path):
    repo = CSVDatasetRepository(tmp_path)

    with pytest.raises(DatasetNotFoundError, match="suppliers.csv") as exc_info:
        repo.get_records("suppliers")

    assert isinstance(exc_info.value, DatasetLoadError)


def test_loader_errors_are_siblings_and_publicly_importable():
    assert PublicDatasetLoadError is DatasetLoadError
    assert PublicDatasetNotFoundError is DatasetNotFoundError
    assert PublicDatasetSchemaError is DatasetSchemaError
    assert PublicDatasetFormatError is DatasetFormatError
    for error_type in (DatasetNotFoundError, DatasetSchemaError, DatasetFormatError):
        assert issubclass(error_type, DatasetLoadError)
    assert not issubclass(DatasetNotFoundError, DatasetSchemaError)
    assert not issubclass(DatasetNotFoundError, DatasetFormatError)
    assert not issubclass(DatasetSchemaError, DatasetFormatError)


def test_missing_required_header_identifies_columns_and_path(tmp_path):
    (tmp_path / "employees.csv").write_text("employee_id,active\nEMP-001,true\n", encoding="utf-8")
    repo = CSVDatasetRepository(tmp_path)

    with pytest.raises(DatasetSchemaError) as exc_info:
        repo.get_records("employees")

    message = str(exc_info.value)
    assert "department_id" in message
    assert str(tmp_path / "employees.csv") in message


@pytest.mark.parametrize("contents", ["", "\n,\n"])
def test_empty_or_invalid_header_is_a_schema_error(tmp_path, contents):
    (tmp_path / "policies.csv").write_text(contents, encoding="utf-8")
    repo = CSVDatasetRepository(tmp_path)

    with pytest.raises(DatasetSchemaError, match="header"):
        repo.get_columns("policies")


def test_duplicate_header_is_a_schema_error(tmp_path):
    (tmp_path / "policies.csv").write_text(
        "policy_id,title,title,access_scope,version\nPOL-1,Title,Duplicate,all,1\n",
        encoding="utf-8",
    )
    repo = CSVDatasetRepository(tmp_path)

    with pytest.raises(DatasetSchemaError, match="duplicate header"):
        repo.get_records("policies")


def test_explicit_header_only_valid_csv_is_accepted(tmp_path):
    columns = ",".join(REQUIRED_DATASET_COLUMNS["policies"])
    (tmp_path / "policies.csv").write_text(columns + "\n", encoding="utf-8")
    repo = CSVDatasetRepository(tmp_path)

    assert repo.get_columns("policies") == list(REQUIRED_DATASET_COLUMNS["policies"])
    assert repo.get_records("policies") == []


def test_malformed_csv_row_width_fails_clearly(tmp_path):
    (tmp_path / "policies.csv").write_text(
        "policy_id,title,content,access_scope,version\nPOL-1,Only two fields\n",
        encoding="utf-8",
    )
    repo = CSVDatasetRepository(tmp_path)

    with pytest.raises(DatasetFormatError, match="expected 5"):
        repo.get_records("policies")


def test_unclosed_quoted_field_fails_clearly(tmp_path):
    (tmp_path / "policies.csv").write_text(
        'policy_id,title,content,access_scope,version\nPOL-1,"unclosed,content,public,1\n',
        encoding="utf-8",
    )
    repo = CSVDatasetRepository(tmp_path)

    with pytest.raises(DatasetFormatError, match="malformed"):
        repo.get_records("policies")
