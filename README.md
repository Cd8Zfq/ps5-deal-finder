# PS5 Deal Finder

Scraper multi-sites pour trouver une **PS5 d'occasion sous un budget, jeux inclus**.
Sources : **Leboncoin**, **Vinted**, **eBay** (API officielle ou scraping).

Testé le 18/11/2026 : Leboncoin dans un navigateur visible (Playwright et Selenium) et Vinted
(API `svc-catalogue`) OK, en parallèle. eBay : nouvelle mise en page des résultats (`li.s-card`)
prise en charge, mais l'IP de test est refusée (403) même dans un vrai navigateur → l'API
officielle (gratuite) reste la voie sûre.

---

## 1. Installation

```bash
cd ps5-deal-finder
python -m pip install -r requirements.txt
```

`requirements.txt` installe aussi l'OCR local (RapidOCR, ~100 Mo) qui lit les jeux sur les photos
des annonces Vinted. Ses versions sont figées : Windows 11 (Smart App Control) bloque des DLL trop
récentes (numpy 2.5 par exemple). Sans OCR le script tourne comme avant, sans cette lecture.

Il installe enfin **Playwright** et **Selenium**, qui pilotent le Edge déjà installé (ou Chrome) :
pas de `playwright install`, aucun navigateur à télécharger. Sans eux, Leboncoin et eBay repassent
en HTTP (curl_cffi), comme avant.

## 2. Lancer

```bash
# Une passe, 600 € max tout compris, lots avec jeux obligatoires (défaut)
python ps5_deal_finder.py

# 500 € max, sans exiger de jeux, 2 manettes minimum
python ps5_deal_finder.py --max-price 500 --no-games --two-controllers

# Leboncoin dans un rayon de 30 km autour de Bordeaux (ville ou code postal)
python ps5_deal_finder.py --location "Bordeaux" --radius 30

# Surveiller toutes les 5 minutes -> alerte uniquement les nouvelles annonces
python ps5_deal_finder.py --watch 300

# Seulement Leboncoin + Vinted, sur 2 pages
python ps5_deal_finder.py --sources leboncoin,vinted --pages 2

# Voir aussi les annonces déjà vues
python ps5_deal_finder.py --all

# Dédoublonner + vérifier les liens du CSV existant (sans scraper)
python ps5_deal_finder.py --verify-only

# Tout revérifier d'un coup (ignore le cache 24 h et la limite par passe : lent)
python ps5_deal_finder.py --verify-only --verify-all

# Écrire le CSV sans vérifier les liens (rapide)
python ps5_deal_finder.py --no-verify

# Moteur du navigateur : tout en Selenium, ou Leboncoin en Playwright et eBay sans navigateur
python ps5_deal_finder.py --browser selenium
python ps5_deal_finder.py --browser leboncoin=playwright,ebay=http

# Comme avant : aucun navigateur, tout en HTTP
python ps5_deal_finder.py --browser http
```

## 3. Config

Tout est en haut du fichier `ps5_deal_finder.py`, dans le dictionnaire `CONFIG` :

