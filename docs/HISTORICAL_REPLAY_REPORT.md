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

Sélection (méthode réelle, sans rationalisation rétrospective) :
- Période : 2021-11-01 à 2022-01-31 (92 jours), couverture complète dans le snapshot retenu.
- **Méthode réelle** : requête bornée du top 20 ZCTA par `sum(total_ed_visits)` sur le snapshot `2022-12-05` et cette période, puis choix manuel de 8 ZCTA dans cette liste pour diversité d'arrondissement et couverture complète (92/92 jours) : 10029 (Manhattan), 10456/10457/10467 (Bronx), 11207/11212/11226 (Brooklyn), 11368 (Queens).
- **Limites** : pas de tirage aléatoire, pas de stratification par population, pas de représentativité de NYC. Biais de sélection probable (ZCTA urbains à fort volume ED surreprésentés ; Staten Island absent ; aucun poids populationnel). Aucun label d'épidémie utilisé.

Terminologie et séparation temporelle (correction FIRAS-F02) :
- Analyse = **replay historique rétrospectif** sur le snapshot d'extraction fixe `2022-12-05` (latest disponible au moment de la préparation).
- Unité = **zones géographiques résidentielles** (`mod_zcta`), **jamais des hôpitaux**, jamais des individus.
- Indicateur = **visites ILI/pneumonie pour 100 visites aux urgences** (proportion normalisée de visites, **pas une incidence populationnelle**).
- Résultat = **signaux statistiques nécessitant une revue**, pas des épidémies confirmées.
- Fuite temporelle par date d'observation : le détecteur n'utilise que les `window_size` observations précédentes (aucune observation future). Cette garantie est **distincte** de la disponibilité du snapshot d'extraction : le snapshot `2022-12-05` contient rétrospectivement toute la période 2021-11-01..2022-01-31, donc ce jeu de données **n'établit pas** une disponibilité historique temps réel ni une prédiction as-of temps réel.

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
- Indicateur surveillé = visites ILI/pneumonie pour 100 visites ED (`ili_pne_visits / total_ed_visits * 100`), proportion normalisée de visites (**pas une incidence populationnelle**). Le taux flottant exact est conservé ; le champ `observed_cases` du moteur existant est un affichage entier non utilisé pour l'indicateur rapporté (`observed_rate_percent`).
- Les comptes bruts sont conservés pour affichage/audit.
- Les observations à dénominateur invalide sont exclues du calcul de taux et signalées (pas d'imputation). Les données préparées sont des jours calendaires consécutifs (`check_calendar_consecutiveness` : 0 écart) ; MAD nul géré par le fallback documenté du moteur existant (`MIN_SCALE_FALLBACK = 1.0`) ; la persistance utilise des dates calendaires (2 jours sur 3) sans dépendre du futur.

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

## 10) Analyse de robustesse hors ligne (FIRAS-F02)

But : vérifier la stabilité descriptive des signaux sans choisir un nouveau seuil ni prétendre à une vérité terrain. Configuration par défaut conservée : fenêtre 21 observations / seuil 3.5 ; corroboration >= 2 zones et persistance 2/3 jours inchangés.

Période d'évaluation commune (équitable entre fenêtres) : `2021-11-29` au `2022-01-31`, soit 64 dates x 8 zones = **512 jours-zone éligibles** pour chaque configuration (après la plus grande fenêtre de 28 observations). Jours calendaires consécutifs vérifiés : 0 écart.

| Fenêtre | Seuil | Jours-zone éligibles | Jours-zone anormaux | Proportion anomaly | Jours signal régional | Jours revue requise | 18/19/20 déc. 2021 : revue requise ? |
|---:|---:|---:|---:|---:|---:|---:|---|
| 14 | 3.0 | 512 | 21 | 0.0410 | 7 | 5 | Oui / Oui / Oui |
| 14 | 3.5 | 512 | 16 | 0.0312 | 4 | 2 | Non* / Non / Oui |
| 14 | 4.0 | 512 | 11 | 0.0215 | 2 | 0 | Non / Non / Non |
| **21 (défaut)** | **3.5 (défaut)** | **512** | **24** | **0.0469** | **6** | **5** | **Oui / Oui / Oui** |
| 21 | 3.0 | 512 | 38 | 0.0742 | 9 | 8 | Oui / Oui / Oui |
| 21 | 4.0 | 512 | 18 | 0.0352 | 5 | 4 | Oui / Oui / Oui |
| 28 | 3.0 | 512 | 57 | 0.1113 | 13 | 12 | Oui / Oui / Oui |
| 28 | 3.5 | 512 | 41 | 0.0801 | 13 | 12 | Oui / Oui / Oui |
| 28 | 4.0 | 512 | 22 | 0.0430 | 6 | 3 | Non / Non* / Non |

* `Non*` = signal régional présent mais sans persistance suffisante (`REGIONAL_SIGNAL_UNCONFIRMED`) ; les autres `Non` sont `ISOLATED_ANOMALY` ou absence d'assessment sur la date. Détails complets : `docs/HISTORICAL_REPLAY_SENSITIVITY.json`.

Accord par paires sur les 512 jours-zone (36 paires) :
- Jaccard des jours-zone anormaux : minimum `0.100000`, maximum `0.761905`, moyenne `0.385897`.
- Accord exact sur tous les jours-zone (anormal / non anormal) : minimum `0.902344`, maximum `0.990234`, moyenne `0.950738`.
- Les trois dates représentatives du 18 au 20 décembre 2021 restent en `REGIONAL_SIGNAL_REQUIRES_REVIEW` dans 6 configurations sur 9 (`w14_t3.0`, `w21_t3.0`, `w21_t3.5`, `w21_t4.0`, `w28_t3.0`, `w28_t3.5`). Elles s'affaiblissent ou disparaissent surtout avec fenêtre courte + seuil élevé (`w14_t4.0`) ou fenêtre longue + seuil très strict (`w28_t4.0`).

Conclusion honnête : la fenêtre de décembre 2021 est **robuste dans la configuration par défaut et dans la plupart des variantes**, mais les comptages de signaux sont **sensibles** aux paramètres (ex. 11 à 57 jours-zone anormaux ; 0 à 12 jours en revue requise). Cette analyse est descriptive : aucune configuration n'est une vérité terrain, aucune métrique de performance clinique n'est calculée.

## 11) Explication jury (phrase courte)

> « Nous rejouons les mêmes détecteurs statistiques MONITUS, sans les modifier, sur de vraies observations agrégées du NYC DOHMH (zones résidentielles ZCTA, visites ILI/pneumonie pour 100 visites aux urgences) : le système produit des signaux de surveillance explicables et reproductibles, dont un épisode multi-zones en décembre 2021 stable dans la configuration par défaut et dans la plupart des variantes testées — sans jamais confondre un signal statistique avec une épidémie confirmée ni avec une preuve blockchain. »

## 12) Handoff CHAHD (interface inchangée)

- Import exact : `from demo.historical_replay import render_historical_replay`
- Signature : `render_historical_replay(dataset_path: Optional[str] = None) -> None` (rétrocompatible ; `None` utilise le dataset préparé par défaut)
- Dataset par défaut : `data/real_world/nyc_ed_ili_pneumonia/nyc_ed_ili_prepared.csv` + `manifest.json` (hors ligne, aucun appel NYC API, aucun credential)
- Date de démonstration recommandée : **2021-12-19** (6 zones résidentielles en `REGIONAL_SIGNAL_REQUIRES_REVIEW`, configuration par défaut 21/3.5)
- KPIs disponibles et unités : zones analysées (8), jours-zone analysés (568 en fenêtre 21), jours-zone anormaux (24), jours avec signal régional (6), jours revue requise (5), taux observé et médiane de baseline en **visites ILI/pneumonie pour 100 visites ED** (proportion normalisée, pas incidence populationnelle), score MAD sans unité, comptes bruts (`ili_pne_visits`, `total_ed_visits`, `ili_pne_admissions`), statut/regard multi-zones et dates d'évidence.
- Affirmations soutenues : reproductibilité hors ligne, provenance et hash du snapshot `2022-12-05`, prévention de fuite par date d'observation, signaux statistiques explicables, stabilité descriptive de la fenêtre de décembre 2021 sous la configuration par défaut et la plupart des variantes, limites documentées.
- Affirmations non soutenues : épidémie confirmée, cas cliniques, incidence populationnelle, hôpitaux individuels, prédiction temps réel historique, performance (sensibilité/spécificité/F1), preuve blockchain pour ces observations.
