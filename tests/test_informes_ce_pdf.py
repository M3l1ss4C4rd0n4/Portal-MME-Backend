"""Pruebas de los informes PDF de los 4 tableros de Comunidades Energéticas.

Cubren la lógica pura de agrupación/subtotales y el armado de HTML de los
builders con respuestas mínimas inyectadas (sin red, sin base de datos).
"""
import asyncio

from domain.services import portal_report_service as prs


# ── Lógica pura ──────────────────────────────────────────────────────────────

def test_group_by_ejecutor_sorted_conserva_orden_y_ordena_por_tamano():
    rows = [
        {"ejecutor": "A", "municipio": "m1"},
        {"ejecutor": "B", "municipio": "m2"},
        {"ejecutor": "A", "municipio": "m3"},
        {"ejecutor": "B", "municipio": "m4"},
        {"ejecutor": "B", "municipio": "m5"},
        {"ejecutor": "", "municipio": "m6"},
    ]

    grupos = prs._group_by_ejecutor_sorted(rows)

    assert [g["ejecutor"] for g in grupos] == ["B", "A", "Sin ejecutor"]
    assert [len(g["rows"]) for g in grupos] == [3, 2, 1]
    assert grupos[0]["rows"][0]["municipio"] == "m2"


def test_aggregate_ratios_subtotales_suman_el_total():
    filas = [
        {"ejecutor": "A", "proyectado": 100, "obrasCiviles": 40,
         "instalacionesInternas": 30, "usuariosEnergizados": 10},
        {"ejecutor": "A", "proyectado": 50, "obrasCiviles": 20,
         "instalacionesInternas": 10, "usuariosEnergizados": 5},
        {"ejecutor": "B", "proyectado": 25, "obrasCiviles": 5,
         "instalacionesInternas": 5, "usuariosEnergizados": 2},
    ]

    grupos = prs._group_by_ejecutor_sorted(filas)
    subtotales = [prs._aggregate_ratios(g["rows"]) for g in grupos]
    total = prs._aggregate_ratios(filas)

    assert sum(s["sumProyectado"] for s in subtotales) == total["sumProyectado"] == 175
    assert sum(s["sumObrasCiviles"] for s in subtotales) == total["sumObrasCiviles"] == 65
    assert sum(s["sumInstalacionesInternas"] for s in subtotales) == 45
    assert sum(s["sumUsuariosEnergizados"] for s in subtotales) == 17
    assert sum(s["count"] for s in subtotales) == total["count"] == 3


def test_aggregate_contratos_promedia_avances_y_suma_dineros():
    filas = [
        {"avanceGeneral": 10, "avanceFinanciero": 20, "avanceFisico": 0,
         "pagosRealizados": 1, "totalDesembolsos": 4, "valor": 100,
         "usuarios": 10, "potenciaMwp": 1.5},
        {"avanceGeneral": 30, "avanceFinanciero": 40, "avanceFisico": 10,
         "pagosRealizados": 2, "totalDesembolsos": 4, "valor": 300,
         "usuarios": 30, "potenciaMwp": 2.5},
    ]

    agg = prs._aggregate_contratos(filas)

    assert agg["count"] == 2
    assert agg["avgDocumental"] == 20
    assert agg["avgFinanciero"] == 30
    assert agg["avgFisico"] == 5
    assert agg["sumValor"] == 400
    assert agg["sumPagosReal"] == 3
    assert agg["sumPagosTotal"] == 8
    assert agg["sumPotenciaMwp"] == 4


def test_fmt_compacto_quita_ceros_sobrantes():
    assert prs._fmt_compacto(678.60458, 2) == "678,6"
    assert prs._fmt_compacto(500.0, 2) == "500"
    assert prs._fmt_compacto(46840.1, 2) == "46.840,1"
    assert prs._fmt_compacto(37.057, 3) == "37,057"


def test_fmt_iso_co_pasa_utc_a_hora_colombia():
    assert prs._fmt_iso_co("2026-12-05T11:54:36.000Z") == "05/12/2026, 06:54"
    assert prs._fmt_iso_co("") == ""
    assert prs._fmt_iso_co("27/11/2026, 10:05") == "27/11/2026, 10:05"


def test_top_with_otros_agrega_la_cola():
    rows = [{"estado": f"e{i}", "count": i, "capacidad": 1, "inversion": 2} for i in range(1, 9)]

    top = prs._top_with_otros(rows, "estado", 6)

    assert len(top) == 7
    assert top[-1]["estado"] == "Otros"
    assert top[-1]["count"] == 1 + 2


# ── Builders ─────────────────────────────────────────────────────────────────

def _aplicar_mocks(monkeypatch, fetch_map, nextjs_map=None):
    async def fake_fetch(path, params=None):
        return fetch_map[path]

    async def fake_nextjs(path, params=None):
        return (nextjs_map or {}).get(path, {})

    monkeypatch.setattr(prs, "_fetch", fake_fetch)
    monkeypatch.setattr(prs, "_fetch_nextjs", fake_nextjs)


