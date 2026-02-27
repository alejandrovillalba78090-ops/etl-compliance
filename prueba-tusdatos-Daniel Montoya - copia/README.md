## Ejecutar
Requisitos: Python 3.10+

```bash
python run_pipeline.py --env local
```

```bash terceros
 python generate_terceros.py --db reportes/analytics.db --out-dir data/terceros --seed 42
```

```base ground_truth

python -m pipeline.matching.build_ground_truth --db reportes/analytics.db --manifest data/terceros/terceros_matches_manifest.json --out data/terceros/ground_truth.csv

```base matching y metricas

 python -m pipeline.matching.matching_engine --db reportes/analytics.db --terceros data/terceros/terceros_sinteticos.csv --out-alerts reportes/matching_alerts.csv --out-metrics reportes/matching_metrics.json --top-k 5 --threshold-natural 0.82 --threshold-juridica 0.88 --gray-min 0.80 --gray-max 0.88 --stop-after-doc-match --min-doc-len 5 --fallback-pool-limit 8000 --dedupe-output --scorer token_set_ratio --ground-truth data/terceros/ground_truth.csv