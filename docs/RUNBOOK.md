# RunBook operativo — Portal Dirección de Energía

**Elaboró:** Melissa Cardona Navarro · Dirección de Energía
**Última actualización:** 11 de diciembre de 2026

Este documento reúne lo necesario para operar el servidor: qué servicios corren, qué tareas
están programadas, cómo se despliega cada pieza, cómo se reinicia después de un cambio, qué
hacer cuando llega cada tipo de aviso técnico, dónde están los logs, cómo se restaura un
respaldo y qué credenciales existen **por nombre** (nunca por valor).

No sustituye a `RUNBOOK_PRODUCCION.md`: ese documento conserva el detalle de la API, los
endpoints de monitoreo y la base de datos. Este es la guía de operación del día a día y el
punto de partida para un traspaso.

**Fuentes de verdad** (si algo no coincide, mandan estas, no este texto):

| Qué | Dónde |
|---|---|
| Servicios systemd | `systemctl list-units --type=service` |
| Procesos PM2 | `pm2 list` |
| Tareas del sistema operativo | `crontab -l` |
| Tareas de Celery | `server/tasks/__init__.py` → `app.conf.beat_schedule` |
| Despliegue del portal | `portal-direccion-mme/scripts/deploy.sh` |
| Latidos del sistema | `server/domain/services/latidos_service.py` |

---

## 0. Estado actual (verificado el 12-dic-2026)

> **Sesión de mantenimiento del 12-dic-2026:** se detuvieron 18 procesos de ETL colgados (el más
> antiguo de 184 días); el cron de métricas y anomalías quedó en 4 corridas diarias
> (`0 0,6,12,18`) con `timeout 30 min` y `flock`, y la transmisión también. journald quedó en
> 477 MB, la caché de apt en 28 KB y el disco en 111 GB usados. Los 14 servicios de aplicación
> quedaron activos, el portal/API/tablero en 200 y los latidos en 23/24 (el único rojo es la
> Senda, esperando a XM).

- **Dominio público vigente:** `portaldireccionenergia.minenergia.gov.co`. Los dominios
  `portaldireccionee` ya no resuelve; `portalenergetico` sigue vivo como portal legado (200 por
  el WAF, con certificado de origen vencido) y no debe compartirse. nginx conserva sus bloques, pero no
  se comparten enlaces con ellos.
- **App móvil EnergIA:** Capacitor 7, versión **1.0.0 firmada**, con uso sin conexión y
  distribución directa (no está en tienda). El manual único de accesos y uso es el de
  `documentacion-tecnica/manual tecnico/` (versión diciembre 2026).
- **Hidrocarburos:** oculto en la navegación y el carrusel por `HIDROCARBUROS_VISIBLE = false`
  (`portal-direccion-mme/src/lib/featureFlags.ts`). El contenido no se borró: el ETL de SICOM y
  los datos en PostgreSQL siguen activos, y la extracción es **directa por XMLA** contra los
  cubos de SICOM (`server/etl/etl_sicom_olap.py`).
- **Informe Semanal de Dirección de Energía:** se genera el viernes a las 07:00 y se envía a las
  08:00; además de PDF y correo, se consulta como **tablero nativo** en
  `/informe-direccion-energia` del portal.
- **Informes PDF de tableros:** `server/domain/services/portal_report_service.py` genera los
  **13 tableros** (`supervision`, `presupuesto`, `contratos-or`, `fenoge`, `comunidades`,
  `subsidios`, `colombia-solar`, `energia`, `pagos`, `validaciones`, `detalle-empresas`,
  `predicciones`, `ipem`). `_full_html()` agrega **«Elaboró: Melissa Cardona Navarro»** en el
  encabezado. Los cuatro informes de Comunidades (Contratos OR, Fenoge, Comunidades y Colombia
  Solar) usan el tema `pdf-ce`. El generador **siempre jala datos del día**: el PDF debe
  descargarse el día del corte que se quiera reportar.

---

## 1. Servicios y puertos

