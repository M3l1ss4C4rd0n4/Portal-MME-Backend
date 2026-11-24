"""Tareas Celery para ETL automatizado"""
from celery import shared_task, Task
from datetime import datetime, date, timedelta
import logging
import os
import glob
from requests.exceptions import RequestException, Timeout, ConnectionError as RequestsConnectionError

from tasks import app

logger = logging.getLogger(__name__)


class SafeETLTask(Task):
    """
    Clase base para tareas ETL con manejo robusto de errores.
    
    Características:
    - Reintentos automáticos para errores de red/API
    - Backoff exponencial con jitter
    - Logging detallado de fallos
    - Límite de reintentos configurable
    """
    autoretry_for = (RequestException, Timeout, RequestsConnectionError, ConnectionError)
    max_retries = 3
    retry_backoff = True
    retry_backoff_max = 600  # Máximo 10 minutos entre reintentos
    retry_jitter = True
    
    def on_failure(self, exc, task_id, args, kwargs, einfo):
        """
        Callback ejecutado cuando una tarea falla definitivamente.
        Registra información detallada para debugging.
        """
        logger.error(
            f"❌ Task {self.name} [{task_id}] FAILED",
            extra={
                'task_id': task_id,
                'task_name': self.name,
                'task_args': args,
                'task_kwargs': kwargs,
                'exception': str(exc),
                'traceback': str(einfo)
            },
            exc_info=True
        )
        
    def on_retry(self, exc, task_id, args, kwargs, einfo):
        """
        Callback ejecutado en cada reintento.
        """
        logger.warning(
            f"⚠️ Task {self.name} [{task_id}] retrying ({self.request.retries}/{self.max_retries})",
            extra={
                'task_id': task_id,
                'retry_count': self.request.retries,
                'max_retries': self.max_retries,
                'exception': str(exc)
            }
        )


@shared_task(bind=True, base=SafeETLTask, max_retries=3)
def fetch_metric_data(self, metric_code: str, start_date: str, end_date: str):
    """
    Descarga datos de una métrica específica desde la API de XM.
    
    Args:
        metric_code: Código de la métrica (ej: 'PrecBolsNaci', 'Gene')
        start_date: Fecha inicio formato 'YYYY-MM-DD'
        end_date: Fecha fin formato 'YYYY-MM-DD'
    """
    try:
        import sys
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        from infrastructure.external.xm_service import fetch_metric_data as xm_fetch
        from infrastructure.database.connection import PostgreSQLConnectionManager
        
        logger.info(f"Iniciando descarga de {metric_code} desde {start_date} hasta {end_date}")
        
        # Determinar entidad según la métrica
        entity_map = {
            'Gene': 'Recurso',
            'PrecBolsNaci': 'Sistema',
            'DEM': 'Sistema',
            'DemaReal': 'Sistema',
            'TRAN': 'Sistema',
            'PerdidasEner': 'Sistema',
            'AporEner': 'Recurso',
            'CapaUtilDiarEner': 'Recurso',
            'PorcVoluUtilDiar': 'Recurso',
        }
        entity = entity_map.get(metric_code, 'Sistema')
        
        # Descargar datos usando la función correcta del xm_service
        start_dt = datetime.strptime(start_date, '%Y-%m-%d').date() if isinstance(start_date, str) else start_date
        end_dt = datetime.strptime(end_date, '%Y-%m-%d').date() if isinstance(end_date, str) else end_date
        
        df = xm_fetch(metric_code, entity, start_dt, end_dt)
        
        if df is None or df.empty:
            logger.warning(f"No se obtuvieron datos para {metric_code}")
            return {"status": "no_data", "metric": metric_code}
        
        # Guardar en PostgreSQL
        from core.config import settings
        import psycopg2
        conn_params = {
            'host': settings.POSTGRES_HOST, 'port': settings.POSTGRES_PORT,
            'database': settings.POSTGRES_DB, 'user': settings.POSTGRES_USER
        }
        if settings.POSTGRES_PASSWORD:
            conn_params['password'] = settings.POSTGRES_PASSWORD
        conn = psycopg2.connect(**conn_params)
        
        cur = conn.cursor()
        inserted = 0
        fallidos = 0
        primer_error = None

        for _, row in df.iterrows():
            # SAVEPOINT por fila: sin él, el primer error aborta la transacción
            # y TODAS las filas siguientes fallan con "current transaction is
            # aborted". En los logs se veía un error real seguido de N errores
            # arrastrados que escondían cuántas filas estaban mal de verdad.
            cur.execute("SAVEPOINT fila")
            try:
                cur.execute("""
                    INSERT INTO metrics (metrica, fecha, entidad, recurso, valor_gwh, unidad)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (fecha, metrica, entidad, recurso) DO UPDATE
                    SET valor_gwh = EXCLUDED.valor_gwh, unidad = EXCLUDED.unidad
                """, (
                    metric_code,
                    row.get('Date', row.get('fecha')),
                    entity,
                    # `recurso` nunca va NULL: la tabla usa el nombre de la
                    # entidad cuando la métrica es de sistema (DemaReal/Sistema
                    # → recurso 'Sistema'), y un índice UNIQUE no deduplica
                    # filas con NULL, así que un NULL aquí se acumularía en
                    # cada corrida en vez de actualizarse.
                    row.get('Values_code', row.get('recurso')) or entity,
                    row.get('Values', row.get('valor_gwh', row.get('valor'))),
                    'kWh' if 'Prec' in metric_code else 'GWh'
                ))
                cur.execute("RELEASE SAVEPOINT fila")
                inserted += 1
            except Exception as e:
                cur.execute("ROLLBACK TO SAVEPOINT fila")
                fallidos += 1
                if primer_error is None:
                    primer_error = f"{type(e).__name__}: {e}"
                    logger.error(f"Error insertando registro: {e}")

        conn.commit()
        cur.close()
        conn.close()

        # Un lote donde no entró NADA no es un éxito. Antes devolvía
        # status "success" con records 0, así que una incompatibilidad del
        # ON CONFLICT podía dejar la métrica sin actualizar durante días sin
        # que ninguna tarea, alerta ni latido se diera por enterado.
        total = inserted + fallidos
        if inserted == 0 and total > 0:
            logger.error(
                f"❌ {metric_code}: 0 de {total} registros insertados. "
                f"Primer error: {primer_error}"
            )
            return {
                "status": "error",
                "metric": metric_code,
                "records": 0,
                "failed": fallidos,
                "error": primer_error,
                "period": f"{start_date} to {end_date}",
            }

        if fallidos:
            logger.warning(
                f"⚠️ {metric_code}: {inserted} insertados, {fallidos} fallidos. "
                f"Primer error: {primer_error}"
            )
        else:
            logger.info(f"✅ {metric_code}: {inserted} registros procesados")

        return {
            "status": "partial" if fallidos else "success",
            "metric": metric_code,
            "records": inserted,
            "failed": fallidos,
            "error": primer_error,
            "period": f"{start_date} to {end_date}"
        }
        
    except Exception as exc:
        logger.error(f"Error en fetch_metric_data: {exc}")
        raise self.retry(exc=exc, countdown=300)  # Reintentar en 5 minutos