| Variable | Défaut | Rôle |
|---|---|---|
| `budget_max` | `600` | prix **total** max (console + jeux + port) |
| `min_price` | `180` | prix plancher : en dessous = jeu/accessoire/arnaque |
| `require_games` | `True` | n'afficher que les lots avec jeux |
| `min_games` | `1` | nombre de jeux minimum |
| `games_strict_sources` | `["leboncoin", "ebay"]` | sources filtrées sur les jeux d'après le texte de la recherche (titre + description) |
| `photo_check` | `True` | les autres (Vinted) : jeux cherchés dans la description puis sur les photos (OCR), voir § 4 |
| `photo_max_images` | `4` | photos lues par annonce |
| `require_controller` | `False` | exiger 2 manettes |
| `require_working` | `True` | virer "en panne / HS / pour pièces" |
| `min_score` | `0` | 0 = tout, 70 = uniquement les bons plans |
| `market_floor` | `320` | prix plancher réaliste d'une PS5 nue (détecte les "trop beaux" prix) |
| `queries` | `ps5`, `playstation 5`… | mots-clés par site |
| `sources` | tout `True` | activer/désactiver Leboncoin / Vinted / eBay |
| `location` | `""` | ville ou code postal du centre de recherche (`"Bordeaux"`, `"33000"`, `"Lyon 69003"`) ; `""` = toute la France. Aussi `--location` |
| `radius_km` | `30` | rayon autour de `location`, en km. Aussi `--radius` |
| `location_coords` | `None` | `(lat, lng)` du centre, à la place de `location` (aucune requête de géocodage) |
| `lbc_department` | `None` | ex. `"75"`, `"69"` : restreindre à un département (ignoré si `location` est renseignée) |
| `lbc_owner` | `"all"` | `"private"` = particuliers uniquement |
| `lbc_pages`, `vinted_pages`, `ebay_pages` | 3 / 2 / 2 | profondeur de recherche |
| `csv_file` | `ps5_deals.csv` | export cumulatif dédoublonné (séparateur `;`, ouvrable dans Excel) |
| `verify_links` | `True` | vérifier que chaque lien du CSV répond encore |
| `verify_ttl_hours` | `24` | un lien `ok` n'est revérifié qu'après N heures |
| `verify_ttl_hours_by_source` | `{"leboncoin": 6, "vinted": 6}` | même chose par source : une bonne affaire Leboncoin/Vinted part en quelques heures |
| `verify_retry_hours` | `3` | un lien `incertain` n'est retenté qu'après N heures ; une source qui refuse la vérification est mise en pause N heures |
| `verify_dead_retry_minutes` | `30` | un lien `mort` est recontrôlé après N minutes (confirmation) |
| `verify_confirmations` | `2` | nombre de verdicts `mort` avant de retirer la ligne (`1` = immédiat) ; un verdict sans appel (Leboncoin 410, Vinted vendu/404) retire dès le 1er |
| `stale_days` | `7` | une ligne `incertain`/`mort` plus vue en ligne depuis N jours est retirée (`0` = jamais) |
| `verify_max` | `200` | liens vérifiés max par passe (`0` = illimité) |
| `verify_delay` | `(0.8, 2.0)` | pause entre deux vérifications d'une même source (secondes), doublée après chaque refus |
| `verify_retries` | `2` | nouveaux essais sur un lien refusé (403/429/challenge) avant de mettre la source en pause |
| `verify_backoff` | `15` | attente avant ces essais : 15 s puis 30 s (ou le `Retry-After` du site) |
| `state_file` | `seen.json` | mémoire des annonces déjà vues (mode watch) |
| `session_file` | `session_state.json` | empreinte, cookies et pauses par source (à ne pas partager ; le supprimer repart de zéro) |
| `proxy` | `""` | proxy optionnel (aussi `--proxy` / `PS5_PROXY`) |
| `max_retries`, `backoff_base` | 2 / 4 s | essais et attente après un 403/429 |
| `cooldown_base`, `cooldown_max` | 900 / 21600 s | pause d'une source bloquée |
| `browser` | `{"leboncoin": "playwright", "ebay": "selenium"}` | moteur par source : `playwright`, `selenium` ou `http` (sans navigateur). Aussi `--browser` |
| `browser_channel` | `"msedge"` | navigateur installé à piloter : `msedge` (toujours là sous Windows) ou `chrome` |
| `browser_profile_dir` | `browser_profiles` | un profil de navigateur par source, à côté de `session_state.json` (cookies gardés ; le supprimer repart de zéro) |
| `browser_delay` | `(3.0, 7.0)` | pause entre deux pages ouvertes dans une même fenêtre (secondes) |
| `captcha_wait` | `180` | secondes laissées pour résoudre à la main un captcha affiché dans la fenêtre |

Les options CLI (`--max-price`, `--no-games`, `--sources`, …) écrasent la config.

### Navigateur visible et sources en parallèle

Leboncoin et eBay passent par un **vrai navigateur, fenêtre visible** (le Edge installé, piloté
par Playwright ou Selenium), Vinted reste en HTTP (son API répond bien). Les trois sources tournent
**en même temps**, chacune dans son thread et, pour Leboncoin et eBay, dans sa fenêtre ; chacune
garde son propre rythme, donc aucun site ne reçoit plus de requêtes qu'avant. La vérification des
liens du CSV est elle aussi faite source par source en parallèle.