| Servicio | Puerto | Unidad | Qué hace |
|---|---|---|---|
| Portal web (Next.js) | `localhost:3001` | PM2 `portal-mme` | Interfaz web y vistas móviles; nginx es la única entrada pública |
| API REST (FastAPI) | `localhost:8000` | `portal-api` | Endpoints `/api/v1/*`, autenticados con `X-API-Key` |
| Tablero Dash (legado) | `localhost:8050` | `dashboard-mme` | 17 tableros analíticos heredados, servidos con gunicorn |
| Celery worker | — | `celery-worker`, `celery-worker@1`, `celery-worker@2` | Ejecuta ETL, informes y tareas de IA |
| Celery beat | — | `celery-beat` | Programa las tareas de `beat_schedule` |
| Celery Flower | `localhost:5555` | `celery-flower` | Panel de monitoreo de Celery |
| MLflow | `localhost:5000` | proceso propio | Registro de experimentos de ML; **hoy no está en ejecución** (verificado 2026-12-12) y no es crítico para el portal |
| Bot de Telegram | — | `telegram-polling` | Long polling; **no** usar webhook, rompe el bot real |
| Bot de WhatsApp | `localhost:8001` | `whatsapp-bot` | Instalado; sin tráfico real |
| PostgreSQL 16 | `localhost:5432` | `postgresql@16-main` | Base `portal_energetico` (11 esquemas) |
| Redis | `localhost:6379` | `redis-server` | Caché y candados de idempotencia (DB 1) |
| nginx | `80` / `443` | `nginx` | Proxy inverso y TLS; publica el portal y la API |

> El servicio Next.js de producción escucha en el **puerto 3001**. El 3000 también está
> declarado en nginx como entrada heredada, y `npm run dev` lo usa. La API, el tablero Dash y el portal están atados a
> loopback: no se alcanzan desde fuera del servidor salvo por nginx.

---

## 2. Tareas programadas

En este servidor conviven **dos planificadores distintos**: el cron del sistema operativo y
Celery Beat. No son intercambiables.

### 2.1 Cron del sistema operativo

`crontab -l` tiene **39 entradas** al 12-dic-2026. Resumen por grupo:

| Horario | Qué corre | Log |
|---|---|---|
| Diario 06:30 | `etl_transmision.py --days 7 --clean` | `logs/etl/transmision.log` |
| Cada 6 h (min 0; timeout 30 min + flock) | `etl_todas_metricas_xm.py --dias 7` | `logs/etl_postgresql_cron.log` |
| Cada 6 h, min 35/40/45/50 | Métricas derivadas: comercial, restricciones, pérdidas, PNT y `metrics_hourly` | `logs/etl/*_cron.log` |
| Cada 6 h (min 0; timeout 30 min + flock) | `etl_anomalies_pnt.py` (Isolation Forest) | `logs/etl/anomalies_pnt_cron.log` |
| Cada 3 días 02:30 | `actualizar_predicciones.sh` (reentrenamiento) | — |
| Diario 01:15 | `refrescar_balance_oferta_demanda_diario.py` | `logs/balance_oferta_demanda_diario.log` |
| Diario 04:02 | `etl_sharepoint_sync.py` (8 Excel de SharePoint) | `logs/etl_sharepoint_sync.log` |
| Cada 5 min | `etl_sharepoint_watcher.py` | `logs/sp_watcher.log` |
| Cada 5 min | `etl_informes_diarios_watcher.py` | `logs/informes_diarios_watcher.log` |
| Cada 15 min | `monitor_sp_watcher.sh` (healthcheck del watcher) | `logs/` |
| Diario 04:30 | `scripts/ontologia/refresh_ontologia.py` | `logs/etl/ontologia_refresh.log` |
| Diario 05:00 / 05:10 | NASA POWER irradiancia / precipitación | `logs/etl/nasa_*_cron.log` |
| Diario 05:20 | `etl_condicion_riesgo.py` (SIMEM) | `logs/etl/condicion_riesgo_cron.log` |
| Diario 06:30 | `etl_commodities_larepublica.py` (WTI/BRENT) | `logs/etl/commodities_larepublica_cron.log` |
| Diario 10:30 | `etl_senda_referencia.py --pdf-diario` | `logs/etl/senda_referencia_pdf_cron.log` |
| Diario 12:30 | `etl_despacho_diario.py` | `logs/etl/despacho_diario_cron.log` |
| Diario 22:00 | `monitor_predictions_quality.py` | `logs/etl/quality_monitor.log` |
| Lun–sáb 13:30 / 13:35 / 13:40 | Cubos OLAP de SICOM: agentes, capacidad y compras | `logs/etl/sicom_olap_cron.log` |
| Domingos 13:30 | `etl_sicom_olap.py --todas` (recarga completa) | `logs/etl/sicom_olap_cron.log` |
| Domingos 03:00 | `pg_dump` de `metrics` (retención 28 días) | `logs/backup_metrics.log` |
| Domingos 03:15 | Limpieza de informes ejecutivos diarios (>30 días) | `logs/cleanup_informes.log` |
| Domingos 03:30 | `etl_ideam.py --dias 10` | `logs/etl/etl_ideam_cron.log` |
| Domingos 04:00 | `cleanup_predictions_history.py` | `logs/cleanup_predictions_history.log` |
| Domingos 04:30 | `backup_postgres_completo.sh` (11 esquemas, retención 30 días) | `logs/backup_completo.log` |
| Día 1, 04:00 | `backfill_sistema_metricas.py --dias 90` | `logs/backfill_mensual.log` |
| Día 13, 02:00 | `etl_oni.py` + reentrenamiento | `logs/etl/oni_cron.log` |
| Día 16, 03:00 | `etl_pdo_soi.py` + reentrenamiento | `logs/etl/pdo_soi_cron.log` |
| Día 20, 03:00 | `etl_gmst.py` + reentrenamiento | `logs/etl/gmst_cron.log` |
| Cada 5 min | `monitor_api.sh`, `monitor_portal.sh`, `monitor_portalenergetico.sh` | varios |
| `@reboot` | `pm2 resurrect --update-env` | `~/.pm2/logs/resurrect.log` |

