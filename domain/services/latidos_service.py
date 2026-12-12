"""
Latidos del sistema — detecta lo que deja de producir.

Este módulo existe por una lista concreta de fallas que duraron meses sin que
nadie las notara:

  * Isolation Forest / PNT: 5,5 meses con la tabla `anomalies` congelada,
    mientras el cron corría cada 6 horas y el log decía "✅".
  * ETL de ArcGIS: meses fallando con ModuleNotFoundError en cada corrida.
  * Bucle de redirecciones del Portal Energético: 29 días, con cuatro
    monitoreos que aceptaban un 301 como "el sitio responde".
  * El Dash del tablero: desde el 2026-09-30 sirviendo código viejo, 12
    commits atrás, porque su reinicio pide contraseña de sudo.
  * ETL de la senda CREG: 68 días fallando a diario por un regex roto.

Todas compartían la misma firma: **el proceso corre, el log crece, y la tabla
no**. Ninguna produjo un error que alguien pudiera ver. 30 de las 35 entradas
del crontab terminan en `>> log 2>&1`, no hay MAILTO, y 26 scripts ETL salen
con código 0 pase lo que pase.

Un latido no pregunta "¿el proceso está vivo?" sino "¿esto sigue produciendo?".
"""

from __future__ import annotations

import json
import logging
import subprocess
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable, List, Optional

logger = logging.getLogger(__name__)

RAIZ = Path(__file__).resolve().parent.parent.parent

# C y D (dic-2026): la columna `fecha` de estas tablas es un DÍA, no un instante.
# Medir la edad desde las 00:00 de ese día le suma hasta 24 h que el dato no
# tuvo de retraso; con umbrales en el borde exacto eso basta para que el latido
# de las 06:10 marque rojo con el dato al día. Se mide desde el FINAL del día
# del dato, y los umbrales se fijaron con el rezago real medido sobre las
# últimas 60 fechas (herramienta rezago_latidos.py, corrida del 2026-12-12).
REZAGO_CU_HORAS = 120       # peor caso medido 102 h (D-4 a las 06:10) + 18 h de margen
REZAGO_LOSSES_HORAS = 144   # peor caso medido 126 h (D-5) + 18 h de margen


@dataclass
class Latido:
    """Una cosa que debería estar produciendo, y cada cuánto."""
    nombre: str
    que_vigila: str
    max_rezago_horas: float
    critico: bool = False
    desde_fin_dia: bool = False  # `marca` es una fecha sin hora: cuenta desde el final de ese día


@dataclass
class Resultado:
    latido: Latido
    rezago_horas: Optional[float]
    detalle: str
    ok: bool
    marca: Optional[datetime] = None
    # La serie está agotada pero la fuente (XM) todavía no publica lo que la
    # extiende: no es una falla del portal. Se usa para la cadencia del aviso.
    esperando_fuente: bool = False
    esperando_fuente_dias: int = 0


