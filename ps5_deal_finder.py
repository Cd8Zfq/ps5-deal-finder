#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PS5 Deal Finder : PS5 d'occasion sous un budget, jeux inclus (Leboncoin, Vinted, eBay).

    python ps5_deal_finder.py                          # une passe
    python ps5_deal_finder.py --watch 300              # en boucle, alerte sur les nouvelles annonces
    python ps5_deal_finder.py --location Bordeaux --radius 30
    python ps5_deal_finder.py --verify-only            # nettoie le CSV sans scraper
    python ps5_deal_finder.py --browser http           # sans navigateur (curl_cffi seul)

Leboncoin et eBay passent par un vrai navigateur visible (Playwright ou Selenium), les sources
tournent en parallèle, chacune dans son thread et sa fenêtre.

Réglages : le bloc CONFIG ci-dessous (les options de la ligne de commande l'emportent).

Plan du fichier :
    1. CONFIG                     6. Sources (Leboncoin, Vinted, eBay)
    2. Mots-clés de détection     7. CSV : lecture, fusion sans doublon, écriture
    3. HTTP anti-blocage, parallèle, navigateur (Playwright / Selenium)
    4. Localisation               8. Vérification des liens, jeux sur les photos, nettoyage du CSV
    5. Annonces : texte, filtres, score     9. Affichage     10. Lancement (passe, --watch, options)

Usage personnel uniquement : respecter les CGU des sites et garder un faible débit.
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import math
import os
import random
import re
import secrets
import sys
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import unquote, urlencode, urlsplit

# =============================================================================
#  1. CONFIG  --  c'est ici que tu règles tout
# =============================================================================
CONFIG: dict[str, Any] = {
    # ---------- Budget / prix ----------
    "budget_max": 600.0,        # prix MAX tout compris (console + jeux + livraison), en EUR
    "min_price": 180.0,         # en dessous = accessoire, jeu seul, arnaque -> ignoré
    "shipping_estimate": 0.0,   # frais de port supposés quand le site ne les donne pas

    # ---------- Contenu du lot ----------
    "require_games": True,      # n'afficher que les lots avec au moins `min_games` jeu(x)
    "games_strict_sources": ["leboncoin", "ebay"],  # jeux cherchés dans le titre + la description de la recherche
    # Ailleurs (Vinted : titre court, pas de description dans la recherche), les jeux sont cherchés
    # à la vérification du lien : description de l'annonce, puis texte lu sur ses photos par un OCR
    # local (bandeaux « PS5 » des boîtiers, pastilles PEGI, titres). Aucun jeu -> retirée du CSV.
    "photo_check": True,
    "photo_max_images": 4,      # photos lues par annonce (les premières)
    "min_games": 1,
    "require_controller": False,  # exiger une 2e manette
    "require_working": True,    # virer "en panne / HS / pour pièces / ne s'allume pas"
    "min_score": 0,             # 0 = tout afficher, 70 = seulement les bons plans
    "market_floor": 320.0,      # prix réaliste d'une PS5 seule : en dessous de 80 % = "prix suspect"
    "min_price_no_console_word": 260.0,  # titre sans "console" : exiger au moins ce prix

    # ---------- Mots-clés par site ----------
    "queries": {
        "leboncoin": ["ps5", "playstation 5", "ps5 jeux"],
        "vinted":    ["ps5", "playstation 5"],
        "ebay":      ["ps5 console", "ps5 lot jeux", "playstation 5"],
    },

    # ---------- Localisation (Leboncoin ; Vinted et eBay restent nationaux) ----------
    # Ville ou code postal : "Bordeaux", "33000", "Lyon 69003"... "" = toute la France.
    # Ses coordonnées sont demandées une fois à geo.api.gouv.fr, puis gardées dans session_state.json.
    "location": "",
    "radius_km": 30,            # rayon autour de `location`, en km
    "location_coords": None,    # optionnel : (44.86, -0.58) = lat, lng, sans requête de géocodage

    # ---------- Sources ----------
    "sources": {"leboncoin": True, "vinted": True, "ebay": True},

    # ---------- Leboncoin ----------
    "lbc_categories": ["43"],   # 43 = Consoles, 84 = Jeux vidéo, "0" = toutes
    "lbc_department": None,     # ex. "33" ; None = toute la France (ignoré si `location` est renseignée)
    "lbc_owner": "all",         # "all" | "private" (particuliers) | "pro"
    "lbc_pages": 3,             # pages de 35 annonces par recherche
    "lbc_sort": "time",         # "time" (plus récentes, recommandé) | "price"

    # ---------- Vinted ----------
    "vinted_pages": 2,
    "vinted_per_page": 96,
    "vinted_order": "newest_first",  # newest_first | relevance | price_low_to_high
    "vinted_domain": "https://www.vinted.fr",

    # ---------- eBay ----------
    # API officielle Browse (gratuite, stable) si EBAY_CLIENT_ID / EBAY_CLIENT_SECRET sont
    # renseignés (https://developer.ebay.com), sinon scraping HTML de ebay.fr (souvent 403).
    "ebay_client_id": os.getenv("EBAY_CLIENT_ID", ""),
    "ebay_client_secret": os.getenv("EBAY_CLIENT_SECRET", ""),
    "ebay_marketplace": "EBAY_FR",
    "ebay_pages": 2,
    "ebay_category_id": "",     # "" = toutes ; 139973 = "Consoles" sur ebay.fr
    "ebay_free_shipping_only": False,

    # ---------- Rythme et anti-blocage ----------
    "request_delay": (1.0, 2.5),  # pause aléatoire entre 2 requêtes (secondes)
    "long_pause_chance": 0.12,    # 1 requête sur ~8 est suivie d'une pause longue (3-8 s)
    "timeout": 30,
    "proxy": os.getenv("PS5_PROXY", ""),   # ex. "http://user:pass@hote:port" (résidentiel de préférence)
    "session_file": "session_state.json",  # empreinte + cookies + pauses par source (ne pas partager)
    "max_retries": 2,             # nouvelles identités tentées après un 403/429
    "backoff_base": 4.0,          # attente avant ces essais : 4 s, 8 s + aléa (ou Retry-After)
    "cooldown_base": 900,         # source bloquée -> pause 15 min, doublée à chaque blocage...
    "cooldown_max": 21600,        # ... plafonnée à 6 h
    "watch_jitter": 0.2,          # --watch : intervalle +/- 20 %
    "lbc_app_version": "101.44.0",  # mode "http" de Leboncoin (API de l'app mobile)

    # ---------- Navigateur visible (Leboncoin, eBay) ----------
    # Moteur par source : "playwright", "selenium" ou "http" (curl_cffi, sans navigateur). Un vrai
    # navigateur exécute le JavaScript anti-bot (DataDome, Akamai) et affiche un captcha à résoudre
    # à la main si besoin. Les sources tournent en parallèle, chacune dans sa fenêtre. Moteur absent
    # -> l'autre, sinon "http". Aussi --browser.
    "browser": {"leboncoin": "playwright", "ebay": "selenium"},
    "browser_channel": "msedge",  # navigateur installé : "msedge" (toujours là sous Windows) | "chrome"
    "browser_profile_dir": "browser_profiles",  # un profil par source : cookies gardés d'une passe à l'autre
    "browser_delay": (3.0, 7.0),  # pause entre deux pages ouvertes dans une fenêtre (secondes)
    "captcha_wait": 180,          # secondes laissées pour résoudre un captcha dans la fenêtre

    # ---------- Fichiers ----------
    "state_file": "seen.json",    # annonces déjà vues (seules les nouvelles sont affichées)
    "csv_file": "ps5_deals.csv",  # export cumulatif, dédoublonné, liens vérifiés

    # ---------- CSV : vérification des liens ----------
    "verify_links": True,         # vérifier que chaque lien du CSV marche encore
    "verify_ttl_hours": 24,       # un lien "ok" n'est revérifié qu'après N heures...
    "verify_ttl_hours_by_source": {"leboncoin": 6, "vinted": 6},  # ... sauf ici (ça part vite)
    "verify_retry_hours": 3,      # lien "incertain" retenté / source qui refuse mise en pause : N h
    "verify_dead_retry_minutes": 30,  # un lien "mort" est recontrôlé après N minutes
    "verify_confirmations": 2,    # verdicts "mort" avant retrait (un verdict sans appel suffit seul)
    "stale_days": 7,              # ligne incertaine/morte plus vue en ligne depuis N jours -> retirée (0 = jamais)
    "verify_max": 200,            # liens vérifiés max par passe (0 = illimité)
    "verify_delay": (0.8, 2.0),   # pause entre deux vérifications d'une même source (secondes)
    "verify_retries": 2,          # nouveaux essais sur un lien refusé (403/429)
    "verify_backoff": 15.0,       # attente avant ces essais : 15 s, 30 s (ou Retry-After)
    "user_agent": (               # seulement si curl_cffi est absent
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
}

# =============================================================================
#  2. Mots-clés de détection (modifiables)
# =============================================================================
PS5_RE = re.compile(r"\b(ps\s*5|play\s*station\s*5|playstation\s*5|playstation5)\b")

# Annonces "je recherche / j'achète" (pas des ventes)
DEMAND_RE = re.compile(
    r"\b(cherche|recherche|recherches|achete|acheter|looking\s*for|looking\s*to\s*buy|"
    r"wanted|cercasi|cerco|recherche\s*des)\b"
)

# Échanges / trocs (pas des ventes)
TRADE_RE = re.compile(r"\b(echange|échange|troc|contre\s+(une\s+)?ps5|swapp?)\b")

# Un lot "avec jeux"
GAMES_RE = re.compile(r"\b(jeux?|games?|ludotheque|bundle|lot)\b")

# "jeux" dans les langues des annonces Vinted (it, es, de, pt, nl). Après un nombre, tout est
# sûr (« 1 juego », « 3 Spiele ») ; seul, le singulier peut être un verbe (« ya no juego »,
# « non gioco più », « da ich nicht mehr spiele ») : on n'y garde que les pluriels sans ambiguïté.
GAME_WORDS = r"jeux?|games?|giochi|gioco|juegos?|spiele?n?|jogos?|spellen|spel"
GAME_WORDS_ALONE = r"jeux?|games?|giochi|juegos|jogos|spellen|(?:\+|inkl\w*\.?|mit)\s*spielen?"

# Pas de jeu dans le lot : "sans jeux", "jeux en option", "ohne Spiele", "sin juegos"...,
# ou le mot désigne autre chose : "console de jeux", "game console", "idéale pour les jeux",
# "giochi in formato digitale" (explication de l'édition Digital), "prête pour GTA 6".
NO_GAMES_RE = re.compile(
    rf"\b(sans|pas\s+de|aucuns?|ohne|keine|sin|senza|nessun|no|without|zonder|sem)\s+(\w+\s+)?({GAME_WORDS})\b"
    rf"|\b({GAME_WORDS})\s+(non\s+inclus|en\s+option|vendus?\s+separement|a\s+part|not\s+included)\b"
    rf"|\bconsoles?\s+(de|pour)\s+jeux(\s+videos?)?\b|\b(game|gaming|video\s*game)\s+consoles?\b"
    rf"|\b(pour|per|para|for|fur|zum)\s+(les\s+|i\s+|los\s+|the\s+)?({GAME_WORDS})\b"
    rf"|\b({GAME_WORDS})\s+(in\s+formato\s+|en\s+formato\s+)?(digitali?|digitales?|dematerialises?|numeriques?)\b"
    rf"|\b(pour|per|para|for|fur)\s+gta(\s*(6|vi))?\b"
)

# Manette(s) supplémentaire(s)
CONTROLLER_RE = re.compile(r"\b(manettes?|dualsense|dual\s*sense|controleurs?|controllers?)\b")

# Produits "pièges" qui contiennent "PS5" mais ne sont pas une console PS5
HARD_EXCLUDE_RE = re.compile(
    r"\b(portale?|portail|portable|volant|pedalier|pédalier|thrustmaster|fanatec|logitech|"
    r"g29|g920|g923|t150|t248|t300|simulateur|racing|playseat|cockpit|siege|casque|ecran|écran|moniteur|"
    r"xbox|switch|nintendo|steam\s*deck|\bvr\b|brille)\b"
)

# Accessoires / jeux seuls : rejetés si le titre ne contient pas "console"
ACCESSORY_RE = re.compile(
    r"\b(manette|dualsense|dual\s*sense|casque|pulse|ps\s*vr2?|psvr2?|coque|boite|boîte|"
    r"boitier|boîtier|support|socle|station|dock|chargeur|cable|câble|alimentation|"
    r"ventilateur|refroidissement|sticker|skin|peau|housse|sacoche|"
    r"abonnement|ps\s*plus|psn|carte\s*cadeau|compte|code|cd|blu-?ray\s*seul|"
    r"jeu\s*seul|jeux\s*seuls|accessoires?|ssd|disque\s*(dur|interne|externe)|"
    r"carte\s*memoire|stockage|barrette|ram|scuf|aimcontroller|reflex|"
    r"seagate|game\s*drive|wd\s*black|samsung\s*t[57])\b"
)

# Annonces non fonctionnelles
BROKEN_RE = re.compile(
    r"\b(panne|pannes|hs|hors\s*service|en\s*l['’\s]*etat|"
    r"ne\s*fonctionne\s*(pas|plus)|ne\s*s['’\s]*allume\s*(pas|plus)|"
    r"pour\s*pieces|pour\s*pièces|pour\s*reparation|pour\s*réparation|"
    r"casse|cassée|casse|cassé|defectueu|défectueu|fissure|raye|rayée|"
    r"bloque|bloqué|brick|surchauffe|bruit\s*bizarre|"
    r"carte\s*m[eè]re|a\s*changer|à\s*changer|a\s*reparer|à\s*réparer|"
    r"ne\s*lit\s*plus|ecran\s*casse|écran\s*cassé)\b"
)

# "aucune panne", "jamais eu de surchauffe", "sans rayure" -> ce n'est PAS une annonce cassée
NEGATION_RE = re.compile(r"\b(aucune?|sans|jamais|pas|ni|zero)\s+(\w+\s+){0,2}$")

# Modèles (info / score)
MODEL_HINTS = {
    "slim": re.compile(r"\bslim\b"),
    "fat": re.compile(r"\b(fat|edition\s*standard|standard|day\s*one|2020)\b"),
    "digital": re.compile(r"\b(digital|digitale|dématérialisée|dematerialisee|sans\s*lecteur)\b"),
    "disc": re.compile(r"\b(lecteur|disque|blu-?ray|disc)\b"),
}

# Jeux connus : estime le nombre de jeux quand le titre dit juste "avec jeux"
KNOWN_GAMES = re.compile(
    r"\b(fc\s*2[4-6]|fifa\s*2[0-3]|ea\s*sports\s*fc|spider[\s-]*man|god\s*of\s*war|"
    r"gran\s*turismo|gt\s*7|horizon|elden\s*ring|hogwarts|nba\s*2k|gta|"
    r"call\s*of\s*duty|cod|assassin|mortal\s*kombat|tekken|minecraft|astro|"
    r"ratchet|returnal|demon'?s\s*souls|ghost\s*of|the\s*last\s*of\s*us|"
    r"uncharted|far\s*cry|resident\s*evil|cyberpunk|diablo|final\s*fantasy|"
    r"star\s*wars|lego|sonic|crash|it\s*takes\s*two|split\s*fiction|"
    r"wrc|f1\s*2[0-9]|pga|ufc|wwe|borderlands|doom|death\s*stranding|black\s*ops|modern\s*warfare|"
    r"hitman|metal\s*gear|batman|wolverine|red\s*dead|stellar\s*blade|black\s*myth|watch\s*dogs|"
    r"dying\s*light|yakuza|like\s*a\s*dragon|battlefield)\b"
)

# Texte lu sur les photos (OCR). Bandeau « PS5 » / « PS4 » d'un boîtier de jeu, tel que l'OCR
# le déforme (« BPSS », « 2s5 », « PSs »...) ; texte d'une boîte de console ou de manette ;
# pastilles PEGI/USK des jeux (la boîte de la console porte « 3 » ou « 6 », pas comptés).
PHOTO_BAND_RE = re.compile(r"[abl]?(?:2[s$][s5]?|pr?s[s5]?|ps[45]|sse?f?)")
PHOTO_BOX_RE = re.compile(r"sony|playstation|digital\s*edition|edition\s*numerique|cfi-|825\s*g|hdr|disc-?free")
PHOTO_RATINGS = {"12", "16", "18"}

# =============================================================================
#  3. HTTP anti-blocage (curl_cffi = empreinte de navigateur ; sinon requests),
#     exécution en parallèle, navigateur visible (Playwright / Selenium)
# =============================================================================
try:
    from curl_cffi import requests as _curl_requests  # type: ignore

    _HAS_CURL = True
except Exception:  # pragma: no cover
    _curl_requests = None
    _HAS_CURL = False

try:
    import requests as _requests  # type: ignore
except Exception:  # pragma: no cover
    _requests = None

if not _HAS_CURL and _requests is None:
    print("Il faut installer les dépendances :  pip install -r requirements.txt")
    raise SystemExit(1)

# Alias de curl_cffi (TLS JA3/JA4, HTTP/2, ordre des headers, client hints) : ils suivent
# les versions récentes des navigateurs, contrairement à un User-Agent figé.
try:
    from curl_cffi.requests.impersonate import (  # type: ignore
        DEFAULT_CHROME,
        DEFAULT_CHROME_ANDROID,
        DEFAULT_EDGE,
        DEFAULT_FIREFOX,
        DEFAULT_SAFARI,
        DEFAULT_SAFARI_IOS,
    )

    DESKTOP_PROFILES = [str(p) for p in (DEFAULT_CHROME, DEFAULT_EDGE, DEFAULT_SAFARI, DEFAULT_FIREFOX)]
    MOBILE_PROFILES = [str(p) for p in (DEFAULT_CHROME_ANDROID, DEFAULT_SAFARI_IOS)]
except Exception:  # pragma: no cover
    DESKTOP_PROFILES = ["chrome", "edge", "safari", "firefox"]
    MOBILE_PROFILES = ["chrome_android", "safari_ios"]

# Page de challenge (DataDome, PerimeterX, eBay "Pardon Our Interruption"), même en HTTP 200.
CHALLENGE_MARKERS = (
    "captcha-delivery.com",
    "px-captcha",
    "pardon our interruption",
    "splashui/challenge",
    "splashui/captcha",
    "nous sommes desoles",  # eBay : 200 sur /splashui/challenge avec « nous sommes désolés »
    "verify you are a human",
)


class SourceError(Exception):
    """Source inutilisable pour cette passe : refus anti-bot (blocked=True) ou erreur réseau."""

    def __init__(self, msg: str, blocked: bool = False):
        super().__init__(msg)
        self.blocked = blocked


def replace_file(tmp: Path, dest: Path, tries: int = 5) -> None:
    """os.replace, réessayé : sous Windows, un antivirus qui lit le fichier une fraction de
    seconde fait échouer le remplacement (WinError 5). Un fichier ouvert dans Excel reste bloqué."""
    for i in range(tries):
        try:
            os.replace(tmp, dest)
            return
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(0.2 * (i + 1))


def write_json(path: Path, data: Any) -> None:
    """Écriture atomique : fichier temporaire puis remplacement (jamais de JSON à moitié écrit)."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    replace_file(tmp, path)


class RunLock:
    """Une seule instance à la fois sur les mêmes fichiers (CSV, seen.json, session).

    Deux passes en parallèle vérifieraient les mêmes liens (débit doublé) et la dernière
    écraserait le CSV de l'autre. Verrou du système (msvcrt / fcntl) : il disparaît avec
    le processus, même tué, donc jamais de verrou orphelin.
    """

    # Sous Windows le verrou est obligatoire (octet illisible pour les autres) : on
    # verrouille un octet loin après le PID écrit au début du fichier.
    _OFFSET = 4096

    def __init__(self, path: Path):
        self.path = path
        self.fh: Any = None

    def acquire(self) -> bool:
        if self.fh is not None:
            return True
        try:
            fh = open(self.path, "a+b")  # crée le fichier sans l'effacer
        except OSError:
            return True  # dossier en lecture seule... : on ne bloque pas le script pour ça
        try:
            if os.name == "nt":
                import msvcrt

                os.lseek(fh.fileno(), self._OFFSET, os.SEEK_SET)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            return False
        try:
            fh.truncate(0)
            fh.write(f"{os.getpid()}\n".encode())
            fh.flush()
        except OSError:
            pass
        self.fh = fh
        return True

    def release(self) -> None:
        if self.fh is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                os.lseek(self.fh.fileno(), self._OFFSET, os.SEEK_SET)
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        self.fh.close()  # le fichier reste : le supprimer ouvrirait une course entre instances
        self.fh = None

    def holder(self) -> str:
        try:
            pid = self.path.read_text(encoding="ascii", errors="replace").strip()
        except OSError:
            pid = ""
        return f"PID {pid}" if pid.isdigit() else "PID inconnu"


class StateStore:
    """Identité persistée par source (profil d'empreinte, cookies, device id) + blocages et
    pauses. Revenir avec la même identité ressemble à un visiteur régulier ; arriver « neuf »
    toutes les 5 minutes est justement ce que les anti-bots repèrent."""

    def __init__(self, path: str):
        self.path = Path(path)
        self.data: dict[str, dict[str, Any]] = {}
        self.lock = threading.RLock()  # les sources tournent en parallèle et sauvegardent chacune
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self.data = loaded
            except Exception:
                self.data = {}

    def src(self, name: str) -> dict[str, Any]:
        st = self.data.get(name)
        if not isinstance(st, dict):
            st = self.data[name] = {}
        return st

    def save(self) -> None:
        with self.lock:
            for attempt in range(3):
                try:
                    write_json(self.path, self.data)
                    return
                except RuntimeError:  # un autre thread modifiait l'état pendant l'écriture : on refait
                    time.sleep(0.05 * (attempt + 1))
                except Exception as e:
                    print(f"  [!] État de session non sauvegardé: {e}", file=sys.stderr)
                    return

    def cooldown_left(self, name: str) -> float:
        return max(0.0, float(self.src(name).get("cooldown_until") or 0) - time.time())

    def strike(self, name: str, cfg: dict[str, Any]) -> float:
        """Blocage : pause exponentielle (15 min, 30 min, 1 h... plafonnée), identité jetée."""
        st = self.src(name)
        n = int(st.get("strikes") or 0) + 1
        wait = min(float(cfg["cooldown_max"]), float(cfg["cooldown_base"]) * 2 ** (n - 1))
        wait *= random.uniform(0.9, 1.2)
        st["strikes"] = n
        st["cooldown_until"] = time.time() + wait
        st["cookies"] = []
        st.pop("profile", None)
        st.pop("device_id", None)
        self.save()
        return wait

    def ok(self, name: str) -> None:
        st = self.src(name)
        st["strikes"] = 0
        st["cooldown_until"] = 0


def retry_after(r: Any) -> float | None:
    """En-tête Retry-After en secondes (plafonné à 2 min), None s'il est absent."""
    try:
        ra = (r.headers.get("retry-after") or "").strip()
    except Exception:
        return None
    return min(float(ra), 120.0) if ra.isdigit() else None


class Client:
    """Session HTTP d'une source : empreinte curl_cffi stable tant que ça passe, cookies
    persistés (dont `datadome`), proxy optionnel.

    Sur 403/429/challenge : attente (Retry-After ou backoff) puis nouvelle identité
    complète, au plus `max_retries` fois ; ensuite SourceError(blocked=True). curl_cffi
    n'exécute pas de JS : un captcha est évité (débit faible, identité cohérente), pas résolu.
    """

    def __init__(self, source: str, cfg: dict[str, Any], store: StateStore, mobile: bool = False):
        self.source = source
        self.cfg = cfg
        self.store = store
        self.pool = MOBILE_PROFILES if mobile else DESKTOP_PROFILES
        st = store.src(source)
        self.profile = st.get("profile") if st.get("profile") in self.pool else random.choice(self.pool)
        st["profile"] = self.profile
        self.session = None
        self._open(restore=True)

    def _open(self, restore: bool) -> None:
        proxy = (self.cfg.get("proxy") or "").strip()
        proxies = {"http": proxy, "https": proxy} if proxy else None
        if _HAS_CURL:
            kw: dict[str, Any] = {"impersonate": self.profile}
            if proxies:
                kw["proxies"] = proxies
            self.session = _curl_requests.Session(**kw)
        else:
            self.session = _requests.Session()
            if proxies:
                self.session.proxies.update(proxies)
        if not restore:
            return
        now = time.time()
        for c in self.store.src(self.source).get("cookies") or []:
            try:
                if c.get("expires") and float(c["expires"]) < now:
                    continue
                self.session.cookies.set(c["name"], c["value"], domain=c.get("domain") or "",
                                         path=c.get("path") or "/")
            except Exception:
                continue

    def _jar(self) -> Any:
        return getattr(self.session.cookies, "jar", self.session.cookies)

    def _dump_cookies(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        try:
            for c in self._jar():
                if c.value is not None:
                    out.append({"name": c.name, "value": c.value, "domain": c.domain, "path": c.path,
                                "expires": c.expires})
        except Exception:
            pass
        return out[:80]

    def cookie(self, name: str) -> str | None:
        try:
            for c in self._jar():
                if c.name == name and c.value:
                    return c.value
        except Exception:
            pass
        return None

    def rotate(self) -> None:
        """Nouvelle identité complète : autre profil d'empreinte, cookies vidés."""
        try:
            self.session.close()
        except Exception:
            pass
        others = [p for p in self.pool if p != self.profile] or self.pool
        self.profile = random.choice(others)
        st = self.store.src(self.source)
        st["profile"] = self.profile
        st["cookies"] = []
        self._open(restore=False)

    def close(self) -> None:
        st = self.store.src(self.source)
        if not self.store.cooldown_left(self.source):
            st["profile"] = self.profile
            st["cookies"] = self._dump_cookies()
        try:
            self.session.close()
        except Exception:
            pass
        self.store.save()

    @staticmethod
    def _is_challenge(r: Any) -> bool:
        ctype = (r.headers.get("content-type") or "").lower()
        if r.status_code == 200 and "json" in ctype:
            return False
        try:
            head = (r.text or "")[:6000].lower()
        except Exception:
            return False
        if any(m in head for m in CHALLENGE_MARKERS):
            return True
        return "splashui" in str(getattr(r, "url", "")).lower()

    def _backoff(self, r: Any, attempt: int) -> float:
        ra = retry_after(r) if r is not None else None
        if ra is not None:
            return ra + random.uniform(0.5, 2.0)
        base = float(self.cfg["backoff_base"])
        return base * 2 ** (attempt - 1) + random.uniform(0, base)

    def request(self, method: str, url: str, *, retry_on=(403, 429), on_rotate=None, **kw):
        kw.setdefault("timeout", self.cfg["timeout"])
        max_retries = int(self.cfg["max_retries"])
        attempt = 0
        while True:
            try:
                r = self.session.request(method, url, **kw)
            except Exception as e:
                if attempt >= 1 or STOP.is_set():
                    raise SourceError(f"réseau: {e}") from e
                attempt += 1
                pause(self._backoff(None, attempt))
                continue

            challenge = self._is_challenge(r)
            if r.status_code not in retry_on and not challenge:
                return r
            what = f"HTTP {r.status_code}" + (" + challenge anti-bot" if challenge else "")
            if attempt >= max_retries:
                raise SourceError(what, blocked=True)
            attempt += 1
            wait = self._backoff(r, attempt)
            print(f"  [!] {self.source}: {what} -> pause {wait:.0f}s puis nouvelle identité ({attempt}/{max_retries})",
                  file=sys.stderr)
            pause(wait)
            if STOP.is_set():
                raise SourceError("arrêt demandé (Ctrl+C)")
            self.rotate()
            if on_rotate:
                on_rotate(self)


def source_failed(source: str, e: SourceError, store: StateStore, cfg: dict[str, Any]) -> None:
    if not e.blocked:
        print(f"  [!] {source}: {e}", file=sys.stderr)
        return
    wait = store.strike(source, cfg)
    print(
        f"  [!] {source}: {e} malgré les nouveaux essais -> source en pause ~{wait / 60:.0f} min.\n"
        "      C'est l'IP qui est scorée, pas l'empreinte : insister aggrave le score. "
        "Attends, change d'IP, ou passe un proxy résidentiel (--proxy).",
        file=sys.stderr,
    )


def shuffled(items: Iterable[Any]) -> list[Any]:
    items = list(items)
    random.shuffle(items)
    return items


def polite_sleep(lo: float | None = None, hi: float | None = None) -> None:
    """Pause aléatoire, avec de temps en temps une pause longue (un rythme régulier est un signal)."""
    a, b = CONFIG["request_delay"]
    t = random.uniform(a if lo is None else lo, b if hi is None else hi)
    if lo is None and random.random() < CONFIG.get("long_pause_chance", 0.0):
        t += random.uniform(3.0, 8.0)
    pause(t)


def first_line(e: BaseException) -> str:
    """Première ligne utile d'une erreur (celles de Playwright/Selenium font 30 lignes)."""
    text = str(e.__cause__ or e)
    return next((ln.strip() for ln in text.splitlines() if ln.strip()), e.__class__.__name__)[:160]


# ---------- Exécution en parallèle : une source par thread ----------
STOP = threading.Event()  # levé par Ctrl+C : chaque source s'arrête après sa requête en cours


def pause(seconds: float) -> None:
    """time.sleep qu'un Ctrl+C interrompt (STOP) : les threads des sources ne traînent pas."""
    if seconds > 0:
        STOP.wait(seconds)


def run_parallel(jobs: dict[str, Callable[[], Any]]) -> dict[str, Any]:
    """Lance chaque tâche dans son thread et attend la fin de toutes -> {nom: résultat}.

    Une tâche qui plante est signalée sans arrêter les autres. Ctrl+C : STOP est levé, on
    attend que chaque tâche finisse sa requête en cours (et ferme son navigateur), puis le
    KeyboardInterrupt remonte comme avant.
    """
    STOP.clear()
    results: dict[str, Any] = {}

    def runner(name: str, job: Callable[[], Any]) -> None:
        try:
            results[name] = job()
        except Exception as e:  # une source cassée ne doit pas faire perdre les autres
            print(f"  [!] {name}: erreur inattendue: {e!r}", file=sys.stderr)

    threads = [threading.Thread(target=runner, args=(name, job), name=name, daemon=True)
               for name, job in jobs.items()]
    for t in threads:
        t.start()
    try:
        for t in threads:
            while t.is_alive():
                t.join(0.5)  # par petits bouts : un join() sans délai ignore Ctrl+C sous Windows
    except KeyboardInterrupt:
        STOP.set()
        for t in threads:
            t.join(60)
        raise
    return results


# ---------- Navigateur visible : Playwright ou Selenium ----------
BROWSER_ENGINES = ("playwright", "selenium")
BROWSER_SOURCES = ("leboncoin", "ebay")  # Vinted reste en HTTP : son API répond bien
BROWSER_ARGS = ["--disable-blink-features=AutomationControlled", "--lang=fr-FR", "--window-size=1280,900"]
_ENGINE_NOTED: set[str] = set()

# fetch() lancé depuis la page du site : ses cookies, son empreinte TLS, ses en-têtes.
FETCH_JS = """async (a) => {
  const r = await fetch(a.url, {method: a.method, headers: a.headers, body: a.body, credentials: "include"});
  const headers = {};
  r.headers.forEach((v, k) => { headers[k] = v; });
  return {status: r.status, url: r.url, headers: headers, text: await r.text()};
}"""


def browser_engine(source: str, cfg: dict[str, Any]) -> str:
    """Moteur d'une source : celui de `browser` s'il est installé, sinon l'autre, sinon "http"."""
    wanted = str((cfg.get("browser") or {}).get(source) or "http").lower()
    if source not in BROWSER_SOURCES or wanted not in BROWSER_ENGINES:
        return "http"
    import importlib.util

    note = source not in _ENGINE_NOTED
    _ENGINE_NOTED.add(source)
    for engine in (wanted, *(e for e in BROWSER_ENGINES if e != wanted)):
        if importlib.util.find_spec(engine):
            if engine != wanted and note:
                print(f"  [!] {source}: {wanted} n'est pas installé, {engine} à la place"
                      f"  (pip install -r requirements.txt)", file=sys.stderr)
            return engine
    if note:
        print(f"  [!] {source}: ni Playwright ni Selenium installés -> sans navigateur"
              "  (pip install -r requirements.txt)", file=sys.stderr)
    return "http"


@dataclass
class PageResponse:
    """Page ou réponse lue dans le navigateur, avec ce que le reste du code attend d'une
    réponse HTTP (status_code, url, headers, text, json, iter_content)."""

    status_code: int
    url: str
    text: str
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def content(self) -> bytes:
        return self.text.encode("utf-8", "replace")

    def json(self) -> Any:
        return json.loads(self.text)

    def iter_content(self, size: int = 65536) -> Iterable[bytes]:
        data = self.content
        return (data[i:i + size] for i in range(0, len(data), size))

    def close(self) -> None:
        pass


def _page_status(page_html: str) -> int:
    """Selenium ne donne pas le code HTTP : 403 pour une page de refus (challenge anti-bot,
    page d'erreur Akamai d'eBay « Something went wrong »), sinon 200."""
    head = page_html[:6000].lower()
    refused = any(m in head for m in CHALLENGE_MARKERS) or 'id="error-info"' in head
    return 403 if refused or "<title>error page" in head else 200


class Browser:
    """Navigateur visible (Edge ou Chrome installé) piloté par Playwright ou Selenium.

    Un profil persistant par source (`browser_profile_dir`) : les cookies anti-bot (DataDome,
    Akamai) restent d'une passe à l'autre, comme pour un visiteur régulier. Même interface
    que `Client` (request, cookie, rotate, close) :
    - GET : la page est ouverte dans la fenêtre (vraie navigation, JavaScript exécuté) ;
    - POST ou `xhr=True` : fetch() lancé depuis la page du site, avec ses cookies.
    Un challenge s'affiche dans la fenêtre : on attend qu'il passe (le JavaScript du site le
    résout souvent seul, sinon c'est un captcha à faire à la main, `captcha_wait` secondes).
    S'utilise dans le thread qui l'a ouvert (Playwright l'exige).
    """

    def __init__(self, source: str, cfg: dict[str, Any], engine: str, home: str):
        self.source, self.cfg, self.engine, self.home = source, cfg, engine, home
        self.page: Any = None    # Playwright
        self.driver: Any = None  # Selenium
        self._pw: Any = None
        self._ctx: Any = None
        self.next_at = 0.0
        profile = Path(cfg["session_file"]).with_name(cfg.get("browser_profile_dir") or "browser_profiles") / source
        try:
            profile.mkdir(parents=True, exist_ok=True)
            if engine == "playwright":
                self._open_playwright(profile.resolve())
            else:
                self._open_selenium(profile.resolve())
        except Exception as e:
            self.close()
            raise SourceError(f"navigateur {engine} impossible à lancer : {first_line(e)}") from e

    def _proxy(self) -> tuple[str, str, str]:
        p = urlsplit((self.cfg.get("proxy") or "").strip())
        if not p.hostname:
            return "", "", ""
        server = f"{p.scheme or 'http'}://{p.hostname}" + (f":{p.port}" if p.port else "")
        return server, unquote(p.username or ""), unquote(p.password or "")

    def _open_playwright(self, profile: Path) -> None:
        from playwright.sync_api import sync_playwright  # type: ignore

        kw: dict[str, Any] = {}
        server, user, password = self._proxy()
        if server:
            kw["proxy"] = {"server": server, **({"username": user, "password": password} if user else {})}
        self._pw = sync_playwright().start()
        self._ctx = self._pw.chromium.launch_persistent_context(
            str(profile), channel=self.cfg.get("browser_channel") or "msedge", headless=False,
            ignore_default_args=["--enable-automation"], args=BROWSER_ARGS, locale="fr-FR",
            no_viewport=True, **kw)
        self._ctx.set_default_timeout(float(self.cfg["timeout"]) * 1000)
        self.page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()

    def _open_selenium(self, profile: Path) -> None:
        from selenium import webdriver  # type: ignore

        chrome = (self.cfg.get("browser_channel") or "msedge") == "chrome"
        opts = webdriver.ChromeOptions() if chrome else webdriver.EdgeOptions()
        for arg in BROWSER_ARGS + [f"--user-data-dir={profile}"]:
            opts.add_argument(arg)
        server, user, _ = self._proxy()
        if server:
            opts.add_argument(f"--proxy-server={server}")
            if user:
                print(f"  [!] {self.source}: Selenium ne passe pas l'identifiant du proxy : utilise Playwright",
                      file=sys.stderr)
        opts.add_experimental_option("excludeSwitches", ["enable-automation"])
        opts.add_experimental_option("useAutomationExtension", False)
        self.driver = (webdriver.Chrome if chrome else webdriver.Edge)(options=opts)
        self.driver.set_page_load_timeout(float(self.cfg["timeout"]))
        self.driver.set_script_timeout(float(self.cfg["timeout"]))

    def _url(self) -> str:
        return self.page.url if self.page is not None else self.driver.current_url

    def _html(self) -> str:
        return self.page.content() if self.page is not None else self.driver.page_source

    def _goto(self, url: str) -> PageResponse:
        pause(self.next_at - time.time())
        try:
            if self.page is not None:
                r = self.page.goto(url, wait_until="domcontentloaded")
                page_html, status = self.page.content(), (r.status if r else 0)
            else:
                self.driver.get(url)
                page_html, status = self.driver.page_source, 0
            # Code HTTP de Playwright ; sans code (Selenium) ou 200 avec une page de refus : d'après la page.
            if status < 400:
                status = _page_status(page_html)
            return PageResponse(status, self._url(), page_html)
        finally:
            lo, hi = self.cfg.get("browser_delay") or (3.0, 7.0)
            self.next_at = time.time() + random.uniform(float(lo), float(hi))

    def _fetch(self, method: str, url: str, headers: dict[str, str], body: str | None) -> PageResponse:
        if urlsplit(self._url()).hostname != urlsplit(self.home).hostname:
            self._goto(self.home)  # fetch() doit partir d'une page du site (cookies, CORS)
        arg = {"url": url, "method": method, "headers": headers, "body": body}
        if self.page is not None:
            res = self.page.evaluate(FETCH_JS, arg)
        else:
            res = self.driver.execute_script(f"return ({FETCH_JS})(arguments[0]);", arg)
        res = res or {}
        return PageResponse(int(res.get("status") or 0), str(res.get("url") or url), str(res.get("text") or ""),
                            {str(k).lower(): str(v) for k, v in (res.get("headers") or {}).items()})

    def open(self, url: str, xhr: bool = False, headers: dict[str, str] | None = None,
             method: str = "GET", body: str | None = None) -> PageResponse:
        """Page ouverte dans la fenêtre, ou fetch() depuis la page du site (`xhr`, POST)."""
        if xhr or method != "GET" or body is not None:
            return self._fetch(method, url, headers or {}, body)
        return self._goto(url)

    def request(self, method: str, url: str, *, retry_on=(403, 429), on_rotate=None, **kw) -> PageResponse:
        """Comme Client.request (`params`, `json`, `headers`). Refus ou challenge : on attend
        qu'il passe dans la fenêtre, une fois, puis SourceError(blocked=True)."""
        if kw.get("params"):
            url += ("&" if "?" in url else "?") + urlencode(kw["params"])
        body = None if kw.get("json") is None else json.dumps(kw["json"])
        xhr = bool(kw.get("xhr")) or method != "GET" or body is not None
        for attempt in range(2):
            try:
                r = self.open(url, xhr=xhr, headers=kw.get("headers"), method=method, body=body)
            except Exception as e:
                raise SourceError(f"navigateur : {first_line(e)}") from e
            challenge = Client._is_challenge(r)
            if r.status_code not in retry_on and not challenge:
                return r
            # Une page d'erreur simple (eBay 403) ne se résout pas : inutile d'insister.
            if attempt == 0 and (challenge or xhr) and self.solve(reload=xhr):
                continue
            what = f"HTTP {r.status_code}" + (" + challenge anti-bot" if challenge else "")
            raise SourceError(f"{what} (navigateur {self.engine})", blocked=True)
        raise SourceError("navigateur : refus")

    def _shows_challenge(self) -> bool:
        head, url = self._html()[:6000].lower(), self._url().lower()
        return any(m in head or m in url for m in CHALLENGE_MARKERS)

    def solve(self, reload: bool = True) -> bool:
        """Après un refus : la page du site est rechargée (`reload`) ; si elle montre un
        challenge, on attend qu'il disparaisse (captcha résolu à la main au besoin).
        -> True si la voie est libre."""
        try:
            if reload:
                r = self._goto(self.home)
                if r.status_code < 400 and not Client._is_challenge(r):
                    return True
            wait = float(self.cfg.get("captcha_wait") or 0)
            if wait <= 0 or not self._shows_challenge():
                return False
            print(f"  [!] {self.source} : vérification anti-bot dans la fenêtre du navigateur -> résous le"
                  f" captcha s'il y en a un ({wait:.0f} s max)", file=sys.stderr)
            end = time.time() + wait
            while time.time() < end and not STOP.is_set():
                pause(2.0)
                if not self._shows_challenge():
                    pause(random.uniform(1.0, 2.5))
                    return True
        except Exception:
            pass
        return False

    def rotate(self) -> None:
        """Pas de nouvelle identité possible (c'est le profil du navigateur) : on recharge le
        site et on laisse passer un éventuel challenge."""
        self.solve(reload=True)

    def cookie(self, name: str) -> str | None:
        try:
            jar = self._ctx.cookies() if self._ctx is not None else self.driver.get_cookies()
        except Exception:
            return None
        return next((c.get("value") for c in jar if c.get("name") == name and c.get("value")), None)

    def close(self) -> None:
        for obj, method in ((self._ctx, "close"), (self._pw, "stop"), (self.driver, "quit")):
            if obj is not None:
                try:
                    getattr(obj, method)()
                except Exception:
                    pass
        self._ctx = self._pw = self.driver = self.page = None


# =============================================================================
#  4. Localisation (centre + rayon de recherche)
# =============================================================================
GEO_API = "https://geo.api.gouv.fr/communes"  # découpage administratif, API publique sans clé


class LocationError(Exception):
    """`location` / `location_coords` inutilisable : on s'arrête au lieu de chercher en
    silence dans toute la France."""


def distance_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Distance à vol d'oiseau (haversine)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lng2 - lng1) / 2) ** 2)
    return 6371.0 * 2 * math.asin(math.sqrt(min(1.0, a)))


def search_radius_km(cfg: dict[str, Any]) -> float:
    return max(1.0, float(cfg.get("radius_km") or 0))


def resolve_location(cfg: dict[str, Any], store: StateStore) -> dict[str, Any] | None:
    """Centre de recherche `{"label", "city", "lat", "lng"}`, ou None = toute la France.

    `location_coords` est pris tel quel. Sinon `location` est géocodé (centre de la commune ;
    code postal partagé : la commune nommée, sinon la plus peuplée), puis mis en cache dans
    session_state.json.
    """
    query = re.sub(r"\s+", " ", str(cfg.get("location") or "")).strip()
    coords = cfg.get("location_coords")
    if coords:
        try:
            lat, lng = (float(x) for x in coords)
        except (TypeError, ValueError):
            raise LocationError(f"location_coords invalide : {coords!r} (attendu : (lat, lng))") from None
        if not (-90 <= lat <= 90 and -180 <= lng <= 180):
            raise LocationError(f"location_coords hors limites : {coords!r} (attendu : (lat, lng))")
        return {"label": query or f"{lat:.4f}, {lng:.4f}", "city": query, "lat": lat, "lng": lng}
    if not query:
        return None

    cached = store.data.get("geo")
    if isinstance(cached, dict) and cached.get("query") == query and cached.get("lat") is not None:
        return cached

    zipcode = re.search(r"\b\d{5}\b", query)
    name = re.sub(r"\b\d{5}\b", " ", query).strip(" ,-")
    params: dict[str, Any] = {"fields": "nom,centre,codeDepartement,population", "format": "json"}
    if zipcode:
        params["codePostal"] = zipcode.group(0)
    else:
        params.update(nom=name, boost="population", limit=5)
    try:
        r = (_requests or _curl_requests).get(GEO_API, params=params, timeout=cfg["timeout"])
        found = r.json() if r.status_code == 200 else []
    except Exception as e:
        raise LocationError(
            f"coordonnées de « {query} » introuvables ({e.__class__.__name__}) : réessaie, ou"
            " renseigne location_coords = (lat, lng)"
        ) from None
    communes = [
        c for c in (found if isinstance(found, list) else [])
        if isinstance(c, dict) and len((c.get("centre") or {}).get("coordinates") or []) == 2
    ]
    if zipcode and name:  # "Lyon 69003", "33140 Cadaujac"
        wanted = norm(name)
        communes = [c for c in communes if wanted in norm(c.get("nom") or "")] or communes
    if not communes:
        raise LocationError(f"« {query} » ne correspond à aucune commune : vérifie la ville ou le code postal")
    pick = max(communes, key=lambda c: c.get("population") or 0) if zipcode else communes[0]
    lng, lat = (float(x) for x in pick["centre"]["coordinates"])  # GeoJSON : [lng, lat]
    geo = {
        "query": query,
        "label": f"{pick.get('nom')} ({pick.get('codeDepartement') or '?'})",
        "city": pick.get("nom") or "",
        "lat": lat,
        "lng": lng,
    }
    store.data["geo"] = geo
    store.save()
    return geo


# =============================================================================
#  5. Annonces : modèle, texte, filtres, score
# =============================================================================
@dataclass
class Deal:
    source: str
    uid: str
    title: str
    price: float
    url: str
    shipping: float = 0.0
    location: str = ""
    description: str = ""
    games: int = 0
    controllers: int = 0
    model: str = ""
    score: float = 0.0
    reasons: list[str] = field(default_factory=list)
    found_at: str = ""
    seller: str = ""  # identifiant du vendeur : repère une annonce republiée sous un nouvel id
    distance_km: float | None = None  # distance au centre `location` (Leboncoin)

    @property
    def total(self) -> float:
        return round(self.price + self.shipping, 2)

    @property
    def price_per_game(self) -> float | None:
        if self.games <= 0:
            return None
        return round(self.total / (self.games + 1), 2)  # +1 = la console

    def key(self) -> str:
        return f"{self.source}:{self.uid or self.url}"


def strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")


def norm(s: str) -> str:
    s = strip_accents((s or "").lower())
    s = re.sub(r"[  ]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


PRICE_RE = re.compile(r"(\d[\d\s.,]*)\s*(?:€|eur|euros?)", re.I)


def parse_price(text: str) -> float | None:
    """'1 234,56 €' / '1.234,56 EUR' / '450.00' -> float"""
    if not text:
        return None
    t = str(text).replace(" ", " ").replace(" ", " ")
    m = PRICE_RE.search(t) or re.search(r"(\d[\d\s.,]*)", t)
    if not m:
        return None
    raw = m.group(1).strip().replace(" ", "")
    if "," in raw and "." in raw:
        raw = raw.replace(".", "").replace(",", ".")
    elif "," in raw:
        raw = raw.replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(\.\d{3})+", raw):  # "1.234" = 1234
        raw = raw.replace(".", "")
    try:
        return float(raw)
    except ValueError:
        return None


def find_broken(text: str):
    for m in BROKEN_RE.finditer(text):
        if not NEGATION_RE.search(text[max(0, m.start() - 30):m.start()]):
            return m
    return None


def detect_games(text: str) -> int:
    """Nombre de jeux détectés (approximatif)."""
    t = PS5_RE.sub(" ", norm(text))  # sinon "PS5 jeux" = "5 jeux"
    t = NO_GAMES_RE.sub(" ", t)       # "vendue sans jeux" ne compte pas
    n = 0
    for m in re.finditer(rf"(?<![\w.,])(\d{{1,2}})\s*(?:{GAME_WORDS})\b", t):
        n = max(n, int(m.group(1)))
    # "lot" seul ne prouve pas qu'il y a un jeu (lot console + manette)
    if n == 0 and re.search(rf"(?<!\w)({GAME_WORDS_ALONE}|ludotheque|bundle)\b", t):
        n = 1
    n = max(n, len(set(KNOWN_GAMES.findall(t))))
    return min(n, 20)


def detect_controllers(text: str) -> int:
    t = norm(text)
    if re.search(r"\b(2|deux|3|trois)\s*(manettes?|dualsense)", t):
        return 2
    return 1 if CONTROLLER_RE.search(t) else 0


def detect_model(text: str) -> str:
    t = norm(text)
    return next((name for name, rx in MODEL_HINTS.items() if rx.search(t)), "")


def is_relevant(title: str, desc: str, price: float, cfg: dict[str, Any]) -> tuple[bool, str]:
    """Est-ce une console PS5 à vendre, qui marche (pas un jeu, un accessoire, une demande) ?"""
    t, d = norm(title), norm(desc)

    if not (PS5_RE.search(t) or PS5_RE.search(d[:300])):
        return False, "pas PS5"
    if price < cfg["min_price"]:
        return False, f"prix < {cfg['min_price']:.0f} (accessoire/jeu/arnaque)"
    for rx, why in ((HARD_EXCLUDE_RE, "pas une console"), (DEMAND_RE, "annonce de recherche"),
                    (TRADE_RE, "échange/troc")):
        m = rx.search(t)
        if m:
            return False, f"{why} ({m.group(0)})"

    if "console" not in t:
        low_price = price < cfg.get("min_price_no_console_word", 260)
        t2 = PS5_RE.sub("ps5", t)  # "play station 5" -> "ps5" : "station" n'est pas un dock
        m = ACCESSORY_RE.search(t2)
        if m:
            # "PS5 + manette + jeux" à prix de console = un lot ; "Manette PS5" = un accessoire
            pos = t2.find("ps5")
            if not (0 <= pos < m.start() and not low_price):
                return False, f"accessoire/jeu ({m.group(0)})"
        if low_price and KNOWN_GAMES.search(t) and not GAMES_RE.search(t):  # "FC 25 PS5"
            return False, "jeu seul"
        if low_price and not detect_model(t):
            return False, "titre sans 'console' et prix bas"

    if cfg["require_working"]:
        m = find_broken(t) or find_broken(d[:400])
        if m:
            return False, f"annonce 'cassée' ({m.group(0)})"
    return True, ""


def compute_score(deal: Deal, cfg: dict[str, Any]) -> Deal:
    budget = cfg["budget_max"] or 1.0
    suspicious = deal.price < cfg.get("market_floor", 0) * 0.8  # trop beau pour être vrai
    s = 45.0
    s += 35.0 * max(0.0, 1.0 - deal.total / budget)
    s += min(deal.games, 5) * 6.0
    s += 6.0 if deal.controllers >= 2 else (3.0 if deal.controllers == 1 else 0.0)
    s += {"slim": 4.0, "disc": 3.0}.get(deal.model, 0.0)
    s += 2.0 if deal.shipping == 0 else 0.0
    if suspicious:
        s = min(s, 55.0)

    reasons: list[str] = []
    if deal.games >= 3:
        reasons.append(f"{deal.games} jeux")
    if deal.controllers >= 2:
        reasons.append("2 manettes")
    if deal.total <= budget * 0.7:
        reasons.append("bien sous le budget")
    if deal.model:
        reasons.append(deal.model)
    if suspicious:
        reasons.append("prix suspect, à vérifier")
    deal.score = round(max(0.0, min(100.0, s)), 1)
    deal.reasons = reasons
    return deal


def games_known(d: Deal, cfg: dict[str, Any], checked: dict[str, Any] | None) -> bool:
    """Jeux d'après le texte de la recherche, ou d'après la description et les photos déjà
    analysées (`checked`, voir GamesCheck). -> False si l'annonce est sans jeux et à écarter."""
    strict = d.source in cfg.get("games_strict_sources", ["leboncoin", "ebay"])
    hit = (checked or {}).get(listing_key(d.url)) if cfg.get("photo_check") and not strict else None
    if hit:
        d.games = max(d.games, _int(hit.get("jeux")))
    judged = strict or bool(hit and hit.get("photos"))
    return not (cfg["require_games"] and judged and d.games < cfg["min_games"])


def filter_deals(raw: Iterable[Deal], cfg: dict[str, Any], checked: dict[str, Any] | None = None) -> list[Deal]:
    """Garde les vraies affaires, sans doublon, triées par score (meilleur d'abord)."""
    dropped: dict[str, int] = {}

    def drop(why: str) -> None:
        dropped[why] = dropped.get(why, 0) + 1

    # Filet de sécurité si Leboncoin élargit la zone : 5 km de marge (position = centre de commune).
    radius = float(cfg.get("radius_km") or 0) if cfg.get("_geo") else 0.0
    uniq: dict[Any, Deal] = {}
    for d in raw:
        d.title = re.sub(r"\s+", " ", d.title).strip()
        if not d.title:
            continue
        if radius and d.distance_km is not None and d.distance_km > radius + 5:
            drop("hors zone")
            continue
        ok, why = is_relevant(d.title, d.description, d.price, cfg)
        if not ok:
            drop(why.split(" (")[0])
            continue
        if d.shipping == 0 and cfg["shipping_estimate"]:
            d.shipping = float(cfg["shipping_estimate"])
        if d.total > cfg["budget_max"]:
            drop("au-dessus du budget")
            continue

        text = d.title + " " + d.description
        d.games, d.controllers, d.model = detect_games(text), detect_controllers(text), detect_model(text)
        if not games_known(d, cfg, checked):
            drop("sans jeux")
            continue
        if cfg["require_controller"] and d.controllers < 2:
            drop("sans 2e manette")
            continue
        compute_score(d, cfg)
        if d.score < cfg["min_score"]:
            drop("score trop bas")
            continue
        sig = (d.source, re.sub(r"[^a-z0-9]", "", norm(d.title))[:60], int(d.price))
        uniq.setdefault(f"{d.source}:{d.uid}" if d.uid else sig, d)

    if dropped:
        print("  Filtré : " + ", ".join(f"{k} ({v})" for k, v in sorted(dropped.items(), key=lambda x: -x[1])))
    return sorted(uniq.values(), key=lambda x: (-x.score, x.total))


# =============================================================================
#  6. Sources
# =============================================================================
# ---------- Leboncoin (API interne non officielle : depuis le site dans le navigateur, ou de l'app mobile) ----------
LBC_SEARCH_URL = "https://api.leboncoin.fr/finder/search"
LBC_HOME = "https://www.leboncoin.fr/"
# Le site web appelle la même API avec sa clé publique (relevé dans le navigateur le 18/11/2026).
# Ses pages de recherche n'embarquent plus les descriptions (`body` vide dans __NEXT_DATA__) :
# on interroge donc l'API depuis la page, qui les renvoie.
LBC_WEB_HEADERS = {"api_key": "ba0c2dad52b3ec", "Content-Type": "application/json", "Accept": "application/json"}


def _lbc_headers(cfg: dict[str, Any], store: StateStore) -> dict[str, str]:
    """Headers de l'app mobile, avec un identifiant d'appareil propre à cette installation (persisté)."""
    st = store.src("leboncoin")
    dev = st.get("device_id")
    if not dev:
        dev = st["device_id"] = secrets.token_hex(8).upper()
    return {
        "User-Agent": f"LBC;Android;14;SM-S918B;phone;{dev};wifi;{cfg['lbc_app_version']}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Accept-Language": "fr-FR,fr;q=0.9",
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-site",
    }


def _lbc_price(ad: dict[str, Any]) -> float:
    """Prix d'une annonce Leboncoin (recherche ou fiche) : `price_cents`, sinon `price: [530]`."""
    try:
        price = float(ad.get("price_cents") or 0) / 100.0
    except (TypeError, ValueError):
        price = 0.0
    if not price:
        p = ad.get("price") or []
        try:
            price = float(p[0] if isinstance(p, list) else p) if p else 0.0
        except (TypeError, ValueError, IndexError):
            price = 0.0
    return price


def _lbc_zone(cfg: dict[str, Any]) -> dict[str, Any]:
    """Filtre `location` de la recherche : cercle autour de `location`, sinon département."""
    geo = cfg.get("_geo")
    if geo:  # format de l'app (testé le 16/11/2026) : rayon en mètres
        area: dict[str, Any] = {
            "locationType": "city",
            "area": {"lat": geo["lat"], "lng": geo["lng"], "radius": int(search_radius_km(cfg) * 1000)},
        }
        if geo.get("city"):
            area["city"] = geo["city"]
        return {"locations": [area]}
    if cfg["lbc_department"]:
        return {"locations": [{"locationType": "department", "department_id": str(cfg["lbc_department"])}]}
    return {}


def _lbc_deal(ad: dict[str, Any], geo: dict[str, Any] | None) -> Deal:
    loc = ad.get("location") or {}
    owner = ad.get("owner") or {}
    dist = None
    if geo and loc.get("lat") is not None and loc.get("lng") is not None:
        try:
            dist = round(distance_km(geo["lat"], geo["lng"], float(loc["lat"]), float(loc["lng"])), 1)
        except (TypeError, ValueError):
            dist = None
    return Deal(
        source="leboncoin",
        uid=str(ad.get("list_id") or ""),
        title=(ad.get("subject") or "").strip(),
        price=_lbc_price(ad),
        url=ad.get("url") or "",
        location=" ".join(x for x in [loc.get("city"), str(loc.get("zipcode") or "")] if x),
        description=(ad.get("body") or "")[:1200],
        seller=str(owner.get("user_id") or owner.get("store_id") or ""),
        distance_km=dist,
    )


def _lbc_client(cfg: dict[str, Any], store: StateStore) -> tuple[Client | Browser, dict[str, str]]:
    """Navigateur (en-têtes du site web) ou mode "http" (identité de l'app mobile)."""
    engine = browser_engine("leboncoin", cfg)
    if engine == "http":
        return Client("leboncoin", cfg, store, mobile=True), _lbc_headers(cfg, store)
    return Browser("leboncoin", cfg, engine, LBC_HOME), dict(LBC_WEB_HEADERS)


def fetch_leboncoin(cfg: dict[str, Any], store: StateStore) -> list[Deal]:
    deals: list[Deal] = []
    client: Client | Browser | None = None
    headers: dict[str, str] = {}

    def on_rotate(_client: Client) -> None:  # mode "http" : nouvel appareil avec la nouvelle identité
        store.src("leboncoin").pop("device_id", None)
        headers.update(_lbc_headers(cfg, store))

    sort_by = cfg["lbc_sort"] or "price"
    geo = cfg.get("_geo")
    zone = _lbc_zone(cfg)
    try:
        client, headers = _lbc_client(cfg, store)
        print(f"  Leboncoin: {'navigateur ' + client.engine if isinstance(client, Browser) else 'API de l’app (HTTP)'}")
        for query in shuffled(cfg["queries"]["leboncoin"]):
            for cat in cfg["lbc_categories"]:
                if STOP.is_set():
                    break
                if isinstance(client, Browser):  # comme un visiteur : la page de recherche, puis l'API
                    client.request("GET", LBC_HOME + "recherche?" + urlencode({"category": cat, "text": query}))
                for page in range(1, cfg["lbc_pages"] + 1):
                    if STOP.is_set():
                        break
                    payload: dict[str, Any] = {
                        "filters": {
                            "category": {"id": str(cat)},
                            "enums": {"ad_type": ["offer"]},
                            "keywords": {"text": query},
                            "ranges": {"price": {"min": int(cfg["min_price"]), "max": int(cfg["budget_max"])}},
                            "location": zone,
                        },
                        "limit": 35,
                        "limit_alu": 0,
                        "offset": 35 * (page - 1),
                        "disable_total": True,
                        "extend": not geo,  # « élargir aux alentours » : pas quand on a choisi un rayon
                        "listing_source": "direct-search" if page == 1 else "pagination",
                        "sort_by": sort_by,
                        "sort_order": "asc" if sort_by == "price" else "desc",
                    }
                    if cfg["lbc_owner"] in ("private", "pro"):
                        payload["owner_type"] = cfg["lbc_owner"]

                    r = client.request("POST", LBC_SEARCH_URL, json=payload, headers=headers, on_rotate=on_rotate)
                    if r.status_code != 200:
                        print(f"  [!] Leboncoin HTTP {r.status_code}", file=sys.stderr)
                        break
                    try:
                        ads = (r.json() or {}).get("ads") or []
                    except Exception:
                        print("  [!] Leboncoin: réponse illisible (pas du JSON)", file=sys.stderr)
                        break
                    if not ads:
                        break
                    deals.extend(_lbc_deal(ad, geo) for ad in ads)
                    polite_sleep()
        store.ok("leboncoin")
    except SourceError as e:
        source_failed("leboncoin", e, store, cfg)
    finally:
        if client is not None:
            client.close()
    return deals


# ---------- Vinted (API interne svc-catalogue) ----------
def _amount(v: Any) -> float:
    """Vinted renvoie un prix soit en dict {'amount': '450.0'}, soit en chaîne."""
    if isinstance(v, dict):
        v = v.get("amount")
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def fetch_vinted(cfg: dict[str, Any], store: StateStore) -> list[Deal]:
    deals: list[Deal] = []
    base = cfg["vinted_domain"].rstrip("/")
    api = base.replace("https://www.", "https://api.")
    client = Client("vinted", cfg, store)
    headers = {
        # Pas de User-Agent : curl_cffi le cale sur le profil TLS (UA + Sec-CH-UA cohérents).
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.5",
        "Locale": "fr-FR",
        "Platform": "web",
        "X-Next-App": "marketplace-web",
        "Origin": base,
        "Referer": base + "/",
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-site",
    }
    if not _HAS_CURL:
        headers["User-Agent"] = cfg["user_agent"]

    def bootstrap(c: Client, force: bool = True) -> None:
        """Cookies (access_token_web / anon_id) + CSRF via la page d'accueil, comme le site.
        Avec les cookies de la passe précédente, on ne repasse pas par l'accueil."""
        headers.pop("X-Csrf-Token", None)
        headers.pop("X-Anon-Id", None)
        if force or not c.cookie("access_token_web"):
            nav = {"Accept-Language": headers["Accept-Language"]}
            if not _HAS_CURL:
                nav["User-Agent"] = cfg["user_agent"]
            home = c.request("GET", base + "/", headers=nav)
            m = re.search(r'"CSRF_TOKEN"\s*:\s*"([^"]+)"', home.text or "")
            if m:
                headers["X-Csrf-Token"] = m.group(1)
            polite_sleep(0.8, 2.0)
        anon = c.cookie("anon_id")
        if anon:
            headers["X-Anon-Id"] = anon

    try:
        bootstrap(client, force=False)
        for query in shuffled(cfg["queries"]["vinted"]):
            headers["Referer"] = f"{base}/catalog?search_text={query.replace(' ', '+')}"
            for page in range(1, cfg["vinted_pages"] + 1):
                if STOP.is_set():
                    break
                params = {
                    "search_text": query,
                    "price_from": int(cfg["min_price"]),
                    "price_to": int(cfg["budget_max"]),
                    "per_page": cfg["vinted_per_page"],
                    "page": page,
                    "order": cfg.get("vinted_order", "newest_first"),
                    "currency": "EUR",
                }
                # 401 = cookie de session expiré : nouvelle identité + nouveau bootstrap, puis on rejoue
                r = client.request("GET", f"{api}/svc-catalogue/items", params=params, headers=headers,
                                   retry_on=(401, 403, 429), on_rotate=bootstrap)
                if r.status_code != 200:
                    print(f"  [!] Vinted HTTP {r.status_code}", file=sys.stderr)
                    break
                try:
                    items = (r.json() or {}).get("items") or []
                except Exception:
                    print("  [!] Vinted: réponse illisible (pas du JSON)", file=sys.stderr)
                    break
                if not items:
                    break
                for it in items:
                    price = _amount(it.get("price"))
                    total = _amount(it.get("total_item_price")) or price
                    deals.append(Deal(
                        source="vinted",
                        uid=str(it.get("id") or ""),
                        title=(it.get("title") or "").strip(),
                        price=price,
                        shipping=max(0.0, round(total - price, 2)),
                        url=base + (it.get("url") or ""),
                        description=f"{it.get('brand_title') or ''} {it.get('status') or ''}".strip(),
                        seller=str((it.get("user") or {}).get("id") or ""),
                    ))
                polite_sleep()
        store.ok("vinted")
    except SourceError as e:
        source_failed("vinted", e, store, cfg)
    finally:
        client.close()
    return deals


# ---------- eBay (API officielle Browse, sinon scraping HTML) ----------
def _ebay_token(cfg: dict[str, Any]) -> str | None:
    cid, secret = cfg.get("ebay_client_id"), cfg.get("ebay_client_secret")
    if not cid or not secret or _requests is None:
        return None
    import base64

    try:
        r = _requests.post(
            "https://api.ebay.com/identity/v1/oauth2/token",
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Authorization": "Basic " + base64.b64encode(f"{cid}:{secret}".encode()).decode(),
            },
            data={"grant_type": "client_credentials", "scope": "https://api.ebay.com/oauth/api_scope"},
            timeout=cfg["timeout"],
        )
        if r.status_code != 200:
            print(f"  [!] eBay token HTTP {r.status_code}: {r.text[:120]}", file=sys.stderr)
            return None
        return r.json().get("access_token")
    except Exception as e:
        print(f"  [!] eBay token: {e}", file=sys.stderr)
        return None


def _ebay_shipping(item: dict[str, Any]) -> float:
    """Frais de port de la 1re option de livraison qui en donne (0 si aucune)."""
    for opt in item.get("shippingOptions") or []:
        cost = (opt.get("shippingCost") or {}).get("value")
        if cost is not None:
            return float(cost)
    return 0.0


def fetch_ebay_api(cfg: dict[str, Any], token: str) -> list[Deal]:
    deals: list[Deal] = []
    headers = {
        "Authorization": f"Bearer {token}",
        "X-EBAY-C-MARKETPLACE-ID": cfg["ebay_marketplace"],
        "Accept": "application/json",
    }
    filters = [
        f"price:[{int(cfg['min_price'])}..{int(cfg['budget_max'])}]",
        "priceCurrency:EUR",
        "conditions:{USED|SELLER_REFURBISHED}",
        "buyingOptions:{FIXED_PRICE}",
        "deliveryCountry:FR",
    ]
    if cfg["ebay_free_shipping_only"]:
        filters.append("maxDeliveryCost:0")
    for query in cfg["queries"]["ebay"]:
        offset = 0
        for _ in range(cfg["ebay_pages"]):
            params = {"q": query, "limit": 200, "offset": offset, "filter": ",".join(filters), "sort": "price"}
            try:
                r = _requests.get("https://api.ebay.com/buy/browse/v1/item_summary/search",
                                  params=params, headers=headers, timeout=cfg["timeout"])
            except Exception as e:
                print(f"  [!] eBay réseau: {e}", file=sys.stderr)
                return deals
            if r.status_code != 200:
                print(f"  [!] eBay API HTTP {r.status_code}: {r.text[:160]}", file=sys.stderr)
                return deals
            items = (r.json() or {}).get("itemSummaries") or []
            if not items:
                break
            for it in items:
                deals.append(Deal(
                    source="ebay",
                    uid=str(it.get("itemId") or ""),
                    title=(it.get("title") or "").strip(),
                    price=float(((it.get("price") or {}).get("value")) or 0),
                    shipping=_ebay_shipping(it),
                    url=it.get("itemWebUrl") or "",
                    location=((it.get("itemLocation") or {}).get("country") or ""),
                    description=" ".join(x for x in [(it.get("condition") or ""),
                                                     (it.get("shortDescription") or "")] if x),
                    seller=str((it.get("seller") or {}).get("username") or ""),
                ))
            offset += len(items)
            polite_sleep()
    return deals


EBAY_HOME = "https://www.ebay.fr/"

# eBay glisse ce texte de lecteur d'écran dans le titre de chaque lien de résultat.
A11Y_JUNK_RE = re.compile(
    r"\s*la page s['’]ouvre dans une nouvelle fen[êe]tre ou un nouvel onglet\s*", re.I
)
# Ligne vendeur d'une carte : « replayaa 96,9% positives (311) »
EBAY_SELLER_RE = re.compile(r"^(\S+)\s+\d+(?:[.,]\d+)?\s*%\s*positi", re.I)
# Ligne provenance d'une carte : « de Allemagne »
EBAY_FROM_RE = re.compile(r"^de\s+([A-ZÀ-Ý][\w' -]{2,40})$")


def _ebay_card(li: Any) -> Deal | None:
    """Une carte `li.s-card` de la recherche (mise en page eBay de 2025-2026)."""
    item_id = str(li.get("data-listingid") or "")
    title_el = li.select_one(".s-card__title, .s-item__title")
    price_el = li.select_one(".s-card__price, .s-item__price")
    if not (item_id.isdigit() and title_el and price_el):
        return None
    for junk in title_el.select(".clipped"):  # texte pour lecteur d'écran
        junk.decompose()
    title = re.sub(r"\s{2,}", " ", A11Y_JUNK_RE.sub(" ", title_el.get_text(" ", strip=True))).strip(" -–—|,")
    title = re.sub(r"^nouvelle annonce\s*", "", title, flags=re.I)
    price = parse_price(price_el.get_text(" ", strip=True))  # « 180,00 EUR à 250,00 EUR » -> le plus bas
    if not title or not price or title.lower().startswith(("shop on ebay", "sponsoris")):
        return None
    ship, seller, origin = 0.0, "", ""
    for row in (r.get_text(" ", strip=True) for r in li.select(".s-card__attribute-row")):
        if row.startswith("+") and "livraison" in row.lower():  # « +9,99 EUR pour la livraison »
            ship = parse_price(row) or 0.0
        elif m := EBAY_SELLER_RE.match(row):
            seller = m.group(1)
        elif m := EBAY_FROM_RE.match(row):
            origin = m.group(1)
    sub = li.select_one(".s-card__subtitle, .s-item__subtitle")
    return Deal(source="ebay", uid=item_id, title=title, price=price, shipping=ship,
                url=f"https://www.ebay.fr/itm/{item_id}", location=origin,
                description=sub.get_text(" ", strip=True) if sub else "", seller=seller)


def _ebay_cards(page_html: str) -> tuple[list[Deal], bool]:
    """Annonces d'une page de recherche eBay -> (annonces, fin des résultats exacts ?).

    Les résultats sont les `li.s-card` de `ul.srp-results`. Un bandeau « Résultats
    correspondant à moins de mots » les suit : après, ce sont des annonces qui ne contiennent
    pas tous les mots (PS4, PS3...) puis des vendeurs étrangers, on s'arrête là.
    """
    from bs4 import BeautifulSoup

    river = BeautifulSoup(page_html, "lxml").select_one("ul.srp-results")
    if river is None:
        return [], True
    deals: list[Deal] = []
    for li in river.find_all("li", recursive=False):
        classes = " ".join(li.get("class") or [])
        if "srp-river-answer--REWRITE_START" in classes:
            return deals, True
        if "s-card" in classes or "s-item" in classes:
            deal = _ebay_card(li)
            if deal:
                deals.append(deal)
    return deals, False


def _ebay_html_scrape(cfg: dict[str, Any], client: Client | Browser, deals: list[Deal]) -> None:
    search_url = "https://www.ebay.fr/sch/i.html"
    headers = {
        "Accept-Language": "fr-FR,fr;q=0.9",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Upgrade-Insecure-Requests": "1",
    }
    if not _HAS_CURL:
        headers["User-Agent"] = cfg["user_agent"]

    # 1re visite : l'accueil pour les cookies, comme un visiteur. Cookies persistés : directement la recherche.
    referer = EBAY_HOME
    if not client.cookie("dp1"):
        client.request("GET", referer, headers=headers)
        polite_sleep(0.8, 2.0)

    for query in shuffled(cfg["queries"]["ebay"]):
        for page in range(1, cfg["ebay_pages"] + 1):
            if STOP.is_set():
                return
            params = {
                "_nkw": query,
                "_ipg": 120,
                "_pgn": page,
                "LH_BIN": 1,                       # achat immédiat
                "LH_ItemCondition": 3000,          # occasion
                "_udhi": int(cfg["budget_max"]),
                "_udlo": int(cfg["min_price"]),
                "_sop": 15,                        # prix + livraison croissants
                "LH_PrefLoc": 1,                   # France
            }
            if cfg["ebay_category_id"]:
                params["_sacat"] = cfg["ebay_category_id"]
            r = client.request("GET", search_url, params=params, headers={**headers, "Referer": referer})
            if r.status_code != 200:
                print(f"  [!] eBay HTML HTTP {r.status_code}", file=sys.stderr)
                return
            referer = str(getattr(r, "url", "") or search_url)
            found, last = _ebay_cards(r.text)
            deals.extend(found)
            polite_sleep()
            if last or not found:  # plus de résultat exact : la page suivante n'aurait que des approchants
                break


def fetch_ebay(cfg: dict[str, Any], store: StateStore) -> list[Deal]:
    token = _ebay_token(cfg)
    if token:
        print("  eBay: API officielle Browse")
        return fetch_ebay_api(cfg, token)
    engine = browser_engine("ebay", cfg)
    how = "scraping HTML" if engine == "http" else f"navigateur {engine}"
    print(f"  eBay: {how} (renseigne EBAY_CLIENT_ID/SECRET pour l'API officielle)")
    deals: list[Deal] = []
    client: Client | Browser | None = None
    try:
        client = Client("ebay", cfg, store) if engine == "http" else Browser("ebay", cfg, engine, EBAY_HOME)
        _ebay_html_scrape(cfg, client, deals)
        store.ok("ebay")
    except SourceError as e:
        source_failed("ebay", e, store, cfg)
        if e.blocked:
            print("      Renseigne EBAY_CLIENT_ID/SECRET pour utiliser l'API officielle.", file=sys.stderr)
    finally:
        if client is not None:
            client.close()
    return deals


# =============================================================================
#  7. CSV : lecture, fusion sans doublon, écriture
# =============================================================================
CSV_FIELDS = [
    "vu_le", "source", "score", "prix", "livraison", "total", "jeux", "jeux_vus", "modele",
    "titre", "ville", "distance_km", "vendeur", "url", "statut", "motif", "verifie_le", "echecs",
    "en_ligne_le",
]
CSV_DELIMITER = ";"

ST_OK = "ok"
ST_DEAD = "mort"
ST_UNKNOWN = "incertain"
ST_OVER = "hors budget"  # en ligne mais prix monté au-dessus du budget : retirée tout de suite

# Une annonce renvoyée par une recherche de la passe est en ligne : inutile d'ouvrir sa page.
SEEN_IN_SEARCH = "vu en recherche"

# Champs rafraîchis quand une annonce déjà présente réapparaît (`vu_le` = 1re apparition, gardé).
REFRESH_FIELDS = (
    "score", "prix", "livraison", "total", "jeux", "modele", "titre", "ville", "distance_km", "vendeur",
)

KNOWN_HOSTS = ("leboncoin.fr", "vinted.fr", "ebay.fr")
LISTING_ID_RES = (
    ("leboncoin", re.compile(r"leboncoin\.fr/(?:ad/[^/?#]+/|vi/)(\d+)", re.I)),
    ("vinted", re.compile(r"vinted\.[a-z.]+/items/(\d+)", re.I)),
    ("ebay", re.compile(r"ebay\.[a-z.]+/itm/(?:[^/?#]+/)?(\d+)", re.I)),
)


def canon_url(url: str) -> str:
    """Hôte + chemin de l'annonce, sans les paramètres de suivi (`itmmeta`, `_skw`, `utm_*`, ancre)."""
    u = re.sub(r"\s+", "", url or "").split("#", 1)[0]
    if not u:
        return ""
    m = re.match(r"^(?P<host>[a-z][a-z0-9+.-]*://[^/?#]+)(?P<path>[^?#]*)", u, re.I)
    if not m:
        return u.lower().rstrip("/")
    host, path = m.group("host").lower(), m.group("path")
    for rx, fmt in ((r"/ad/([^/]+)/(\d+)", "/ad/{}/{}"), (r"/items/(\d+)", "/items/{}"),
                    (r"/itm/(?:[^/]+/)?(\d+)", "/itm/{}")):
        m = re.search(rx, path)
        if m:
            return host + fmt.format(*m.groups())
    return (host + (path.rstrip("/") or "/")).lower()


def clean_url(url: str) -> str:
    """URL écrite dans le CSV : `https://www.ebay.fr/itm/800196929641?...` -> `.../itm/800196929641`."""
    cu = canon_url(url)
    if not cu:
        return ""
    host = re.sub(r"^https?://", "", cu).split("/", 1)[0].lower()
    if any(h in host for h in KNOWN_HOSTS) and re.search(r"/(ad|items|itm)/", cu):
        return cu
    return (url or "").strip()


def listing_key(url: str) -> str:
    """Identifiant stable d'une annonce (`leboncoin:3308164639`) : clé de dédoublonnage n°1."""
    u = re.sub(r"\s+", "", url or "")
    for site, rx in LISTING_ID_RES:
        m = rx.search(u)
        if m:
            return f"{site}:{m.group(1)}"
    return canon_url(u)


def content_keys(row: dict[str, str]) -> list[str]:
    """Clés n°2 : la même annonce republiée sous un nouvel identifiant.

    Même source + titre + prix, et même vendeur ; ou, pour les anciennes lignes sans
    vendeur, même ville avec un titre assez précis (sinon « ps5 550 € » fusionnerait tout).
    """
    title = re.sub(r"[^a-z0-9]+", " ", norm(row.get("titre") or "")).strip()
    price = parse_price(row.get("prix") or row.get("total") or "")
    if not title or price is None:
        return []
    src = row.get("source") or ""
    keys: list[str] = []
    seller = (row.get("vendeur") or "").strip()
    if seller:
        keys.append(f"{src}|vendeur:{seller}|{title}|{price:.0f}")
    city = norm(row.get("ville") or "")
    if city and len(title) >= 15 and len(title.split()) >= 3:
        keys.append(f"{src}|ville:{city}|{title}|{price:.0f}")
    return keys


def _int(v: Any) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def _ts(value: str | None) -> float:
    try:
        return datetime.fromisoformat(value or "").timestamp()
    except (TypeError, ValueError):
        return 0.0


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def last_online(row: dict[str, str]) -> float:
    """Dernière fois vue en ligne (recherche ou vérification) ; anciennes lignes : `vu_le`."""
    return _ts(row.get("en_ligne_le")) or _ts(row.get("vu_le"))


def mark_live(row: dict[str, str], now: str) -> None:
    """L'annonce vient d'apparaître dans une recherche : elle est en ligne."""
    row.update(statut=ST_OK, motif=SEEN_IN_SEARCH, verifie_le=now, echecs="0", en_ligne_le=now)


def row_from_deal(d: Deal, now: str) -> dict[str, str]:
    row = {
        "vu_le": d.found_at or now,
        "source": d.source,
        "score": f"{d.score:.1f}",
        "prix": f"{d.price:.2f}",
        "livraison": f"{d.shipping:.2f}",
        "total": f"{d.total:.2f}",
        "jeux": str(d.games),
        "modele": d.model,
        "titre": d.title,
        "ville": d.location,
        "distance_km": f"{d.distance_km:.0f}" if d.distance_km is not None else "",
        "vendeur": d.seller,
        "url": clean_url(d.url),
    }
    mark_live(row, now)
    return row


def load_csv_rows(path: Path | str) -> list[dict[str, str]]:
    """Lit le CSV (ancien schéma ou séparateur `,` tolérés)."""
    path = Path(path)
    if not path.exists():
        return []
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except Exception as e:
        print(f"  [!] CSV illisible ({e}) : il sera reconstruit", file=sys.stderr)
        return []
    if not text.strip():
        return []
    lines = text.splitlines()
    delim = CSV_DELIMITER if lines[0].count(CSV_DELIMITER) >= lines[0].count(",") else ","
    rows: list[dict[str, str]] = []
    for raw in csv.DictReader(lines, delimiter=delim):
        row = {(k or "").strip(): (v or "").strip() for k, v in raw.items() if k}
        if row.get("url"):
            rows.append(row)
    return rows


def save_csv_rows(path: Path, rows: list[dict[str, str]]) -> bool:
    """Écrit le CSV d'un coup (fichier temporaire + remplacement atomique)."""
    tmp = path.with_name(path.name + ".tmp")
    try:
        with tmp.open("w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=CSV_FIELDS, delimiter=CSV_DELIMITER, extrasaction="ignore")
            w.writeheader()
            for row in rows:
                w.writerow({k: row.get(k, "") for k in CSV_FIELDS})
        replace_file(tmp, path)
        return True
    except Exception as e:
        print(f"  [!] CSV non écrit ({e}) — le fichier est peut-être ouvert dans Excel.", file=sys.stderr)
        try:
            tmp.unlink()
        except Exception:
            pass
        return False


# Deux lignes pour la même annonce : on garde le lien le plus « vivant ».
_STATUS_RANK = {ST_OK: 3, "": 2, ST_UNKNOWN: 1, ST_DEAD: 0, ST_OVER: 0}


def _absorb(keep: dict[str, str], dup: dict[str, str]) -> None:
    """Fusionne une ligne en double dans celle qu'on garde."""
    if _STATUS_RANK.get(dup.get("statut") or "", 1) > _STATUS_RANK.get(keep.get("statut") or "", 1):
        for k in ("url", "statut", "motif", "verifie_le", "echecs"):
            keep[k] = dup.get(k, "")
    if dup.get("vu_le") and (not keep.get("vu_le") or dup["vu_le"] < keep["vu_le"]):
        keep["vu_le"] = dup["vu_le"]
    if (dup.get("en_ligne_le") or "") > (keep.get("en_ligne_le") or ""):
        keep["en_ligne_le"] = dup["en_ligne_le"]
    if dup.get("vendeur") and not keep.get("vendeur"):
        keep["vendeur"] = dup["vendeur"]


def merge_rows(
    existing: list[dict[str, str]], deals: Iterable[Deal], now: str, live: set[str] | None = None
) -> tuple[list[dict[str, str]], dict[str, int]]:
    """Fusionne le CSV et les annonces de la passe, sans doublon.

    `live` = clés (listing_key) des annonces vues dans les recherches de cette passe.
    """
    live = live or set()
    rows: list[dict[str, str]] = []
    index: dict[str, dict[str, str]] = {}
    stats = {"nouveaux": 0, "mis_a_jour": 0, "republies": 0, "doublons": 0}

    def keys_of(row: dict[str, str]) -> tuple[list[str], list[str]]:
        lk = listing_key(row.get("url") or "")
        return ([f"id|{lk}"] if lk else []), [f"txt|{k}" for k in content_keys(row)]

    def find(row: dict[str, str]) -> tuple[dict[str, str] | None, bool]:
        """(ligne existante, même identifiant ?)"""
        ids, texts = keys_of(row)
        for k in ids:
            if k in index:
                return index[k], True
        for k in texts:
            if k in index:
                return index[k], False
        return None, False

    def remember(row: dict[str, str]) -> None:
        ids, texts = keys_of(row)
        for k in ids + texts:
            index.setdefault(k, row)

    for row in existing:
        row["url"] = clean_url(row.get("url") or "") or (row.get("url") or "")
        if not row.get("en_ligne_le") and row.get("statut") == ST_OK:
            row["en_ligne_le"] = row.get("verifie_le") or ""  # CSV d'avant cette colonne
        target, _ = find(row)
        if target is None:
            rows.append(row)
        else:
            _absorb(target, row)
            stats["doublons"] += 1
        remember(target if target is not None else row)

    for d in deals:
        new = row_from_deal(d, now)
        target, same_listing = find(new)
        if target is None:
            rows.append(new)
            remember(new)
            stats["nouveaux"] += 1
            continue
        for key in REFRESH_FIELDS:
            if new.get(key):
                target[key] = new[key]
        if same_listing:
            stats["mis_a_jour"] += 1
        elif listing_key(target.get("url") or "") in live:
            stats["doublons"] += 1  # deux annonces en ligne pour le même objet : on garde le lien actuel
        else:
            target["url"] = new["url"]  # republiée : l'ancien lien est mort, le nouveau marche
            stats["republies"] += 1
        mark_live(target, now)
        remember(target)
    return rows, stats


# =============================================================================
#  8. Vérification des liens + nettoyage du CSV
# =============================================================================
VERIFY_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.5",
    "Upgrade-Insecure-Requests": "1",
}
DEAD_STATUS = {404, 410, 451}
BLOCKED_STATUS = {401, 403, 407, 429, 511}
NET_ERRORS_MAX = 3  # erreurs réseau d'affilée sur une source -> on arrête de la vérifier

# Titres de page = annonce retirée (LBC « Annonce introuvable », Vinted 404...).
DEAD_TITLE_RE = re.compile(
    r"(annonce introuvable|annonce (est )?(désormais |desormais )?(indisponible|"
    r"n['’]?est plus disponible)|annonce (a été|a ete) supprimée?|"
    r"page introuvable|page not found|404 not found|"
    r"listing was ended|this listing has ended|this item is no longer available|"
    r"(article|objet) n['’]?est plus disponible)"
)

# Marqueurs dans le corps : eBay/Vinted seulement (les pages LBC valides contiennent aussi
# « Annonce introuvable »).
DEAD_BODY_MARKERS = (
    "this listing was ended",
    "this listing has ended",
    "the listing you're looking for has ended",
    "this item is no longer available",
    "cet article n'est plus disponible",
    "l'annonce que vous recherchez",
    "cette annonce n'est plus disponible",
    "annonce est désormais indisponible",
)

LBC_AD_API = "https://api.leboncoin.fr/finder/classified/{id}"
LBC_STATES = {
    "paused": "annonce en pause",
    "expired": "annonce expirée",
    "deleted": "annonce supprimée",
    "disabled": "annonce désactivée",
}
LBC_FINAL_STATES = {"expired", "deleted"}  # sans retour ; « en pause » / « désactivée » peuvent revenir

# Une annonce Vinted vendue répond HTTP 200 avec une page normale : seul l'état embarqué
# (`"is_closed":true,"item_id":"…"`, à ~1,2-1,6 Mo du début) le dit. On lit jusque-là.
VINTED_READ_MAX = 4_000_000


def _vinted_flag(name: str, item_id: str) -> re.Pattern[bytes]:
    return re.compile(name.encode() + rb'\W{1,6}(true|false)\W{1,6}item_id\W{1,6}' + item_id.encode() + rb'(?!\d)')


def _page_title(head: str) -> str:
    m = re.search(r"<title[^>]*>(.*?)</title>", head or "", re.S | re.I)
    return norm(m.group(1)) if m else ""


@dataclass
class Verdict:
    status: str             # ok / mort / incertain
    motif: str = ""
    blocked: bool = False   # refus anti-bot / limite de débit : ne dit rien de l'annonce
    network: bool = False   # erreur réseau : ne dit rien de l'annonce non plus
    expired: bool = False   # cookie de session périmé (Vinted /session-refresh) : rejouer sans cookies
    code: int = 0
    retry_after: float = 0.0
    final: bool = False     # « mort » sans appel (410, vendue) : retirée sans 2e verdict
    price: float = 0.0      # prix actuel lu sur l'annonce (0 = inconnu)
    text: str = ""          # description de l'annonce (Leboncoin, Vinted)
    photos: tuple[str, ...] = ()  # URL de ses photos, dans l'ordre de l'annonce


def _vinted_details(body: bytes, item_id: str) -> tuple[str, tuple[str, ...]]:
    """Description et photos (800 px) d'une page d'annonce Vinted. Dans les données embarquées,
    la liste des photos suit l'état `"is_closed":…,"item_id":"<id>"` de l'annonce."""
    photos: list[str] = []
    m = _vinted_flag("is_closed", item_id).search(body)
    if m:
        seg = body[m.end():m.end() + 120_000].decode("utf-8", "replace").replace('\\"', '"')
        k = seg.find('"photos":[')
        if 0 <= k < 300:
            try:
                arr, _ = json.JSONDecoder().raw_decode(seg, k + len('"photos":'))
                photos = [str(p["url"]) for p in arr
                          if isinstance(p, dict) and str(p.get("url") or "").startswith("https://")]
            except (ValueError, TypeError):
                pass
    m = re.search(rb'\\"description\\":\\"([^"]*?)\\",\\"is_expanded', body)
    if m:
        text = m.group(1).decode("utf-8", "replace")
    else:  # description avec des guillemets : celle de l'en-tête de la page (début seulement)
        m = re.search(rb'<meta name="description" content="([^"]*)"', body[:200_000])
        text = html.unescape(m.group(1).decode("utf-8", "replace")) if m else ""
    return re.sub(r"\\+[nrt]", " ", text).replace("\\", ""), tuple(photos)


def _classify_link(source: str, code: int, title: str, body: str) -> tuple[str, str, bool]:
    """Réponse HTTP -> (statut, motif, refus ?)."""
    if any(marker in body for marker in CHALLENGE_MARKERS):
        return ST_UNKNOWN, "challenge anti-bot", True
    if title and any(marker in title for marker in CHALLENGE_MARKERS):
        return ST_UNKNOWN, "challenge anti-bot", True
    if code in DEAD_STATUS:
        return ST_DEAD, f"HTTP {code}", False
    if title and DEAD_TITLE_RE.search(title):
        return ST_DEAD, f"page « {title[:50]} »", False
    if source == "ebay" and "error page" in title:
        return ST_UNKNOWN, "page d'erreur eBay (IP bloquée ?)", True
    if source in ("ebay", "vinted") and any(m in body for m in DEAD_BODY_MARKERS):
        return ST_DEAD, "annonce retirée", False
    if code in BLOCKED_STATUS:
        return ST_UNKNOWN, f"HTTP {code} (accès refusé)", True
    if 300 <= code < 400:
        return ST_UNKNOWN, f"HTTP {code} (redirection)", False
    if code >= 500:
        return ST_UNKNOWN, f"HTTP {code}", False
    if code == 200:
        return (ST_OK, "", False) if title else (ST_UNKNOWN, "page illisible", False)
    return ST_UNKNOWN, f"HTTP {code}", False


class LinkChecker:
    """Vérifie les annonces d'une source avec l'identité persistée du scraper (pas une
    session neuve par lien : c'est ce qui faisait répondre 403 à Leboncoin).

    Leboncoin : API de l'annonce (JSON ~5 Ko avec son état et son prix). Vinted : page
    lue jusqu'à l'état « vendu ». eBay : début de la page. Sur 403/429 : attente puis
    nouvel essai, avec nouvelle identité sauf pour une simple limite de débit (429).
    Leboncoin et eBay passent par le navigateur de la source (`browser`), comme la recherche.
    """

    def __init__(self, source: str, cfg: dict[str, Any], store: StateStore):
        self.source = source
        self.cfg = cfg
        self.store = store
        self.client = self._connect()
        self.headers = self._headers()
        self.slow = 1.0
        self.next_at = 0.0

    def _connect(self) -> Client | Browser:
        engine = browser_engine(self.source, self.cfg)
        if engine != "http":
            try:
                return Browser(self.source, self.cfg, engine, LBC_HOME if self.source == "leboncoin" else EBAY_HOME)
            except SourceError as e:
                print(paint(f"     {self.source} : {e} -> vérification sans navigateur", "dim"))
        return Client(self.source, self.cfg, self.store, mobile=(self.source == "leboncoin"))

    def _get(self, url: str, xhr: bool = False) -> Any:
        """GET dans le navigateur (`xhr` : fetch depuis la page) ou en HTTP (page lue en flux)."""
        if isinstance(self.client, Browser):
            return self.client.open(url, xhr=xhr, headers=self.headers)
        return self.client.session.request("GET", url, headers=self.headers, timeout=self.cfg["timeout"],
                                           allow_redirects=True, stream=not xhr)

    def _headers(self) -> dict[str, str]:
        if self.source == "leboncoin":
            return dict(LBC_WEB_HEADERS) if isinstance(self.client, Browser) else _lbc_headers(self.cfg, self.store)
        headers = dict(VERIFY_HEADERS)
        if not _HAS_CURL:
            headers["User-Agent"] = self.cfg["user_agent"]
        return headers

    def close(self) -> None:
        self.client.close()  # sauvegarde aussi les cookies mis à jour

    def check(self, url: str) -> Verdict:
        retries = max(0, int(self.cfg.get("verify_retries", 2)))
        base = float(self.cfg.get("verify_backoff") or 15.0)
        lo, hi = self.cfg.get("verify_delay") or (0.8, 2.0)
        attempt = 0
        renewed = False
        while True:
            pause(self.next_at - time.time())
            if STOP.is_set():  # Ctrl+C : la ligne n'est pas touchée
                return Verdict(ST_UNKNOWN, "arrêt demandé", network=True)
            verdict = self._probe(url)
            self.next_at = time.time() + random.uniform(float(lo), float(hi)) * self.slow
            if verdict.expired:
                if not renewed:  # cookie de session périmé : on rejoue tout de suite en anonyme
                    renewed = True
                    self._drop_cookies()
                    continue
                verdict.blocked = True  # même sans cookies : traité comme un refus
            if not verdict.blocked or attempt >= retries:
                return verdict
            attempt += 1
            self.slow = min(self.slow * 2, 8.0)
            wait = verdict.retry_after or base * 2 ** (attempt - 1) + random.uniform(0, base / 2)
            print(paint(f"     {self.source} : {verdict.motif} -> pause {wait:.0f}s puis nouvel essai"
                        f" ({attempt}/{retries})", "dim"))
            pause(wait)
            if verdict.code != 429:  # refus anti-bot : identité grillée, on en change
                self.client.rotate()
                if self.source == "leboncoin":
                    self.store.src("leboncoin").pop("device_id", None)
                self.headers = self._headers()

    def _drop_cookies(self) -> None:
        try:
            self.client.session.cookies.clear()
        except Exception:
            self.client.rotate()
            self.headers = self._headers()

    def _probe(self, url: str) -> Verdict:
        if self.source == "leboncoin":
            m = re.search(r"/(?:ad/[^/?#]+|vi)/(\d+)", url)
            if m:
                return self._probe_lbc(m.group(1))
        try:
            r = self._get(url)
        except Exception as e:
            return Verdict(ST_UNKNOWN, f"réseau ({e.__class__.__name__})", network=True)
        try:
            return self._read_page(r, url)
        finally:
            try:
                r.close()
            except Exception:
                pass

    def _probe_lbc(self, list_id: str) -> Verdict:
        try:
            r = self._get(LBC_AD_API.format(id=list_id), xhr=True)
        except Exception as e:
            return Verdict(ST_UNKNOWN, f"réseau ({e.__class__.__name__})", network=True)
        code = int(getattr(r, "status_code", 0) or 0)
        if code in DEAD_STATUS:  # 410 Gone = supprimée : l'API ne le renvoie pas pour un refus (403)
            return Verdict(ST_DEAD, f"HTTP {code}", code=code, final=(code == 410))
        if code in BLOCKED_STATUS or Client._is_challenge(r):
            return Verdict(ST_UNKNOWN, f"HTTP {code} (accès refusé)", blocked=True, code=code,
                           retry_after=retry_after(r) or 0.0)
        if code >= 500:
            return Verdict(ST_UNKNOWN, f"HTTP {code}", code=code)
        if code == 200:
            try:
                data = r.json() or {}
            except Exception:
                data = {}
            if isinstance(data, dict) and data.get("list_id"):
                state = str(data.get("status") or "active").lower()
                if state == "active":
                    images = data.get("images") if isinstance(data.get("images"), dict) else {}
                    return Verdict(ST_OK, code=code, price=_lbc_price(data), text=str(data.get("body") or ""),
                                   photos=tuple(str(u) for u in images.get("urls") or ()))
                return Verdict(ST_DEAD, LBC_STATES.get(state, f"annonce {state}"), code=code,
                               final=state in LBC_FINAL_STATES)
        return Verdict(ST_UNKNOWN, f"HTTP {code} (réponse inattendue)", code=code)

    @staticmethod
    def _read_body(r: Any, item: re.Match | None) -> tuple[bytes, bool | None, bool | None]:
        """Début de la page ; Vinted : lue jusqu'aux états `is_closed` (vendue) et `is_reserved`."""
        closed_rx = _vinted_flag("is_closed", item.group(1)) if item else None
        reserved_rx = _vinted_flag("is_reserved", item.group(1)) if item else None
        limit = VINTED_READ_MAX if item else 200_000
        body = b""
        closed = reserved = None
        try:
            for chunk in r.iter_content(65536):
                if not chunk:
                    continue
                start = max(0, len(body) - 300)
                body += chunk if isinstance(chunk, (bytes, bytearray)) else str(chunk).encode()
                if closed_rx is not None:
                    if closed is None and (m := closed_rx.search(body, start)):
                        closed = m.group(1) == b"true"
                    if reserved is None and (m := reserved_rx.search(body, start)):
                        reserved = m.group(1) == b"true"
                    if closed or (closed is not None and reserved is not None):
                        break  # vendue : inutile de lire la suite ; sinon on va jusqu'à « réservé »
                if len(body) >= limit:
                    break
        except Exception:
            pass
        return body, closed, reserved

    def _read_page(self, r: Any, url: str) -> Verdict:
        code = int(getattr(r, "status_code", 0) or 0)
        final_url = str(getattr(r, "url", "") or url)
        final_low = final_url.lower()
        item = re.search(r"/items/(\d+)", url) if self.source == "vinted" else None
        body, closed, reserved = self._read_body(r, item) if code < 400 else (b"", None, None)

        if any(marker in final_low for marker in CHALLENGE_MARKERS):  # eBay : 200 sur /splashui/challenge
            return Verdict(ST_UNKNOWN, "challenge anti-bot (redirection)", blocked=True, code=code)
        moved = listing_key(final_url) != listing_key(url)
        if moved:
            lid = listing_key(url).split(":", 1)[-1]
            if "session-refresh" in final_low or (lid.isdigit() and lid in unquote(final_url)):
                # Vinted, cookie `access_token_web` expiré : 307 vers /session-refresh?ref_url=/items/<id>,
                # même pour une annonce en ligne. C'est la session qui est périmée, pas l'annonce.
                return Verdict(ST_UNKNOWN, "session expirée (redirection)", expired=True, code=code)

        head = body[:200_000].decode("utf-8", "replace")
        status, why, blocked = _classify_link(self.source, code, _page_title(head), head.lower())
        if status != ST_OK:
            # Vinted : 404 = annonce supprimée (un refus répond 403/429)
            return Verdict(status, why, blocked=blocked, code=code,
                           retry_after=(retry_after(r) or 0.0) if blocked else 0.0,
                           final=status == ST_DEAD and bool(item) and code in DEAD_STATUS)
        if self.source == "ebay" and "/itm/" not in final_low:
            return Verdict(ST_UNKNOWN, "redirection hors de l'annonce", blocked=True, code=code)
        if self.source in ("leboncoin", "vinted") and moved:
            return Verdict(ST_DEAD, "redirige vers une autre page", code=code)
        if item and closed:
            return Verdict(ST_DEAD, "vendu", code=code, final=True)
        text, photos = _vinted_details(body, item.group(1)) if item else ("", ())
        motif = ""
        if item and closed is None:
            motif = "page en ligne (état vendu non trouvé)"
        elif item and reserved:
            motif = "réservé"
        return Verdict(ST_OK, motif, code=code, text=text, photos=photos)


def _confirmations(cfg: dict[str, Any]) -> int:
    return max(1, int(cfg.get("verify_confirmations") or 1))


def _apply_price(row: dict[str, str], price: float, cfg: dict[str, Any]) -> None:
    """Prix relu sur l'annonce. S'il a augmenté au-dessus du budget -> « hors budget »."""
    old = parse_price(row.get("prix") or "")
    if old is not None and abs(price - old) < 0.5:
        return
    ship = parse_price(row.get("livraison") or "") or 0.0
    row["prix"] = f"{price:.2f}"
    row["total"] = f"{price + ship:.2f}"
    budget = float(cfg.get("budget_max") or 0)
    if budget and old is not None and price > old and price + ship > budget:
        row["statut"] = ST_OVER
        row["motif"] = f"prix passé de {old:.0f} à {price:.0f} € (budget {budget:.0f} €)"
    elif old is not None:
        row["motif"] = f"prix {old:.0f} -> {price:.0f} €"


def _apply_verdict(row: dict[str, str], v: Verdict, when: str, cfg: dict[str, Any]) -> None:
    row["statut"] = v.status
    row["motif"] = v.motif
    row["verifie_le"] = when
    if v.status == ST_DEAD:
        n = _int(row.get("echecs")) + 1
        row["echecs"] = str(max(n, _confirmations(cfg)) if v.final else n)
    elif v.status == ST_OK:
        row["echecs"] = "0"
        row["en_ligne_le"] = when
        if v.price > 0:
            _apply_price(row, v.price, cfg)
    # incertain : compteur gardé, un 5xx n'annule pas un « mort » déjà vu


# ---------- Jeux : description + photos (OCR local) ----------
GAMES_CACHE = "jeux_annonces"  # dans session_state.json : résultat par annonce, gardé 30 jours
_OCR: Any = None               # moteur RapidOCR, chargé à la 1re annonce à analyser


def ocr_engine() -> Any:
    """RapidOCR (modèles ONNX, hors ligne, processeur) ; False s'il est absent ou bloqué."""
    global _OCR
    if _OCR is None:
        try:
            from rapidocr_onnxruntime import RapidOCR  # type: ignore

            _OCR = RapidOCR()
        except Exception as e:
            cause = e.__cause__ or e
            why = next((ln.strip() for ln in str(cause).splitlines() if ln.strip()), cause.__class__.__name__)
            hint = (" Windows (Smart App Control) bloque une DLL trop récente : installe les versions"
                    " de requirements.txt.") if "Application Control" in why else ""
            print(f"  [!] Jeux sur les photos désactivés, OCR indisponible : {why[:120]}.{hint}"
                  "  ->  pip install -r requirements.txt", file=sys.stderr)
            _OCR = False
    return _OCR


def photo_games(lines: list[tuple[str, float]]) -> tuple[int, set[str]]:
    """Jeux visibles sur une photo, d'après le texte qu'y lit l'OCR -> (nombre estimé, titres).

    Un boîtier de jeu porte le bandeau « PS5 » (ou PS4), une pastille PEGI 12/16/18 et son
    titre. La boîte de la console porte aussi le bandeau, une ou deux fois : seul ce qui
    dépasse compte. Un bandeau isolé, sans pastille ni titre (écran d'accueil...), ne compte pas.
    """
    words = [(re.sub(r"[^a-z0-9$]", "", (t or "").lower()), c) for t, c in lines]
    text = norm(" ".join(t or "" for t, _ in lines))
    bands = sum(1 for w, c in words if c >= 0.5 and PHOTO_BAND_RE.fullmatch(w))
    if PHOTO_BOX_RE.search(text):
        bands -= 2
    ratings = sum(1 for w, c in words if c >= 0.9 and w in PHOTO_RATINGS)
    titles = {re.sub(r"\s+", " ", m.group(0)) for m in KNOWN_GAMES.finditer(text)}
    n = max(ratings, len(titles))
    if bands >= 2 or (bands >= 1 and n):
        n = max(n, bands)
    return min(n, 20), titles


class GamesCheck:
    """Jeux des annonces dont la recherche ne dit presque rien (Vinted : titre seul, hors
    `games_strict_sources`). À la vérification du lien, la page est déjà là : on cherche les
    jeux dans sa description, puis sur ses premières photos (OCR). Le résultat est gardé
    (`GAMES_CACHE`) : une annonce n'est lue qu'une fois, et une annonce sans jeux retirée du
    CSV n'y revient pas à la passe suivante.
    """

    def __init__(self, cfg: dict[str, Any], store: StateStore):
        self.cfg = cfg
        self.min = int(cfg.get("min_games") or 1)
        self.strict = set(cfg.get("games_strict_sources", ["leboncoin", "ebay"]))
        self.enabled = bool(cfg.get("require_games") and cfg.get("photo_check"))
        cutoff = time.time() - 30 * 86400
        old = store.data.get(GAMES_CACHE)
        self.cache: dict[str, dict[str, Any]] = {
            k: v for k, v in (old.items() if isinstance(old, dict) else ())
            if isinstance(v, dict) and _ts(v.get("le")) >= cutoff
        }
        store.data[GAMES_CACHE] = self.cache
        self.stats = {"analysees": 0, "avec_jeux": 0, "photos_lues": 0}

    def _hit(self, row: dict[str, str]) -> dict[str, Any] | None:
        if (row.get("source") or "") in self.strict:
            return None
        return self.cache.get(listing_key(row.get("url") or ""))

    def annotate(self, rows: list[dict[str, str]]) -> None:
        """Lignes déjà analysées (ou revenues dans le CSV) : jeux trouvés et leur origine ;
        les autres : jeux du titre selon les règles actuelles."""
        for row in rows:
            if not self.enabled or (row.get("source") or "") in self.strict:
                continue
            hit = self._hit(row)
            found = _int(hit.get("jeux")) if hit else detect_games(row.get("titre") or "")
            row["jeux"] = str(max(_int(row.get("jeux")), found))
            if hit:
                row["jeux_vus"] = row.get("jeux_vus") or str(hit.get("vus") or "")

    def pending(self, row: dict[str, str]) -> bool:
        """À analyser : pas assez de jeux dans le titre (règles actuelles, pas la colonne `jeux`
        écrite par une version plus ancienne), et jamais lue (ou photos illisibles il y a plus
        de `verify_retry_hours`)."""
        if not self.enabled or (row.get("source") or "") in self.strict:
            return False
        hit = self._hit(row)
        if hit and (hit.get("photos") or _int(hit.get("jeux")) >= self.min
                    or time.time() - _ts(hit.get("le")) < _hours(self.cfg, "verify_retry_hours")):
            return False  # déjà jugée (photos lues, ou jeux trouvés dans le texte), ou relue il y a peu
        if not hit and detect_games(row.get("titre") or "") >= self.min:
            return False
        return bool(ocr_engine())

    def removable(self, row: dict[str, str]) -> bool:
        """Description et photos lues, aucun jeu : la ligne quitte le CSV."""
        hit = self._hit(row) if self.enabled else None
        return bool(hit and hit.get("photos")) and max(_int(row.get("jeux")), _int(hit.get("jeux"))) < self.min

    def _read_photo(self, client: Client, url: str) -> list[tuple[str, float]] | None:
        try:
            r = client.session.request("GET", url, timeout=self.cfg["timeout"])
            if int(getattr(r, "status_code", 0) or 0) != 200 or not r.content:
                return None
            found, _ = ocr_engine()(r.content)
            return [(str(x[1]), float(x[2])) for x in (found or [])]
        except Exception:
            return None

    def run(self, row: dict[str, str], verdict: Verdict, client: Client) -> None:
        in_text = detect_games(f"{row.get('titre') or ''} {verdict.text}")  # titre relu : règles à jour
        best, titles, read = 0, set(), 0
        if in_text < self.min:  # la description ne suffit pas : on regarde les photos
            for url in verdict.photos[:max(1, int(self.cfg.get("photo_max_images") or 4))]:
                time.sleep(random.uniform(0.2, 0.6))
                lines = self._read_photo(client, url)
                if lines is None:
                    continue
                read += 1
                n, found = photo_games(lines)
                best, titles = max(best, n), titles | found
        games = max(in_text, best)
        where = [w for w, n in (("titre/description", in_text), ("photos", best)) if n]
        if games >= self.min:
            seen = " + ".join(where)
            seen += f" : {', '.join(sorted(titles))}" if titles else ""
        else:
            seen = f"aucun (description + {read} photo(s))"
        self.cache[listing_key(row["url"])] = {"jeux": games, "vus": seen, "photos": read, "le": now_str()}
        self.stats["analysees"] += 1
        self.stats["avec_jeux"] += games >= self.min
        self.stats["photos_lues"] += read
        if games > _int(row.get("jeux")):  # plus de jeux : score recalculé comme à la recherche
            text = (row.get("titre") or "") + " " + verdict.text
            d = Deal(source=row.get("source") or "", uid="", title=row.get("titre") or "",
                     price=parse_price(row.get("prix") or "") or 0.0, url=row["url"],
                     shipping=parse_price(row.get("livraison") or "") or 0.0, games=games,
                     controllers=detect_controllers(text), model=row.get("modele") or detect_model(text))
            row["score"] = f"{compute_score(d, self.cfg).score:.1f}"
        row["jeux"] = str(games)
        row["jeux_vus"] = seen
        if self.stats["analysees"] % 20 == 0:
            print(paint(f"     jeux : {self.stats['analysees']} annonce(s) analysée(s)"
                        f" ({self.stats['avec_jeux']} avec jeux)…", "dim"))


def _hours(cfg: dict[str, Any], key: str) -> float:
    return max(0.0, float(cfg.get(key) or 0)) * 3600.0


def _links_to_check(rows: list[dict[str, str]], cfg: dict[str, Any], store: StateStore,
                    stats: dict[str, int], games: GamesCheck | None = None) -> list[dict[str, str]]:
    """Lignes à vérifier cette passe : morts à confirmer d'abord, puis jamais vérifiées ou aux
    jeux à chercher (description + photos), puis les plus anciennes ; sources alternées ; au
    plus `verify_max` (le reste à la passe suivante)."""
    ttl_default = _hours(cfg, "verify_ttl_hours")
    ttl_by_source = {src: max(0.0, float(h or 0)) * 3600.0
                     for src, h in (cfg.get("verify_ttl_hours_by_source") or {}).items()}
    recheck = {ST_UNKNOWN: _hours(cfg, "verify_retry_hours"),
               ST_DEAD: max(0.0, float(cfg.get("verify_dead_retry_minutes") or 0)) * 60.0}
    force = bool(cfg.get("_verify_all"))
    now = time.time()

    due: list[tuple[int, float, dict[str, str]]] = []
    for row in rows:
        if not canon_url(row.get("url") or ""):
            continue
        last = _ts(row.get("verifie_le"))
        statut = row.get("statut")
        wait = ttl_by_source.get(row.get("source") or "", ttl_default) if statut == ST_OK else recheck.get(statut, 0.0)
        to_read = games is not None and games.pending(row)
        if not to_read and not force and last and wait and now - last < wait:
            continue
        due.append((0 if statut == ST_DEAD else (1 if not last or to_read else 2), last, row))

    def src_of(row: dict[str, str]) -> str:
        return row.get("source") or "?"

    # Sources à laisser tranquilles : bloquées au scraping ou qui ont refusé la vérification
    # récemment (insister aggraverait le score de l'IP).
    if due and not force and not cfg.get("_ignore_cooldown"):
        paused: dict[str, float] = {}
        for src in sorted({src_of(r) for _, _, r in due}):
            left = max(store.cooldown_left(src), float(store.src(src).get("verify_pause_until") or 0) - now)
            if left > 0:
                paused[src] = left
        for src, left in paused.items():
            n = sum(1 for _, _, r in due if src_of(r) == src)
            stats["non_testes"] += n
            print(paint(f"     {src} : vérification en pause encore {left / 60:.0f} min après un refus"
                        f" ({n} lien(s) non testé(s), --verify-all pour forcer)", "dim"))
        due = [d for d in due if src_of(d[2]) not in paused]

    # À priorité égale, alterner les sources : pendant qu'une source attend son tour, on
    # vérifie les liens d'une autre.
    due.sort(key=lambda d: (d[0], d[1]))
    turn: dict[tuple[int, str], int] = {}
    ranked = []
    for prio, last, row in due:
        k = (prio, src_of(row))
        turn[k] = turn.get(k, -1) + 1
        ranked.append((prio, turn[k], last, row))
    ranked.sort(key=lambda d: d[:3])
    pending = [row for *_, row in ranked]

    cap = 0 if force else int(cfg.get("verify_max") or 0)
    if cap:
        stats["reportes"] = max(0, len(pending) - cap)
        pending = pending[:cap]
    return pending


def verify_rows(
    rows: list[dict[str, str]], cfg: dict[str, Any], store: StateStore | None = None,
    games: GamesCheck | None = None,
) -> dict[str, int]:
    """Vérifie les liens qui en ont besoin (statut / motif / verifie_le / echecs), et cherche
    les jeux (description + photos) des annonces en ligne qui en manquent (`games`).

    Seul un verdict franc modifie une ligne : un refus ou une erreur réseau ne dit rien de
    l'annonce, la ligne garde son statut et sera retentée plus tard.
    """
    stats = {ST_OK: 0, ST_DEAD: 0, ST_UNKNOWN: 0, "non_testes": 0, "reportes": 0, "interrompu": 0}
    store = store or StateStore(cfg["session_file"])
    pending = _links_to_check(rows, cfg, store, stats, games)
    if not pending:
        return stats

    later = f" ({len(pending)} cette passe, {stats['reportes']} à la suivante)" if stats["reportes"] else ""
    by_source: dict[str, list[dict[str, str]]] = {}
    for row in pending:  # l'ordre de priorité est gardé dans chaque source
        by_source.setdefault(row.get("source") or "?", []).append(row)
    parallel = f", {len(by_source)} sources en parallèle" if len(by_source) > 1 else ""
    print(f"  Vérification de {len(pending)} lien(s){later}{parallel}…")
    shared = {"lock": threading.Lock(), "shown": 0}
    try:
        run_parallel({src: (lambda src=src, todo=todo: _verify_source(src, todo, cfg, store, games, stats, shared))
                      for src, todo in by_source.items()})
    except KeyboardInterrupt:
        stats["interrompu"] = 1
        print("\n  Vérification interrompue : les résultats déjà obtenus sont enregistrés.")
    finally:
        store.save()
    return stats


def _verify_source(source: str, todo: list[dict[str, str]], cfg: dict[str, Any], store: StateStore,
                   games: GamesCheck | None, stats: dict[str, int], shared: dict[str, Any]) -> None:
    """Liens d'une source, dans son thread (son navigateur y est ouvert et fermé). Les autres
    sources sont vérifiées en même temps ; chacune garde son propre rythme."""
    retries = max(0, int(cfg.get("verify_retries", 2)))
    hold = _hours(cfg, "verify_retry_hours") or 3600.0
    lock = shared["lock"]

    def note(key: str, n: int = 1, line: str = "") -> None:
        with lock:
            stats[key] += n
            if line:
                print(paint(line, "dim"))

    checker: LinkChecker | None = None
    net_errors = 0
    try:
        checker = LinkChecker(source, cfg, store)
        for i, row in enumerate(todo):
            if STOP.is_set():
                break
            verdict = checker.check(row["url"])
            if verdict.blocked:  # refusé malgré les nouveaux essais : on laisse la source tranquille
                store.src(source)["verify_pause_until"] = time.time() + hold
                note("non_testes", len(todo) - i,
                     f"     {source} : {verdict.motif} malgré {retries} nouvel(s) essai(s) -> vérification"
                     f" de {source} en pause {hold / 3600:.1f} h (lignes inchangées)")
                return
            if verdict.network:
                net_errors += 1
                note("non_testes")
                if net_errors >= NET_ERRORS_MAX and not STOP.is_set():
                    note("non_testes", len(todo) - i - 1,
                         f"     {source} : {net_errors} erreurs réseau d'affilée ({verdict.motif}) -> vérification"
                         " arrêtée pour cette passe (lignes inchangées)")
                    return
                continue
            net_errors = 0

            _apply_verdict(row, verdict, now_str(), cfg)
            note(verdict.status)
            if games is not None and row["statut"] == ST_OK and games.pending(row):
                games.run(row, verdict, checker.client)
            if row["statut"] != ST_OK:
                with lock:
                    if shared["shown"] < 12:
                        shared["shown"] += 1
                        print(paint(f"     [{row['statut']}] {truncate(row.get('titre') or row['url'], 60)}"
                                    f" — {row['motif']}", "dim"))
    finally:
        if checker is not None:
            checker.close()


def prune_rows(
    rows: list[dict[str, str]], cfg: dict[str, Any], games: GamesCheck | None = None
) -> tuple[list[dict[str, str]], dict[str, int], int]:
    """Retire les annonces finies -> (lignes gardées, retirées par motif, morts à confirmer).

    - morte confirmée (`verify_confirmations` verdicts, ou un seul sans appel) ;
    - hors budget (prix monté) ;
    - incertaine/morte et plus vue en ligne depuis `stale_days` (source qui refuse la
      vérification, page illisible...). Une ligne « ok » est d'abord revérifiée, jamais retirée ici ;
    - sans jeux d'après sa description et ses photos (`games`).
    """
    confirmations = _confirmations(cfg)
    stale_days = max(0.0, float(cfg.get("stale_days") or 0))
    oldest = time.time() - stale_days * 86400 if stale_days else 0.0
    removed = {"mort": 0, ST_OVER: 0, "perime": 0, "sans_jeux": 0}
    keep: list[dict[str, str]] = []
    pending_dead = 0
    for row in rows:
        st = row.get("statut")
        if st == ST_OVER:
            removed[ST_OVER] += 1
        elif st == ST_DEAD and _int(row.get("echecs")) >= confirmations:
            removed["mort"] += 1
        elif oldest and st in (ST_DEAD, ST_UNKNOWN) and 0 < last_online(row) < oldest:
            removed["perime"] += 1
        elif games is not None and games.removable(row):
            removed["sans_jeux"] += 1
        else:
            pending_dead += st == ST_DEAD
            keep.append(row)
    return keep, removed, pending_dead


def _counts(*pairs: tuple[int, str]) -> list[str]:
    """[(3, "{n} mort(s)"), (0, ...)] -> ["3 mort(s)"] : seulement les compteurs non nuls."""
    return [label.format(n=n) for n, label in pairs if n]


def update_csv(
    path: Path,
    deals: list[Deal],
    cfg: dict[str, Any],
    store: StateStore | None = None,
    live: set[str] | None = None,
) -> None:
    """Met à jour le CSV en place : fusion sans doublon avec la passe, annonces vues en
    recherche marquées « ok », vérification des autres liens, retrait des annonces finies,
    puis réécriture du fichier d'un coup."""
    now = now_str()
    live = live or set()
    store = store or StateStore(cfg["session_file"])
    games = GamesCheck(cfg, store)
    rows, stats = merge_rows(load_csv_rows(path), deals, now, live)
    games.annotate(rows)

    seen_live = 0
    if live:
        for row in rows:
            if listing_key(row.get("url") or "") in live:
                mark_live(row, now)
                seen_live += 1

    removed = {"mort": 0, ST_OVER: 0, "perime": 0, "sans_jeux": 0}
    pending_dead = 0
    interrupted = False
    if rows and cfg.get("verify_links", True):
        v = verify_rows(rows, cfg, store, games)
        interrupted = bool(v["interrompu"])
        rows, removed, pending_dead = prune_rows(rows, cfg, games)
        g = games.stats
        if g["analysees"]:
            print(f"  Jeux (description + photos) : {g['analysees']} annonce(s) lue(s), {g['photos_lues']}"
                  f" photo(s) — {g['avec_jeux']} avec jeux, {g['analysees'] - g['avec_jeux']} sans")
        parts = _counts((seen_live, "{n} en ligne d'après la recherche"))
        if v[ST_OK] + v[ST_DEAD] + v[ST_UNKNOWN]:
            checked = [f"{v[ST_OK]} ok"] + _counts((v[ST_DEAD], "{n} mort(s)"), (v[ST_UNKNOWN], "{n} incertain(s)"))
            parts.append("vérifiés : " + ", ".join(checked))
        parts += _counts((v["non_testes"], "{n} non testé(s) (refus/réseau)"),
                         (v["reportes"], "{n} à la passe suivante"))
        if parts:
            print("  Liens : " + " · ".join(parts))

    if (rows or path.exists()) and save_csv_rows(path, rows):
        stale = f"{max(0.0, float(cfg.get('stale_days') or 0)):g}"
        extra = _counts(
            (stats["nouveaux"], "+{n} nouvelle(s)"),
            (stats["mis_a_jour"], "{n} mise(s) à jour"),
            (stats["republies"], "{n} republiée(s) (lien remplacé)"),
            (stats["doublons"], "{n} doublon(s) fusionné(s)"),
            (removed["mort"], "{n} morte(s)/vendue(s) retirée(s)"),
            (removed[ST_OVER], "{n} retirée(s) car le prix dépasse maintenant le budget"),
            (removed["perime"], "{n} retirée(s) car plus vue(s) en ligne depuis " + stale + " j"),
            (removed["sans_jeux"], "{n} retirée(s) car sans jeux (description + photos)"),
            (pending_dead, "{n} mort(s) à confirmer"),
        )
        print(f"  CSV {path.name} : {len(rows)} ligne(s)" + (" — " + ", ".join(extra) if extra else ""))
        counts: dict[str, int] = {}
        for row in rows:
            st = row.get("statut") or "non vérifié"
            counts[st] = counts.get(st, 0) + 1
        order = [ST_OK, ST_DEAD, ST_UNKNOWN, "non vérifié"]
        print("  Statuts : " + ", ".join(f"{counts[k]} {k}" for k in order if counts.get(k)))
        if pending_dead:
            print(f"  Les liens « mort » sont revérifiés après {cfg.get('verify_dead_retry_minutes', 30)} min"
                  " et retirés s'ils le sont toujours.")
    if interrupted:
        raise KeyboardInterrupt


# =============================================================================
#  9. Affichage
# =============================================================================
COLORS = {
    "reset": "\033[0m",
    "bold": "\033[1m",
    "dim": "\033[2m",
    "green": "\033[92m",
    "yellow": "\033[93m",
    "red": "\033[91m",
    "cyan": "\033[96m",
    "gray": "\033[90m",
}


def paint(s: str, c: str) -> str:
    on = sys.stdout.isatty() and os.getenv("NO_COLOR") is None
    return f"{COLORS[c]}{s}{COLORS['reset']}" if on else s


def label(score: float) -> str:
    if score >= 82:
        return paint("TOP", "green")
    if score >= 68:
        return paint("BON", "yellow")
    return paint("OK ", "gray")


def truncate(s: str, n: int) -> str:
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def where(d: Deal) -> str:
    """« Pessac 33600 · 5 km » (distance seulement si une `location` est configurée)."""
    dist = f"{d.distance_km:.0f} km" if d.distance_km is not None else ""
    return " · ".join(x for x in (d.location, dist) if x)


def print_table(deals: list[Deal], cfg: dict[str, Any], hidden: int = 0) -> None:
    if not deals:
        if hidden:
            print(f"\n  Rien de nouveau ({hidden} annonce(s) déjà vue(s)). Utilise --all pour les revoir.\n")
        else:
            print("\n  Aucune annonce ne passe les filtres. Essaie --no-games, --min-price 120 ou --max-price 700.\n")
        return
    print()
    print(paint(f"{'':4} {'TOTAL':>8} {'PRIX':>8} {'JEUX':>4} {'MOD':<7} {'SRC':<10} TITRE", "bold"))
    print(paint("-" * 110, "gray"))
    for d in deals:
        print(f"{label(d.score)} {d.total:>7.0f}€ {d.price:>7.0f}€ {d.games:>4} "
              f"{d.model or '-':<7} {d.source[:9]:<10} {truncate(d.title, 58)}")
        print(paint(f"     {d.url}", "cyan"))
        extra = []
        if d.shipping:
            extra.append(f"livraison {d.shipping:.0f}€")
        if d.location or d.distance_km is not None:
            extra.append(where(d))
        if d.reasons:
            extra.append(" · ".join(d.reasons))
        if d.price_per_game and d.games >= 2:
            extra.append(f"~{d.price_per_game:.0f}€/jeu")
        print(paint(f"     {d.found_at[:16]}  " + "  |  ".join(extra), "dim"))
    print()
    print(f"  {len(deals)} annonce(s)  ·  budget {cfg['budget_max']:.0f}€ tout compris"
          f"  ·  jeux {'inclus obligatoires' if cfg['require_games'] else 'non requis'}")
    print()
    sys.stdout.flush()


# =============================================================================
#  10. Lancement
# =============================================================================
def load_seen(path: Path) -> dict[str, str]:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_seen(path: Path, seen: dict[str, str]) -> None:
    """Garde 30 jours d'annonces déjà vues."""
    cutoff = time.time() - 30 * 86400
    write_json(path, {k: v for k, v in seen.items() if not (_ts(v) and _ts(v) < cutoff)})


SOURCES = (("leboncoin", "Leboncoin", fetch_leboncoin), ("vinted", "Vinted", fetch_vinted),
           ("ebay", "eBay", fetch_ebay))


def run_once(cfg: dict[str, Any], show_all: bool) -> tuple[list[Deal], int]:
    """Une passe : recherche sur chaque source, filtre, CSV. -> (annonces à afficher, déjà vues masquées)."""
    state = Path(cfg["state_file"])
    seen = load_seen(state)
    now = now_str()
    store = StateStore(cfg["session_file"])

    if "_geo" not in cfg:  # une fois par lancement (en --watch : pas à chaque passe)
        geo = cfg["_geo"] = resolve_location(cfg, store)
        if geo:
            national = " (Vinted/eBay : toute la France, envoi postal)" if (
                cfg["sources"].get("vinted") or cfg["sources"].get("ebay")) else ""
            print(f"→ Zone : {geo['label']}, {search_radius_km(cfg):g} km autour — Leboncoin{national}")

    # Chaque source dans son thread (Leboncoin et eBay dans leur fenêtre de navigateur) : elles
    # tournent en même temps, chacune à son rythme.
    jobs: dict[str, Callable[[], list[Deal]]] = {}
    for name, shown, fetch in shuffled(SOURCES):  # pas toujours le même ordre
        if not cfg["sources"].get(name):
            continue
        left = store.cooldown_left(name)
        if left > 0 and not cfg.get("_ignore_cooldown"):
            print(f"→ {shown} : en pause encore {left / 60:.0f} min après un blocage (--ignore-cooldown pour forcer)")
            continue
        jobs[shown] = lambda fetch=fetch: fetch(cfg, store)
    if jobs:
        print(f"→ {', '.join(jobs)}" + (" (en parallèle)" if len(jobs) > 1 else ""))
    found = run_parallel(jobs)
    raw = [d for name in jobs for d in found.get(name) or []]
    store.save()
    detail = " · ".join(f"{name} {len(found.get(name) or [])}" for name in jobs)
    print(f"  {len(raw)} annonces brutes récupérées" + (f" ({detail})" if len(jobs) > 1 else ""))

    # Tout ce que les recherches renvoient est en ligne, filtré ou non : ces lignes du CSV
    # sont « vérifiées » sans ouvrir leur page.
    live = {k for k in (listing_key(d.url) for d in raw if d.url) if k}
    deals = filter_deals(raw, cfg, store.data.get(GAMES_CACHE))
    fresh: list[Deal] = []
    for d in deals:
        if show_all or d.key() not in seen:
            fresh.append(d)
        seen.setdefault(d.key(), now)
    hidden = len(deals) - len(fresh)
    if hidden:
        print(f"  {hidden} annonce(s) déjà vue(s) masquée(s)  (--all pour tout afficher)")
    for d in fresh:
        d.found_at = now
    save_seen(state, seen)
    # Le CSV reçoit toutes les annonces de la passe (les déjà vues y sont rafraîchies, et une
    # annonce absente du CSV y revient), pas seulement les nouvelles du terminal.
    update_csv(Path(cfg["csv_file"]), deals, cfg, store, live=live)
    # Nouvelles annonces lues pendant la vérification (description + photos) : jeux mis à
    # jour, et celles sans jeux ne sont pas affichées (elles ont aussi quitté le CSV).
    checked = store.data.get(GAMES_CACHE)
    kept = [d for d in fresh if games_known(d, cfg, checked)]
    for d in kept:
        compute_score(d, cfg)
    if len(kept) < len(fresh):
        print(f"  {len(fresh) - len(kept)} nouvelle(s) écartée(s) : sans jeux (description + photos)")
    return sorted(kept, key=lambda x: (-x.score, x.total)), hidden


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Trouve des PS5 d'occasion sous un budget, jeux inclus (Leboncoin/Vinted/eBay).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--max-price", type=float, help="budget max tout compris en EUR")
    p.add_argument("--min-price", type=float, help="prix plancher (filtre accessoires/arnaques)")
    p.add_argument("--no-games", action="store_true", help="ne pas exiger de jeux dans le lot")
    p.add_argument("--require-games", action="store_true", help="exiger des jeux (défaut: config)")
    p.add_argument("--two-controllers", action="store_true", help="exiger 2 manettes")
    p.add_argument("--min-score", type=float, help="score minimum (0-100)")
    p.add_argument("--sources", help="ex: leboncoin,vinted,ebay")
    p.add_argument("--pages", type=int, help="pages par recherche")
    p.add_argument("--department", help="département Leboncoin (ex: 75)")
    p.add_argument("--location", metavar="VILLE",
                   help='ville ou code postal, ex: "Bordeaux", "33000" ("" = toute la France)')
    p.add_argument("--radius", type=float, metavar="KM", help="rayon autour de --location, en km")
    p.add_argument("--csv", help="fichier CSV de sortie")
    p.add_argument("--all", action="store_true", help="afficher aussi les annonces déjà vues")
    p.add_argument("--watch", type=int, metavar="SEC", help="boucle toutes les N secondes")
    p.add_argument("--proxy", help="proxy HTTP(S)/SOCKS, ex: http://user:pass@hote:port (ou env PS5_PROXY)")
    p.add_argument("--browser", metavar="MOTEUR",
                   help="Leboncoin et eBay : playwright, selenium ou http (sans navigateur) ;"
                        " par source : leboncoin=playwright,ebay=selenium (défaut : config)")
    p.add_argument("--ignore-cooldown", action="store_true",
                   help="interroger aussi les sources mises en pause après un blocage (déconseillé)")
    p.add_argument("--no-verify", action="store_true", help="ne pas vérifier les liens du CSV (écriture plus rapide)")
    p.add_argument("--verify-all", action="store_true",
                   help="revérifier tous les liens du CSV, même ceux vus récemment (lent)")
    p.add_argument("--verify-max", type=int, metavar="N", help="nombre max de liens vérifiés par passe (0 = illimité)")
    p.add_argument("--verify-only", action="store_true",
                   help="ne pas scraper : dédoublonner et vérifier le CSV existant, puis sortir")
    return p.parse_args(argv)


def build_config(args: argparse.Namespace) -> dict[str, Any]:
    """CONFIG + options de la ligne de commande."""
    cfg = json.loads(json.dumps(CONFIG))  # copie profonde
    for opt, key in (("max_price", "budget_max"), ("min_price", "min_price"), ("min_score", "min_score"),
                     ("verify_max", "verify_max"), ("radius", "radius_km")):
        if getattr(args, opt) is not None:
            cfg[key] = getattr(args, opt)
    for opt, key in (("department", "lbc_department"), ("csv", "csv_file"), ("proxy", "proxy")):
        if getattr(args, opt):
            cfg[key] = getattr(args, opt)
    if args.pages is not None:
        cfg["lbc_pages"] = cfg["vinted_pages"] = cfg["ebay_pages"] = args.pages
    if args.no_games:
        cfg["require_games"] = False
    if args.require_games:
        cfg["require_games"] = True
    if args.two_controllers:
        cfg["require_controller"] = True
    if args.no_verify:
        cfg["verify_links"] = False
    if args.ignore_cooldown:
        cfg["_ignore_cooldown"] = True
    if args.verify_all:
        cfg["_verify_all"] = True
    if args.location is not None:
        cfg["location"] = args.location
        cfg["location_coords"] = None  # la ville donnée en ligne de commande l'emporte
    for part in (args.browser or "").split(","):  # "selenium" ou "leboncoin=playwright,ebay=http"
        src, _, engine = part.strip().lower().rpartition("=")
        if not engine:
            continue
        if engine not in (*BROWSER_ENGINES, "http") or (src and src not in BROWSER_SOURCES):
            print(f"  [!] --browser {part.strip()} ignoré : moteur playwright/selenium/http,"
                  f" source {'/'.join(BROWSER_SOURCES)}", file=sys.stderr)
            continue
        for name in ([src] if src else BROWSER_SOURCES):
            cfg["browser"][name] = engine
    if args.sources:
        wanted = {s.strip().lower() for s in args.sources.split(",") if s.strip()}
        for k in cfg["sources"]:
            cfg["sources"][k] = k in wanted
        unknown = wanted - set(cfg["sources"])
        if unknown:
            print(f"  [!] Source(s) inconnue(s): {', '.join(sorted(unknown))}", file=sys.stderr)
    return cfg


def _busy(lock: RunLock) -> int:
    print(f"  [!] Une autre instance de ps5_deal_finder tourne déjà ({lock.holder()}) sur ces fichiers."
          " Deux passes en même temps vérifieraient les mêmes liens et la dernière écraserait le CSV"
          " de l'autre : attends qu'elle finisse ou arrête-la.", file=sys.stderr)
    return 1


def verify_only(cfg: dict[str, Any], lock: RunLock) -> int:
    csv_path = Path(cfg["csv_file"])
    if not csv_path.exists():
        print(f"  [!] {csv_path} n'existe pas encore : lance d'abord une passe normale.")
        return 1
    if not lock.acquire():
        return _busy(lock)
    print(f"→ Nettoyage de {csv_path} (dédoublonnage + liens)")
    try:
        update_csv(csv_path, [], cfg, StateStore(cfg["session_file"]))
    except KeyboardInterrupt:
        print("Stop.")
        return 130
    finally:
        lock.release()
    return 0


def single_run(cfg: dict[str, Any], lock: RunLock, show_all: bool) -> int:
    if not lock.acquire():
        return _busy(lock)
    try:
        deals, hidden = run_once(cfg, show_all)
    except KeyboardInterrupt:  # le CSV a déjà été enregistré avant de remonter jusqu'ici
        print("Stop.")
        return 130
    except LocationError as e:
        print(f"  [!] Localisation : {e}", file=sys.stderr)
        return 2
    finally:
        lock.release()
    print_table(deals, cfg, hidden)
    return 0


def watch(cfg: dict[str, Any], lock: RunLock, every: int) -> int:
    base = max(30, every)
    jit = float(cfg.get("watch_jitter") or 0)
    print(f"Surveillance toutes les ~{base}s (±{jit:.0%}) — Ctrl+C pour arrêter.")
    try:
        while True:
            print(f"\n===== {datetime.now():%Y-%m-%d %H:%M:%S} =====")
            # Verrou pris passe par passe : un --verify-only lancé entre deux passes reste possible.
            if not lock.acquire():
                print(f"  Passe sautée : une autre instance tourne ({lock.holder()}).")
            else:
                try:
                    deals, _ = run_once(cfg, show_all=False)
                    if deals:
                        print_table(deals, cfg)
                except LocationError as e:  # 1re passe seulement : la zone est ensuite gardée
                    print(f"  [!] Localisation : {e}", file=sys.stderr)
                    return 2
                except Exception as e:
                    print(f"  [!] Erreur: {e}", file=sys.stderr)
                finally:
                    lock.release()
            time.sleep(base * random.uniform(1 - jit, 1 + jit))
    except KeyboardInterrupt:
        print("\nStop.")
        return 0


def main(argv: list[str] | None = None) -> int:
    # utf-8 pour la console Windows ; line_buffering pour qu'une sortie redirigée (> log.txt,
    # tâche planifiée) s'affiche au fil de l'eau au lieu d'attendre des blocs de 8 Ko.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        except Exception:
            pass
    args = parse_args(argv)
    cfg = build_config(args)
    lock = RunLock(Path(cfg["session_file"]).with_name("ps5_deal_finder.lock"))
    if args.verify_only:
        return verify_only(cfg, lock)
    if args.watch:
        return watch(cfg, lock, args.watch)
    return single_run(cfg, lock, args.all)


if __name__ == "__main__":
    raise SystemExit(main())
