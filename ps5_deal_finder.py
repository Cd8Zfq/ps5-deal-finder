#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PS5 Deal Finder : PS5 d'occasion sous un budget, jeux inclus (Leboncoin, Vinted, eBay).

    python ps5_deal_finder.py                          # une passe
    python ps5_deal_finder.py --watch 300              # en boucle, alerte sur les nouvelles annonces
    python ps5_deal_finder.py --location Bordeaux --radius 30
    python ps5_deal_finder.py --verify-only            # nettoie le CSV sans scraper

Réglages : le bloc CONFIG ci-dessous (les options de la ligne de commande l'emportent).

Plan du fichier :
    1. CONFIG                     6. Sources (Leboncoin, Vinted, eBay)
    2. Mots-clés de détection     7. CSV : lecture, fusion sans doublon, écriture
    3. HTTP anti-blocage          8. Vérification des liens + nettoyage du CSV
    4. Localisation               9. Affichage
    5. Annonces : texte, filtres, score     10. Lancement (passe, --watch, options)

Usage personnel uniquement : respecter les CGU des sites et garder un faible débit.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import random
import re
import secrets
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import unquote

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
    "games_strict_sources": ["leboncoin", "ebay"],  # Vinted = titres courts, on ne filtre pas dessus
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
    "lbc_app_version": "101.44.0",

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
    r"wrc|f1\s*2[0-9]|pga|ufc|wwe|borderlands|doom|death\s*stranding)\b"
)

# =============================================================================
#  3. HTTP anti-blocage (curl_cffi = empreinte de navigateur ; sinon requests)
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
        try:
            write_json(self.path, self.data)
        except Exception as e:
            print(f"  [!] État de session non sauvegardé: {e}", file=sys.stderr)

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
                if attempt >= 1:
                    raise SourceError(f"réseau: {e}") from e
                attempt += 1
                time.sleep(self._backoff(None, attempt))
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
            time.sleep(wait)
            self.rotate()
            if on_rotate:
                on_rotate(self)