@shared_task
def etl_incremental_all_metrics():
    """
    Ejecuta ETL incremental para todas las métricas principales.
    Se ejecuta cada 6 horas vía Celery Beat.
    """
    logger.info("🚀 Iniciando ETL incremental automático")
    
    # Métricas a actualizar
    metrics = [
        'PrecBolsNaci',  # Precio bolsa nacional
        'Gene',          # Generación
        'DEM',           # Demanda
        'TRAN',          # Transmisión
        'PerdidasEner'   # Pérdidas
    ]
    
    # Rango: últimos 7 días
    end_date = datetime.now()
    start_date = end_date - timedelta(days=7)
    
    start_str = start_date.strftime('%Y-%m-%d')
    end_str = end_date.strftime('%Y-%m-%d')
    
    results = []
    for metric in metrics:
        try:
            result = fetch_metric_data.delay(metric, start_str, end_str)  # type: ignore[union-attr]
            results.append({
                "metric": metric,
                "task_id": result.id,
                "status": "queued"
            })
            logger.info(f"✓ Tarea encolada: {metric} (task_id: {result.id})")
        except Exception as e:
            logger.error(f"✗ Error encolando {metric}: {e}")
            results.append({
                "metric": metric,
                "status": "error",
                "error": str(e)
            })
    
    return {
        "status": "completed",
        "timestamp": datetime.now().isoformat(),
        "metrics_queued": len([r for r in results if r["status"] == "queued"]),
        "results": results
    }


@shared_task
def clean_old_logs(days: int = 30):
    """
    Limpia archivos de log antiguos.
    
    Args:
        days: Número de días de antigüedad para borrar logs
    """
    logger.info(f"🧹 Limpiando logs mayores a {days} días")
    
    log_dir = '/home/admonctrlxm/server/logs'
    cutoff_time = datetime.now() - timedelta(days=days)
    deleted = 0
    
    # Patrones de archivos a limpiar
    patterns = [
        os.path.join(log_dir, '*.log'),
        os.path.join(log_dir, 'etl', '*.log'),
    ]
    
    for pattern in patterns:
        for log_file in glob.glob(pattern):
            try:
                if os.path.getmtime(log_file) < cutoff_time.timestamp():
                    os.remove(log_file)
                    deleted += 1
                    logger.info(f"Borrado: {log_file}")
            except Exception as e:
                logger.error(f"Error borrando {log_file}: {e}")
    
    logger.info(f"✅ Limpieza completada: {deleted} archivos eliminados")
    return {
        "status": "success",
        "deleted_files": deleted,
        "cutoff_days": days
    }