# ── Tablas que deben seguir creciendo ────────────────────────────────────
# El rezago esperado sale del ritmo real de cada fuente, no de un número
# redondo. Donde XM publica con retraso, el margen lo contempla.
LATIDOS_TABLA = [
    # OJO: se vigila que el ETL CORRA Y EVALÚE, no que la tabla crezca.
    # `anomalies` solo recibe filas cuando hay anomalías materiales, así que
    # una tabla sin novedades es el estado normal y sano. Medir su frescura
    # daría una alarma permanente. La señal correcta es el registro de linaje
    # del propio ETL: si deja de escribirlo, es que dejó de correr o de poder
    # evaluar — que es lo que pasó durante 5,5 meses.
    (Latido('etl_anomalias_pnt', 'Corridas del ETL de anomalías PNT', 12, critico=True),
     "SELECT MAX(finalizado_en) FROM ontologia.etl_lineage "
     "WHERE pipeline = 'anomalies_pnt' AND estado = 'exito'"),
    (Latido('alertas_historial', 'Motor de alertas (Celery Beat cada 30 min)', 3, critico=True),
     "SELECT MAX(fecha_generacion) FROM sector_energetico.alertas_historial"),
    (Latido('metrics_xm', 'ETL de métricas de XM', 12, critico=True),
     "SELECT MAX(fecha_actualizacion) FROM sector_energetico.metrics"),
    (Latido('predictions', 'Reentrenamiento de predicciones (cada 3 días)', 96),
     "SELECT MAX(fecha_generacion) FROM sector_energetico.predictions"),
    (Latido('predictions_quality', 'Monitor ex-post de predicciones (diario 22:00)', 30),
     "SELECT MAX(fecha_evaluacion) FROM sector_energetico.predictions_quality_history"),
    # 6 días: depende de DemaReal, que medimos completo recién en D-5 (XM la
    # publica parcial hasta 4 días). Un umbral más corto daría rojo permanente
    # por un retraso que es de la fuente, no del sistema. Se cuenta desde el
    # final del día del dato (ver REZAGO_LOSSES_HORAS).
    (Latido('losses_detailed', 'Cálculo de pérdidas no técnicas', REZAGO_LOSSES_HORAS,
            desde_fin_dia=True),
     "SELECT MAX(fecha)::timestamp FROM sector_energetico.losses_detailed"),
    # OJO: no se usa `actualizado_en`. La tarea semanal re-inserta 3 valores
    # semilla de 2024 y eso mantiene esa columna fresca, enmascarando que la
    # ingesta real del PDF lleva 68 días fallando. La señal honesta es la
    # fecha de PUBLICACIÓN de la curva vigente.
    (Latido('senda_referencia', 'Publicación vigente de la Senda CREG', 24 * 120, critico=True),
     "SELECT MAX(fecha_publicacion)::timestamp FROM sector_energetico.senda_referencia"),
    # La fuente entrega el día D con 3–4 días de rezago y el CU se recalcula a
    # las 10:00; a las 06:10 el último dato es D-3 o D-4. Contando desde el
    # final del día del dato, la edad en el peor latido queda en 102 h, así que
    # el umbral es 120 h: 18 h de margen, y sigue marcando rojo si la fuente se
    # detiene de verdad (ver REZAGO_CU_HORAS).
    (Latido('cu_daily', 'Costo Unitario diario', REZAGO_CU_HORAS, desde_fin_dia=True),
     "SELECT MAX(fecha)::timestamp FROM sector_energetico.cu_daily"),
    (Latido('etl_lineage', 'Pipeline de ontología', 24),
     "SELECT MAX(iniciado_en) FROM ontologia.etl_lineage"),
]

# ── Logs que un cron vivo debería estar tocando ──────────────────────────
# Un cron muerto deja de escribir su log: es un latido gratis que nadie leía.
LATIDOS_LOG = [
    (Latido('etl_xm_log', 'Log del ETL de XM', 12), 'logs/etl_postgresql_cron.log'),
    (Latido('anomalies_pnt_log', 'Log del ETL de anomalías PNT', 12), 'logs/etl/anomalies_pnt_cron.log'),
    (Latido('senda_log', 'Log del ETL de la senda CREG', 36), 'logs/etl/senda_referencia_pdf_cron.log'),
    # La vigilancia de la Senda oficial en XM corre 3 veces al día y deja este
    # archivo en cada corrida. Sin este latido, si la tarea muere, el margen de
    # la Senda diría «esperando a XM» para siempre aunque nadie esté vigilando.
    (Latido('senda_xm_watcher', 'Vigilancia de la Senda oficial en XM', 24),
     'data/senda_xm/.estado_vigilancia.json'),
    (Latido('quality_log', 'Log del monitor de predicciones', 30), 'logs/etl/quality_monitor.log'),
    # OJO: para los watchers NO se mira el log, se mira el archivo de estado.
    # El log se escribe cada 5 minutos aunque el watcher esté bloqueado (una
    # línea de "otra instancia ya está corriendo"), así que su mtime siempre
    # parece fresco. El estado solo se toca cuando una verificación REAL corre.
    # Con esta distinción se habrían visto los 59 días que el watcher de
    # informes estuvo colgado reteniendo su candado.
    (Latido('watcher_informes_xm', 'Verificaciones reales del watcher de informes XM',
            6, critico=True), 'etl/.informes_diarios_watcher_state.json'),
    (Latido('watcher_sharepoint', 'Verificaciones reales del watcher de SharePoint',
            12), 'etl/.sp_watcher_verificacion'),
    # Informe Semanal de Dirección de Energía: sale los viernes a las 8:00 y es
    # el único envío de cadencia semanal, así que un viernes en blanco tardaría
    # otros siete días en notarse. 192 h = una semana y un día de margen.
    # Se mira la constancia de ENVÍO, no el PDF: generarlo y no mandarlo a
    # nadie es justo el fallo que hay que ver.
    (Latido('informe_semanal_de', 'Envío del Informe Semanal de Dirección de Energía',
            192, critico=True), 'data/informes_direccion_energia/.ultimo_envio.json'),
]

