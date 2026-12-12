"""Tests para MetricsService.

Los dos primeros leen la base real; se marcan como integración para que la
suite unitaria de CI no dependa de PostgreSQL.
"""

import pytest

from domain.services.metrics_service import MetricsService


@pytest.mark.integration
def test_metrics_total_records():
    service = MetricsService()
    total = service.get_total_records()
    assert total > 0


@pytest.mark.integration
def test_metrics_latest_date():
    service = MetricsService()
    latest = service.get_latest_date()
    assert latest is not None