@shared_task
def test_task():
    """Tarea de prueba simple"""
    logger.info("🧪 Test task ejecutada")
    return {
        "status": "success",
        "message": "Test task completed",
        "timestamp": datetime.now().isoformat()
    }


@app.task(bind=True, max_retries=3, default_retry_delay=300)
def calcular_cu_diario(self):
    """
    Calcula el Costo Unitario (CU) diario.
    
    Ejecuta a las 10:00 AM para capturar datos con lag de 2 días.
    Calcula CU para los últimos 7 días (cubre posible lag de RestAliv/PerdidasEner).
    
    Retries: 3 veces con 5 min de delay (por si hay datos no disponibles aún)
    """
    from domain.services.cu_service import CUService

    logger.info("💰 Iniciando cálculo del CU diario")

    try:
        cu_service = CUService()
        hoy = date.today()
        insertados = 0
        errores = 0

        # Calcular últimos 7 días para cubrir el lag
        for i in range(7):
            fecha = hoy - timedelta(days=i)
            try:
                saved = cu_service.save_cu_for_date(fecha)
                if saved:
                    insertados += 1
                    logger.info(f"💰 CU {fecha}: guardado OK")
            except Exception as e:
                errores += 1
                logger.error(f"💰 CU {fecha}: error → {e}")

        result = {
            "status": "success",
            "insertados": insertados,
            "errores": errores,
            "dias_procesados": 7,
            "timestamp": datetime.now().isoformat()
        }
        logger.info(f"💰 CU diario completado: {result}")
        return result

    except Exception as exc:
        logger.error(f"💰 Error en calcular_cu_diario: {exc}")
        raise self.retry(exc=exc)


@app.task(bind=True, max_retries=2, default_retry_delay=600, name='tasks.etl_tasks.regenerar_predicciones')
def regenerar_predicciones(self):
    """
    Re-genera predicciones de corto (90d) y largo plazo (365d) con datos frescos.

    Ejecuta los dos scripts ETL de entrenamiento en subproceso y luego regenera
    las predicciones de largo plazo vía PredictionsService.save_long_term_predictions().

    Programado domingos 02:00 AM — el ETL incremental corre */6h y garantiza
    que la BD de métricas está actualizada.

    Usa el mismo lockfile que scripts/actualizar_predicciones.sh (/tmp/predictions_update.lock)
    para evitar entrenamiento concurrente sobre la tabla `predictions` cuando ambos calendarios coinciden.
    """
    import subprocess
    import fcntl

    lockfile_path = "/tmp/predictions_update.lock"
    lock_fd = open(lockfile_path, "w")
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        logger.warning("🔮 [regenerar_predicciones] Lock activo (actualizar_predicciones.sh en curso) — omitiendo esta corrida para evitar entrenamiento concurrente")
        lock_fd.close()
        return {'omitido': 'lock activo'}

    try:
        inicio = datetime.now()
        logger.info("🔮 [regenerar_predicciones] Iniciando regeneración semanal")

        resumen = {
            'script_sector': None,
            'script_postgres': None,
            'largo_plazo': None,
            'monitor_quality': None,
            'duracion_seg': 0,
        }

        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        python_bin = os.path.join(base_dir, 'venv', 'bin', 'python')
        if not os.path.exists(python_bin):
            python_bin = 'python3'

        # 1. Re-entrena predicciones sectoriales (DEMANDA, PRECIOS, EMBALSES, etc.)
        script_sector = os.path.join(base_dir, 'scripts', 'train_predictions_sector_energetico.py')
        try:
            proc = subprocess.run(
                [python_bin, script_sector],
                capture_output=True, text=True, timeout=1800, cwd=base_dir
            )
            resumen['script_sector'] = 'ok' if proc.returncode == 0 else f'error rc={proc.returncode}'
            if proc.returncode != 0:
                logger.error(f"[regenerar_predicciones] sector stderr: {proc.stderr[-1000:]}")
            else:
                logger.info("[regenerar_predicciones] sector: OK")
        except subprocess.TimeoutExpired:
            resumen['script_sector'] = 'timeout'
            logger.error("[regenerar_predicciones] script_sector excedió 30 min")
        except Exception as e:
            resumen['script_sector'] = f'exception: {e}'
            logger.error(f"[regenerar_predicciones] script_sector: {e}")

        # 2. Re-entrena predicciones de generación por tecnología (Hidráulica, Solar, etc.)
        script_postgres = os.path.join(base_dir, 'scripts', 'train_predictions_postgres.py')
        try:
            proc = subprocess.run(
                [python_bin, script_postgres],
                capture_output=True, text=True, timeout=1800, cwd=base_dir
            )
            resumen['script_postgres'] = 'ok' if proc.returncode == 0 else f'error rc={proc.returncode}'
            if proc.returncode != 0:
                logger.error(f"[regenerar_predicciones] postgres stderr: {proc.stderr[-1000:]}")
            else:
                logger.info("[regenerar_predicciones] postgres: OK")
        except subprocess.TimeoutExpired:
            resumen['script_postgres'] = 'timeout'
            logger.error("[regenerar_predicciones] script_postgres excedió 30 min")
        except Exception as e:
            resumen['script_postgres'] = f'exception: {e}'
            logger.error(f"[regenerar_predicciones] script_postgres: {e}")

        # 3. Re-genera predicciones de largo plazo (Prophet 365d) con PredictionsService
        try:
            from domain.services.predictions_service_extended import PredictionsService
            svc = PredictionsService()
            largo_resumen = svc.save_long_term_predictions()
            ok_count = sum(1 for v in largo_resumen.values() if v > 0)
            resumen['largo_plazo'] = f'ok {ok_count}/{len(largo_resumen)} fuentes'
            logger.info(f"[regenerar_predicciones] largo_plazo: {resumen['largo_plazo']}")
        except Exception as e:
            resumen['largo_plazo'] = f'exception: {e}'
            logger.error(f"[regenerar_predicciones] largo_plazo: {e}")

        # 4. Actualiza métricas de calidad ex-post
        script_quality = os.path.join(base_dir, 'scripts', 'monitor_predictions_quality.py')
        try:
            proc = subprocess.run(
                [python_bin, script_quality],
                capture_output=True, text=True, timeout=300, cwd=base_dir
            )
            resumen['monitor_quality'] = 'ok' if proc.returncode == 0 else f'error rc={proc.returncode}'
            logger.info(f"[regenerar_predicciones] monitor_quality: {resumen['monitor_quality']}")
        except Exception as e:
            resumen['monitor_quality'] = f'exception: {e}'
            logger.error(f"[regenerar_predicciones] monitor_quality: {e}")

        resumen['duracion_seg'] = round((datetime.now() - inicio).total_seconds())
        logger.info(f"🔮 [regenerar_predicciones] Completado en {resumen['duracion_seg']}s: {resumen}")
        return resumen
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        lock_fd.close()


