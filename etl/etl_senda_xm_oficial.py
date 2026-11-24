"""Senda de Referencia (CREG 209/2020) desde el XLSX OFICIAL que XM publica en su repositorio público.

Antes la serie se alimentaba de una curva leída por píxeles de un PDF y, al terminar la estación, quedaba
congelada hasta una carga manual. Aquí se vigila la carpeta de XM, se valida el archivo y, si extiende la serie
y pasa todas las validaciones, se carga y se avisa por el envío técnico.

Fuente: .../PlaneacionOperacion/Senda de Referencia/<AÑO>/Supuestos_Resultados_SendaReferencia_<Estación>_<...>.xlsx
Hoja «Senda_Embalse»: fila con «Fecha | Embalse SIN Diario [%]»; el valor viene como fracción 0-1.
"""
import asyncio
import logging
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

RAIZ_XM = "/M:/InformacionAgentes/Usuarios/Publico/PlaneacionOperacion/Senda de Referencia"
PREFIJO_ARCHIVO = "Supuestos_Resultados_SendaReferencia_"
HOJA = "Senda_Embalse"
MIN_DIAS = 100                      # una estación trae ~150-215 días
RANGO_PLAUSIBLE = (30.0, 100.0)     # % del volumen útil
SALTO_MAX_PP = 2.0                  # variación diaria máxima plausible de la curva
MAX_BYTES = 16 * 1024 * 1024


def estacion_para(fecha: date) -> str:
    """INVIERNO (mayo-noviembre) o VERANO (diciembre-abril)."""
    return "INVIERNO" if 5 <= fecha.month <= 11 else "VERANO"


def leer_senda(ruta: Path) -> Dict[date, float]:
    """{fecha: % 0-100}. Lanza ValueError con mensaje claro si la estructura del libro cambió."""
    import openpyxl
    wb = openpyxl.load_workbook(ruta, data_only=True, read_only=True)
    try:
        if HOJA not in wb.sheetnames:
            raise ValueError(f"No existe la hoja «{HOJA}». Hojas: {wb.sheetnames}")
        serie: Dict[date, float] = {}
        encabezado = False
        for fila in wb[HOJA].iter_rows(values_only=True):
            if len(fila) < 3:
                continue
            if isinstance(fila[1], str) and fila[1].strip().lower() == "fecha":
                if "embalse" not in str(fila[2]).lower():
                    raise ValueError(f"Encabezado inesperado en la columna C: {fila[2]!r}")
                encabezado = True
                continue
            if encabezado and isinstance(fila[1], datetime) and isinstance(fila[2], (int, float)):
                serie[fila[1].date()] = float(fila[2]) * 100.0
        if not encabezado:
            raise ValueError("No se encontró el encabezado «Fecha | Embalse SIN Diario [%]»")
        return serie
    finally:
        wb.close()


def problemas(serie: Dict[date, float]) -> List[str]:
    """Lista de defectos que impiden cargar la serie; vacía si es correcta."""
    if not serie:
        return ["La serie está vacía."]
    fallas: List[str] = []
    if len(serie) < MIN_DIAS:
        fallas.append(f"Solo {len(serie)} días (una estación trae ~150-215).")
    fechas = sorted(serie)
    huecos = [str(a + timedelta(days=1)) for a, b in zip(fechas, fechas[1:]) if (b - a).days != 1]
    if huecos:
        fallas.append(f"Días faltantes (primeros): {huecos[:5]}")
    fuera = [(str(f), round(v, 2)) for f, v in serie.items() if not RANGO_PLAUSIBLE[0] <= v <= RANGO_PLAUSIBLE[1]]
    if fuera:
        fallas.append(f"Valores fuera de {RANGO_PLAUSIBLE}: {fuera[:5]}")
    saltos = [(str(b), round(serie[b] - serie[a], 2)) for a, b in zip(fechas, fechas[1:])
              if (b - a).days == 1 and abs(serie[b] - serie[a]) > SALTO_MAX_PP]
    if saltos:
        fallas.append(f"Saltos diarios > {SALTO_MAX_PP} pp: {saltos[:5]}")
    return fallas


def _conexion():
    from etl.etl_senda_referencia import _get_connection
    return _get_connection()


def leer_bd() -> Dict[date, float]:
    conn = _conexion()
    try:
        cur = conn.cursor()
        cur.execute("SELECT fecha, porcentaje_volumen_util FROM sector_energetico.senda_referencia")
        return {f: float(p) for f, p in cur.fetchall()}
    finally:
        conn.close()


