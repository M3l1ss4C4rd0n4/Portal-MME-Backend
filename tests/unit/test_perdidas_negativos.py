"""PerdidasEnerNoReg: un ajuste negativo pequeño de XM es dato oficial y no debe bloquear la carga (16-19 nov de 2026)."""
import pandas as pd

from etl.etl_rules import validate_metric_df


def _df(valores):
    return pd.DataFrame({"valor_gwh": valores, "unidad": ["GWh"] * len(valores)})


def test_un_negativo_pequeno_no_bloquea():
    issues = validate_metric_df(_df([-0.0237, 0.01]), "PerdidasEnerNoReg")
    assert not any(i.startswith("ERROR") for i in issues)


def test_un_valor_implausible_avisa_pero_no_bloquea():
    issues = validate_metric_df(_df([-5.0, 0.01]), "PerdidasEnerNoReg")
    assert any(i.startswith("WARN RANGO") for i in issues)
    assert not any(i.startswith("ERROR") for i in issues)


def test_perdidas_total_sigue_rechazando_negativos():
    issues = validate_metric_df(_df([-0.0237, 0.01]), "PerdidasEner")
    assert any(i.startswith("ERROR RANGO") for i in issues)