@app.task(bind=True, max_retries=1, default_retry_delay=1800, name='tasks.etl_tasks.ejecutar_backtests_predicciones')
def ejecutar_backtests_predicciones(self):
    """
    Fase 41 (2026-08-26): re-corre el backtest out-of-sample riguroso de las
    5 fuentes con validación real (EMBALSES_PCT, DEMANDA, GENE_TOTAL —
    ensemble Prophet+SARIMAX; PRECIO_BOLSA, APORTES_HIDRICOS — RandomForest/
    LightGBM) y persiste el resultado en predictions_backtest_history, que
    es lo que el portal muestra como "MAPE (validación rigurosa)" en vez del
    MAPE optimista de un holdout de 180 días.

    Por qué existe esta tarea: sin ella, el resultado del backtest quedaría
    congelado en la fecha en que se corrió manualmente por última vez — el
    modelo de producción se reentrena cada 3 días, pero la cifra de
    referencia de precisión no se actualizaba sola. Se usa `backtest_year =
    año actual - 1` para EMBALSES_PCT/DEMANDA/GENE_TOTAL (entrena hasta el
    31-dic del año anterior, valida contra todo lo transcurrido desde
    entonces — la ventana de validación real crece sola con cada corrida,
    hasta que el año cambie). Para PRECIO_BOLSA/APORTES_HIDRICOS, el propio
    script cae automáticamente a un split proporcional 70/30 si ese año
    queda fuera de la ventana corta de esos 2 modelos (ver
    main_backtest_directo() en train_predictions_sector_energetico.py).

    Corre MENSUAL (1er domingo del mes, 03:30 AM — después del reentrenamiento
    semanal de las 02:00 AM) y de forma SECUENCIAL (nunca en paralelo entre
    fuentes): un backtest de Prophet+SARIMAX sobre ~9.000 días puede usar
    varios GB de RAM (auto_arima con n_jobs=-1) — correr varios a la vez
    agotó la memoria del servidor durante el desarrollo de esta tarea
    (confirmado en vivo: un proceso murió sin traceback, swap casi lleno).
    Esta es la misma máquina que sirve el portal en producción — nunca se
    debe arriesgar esa estabilidad por una tarea de diagnóstico.

    Usa el mismo lockfile que regenerar_predicciones (aunque en un momento
    distinto del calendario) para nunca competir por la tabla `predictions`
    con un reentrenamiento en curso — main_backtest()/main_backtest_directo()
    no escriben en `predictions` en absoluto, pero sí compiten por CPU/RAM
    con cualquier entrenamiento real que esté corriendo.
    """
    import subprocess
    import fcntl

    lockfile_path = "/tmp/predictions_update.lock"
    lock_fd = open(lockfile_path, "w")
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        logger.warning("🔬 [ejecutar_backtests_predicciones] Lock activo (reentrenamiento en curso) — omitiendo esta corrida")
        lock_fd.close()
        return {'omitido': 'lock activo'}

    try:
        inicio = datetime.now()
        anio_corte = inicio.year - 1
        logger.info(f"🔬 [ejecutar_backtests_predicciones] Iniciando (backtest_year={anio_corte})")

        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        python_bin = os.path.join(base_dir, 'venv', 'bin', 'python')
        if not os.path.exists(python_bin):
            python_bin = 'python3'
        script = os.path.join(base_dir, 'scripts', 'train_predictions_sector_energetico.py')

        corridas = [
            ['--backtest', str(anio_corte), '--backtest-fuente', 'EMBALSES_PCT'],
            ['--backtest', str(anio_corte), '--backtest-fuente', 'DEMANDA'],
            ['--backtest', str(anio_corte), '--backtest-fuente', 'GENE_TOTAL'],
            ['--backtest', str(anio_corte), '--backtest-directo', 'PRECIO_BOLSA'],
            ['--backtest', str(anio_corte), '--backtest-directo', 'APORTES_HIDRICOS'],
        ]

        resumen = {}
        for args_cli in corridas:
            fuente = args_cli[-1]
            try:
                proc = subprocess.run(
                    [python_bin, script] + args_cli,
                    capture_output=True, text=True, timeout=1800, cwd=base_dir
                )
                resumen[fuente] = 'ok' if proc.returncode == 0 else f'error rc={proc.returncode}'
                if proc.returncode != 0:
                    logger.error(f"[ejecutar_backtests_predicciones] {fuente} stderr: {proc.stderr[-1000:]}")
                else:
                    logger.info(f"[ejecutar_backtests_predicciones] {fuente}: OK")
            except subprocess.TimeoutExpired:
                resumen[fuente] = 'timeout'
                logger.error(f"[ejecutar_backtests_predicciones] {fuente} excedió 30 min")
            except Exception as e:
                resumen[fuente] = f'exception: {e}'
                logger.error(f"[ejecutar_backtests_predicciones] {fuente}: {e}")

        duracion = round((datetime.now() - inicio).total_seconds())
        logger.info(f"🔬 [ejecutar_backtests_predicciones] Completado en {duracion}s: {resumen}")
        return {'resumen': resumen, 'duracion_seg': duracion}
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        lock_fd.close()