El detalle línea por línea está en `docs/CRON_JOB_ETL_POSTGRESQL.md`. Si ese documento y
`crontab -l` difieren, manda `crontab -l`.

### 2.2 Celery Beat

| Horario (COT) | Tarea | Qué hace |
|---|---|---|
| Cada 6 h | `etl_incremental_all_metrics` | Refuerzo incremental XM → PostgreSQL |
| Cada 30 min | `check_anomalies` | Anomalías del SIN y datos congelados |
| Diario 03:00 | `clean_old_logs` | Limpieza de logs |
| **Viernes 07:00** | `generar_informe_direccion_energia` | Genera el Informe Semanal (HTML, PDF y JSON) |
| **Viernes 08:00** | `enviar_informe_direccion_energia` | Envía el Informe Semanal por correo y Telegram |
| Diario 08:30 | `send_daily_generate` | Informe ejecutivo diario |
| Diario 08:35 | `enviar_informe_diario_push` | Push FCM a la app EnergIA |
| Diario 08:45 | `generar_diagnosticos_homeslider` | Diagnósticos del slider del inicio |
| Diario 10:00 | `calcular_cu_diario` | Costo Unitario y pérdidas no técnicas |
| Lunes 01:15 / 01:30 | `actualizar_pdo_soi` / `actualizar_oni` | Índices climáticos NOAA |
| Lunes 02:15 | `refresh_senda_referencia` | Reaplica la Senda CREG vigente y avisa si XM no publicó |
| Dom/Mié/Sáb 02:00 | `regenerar_predicciones` | Reentrenamiento del ensemble |
| 1.er domingo 03:30 | `ejecutar_backtests_predicciones` | Backtest riguroso mensual |
| Diario 07:00 / 12:00 / 19:00 | `refresh_news_cache` | Noticias del sector |
| 11:40 / 15:40 / 19:40 | `vigilar_senda_oficial_xm` | Vigila la publicación del XLSX oficial de XM |
| Día 1, 03:00 | `refresh_precios_escasez` | Precios PEI/PE/PES |
| Cada 5 min | `verificar_vistas_ontologia` | Repara vistas materializadas si un ETL las tumba |
| **06:10 / 14:10 / 22:10** | `revisar_latidos` | 23 chequeos de salud del sistema |
| Lunes 06:00 | `verificar_sincronia_umbrales` | Compara umbrales Python ↔ TypeScript |

---

## 3. Despliegue

### 3.1 Portal web (Next.js)

**Un solo comando, desde `portal-direccion-mme/`:**

```bash
./scripts/deploy.sh
```

Qué hace, en orden:

1. Exige un árbol git limpio (o `DEPLOY_SIN_VERIFICAR=1` para una emergencia).
2. Compila en `.next.staging`, no sobre `.next`: el portal sigue en línea durante el build.
3. Hace *swap* atómico: `.next` → `.next.bak.<fecha>` y `.next.staging` → `.next`.
4. Reinicia PM2 y espera `/api/health/` en el puerto 3001.
5. Verifica 9 APIs críticas y los recursos estáticos con `check-assets.sh`.
6. Si los recursos estáticos quedan rotos, revierte al build anterior.
7. Conserva los 5 respaldos `.next.bak.*` más recientes y borra los anteriores.