def _contratos_fixture():
    filas = [
        {"ejecutor": "ENAM", "departamento": "Amazonas", "municipio": "Amazonas",
         "proyectado": 0, "obrasCiviles": 0, "instalacionesInternas": 0,
         "usuariosEnergizados": 0},
        {"ejecutor": "GENSA", "departamento": "Caquetá", "municipio": "Cartagena del Chairá",
         "proyectado": 755, "obrasCiviles": 247, "instalacionesInternas": 247,
         "usuariosEnergizados": 77},
    ]
    return {
        "ultima_actualizacion": "27/11/2026, 10:05",
        "nContratos": 18, "avanceGeneral": 16.1, "avanceFinanciero": 51.4,
        "avanceFisico": 49.1, "pagosRealizados": 18, "pagosPosibles": 72,
        "pctPagosRealizados": 25, "usuariosTotal": 29911, "cesTotal": 2297,
        "valorTotal": 968268668130, "potenciaMwpTotal": 37.06,
        "desembolsos": [{"numero": 1, "actNecesarias": 108, "actCompletas": 108,
                         "pctCompletado": 100, "proyectosPagados": 18}],
        "proyectos": [{
            "nombre": "01 - Nuquí", "ejecutor": "DISPAC", "departamento": "Chocó",
            "municipio": "Nuquí", "avanceGeneral": 19, "avanceFisico": 22.9,
            "avanceFinanciero": 50, "totalDesembolsos": 4, "pagosRealizados": 1,
            "valor": 79316865070, "usuarios": 2036, "potenciaMwp": 4,
        }],
        "ratiosConsolidados": {
            "kpis": {"departamentos": 2, "municipios": 2, "proyectado": 755,
                     "obrasCiviles": 247, "instalacionesInternas": 247,
                     "usuariosEnergizados": 77},
            "filas": filas,
        },
    }


def test_contratos_or_incluye_ratios_consolidados_y_diez_columnas(monkeypatch):
    _aplicar_mocks(monkeypatch, {"/v1/contratos-or/dashboard": _contratos_fixture()})

    html = asyncio.run(prs._build_contratos_or())

    assert "RATIOS CONSOLIDADOS" in html
    assert "Subtotal — GENSA" in html
    assert "TOTAL GENERAL" in html
    assert "Amazonas" in html and "Cartagena del Chairá" in html
    assert "Potencia" in html and "Usuarios Energizados" in html
    assert "Avance Documental" in html
    assert "Elaboró: Melissa Cardona Navarro" in html
    assert 'class="pdf-ce"' in html


def test_colombia_solar_formatea_la_fecha_de_datos(monkeypatch):
    kpis = {"data": {
        "planeado_usuarios": "34113.0", "ejecutado_usuarios": "536.0",
        "kwp_planeado": "46840.1", "kwp_ejecutado": "678.6",
        "eficiencia_pct": "4.37", "ultima_actualizacion": "2026-12-05T11:54:36.000Z",
    }}
    _aplicar_mocks(
        monkeypatch,
        {},
        {
            "/api/kpis": kpis,
            "/api/chart-mensual": {"data": []},
            "/api/eficiencia-programa": {"data": []},
            "/api/tabla": {"data": [], "totals": None},
            "/api/tabla-or-inicial": {"data": [], "totals": None},
        },
    )

    html = asyncio.run(prs._build_colombia_solar())

    assert "Datos: 05/12/2026, 06:54" in html
    assert "DETALLE POR PROGRAMA" not in html
    assert "Avance Usuarios" not in html


def test_comunidades_solo_muestra_municipios_con_departamento(monkeypatch):
    data = {
        "implementadas": 2, "inversionEstimada": 100, "capacidadKwp": 20.5,
        "usuariosEquiv": 3, "beneficiariosEquiv": 4,
        "avgCapacidad": 10.25, "avgUsuarios": 1.5, "avgBeneficiarios": 2,
        "avgInversion": 50, "porEstado": [], "porTipoCE": [], "porFuenteEnergia": [],
        "porDepartamento": [{"departamento": "Cauca", "count": 2, "capacidad": 20.5,
                             "inversion": 100}],
        "porMunicipio": {"CAUCA": [{"municipio": "Popayán", "count": 2,
                                    "capacidad": 20.5, "inversion": 100}]},
        "statsFechas": {}, "puntos": [], "ultima_actualizacion": "01/12/2026, 08:00",
    }
    _aplicar_mocks(monkeypatch, {"/v1/comunidades/mapa": data})

    html = asyncio.run(prs._build_comunidades(params={"departamento": "CAUCA"}))

    assert "DETALLE POR MUNICIPIO — Cauca" in html
    assert "Popayán" in html
    assert "DETALLE POR DEPARTAMENTO" not in html


def test_fenoge_capacidad_redondeada_y_municipios_solo_con_departamento(monkeypatch):
    mapa = {
        "ultima_actualizacion": "16/06/2026, 09:36", "totalCes": 2,
        "totalKwp": 1234.56, "avgKwp": 617.28, "totalBenef": 10, "avgBenef": 5,
        "totalInversion": 1000, "avgInversion": 500,
        "porDepartamento": [], "deptAvgs": {},
        "detalleFase": [
            {"departamento": "Cauca", "departamentoGeo": "CAUCA", "fase": "1_0",
             "faseLabel": "Fenoge 1.0", "count": 2, "capacidad": 1234.56, "inversion": 1000},
        ],
        "puntos": [],
        "porMunicipio": {"CAUCA": [{"municipio": "Popayán", "count": 2,
                                    "capacidad": 1234.56, "inversion": 1000}]},
    }
    _aplicar_mocks(
        monkeypatch,
        {"/v1/fenoge/mapa": mapa, "/v1/fenoge/seguimiento": {"data": []}},
    )

    html = asyncio.run(prs._build_fenoge(params={"departamento": "CAUCA"}))

    assert "1.235" in html  # capacidad redondeada, no 1.234,6
    assert "DETALLE POR MUNICIPIO — Cauca" in html
    assert "Contratos" not in html.split("SEGUIMIENTO")[0]