@shared_task(bind=True, max_retries=2, default_retry_delay=300)
def sync_sharepoint_xlsx(self, nombres: list = None, forzar: bool = False):
    """
    Descarga los archivos Excel desde SharePoint del Ministerio,
    detecta cambios por hash SHA-256 y actualiza la base de datos PostgreSQL
    con la información de los archivos que hayan cambiado.

    Programación automática: cron 4:00 AM + watcher cada 5 min (no Celery).
    Archivos configurados (ver etl/etl_sharepoint_sync.py), incluye Colombia_Solar_OR.

    Args:
        nombres: Lista de nombres específicos a sincronizar (None = todos los activos).
        forzar:  Si True, ejecuta el ETL aunque el archivo no haya cambiado en disco.
    """
    logger.info("📥 [sync_sharepoint_xlsx] Iniciando sincronización SharePoint → BD")
    try:
        import sys
        import os
        _base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if _base not in sys.path:
            sys.path.insert(0, _base)

        from etl.etl_sharepoint_sync import run_sync

        resultados = run_sync(nombres=nombres, forzar=forzar)

        exitosos = sum(1 for r in resultados if r["error"] is None)
        etl_ejecutados = sum(1 for r in resultados if r["etl_ejecutado"])
        fallidos = [r for r in resultados if r["error"]]

        resumen = {
            "status": "success" if not fallidos else "partial",
            "timestamp": datetime.now().isoformat(),
            "archivos_procesados": len(resultados),
            "exitosos": exitosos,
            "etl_ejecutados": etl_ejecutados,
            "fallidos": [{"nombre": r["nombre"], "error": r["error"]} for r in fallidos],
        }
        logger.info("📥 [sync_sharepoint_xlsx] Completado: %s", resumen)
        return resumen

    except Exception as exc:
        logger.error("❌ [sync_sharepoint_xlsx] Error: %s", exc, exc_info=True)
        raise self.retry(exc=exc)


# ── Actualización programada de noticias ──────────────────────────────────
# Se ejecuta 3 veces al día (7 AM, 12 PM, 7 PM) para garantizar que el
# slider de noticias del portal siempre muestre titulares frescos.
# ──────────────────────────────────────────────────────────────────────────

