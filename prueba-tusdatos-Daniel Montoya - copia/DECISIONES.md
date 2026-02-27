# DECISIONES — ETL, Matching y Calidad de Listas de Sanciones

---

# PARTE 1 — Pipeline ETL

## 1. Alcance

Se implementó un pipeline ETL en Python que:

- Descarga cada fuente desde su endpoint oficial con manejo de errores y reintentos.
- Parsea formatos heterogéneos (XML, ZIP/CSV, JSON y HTML/JS-rendered).
- Normaliza todos los registros a un esquema canónico único.
- Estandariza nombres, fechas y países.
- Detecta cambios entre corridas (`new / modified / unchanged / deleted`) usando `hash_contenido`.
- Consolida el estado actual en una base SQLite (`analytics.db`).
- Genera un reporte detallado por corrida con métricas y tiempos.

Fuentes integradas:

- OFAC — SDN (XML)
- UN — Consolidated List (XML)
- EU — Financial Sanctions (XML)
- FCPA — Enforcement Actions (JSON)
- PACO_DISC — SIRI sanciones disciplinarias (ZIP → CSV)
- PACO_PENAL — sanciones penales (CSV)
- WORLD_BANK — Debarred Firms & Individuals (HTML/endpoint JSON)

El pipeline es idempotente y re-ejecutable sin duplicar registros.

---

## 2. Esquema canónico

Cada registro se transforma a:

- `fuente`
- `source_uid` (identificador estable por fuente)
- `id_registro` (UUIDv5 determinístico)
- `tipo_sujeto`
- `nombres`
- `apellidos`
- `aliases_json`
- `fecha_nacimiento`
- `nacionalidad_json`
- `numero_documento`
- `tipo_sancion`
- `fecha_sancion`
- `fecha_vencimiento`
- `activo`
- `fecha_ingesta`
- `hash_contenido`

Clave natural: `(fuente, source_uid)`  
Identificador estable: `id_registro = UUIDv5(fuente:source_uid)`

---

## 3. Normalización

### Nombres
- Mayúsculas
- Sin tildes
- Espacios colapsados
- Separación de apellido solo si el formato lo permite

### Fechas
- Convertidas a ISO-8601
- Si el formato no es confiable → `null`

### Listas JSON
- `aliases_json` y `nacionalidad_json` siempre almacenadas como listas válidas
- Ordenadas antes del hash para evitar falsos `modified`

---

## 4. Detección de cambios

Se calcula `hash_contenido` excluyendo campos volátiles.

Por cada fuente se clasifican registros como:

- `new`
- `modified`
- `unchanged`
- `deleted` (se marca `activo=0`)

Esto permite actualización incremental y auditoría por `run_id`.

---

## 5. Base analítica

SQLite (`analytics.db`) con:

- `runs`
- `sanctions`
- `sanctions_changes`

Upserts con `ON CONFLICT`.  
Carga en batch y transacciones para consistencia.

---

## 6. Decisiones específicas por fuente

### OFAC
- `source_uid`: `<uid>`
- Parse XML con `ElementTree`

### UN
- `source_uid`: `DATAID`
- Manejo dinámico de namespaces

### EU
- `source_uid`: `logicalId` / `euReferenceNumber`
- Parse robusto ignorando namespace

### FCPA
- Paginación con `from/size`
- `source_uid`: `id`

### PACO_DISC
- ZIP oficial
- Parse robusto aunque no tenga header
- `source_uid`: número_documento o fallback determinístico

### PACO_PENAL
- CSV
- `source_uid` compuesto determinístico

### WORLD_BANK
La tabla pública se renderiza vía JS.  
Se consume directamente el endpoint JSON real.

Se implementó:
- Paginación simulada interna
- Cálculo de páginas
- Hash determinístico por combinación estable de campos

---

# PARTE 2 — Base sintética y motor de matching

## 1. Base sintética de terceros

Se genera una base de **10.000 terceros**:

- ~9.200 limpios
- ~800 con match deliberado verificable

Archivo:
```
data/terceros/terceros_sinteticos.csv
```

Se genera además:
```
data/terceros/terceros_matches_manifest.json
```

El manifest contiene la trazabilidad de cada tercero plantado.

---

## 2. Tipos de match generados

