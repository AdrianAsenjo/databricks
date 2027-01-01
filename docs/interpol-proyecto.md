# Proyecto Buscados — Interpol (España)

Histórico propio de Red Notices de Interpol filtradas por España: quién está
buscado hoy, de qué se le acusa, desde cuándo, y quién desaparece de la lista
(presumiblemente capturado) y cuándo. Interpol no publica ese histórico ni
marca capturados: el aviso desaparece. Se construye con snapshots diarios y
un SCD2 en silver.

## Arquitectura

```
GitHub Actions (cron diario) ──▶ ADLS Gen2 bronze ──▶ Databricks Autoloader
   extrae de Interpol            JSON por fecha        cloudFiles → staging
                                                              │
                                          Delta silver SCD2 (MERGE row_hash)
                                                              │
                                                         gold / web
```

- **Ingesta en GitHub Actions**, no en Databricks ni ADF: Akamai devuelve
  `403 Access Denied` a las IP de Azure. El workflow
  `.github/workflows/ingest-interpol.yml` ejecuta
  `src/interpol/extract_interpol.py` a diario.
- **Código en Git, datos en Azure**: los JSON van al storage account en
  `bronze/dt=YYYY-MM-DD/avisos.json` dentro del contenedor `interpol`, no al repo. Storage account
  del proyecto: `esibex` (resource group `EN-JA`).
- **Subida con OIDC federado** GitHub → Azure, sin claves guardadas.
  Configurar en el repo las variables `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`,
  `AZURE_SUBSCRIPTION_ID`, `AZURE_STORAGE_ACCOUNT` y opcionalmente
  `AZURE_BRONZE_CONTAINER` (defecto `interpol`, ya existe en esibex). Sin ellas, el snapshot queda
  como artifact del workflow.
- **Extractor**: filtros `arrestWarrantCountryId=ES` (órdenes españolas) y
  `nationality=ES` (españoles buscados por otros países), paginación en bucle
  hasta cubrir el `total`, deduplicación por `entity_id`, validación
  recogidos = total y detalle de cada aviso (cargos, nacimiento, foto).
  El 2027-01-01 había 5 avisos públicos por emisor y 9 por nacionalidad.
- **Silver SCD2** (`src/interpol/silver_scd2.py`, job en
  `resources/interpol_silver_job.yml`): Autoloader detecta ficheros nuevos;
  la detección de cambios la hace el MERGE comparando `entity_id` + `row_hash`.
  Tabla `dim_interpol`. Versión vigente con `valid_to = 9999-12-31`;
  la primera versión nace con `valid_from` = 1 de enero del año del aviso
  (p. ej. Antonio Anglés, 1993); cambios y desaparecidos se cierran con
  `valid_to` = último día visto. Sin `closure_reason`: el cierre se
  deduce de `valid_to` e `is_current`.
  El snapshot completo diario es imprescindible para detectar desaparecidos.

## Legal y ética

- Datos públicos de Interpol, publicados para colaboración ciudadana:
  reutilizar con atribución y enlace a la ficha original.
- Un aviso rojo **no es una condena**: es petición de localización y
  detención provisional para extradición. Decir «buscado por…», nunca
  «culpable de…».
- Desaparecer de la lista no prueba captura: etiquetar «ya no figura como
  buscado».
- Nada de direcciones, familia, trabajo ni datos de víctimas.

## Fases

1. **MVP**: Interpol ES → bronze → silver SCD2. ← esta PR
2. Global: todos los países + FBI Wanted API + Europol Most Wanted.
3. Enriquecimiento: prensa para lugar/fecha del crimen, taxonomía de delitos.
4. Producto: web con buscador, ficha con línea de tiempo y estadísticas.