- **Leboncoin** : la fenêtre ouvre la page de recherche du site, puis la recherche est envoyée à
  l'API du site **depuis cette page** (`fetch`, avec ses cookies et la clé publique du site web).
  Pourquoi pas lire la page directement : depuis la nouvelle version du site, la page de résultats
  (`__NEXT_DATA__`) ne contient plus les descriptions, indispensables pour compter les jeux ; l'API
  les renvoie. La vérification d'un lien lit l'API de l'annonce de la même façon.
- **eBay** : la page de résultats est ouverte et lue. eBay a changé de mise en page (cartes
  `li.s-card`, plus de `li.s-item`) ; la lecture s'arrête au bandeau « Résultats correspondant à
  moins de mots » : la suite, ce sont des PS4/PS3 et des vendeurs étrangers. Quand tous les
  résultats tiennent sur la 1re page, la 2e n'est pas demandée.
- **Captcha** : il s'affiche dans la fenêtre. Le script l'annonce (« résous le captcha s'il y en a
  un ») et attend `captcha_wait` secondes que tu le fasses ; sinon la source est mise en pause
  comme après un refus HTTP.
- **Profil persistant** (`browser_profiles/<source>`) : les cookies anti-bot restent d'une passe à
  l'autre, comme pour un visiteur habituel. Ne pas ouvrir ce profil dans un autre Edge pendant
  une passe. Le dossier est ignoré par git.
- **Ctrl+C** arrête chaque source après sa requête en cours et ferme les fenêtres ; pendant la
  vérification, ce qui est déjà vérifié est enregistré.
- Moteur absent → l'autre, puis HTTP. `--browser http` = l'ancien fonctionnement sans navigateur.

Un vrai navigateur exécute le JavaScript anti-bot (DataDome chez Leboncoin, Akamai chez eBay) et
permet de résoudre un captcha, mais il ne rend pas une IP déjà mal notée fréquentable : le 18/11,
eBay répondait 403 à cette IP même dans Edge (voir § 8).

### Localisation

Avec `location` (ou `--location`), **Leboncoin** ne cherche que dans un cercle de `radius_km`
autour de la ville : c'est le filtre de zone de l'app (rayon autour d'un point, sans l'option
« élargir aux alentours »). Chaque annonce affiche sa distance (`Pessac 33600 · 7 km`), aussi dans
la colonne `distance_km` du CSV, et une annonce que Leboncoin renverrait quand même à plus de
`radius_km` + 5 km est écartée (« hors zone »).