@app.task(
    name='tasks.etl_tasks.refresh_news_cache',
    bind=True,
    base=SafeETLTask,
)
def refresh_news_cache(self):
    """
    Invalida el caché de noticias en Redis para forzar una recarga fresca
    en la próxima visita al portal. Se ejecuta 3 veces al día vía Celery Beat.
    """
    try:
        from infrastructure.cache.redis_client import get_redis_client
        client = get_redis_client()
        deleted = client.delete("news:enriched_news")
        logger.info(
            "[REFRESH_NEWS] Cache de noticias invalidado (%s). "
            "Próxima visita recargará noticias frescas.",
            "clave eliminada" if deleted else "clave no existía",
        )
        return {"status": "success", "cache_invalidated": bool(deleted)}
    except Exception as exc:
        logger.error("[REFRESH_NEWS] Error invalidando cache: %s", exc)
        raise self.retry(exc=exc)


# ──────────────────────────────────────────────────────────────────────────
# Senda de Referencia CREG (Resolución CREG 209 de 2020)
# ──────────────────────────────────────────────────────────────────────────

@app.task(
    name='tasks.etl_tasks.refresh_precios_escasez',
    bind=True,
    base=SafeETLTask,
)
def refresh_precios_escasez(self):
    """
    Verifica y refresca los precios de escasez vigentes (PEI/PE/PES) del mes
    actual en la tabla `sector_energetico.precios_escasez_mensuales`.

    Estrategia:
      1. Si ya existe registro del mes actual, no hace nada (OK).
      2. Si no existe, intenta inferir PE a partir de PrecEsca en la tabla metrics
         (la métrica que sí publica XM vía API), y proporcionar PEI/PES
         según las relaciones de la Resolución CREG 101 066/2024.
      3. Si tampoco hay PrecEsca en metrics, registra ALERTA y mantiene los
         valores vigentes (el sistema usará el mes anterior como fallback).

    Esta tarea se ejecuta el día 1 de cada mes para mantener los valores
    actualizados. Para ingreso manual oficial, ver script:
        scripts/actualizar_precios_escasez.py
    """
    try:
        from datetime import date
        from core.config import settings
        import psycopg2

        hoy = date.today()
        anio, mes = hoy.year, hoy.month

        params = {
            'host': settings.POSTGRES_HOST, 'port': settings.POSTGRES_PORT,
            'database': settings.POSTGRES_DB, 'user': settings.POSTGRES_USER,
        }
        if settings.POSTGRES_PASSWORD:
            params['password'] = settings.POSTGRES_PASSWORD
        conn = psycopg2.connect(**params)
        cur = conn.cursor()

        # 1) ¿Ya existe registro del mes actual?
        cur.execute("""
            SELECT pei, pe, pes
            FROM sector_energetico.precios_escasez_mensuales
            WHERE anio = %s AND mes = %s
        """, (anio, mes))
        existe = cur.fetchone()

        if existe:
            logger.info(
                "[PRECIOS_ESCASEZ] Mes %s-%02d ya cargado (PEI=%.2f, PE=%.2f, PES=%.2f)",
                anio, mes, existe[0], existe[1], existe[2]
            )
            return {'status': 'ok_already_loaded', 'anio': anio, 'mes': mes}

        # 2) Inferir desde PrecEsca de XM (PE)
        cur.execute("""
            SELECT AVG(valor_gwh) FROM sector_energetico.metrics
            WHERE metrica = 'PrecEsca' AND entidad = 'Sistema' AND recurso = 'Sistema'
              AND EXTRACT(YEAR FROM fecha) = %s
              AND EXTRACT(MONTH FROM fecha) = %s
        """, (anio, mes))
        pe_avg = cur.fetchone()[0]

        if pe_avg is None:
            # Sin datos: alertar y dejar al sistema usar el mes anterior
            logger.warning(
                "[PRECIOS_ESCASEZ] Sin PrecEsca XM para %s-%02d. "
                "El sistema usará el mes anterior como referencia. "
                "Verificar https://www.xm.com.co/transacciones/cargo-por-confiabilidad/precio-de-bolsa-y-escasez",
                anio, mes,
            )
            cur.close()
            conn.close()
            return {'status': 'sin_datos_xm', 'anio': anio, 'mes': mes}

        # Relaciones CREG 101 066/2024 derivadas de enero 2026 (referencia)
        # PEI/PE ≈ 0.555 ; PES/PE ≈ 1.406
        pei_inf = float(pe_avg) * 0.555
        pe_inf = float(pe_avg)
        pes_inf = float(pe_avg) * 1.406

        cur.execute("""
            INSERT INTO sector_energetico.precios_escasez_mensuales
                (anio, mes, pei, pe, pes, fuente)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (anio, mes) DO UPDATE SET
                pei = EXCLUDED.pei, pe = EXCLUDED.pe, pes = EXCLUDED.pes,
                fuente = EXCLUDED.fuente, actualizado_en = NOW()
        """, (
            anio, mes, pei_inf, pe_inf, pes_inf,
            'Inferido de PrecEsca XM + proporciones CREG 101 066/2024',
        ))
        conn.commit()
        cur.close()
        conn.close()

        logger.info(
            "[PRECIOS_ESCASEZ] Cargado %s-%02d (PEI=%.2f, PE=%.2f, PES=%.2f) "
            "inferido de PrecEsca XM",
            anio, mes, pei_inf, pe_inf, pes_inf,
        )
        return {
            'status': 'success_inferido',
            'anio': anio, 'mes': mes,
            'pei': pei_inf, 'pe': pe_inf, 'pes': pes_inf,
        }
    except Exception as exc:
        logger.error("[PRECIOS_ESCASEZ] Error: %s", exc)
        raise self.retry(exc=exc)