- EXACT_NAME
- TYPO (1 carácter diferente o transposición)
- PARTIAL_NAME
- ALIAS_STYLE (reordenamiento)
- DOC_NUMBER

Los 800 casos se basan en registros reales de `PACO_DISC`.

---

## 3. Motor de matching

Implementado en `pipeline/matching/matching_engine.py`.

### Capacidades

1. Match exacto por documento.
2. Match exacto por nombre.
3. Match por alias.
4. Match fuzzy por nombre.

### Algoritmo fuzzy

Se utiliza **RapidFuzz WRatio** porque:

- Es más robusto que Levenshtein puro.
- Maneja mejor variaciones, reordenamientos y nombres parciales.
- Reduce falsos negativos en escenarios reales.

Se usa bloqueo híbrido:
- Prefijo 3 caracteres
- Índice por primer y último token
- Fallback pool controlado

Se soportan:
- Threshold configurable
- Threshold diferenciado por tipo de sujeto
- Zona gris
- Top-K candidatos
- Dedupe (mejor match por tercero)

---

## 4. Métricas de matching

Se calculan:

- `precision`
- `recall`
- `false_positives_est`
- `false_negatives`
- Distribución de scores
- Tiempo total
- Registros por segundo

Validación contra los ~800 plantados mediante comparación contra DB.

---

# PARTE 3 — Calidad, monitoreo y actualización

## 1. Reglas de calidad implementadas

Se implementaron 8 reglas:

- R001: `fuente` no puede ser nula
- R002: `source_uid` no puede ser nulo
- R003: Ninguna fuente activa puede quedar con 0 registros
- R004: `aliases_json` debe ser lista JSON válida
- R005: `fecha_sancion` no puede ser futura
- R006: `hash_contenido` único por `(fuente, source_uid)`
- R007: `id_registro` único globalmente
- R101: Integridad referencial de alertas de matching

Se genera:
```
reportes/quality_report.json
```

El proceso falla si alguna regla ERROR no pasa.

---

## 2. Estrategia de actualización

### Frecuencia

- OFAC / UN / EU / WORLD_BANK: diaria
- PACO_DISC / PACO_PENAL: diaria o semanal
- FCPA: semanal

### Detección de nueva versión

- Uso de `ETag` o `Last-Modified` si está disponible.
- Si no, hash SHA-256 del raw descargado.
- Si el fingerprint no cambia → se omite reprocesamiento.

---

## 3. Matching incremental

Cuando cambian sanciones:

- Se identifican registros `new` o `modified`.
- Se recalcula matching solo contra:
  - terceros con mismo documento
  - terceros en el mismo bloque de nombre
- No se reprocesa el universo completo.

Se puede persistir estado en `matching_results` para comparación entre corridas.

---

## 4. Notificación de nuevos positivos

Evento clave:
- Tercero que antes estaba limpio y ahora tiene match.

Se compara el estado actual contra el run anterior:

- NEW_MATCH
- RESOLVED
- SCORE_CHANGED

Se puede generar:
```
reportes/notifications_run_<id>.json
```

En producción podría integrarse con:
- Email
- Slack
- Webhook
- Cola de eventos

---


---

## 1. Métricas recolectadas

Por cada corrida se calculan:

### Ingesta
- Registros activos por fuente
- Registros `new / modified / deleted`
- Tasa de cambio por fuente (% vs corrida anterior)
- Tiempo total por fuente
- Tiempo total del pipeline

### Matching
- Total terceros procesados
- Alertas generadas
- Alertas por tipo_match
- Score promedio
- Distribución de scores
- Precision / Recall (si aplica)

Estas métricas permiten detectar anomalías operativas y degradaciones de calidad.

---

## 2. Alertas operacionales

Se definieron al menos 5 alertas con umbral y canal simulado.

### A1 — Fuente sin actualización
**Condición:** una fuente no presenta cambios en > N días  
**Umbral:** N configurable (ej: 3 días)  
**Canal:** log + archivo `alerts_operacionales.json`

---

### A2 — Fuente devuelve 0 registros
**Condición:** registros activos = 0  
**Severidad:** CRÍTICA  
**Canal:** log ERROR + flag en reporte

---