**Nunca** ejecutar `rm -rf .next && npm run build` en producción. Ese patrón dejó la página en
blanco en junio y septiembre de 2026. El hook `postbuild` reinicia PM2 como red de seguridad,
pero el camino correcto es `deploy.sh`.

### 3.2 Backend (FastAPI, Dash, Celery, bots)

El backend corre desde el código en disco: **no hay paso de build**. El orden obligatorio es:

1. Confirmar y subir el cambio (commit) en `server/`.
2. `cd sesiones_mantenimiento/2026-11-23 && ./91_reiniciar.sh estado`
3. Si no hay tareas de Celery en ejecución y no hay `.py` sin commit:
   `./91_reiniciar.sh reiniciar`

El script reinicia **6 servicios** en tres grupos (Celery; API y bot de Telegram; Dash y bot de
WhatsApp) y verifica que la API y el tablero vuelvan a responder. Se niega a reiniciar si hay
código modificado sin commit: reiniciar antes de commitear fue justo lo que dejó servicios
corriendo código viejo el 20-nov-2026.

Evitar reiniciar a las 06:00, 07:00, 08:00–08:45 y los viernes 07:00–08:15 (informes).

### 3.3 nginx

```bash
sudo nginx -t
sudo systemctl reload nginx
```

`nginx -t` sin `sudo` falla por permisos de la llave TLS; no es un error de configuración.

---

## 4. Alertas y avisos técnicos

### 4.1 A quién llegan

Desde la migración `050_avisos_tecnicos_solo_a_desarrollo.sql`, los destinatarios tienen dos
interruptores independientes:

| Columna | Qué autoriza |
|---|---|
| `recibir_alertas` | Alertas del **estado del SIN** (embalses, demanda, precio, estrés térmico) |
| `recibir_tecnicas` | Avisos de **salud de la plataforma** (latidos, ETL caído, datos congelados, configuración) |

`recibir_tecnicas` viene en `FALSE` por defecto: solo desarrollo los recibe. Camilo Táutiva
recibe únicamente los informes. El asunto del correo distingue los tres casos:

- `⚠️ Alerta Energética [CRITICO|ALERTA|…]` — estado del SIN.
- `🔧 Aviso técnico del portal` — salud de la plataforma.
- `⚡ Informe Ejecutivo Diario` — informe.

### 4.2 Qué hacer según el aviso

| Aviso | Qué significa | Primer paso |
|---|---|---|
| **Latidos del sistema** (`🫀`) | Uno de los 23 chequeos lleva más tiempo del esperado sin producir | Leer el detalle: dice qué tabla, log o servicio. Revisar primero el log del ETL o el `systemctl status` del servicio |
| **ETL caído o bloqueado** | Un ETL no terminó o quedó retenido | Revisar su log en `logs/etl/`; no relanzarlo a mano sin mirar si hay una instancia corriendo |
| **Datos congelados** | Una serie dejó de avanzar | Confirmar si la fuente publicó; si la fuente está caída, es falla externa, no bug propio |
| **Código viejo** | Un servicio arrancó antes del último commit | Commitear primero, después `91_reiniciar.sh reiniciar` |
| **Discrepancia de umbrales** | Python y TypeScript clasifican distinto | Revisar `scripts/verificar_sincronia_umbrales.py` y corregir la fuente que quedó atrás |
| **Margen de la Senda CREG** | La curva oficial se agota en pocos días | Esperar la publicación de XM (se vigila 11:40, 15:40 y 19:40) o cargarla con `sesiones_mantenimiento/2026-11-23/15_senda.sh` |
| **Watcher de SharePoint** | Pasó más de 30 min sin una verificación real | Revisar `logs/sp_watcher.log`; el healthcheck lo reinicia solo |
| **Informe Semanal no enviado** | Un viernes no salió el informe | Revisar `tasks/informe_de_tasks.py` y el estado `.ultimo_envio.json`; el latido avisa a las 192 h |

### 4.3 Los 23 latidos

Se revisan a las 06:10, 14:10 y 22:10:

- **9 de tablas y pipelines:** anomalías PNT, motor de alertas, métricas XM, predicciones,
  calidad de predicciones, pérdidas detalladas, Senda CREG, Costo Unitario y linaje de ontología.
