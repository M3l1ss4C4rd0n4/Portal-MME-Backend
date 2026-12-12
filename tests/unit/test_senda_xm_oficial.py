"""Senda oficial de XM: lectura del libro, validación y vigilancia (sin red ni BD)."""
from datetime import date, datetime, timedelta

import openpyxl
import pytest

from etl import etl_senda_xm_oficial as m


def _libro(ruta, inicio=date(2026, 12, 1), dias=150, base=0.81, paso=-0.002, encabezado="Embalse SIN Diario [%]"):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = m.HOJA
    ws.cell(row=3, column=2, value="Senda de Referencia")
    ws.cell(row=9, column=2, value="Fecha")
    ws.cell(row=9, column=3, value=encabezado)
    for i in range(dias):
        ws.cell(row=10 + i, column=2, value=datetime.combine(inicio + timedelta(days=i), datetime.min.time()))
        ws.cell(row=10 + i, column=3, value=base + paso * i)
    wb.save(ruta)
    return ruta


def test_lee_la_hoja_y_convierte_fraccion_a_porcentaje(tmp_path):
    serie = m.leer_senda(_libro(tmp_path / "a.xlsx"))
    assert len(serie) == 150 and serie[date(2026, 12, 1)] == pytest.approx(81.0)


def test_falla_con_mensaje_claro_si_cambia_la_estructura(tmp_path):
    with pytest.raises(ValueError, match="encabezado|Encabezado"):
        m.leer_senda(_libro(tmp_path / "b.xlsx", encabezado="Otra cosa"))
    wb = openpyxl.Workbook(); wb.active.title = "Otra"; wb.save(tmp_path / "c.xlsx")
    with pytest.raises(ValueError, match="No existe la hoja"):
        m.leer_senda(tmp_path / "c.xlsx")


def test_serie_correcta_no_tiene_problemas(tmp_path):
    assert m.problemas(m.leer_senda(_libro(tmp_path / "d.xlsx"))) == []


def test_detecta_hueco_valor_absurdo_y_salto(tmp_path):
    serie = m.leer_senda(_libro(tmp_path / "e.xlsx"))
    con_hueco = {f: v for f, v in serie.items() if f != date(2026, 12, 10)}
    assert any("faltantes" in p for p in m.problemas(con_hueco))
    absurdo = {**serie, date(2026, 12, 20): 11.17}   # el caso real de la curva leída de píxeles
    assert any("fuera de" in p for p in m.problemas(absurdo))
    assert any("Saltos" in p for p in m.problemas(absurdo))
    assert any("Solo" in p for p in m.problemas({f: v for f, v in list(serie.items())[:20]}))


def test_estacion_por_mes():
    assert m.estacion_para(date(2026, 11, 30)) == "INVIERNO" and m.estacion_para(date(2026, 12, 1)) == "VERANO"


@pytest.fixture
def entorno(monkeypatch, tmp_path):
    """BD en memoria, XM falso y avisos capturados."""
    estado = {"bd": {date(2026, 11, 28): 82.6}, "avisos": [], "cargas": []}
    monkeypatch.setattr(m, "leer_bd", lambda: dict(estado["bd"]))
    monkeypatch.setattr(m, "avisar", lambda texto, sev: estado["avisos"].append((sev, texto)))

    def cargar(serie, nombre):
        estado["cargas"].append(nombre)
        estado["bd"].update(serie)
        return len(serie)
    monkeypatch.setattr(m, "cargar_serie", cargar)
    estado["dir"] = tmp_path
    return estado


def _xm(monkeypatch, estado, archivos):
    """archivos: {nombre: ruta_local}"""
    monkeypatch.setattr(m, "listar_archivos_xm", lambda: [
        {"anio": 2026, "nombre": n, "publicado": "2026-11-28", "tamanio": 1} for n in archivos])
    monkeypatch.setattr(m, "descargar_archivo_xm", lambda anio, n, d, t=None: archivos[n])


def test_carga_el_archivo_nuevo_que_extiende_la_serie_y_avisa(monkeypatch, entorno):
    ruta = _libro(entorno["dir"] / "verano.xlsx")
    _xm(monkeypatch, entorno, {"verano.xlsx": ruta})
    r = m.vigilar_publicacion_xm(entorno["dir"])
    assert entorno["cargas"] == ["verano.xlsx"] and r["cargados"][0]["dias"] == 150
    assert entorno["avisos"][0][0] == "INFO"


def test_no_vuelve_a_cargar_lo_ya_cargado(monkeypatch, entorno):
    ruta = _libro(entorno["dir"] / "verano.xlsx")
    _xm(monkeypatch, entorno, {"verano.xlsx": ruta})
    m.vigilar_publicacion_xm(entorno["dir"])
    entorno["avisos"].clear()
    m.vigilar_publicacion_xm(entorno["dir"])
    assert entorno["cargas"] == ["verano.xlsx"] and entorno["avisos"] == []


def test_ignora_en_silencio_una_estacion_que_no_extiende(monkeypatch, entorno):
    ruta = _libro(entorno["dir"] / "pasada.xlsx", inicio=date(2025, 12, 1))
    _xm(monkeypatch, entorno, {"pasada.xlsx": ruta})
    m.vigilar_publicacion_xm(entorno["dir"])
    assert entorno["cargas"] == [] and entorno["avisos"] == []


def test_no_carga_un_archivo_invalido_y_avisa(monkeypatch, entorno):
    serie_mala = _libro(entorno["dir"] / "mala.xlsx", paso=-0.05)   # cae 5 pp por día
    _xm(monkeypatch, entorno, {"mala.xlsx": serie_mala})
    r = m.vigilar_publicacion_xm(entorno["dir"])
    # CRITICO y no WARNING: XM publicó una serie que no se puede cargar, así que
    # la Senda no se extiende por un fallo real y no por espera de la fuente.
    assert entorno["cargas"] == [] and r["rechazados"] and entorno["avisos"][0][0] == "CRITICO"


def test_archivo_ilegible_no_rompe_la_vigilancia(monkeypatch, entorno):
    def falla(*a, **k):
        raise ValueError("Descarga inválida")
    monkeypatch.setattr(m, "listar_archivos_xm", lambda: [{"anio": 2026, "nombre": "x.xlsx", "publicado": "2026-11-28"}])
    monkeypatch.setattr(m, "descargar_archivo_xm", falla)
    r = m.vigilar_publicacion_xm(entorno["dir"])
    # CRITICO: un archivo publicado que no se puede leer impide extender la Senda.
    assert r["rechazados"][0]["archivo"] == "x.xlsx" and entorno["avisos"][0][0] == "CRITICO"


def test_la_lectura_diaria_del_pdf_no_pisa_los_dias_oficiales():
    """Sin esta guarda, el cron de las 10:30 deshacía la carga del XLSX oficial (ON CONFLICT DO UPDATE incondicional)."""
    from pathlib import Path
    fuente = (Path(m.__file__).parent / "etl_senda_referencia.py").read_text(encoding="utf-8")
    assert "WHERE senda_referencia.fuente NOT LIKE 'XLSX oficial XM%%'" in fuente
