# Inventario de servicios — Portal Dirección de Energía

**Elaboró:** Melissa Cardona Navarro · Dirección de Energía
**Última actualización:** 11 de diciembre de 2026

Servicio · puerto · unidad · responsable funcional · cómo se verifica que está sano.
Los comandos son de solo lectura. El procedimiento completo está en `docs/RUNBOOK.md`.

| Servicio | Puerto / socket | Unidad o proceso | Responsable funcional | Verificación de salud |
|---|---|---|---|---|
| Portal web Next.js | `localhost:3001` | PM2 `portal-mme` | Dirección de Energía (desarrollo) | `curl -s -o /dev/null -w '%{http_code}' http://localhost:3001/api/health/` → 200 |
| API REST FastAPI | `localhost:8000` | systemd `portal-api` | Dirección de Energía (desarrollo) | `curl http://localhost:8000/openapi.json` → 200; `curl http://localhost:8000/health` |
| Tablero Dash (legado) | `localhost:8050` | systemd `dashboard-mme` (gunicorn) | Dirección de Energía (desarrollo) | `curl -s -o /dev/null -w '%{http_code}' http://localhost:8050/` → 200 |
| Celery worker | — | systemd `celery-worker`, `celery-worker@1`, `celery-worker@2` | Dirección de Energía (desarrollo) | `systemctl is-active celery-worker celery-worker@1 celery-worker@2`; `venv/bin/celery -A tasks inspect active` |
| Celery beat | — | systemd `celery-beat` | Dirección de Energía (desarrollo) | `systemctl is-active celery-beat`; latido `alertas_historial` (cada 30 min) |
| Celery Flower | `localhost:5555` | systemd `celery-flower` | Dirección de Energía (desarrollo) | `curl -s -o /dev/null -w '%{http_code}' http://localhost:5555/` |
| MLflow (proceso propio) | `localhost:5000` | proceso propio, sin unidad systemd | Dirección de Energía (desarrollo) | `curl -s -o /dev/null -w '%{http_code}' http://localhost:5000/` — hoy no está en ejecución (verificado 2026-12-12) |
| Bot de Telegram | — | systemd `telegram-polling` | Dirección de Energía (desarrollo) | `systemctl is-active telegram-polling`; el bot responde a `/start` |
| Bot de WhatsApp | `localhost:8001` | systemd `whatsapp-bot` | Dirección de Energía (desarrollo) | `systemctl is-active whatsapp-bot`; hoy sin tráfico real |
| PostgreSQL 16 | `localhost:5432` | systemd `postgresql@16-main` | Dirección de Energía / TI del Ministerio | `systemctl is-active postgresql@16-main`; `pg_isready -h localhost -p 5432` |
| Redis | `localhost:6379` | systemd `redis-server` | Dirección de Energía (desarrollo) | `redis-cli ping` → `PONG` |
| nginx | `80`/`443` | systemd `nginx` | Dirección de Energía / TI del Ministerio | `sudo nginx -t`; `curl -sI https://portaldireccionenergia.minenergia.gov.co` → 200/301 |
| Supervisor de PM2 | — | systemd `pm2-admonctrlxm` | Dirección de Energía (desarrollo) | `systemctl is-active pm2-admonctrlxm`; `pm2 list` → `portal-mme` online |
| Zabbix Agent 2 | `10050` | systemd `zabbix-agent2` | TI del Ministerio (monitoreo) | `systemctl is-active zabbix-agent2`; `zabbix_agent2 -t system.uptime` |
| Certificados TLS | `443` | `certbot.timer` | TI del Ministerio | `systemctl list-timers certbot.timer`; `certbot certificates` |
| App móvil EnergIA | — | APK instalado en el teléfono | Dirección de Energía (desarrollo) | Abrir la app con y sin conexión; versión 1.0.0 firmada |

## Dependencias externas

| Fuente | Qué aporta | Cómo se detecta una caída |
|---|---|---|
| XM / SIMEM (pydataxm) | Métricas del SIN, embalses, precios, despacho | Latidos `metrics_xm`, `senda_referencia`; logs `etl_postgresql_cron.log` |
| SharePoint del Ministerio (Microsoft Graph) | 8 Excel de subsidios, comunidades, presupuesto, etc. | Latido `watcher_sharepoint`; `logs/etl_sharepoint_sync.log` |
| SICOM (cubos OLAP por XMLA) | Agentes, compras y capacidad de hidrocarburos | `logs/etl/sicom_olap_cron.log`; tableros de Hidrocarburos (ocultos al público) |
| IDEAM | Climatología | `logs/etl/etl_ideam_cron.log` |
| NASA POWER / NOAA | Irradiancia, precipitación, ONI, PDO/SOI, GISTEMP | Logs `logs/etl/nasa_*`, `oni_cron.log`, `pdo_soi_cron.log`, `gmst_cron.log` |
| Office 365 (SMTP) | Envío de informes y alertas | Logs de `informe_de_tasks.py`; reintentos SMTP escalonados |
| Telegram | Alertas y bot | `systemctl status telegram-polling`; logs de notificación |

## Notas

- El portal, la API y el tablero Dash escuchan solo en loopback. La única entrada pública es
  nginx, en los puertos 80 y 443.
- El puerto de producción del portal es **3001**. El 3000 solo se usa con `npm run dev`.
- `server/logs/etl/sharepoint_sync_cron.log` no es el log de diagnóstico vigente del ETL de
  SharePoint; usar `server/logs/etl_sharepoint_sync.log`.
- El detalle de tareas programadas está en `docs/RUNBOOK.md` §2 y en
  `docs/CRON_JOB_ETL_POSTGRESQL.md`.
