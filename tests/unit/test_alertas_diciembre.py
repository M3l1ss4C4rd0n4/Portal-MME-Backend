"""Alertas técnicas de diciembre 2026 (A–E): regresiones de la sesión del 12-dic.

Cada prueba fija una causa que ya produjo avisos repetidos en producción:

* B — la descarga escribía en `data/senda_xm/` sin crear ese directorio.
* B — el mismo archivo con el mismo error avisaba en cada corrida.
* A — «la serie termina» no distinguía «esperando a XM» de un fallo.
* C/D — la edad se medía desde las 00:00 de un dato que es una FECHA.
* E — un cambio en tests/ marcaba los servicios como atrasados (scripts/ sí cuenta: se importa en ejecución).
"""
import json
from datetime import date, datetime, timedelta
from unittest.mock import patch

import pytest

from etl import etl_senda_xm_oficial as senda


# ── B: directorio de descarga y antiduplicado ────────────────────────────

class TestDescargaYAntiduplicado:
    def test_descargar_crea_data_senda_xm_y_escribe(self, monkeypatch, tmp_path):
        """Antes se creaba data/ y se escribía en data/senda_xm/ (Errno 2)."""
        import infrastructure.xm.portalxm_client as pc

        async def falsa(_ruta):
            return b"PK\x03\x04datos"

        monkeypatch.setattr(pc, "descargar_fichero", falsa)
        destino = tmp_path / "data" / "senda_xm"
        assert not destino.exists()

        ruta = senda.descargar_archivo_xm(2026, "Supuestos.xlsx", destino)

        assert destino.is_dir()
        assert ruta.is_file() and ruta.read_bytes().startswith(b"PK")

    def test_mismo_archivo_y_error_no_avisa_dos_veces(self, monkeypatch):
        enviados = []
        vistas = set()
        monkeypatch.setattr(senda, "_ya_avisado", lambda h: h in vistas)
        monkeypatch.setattr(senda, "_recordar_aviso", vistas.add)
        monkeypatch.setattr(senda, "_enviar_tecnico", lambda t, s: enviados.append((s, t)))

        texto = "XM publicó «x.xlsx» pero no se pudo leer: Errno 2. No se cargó nada."
        senda.avisar(texto, "CRITICO")
        senda.avisar(texto, "CRITICO")
        assert len(enviados) == 1, "el mismo error no debe repetirse en cada corrida"

        senda.avisar(texto + " (otro error)", "CRITICO")
        assert len(enviados) == 2, "un error distinto sí debe avisar"

    def test_la_vigilancia_deja_el_rechazo_en_el_estado(self, monkeypatch, tmp_path):
        monkeypatch.setattr(senda, "leer_bd", lambda: {date(2026, 11, 30): 82.0})
        monkeypatch.setattr(senda, "listar_archivos_xm", lambda: [
            {"anio": 2026, "nombre": "Verano.xlsx", "publicado": "2026-12-01", "tamanio": 1},
        ])

        def falla(*_a, **_k):
            raise FileNotFoundError("no such file or directory")

        monkeypatch.setattr(senda, "descargar_archivo_xm", falla)
        avisos = []
        monkeypatch.setattr(senda, "avisar", lambda t, s: avisos.append((s, t)))

        resultado = senda.vigilar_publicacion_xm(tmp_path)
        estado = json.loads((tmp_path / senda.ESTADO_VIGILANCIA).read_text(encoding="utf-8"))

        assert resultado["rechazados"][0]["publicado"] == "2026-12-01"
        assert estado["rechazados"][0]["archivo"] == "Verano.xlsx"
        assert avisos and avisos[0][0] == "CRITICO"


# ── A: «esperando a XM» vs. fallo real ───────────────────────────────────

class _RelojFijo(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 11, 22, 10)


def _fin_senda():
    return datetime(2026, 11, 30)


def _cobertura(monkeypatch, tmp_path, ultima_carga=datetime(2026, 11, 23)):
    from domain.services import latidos_service as ls

    monkeypatch.setattr(ls, "datetime", _RelojFijo)
    monkeypatch.setattr(ls, "RAIZ", tmp_path)
    with patch.object(ls, "_consultar_marca", side_effect=[_fin_senda(), ultima_carga]):
        return ls.revisar_cobertura()[0]


def test_sin_publicacion_el_aviso_dice_que_espera_a_xm(monkeypatch, tmp_path):
    r = _cobertura(monkeypatch, tmp_path)
    assert r.ok is False
    assert r.esperando_fuente is True
    assert "sin publicación de XM que extienda la serie" in r.detalle
    assert "Verano 2026-27" in r.detalle
    assert "la cargará sola" in r.detalle