@app.task(
    name='tasks.etl_tasks.vigilar_senda_oficial_xm',
    bind=True,
    base=SafeETLTask,
)
def vigilar_senda_oficial_xm(self):
    """Busca en el repositorio público de XM la Senda de Referencia oficial y la carga si extiende la serie.

    Sin esto la serie terminaba en silencio al acabar cada estación (XM publica el XLSX hacia el 28-nov y el
    28-abr). Valida estructura, continuidad, rango y saltos; avisa por el envío técnico. Idempotente.
    """
    from etl.etl_senda_xm_oficial import vigilar_publicacion_xm
    try:
        resultado = vigilar_publicacion_xm()
    except Exception as exc:
        logger.error("[SENDA_XM] Error vigilando la publicación de XM: %s", exc)
        return {'status': 'error', 'error': str(exc)}
    logger.info("[SENDA_XM] %s", resultado)
    return {'status': 'success', **resultado}


@app.task(
    name='tasks.etl_tasks.refresh_senda_referencia',
    bind=True,
    base=SafeETLTask,
)
def refresh_senda_referencia(self):
    """
    Verifica y refresca la Senda de Referencia oficial XM/CND en la BD.

    Esta tarea NO descarga archivos automáticamente (XM publica la senda como
    XLSX al inicio de cada estación, requiere descarga manual). Pero sí:
      - Re-aplica los valores semilla oficiales conocidos (idempotente).
      - Detecta si la última publicación es muy antigua y registra alerta.
      - Es la base para futura integración con FTPS de XM cuando se
        configuren las credenciales.

    Fuente: Resolución CREG 209 de 2020. Publicación oficial XM:
      https://www.xm.com.co/resoluciones/operacion-y-mercado/resolucion-creg-209-de-2020-condicion-del-sistema

    Para importar una nueva senda manualmente:
      python3 etl/etl_senda_referencia.py --xlsx archivo.xlsx --estacion INVIERNO
    """
    try:
        from etl.etl_senda_referencia import cargar_valores_semilla, info_senda

        # Re-aplicar valores oficiales conocidos (idempotente)
        n = cargar_valores_semilla()
        info = info_senda()

        # Alertar si la última publicación es muy antigua (> 7 meses sin actualizar)
        from datetime import datetime, date
        if info.get('ultima_publicacion_xm'):
            ult_publ = datetime.strptime(
                info['ultima_publicacion_xm'][:10], '%Y-%m-%d'
            ).date()
            dias_desde_publicacion = (date.today() - ult_publ).days
            if dias_desde_publicacion > 210:  # > 7 meses
                logger.warning(
                    "[SENDA] Última publicación XM tiene %d días. "
                    "Verificar si XM publicó nueva senda en %s",
                    dias_desde_publicacion,
                    'https://www.xm.com.co/resoluciones/operacion-y-mercado/'
                    'resolucion-creg-209-de-2020-condicion-del-sistema',
                )
                info['warning_publicacion_antigua'] = True

        logger.info(
            "[SENDA] Refresh OK — %d valores oficiales sembrados, "
            "última publicación: %s",
            n, info.get('ultima_publicacion_xm'),
        )
        return {'status': 'success', 'info': info, 'semillas_sembradas': n}
    except Exception as exc:
        logger.error("[SENDA] Error refrescando senda: %s", exc)
        raise self.retry(exc=exc)


