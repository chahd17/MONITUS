# MONITUS — Rapport technique : replay historique sur données réelles (NYC)

## 1) Périmètre

Ce livrable ajoute un **replay historique** autonome sur des observations réelles de santé publique (NYC Open Data / DOHMH). Il ne modifie pas la détection existante, les scénarios synthétiques, les modèles ML/fédérés, la canonicalisation, ni les preuves Hedera.

- Branche : `feature/finals-real-data`
- Base : `e7fc7a6bed806a4ad82cdd3bfc019e10a9bf8c91` (`master`)
- Composant standalone : `demo/historical_replay.py` (`render_historical_replay()`)

## 2) Source officielle

- Jeu de données : *Emergency Department Visits and Admissions for Influenza-like Illness and/or Pneumonia* (DOHMH NYC)
- ID Socrata : `2nwg-uqyg`
- API : `https://data.cityofnewyork.us/resource/2nwg-uqyg.json`
- Métadonnées : `https://data.cityofnewyork.us/api/views/2nwg-uqyg.json`
- Fréquence déclarée : données historiques ("Historical data"), pas de mise à jour continue.

Champs observés (vérifiés via API/métadonnées) :
- `extract_date` (date d'extraction)
- `date` (date d'observation)
- `mod_zcta` (zone résidentielle modifiée ZCTA, **pas un hôpital**)
- `total_ed_visits`
- `ili_pne_visits`
- `ili_pne_admissions`

Constats API (requêtes bornées, 2026-12-22) :
- Couverture observée (échantillons/API) : 2020-03-01 à 2022-12-03.
- Dernière extraction observée : 2022-12-05.
- Le dernier extrait (`2022-12-05`) contient 176 883 lignes, 1 008 dates, 178 ZCTA.
- Plusieurs `extract_date` existent pour une même date d'observation (ex. 2022-12-01 observée dans 3 extraits). Des révisions existent (ex. ZCTA 10029, 2022-12-01 : `ili_pne_visits` 29 puis 30 dans le dernier extrait). Cela impose une politique de snapshot déterministe.

## 3) Politique de snapshot et préparation

Politique retenue (déterministe) :
- **Un seul snapshot d'extraction** : `extract_date = 2022-12-05` (dernier snapshot disponible), ce qui évite le double comptage inter-snapshots.
- Déduplication par clé `(extract_date, date, mod_zcta)`.
- Toute duplication conflictuelle fait échouer la préparation (pas de choix silencieux).
- Les valeurs manquantes/supprimées/invalides ne sont **jamais** imputées à zéro.

Sélection (justifiée par qualité/couverture, pas par label) :
- Période : 2021-11-01 à 2022-01-31 (92 jours), saison respiratoire hivernale, couverture complète dans le snapshot retenu.
- 8 ZCTA résidentiels à volume ED élevé et couverture complète (92/92 jours) : 10029 (Manhattan), 10456/10457/10467 (Bronx), 11207/11212/11226 (Brooklyn), 11368 (Queens).
- Justification : couverture complète, zones géographiques variées, taille compacte, fenêtre incluant un historique de base (21 jours) + période analysée. La période contient une hausse respiratoire hivernale 2021-2022 visible dans les données ; aucun label d'épidémie n'est utilisé.

As-of / fuite temporelle :
- Le replay est **rétrospectif** sur un snapshot sélectionné.
- La contrainte "as-of" est respectée au niveau observation : le détecteur n'utilise que les 21 jours précédents (pas de futur). Le dataset étant historique/statique, on ne prétend pas à une prédiction temps réel.

## 4) Artefacts de données et reproductibilité

Fichiers :
- `data/real_world/nyc_ed_ili_pneumonia/nyc_ed_ili_raw.json` (brut API, borné)
- `data/real_world/nyc_ed_ili_pneumonia/nyc_ed_ili_prepared.csv` (préparé)
- `data/real_world/nyc_ed_ili_pneumonia/manifest.json` (provenance, requête, compteurs, hashes)

Commande de régénération (réseau requis) :
```bash
python3 scripts/prepare_nyc_ed_ili.py --download
```

Commande hors ligne (à partir du brut déjà versionné) :
```bash
python3 scripts/prepare_nyc_ed_ili.py
```

Empreintes SHA-256 (manifest) :
- CSV préparé : `d8446399dce2cf1c7c2efd9090bf21eb0ed25bdf1c9e19ae99948cbdaf8be230`
- JSON brut : voir `manifest.json` (`integrity.raw_sha256`)

Dimensions réelles préparées :
- 736 lignes
- 92 dates
- 8 ZCTA
- 0 doublon supprimé
- 0 doublon conflictuel
- 0 cellule manquante dans la sélection

## 5) Méthode de replay

Méthodes MONITUS réutilisées sans modification :
- `AnomalyDetector` (médiane + MAD, fenêtre glissante 21 jours, seuil 3.5, fuite temporelle impossible par construction)
- `RegionalDetector` (corroboration même date, >= 2 zones distinctes)
- `AlertVerifier` (persistance 2 jours sur fenêtre de 3 jours)

Adaptation indépendante (`ai_service/historical_replay.py`) :
- Unité géographique = ZCTA résidentiel (`ZCTA_XXXXX`), explicitement **non-hôpital**.
- Indicateur surveillé = taux ILI/pneumonie pour 100 visites ED (`ili_pne_visits / total_ed_visits * 100`), pour normaliser le volume ED variable.
- Les comptes bruts sont conservés pour affichage/audit.
- Les observations à dénominateur invalide sont exclues du calcul de taux et signalées (pas d'imputation).

## 6) Résultats réels (exécution locale)

Exécution sur le dataset préparé (config par défaut : fenêtre 21, seuil 3.5, corroboration >=2, persistance 2/3) :
- Zones analysées : 8
- Observations chargées : 736
- Jours-zone analysés : 568 (8 x 71, après fenêtre de base)
- Jours-zone anormaux : 24
- Jours avec signal régional : 6
- Jours `REQUIRES_REVIEW` : 5
- Jours `REGIONAL_SIGNAL_UNCONFIRMED` : 1
- Jours `ISOLATED_ANOMALY` : 5
- Problèmes qualité enregistrés : 0

Signaux représentatifs (calculés) :
- 2021-12-18 — REGIONAL_SIGNAL_REQUIRES_REVIEW (3 zones : ZCTA_10457, ZCTA_11207, ZCTA_11226)
- 2021-12-19 — REGIONAL_SIGNAL_REQUIRES_REVIEW (6 zones : ZCTA_10029, ZCTA_10456, ZCTA_10457, ZCTA_10467, ZCTA_11212, ZCTA_11226)
- 2021-12-20 — REGIONAL_SIGNAL_REQUIRES_REVIEW (2 zones : ZCTA_10467, ZCTA_11226)

Interprétation prudente : ces résultats sont des **signaux statistiques de surveillance** nécessitant investigation. Ce ne sont pas des épidémies confirmées.

## 7) Limites scientifiques

- ZCTA = zone résidentielle, pas hôpital, pas individu.
- Comptages ED ILI/pneumonie != diagnostics confirmés.
- Pas d'ajustement âge/population/politique de test/capacité hospitalière.
- Pas de vérité terrain (labels) : aucune sensibilité/spécificité/accuracy/F1 n'est revendiquée.
- Aucun modèle ML/fédéré réentraîné.
- Aucune sortie de replay n'est présentée comme preuve blockchain.
- Dataset historique statique : démonstration rétrospective, pas prédiction temps réel.

## 8) Intégration CHAHD (standalone)

Fichier : `demo/historical_replay.py`

Import :
```python
from demo.historical_replay import render_historical_replay
```

Appel Streamlit :
```python
render_historical_replay()  # utilise le dataset préparé local par défaut
# ou
render_historical_replay(dataset_path="data/real_world/nyc_ed_ili_pneumonia/nyc_ed_ili_prepared.csv")
```

Dépendances : celles du projet (`streamlit`, `pandas`, `plotly`) déjà utilisées par le dashboard.
Données requises : `data/real_world/nyc_ed_ili_pneumonia/nyc_ed_ili_prepared.csv` + `manifest.json`.
Aucune modification de `demo/dashboard.py` n'est nécessaire.

## 9) Validation exécutée

- Tests ciblés : `python -m unittest tests.test_historical_replay -v` (voir section résultats dans le rapport final de livraison).
- Régression complète : `python -m unittest discover -s tests -p 'test_*.py'` avec `MONITUS_RUN_REAL_HEDERA_TEST=0 MONITUS_ALLOW_HCS_WRITE=0`.
- Vérification hash des preuves Hedera inchangées.