- **1 de cobertura:** margen futuro de la Senda CREG.
- **7 de logs y archivos de estado:** ETL de XM, anomalías PNT, Senda, calidad de predicciones,
  watcher de informes XM, watcher de SharePoint y envío del Informe Semanal.
- **6 de servicios:** `portal-api`, `dashboard-mme`, `celery-beat`, `celery-worker`,
  `telegram-polling` y `whatsapp-bot`.

La lista exacta, con umbrales y consultas SQL, está en
`server/domain/services/latidos_service.py`.

---

## 5. Logs

| Qué | Ruta |
|---|---|
| API (systemd) | `/var/log/portal-api.log` (`journalctl -u portal-api`) |
| Tablero Dash | `journalctl -u dashboard-mme` |
| Portal Next.js | `pm2 logs portal-mme` (y `~/.pm2/logs/`) |
| Celery | `journalctl -u celery-worker -u celery-beat` |
| ETL de XM | `server/logs/etl_postgresql_cron.log` |
| ETL por tarea | `server/logs/etl/*.log` |
| **ETL de SharePoint (vigente)** | `server/logs/etl_sharepoint_sync.log` |
| Watcher de SharePoint | `server/logs/sp_watcher.log` |
| Watcher de informes XM | `server/logs/informes_diarios_watcher.log` |
| nginx | `/var/log/nginx/access.log`, `/var/log/nginx/error.log` |

> `server/logs/etl/sharepoint_sync_cron.log` **no** es el log de diagnóstico del ETL de
> SharePoint: el proceso que escribe ahí ya no es el que se usa. Para diagnosticar SharePoint,
> usar `etl_sharepoint_sync.log`. "Sin cambios" en ese ETL no es un fallo.

---

## 6. Respaldos y restauración

### 6.1 Qué se respalda hoy

| Respaldo | Frecuencia | Retención | Dónde |
|---|---|---|---|
| Tabla `metrics` | Domingos 03:00 | 28 días | `server/backups/database/metrics_*.dump` |
| Base completa (11 esquemas) | Domingos 04:30 | 30 días | `server/backups/database/completo_portal_energetico_*.dump` |
| Fuentes Excel | Al procesarse | Histórico | `server/data/historico_fuentes/` |
| Build anterior del portal | Cada despliegue | 5 versiones | `portal-direccion-mme/.next.bak.*` |

Los respaldos de la base viven **en el mismo disco del servidor**: no son una copia externa.
El plan de diciembre fija el respaldo final para el **31-dic-2026**, con copia descargada a un
PC y subida al OneDrive del Ministerio. Los `.env` no van en claro: se excluyen y se listan por
nombre en este documento, o el archivo se cifra.

### 6.2 Restaurar la base

Nunca restaurar sobre `portal_energetico` en caliente sin una copia del estado actual. El
procedimiento seguro es restaurar primero en una base nueva y comparar:

```bash
# 1. Ver el contenido del respaldo sin restaurar
pg_restore -l server/backups/database/completo_portal_energetico_AAAAMMDD_HHMMSS.dump | less

# 2. Restaurar en una base de prueba
createdb -U postgres portal_energetico_restore
pg_restore -U postgres -h localhost -d portal_energetico_restore \
  --no-owner server/backups/database/completo_portal_energetico_AAAAMMDD_HHMMSS.dump

# 3. Comparar conteos y fechas máximas contra producción antes de decidir
```

`pg_restore -c` (limpiar objetos antes de restaurar) solo se usa con una copia verificada y
ventana de mantenimiento aprobada.

### 6.3 Restaurar archivos de una limpieza

Los scripts de limpieza de esta sesión guardan un `tar` en
`~/respaldo_limpieza_2026-12-12/`. Para devolver todo:

```bash
sesiones_mantenimiento/2026-12-12-limpieza-documentacion/salida/herramientas/restaurar_lote1.sh
```

---

## 7. Credenciales y secretos — por nombre y ubicación

**Nunca se copian valores a documentos, correos, commits ni al historial de la sesión.** Esta
lista dice qué existe y dónde vive, para poder rotarlo o pedirlo, no para usarlo.