# ── Servicios que deben correr el código desplegado ──────────────────────
SERVICIOS_VIGILADOS = [
    'portal-api', 'dashboard-mme', 'celery-beat', 'celery-worker',
    'telegram-polling', 'whatsapp-bot',
]

# E (dic-2026): un cambio en tests/ no lo carga ningún servicio. OJO: scripts/ SÍ se importa en ejecución
# (tasks.ontologia_tasks y tasks.anomaly_tasks importan scripts.ontologia / scripts.alertas_energeticas; whatsapp_bot también), por eso NO se excluye. Antes
# cualquier .py versionado contaba como «código nuevo» y marcaba los 6 servicios
# como atrasados; se excluyen los directorios que no se importan en ejecución.
# Ante la duda, avisar: lo que no esté aquí sigue contando.
DIRECTORIOS_NO_EJECUTABLES = ('tests/', 'experiments/', 'ejemplos/', 'docs/')


def _es_python_ejecutable(rel: str) -> bool:
    """¿Este .py puede acabar cargado por un servicio en ejecución?"""
    rel = rel.replace('\\', '/')
    if rel.startswith('./'):
        rel = rel[2:]
    return not any(rel.startswith(d) for d in DIRECTORIOS_NO_EJECUTABLES)


def _consultar_marca(sql: str) -> Optional[datetime]:
    from infrastructure.database.manager import db_manager
    df = db_manager.query_df(sql)
    if df is None or df.empty:
        return None
    valor = df.iloc[0, 0]
    if valor is None:
        return None
    marca = valor if isinstance(valor, datetime) else datetime.fromisoformat(str(valor))
    # Algunas columnas vienen con zona horaria y otras no; se normaliza a naive
    # local para poder restarlas entre sí sin que estalle la comparación.
    return marca.replace(tzinfo=None) if marca.tzinfo is not None else marca


def _rezago_horas(marca: datetime, ahora: datetime, latido: Latido) -> float:
    """Horas transcurridas desde la marca, contando desde el final del día si el
    latido vigila una columna `fecha` (sin hora)."""
    referencia = marca
    if latido.desde_fin_dia and marca.hour == 0 and marca.minute == 0 and marca.second == 0:
        referencia = marca + timedelta(days=1)
    return max(0.0, (ahora - referencia).total_seconds() / 3600)


def revisar_tablas() -> List[Resultado]:
    """¿Cada tabla crítica sigue recibiendo filas?"""
    out = []
    ahora = datetime.now()
    for latido, sql in LATIDOS_TABLA:
        try:
            marca = _consultar_marca(sql)
        except Exception as e:
            out.append(Resultado(latido, None, f"no se pudo consultar: {e}", False))
            continue
        if marca is None:
            out.append(Resultado(latido, None, "la tabla está vacía", False))
            continue
        rezago = _rezago_horas(marca, ahora, latido)
        ok = rezago <= latido.max_rezago_horas
        out.append(Resultado(
            latido, round(rezago, 1),
            f"último dato {marca:%Y-%m-%d %H:%M} ({rezago/24:.1f} días)",
            ok, marca,
        ))
    return out


