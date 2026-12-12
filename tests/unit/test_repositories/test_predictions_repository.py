"""Tests de integración para PredictionsRepository (requieren PostgreSQL)."""

import pytest

from infrastructure.database.repositories.predictions_repository import PredictionsRepository

pytestmark = pytest.mark.integration


def test_predictions_repo_count():
    repo = PredictionsRepository()
    total = repo.count_predictions()
    assert total >= 0


def test_predictions_repo_latest_date():
    repo = PredictionsRepository()
    latest = repo.get_latest_prediction_date()
    from datetime import date as date_type
    assert latest is None or isinstance(latest, (str, date_type))