### A3 — Tasa de cambio anómala
**Condición:** tasa de cambio > X% respecto a media histórica  
**Ejemplo:** > 30% en una corrida  
**Objetivo:** detectar parse defectuoso o cambio estructural

---

### A4 — Aumento abrupto de matches
**Condición:** alertas generadas > 2x promedio histórico  
**Riesgo:** threshold mal calibrado o error en blocking

---

### A5 — Caída abrupta de matches
**Condición:** alertas generadas < 50% del promedio  
**Riesgo:** índice roto o cambio en normalización

---

### A6 — Tiempo de procesamiento fuera de rango
**Condición:** tiempo total > media + 3σ  
**Objetivo:** detectar degradación de performance

---

## 3. Linaje (Data Lineage)

Cada alerta de matching contiene:

- `id_tercero`
- `id_registro`
- `fuente`
- `source_uid`
- `documento_tercero`
- `documento_lista`

Con esto se puede rastrear:

Alerta → id_registro → sanctions (DB) → source_uid → registro original → archivo raw → URL original

Adicionalmente:
- `run_id` permite reconstruir exactamente el estado en que fue generada la alerta.
- `hash_contenido` permite verificar integridad histórica.

Esto asegura trazabilidad completa end-to-end.

---

# PARTE 4 — Preguntas de criterio técnico

---

## 1. Algoritmo de matching

### ¿Por qué RapidFuzz WRatio?

Elegí WRatio porque:

- Combina múltiples heurísticas (ratio, partial, token).
- Maneja mejor nombres con reordenamientos.
- Es más robusto que Levenshtein puro.
- Tiene excelente performance en Python.

### ¿Dónde fallaría?

- Nombres extremadamente cortos.
- Variaciones fonéticas fuertes (ej: “JHON” vs “JOHN”).
- Homónimos reales con mismo nombre pero diferente persona.

### ¿Cómo escalar a 10 millones de terceros?

No se puede hacer fuzzy naïve O(N×M).

Se requeriría:

- Blocking avanzado (trigramas, Soundex, Metaphone).
- Indexación invertida.
- Motor especializado (ElasticSearch con fuzzy queries).
- Posible uso de embeddings y ANN (FAISS).

La arquitectura cambiaría a distribuida.

---

## 2. Schema evolution (OFAC agrega campo nuevo)

El pipeline:

- No falla por campos adicionales (parse robusto).
- Solo mapea campos conocidos.
- El XML completo puede almacenarse opcionalmente en raw table.

Si se quiere incorporar el nuevo campo:

- Se agrega columna nullable.
- Se mantiene histórico intacto.
- No se rompe idempotencia porque `source_uid` no cambia.

Principio aplicado: backward compatibility + additive changes.

---

## 3. Falsos positivos vs falsos negativos

En compliance:

- **Falso negativo es más costoso.**
  Implica riesgo legal y reputacional.

Pero demasiados falsos positivos:
- Saturan al equipo.
- Generan fatiga operativa.

### Estrategia aplicada:

- Threshold calibrado con precision/recall.
- Zona gris configurable.
- `requiere_revision = True` en rango intermedio.
- Dedupe para evitar múltiples alertas por mismo tercero.

Proceso operacional:

1. Auto-aprobación de EXACTO_DOCUMENTO.
2. Revisión humana para zona gris.
3. Feedback loop para recalibrar umbral.

---

## 4. Acceso a datos por analista externo

Aunque las listas son públicas:

- El pipeline agrega normalización, trazabilidad y enriquecimiento.
- Eso constituye valor agregado.

Política propuesta:

- Entregar dataset derivado bajo acuerdo.
- Excluir metadatos internos (run_id, hashes).
- Mantener registro del request.
- Asegurar que no se exponga información sensible agregada.

Separar:
- Datos públicos originales
- Dataset enriquecido interno

---

## 5. Frecuencia vs costo (OFAC múltiples veces al día)

Estrategia balanceada:

- Polling cada X horas.
- Verificación rápida por `ETag` o hash antes de parsear.
- Solo si cambia → ejecutar ETL completo.
- Matching incremental solo para registros cambiados.

En producción se podría:

- Cachear XML raw.
- Ejecutar en contenedor serverless.
- Escalar horizontalmente si hay múltiples fuentes activas.

---