def revisar_logs() -> List[Resultado]:
    """¿Cada cron sigue escribiendo? Un cron muerto deja de tocar su log."""
    out = []
    ahora = datetime.now()
    for latido, ruta_rel in LATIDOS_LOG:
        ruta = RAIZ / ruta_rel
        if not ruta.exists():
            out.append(Resultado(latido, None, f"no existe {ruta_rel}", False))
            continue
        marca = datetime.fromtimestamp(ruta.stat().st_mtime)
        rezago = (ahora - marca).total_seconds() / 3600
        ok = rezago <= latido.max_rezago_horas
        out.append(Resultado(
            latido, round(rezago, 1),
            f"última escritura {marca:%Y-%m-%d %H:%M}", ok, marca,
        ))
    return out


def _commit_desplegado() -> Optional[str]:
    try:
        r = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=RAIZ,
                           capture_output=True, text=True, timeout=10)
        return r.stdout.strip()[:8] if r.returncode == 0 else None
    except Exception:
        return None


def _codigo_modificado_despues(arranque: datetime) -> bool:
    """¿Algún .py versionado cambió en disco DESPUÉS de que arrancó el servicio?

    Comparar solo contra la fecha del commit da una falsa alarma cuando el servicio se reinicia ANTES de
    registrar el commit (pasó el 20-nov: cargó exactamente el código que se commiteó una hora después).
    Lo que importa es si el código en disco es posterior al arranque. Si no se puede comprobar, se mantiene
    el aviso: ante la duda, avisar.
    """
    try:
        r = subprocess.run(['git', 'ls-files', '*.py'], cwd=RAIZ, capture_output=True, text=True, timeout=10)
        if r.returncode != 0:
            return True
        for rel in r.stdout.splitlines():
            if not _es_python_ejecutable(rel):
                continue
            ruta = RAIZ / rel
            if ruta.is_file() and datetime.fromtimestamp(ruta.stat().st_mtime) > arranque:
                return True
        return False
    except Exception:
        return True


def revisar_servicios() -> List[Resultado]:
    """
    ¿Cada servicio arrancó DESPUÉS del último commit que lo afecta?

    Un servicio sano y un servicio sirviendo código de hace 12 commits se ven
    exactamente igual en `systemctl status`: ambos dicen "active".
    """
    out = []
    ahora = datetime.now()
    try:
        # Último commit que tocó CÓDIGO, no simplemente HEAD: un merge sin
        # cambios o un commit de documentación no deja obsoleto a nadie, y
        # compararse contra ellos produce falsos positivos que enseñan a
        # ignorar el aviso — que es como mueren los monitoreos. Se excluyen los
        # mismos directorios que no se importan en ejecución (E, dic-2026).
        rutas_excluidas = [f':(exclude){d}**' for d in DIRECTORIOS_NO_EJECUTABLES]
        r = subprocess.run(
            ['git', 'log', '-1', '--no-merges', '--format=%cI', '--', '*.py', *rutas_excluidas],
            cwd=RAIZ, capture_output=True, text=True, timeout=10,
        )
        if r.returncode != 0 or not r.stdout.strip():
            raise RuntimeError(r.stderr.strip() or 'sin commits de código')
        fecha_commit = datetime.fromisoformat(r.stdout.strip()).replace(tzinfo=None)
    except Exception as e:
        return [Resultado(
            Latido('codigo_desplegado', 'Versión de código en ejecución', 0, critico=True),
            None, f"no se pudo leer git: {e}", False,
        )]

    for servicio in SERVICIOS_VIGILADOS:
        latido = Latido(f'servicio_{servicio}', f'Código en ejecución de {servicio}', 0)
        try:
            r = subprocess.run(
                ['systemctl', 'show', f'{servicio}.service', '-p',
                 'ActiveEnterTimestamp', '--value'],
                capture_output=True, text=True, timeout=10,
            )
            crudo = r.stdout.strip()
            if not crudo:
                out.append(Resultado(latido, None, "sin dato de arranque", True))
                continue
            arranque = datetime.strptime(crudo.rsplit(' ', 1)[0], '%a %Y-%m-%d %H:%M:%S')
        except Exception as e:
            out.append(Resultado(latido, None, f"no se pudo consultar: {e}", True))
            continue

        atrasado = arranque < fecha_commit and _codigo_modificado_despues(arranque)
        dias = (ahora - arranque).days
        out.append(Resultado(
            latido,
            round((fecha_commit - arranque).total_seconds() / 3600, 1) if atrasado else 0.0,
            (f"arrancó {arranque:%Y-%m-%d %H:%M} ({dias}d), ANTERIOR al último "
             f"commit {_commit_desplegado()} — corre código viejo"
             if atrasado else f"al día (arrancó {arranque:%Y-%m-%d %H:%M})"),
            not atrasado, arranque,
        ))
    return out