def cargar_serie(serie: Dict[date, float], nombre_archivo: str) -> int:
    """Upsert diario en una sola transacción; devuelve los días escritos."""
    conn = _conexion()
    try:
        cur = conn.cursor()
        for f, v in serie.items():
            cur.execute("""
                INSERT INTO sector_energetico.senda_referencia
                    (fecha, porcentaje_volumen_util, estacion, fecha_publicacion, fuente)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (fecha) DO UPDATE SET
                    porcentaje_volumen_util = EXCLUDED.porcentaje_volumen_util,
                    estacion = EXCLUDED.estacion,
                    fecha_publicacion = EXCLUDED.fecha_publicacion,
                    fuente = EXCLUDED.fuente,
                    actualizado_en = NOW()
            """, (f, round(v, 4), estacion_para(f), date.today(),
                  f"XLSX oficial XM ({nombre_archivo}), hoja {HOJA}"))
        conn.commit()
        return len(serie)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


async def _listar_async() -> List[Dict[str, Any]]:
    from infrastructure.xm import portalxm_client as pc
    salida: List[Dict[str, Any]] = []
    hoy = date.today()
    for anio in (hoy.year, hoy.year + 1):
        try:
            for f in await pc.listar_todos_ficheros(f"{RAIZ_XM}/{anio}"):
                nombre = f.get("nombre", "")
                if nombre.startswith(PREFIJO_ARCHIVO) and nombre.lower().endswith(".xlsx"):
                    salida.append({"anio": anio, "nombre": nombre, "publicado": str(f.get("fechaCreacion", ""))[:10],
                                   "tamanio": f.get("tamanio")})
        except Exception as e:  # la carpeta del año siguiente puede no existir todavía
            logger.info("[SENDA_XM] Sin carpeta %s: %s", anio, type(e).__name__)
    return salida


def listar_archivos_xm() -> List[Dict[str, Any]]:
    return asyncio.run(_listar_async())


def descargar_archivo_xm(anio: int, nombre: str, destino: Path, tamanio: Optional[int] = None) -> Path:
    """Baja el archivo (si no está ya con el mismo tamaño) y verifica que sea un XLSX (firma ZIP) razonable."""
    from infrastructure.xm import portalxm_client as pc
    existente = destino / nombre
    if tamanio and existente.is_file() and existente.stat().st_size == tamanio:
        return existente
    datos = asyncio.run(pc.descargar_fichero(f"{RAIZ_XM}/{anio}/{nombre}"))
    if not datos or not datos.startswith(b"PK") or len(datos) > MAX_BYTES:
        raise ValueError(f"Descarga inválida de {nombre}")
    destino.parent.mkdir(parents=True, exist_ok=True)
    ruta = destino / nombre
    ruta.write_bytes(datos)
    return ruta


def avisar(texto: str, severidad: str) -> None:
    try:
        from domain.services.notification_service import broadcast_alert
        broadcast_alert(texto, severity=severidad, is_daily=False, tecnica=True)
    except Exception as e:
        logger.error("[SENDA_XM] No se pudo enviar el aviso: %s", e)


def vigilar_publicacion_xm(destino: Optional[Path] = None) -> Dict[str, Any]:
    """Busca en XM un archivo que EXTIENDA la serie; si pasa la validación lo carga. Idempotente.

    Un archivo que no extiende lo ya cargado (p. ej. una estación pasada) se ignora sin ruido.
    """
    destino = destino or Path(__file__).resolve().parent.parent / "data" / "senda_xm"
    bd = leer_bd()
    fin_bd = max(bd) if bd else date.min
    resultado: Dict[str, Any] = {"fin_bd": str(fin_bd), "cargados": [], "rechazados": []}
    for item in sorted(listar_archivos_xm(), key=lambda i: i["publicado"]):
        try:
            ruta = descargar_archivo_xm(item["anio"], item["nombre"], destino, item.get("tamanio"))
            serie = leer_senda(ruta)
        except Exception as e:
            resultado["rechazados"].append({"archivo": item["nombre"], "motivo": str(e)})
            avisar(f"⚠️ Senda CREG: XM publicó «{item['nombre']}» pero no se pudo leer: {e}. No se cargó nada.", "WARNING")
            continue
        if max(serie, default=date.min) <= fin_bd:
            continue  # no aporta días nuevos
        fallas = problemas(serie)
        if fallas:
            resultado["rechazados"].append({"archivo": item["nombre"], "motivo": "; ".join(fallas)})
            avisar(f"⚠️ Senda CREG: «{item['nombre']}» extiende la serie pero NO pasó la validación ({'; '.join(fallas)}). "
                   "No se cargó: revisar a mano con ./15_senda.sh validar.", "WARNING")
            continue
        n = cargar_serie(serie, item["nombre"])
        fin_bd = max(serie)
        resultado["cargados"].append({"archivo": item["nombre"], "dias": n, "hasta": str(fin_bd)})
        avisar(f"✅ Senda CREG: se cargó la publicación oficial de XM «{item['nombre']}» ({n} días, "
               f"{min(serie)} → {fin_bd}).", "INFO")
    resultado["fin_bd"] = str(fin_bd)
    return resultado