def source_failed(source: str, e: SourceError, store: StateStore, cfg: dict[str, Any]) -> None:
    if not e.blocked:
        print(f"  [!] {source}: {e}", file=sys.stderr)
        return
    wait = store.strike(source, cfg)
    print(
        f"  [!] {source}: {e} malgré les nouvelles identités -> source en pause ~{wait / 60:.0f} min.\n"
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
    time.sleep(t)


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
    n = 0
    for m in re.finditer(r"(?<![\w.,])(\d{1,2})\s*(?:jeux|games|jeu|game)\b", t):
        n = max(n, int(m.group(1)))
    # "lot" seul ne prouve pas qu'il y a un jeu (lot console + manette)
    if n == 0 and re.search(r"\b(jeux?|games?|ludotheque|bundle)\b", t):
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


def filter_deals(raw: Iterable[Deal], cfg: dict[str, Any]) -> list[Deal]:
    """Garde les vraies affaires, sans doublon, triées par score (meilleur d'abord)."""
    dropped: dict[str, int] = {}

    def drop(why: str) -> None:
        dropped[why] = dropped.get(why, 0) + 1

    # Filet de sécurité si Leboncoin élargit la zone : 5 km de marge (position = centre de commune).
    radius = float(cfg.get("radius_km") or 0) if cfg.get("_geo") else 0.0
    strict_sources = cfg.get("games_strict_sources", ["leboncoin", "ebay"])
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
        if cfg["require_games"] and d.source in strict_sources and d.games < cfg["min_games"]:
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
# ---------- Leboncoin (API interne de l'app mobile, non officielle) ----------
LBC_SEARCH_URL = "https://api.leboncoin.fr/finder/search"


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


def fetch_leboncoin(cfg: dict[str, Any], store: StateStore) -> list[Deal]:
    deals: list[Deal] = []
    client = Client("leboncoin", cfg, store, mobile=True)
    headers = _lbc_headers(cfg, store)

    def on_rotate(_client: Client) -> None:
        store.src("leboncoin").pop("device_id", None)
        headers.update(_lbc_headers(cfg, store))

    sort_by = cfg["lbc_sort"] or "price"
    geo = cfg.get("_geo")
    zone = _lbc_zone(cfg)
    try:
        for query in shuffled(cfg["queries"]["leboncoin"]):
            for cat in cfg["lbc_categories"]:
                for page in range(1, cfg["lbc_pages"] + 1):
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


# eBay glisse ce texte de lecteur d'écran dans le titre de chaque lien de résultat.
A11Y_JUNK_RE = re.compile(
    r"\s*la page s['’]ouvre dans une nouvelle fen[êe]tre ou un nouvel onglet\s*", re.I
)


def _ebay_html_scrape(cfg: dict[str, Any], client: Client, deals: list[Deal]) -> None:
    from bs4 import BeautifulSoup

    search_url = "https://www.ebay.fr/sch/i.html"
    headers = {
        "Accept-Language": "fr-FR,fr;q=0.9",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Upgrade-Insecure-Requests": "1",
    }
    if not _HAS_CURL:
        headers["User-Agent"] = cfg["user_agent"]

    # 1re visite : l'accueil pour les cookies, comme un visiteur. Cookies persistés : directement la recherche.
    referer = "https://www.ebay.fr/"
    if not client.cookie("dp1"):
        client.request("GET", referer, headers=headers)
        polite_sleep(0.8, 2.0)

    for query in shuffled(cfg["queries"]["ebay"]):
        for page in range(1, cfg["ebay_pages"] + 1):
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

            for card in BeautifulSoup(r.text, "lxml").select("li.s-item, li.s-card, div.su-card-container"):
                a = card.select_one("a.s-item__link, a.su-link, a.s-card__link")
                title_el = card.select_one(
                    ".s-item__title span[role=heading], .s-item__title, .s-card__title, .su-styled-text.primary"
                )
                price_el = card.select_one(".s-item__price, .s-card__price, .su-styled-text.primary.bold")
                ship_el = card.select_one(".s-item__shipping, .s-card__shipping, .s-item__logisticsCost")
                sub_el = card.select_one(".s-item__subtitle, .s-card__subtitle, .s-item__caption")
                if not (a and title_el and price_el):
                    continue
                title = title_el.get_text(" ", strip=True)
                title = re.sub(r"\s{2,}", " ", A11Y_JUNK_RE.sub(" ", title)).strip(" -–—|,")
                if not title or title.lower().startswith(("nouvelle annonce", "sponsoris")):
                    continue
                price = parse_price(price_el.get_text(" ", strip=True))
                if not price:
                    continue
                ship_txt = ship_el.get_text(" ", strip=True) if ship_el else ""
                ship = 0.0 if re.search(r"gratuit|free", ship_txt, re.I) else (parse_price(ship_txt) or 0.0)
                href = a.get("href") or ""
                deals.append(Deal(
                    source="ebay",
                    uid=href.split("/itm/")[-1].split("?")[0] or href,
                    title=title,
                    price=price,
                    shipping=ship,
                    url=href,
                    description=sub_el.get_text(" ", strip=True) if sub_el else "",
                ))
            polite_sleep()


def fetch_ebay(cfg: dict[str, Any], store: StateStore) -> list[Deal]:
    token = _ebay_token(cfg)
    if token:
        print("  eBay: API officielle Browse")
        return fetch_ebay_api(cfg, token)
    print("  eBay: scraping HTML (renseigne EBAY_CLIENT_ID/SECRET pour l'API officielle)")
    deals: list[Deal] = []
    client = Client("ebay", cfg, store)
    try:
        _ebay_html_scrape(cfg, client, deals)
        store.ok("ebay")
    except SourceError as e:
        source_failed("ebay", e, store, cfg)
        if e.blocked:
            print("      Renseigne EBAY_CLIENT_ID/SECRET pour utiliser l'API officielle.", file=sys.stderr)
    finally:
        client.close()
    return deals


# =============================================================================
#  7. CSV : lecture, fusion sans doublon, écriture
# =============================================================================
CSV_FIELDS = [
    "vu_le", "source", "score", "prix", "livraison", "total", "jeux", "modele",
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
    """

    def __init__(self, source: str, cfg: dict[str, Any], store: StateStore):
        self.source = source
        self.cfg = cfg
        self.store = store
        self.client = Client(source, cfg, store, mobile=(source == "leboncoin"))
        self.headers = self._headers()
        self.slow = 1.0
        self.next_at = 0.0

    def _headers(self) -> dict[str, str]:
        if self.source == "leboncoin":
            return _lbc_headers(self.cfg, self.store)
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
            wait = self.next_at - time.time()
            if wait > 0:
                time.sleep(wait)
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
            pause = verdict.retry_after or base * 2 ** (attempt - 1) + random.uniform(0, base / 2)
            print(paint(f"     {self.source} : {verdict.motif} -> pause {pause:.0f}s puis nouvel essai"
                        f" ({attempt}/{retries})", "dim"))
            time.sleep(pause)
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
            r = self.client.session.request("GET", url, headers=self.headers, timeout=self.cfg["timeout"],
                                            allow_redirects=True, stream=True)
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
            r = self.client.session.request("GET", LBC_AD_API.format(id=list_id), headers=self.headers,
                                            timeout=self.cfg["timeout"])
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
                    return Verdict(ST_OK, code=code, price=_lbc_price(data))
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
        if item and closed is None:
            return Verdict(ST_OK, "page en ligne (état vendu non trouvé)", code=code)
        if item and reserved:
            return Verdict(ST_OK, "réservé", code=code)
        return Verdict(ST_OK, code=code)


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


def _hours(cfg: dict[str, Any], key: str) -> float:
    return max(0.0, float(cfg.get(key) or 0)) * 3600.0


def _links_to_check(rows: list[dict[str, str]], cfg: dict[str, Any], store: StateStore,
                    stats: dict[str, int]) -> list[dict[str, str]]:
    """Lignes à vérifier cette passe : morts à confirmer d'abord, puis jamais vérifiées, puis
    les plus anciennes ; sources alternées ; au plus `verify_max` (le reste à la passe suivante)."""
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
        if not force and last and wait and now - last < wait:
            continue
        due.append((0 if statut == ST_DEAD else (1 if not last else 2), last, row))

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
    rows: list[dict[str, str]], cfg: dict[str, Any], store: StateStore | None = None
) -> dict[str, int]:
    """Vérifie les liens qui en ont besoin (statut / motif / verifie_le / echecs).

    Seul un verdict franc modifie une ligne : un refus ou une erreur réseau ne dit rien de
    l'annonce, la ligne garde son statut et sera retentée plus tard.
    """
    stats = {ST_OK: 0, ST_DEAD: 0, ST_UNKNOWN: 0, "non_testes": 0, "reportes": 0, "interrompu": 0}
    store = store or StateStore(cfg["session_file"])
    pending = _links_to_check(rows, cfg, store, stats)
    if not pending:
        return stats

    later = f" ({len(pending)} cette passe, {stats['reportes']} à la suivante)" if stats["reportes"] else ""
    print(f"  Vérification de {len(pending)} lien(s){later}…")
    retries = max(0, int(cfg.get("verify_retries", 2)))
    pause = _hours(cfg, "verify_retry_hours") or 3600.0
    checkers: dict[str, LinkChecker] = {}
    stopped: set[str] = set()
    net_errors: dict[str, int] = {}
    shown = 0
    try:
        for row in pending:
            source = row.get("source") or "?"
            if source in stopped:
                stats["non_testes"] += 1
                continue
            if source not in checkers:
                checkers[source] = LinkChecker(source, cfg, store)
            verdict = checkers[source].check(row["url"])

            if verdict.blocked:  # refusé malgré les nouveaux essais : on laisse la source tranquille
                store.src(source)["verify_pause_until"] = time.time() + pause
                stopped.add(source)
                stats["non_testes"] += 1
                print(paint(f"     {source} : {verdict.motif} malgré {retries} nouvel(s) essai(s) -> vérification"
                            f" de {source} en pause {pause / 3600:.1f} h (lignes inchangées)", "dim"))
                continue
            if verdict.network:
                n = net_errors[source] = net_errors.get(source, 0) + 1
                stats["non_testes"] += 1
                if n >= NET_ERRORS_MAX:
                    stopped.add(source)
                    print(paint(f"     {source} : {n} erreurs réseau d'affilée ({verdict.motif}) -> vérification"
                                " arrêtée pour cette passe (lignes inchangées)", "dim"))
                continue
            net_errors[source] = 0

            _apply_verdict(row, verdict, now_str(), cfg)
            stats[verdict.status] += 1
            if row["statut"] != ST_OK and shown < 12:
                shown += 1
                print(paint(f"     [{row['statut']}] {truncate(row.get('titre') or row['url'], 60)}"
                            f" — {row['motif']}", "dim"))
    except KeyboardInterrupt:
        stats["interrompu"] = 1
        print("\n  Vérification interrompue : les résultats déjà obtenus sont enregistrés.")
    finally:
        for checker in checkers.values():
            checker.close()
        store.save()
    return stats


def prune_rows(rows: list[dict[str, str]], cfg: dict[str, Any]) -> tuple[list[dict[str, str]], dict[str, int], int]:
    """Retire les annonces finies -> (lignes gardées, retirées par motif, morts à confirmer).

    - morte confirmée (`verify_confirmations` verdicts, ou un seul sans appel) ;
    - hors budget (prix monté) ;
    - incertaine/morte et plus vue en ligne depuis `stale_days` (source qui refuse la
      vérification, page illisible...). Une ligne « ok » est d'abord revérifiée, jamais retirée ici.
    """
    confirmations = _confirmations(cfg)
    stale_days = max(0.0, float(cfg.get("stale_days") or 0))
    oldest = time.time() - stale_days * 86400 if stale_days else 0.0
    removed = {"mort": 0, ST_OVER: 0, "perime": 0}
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
    rows, stats = merge_rows(load_csv_rows(path), deals, now, live)

    seen_live = 0
    if live:
        for row in rows:
            if listing_key(row.get("url") or "") in live:
                mark_live(row, now)
                seen_live += 1

    removed = {"mort": 0, ST_OVER: 0, "perime": 0}
    pending_dead = 0
    interrupted = False
    if rows and cfg.get("verify_links", True):
        v = verify_rows(rows, cfg, store)
        interrupted = bool(v["interrompu"])
        rows, removed, pending_dead = prune_rows(rows, cfg)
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

    raw: list[Deal] = []
    for name, shown, fetch in shuffled(SOURCES):  # pas toujours le même ordre
        if not cfg["sources"].get(name):
            continue
        left = store.cooldown_left(name)
        if left > 0 and not cfg.get("_ignore_cooldown"):
            print(f"→ {shown} : en pause encore {left / 60:.0f} min après un blocage (--ignore-cooldown pour forcer)")
            continue
        print(f"→ {shown}")
        try:
            raw += fetch(cfg, store)
        except Exception as e:  # une source cassée ne doit pas faire perdre les autres
            print(f"  [!] {shown}: erreur inattendue: {e!r}", file=sys.stderr)
    store.save()
    print(f"  {len(raw)} annonces brutes récupérées")

    # Tout ce que les recherches renvoient est en ligne, filtré ou non : ces lignes du CSV
    # sont « vérifiées » sans ouvrir leur page.
    live = {k for k in (listing_key(d.url) for d in raw if d.url) if k}
    deals = filter_deals(raw, cfg)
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
    return fresh, hidden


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