# ── Series que se agotan hacia adelante ──────────────────────────────────
# Distinto de la frescura: aquí el riesgo es que la curva TERMINE. Cuando eso
# pasa, `obtener_senda_para_fecha` devuelve el último valor disponible para
# siempre, sin error ni warning, y la clasificación regulatoria del Índice NE
# se congela sin que nadie lo note.
COBERTURA_MINIMA_DIAS = 45

LATIDOS_COBERTURA = [
    (Latido('cobertura_senda', 'Margen restante de la Senda CREG',
            COBERTURA_MINIMA_DIAS * 24, critico=True),
     "SELECT MAX(fecha)::timestamp FROM sector_energetico.senda_referencia"),
]


def _nombre_estacion_siguiente(fin: date) -> str:
    """Nombre de la estación que debería publicarse después de la última fecha cargada."""
    inicio = fin + timedelta(days=1)
    if inicio.month == 12:
        return f"Verano {inicio.year}-{(inicio.year + 1) % 100:02d}"
    if inicio.month <= 4:
        return f"Verano {inicio.year - 1}-{inicio.year % 100:02d}"
    return f"Invierno {inicio.year}"


def _rechazo_vigilancia_senda(ultima_carga: Optional[datetime]) -> Optional[dict]:
    """Último archivo de XM que la vigilancia no pudo leer o validar, si es NUEVO.

    Solo cuenta si se publicó después de la última carga oficial: un archivo
    viejo ilegible no impide que la serie se extienda y no debe escalar el aviso.
    """
    ruta = RAIZ / 'data' / 'senda_xm' / '.estado_vigilancia.json'
    try:
        if not ruta.is_file():
            return None
        edad_h = (datetime.now() - datetime.fromtimestamp(ruta.stat().st_mtime)).total_seconds() / 3600
        if edad_h > 48:  # la vigilancia corre 3 veces al día; 48 h = 6 corridas perdidas
            return None
        estado = json.loads(ruta.read_text(encoding='utf-8'))
    except Exception as e:
        logger.warning("[LATIDOS] No se pudo leer el estado de la vigilancia de la Senda: %s", e)
        return None
    for rechazo in estado.get('rechazados') or []:
        publicado = rechazo.get('publicado')
        try:
            fecha_pub = date.fromisoformat(str(publicado)[:10])
        except (TypeError, ValueError):
            continue
        if ultima_carga is None or fecha_pub > ultima_carga.date():
            return rechazo
    return None