| Archivo (existe; contenido excluido de inventarios y parches) | Qué guarda |
|---|---|
| `server/.env` | Base de datos, API, SMTP, Telegram, Microsoft Graph, SICOM y llaves de IA |
| `portal-direccion-mme/.env.local` | Conexión del portal a PostgreSQL y a la API del backend |
| `server/whatsapp_bot/.env` | Token y configuración del bot de WhatsApp |
| `~/.pgpass` | Credencial de PostgreSQL para tareas locales |
| `~/.energia-release/` | Llave de firma y propiedades del APK de EnergIA (permisos 600) |
| `~/.deepseek_key` | Llave de DeepSeek usada por herramientas locales (permisos 600) |
| `~/.claude.json` | Configuración local de Claude Code, incluidos servidores MCP |

Variables por nombre, según el código (no se listan valores):

- **Base de datos:** `PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER`, `PGPASSWORD`, `POSTGRES_*`.
- **API del portal:** `API_KEY`, `MME_INSPECTION_API_KEY`, `BACKEND_API_KEY`.
- **Correo:** `SMTP_SERVER`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `EMAIL_FROM_NAME`.
- **Telegram:** `TELEGRAM_BOT_TOKEN`.
- **Microsoft Graph / SharePoint:** `MS_CLIENT_ID`, `MS_TENANT_ID`, `MS_CLIENT_SECRET`.
- **SICOM (XMLA):** `SICOM_XMLA_USER`, `SICOM_XMLA_PASSWORD`.
- **IA:** `GROQ_API_KEY`.
- **Infraestructura:** `REDIS_URL`, `VAULT_KEY`.

### 7.1 Traspaso y rotación — preguntas para la supervisión

No se decide aquí; se pregunta y se deja constancia de la respuesta:

1. ¿Los repositorios `Portal-MME-Backend` y `Portal-MME-Frontend` deben migrarse de la cuenta
   personal actual a una organización o cuenta institucional? ¿Quién conserva la titularidad?
2. ¿Se creará un repositorio privado para `EnergIA-App`? Hoy la app tiene commits locales pero
   **no tiene remoto**: si se pierde la carpeta, se pierde la versión firmada.
3. ¿Quién será el titular del bot de Telegram y de su token cuando termine el contrato? ¿Se
   transfiere el bot o se crea uno nuevo?
4. ¿Las llaves de IA (`GROQ_API_KEY` y las de otros proveedores) son personales o
   institucionales? ¿Se revocan al cierre?
5. ¿Los certificados TLS de los dominios del Ministerio se renuevan por certbot en este
   servidor? ¿Quién recibe el aviso si falla la renovación?
6. ¿La llave de firma de EnergIA (`~/.energia-release/`) queda en custodia de la Entidad? Sin
   ella no se pueden publicar actualizaciones que se instalen sobre la 1.0.0.
7. ¿La cuenta de servicio de SICOM y la credencial de Microsoft Graph son personales o
   institucionales? Hoy el ETL de SICOM usa una credencial personal; hay una solicitud de cuenta
   de servicio pendiente con SICOM.
8. ¿Quién conserva el acceso a `~/.pgpass` y a la base `portal_energetico` después del cierre?

---

## 8. Verificación rápida

```bash
# Servicios
systemctl is-active portal-api dashboard-mme celery-beat celery-worker \
  celery-worker@1 celery-worker@2 celery-flower telegram-polling whatsapp-bot \
  postgresql@16-main redis-server nginx
pm2 list

# Salud HTTP (solo lectura)
curl -s -o /dev/null -w '%{http_code}\n' http://localhost:3001/api/health/
curl -s -o /dev/null -w '%{http_code}\n' http://localhost:8000/openapi.json
curl -s -o /dev/null -w '%{http_code}\n' http://localhost:8050/

# Estado de los servicios que vigilan los latidos y de los .py sin commit
cd sesiones_mantenimiento/2026-11-23 && ./91_reiniciar.sh estado
```

Los tres códigos deben ser 200.

---

## 9. Documentos relacionados

- `server/RUNBOOK_PRODUCCION.md` — detalle de API, endpoints de monitoreo y base de datos.
- `server/docs/CRON_JOB_ETL_POSTGRESQL.md` — crontab línea por línea.
- `server/docs/INVENTARIO_SERVICIOS.md` — servicio, puerto, unidad, responsable y salud.
- `server/docs/SICOM_HIDROCARBUROS.md` — extracción directa de los cubos SICOM por XMLA.
- `portal-direccion-mme/AGENTS.md` — reglas de desarrollo y despliegue del frontend.
- `sesiones_mantenimiento/PLAN_ORGANIZACION_SERVIDOR_diciembre.md` — organización pendiente.