- La ville est convertie en coordonnées (centre de la commune) **une seule fois** via
  [geo.api.gouv.fr](https://geo.api.gouv.fr) (API publique de l'État, sans clé), puis gardée dans
  `session_state.json`. Pour n'envoyer aucune requête, renseigne `location_coords = (lat, lng)`.
- Code postal partagé par plusieurs communes : la plus peuplée est prise ; ajoute le nom pour
  choisir (`"33140 Cadaujac"`). Ville introuvable : le script s'arrête au lieu de chercher en
  silence dans toute la France.
- **Vinted et eBay restent nationaux** : ce sont des ventes avec envoi postal, et leurs recherches
  n'ont pas de filtre de zone fiable. Pour du local uniquement : `--sources leboncoin`.
- Le CSV est cumulatif : les annonces enregistrées avant d'avoir choisi une zone y restent jusqu'à
  ce qu'elles soient vendues. Pour un fichier propre à la zone : `--csv ps5_bordeaux.csv`.

### eBay : utiliser l'API officielle (recommandé)

1. Compte développeur gratuit sur <https://developer.ebay.com> → *Create application*
2. Récupère **Client ID** + **Client Secret**
3. Puis :

```bash
# Windows PowerShell
$env:EBAY_CLIENT_ID="xxxx"; $env:EBAY_CLIENT_SECRET="yyyy"
# bash
export EBAY_CLIENT_ID=xxxx EBAY_CLIENT_SECRET=yyyy

python ps5_deal_finder.py
```

Sans identifiants, le script lit les pages de recherche de `ebay.fr` dans le navigateur (ou en
HTTP avec `--browser ebay=http`) ; eBay peut répondre 403 selon l'IP, navigateur compris.

## 4. Comment les annonces sont filtrées

1. **Doit parler de PS5** (`ps5`, `playstation 5`).
2. **Doit être une console** : rejet des accessoires (manette, casque PSVR, coque,
   boîte, SSD, disque dur, volant/pédalier, PS Portal, Xbox/Switch…).
3. **Doit être une vraie vente** : rejet des annonces "je cherche / cerco / looking for"
   et des échanges/trocs.
4. **Doit fonctionner** : rejet de "panne", "HS", "pour pièces", "carte mère à changer"…
5. **Budget** : `prix + livraison <= budget_max`.
6. **Jeux** : comptage dans le titre + la description (`"3 jeux"`, `"6 giochi"`, `"3 Spiele"`,
   noms de jeux connus). « sans jeux », « jeux en option », « ohne Spiele »… ne comptent pas.
7. **Score 0–100** : prix vs budget, jeux inclus, 2ᵉ manette, modèle (Slim/Digital/lecteur),
   port offert. Un prix anormalement bas (< 80 % du prix plancher) est signalé
   « prix suspect, à vérifier ».

### Vinted : jeux lus dans la description et sur les photos

La recherche Vinted ne donne que le titre (« Ps5 », « PlayStation 5 slim ») : impossible d'y voir
les jeux. Une annonce Vinted sans jeu dans son titre entre donc dans le CSV, puis, à la
vérification de son lien (la page est déjà téléchargée) :

1. sa **description** est lue (mêmes règles qu'au point 6) ;
2. si elle ne cite pas de jeu, ses **4 premières photos** passent dans un OCR local (RapidOCR,
   hors ligne, sur le processeur, ~0,6 s par photo). Un boîtier de jeu se reconnaît à son bandeau
   « PS5 » / « PS4 », à sa pastille PEGI 12/16/18 et à son titre. La boîte de la console porte aussi
   le bandeau : il n'est compté qu'au-delà ;
3. **aucun jeu** → la ligne quitte le CSV (« retirée(s) car sans jeux ») ; sinon la colonne `jeux`
   et le score sont mis à jour, et `jeux_vus` dit d'où ils viennent
   (`photos : elden ring, hitman`, `description`).

Le résultat est gardé 30 jours par annonce dans `session_state.json` : une annonce n'est lue qu'une
fois, et une annonce sans jeux qui réapparaît dans une recherche est écartée sans relecture. Photos
illisibles → la ligne reste et sera relue après `verify_retry_hours`. Seul le verdict (nombre de
jeux, titres reconnus) est gardé, jamais le texte lu sur les photos.

Limites : un jeu dont ni la boîte ni la pastille ne sont lisibles (photo floue, de loin, jeux
dématérialisés) n'est pas vu ; le texte d'un écran filmé n'est pas compté. Un lot de jeux **sans
console** passe ce contrôle (il y a des jeux) : ce sont les filtres du titre qui doivent l'écarter.

## 5. Sortie

```
BON     520€     520€    3 slim    leboncoin  PS5 Slim
     https://www.leboncoin.fr/ad/consoles/3308226270
     2026-11-13 08:02  Villenave-d'Ornon 33140  |  3 jeux · 2 manettes · slim  |  ~130€/jeu
```

+ `ps5_deals.csv` (cumulatif, dédoublonné, liens vérifiés) + `seen.json` (annonces déjà vues : seules
les nouvelles sont affichées).

Le script est un seul fichier, découpé en 10 parties numérotées (plan en tête de
`ps5_deal_finder.py`) : CONFIG, mots-clés, HTTP + parallèle + navigateur, localisation, filtres,
sources, CSV, vérification des liens (et jeux sur les photos), affichage, lancement. Les réglages sont tous
dans `CONFIG`.

### Le CSV : dédoublonnage et liens vérifiés

Le CSV n'est plus complété « en aveugle » : à chaque passe il est relu, fusionné puis réécrit
(fichier temporaire + remplacement atomique, donc pas de CSV à moitié écrit ; un verrou passager
de l'antivirus est réessayé). Il reçoit **toutes** les annonces de la passe, pas seulement celles
affichées comme nouvelles dans le terminal : les déjà vues y sont rafraîchies.

Colonnes ajoutées : `jeux_vus` (d'où vient le nombre de jeux d'une annonce Vinted : description,
photos), `distance_km` (distance au centre `location`, Leboncoin), `vendeur`
(identifiant du vendeur), `statut`, `motif` (pourquoi ce statut),
`verifie_le`, `echecs`, `en_ligne_le` (dernière fois que l'annonce a été vue en ligne, en recherche
ou à la vérification). `vu_le` est la date de **première** apparition de l'annonce.

- **Dédoublonnage** — deux clés :
  1. l'**identifiant de l'annonce** (pas l'URL brute) : `leboncoin:3310134487`, `vinted:10816990226`,
     `ebay:800196929641`. Les paramètres de suivi (`itmmeta`, `_skw`, `utm_*`), la catégorie
     Leboncoin dans le chemin ou le sous-domaine ne créent plus de doublons ;
  2. l'**annonce republiée** sous un nouvel identifiant : même source + même titre + même prix et
     **même vendeur** (ou, pour les anciennes lignes sans vendeur, même ville avec un titre assez
     précis pour ne pas fusionner deux « ps5 550 € » différents). La ligne existante prend alors
     le **nouveau lien**, puisque l'ancien est mort.

  Une annonce déjà présente est **rafraîchie** (prix, score, jeux, vendeur) au lieu d'être ajoutée.
- **Vérification des liens** :
  1. une annonce renvoyée par une recherche de la passe est en ligne : `ok`, motif
     `vu en recherche`, sans requête de plus ;
  2. les autres sont réellement ouvertes, avec l'identité persistée du scraper (empreinte +
     cookies, dont `datadome`) plutôt qu'une session neuve à chaque lien :
     - **Leboncoin** : API interne de l'annonce (`api.leboncoin.fr/finder/classified/{id}`, JSON
       de 5 Ko) : `"status": "active"` = `ok`, `410` ou statut `paused`/`expired`/`deleted` = `mort`.
       Le prix actuel y est relu : une baisse met la ligne à jour ; une **hausse au-dessus du
       budget** retire la ligne (ce n'est plus une affaire) ;
     - **Vinted** : la page est lue jusqu'à l'état de l'annonce (`"is_closed"`, à ~1,5 Mo du début).
       Une annonce **vendue** répond HTTP 200 avec une page normale : seul cet état le dit
       (motif `vendu`). `404` = `mort` ; une annonce réservée reste `ok` (motif `réservé`) ;
     - **eBay** : page de l'annonce (dans le navigateur, ou en HTTP) : titre + bandeau « annonce
       terminée ». La page d'erreur d'eBay (« Something went wrong », 403) est un refus, pas une
       annonce morte.
  3. résultat :
     - `ok` : l'annonce est en ligne ;
     - `mort` : HTTP **404/410/451**, page « Annonce introuvable », annonce vendue ou retirée,
       redirection vers l'accueil ;
     - `incertain` : 5xx ou page illisible → ligne **conservée**, retentée après `verify_retry_hours`.

  Un **refus** (403/429/challenge) ou une **erreur réseau** ne dit rien de l'annonce : la ligne
  garde son statut précédent. Sur un refus, on attend (15 s, 30 s ou `Retry-After`) puis on
  réessaie (`verify_retries`) avec une nouvelle identité, sauf pour un simple 429. Si la source
  refuse encore, sa vérification est mise en **pause** `verify_retry_hours` (3 h). Après 3 erreurs
  réseau d'affilée, la source est laissée de côté pour la passe. Vinted renvoie aussi une
  redirection `/session-refresh` quand son cookie de session expire : ce n'est pas une annonce
  morte, le lien est rejoué sans cookies.

  Retrait des lignes :
  - **verdict sans appel** → retirée dès la 1ʳᵉ vérification : Leboncoin `410` ou annonce
    `expired`/`deleted`, annonce Vinted **vendue** ou en `404` (un refus de Vinted répond 403/429,
    jamais 404) ;
  - **verdict ambigu** (Leboncoin `404` ou « en pause », redirection, page « introuvable », eBay)
    → retirée après **deux verdicts concordants** (`verify_confirmations`, colonne `echecs`),
    espacés de `verify_dead_retry_minutes` (30 min) ;
  - **prix passé au-dessus du budget** (Leboncoin) → retirée tout de suite ;
  - **plus vue en ligne depuis `stale_days` jours** (7) alors qu'elle est `incertain`/`mort` : la
    source refuse la vérification (eBay depuis une IP bloquée) ou la page reste illisible.
    Une ligne `ok` n'est jamais retirée sur ce critère : elle est d'abord revérifiée ;
  - **Vinted sans jeux** d'après sa description et ses photos (§ 4).

  Une annonce retirée à tort qui réapparaît dans une recherche est de toute façon remise dans le CSV.
  `--verify-all` ignore les délais et les pauses, et vérifie tout de suite.

  Les colonnes `statut` / `verifie_le` servent de cache : `verify_max` liens sont vérifiés par
  passe (200 par défaut, en alternant les sources), les suivants au prochain lancement, et un
  lien `ok` n'est revérifié qu'au bout de `verify_ttl_hours` (24 h ; 6 h pour Leboncoin et
  Vinted, `verify_ttl_hours_by_source`). **Ctrl+C** pendant la vérification enregistre ce qui
  a déjà été vérifié.

Exemple de sortie :

```
  Vérification de 30 lien(s) (30 cette passe, 161 à la suivante)…
     [mort] PS5 Pro — HTTP 404
     [mort] PlayStation 5 — vendu
     [hors budget] PS5 slim + 3 jeux — prix passé de 550 à 650 € (budget 600 €)
     vinted : HTTP 429 (accès refusé) -> pause 17s puis nouvel essai (1/2)
  Liens : 75 en ligne d'après la recherche · vérifiés : 5 ok, 25 mort(s) · 161 à la passe suivante
  CSV ps5_deals.csv : 727 ligne(s) — +68 nouvelle(s), 7 mise(s) à jour, 22 morte(s)/vendue(s) retirée(s), 1 retirée(s) car le prix dépasse maintenant le budget, 3 mort(s) à confirmer
  Statuts : 282 ok, 3 mort, 198 incertain, 161 non vérifié
```

> eBay renvoie souvent **403** ou une page « Nous sommes désolés » aux requêtes HTTP depuis une
> IP datacenter : sa vérification est alors mise en pause et ses liens restent inchangés, plutôt
> que d'être supprimés à tort. `--verify-only --verify-max 0` traite tout le fichier d'un coup ;
> relancé après `verify_dead_retry_minutes`, il retire les liens confirmés morts.

**Une seule instance à la fois** : une 2ᵉ instance lancée pendant qu'une passe tourne s'arrête
tout de suite (« Une autre instance … tourne déjà (PID …) ») au lieu de vérifier les mêmes liens en
parallèle et d'écraser le CSV de l'autre. Le verrou (`ps5_deal_finder.lock`, à côté de
`session_state.json`) disparaît avec le processus, même tué : rien à supprimer à la main. En
`--watch`, il n'est pris que pendant chaque passe : un `--verify-only` entre deux passes reste possible.


---

## 6. Repos existants (si tu préfères du clé-en-main)

### Leboncoin

| Repo | ★ | Dernier commit | Notes |
|---|---|---|---|
| [etienne-hd/lbc](https://github.com/etienne-hd/lbc) | 226 | 2026-11 | **Le plus maintenu.** Client non officiel de l'API interne, `curl_cffi` + rotation d'empreinte navigateur, gère DataDome. `pip install lbc` |
| [etienne-hd/lbc-finder](https://github.com/etienne-hd/lbc-finder) | 147 | 2026-11 | Alertes sur les nouvelles annonces LBC, basé sur `lbc`. Le plus proche de ton besoin "watch". |
| [ScrapeOps/scrapeops-scrapers](https://github.com/ScrapeOps/scrapeops-scrapers) (dossier `leboncoin`) | 5 | 2025-03 | Exemple `requests` + BeautifulSoup avec proxy ScrapeOps (payant). |
| [nultinator/leboncoin-requests-scraper](https://github.com/nultinator/leboncoin-requests-scraper) | 1 | 2024-09 | PoC minimal via proxy. À lire, pas à utiliser tel quel. |
| [eadehekeedyxv7/leboncoin-search-scraper](https://github.com/eadehekeedyxv7/leboncoin-search-scraper) | 0 | 2025-12 | Scraper basique, peu maintenu. |
| [AndreMiras/lbcscraper](https://github.com/AndreMiras/lbcscraper) | 6 | archivé | Historique (2024). Ne fonctionne plus. |

### eBay

| Repo | ★ | Dernier commit | Notes |
|---|---|---|---|
| [scrapfly/scrapfly-scrapers](https://github.com/scrapfly/scrapfly-scrapers) (`ebay-scraper`) | 1129 | 2026-11 | Le plus sérieux : pages produit + recherche, tests nightly. Nécessite une clé ScrapFly (payant). |
| [oxylabs/ebay-scraper](https://github.com/oxylabs/ebay-scraper) | 557 | 2025-08 | Java, passe par l'API Oxylabs (payant), très fiable. |
| [Simple-Python-Scrapy-Scrapers/ebay-scrapy-scraper](https://github.com/Simple-Python-Scrapy-Scrapers/ebay-scrapy-scraper) | 29 | 2025-07 | Scrapy, multi-pays, export CSV/JSON. Bon point de départ gratuit. |
| API officielle [Browse API](https://developer.ebay.com/api-docs/buy/browse/overview) | — | — | Gratuite, 5 000 appels/jour. **La meilleure option** (utilisée par ce script). |

### Vinted

| Repo | ★ | Dernier commit | Notes |
|---|---|---|---|
| [Giglium/vinted_scraper](https://github.com/Giglium/vinted_scraper) | 107 | 2026-11 | **Le plus maintenu** : sync + async, gestion auto des cookies `access_token_web`, réponses typées. `pip install vinted-scraper` |
| [vlymar1/vinted-api-kit](https://github.com/vlymar1/vinted-api-kit) | 24 | 2026-10 | Client async léger, pagination, proxy. |
| [Pawikoski/vinted-api-wrapper](https://github.com/Pawikoski/vinted-api-wrapper) | — | — | Wrapper simple, correct. |

### Autres pays / autres sites

| Repo | ★ | Notes |
|---|---|---|
| [DanielWTE/ebay-kleinanzeigen-api](https://github.com/DanielWTE/ebay-kleinanzeigen-api) | 260 | Kleinanzeigen (Allemagne), actif. |
| [arthur-c/mcp-leboncoin](https://glama.ai/mcp/servers/arthur-c/mcp-leboncoin) | — | Serveur MCP Leboncoin basé sur `lbc` (si tu veux piloter depuis un LLM). |

Sites sans repo public fiable mais intéressants à la main :
**Rakuten** (occasion), **Back Market**, **Micromania occasion**, **Easy Cash**,
**Cash Express**, **Amazon Warehouse**, **Dealabs** (pour les promos du neuf).

---

## 7. Anti-fingerprint : ce que ça fait vraiment

Depuis le 18/11/2026, Leboncoin et eBay passent par défaut dans un **vrai navigateur** (Edge
piloté par Playwright ou Selenium, § 3) : empreinte TLS/HTTP2, JavaScript, canvas, polices… sont
celles d'Edge, et un captcha peut être résolu à la main dans la fenêtre. Seuls les réglages
d'automatisation visibles sont retirés (bandeau « contrôlé par un logiciel de test »,
`navigator.webdriver`) ; ce n'est pas un navigateur furtif. Le tableau ci-dessous décrit le mode
HTTP, toujours utilisé par Vinted et par `--browser http`.

Le mode HTTP utilise **`curl_cffi`** avec les alias de profils maintenus par la lib
(`chrome`, `edge`, `safari`, `firefox`, `chrome_android`, `safari_ios`). Concrètement :

| Couche | Géré ? | Détail |
|---|---|---|
| TLS ClientHello (JA3/JA4) | ✅ | reproduction des cipher suites / extensions / ordre ALPN du navigateur |
| HTTP/2 (fingerprint Akamai) | ✅ | réglages SETTINGS, ordre des pseudo-headers, priorités |
| Ordre et casse des headers | ✅ | fournis par le profil |
| Client Hints (`sec-ch-ua*`) | ✅ | cohérents avec le profil — **plus de UA « Chrome/131 » avec des hints « 152 »** |
| Identité stable | ✅ | profil + cookies (dont `datadome`) + device id Leboncoin persistés dans `session_state.json` et réutilisés d'une passe à l'autre |
| Rotation d'empreinte | ✅ | uniquement après un refus : nouveau profil + cookies vidés + nouveau device id (`max_retries` = 2) |
| Backoff | ✅ | `Retry-After` respecté, sinon 4 s / 8 s + aléa avant chaque nouvel essai |
| Détection de challenge | ✅ | page captcha DataDome / « Pardon Our Interruption » eBay reconnue même en HTTP 200 |
| Pause après blocage | ✅ | source mise en pause 15 min, doublée à chaque blocage consécutif (max 6 h) ; `--ignore-cooldown` pour forcer |
| Rythme | ✅ | pauses aléatoires + pause longue occasionnelle, ordre des sources et des mots-clés mélangé, `--watch` à ±20 % |
| Proxy | ✅ | `--proxy http://user:pass@hote:port` ou variable `PS5_PROXY` |
| Cookies de session | ✅ | Vinted : `access_token_web` + `anon_id` + CSRF récupérés sur la page d'accueil (seulement si absents) |
| IP / réputation ASN | ❌ | hors scope : c'est le facteur n°1 de DataDome (d'où le 403 en VPS) |
| JS challenge / captcha | ❌ | curl_cffi n'exécute pas de JavaScript → pas de résolution DataDome (le mode navigateur, lui, l'exécute) |
| Canvas / WebGL / audio / fonts / timezone | ➖ | sans objet : il n'y a pas de navigateur, donc pas d'empreinte à manipuler |

Autrement dit : c'est le **standard moderne pour du scraping HTTP** (le niveau qui compte
réellement pour Cloudflare/DataDome). Si un captcha tombe, la rotation de profils ne le résoudra
pas : c'est ce que le mode navigateur apporte (captcha résolu à la main dans la fenêtre). Une IP
mal notée reste mal notée dans les deux modes.

Cas particulier Leboncoin : l'API attend le User-Agent de l'app mobile
(`LBC;Android;...`), donc on combine un profil TLS mobile avec ce UA. C'est exactement
ce que fait la lib [`lbc`](https://github.com/etienne-hd/lbc) (226★), qui reste la
référence. Le TLS d'okhttp n'étant pas reproductible, la cohérence n'est pas parfaite —
mais c'est l'UA + l'IP + les cookies que DataDome score ici.

## 8. Limites & légal

- **Leboncoin** : API non officielle protégée par **DataDome**. Depuis une IP résidentielle
  ça passe ; depuis un VPS/datacenter → 403. Dans ce cas : `--sources vinted,ebay`,
  attends un peu, ou passe par un proxy résidentiel.
- **Vinted** : nécessite le cookie de session (`access_token_web`) récupéré automatiquement
  sur la page d'accueil ; usage modéré sinon challenge.
- **eBay** : protégé par Akamai. Le 18/11/2026, depuis l'IP de test (déjà refusée plusieurs fois
  en HTTP), la 1re page de recherche est passée dans Edge, puis les pages suivantes ont reçu une
  page d'erreur 403 au bout d'une dizaine de pages en 5 minutes. Le script s'arrête au 1er refus et
  met eBay en pause (15 min, doublée à chaque fois) → API officielle recommandée.
- Le script temporise entre les requêtes (1–2,5 s par défaut). **Ne baisse pas
  `request_delay`** et ne lance pas 50 requêtes/minute : c'est le meilleur moyen de te faire
  bloquer (et c'est contraire aux CGU).
- Usage **personnel** uniquement. Ne republie pas les annonces ni les données des vendeurs.