def revisar_cobertura() -> List[Resultado]:
    """¿Cuánto futuro le queda a las series que se publican por adelantado?"""
    out = []
    hoy = datetime.now()
    for latido, sql in LATIDOS_COBERTURA:
        try:
            fin = _consultar_marca(sql)
        except Exception as e:
            out.append(Resultado(latido, None, f"no se pudo consultar: {e}", False))
            continue
        if fin is None:
            out.append(Resultado(latido, None, "sin datos", False))
            continue
        # Días de calendario, no fracción de 24 h: a las 22:10 un fin de serie a
        # 45 días exactos no debe leerse como 44 por haber pasado la tarde.
        dias = (fin.date() - hoy.date()).days
        ok = dias >= COBERTURA_MINIMA_DIAS
        detalle = (f"la serie termina el {fin:%Y-%m-%d}: quedan {dias} días. "
                   f"Al agotarse, el valor se congela en silencio.")
        esperando = False
        esperando_dias = 0
        if not ok:
            try:
                ultima_carga = _consultar_marca(
                    "SELECT MAX(fecha_publicacion)::timestamp FROM sector_energetico.senda_referencia")
            except Exception:
                ultima_carga = None
            rechazo = _rechazo_vigilancia_senda(ultima_carga)
            if rechazo:
                detalle = (
                    f"la serie termina el {fin:%Y-%m-%d}: quedan {dias} días. XM publicó "
                    f"«{rechazo.get('archivo')}» (publicado {rechazo.get('publicado') or 's/f'}) "
                    f"y no se pudo leer/validar: {rechazo.get('motivo', '')}. No se cargó nada."
                )
            else:
                esperando = True
                esperando_dias = max(0, -dias)
                detalle = (
                    f"sin publicación de XM que extienda la serie desde el {fin:%Y-%m-%d}: "
                    f"quedan {dias} días. Todavía no aparece la Senda {_nombre_estacion_siguiente(fin.date())}; "
                    f"el sistema vigila el repositorio de XM y la cargará sola. "
                    f"Al agotarse, el valor se congela en silencio."
                )
        out.append(Resultado(
            latido, round(-dias * 24.0, 1), detalle, ok, fin,
            esperando_fuente=esperando, esperando_fuente_dias=esperando_dias,
        ))
    return out


def revisar_todo() -> List[Resultado]:
    return (revisar_tablas() + revisar_cobertura()
            + revisar_logs() + revisar_servicios())


def construir_mensaje(resultados: List[Resultado], omitir: Optional[set] = None) -> Optional[str]:
    """Mensaje para Telegram/correo. None si todo está sano (o todo lo rojo ya se avisó).

    `omitir`: nombres de latidos que siguen en rojo pero ya se avisaron dentro de
    su ventana (p. ej. la Senda esperando a XM). Se dejan fuera del mensaje, pero
    se nombran al pie para que el estado siga siendo honesto.
    """
    omitir = omitir or set()
    todos_fallos = [r for r in resultados if not r.ok]
    fallos = [r for r in todos_fallos if r.latido.nombre not in omitir]
    omitidos = [r for r in todos_fallos if r.latido.nombre in omitir]
    if not fallos:
        return None

    criticos = [r for r in fallos if r.latido.critico]
    lineas = [
        "🫀 *Latidos del sistema* — algo dejó de producir",
        "",
        f"{len(fallos)} de {len(resultados)} chequeos en rojo"
        + (f", {len(criticos)} crítico(s)" if criticos else "")
        + (f" (+{len(omitidos)} ya avisado(s))" if omitidos else "") + ":",
        "",
    ]
    for r in sorted(fallos, key=lambda x: (not x.latido.critico, x.latido.nombre)):
        marca = "🔴" if r.latido.critico else "🟠"
        lineas.append(f"{marca} *{r.latido.que_vigila}*")
        lineas.append(f"   {r.detalle}")
    if omitidos:
        nombres = ', '.join(sorted(r.latido.que_vigila for r in omitidos))
        lineas += ["", f"_Ya avisados en su ventana (siguen en rojo): {nombres}_"]
    lineas += [
        "",
        "_Un proceso que corre y no produce se ve igual que uno sano en el log._",
        "_Portal Energético — Ministerio de Minas y Energía_",
    ]
    return "\n".join(lineas)