def test_archivo_nuevo_ilegible_vuelve_a_ser_un_fallo(monkeypatch, tmp_path):
    carpeta = tmp_path / "data" / "senda_xm"
    carpeta.mkdir(parents=True)
    (carpeta / senda.ESTADO_VIGILANCIA).write_text(json.dumps({
        "actualizado_en": "2026-12-11T19:40:00",
        "rechazados": [{"archivo": "Verano.xlsx", "publicado": "2026-12-01",
                        "motivo": "No existe la hoja «Senda_Embalse»"}],
    }), encoding="utf-8")

    r = _cobertura(monkeypatch, tmp_path)
    assert r.esperando_fuente is False
    assert "no se pudo leer/validar" in r.detalle
    assert "Verano.xlsx" in r.detalle


def test_un_archivo_viejo_ilegible_no_escala_la_alerta(monkeypatch, tmp_path):
    carpeta = tmp_path / "data" / "senda_xm"
    carpeta.mkdir(parents=True)
    (carpeta / senda.ESTADO_VIGILANCIA).write_text(json.dumps({
        "actualizado_en": "2026-12-11T19:40:00",
        "rechazados": [{"archivo": "Invierno_2026.xlsx", "publicado": "2026-04-28",
                        "motivo": "error de lectura"}],
    }), encoding="utf-8")

    r = _cobertura(monkeypatch, tmp_path)
    assert r.esperando_fuente is True


def test_nombre_de_la_estacion_siguiente():
    from domain.services.latidos_service import _nombre_estacion_siguiente as nombre
    assert nombre(date(2026, 11, 30)) == "Verano 2026-27"
    assert nombre(date(2026, 4, 30)) == "Invierno 2026"
    assert nombre(date(2026, 12, 31)) == "Verano 2026-27"


def test_los_dias_del_margen_son_de_calendario(monkeypatch, tmp_path):
    """A las 22:10, un fin a 15 días exactos no debe leerse como 14."""
    from domain.services import latidos_service as ls

    monkeypatch.setattr(ls, "datetime", _RelojFijo)
    monkeypatch.setattr(ls, "RAIZ", tmp_path)
    fin = datetime(2026, 12, 26)  # 15 días de calendario desde el 11-dic
    with patch.object(ls, "_consultar_marca",
                      side_effect=[fin, datetime(2026, 11, 23)]):
        r = ls.revisar_cobertura()[0]
    assert "quedan 15 días" in r.detalle


# ── C y D: la fecha es un día, no un instante ────────────────────────────

class TestRezagoDesdeFinDelDia:
    def test_cuenta_desde_el_final_del_dia_del_dato(self):
        from domain.services.latidos_service import Latido, _rezago_horas
        marca = datetime(2026, 12, 7)
        ahora = datetime(2026, 12, 11, 6, 10)
        con = Latido("x", "x", 96, desde_fin_dia=True)
        sin = Latido("x", "x", 96)
        assert _rezago_horas(marca, ahora, sin) == pytest.approx(102.17, abs=0.01)
        assert _rezago_horas(marca, ahora, con) == pytest.approx(78.17, abs=0.01)

    def test_los_dos_umbrales_quedan_parametrizados_y_con_fin_de_dia(self):
        from domain.services import latidos_service as ls
        latidos = {l.nombre: l for l, _ in ls.LATIDOS_TABLA}
        assert latidos["cu_daily"].desde_fin_dia
        assert latidos["cu_daily"].max_rezago_horas == ls.REZAGO_CU_HORAS
        assert latidos["losses_detailed"].desde_fin_dia
        assert latidos["losses_detailed"].max_rezago_horas == ls.REZAGO_LOSSES_HORAS


# ── E: tests/ no es código en ejecución; scripts/ sí (se importa desde Celery y el bot) ──────────────────────

class TestCodigoViejoSinFalsosPositivos:
    def test_tests_no_cuentan_pero_scripts_si(self):
        from domain.services.latidos_service import _es_python_ejecutable
        assert not _es_python_ejecutable("tests/unit/test_x.py")
        assert _es_python_ejecutable("scripts/alertas_energeticas.py")
        assert _es_python_ejecutable("scripts/ontologia/refresh_ontologia.py")
        assert not _es_python_ejecutable("./tests/unit/test_x.py")
        assert _es_python_ejecutable("domain/services/latidos_service.py")
        assert _es_python_ejecutable("etl/etl_senda_xm_oficial.py")

    def test_la_consulta_de_commits_excluye_los_directorios_no_ejecutables(self):
        import inspect
        from domain.services import latidos_service as ls
        fuente = inspect.getsource(ls.revisar_servicios)
        assert "DIRECTORIOS_NO_EJECUTABLES" in fuente
        assert "exclude" in fuente


