# Índice de documentación — Portal Dirección de Energía

**Actualizado:** 12-dic-2026 · **Mantiene:** Dirección de Energía

Este índice separa lo **vigente** (se usa para operar y desarrollar) de lo **histórico**
(evidencia de una fecha; no se reescribe). Al cambiar un documento vigente, actualizar su
fila y la fecha de este índice.

## Documentación vigente

| Documento | Para qué | Última revisión |
|---|---|---|
| `README.md` (raíz) | Mapa del servidor: proyectos, carpetas y reglas | 2026-12-12 |
| `CLAUDE.md` (raíz) | Reglas de trabajo de los asistentes de código | 2026-11-20 |
| `server/docs/RUNBOOK.md` | Operación diaria: servicios, tareas, despliegue, avisos, respaldos y credenciales por nombre | 2026-12-12 |
| `server/docs/INVENTARIO_SERVICIOS.md` | Servicio, puerto, unidad, responsable y salud | 2026-12-12 |
| `server/RUNBOOK_PRODUCCION.md` | Detalle de API, monitoreo y base de datos | 2026-12-12 |
| `server/README.md` | Guía del backend | 2026-12-12 |
| `server/AGENTS.md` | Reglas del repositorio del backend | 2026-11-29 |
| `server/docs/CRON_JOB_ETL_POSTGRESQL.md` | Las 39 entradas del crontab y su horario | 2026-12-12 |
| `server/docs/SICOM_HIDROCARBUROS.md` | Extracción directa de los cubos SICOM por XMLA | 2026-11-29 |
| `server/docs/METODOLOGIA_CU.md` | Metodología del Costo Unitario | 2026-09-01 |
| `portal-direccion-mme/README.md` | Guía del portal web | 2026-12-12 |
| `portal-direccion-mme/AGENTS.md` | Reglas del repositorio del portal | 2026-12-12 |
| `portal-direccion-mme/CLAUDE.md` | Reglas para asistentes en el portal | 2026-12-12 |
| `portal-direccion-mme/SKILL_PACK_V5.0.md` | Marco de diagnóstico y operación del frontend | 2026-12-12 |
| `portal-direccion-mme/PROPUESTA_MAESTRA.md` | Arquitectura y estado del portal | 2026-12-12 |
| `portal-direccion-mme/.knowledge/CODEMAP_COMPLETO.md` | Mapa de código y servicios | 2026-12-12 |
| `portal-direccion-mme/.knowledge/bff-patterns.md` y `data-sources.md` | Patrones del BFF y catálogo de fuentes | 2026-12-12 |
| `EnergIA-App/README.md` | Compilación y estado de la app móvil | 2026-12-12 |
| `documentacion-tecnica/manual tecnico/MANUAL TÉCNICO DE ACCESOS Y DE USO DE LA APLICACIÓN MÓVIL ENERGIA - VERSIÓN DICIEMBRE 2026.docx` | Manual único de accesos y uso de la app | 2026-12-10 |

## Documentación histórica (no se reescribe)

| Documento o carpeta | Qué conserva |
|---|---|
| `sesiones_mantenimiento/` | Planes, scripts, salidas y evidencias de cada sesión, por fecha |
| `server/docs/AUDITORIA_DOCUMENTACION_2026-09.md` | Auditoría documental de septiembre de 2026 |
| `server/docs/informes/` | Informes mensuales de actividades de 2026 |
| `documentacion-tecnica/manual tecnico/*VERSIÓN SEPTIEMBRE*` y `*VERSIÓN OCTUBRE*` | Versiones anteriores del manual y sus respaldos |
| `documentacion-tecnica/manual tecnico/*BORRADOR NOVIEMBRE*` | Borrador previo del manual móvil |
| `portal-direccion-mme/INFORME_BRECHAS_PALANTIR.md` | Informe de un incidente de septiembre de 2026 |
| `portal-direccion-mme/INFORME_DETALLADO_SISTEMA_ALERTAS.md`, `INFORME_LOGICA_ALERTAS_Y_SEMAFOROS.md`, `GUIA_ESTADOS_Y_ALERTAS_METRICAS.md` | Análisis del sistema de alertas (mayo-junio de 2026) |
| `EnergIA-App/docs/prompts-deepseek/` | Prompts y salidas de las tareas de desarrollo de la app |

## Reglas de higiene documental

1. Un documento histórico no se corrige: se marca con su fecha y se deja como evidencia.
2. Ningún documento vigente cita un dominio, puerto o versión sin verificarlo contra el
   servidor o el código.
3. Las credenciales se listan **por nombre y ubicación**, nunca por valor.
4. Este índice se actualiza en la misma sesión en que cambia un documento vigente.
