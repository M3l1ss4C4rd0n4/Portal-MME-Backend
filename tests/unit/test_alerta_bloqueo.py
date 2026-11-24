"""Alerta «ETL bloqueado»: una sola vez por bloqueo cada 24 h y por el envío técnico (Telegram y correo).
Caso real: 16-19 nov de 2026, 30 mensajes de Telegram por el mismo valor, ningún correo."""
from datetime import datetime, timedelta
from unittest.mock import patch

import etl.etl_todas_metricas_xm as m

ISSUE = "ERROR RANGO: 'PerdidasEnerNoReg' tiene 1 valores negativos (no permitido). Min=-0.0237"


def test_la_firma_ignora_las_cifras():
    otra = ISSUE.replace("-0.0237", "-0.0301")
    assert m._firma_bloqueo("PerdidasEnerNoReg", [ISSUE]) == m._firma_bloqueo("PerdidasEnerNoReg", [otra])


def test_la_firma_distingue_metricas():
    assert m._firma_bloqueo("A", [ISSUE]) != m._firma_bloqueo("B", [ISSUE])


def test_no_se_repite_en_24h_pero_si_despues(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "_ESTADO_BLOQUEO", str(tmp_path / "e.json"))
    ahora = datetime(2026, 11, 23, 10, 0)
    firma = m._firma_bloqueo("X", [ISSUE])
    assert m._toca_avisar_bloqueo(firma, ahora) is True
    m._recordar_bloqueo(firma, ahora)
    assert m._toca_avisar_bloqueo(firma, ahora + timedelta(hours=23)) is False
    assert m._toca_avisar_bloqueo(firma, ahora + timedelta(hours=25)) is True


def test_avisa_una_sola_vez_por_el_envio_tecnico(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "_ESTADO_BLOQUEO", str(tmp_path / "e.json"))
    with patch("domain.services.notification_service.broadcast_alert") as envio:
        m._alertar_bloqueo("PerdidasEnerNoReg", [ISSUE])
        m._alertar_bloqueo("PerdidasEnerNoReg", [ISSUE])
    assert envio.call_count == 1
    assert envio.call_args.kwargs["tecnica"] is True


def test_si_el_envio_falla_no_se_da_por_avisado(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "_ESTADO_BLOQUEO", str(tmp_path / "e.json"))
    with patch("domain.services.notification_service.broadcast_alert", side_effect=RuntimeError("smtp")) as envio:
        m._alertar_bloqueo("PerdidasEnerNoReg", [ISSUE])
        m._alertar_bloqueo("PerdidasEnerNoReg", [ISSUE])
    assert envio.call_count == 2  # la segunda corrida reintenta