@app.task(
    name='tasks.etl_tasks.actualizar_oni',
    bind=True,
    base=SafeETLTask,
)
def actualizar_oni(self):
    """
    Actualiza el índice ONI (Oceanic Niño Index) desde NOAA CPC.

    Descarga el histórico mensual confirmado + genera un pronóstico de
    persistencia de 9 meses e interpola a resolución diaria. Los valores
    se almacenan con offset +5.0 en metrics para compatibilidad con la
    arquitectura (valor_gwh > 0).

    Ejecuta semanalmente (lunes 01:30 AM) antes del reentrenamiento de modelos,
    para que las predicciones de embalses dispongan de la señal climática ONI
    más reciente.

    Manual: python3 etl/etl_oni.py
    """
    try:
        from etl.etl_oni import run_etl_oni

        resultado = run_etl_oni(
            meses_historico=36,
            meses_pronostico=9,
        )

        if resultado['status'] != 'OK':
            raise RuntimeError(f"ETL ONI falló: {resultado.get('error', 'desconocido')}")

        logger.info(
            "[ONI] Actualización OK — %d días hist, %d días pronóstico, ONI actual=%.2f",
            resultado['registros_historico'],
            resultado['registros_pronostico'],
            resultado.get('oni_actual', 0.0),
        )
        return resultado
    except Exception as exc:
        logger.error("[ONI] Error actualizando ONI: %s", exc)
        raise self.retry(exc=exc)


@app.task(
    name='tasks.etl_tasks.actualizar_pdo_soi',
    bind=True,
    base=SafeETLTask,
)
def actualizar_pdo_soi(self):
    """
    Actualiza los índices PDO y SOI desde NOAA.

    PDO (Pacific Decadal Oscillation): modula la amplitud de El Niño en escalas
    decadales. SOI (Southern Oscillation Index): componente atmosférico de ENSO.
    Ambos complementan ONI para mejorar las predicciones de embalses colombianos.

    Ejecuta semanalmente (lunes 01:15 AM) antes del reentrenamiento de modelos.

    Manual: python3 etl/etl_pdo_soi.py
    """
    try:
        from etl.etl_pdo_soi import run_etl_pdo, run_etl_soi

        res_pdo = run_etl_pdo()
        res_soi = run_etl_soi()

        errores = []
        if res_pdo['status'] != 'OK':
            errores.append(f"PDO: {res_pdo.get('error', '?')}")
        if res_soi['status'] != 'OK':
            errores.append(f"SOI: {res_soi.get('error', '?')}")

        if errores:
            raise RuntimeError(f"ETL PDO/SOI falló: {', '.join(errores)}")

        logger.info(
            "[PDO_SOI] Actualización OK — PDO: %d registros, SOI: %d registros",
            res_pdo.get('registros', 0),
            res_soi.get('registros', 0),
        )
        return {'pdo': res_pdo, 'soi': res_soi}
    except Exception as exc:
        logger.error("[PDO_SOI] Error actualizando PDO/SOI: %s", exc)
        raise self.retry(exc=exc)


@app.task(
    bind=True,
    max_retries=1,
    default_retry_delay=900,
    name='tasks.etl_tasks.verificar_sincronia_umbrales',
)
def verificar_sincronia_umbrales(self):
    """
    Compara el espejo de umbrales regulatorios Python ↔ TypeScript.

    `scripts/verificar_sincronia_umbrales.py` existía desde la Fase 39 y fue la
    herramienta que encontró que el frontend se había corregido y el backend no,
    pero nunca estuvo agendado: no aparecía en crontab ni en ningún
    beat_schedule, así que solo corría si alguien lo invocaba a mano. Una
    divergencia entre `core/umbrales_oficiales.py` y `umbralesOficiales.ts`
    significa que el portal y el informe clasifican el mismo día de forma
    distinta, que es exactamente lo que se quiere detectar temprano.

    Pasa --notificar: en la tarea agendada el aviso por Telegram/correo sí es
    el comportamiento deseado (las corridas manuales no notifican).
    """
    import subprocess
    import sys as _sys
    from pathlib import Path

    script = Path(__file__).resolve().parent.parent / 'scripts' / 'verificar_sincronia_umbrales.py'
    try:
        proc = subprocess.run(
            [_sys.executable, str(script), '--notificar'],
            capture_output=True,
            text=True,
            timeout=600,
        )
    except subprocess.TimeoutExpired as exc:
        logger.error("[SINCRONIA_UMBRALES] La verificación excedió el tiempo límite")
        raise self.retry(exc=exc)

    # 0 = sincronizado, 1 = discrepancias (ya notificadas por el script),
    # 2 = no se pudo evaluar (p. ej. el runner de TypeScript no arrancó).
    if proc.returncode == 2:
        logger.error(
            "[SINCRONIA_UMBRALES] No se pudo evaluar la sincronía: %s",
            (proc.stderr or proc.stdout or '').strip()[-500:],
        )
    elif proc.returncode == 1:
        logger.error("[SINCRONIA_UMBRALES] Discrepancias detectadas y notificadas")
    else:
        logger.info("[SINCRONIA_UMBRALES] Python y TypeScript sincronizados")

    return {'returncode': proc.returncode}