# ── Cadencia del aviso que espera a un tercero ───────────────────────────

class TestCadenciaEsperandoFuente:
    def test_pasa_a_semanal_tras_siete_dias(self):
        from tasks import latidos_tasks as lt
        from domain.services.latidos_service import Latido, Resultado

        latido = Latido("cobertura_senda", "Senda", 1, critico=True)
        seis = Resultado(latido, 1, "x", False, esperando_fuente=True, esperando_fuente_dias=6)
        siete = Resultado(latido, 1, "x", False, esperando_fuente=True, esperando_fuente_dias=7)
        assert lt._ventana_horas(seis) == lt.HORAS_RECORDATORIO
        assert lt._ventana_horas(siete) == lt.HORAS_RECORDATORIO_SEMANAL

    def test_la_huella_distingue_esperar_de_un_fallo_real(self):
        """Si la Senda pasa de esperar a «XM publicó y no se pudo leer», debe avisar ya."""
        from tasks import latidos_tasks as lt
        from domain.services.latidos_service import Latido, Resultado

        latido = Latido("cobertura_senda", "Senda", 1, critico=True)
        espera = Resultado(latido, 1, "x", False, esperando_fuente=True)
        fallo = Resultado(latido, 1, "y", False, esperando_fuente=False)
        assert lt._huella([espera]) != lt._huella([fallo])

    def test_el_mensaje_omite_lo_ya_avisado_pero_lo_nombra(self):
        from domain.services.latidos_service import Latido, Resultado, construir_mensaje

        senda_lat = Resultado(Latido("cobertura_senda", "Margen de la Senda", 1, True),
                              1, "esperando a XM", False, esperando_fuente=True)
        servicio = Resultado(Latido("servicio_x", "Servicio X", 0), 1, "código viejo", False)

        msg = construir_mensaje([senda_lat, servicio], {"cobertura_senda"})
        assert "Servicio X" in msg
        principal, pie = msg.split("_Ya avisados", 1)
        assert "Margen de la Senda" not in principal
        assert "Margen de la Senda" in pie

    def test_si_todo_lo_rojo_ya_se_aviso_no_hay_mensaje(self):
        from domain.services.latidos_service import Latido, Resultado, construir_mensaje
        r = Resultado(Latido("cobertura_senda", "Senda", 1, True), 1, "x", False,
                      esperando_fuente=True)
        assert construir_mensaje([r], {"cobertura_senda"}) is None

    def test_la_senda_ya_avisada_no_se_pega_a_los_demas_avisos(self, monkeypatch):
        """Un cambio en otro chequeo no debe volver a mandar la Senda."""
        import domain.services.latidos_service as ls
        import domain.services.notification_service as ns
        from domain.services.latidos_service import Latido, Resultado
        from tasks import latidos_tasks as lt

        senda_lat = Resultado(Latido("cobertura_senda", "Margen de la Senda", 1, True),
                              1, "esperando a XM", False, esperando_fuente=True,
                              esperando_fuente_dias=12)
        servicio = Resultado(Latido("servicio_x", "Servicio X", 0), 1, "código viejo", False)

        monkeypatch.setattr(ls, "revisar_todo", lambda: [senda_lat, servicio])
        monkeypatch.setattr(lt, "_registrar_lineage", lambda *a, **k: None)
        monkeypatch.setattr(lt, "_ya_avisado_latido", lambda n: n == "cobertura_senda")
        monkeypatch.setattr(lt, "_misma_situacion", lambda h: False)
        monkeypatch.setattr(lt, "_recordar_situacion", lambda h: None)
        monkeypatch.setattr(lt, "_recordar_aviso_latido", lambda n, h: None)
        enviado = {}
        monkeypatch.setattr(ns, "broadcast_alert",
                            lambda texto, **kw: enviado.update(texto=texto, **kw))

        r = lt.revisar_latidos.run(notificar=True)

        assert r["notificado"] is True
        principal = enviado["texto"].split("_Ya avisados")[0]
        assert "Servicio X" in principal
        assert "Margen de la Senda" not in principal
        assert "Margen de la Senda" in enviado["texto"]
