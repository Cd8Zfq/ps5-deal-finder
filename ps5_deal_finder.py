#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PS5 Deal Finder
===============
Cherche des PS5 d'occasion (budget max configurable, jeux inclus) sur
Leboncoin, Vinted et eBay, filtre les annonces, calcule un score de "bon plan"
et sort un tableau + CSV + (option) notification Discord.

Tout se configure dans le bloc CONFIG ci-dessous, ou via les options CLI
(les options CLI écrasent la config).

Usage rapide :
    pip install -r requirements.txt
    python ps5_deal_finder.py                    # une passe, 600 EUR max, jeux inclus
    python ps5_deal_finder.py --max-price 500 --no-games
    python ps5_deal_finder.py --watch 300        # tourne en boucle, alerte sur les nouvelles annonces
    python ps5_deal_finder.py --sources leboncoin
    python ps5_deal_finder.py --all --json deals.json

    python ps5_deal_finder.py --verify-only      # dédoublonne + vérifie les liens du CSV
    python ps5_deal_finder.py --verify-all       # revérifie tous les liens (lent)

Le CSV (`ps5_deals.csv`) est mis à jour en place à chaque passe :
  - pas de doublon : une annonce = son identifiant (pas l'URL brute), et une
    annonce republiée (même vendeur/ville + titre + prix) remplace l'ancienne ligne ;
  - liens vérifiés : une annonce renvoyée par la recherche est en ligne ; les autres
    sont ouvertes (API Leboncoin, page Vinted lue jusqu'à l'état « vendu », page eBay)
    et sont retirées du fichier : les annonces vendues ou supprimées (dès le 1er verdict
    quand il est sans appel), celles dont le prix dépasse maintenant le budget, et celles
    qu'on ne peut plus confirmer en ligne depuis `stale_days` jours.

Avertissement : scraping = respecter les CGU de chaque site, rester à faible
débit (le script temporise entre les requêtes) et n'utiliser les données que
pour un usage personnel.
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
#  CONFIG  --  c'est ici que tu règles tout
# =============================================================================
CONFIG: dict[str, Any] = {
    # ---------- Budget / filtres prix ----------
    "budget_max": 600.0,        # prix MAX tout compris (console + jeux + livraison), en EUR
    "min_price": 180.0,         # en dessous = accessoire, jeu seul, arnaque -> ignoré
    "shipping_estimate": 0.0,   # frais de port supposés quand le site ne les donne pas

    # ---------- Filtres "contenu" ----------
    "require_games": True,      # True = n'afficher que les lots avec au moins 1 jeu
    "games_strict_sources": ["leboncoin", "ebay"],  # Vinted = titres courts, on ne filtre pas dessus
    "min_games": 1,             # nombre minimum de jeux détectés
    "require_controller": False,  # True = exiger une manette supplémentaire (2 manettes)
    "require_working": True,    # True = virer "en panne / HS / pour pièces / ne s'allume pas"
    "min_score": 0,             # 0 = tout afficher, 70 = seulement les bons plans
    "market_floor": 320.0,      # prix plancher réaliste d'une PS5 seule d'occasion (anti-arnaque)
    "min_price_no_console_word": 260.0,  # si le titre ne dit pas "console", exiger au moins ce prix

    # ---------- Ce qu'on cherche ----------
    "queries": {
        "leboncoin": ["ps5", "playstation 5", "ps5 jeux"],
        "vinted":    ["ps5", "playstation 5"],
        "ebay":      ["ps5 console", "ps5 lot jeux", "playstation 5"],
    },

    # ---------- Localisation ----------
    # Ville ou code postal autour duquel chercher : "Bordeaux", "33000", "Lyon 69003"...
    # "" = toute la France. S'applique à Leboncoin (remise en main propre possible) ;
    # Vinted et eBay restent nationaux (envoi postal, pas de filtre de zone fiable).
    # Les coordonnées de la ville sont demandées une seule fois à geo.api.gouv.fr (API
    # publique de l'État, sans clé), puis gardées dans session_state.json.
    "location": "",
    "radius_km": 30,            # rayon autour de `location`, en km
    "location_coords": None,    # optionnel : (44.86, -0.58) = lat, lng ; évite la requête à geo.api.gouv.fr

    # ---------- Sources ----------
    "sources": {
        "leboncoin": True,
        "vinted": True,
        "ebay": True,
    },

    # ---------- Leboncoin ----------
    "lbc_categories": ["43"],   # 43 = Electronique > Consoles, 84 = Jeux video, "0" = toutes
    "lbc_department": None,     # ex: "75", "69", "33" ... None = toute la France (ignoré si `location` est renseignée)
    "lbc_owner": "all",         # "all" | "private" (particuliers) | "pro"
    "lbc_pages": 3,             # pages de 35 annonces par recherche
    "lbc_sort": "time",         # "time" (plus récent, recommande) | "price" (moins cher)

    # ---------- Vinted ----------
    "vinted_pages": 2,
    "vinted_per_page": 96,
    "vinted_order": "newest_first",  # newest_first | relevance | price_low_to_high
    "vinted_domain": "https://www.vinted.fr",

    # ---------- eBay ----------
    # Méthode A (recommandée, stable) : API officielle eBay Browse (gratuite).
    #   Crée une app sur https://developer.ebay.com -> Client ID + Secret.
    #   Renseigne-les ici ou via les variables d'env EBAY_CLIENT_ID / EBAY_CLIENT_SECRET.
    # Méthode B (fallback) : scraping HTML de ebay.fr (peut renvoyer 403 selon l'IP).
    "ebay_client_id": os.getenv("EBAY_CLIENT_ID", ""),
    "ebay_client_secret": os.getenv("EBAY_CLIENT_SECRET", ""),
    "ebay_marketplace": "EBAY_FR",
    "ebay_pages": 2,
    "ebay_category_id": "",     # "" = toutes ; 139973 = "Consoles" sur ebay.fr
    "ebay_free_shipping_only": False,

    # ---------- Divers ----------
    "request_delay": (1.0, 2.5),  # pause aléatoire entre 2 requêtes (secondes)
    "long_pause_chance": 0.12,    # 1 requête sur ~8 est suivie d'une pause longue (3-8 s)
    "timeout": 30,

    # ---------- Robustesse anti-blocage ----------
    "proxy": os.getenv("PS5_PROXY", ""),   # ex: "http://user:pass@hote:port" (résidentiel de préférence)
    "session_file": "session_state.json",  # empreinte + cookies + pauses, par source (ne pas partager)
    "max_retries": 2,             # nouvelles identités tentées après un 403/429 avant d'abandonner
    "backoff_base": 4.0,          # attente avant retry : 4 s, 8 s ... + aléa (ou Retry-After)
    "cooldown_base": 900,         # source bloquée -> pause 15 min, doublée à chaque blocage consécutif
    "cooldown_max": 21600,        # ... plafonnée à 6 h
    "watch_jitter": 0.2,          # --watch : intervalle +/- 20 % (pas de métronome)
    "lbc_app_version": "101.44.0",

    "state_file": "seen.json",    # mémoire des annonces déjà vues
    "csv_file": "ps5_deals.csv",  # export cumulatif (dédoublonné, liens vérifiés)
    "discord_webhook": os.getenv("DISCORD_WEBHOOK", ""),  # optionnel

    # ---------- CSV : dédoublonnage + vérification des liens ----------
    "verify_links": True,         # vérifier que chaque lien du CSV répond encore
    "verify_ttl_hours": 24,       # un lien "ok" n'est revérifié qu'après N heures
    # ... sauf pour ces sources, où une bonne affaire part en quelques heures
    "verify_ttl_hours_by_source": {"leboncoin": 6, "vinted": 6},
    "verify_retry_hours": 3,      # lien "incertain" retenté / source qui refuse la vérif mise en pause : N heures
    "verify_dead_retry_minutes": 30,  # un lien "mort" est recontrôlé après N minutes
    # nombre de verdicts "mort" avant de retirer la ligne ; un verdict sans appel
    # (Leboncoin 410, annonce Vinted vendue ou 404) la retire dès le 1er
    "verify_confirmations": 2,
    "stale_days": 7,              # ligne incertaine/morte plus vue en ligne depuis N jours -> retirée (0 = jamais)
    "verify_max": 200,            # liens vérifiés max par passe (0 = illimité)
    "verify_delay": (0.8, 2.0),   # pause entre deux vérifications d'une même source (secondes)
    "verify_retries": 2,          # nouveaux essais sur un lien refusé (403/429) avant de laisser la source
    "verify_backoff": 15.0,       # attente avant ces essais : 15 s, 30 s (ou Retry-After du site)
    "user_agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
}

# =============================================================================
#  Mots-clés de détection (modifiables)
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


def find_broken(text: str):
    for m in BROKEN_RE.finditer(text):
        if NEGATION_RE.search(text[max(0, m.start() - 30):m.start()]):
            continue
        return m
    return None


# Modèles acceptés (info / scoring)
MODEL_HINTS = {
    "slim": re.compile(r"\bslim\b"),
    "fat": re.compile(r"\b(fat|edition\s*standard|standard|day\s*one|2020)\b"),
    "digital": re.compile(r"\b(digital|digitale|dématérialisée|dematerialisee|sans\s*lecteur)\b"),
    "disc": re.compile(r"\b(lecteur|disque|blu-?ray|disc)\b"),
}

# Jeux connus : sert à estimer le nombre de jeux quand le titre dit juste "avec jeux"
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
#  HTTP (curl_cffi si dispo -> empreinte navigateur, sinon requests)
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


# Profils d'empreinte navigateur (TLS/JA3-JA4 + HTTP/2 + ordre des headers + client hints).
# On prend les alias par défaut de curl_cffi : ils restent alignés sur les dernières
# versions de navigateurs, contrairement à un User-Agent figé dans le code.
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

# Signatures d'une page de challenge (DataDome, PerimeterX, eBay "Pardon Our Interruption").
CHALLENGE_MARKERS = (
    "captcha-delivery.com",
    "px-captcha",
    "pardon our interruption",
    "splashui/challenge",
    "splashui/captcha",
    # eBay renvoie 200 sur /splashui/challenge avec un simple « nous sommes désolés »
    "nous sommes desoles",
    "verify you are a human",
)


class SourceError(Exception):
    """Une source est inutilisable pour cette passe.

    blocked=True  -> refus anti-bot / rate-limit (on met la source en pause)
    blocked=False -> simple erreur réseau
    """

    def __init__(self, msg: str, blocked: bool = False):
        super().__init__(msg)
        self.blocked = blocked


class RunLock:
    """Une seule instance à la fois sur les mêmes fichiers (CSV, seen.json, session).

    Deux passes en parallèle vérifient les mêmes liens (débit doublé -> blocage) et
    la dernière qui écrit le CSV efface le travail de l'autre. Le verrou est posé par
    le système (msvcrt / fcntl) : il disparaît avec le processus, même après un
    crash ou un kill, donc jamais de verrou orphelin à supprimer à la main.
    """

    # Sous Windows le verrou est obligatoire (les autres processus ne peuvent plus lire
    # l'octet verrouillé) : on verrouille un octet loin après le PID écrit au début.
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


def replace_file(tmp: Path, dest: Path, tries: int = 5) -> None:
    """os.replace, réessayé : sous Windows, un antivirus ou l'indexeur qui lit le
    fichier une fraction de seconde suffit à faire échouer le remplacement
    (WinError 5). Un fichier ouvert dans Excel, lui, reste bloqué : on abandonne."""
    for i in range(tries):
        try:
            os.replace(tmp, dest)
            return
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(0.2 * (i + 1))


class StateStore:
    """Identité persistante par source : profil d'empreinte, cookies, device id,
    nombre de blocages consécutifs et fin de pause (cooldown).

    Revenir avec la même empreinte et les mêmes cookies d'une passe à l'autre
    ressemble à un visiteur régulier ; arriver "neuf" toutes les 5 minutes est
    justement ce que les anti-bots repèrent.
    """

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
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            tmp.write_text(json.dumps(self.data, indent=1, ensure_ascii=False), encoding="utf-8")
            replace_file(tmp, self.path)
        except Exception as e:
            print(f"  [!] État de session non sauvegardé: {e}", file=sys.stderr)

    def cooldown_left(self, name: str) -> float:
        return max(0.0, float(self.src(name).get("cooldown_until") or 0) - time.time())

    def strike(self, name: str, cfg: dict[str, Any]) -> float:
        """Blocage : pause exponentielle (15 min, 30 min, 1 h ... plafonnée)."""
        st = self.src(name)
        n = int(st.get("strikes") or 0) + 1
        wait = min(float(cfg["cooldown_max"]), float(cfg["cooldown_base"]) * 2 ** (n - 1))
        wait *= random.uniform(0.9, 1.2)
        st["strikes"] = n
        st["cooldown_until"] = time.time() + wait
        st["cookies"] = []  # l'identité bloquée est grillée : on repartira à neuf
        st.pop("profile", None)
        st.pop("device_id", None)
        self.save()
        return wait

    def ok(self, name: str) -> None:
        st = self.src(name)
        st["strikes"] = 0
        st["cooldown_until"] = 0


class Client:
    """Session HTTP d'une source.

    - empreinte navigateur curl_cffi (TLS/HTTP2/headers), *stable* tant que ça passe
    - cookies persistés entre deux passes (dont le cookie `datadome`)
    - proxy optionnel (CONFIG["proxy"] / --proxy / env PS5_PROXY)
    - sur 403/429/challenge : attente (Retry-After ou backoff exponentiel + jitter),
      puis nouvelle identité complète (profil + cookies), max `max_retries` essais
    - au-delà : SourceError(blocked=True) -> la source est mise en pause

    curl_cffi ne rejoue pas de JS : un captcha n'est pas résolu, il est *évité*
    (identité cohérente, débit faible, pas d'acharnement après un refus).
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

    # -- session -------------------------------------------------------------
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
        if restore:
            now = time.time()
            for c in self.store.src(self.source).get("cookies") or []:
                try:
                    if c.get("expires") and float(c["expires"]) < now:
                        continue
                    self.session.cookies.set(
                        c["name"], c["value"], domain=c.get("domain") or "", path=c.get("path") or "/"
                    )
                except Exception:
                    continue

    def _dump_cookies(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        try:
            jar = getattr(self.session.cookies, "jar", self.session.cookies)
            for c in jar:
                if c.value is None:
                    continue
                out.append(
                    {"name": c.name, "value": c.value, "domain": c.domain, "path": c.path, "expires": c.expires}
                )
        except Exception:
            pass
        return out[:80]

    def cookie(self, name: str) -> str | None:
        try:
            jar = getattr(self.session.cookies, "jar", self.session.cookies)
            for c in jar:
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

    # -- requêtes ------------------------------------------------------------
    @staticmethod
    def _is_challenge(r) -> bool:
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

    def _backoff(self, r, attempt: int) -> float:
        ra = (r.headers.get("retry-after") or "").strip() if r is not None else ""
        if ra.isdigit():
            return min(float(ra), 120.0) + random.uniform(0.5, 2.0)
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
            print(
                f"  [!] {self.source}: {what} -> pause {wait:.0f}s puis nouvelle identité ({attempt}/{max_retries})",
                file=sys.stderr,
            )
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
    """Pause aléatoire entre deux requêtes, avec de temps en temps une pause longue
    (un rythme parfaitement régulier est lui-même un signal)."""
    a, b = CONFIG["request_delay"]
    t = random.uniform(a if lo is None else lo, b if hi is None else hi)
    if lo is None and random.random() < CONFIG.get("long_pause_chance", 0.0):
        t += random.uniform(3.0, 8.0)
    time.sleep(t)


# =============================================================================
#  Localisation (centre + rayon de recherche)
# =============================================================================
GEO_API = "https://geo.api.gouv.fr/communes"  # découpage administratif, API publique sans clé


class LocationError(Exception):
    """`location` / `location_coords` inutilisable : mieux vaut s'arrêter que chercher
    en silence dans toute la France."""


def distance_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Distance à vol d'oiseau (formule de haversine)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lng2 - lng1) / 2) ** 2)
    return 6371.0 * 2 * math.asin(math.sqrt(min(1.0, a)))


def resolve_location(cfg: dict[str, Any], store: StateStore) -> dict[str, Any] | None:
    """Centre de recherche `{"label", "city", "lat", "lng"}`, ou None = toute la France.

    `location_coords` est pris tel quel. Sinon `location` ("Bordeaux", "33000",
    "Lyon 69003") est géocodé une fois via geo.api.gouv.fr (centre de la commune ;
    pour un code postal partagé, la commune la plus peuplée ou celle nommée), puis
    gardé dans session_state.json : les passes suivantes ne refont pas la requête.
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
    http = _requests or _curl_requests
    try:
        r = http.get(GEO_API, params=params, timeout=cfg["timeout"])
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
    if zipcode and name:  # "Lyon 69003", "33140 Cadaujac" : la commune nommée parmi celles du code postal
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
#  Modèle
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
    distance_km: float | None = None  # distance au centre `location` (Leboncoin), None = inconnue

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


# =============================================================================
#  Utilitaires texte / prix
# =============================================================================
def strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")


def norm(s: str) -> str:
    s = strip_accents((s or "").lower())
    s = re.sub(r"[\u00a0\u202f]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


PRICE_RE = re.compile(r"(\d[\d\s.,]*)\s*(?:€|eur|euros?)", re.I)


def parse_price(text: str) -> float | None:
    """'1 234,56 €' / '1.234,56 EUR' / '450.00' -> float"""
    if not text:
        return None
    t = str(text).replace("\u00a0", " ").replace("\u202f", " ")
    m = PRICE_RE.search(t) or re.search(r"(\d[\d\s.,]*)", t)
    if not m:
        return None
    raw = m.group(1).strip().replace(" ", "")
    if "," in raw and "." in raw:
        raw = raw.replace(".", "").replace(",", ".")
    elif "," in raw:
        raw = raw.replace(",", ".")
    else:
        # "1.234" -> 1234 si 3 chiffres après le point, sinon décimal
        if re.fullmatch(r"\d{1,3}(\.\d{3})+", raw):
            raw = raw.replace(".", "")
    try:
        return float(raw)
    except ValueError:
        return None


def detect_games(text: str) -> int:
    """Nombre de jeux détectés (approximatif)."""
    # On retire "ps5" / "playstation 5" avant de compter, sinon "PS5 jeux" = "5 jeux".
    t = PS5_RE.sub(" ", norm(text))
    n = 0
    for m in re.finditer(r"(?<![\w.,])(\d{1,2})\s*(?:jeux|games|jeu|game)\b", t):
        try:
            n = max(n, int(m.group(1)))
        except ValueError:
            pass
    # "lot" seul ne prouve pas qu'il y a un jeu (lot console + manette)
    if n == 0 and re.search(r"\b(jeux?|games?|ludotheque|bundle)\b", t):
        n = 1
    n = max(n, len(set(KNOWN_GAMES.findall(t))))
    return min(n, 20)


def detect_controllers(text: str) -> int:
    t = norm(text)
    if re.search(r"\b(2|deux|3|trois)\s*(manettes?|dualsense)", t):
        return 2
    if CONTROLLER_RE.search(t):
        return 1
    return 0


def detect_model(text: str) -> str:
    t = norm(text)
    for name, rx in MODEL_HINTS.items():
        if rx.search(t):
            return name
    return ""


def is_relevant(title: str, desc: str, price: float, cfg: dict[str, Any]) -> tuple[bool, str]:
    """Filtre principal : est-ce une console PS5 (pas un jeu/accessoire/cassée) ?"""
    t, d = norm(title), norm(desc)

    if not (PS5_RE.search(t) or PS5_RE.search(d[:300])):
        return False, "pas PS5"
    if price < cfg["min_price"]:
        return False, f"prix < {cfg['min_price']:.0f} (accessoire/jeu/arnaque)"

    m = HARD_EXCLUDE_RE.search(t)
    if m:
        return False, f"pas une console ({m.group(0)})"

    m = DEMAND_RE.search(t)
    if m:
        return False, f"annonce de recherche ({m.group(0)})"

    m = TRADE_RE.search(t)
    if m:
        return False, f"échange/troc ({m.group(0)})"

    title_has_console = "console" in t
    if not title_has_console:
        low_price = price < cfg.get("min_price_no_console_word", 260)
        # "play station 5" -> "ps5" pour que "station" ne soit pas pris pour un dock
        t2 = PS5_RE.sub("ps5", t)
        m = ACCESSORY_RE.search(t2)
        if m:
            # "PS5 + manette + jeux" à prix de console = un lot ; "Manette PS5" = un accessoire
            pos = t2.find("ps5")
            is_bundle = 0 <= pos < m.start() and not low_price
            if not is_bundle:
                return False, f"accessoire/jeu ({m.group(0)})"
        # titre du genre "FC 25 PS5" ou "Elden Ring PS5" sans mot console, à prix bas
        if low_price and KNOWN_GAMES.search(t) and not GAMES_RE.search(t):
            return False, "jeu seul"
        # ni "console" ni indice de modèle + prix bas => jeu / accessoire / disque
        if not detect_model(t) and low_price:
            return False, "titre sans 'console' et prix bas"

    if cfg["require_working"]:
        m = find_broken(t) or find_broken(d[:400])
        if m:
            return False, f"annonce 'cassée' ({m.group(0)})"

    return True, ""


# =============================================================================
#  SCORE
# =============================================================================
def compute_score(deal: Deal, cfg: dict[str, Any]) -> Deal:
    budget = cfg["budget_max"] or 1.0
    s = 45.0
    s += 35.0 * max(0.0, 1.0 - deal.total / budget)     # moins cher = mieux
    s += min(deal.games, 5) * 6.0                        # jeux inclus
    s += 6.0 if deal.controllers >= 2 else (3.0 if deal.controllers == 1 else 0.0)
    if deal.model == "slim":
        s += 4.0
    if deal.model == "disc":
        s += 3.0
    if deal.shipping == 0:
        s += 2.0
    if deal.price < cfg.get("market_floor", 0) * 0.8:
        s = min(s, 55.0)  # trop beau pour être vrai -> à vérifier

    reasons: list[str] = []
    if deal.games >= 3:
        reasons.append(f"{deal.games} jeux")
    if deal.controllers >= 2:
        reasons.append("2 manettes")
    if deal.total <= budget * 0.7:
        reasons.append("bien sous le budget")
    if deal.model:
        reasons.append(deal.model)
    if deal.price < cfg.get("market_floor", 0) * 0.8:
        reasons.append("prix suspect, à vérifier")

    deal.score = round(max(0.0, min(100.0, s)), 1)
    deal.reasons = reasons
    return deal


# =============================================================================
#  SOURCE : Leboncoin (API interne, non officielle)
# =============================================================================
LBC_SEARCH_URL = "https://api.leboncoin.fr/finder/search"


def _lbc_headers(cfg: dict[str, Any], store: StateStore) -> dict[str, str]:
    """Headers de l'app mobile, avec un identifiant d'appareil propre à cette
    installation (persisté) au lieu d'une valeur figée partagée par tout le monde."""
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


def fetch_leboncoin(cfg: dict[str, Any], store: StateStore) -> list[Deal]:
    deals: list[Deal] = []
    client = Client("leboncoin", cfg, store, mobile=True)
    headers = _lbc_headers(cfg, store)

    def on_rotate(_client: Client) -> None:
        store.src("leboncoin").pop("device_id", None)
        headers.update(_lbc_headers(cfg, store))

    sort_by = cfg["lbc_sort"] or "price"
    geo = cfg.get("_geo")
    zone: dict[str, Any] = {}
    if geo:
        # format de l'app (testé le 16/11/2026) : zone circulaire, rayon en mètres
        radius_m = int(max(1.0, float(cfg.get("radius_km") or 0)) * 1000)
        area: dict[str, Any] = {
            "locationType": "city",
            "area": {"lat": geo["lat"], "lng": geo["lng"], "radius": radius_m},
        }
        if geo.get("city"):
            area["city"] = geo["city"]
        zone = {"locations": [area]}
    elif cfg["lbc_department"]:
        zone = {"locations": [{"locationType": "department", "department_id": str(cfg["lbc_department"])}]}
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
                        # "extend" élargit la recherche aux alentours quand il y a peu de
                        # résultats : pas quand l'utilisateur a choisi un rayon
                        "extend": not geo,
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
                    for ad in ads:
                        price = _lbc_price(ad)
                        loc = ad.get("location") or {}
                        owner = ad.get("owner") or {}
                        dist = None
                        if geo and loc.get("lat") is not None and loc.get("lng") is not None:
                            try:
                                dist = round(distance_km(geo["lat"], geo["lng"], float(loc["lat"]),
                                                         float(loc["lng"])), 1)
                            except (TypeError, ValueError):
                                dist = None
                        deals.append(
                            Deal(
                                source="leboncoin",
                                uid=str(ad.get("list_id") or ""),
                                title=(ad.get("subject") or "").strip(),
                                price=price,
                                url=ad.get("url") or "",
                                location=" ".join(
                                    x for x in [loc.get("city"), str(loc.get("zipcode") or "")] if x
                                ),
                                description=(ad.get("body") or "")[:1200],
                                seller=str(owner.get("user_id") or owner.get("store_id") or ""),
                                distance_km=dist,
                            )
                        )
                    polite_sleep()
        store.ok("leboncoin")
    except SourceError as e:
        source_failed("leboncoin", e, store, cfg)
    finally:
        client.close()
    return deals


# =============================================================================
#  SOURCE : Vinted (API interne svc-catalogue)
# =============================================================================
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
        # Pas de User-Agent ici : curl_cffi le cale sur le profil TLS choisi
        # (UA + Sec-CH-UA + ordre des headers cohérents). En fallback requests,
        # on met le UA configuré.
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
        """Cookies (access_token_web / anon_id) + CSRF, comme le ferait le site.
        Si les cookies de la passe précédente sont encore là, on ne recharge pas
        la page d'accueil : un visiteur déjà connu ne repasse pas par là à chaque fois."""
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
            # Referer = la page de recherche que verrait un visiteur pour ce mot-clé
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
                # 401 = cookie de session expiré : traité comme un refus -> nouvelle
                # identité + nouveau bootstrap, puis on rejoue.
                r = client.request(
                    "GET",
                    f"{api}/svc-catalogue/items",
                    params=params,
                    headers=headers,
                    retry_on=(401, 403, 429),
                    on_rotate=bootstrap,
                )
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
                    deals.append(
                        Deal(
                            source="vinted",
                            uid=str(it.get("id") or ""),
                            title=(it.get("title") or "").strip(),
                            price=price,
                            shipping=max(0.0, round(total - price, 2)),
                            url=base + (it.get("url") or ""),
                            description=f"{it.get('brand_title') or ''} {it.get('status') or ''}".strip(),
                            seller=str((it.get("user") or {}).get("id") or ""),
                        )
                    )
                polite_sleep()
        store.ok("vinted")
    except SourceError as e:
        source_failed("vinted", e, store, cfg)
    finally:
        client.close()
    return deals


# =============================================================================
#  SOURCE : eBay (Browse API officielle, sinon scraping HTML)
# =============================================================================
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
            data={
                "grant_type": "client_credentials",
                "scope": "https://api.ebay.com/oauth/api_scope",
            },
            timeout=cfg["timeout"],
        )
        if r.status_code != 200:
            print(f"  [!] eBay token HTTP {r.status_code}: {r.text[:120]}", file=sys.stderr)
            return None
        return r.json().get("access_token")
    except Exception as e:
        print(f"  [!] eBay token: {e}", file=sys.stderr)
        return None


def fetch_ebay_api(cfg: dict[str, Any], token: str) -> list[Deal]:
    deals: list[Deal] = []
    headers = {
        "Authorization": f"Bearer {token}",
        "X-EBAY-C-MARKETPLACE-ID": cfg["ebay_marketplace"],
        "Accept": "application/json",
    }
    for query in cfg["queries"]["ebay"]:
        offset = 0
        for _ in range(cfg["ebay_pages"]):
            filters = [
                f"price:[{int(cfg['min_price'])}..{int(cfg['budget_max'])}]",
                "priceCurrency:EUR",
                "conditions:{USED|SELLER_REFURBISHED}",
                "buyingOptions:{FIXED_PRICE}",
                "deliveryCountry:FR",
            ]
            if cfg["ebay_free_shipping_only"]:
                filters.append("maxDeliveryCost:0")
            params = {
                "q": query,
                "limit": 200,
                "offset": offset,
                "filter": ",".join(filters),
                "sort": "price",
            }
            try:
                r = _requests.get(
                    "https://api.ebay.com/buy/browse/v1/item_summary/search",
                    params=params,
                    headers=headers,
                    timeout=cfg["timeout"],
                )
            except Exception as e:
                print(f"  [!] eBay réseau: {e}", file=sys.stderr)
                return deals
            if r.status_code != 200:
                print(f"  [!] eBay API HTTP {r.status_code}: {r.text[:160]}", file=sys.stderr)
                return deals
            data = r.json() or {}
            items = data.get("itemSummaries") or []
            if not items:
                break
            for it in items:
                price = float(((it.get("price") or {}).get("value")) or 0)
                ship = 0.0
                for opt in (it.get("shippingOptions") or []):
                    c = (opt.get("shippingCost") or {}).get("value")
                    if c is not None:
                        ship = float(c)
                        break
                deals.append(
                    Deal(
                        source="ebay",
                        uid=str(it.get("itemId") or ""),
                        title=(it.get("title") or "").strip(),
                        price=price,
                        shipping=ship,
                        url=it.get("itemWebUrl") or "",
                        location=((it.get("itemLocation") or {}).get("country") or ""),
                        description=" ".join(
                            x for x in [(it.get("condition") or ""), (it.get("shortDescription") or "")] if x
                        ),
                        seller=str((it.get("seller") or {}).get("username") or ""),
                    )
                )
            offset += len(items)
            polite_sleep()
    return deals


# eBay insère « La page s'ouvre dans une nouvelle fenêtre ou un nouvel onglet »
# (texte de lecteur d'écran) dans le titre de chaque lien de résultat.
A11Y_JUNK_RE = re.compile(
    r"\s*la page s['’]ouvre dans une nouvelle fen[êe]tre ou un nouvel onglet\s*", re.I
)


def fetch_ebay_html(cfg: dict[str, Any], store: StateStore) -> list[Deal]:
    """Fallback : parse les pages de résultats ebay.fr (peut être bloqué)."""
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


def _ebay_html_scrape(cfg: dict[str, Any], client: Client, deals: list[Deal]) -> None:
    # eBay glisse ce texte de lecteur d'écran dans chaque titre de lien.
    from bs4 import BeautifulSoup

    search_url = "https://www.ebay.fr/sch/i.html"
    headers = {
        "Accept-Language": "fr-FR,fr;q=0.9",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Upgrade-Insecure-Requests": "1",
    }
    if not _HAS_CURL:
        headers["User-Agent"] = cfg["user_agent"]

    # Première visite : on passe par l'accueil pour récupérer les cookies, comme un
    # visiteur. Avec des cookies déjà persistés, on va directement à la recherche.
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

            soup = BeautifulSoup(r.text, "lxml")
            cards = soup.select("li.s-item, li.s-card, div.su-card-container")
            for card in cards:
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
                deals.append(
                    Deal(
                        source="ebay",
                        uid=(a.get("href") or "").split("/itm/")[-1].split("?")[0] or (a.get("href") or ""),
                        title=title,
                        price=price,
                        shipping=ship,
                        url=a.get("href") or "",
                        description=sub_el.get_text(" ", strip=True) if sub_el else "",
                    )
                )
            polite_sleep()


def fetch_ebay(cfg: dict[str, Any], store: StateStore) -> list[Deal]:
    token = _ebay_token(cfg)
    if token:
        print("  eBay: API officielle Browse")
        return fetch_ebay_api(cfg, token)
    print("  eBay: scraping HTML (renseigne EBAY_CLIENT_ID/SECRET pour l'API officielle)")
    return fetch_ebay_html(cfg, store)


# =============================================================================
#  Pipeline
# =============================================================================
def load_seen(path: Path) -> dict[str, str]:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_seen(path: Path, seen: dict[str, str]) -> None:
    cutoff = time.time() - 30 * 86400
    keep = {}
    for k, v in seen.items():
        try:
            if datetime.fromisoformat(v).timestamp() >= cutoff:
                keep[k] = v
        except Exception:
            keep[k] = v
    path.write_text(json.dumps(keep, indent=1, ensure_ascii=False), encoding="utf-8")


def filter_deals(raw: Iterable[Deal], cfg: dict[str, Any]) -> list[Deal]:
    out: list[Deal] = []
    dropped: dict[str, int] = {}
    # Filet de sécurité si Leboncoin élargit la zone (ou ignore le filtre) : 5 km de
    # marge, la position d'une annonce étant souvent le centre de sa commune.
    radius = float(cfg.get("radius_km") or 0) if cfg.get("_geo") else 0.0
    for d in raw:
        d.title = re.sub(r"\s+", " ", d.title).strip()
        if not d.title:
            continue
        if radius and d.distance_km is not None and d.distance_km > radius + 5:
            dropped["hors zone"] = dropped.get("hors zone", 0) + 1
            continue

        ok, why = is_relevant(d.title, d.description, d.price, cfg)
        if not ok:
            dropped[why.split(" (")[0]] = dropped.get(why.split(" (")[0], 0) + 1
            continue

        # budget tout compris
        if d.shipping == 0 and cfg["shipping_estimate"]:
            d.shipping = float(cfg["shipping_estimate"])
        if d.total > cfg["budget_max"]:
            dropped["au-dessus du budget"] = dropped.get("au-dessus du budget", 0) + 1
            continue

        d.games = detect_games(d.title + " " + d.description)
        d.controllers = detect_controllers(d.title + " " + d.description)
        d.model = detect_model(d.title + " " + d.description)

        strict = d.source in cfg.get("games_strict_sources", ["leboncoin", "ebay"])
        if cfg["require_games"] and strict and d.games < cfg["min_games"]:
            dropped["sans jeux"] = dropped.get("sans jeux", 0) + 1
            continue
        if cfg["require_controller"] and d.controllers < 2:
            dropped["sans 2e manette"] = dropped.get("sans 2e manette", 0) + 1
            continue

        compute_score(d, cfg)
        if d.score < cfg["min_score"]:
            dropped["score trop bas"] = dropped.get("score trop bas", 0) + 1
            continue
        out.append(d)

    # dédoublonnage (même uid, mêmes titres très proches)
    uniq: dict[str, Deal] = {}
    for d in out:
        sig = (d.source, re.sub(r"[^a-z0-9]", "", norm(d.title))[:60], int(d.price))
        k = f"{d.source}:{d.uid}" if d.uid else str(hash(sig))
        if k not in uniq:
            uniq[k] = d
    out = sorted(uniq.values(), key=lambda x: (-x.score, x.total))

    if dropped:
        print("  Filtré : " + ", ".join(f"{k} ({v})" for k, v in sorted(dropped.items(), key=lambda x: -x[1])))
    return out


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


def color_enabled() -> bool:
    return sys.stdout.isatty() and os.getenv("NO_COLOR") is None


def paint(s: str, c: str) -> str:
    return f"{COLORS[c]}{s}{COLORS['reset']}" if color_enabled() else s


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


def print_table(deals: list[Deal], cfg: dict[str, Any]) -> None:
    if not deals:
        hidden = cfg.get("_hidden", 0)
        if hidden:
            print(f"\n  Rien de nouveau ({hidden} annonce(s) déjà vue(s)). Utilise --all pour les revoir.\n")
        else:
            print("\n  Aucune annonce ne passe les filtres. Essaie --no-games, --min-price 120 ou --max-price 700.\n")
        return
    print()
    head = f"{'':4} {'TOTAL':>8} {'PRIX':>8} {'JEUX':>4} {'MOD':<7} {'SRC':<10} TITRE"
    print(paint(head, "bold"))
    print(paint("-" * 110, "gray"))
    for d in deals:
        mod = d.model or "-"
        src = d.source[:9]
        title = truncate(d.title, 58)
        line = (
            f"{label(d.score)} {d.total:>7.0f}€ {d.price:>7.0f}€ {d.games:>4} "
            f"{mod:<7} {src:<10} {title}"
        )
        print(line)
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
    print(
        f"  {len(deals)} annonce(s)  ·  budget {cfg['budget_max']:.0f}€ tout compris"
        f"  ·  jeux {'inclus obligatoires' if cfg['require_games'] else 'non requis'}"
    )
    print()
    sys.stdout.flush()


# =============================================================================
#  CSV : dédoublonnage + vérification des liens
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
# Annonce en ligne mais dont le prix est passé au-dessus du budget : ce n'est plus
# une affaire. Ligne retirée tout de suite (ce statut ne reste jamais dans le CSV).
ST_OVER = "hors budget"

# Une annonce renvoyée par une recherche de cette passe est en ligne : inutile
# d'ouvrir sa page pour le savoir (et c'est une requête de moins vers le site).
SEEN_IN_SEARCH = "vu en recherche"

# Champs rafraîchis quand une annonce déjà présente réapparaît (prix qui baisse...).
# `vu_le` n'en fait pas partie : c'est la date de première apparition.
REFRESH_FIELDS = (
    "score", "prix", "livraison", "total", "jeux", "modele", "titre", "ville", "distance_km", "vendeur",
)


def canon_url(url: str) -> str:
    """URL réduite à l'hôte + chemin de l'annonce, sans paramètres de suivi.

    Les URLs des trois sites traînent des paramètres qui changent à chaque
    requête (`itmmeta`, `_skw`, `utm_*`, ancre...).
    """
    u = re.sub(r"\s+", "", url or "").split("#", 1)[0]
    if not u:
        return ""
    m = re.match(r"^(?P<host>[a-z][a-z0-9+.-]*://[^/?#]+)(?P<path>[^?#]*)", u, re.I)
    if not m:
        return u.lower().rstrip("/")
    host, path = m.group("host").lower(), m.group("path")

    m = re.search(r"/ad/([^/]+)/(\d+)", path)
    if m:
        return f"{host}/ad/{m.group(1)}/{m.group(2)}"
    m = re.search(r"/items/(\d+)", path)
    if m:
        return f"{host}/items/{m.group(1)}"
    m = re.search(r"/itm/(?:[^/]+/)?(\d+)", path)
    if m:
        return f"{host}/itm/{m.group(1)}"
    return (host + (path.rstrip("/") or "/")).lower()


KNOWN_HOSTS = ("leboncoin.fr", "vinted.fr", "ebay.fr")


def clean_url(url: str) -> str:
    """URL à écrire dans le CSV : l'annonce seule, sans paramètres de suivi.

    `https://www.ebay.fr/itm/800196929641?...itmmeta=...&hash=...` devient
    `https://www.ebay.fr/itm/800196929641` (et reste valide dans un navigateur).
    """
    cu = canon_url(url)
    if not cu:
        return ""
    host = re.sub(r"^https?://", "", cu).split("/", 1)[0].lower()
    if any(h in host for h in KNOWN_HOSTS) and re.search(r"/(ad|items|itm)/", cu):
        return cu
    return (url or "").strip()


LISTING_ID_RES = (
    ("leboncoin", re.compile(r"leboncoin\.fr/(?:ad/[^/?#]+/|vi/)(\d+)", re.I)),
    ("vinted", re.compile(r"vinted\.[a-z.]+/items/(\d+)", re.I)),
    ("ebay", re.compile(r"ebay\.[a-z.]+/itm/(?:[^/?#]+/)?(\d+)", re.I)),
)


def listing_key(url: str) -> str:
    """Identifiant stable d'une annonce : `leboncoin:3308164639`, `vinted:10780406658`...

    C'est la clé de dédoublonnage n°1 : elle ne dépend ni des paramètres de suivi,
    ni de la catégorie Leboncoin dans le chemin, ni du sous-domaine.
    """
    u = re.sub(r"\s+", "", url or "")
    for site, rx in LISTING_ID_RES:
        m = rx.search(u)
        if m:
            return f"{site}:{m.group(1)}"
    return canon_url(u)


def _norm_title(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", norm(s)).strip()


def content_keys(row: dict[str, str]) -> list[str]:
    """Clés n°2 : la même annonce republiée sous un nouvel identifiant.

    - même source + même vendeur + même titre + même prix : fiable, le vendeur
      est enregistré pour toutes les annonces récupérées par cette version ;
    - même source + même ville + même titre + même prix : pour les anciennes
      lignes sans vendeur. Le titre doit alors être assez précis, sinon
      « ps5 550 € » fusionnerait des annonces différentes.
    """
    title = _norm_title(row.get("titre") or "")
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


def mark_live(row: dict[str, str], now: str) -> None:
    """L'annonce vient d'apparaître dans une recherche : elle est en ligne."""
    row["statut"] = ST_OK
    row["motif"] = SEEN_IN_SEARCH
    row["verifie_le"] = now
    row["echecs"] = "0"
    row["en_ligne_le"] = now


def _ts(value: str | None) -> float:
    try:
        return datetime.fromisoformat(value or "").timestamp()
    except (TypeError, ValueError):
        return 0.0


def last_online(row: dict[str, str]) -> float:
    """Dernière fois que l'annonce a été vue en ligne (recherche ou vérification).

    Les lignes écrites avant la colonne `en_ligne_le` retombent sur `vu_le`.
    """
    return _ts(row.get("en_ligne_le")) or _ts(row.get("vu_le"))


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
    """Lit le CSV (créé par une version précédente ou non : ancien schéma toléré)."""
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
    """Écrit le CSV en une fois (fichier temporaire + remplacement atomique)."""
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
        print(
            f"  [!] CSV non écrit ({e}) — le fichier est peut-être ouvert dans Excel.",
            file=sys.stderr,
        )
        try:
            tmp.unlink()
        except Exception:
            pass
        return False


def _int(v: Any) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


# Quand deux lignes désignent la même annonce, on garde le lien le plus « vivant ».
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
    """Fusionne les lignes du CSV et les annonces de cette passe, sans doublon.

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
        if target is not None:
            _absorb(target, row)
            remember(target)
            stats["doublons"] += 1
            continue
        rows.append(row)
        remember(row)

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
            # deux annonces en ligne pour le même objet : on garde le lien actuel
            stats["doublons"] += 1
        else:
            # republiée sous un nouvel identifiant : l'ancien lien est mort, le nouveau marche
            target["url"] = new["url"]
            stats["republies"] += 1
        mark_live(target, now)
        remember(target)
    return rows, stats


# -- Vérification des liens ---------------------------------------------------
VERIFY_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.5",
    "Upgrade-Insecure-Requests": "1",
}

DEAD_STATUS = {404, 410, 451}
BLOCKED_STATUS = {401, 403, 407, 429, 511}
NET_ERRORS_MAX = 3  # erreurs réseau d'affilée sur une source -> on arrête de la vérifier

# Titres de page = annonce retirée (LBC renvoie « Annonce introuvable », Vinted 404).
DEAD_TITLE_RE = re.compile(
    r"(annonce introuvable|annonce (est )?(désormais |desormais )?(indisponible|"
    r"n['’]?est plus disponible)|annonce (a été|a ete) supprimée?|"
    r"page introuvable|page not found|404 not found|"
    r"listing was ended|this listing has ended|this item is no longer available|"
    r"(article|objet) n['’]?est plus disponible)"
)

# Marqueurs dans le corps : uniquement pour eBay/Vinted, où ils sont fiables
# (les pages Leboncoin embarquent le texte « Annonce introuvable » même valides).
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
# États sans retour possible. « En pause » ou « désactivée » (modération) peuvent
# revenir : ceux-là attendent une 2e confirmation.
LBC_FINAL_STATES = {"expired", "deleted"}

# Une annonce Vinted vendue renvoie toujours HTTP 200 avec une page normale :
# seul l'état embarqué dans la page le dit (`"is_closed":true,"item_id":"…"`),
# à ~1,2-1,6 Mo du début. On lit donc la page jusqu'à ce marqueur.
VINTED_READ_MAX = 4_000_000


def _vinted_flag(name: str, item_id: str) -> re.Pattern[bytes]:
    return re.compile(name.encode() + rb'\W{1,6}(true|false)\W{1,6}item_id\W{1,6}' + item_id.encode() + rb'(?!\d)')


def _page_title(head: str) -> str:
    m = re.search(r"<title[^>]*>(.*?)</title>", head or "", re.S | re.I)
    return norm(m.group(1)) if m else ""


def _retry_after(r: Any) -> float:
    try:
        ra = (r.headers.get("retry-after") or "").strip()
    except Exception:
        return 0.0
    return min(float(ra), 120.0) if ra.isdigit() else 0.0


@dataclass
class Verdict:
    status: str             # ok / mort / incertain
    motif: str = ""
    blocked: bool = False   # refus anti-bot / limite de débit : ne dit rien de l'annonce
    network: bool = False   # erreur réseau : ne dit rien de l'annonce non plus
    expired: bool = False   # cookie de session périmé (Vinted /session-refresh) : à rejouer sans cookies
    code: int = 0
    retry_after: float = 0.0
    final: bool = False     # « mort » sans appel (410, vendue) : retirée sans attendre de 2e verdict
    price: float = 0.0      # prix actuel lu sur l'annonce (0 = inconnu)


def _classify_link(source: str, code: int, title: str, body: str) -> tuple[str, str, bool]:
    """Traduit une réponse HTTP en statut : ok / mort / incertain (+ blocage ?)."""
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
        if not title:
            return ST_UNKNOWN, "page illisible", False
        return ST_OK, "", False
    return ST_UNKNOWN, f"HTTP {code}", False


class LinkChecker:
    """Vérifie les annonces d'une source.

    - réutilise l'identité persistée du scraper (profil d'empreinte + cookies, dont
      `datadome`) : un visiteur connu qui revient voir une annonce, pas une session
      neuve à chaque lien (c'est ce qui faisait répondre 403 à Leboncoin) ;
    - Leboncoin : API interne de l'annonce (JSON ~5 Ko, avec son état) ;
      Vinted : page de l'annonce, lue jusqu'au marqueur « vendu » ;
      eBay / autres : début de la page (titre + bandeau « annonce terminée ») ;
    - rythme propre à la source, ralenti à chaque refus ; sur 403/429 : attente
      (Retry-After ou 15 s, 30 s...) puis nouvel essai, avec nouvelle identité si
      c'est un refus anti-bot (pas pour une simple limite de débit 429).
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
        verdict = Verdict(ST_UNKNOWN)
        attempt = 0
        renewed = False
        while True:
            wait = self.next_at - time.time()
            if wait > 0:
                time.sleep(wait)
            verdict = self._probe(url)
            self.next_at = time.time() + random.uniform(float(lo), float(hi)) * self.slow
            if verdict.expired:
                if not renewed:
                    # cookie de session périmé : on rejoue tout de suite en visiteur anonyme
                    renewed = True
                    self._drop_cookies()
                    continue
                verdict.blocked = True  # même sans cookies : traité comme un refus
            if not verdict.blocked or attempt >= retries:
                break
            attempt += 1
            self.slow = min(self.slow * 2, 8.0)
            pause = verdict.retry_after or base * 2 ** (attempt - 1) + random.uniform(0, base / 2)
            print(paint(
                f"     {self.source} : {verdict.motif} -> pause {pause:.0f}s puis nouvel essai"
                f" ({attempt}/{retries})",
                "dim",
            ))
            time.sleep(pause)
            if verdict.code != 429:
                # refus anti-bot : l'identité est grillée, on en change (comme le scraper)
                self.client.rotate()
                if self.source == "leboncoin":
                    self.store.src("leboncoin").pop("device_id", None)
                self.headers = self._headers()
        return verdict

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
        return self._probe_page(url)

    def _probe_lbc(self, list_id: str) -> Verdict:
        try:
            r = self.client.session.request(
                "GET", LBC_AD_API.format(id=list_id), headers=self.headers, timeout=self.cfg["timeout"]
            )
        except Exception as e:
            return Verdict(ST_UNKNOWN, f"réseau ({e.__class__.__name__})", network=True)
        code = int(getattr(r, "status_code", 0) or 0)
        if code in DEAD_STATUS:
            # 410 Gone = annonce supprimée : l'API ne le renvoie pas pour un refus (403)
            return Verdict(ST_DEAD, f"HTTP {code}", code=code, final=(code == 410))
        if code in BLOCKED_STATUS or Client._is_challenge(r):
            return Verdict(ST_UNKNOWN, f"HTTP {code} (accès refusé)", blocked=True, code=code,
                           retry_after=_retry_after(r))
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

    def _probe_page(self, url: str) -> Verdict:
        try:
            r = self.client.session.request(
                "GET", url, headers=self.headers, timeout=self.cfg["timeout"],
                allow_redirects=True, stream=True,
            )
        except Exception as e:
            return Verdict(ST_UNKNOWN, f"réseau ({e.__class__.__name__})", network=True)
        try:
            code = int(getattr(r, "status_code", 0) or 0)
            final_url = str(getattr(r, "url", "") or url)
            item = re.search(r"/items/(\d+)", url) if self.source == "vinted" else None
            closed_rx = _vinted_flag("is_closed", item.group(1)) if item else None
            reserved_rx = _vinted_flag("is_reserved", item.group(1)) if item else None
            limit = VINTED_READ_MAX if item else 200_000
            body = b""
            closed = reserved = None
            if code < 400:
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
                            # vendue : inutile de lire la suite ; sinon on va jusqu'à l'état « réservé »
                            if closed or (closed is not None and reserved is not None):
                                break
                        if len(body) >= limit:
                            break
                except Exception:
                    pass
            final_low = final_url.lower()
            if any(marker in final_low for marker in CHALLENGE_MARKERS):
                # eBay redirige vers /splashui/challenge en répondant 200 : la page
                # est un mur anti-bot, pas une annonce.
                return Verdict(ST_UNKNOWN, "challenge anti-bot (redirection)", blocked=True, code=code)
            if listing_key(final_url) != listing_key(url):
                lid = listing_key(url).split(":", 1)[-1]
                if "session-refresh" in final_low or (lid.isdigit() and lid in unquote(final_url)):
                    # Vinted, cookie `access_token_web` expiré : 307 vers
                    # /session-refresh?ref_url=/items/<id>, y compris pour une annonce
                    # en ligne. C'est la session qui est périmée, pas l'annonce.
                    return Verdict(ST_UNKNOWN, "session expirée (redirection)", expired=True, code=code)
            head = body[:200_000].decode("utf-8", "replace")
            status, why, blocked = _classify_link(self.source, code, _page_title(head), head.lower())
            verdict = Verdict(status, why, blocked=blocked, code=code,
                              retry_after=_retry_after(r) if blocked else 0.0)
            if status == ST_DEAD and item and code in DEAD_STATUS:
                verdict.final = True  # Vinted : 404 = annonce supprimée (un refus répond 403/429)
            if status != ST_OK:
                return verdict
            if self.source == "ebay" and "/itm/" not in final_low:
                return Verdict(ST_UNKNOWN, "redirection hors de l'annonce", blocked=True, code=code)
            if self.source in ("leboncoin", "vinted") and listing_key(final_url) != listing_key(url):
                return Verdict(ST_DEAD, "redirige vers une autre page", code=code)
            if item:
                if closed:
                    return Verdict(ST_DEAD, "vendu", code=code, final=True)
                if closed is None:
                    return Verdict(ST_OK, "page en ligne (état vendu non trouvé)", code=code)
                if reserved:
                    return Verdict(ST_OK, "réservé", code=code)
            return verdict
        finally:
            try:
                r.close()
            except Exception:
                pass


def _confirmations(cfg: dict[str, Any]) -> int:
    return max(1, int(cfg.get("verify_confirmations") or 1))


def _apply_price(row: dict[str, str], price: float, cfg: dict[str, Any]) -> None:
    """Prix relu sur l'annonce : mis à jour dans la ligne. S'il a augmenté au point de
    dépasser le budget, l'annonce n'est plus une affaire -> statut « hors budget »."""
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
        if v.final:
            n = max(n, _confirmations(cfg))  # sans appel : retirée dès ce verdict
        row["echecs"] = str(n)
    elif v.status == ST_OK:
        row["echecs"] = "0"
        row["en_ligne_le"] = when
        if v.price > 0:
            _apply_price(row, v.price, cfg)
    # incertain : on garde le compteur, un 5xx n'annule pas un « mort » déjà vu


def verify_rows(
    rows: list[dict[str, str]], cfg: dict[str, Any], store: StateStore | None = None
) -> dict[str, int]:
    """Vérifie les liens qui en ont besoin (statut / motif / verifie_le / echecs).

    Seul un verdict franc modifie une ligne. Un refus anti-bot ou une erreur
    réseau ne dit rien de l'annonce : la ligne garde son statut précédent et
    sera retentée à la passe suivante (ou après la pause de la source).
    """
    stats = {ST_OK: 0, ST_DEAD: 0, ST_UNKNOWN: 0, "non_testes": 0, "reportes": 0, "interrompu": 0}
    store = store or StateStore(cfg["session_file"])
    ttl_default = max(0.0, float(cfg.get("verify_ttl_hours") or 0)) * 3600.0
    ttl_by_source = {
        src: max(0.0, float(h or 0)) * 3600.0
        for src, h in (cfg.get("verify_ttl_hours_by_source") or {}).items()
    }
    retry = max(0.0, float(cfg.get("verify_retry_hours") or 0)) * 3600.0
    dead_retry = max(0.0, float(cfg.get("verify_dead_retry_minutes") or 0)) * 60.0
    force = bool(cfg.get("_verify_all"))
    cap = 0 if force else int(cfg.get("verify_max") or 0)
    now = time.time()

    pending: list[tuple[int, float, dict[str, str]]] = []
    for row in rows:
        if not canon_url(row.get("url") or ""):
            continue
        last = _ts(row.get("verifie_le"))
        age = now - last if last else None
        statut = row.get("statut")
        ttl = ttl_by_source.get(row.get("source") or "", ttl_default)
        if not force and age is not None:
            if statut == ST_OK and ttl and age < ttl:
                continue
            if statut == ST_UNKNOWN and retry and age < retry:
                continue
            # un lien "mort" est recontrôlé assez vite : c'est la 2e passe qui confirme
            if statut == ST_DEAD and dead_retry and age < dead_retry:
                continue
        # 1) confirmer les "morts" (ils disparaissent du CSV), 2) les jamais vérifiés, 3) le reste
        priority = 0 if statut == ST_DEAD else (1 if not last else 2)
        pending.append((priority, last, row))

    # Sources à laisser tranquilles : bloquées au scraping (cooldown) ou qui ont
    # refusé la vérification récemment. Insister ne ferait qu'aggraver le score de l'IP.
    if pending and not force and not cfg.get("_ignore_cooldown"):
        paused: dict[str, float] = {}
        for src in sorted({p[2].get("source") or "?" for p in pending}):
            left = max(
                store.cooldown_left(src),
                float(store.src(src).get("verify_pause_until") or 0) - now,
            )
            if left > 0:
                paused[src] = left
        for src, left in paused.items():
            n = sum(1 for p in pending if (p[2].get("source") or "?") == src)
            stats["non_testes"] += n
            print(paint(
                f"     {src} : vérification en pause encore {left / 60:.0f} min après un refus"
                f" ({n} lien(s) non testé(s), --verify-all pour forcer)",
                "dim",
            ))
        pending = [p for p in pending if (p[2].get("source") or "?") not in paused]

    pending.sort(key=lambda item: (item[0], item[1]))
    # Alterner les sources (à priorité égale) : pendant qu'une source attend son
    # tour (rythme, limite de débit), on vérifie les liens d'une autre.
    turn: dict[str, int] = {}
    ranked = []
    for prio, last, row in pending:
        src = row.get("source") or "?"
        turn[f"{prio}|{src}"] = n = turn.get(f"{prio}|{src}", -1) + 1
        ranked.append((prio, n, last, row))
    ranked.sort(key=lambda item: (item[0], item[1], item[2]))
    pending = [(prio, last, row) for prio, _, last, row in ranked]
    total = len(pending)
    if cap:
        pending = pending[:cap]
    stats["reportes"] = total - len(pending)
    if not pending:
        return stats

    suffix = f" ({len(pending)} cette passe, {stats['reportes']} à la suivante)" if stats["reportes"] else ""
    print(f"  Vérification de {len(pending)} lien(s){suffix}…")
    retries = max(0, int(cfg.get("verify_retries", 2)))
    checkers: dict[str, LinkChecker] = {}
    stopped: set[str] = set()
    net_errors: dict[str, int] = {}
    shown = 0
    try:
        for _, __, row in pending:
            source = row.get("source") or "?"
            if source in stopped:
                stats["non_testes"] += 1
                continue
            checker = checkers.get(source)
            if checker is None:
                checker = checkers[source] = LinkChecker(source, cfg, store)
            verdict = checker.check(row["url"])

            if verdict.blocked:
                # refusé malgré les nouveaux essais : on ne conclut rien, on laisse la source tranquille
                pause = retry or 3600.0
                store.src(source)["verify_pause_until"] = time.time() + pause
                stopped.add(source)
                stats["non_testes"] += 1
                print(paint(
                    f"     {source} : {verdict.motif} malgré {retries} nouvel(s) essai(s) -> vérification"
                    f" de {source} en pause {pause / 3600:.1f} h (lignes inchangées)",
                    "dim",
                ))
                continue
            if verdict.network:
                n = net_errors[source] = net_errors.get(source, 0) + 1
                stats["non_testes"] += 1
                if n >= NET_ERRORS_MAX:
                    stopped.add(source)
                    print(paint(
                        f"     {source} : {n} erreurs réseau d'affilée ({verdict.motif}) -> vérification"
                        " arrêtée pour cette passe (lignes inchangées)",
                        "dim",
                    ))
                continue
            net_errors[source] = 0

            _apply_verdict(row, verdict, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), cfg)
            stats[verdict.status] += 1
            if row["statut"] != ST_OK and shown < 12:
                shown += 1
                print(paint(
                    f"     [{row['statut']}] {truncate(row.get('titre') or row['url'], 60)} — {row['motif']}",
                    "dim",
                ))
    except KeyboardInterrupt:
        stats["interrompu"] = 1
        print("\n  Vérification interrompue : les résultats déjà obtenus sont enregistrés.")
    finally:
        for checker in checkers.values():
            checker.close()
        store.save()
    return stats


def update_csv(
    path: Path,
    deals: list[Deal],
    cfg: dict[str, Any],
    store: StateStore | None = None,
    live: set[str] | None = None,
) -> None:
    """Met à jour le CSV en place.

    1. relit le CSV et le fusionne avec les annonces de la passe, sans doublon ;
    2. marque « ok » les annonces vues dans les recherches de la passe (`live`) ;
    3. vérifie les autres liens (page / API de l'annonce) ;
    4. retire les liens confirmés morts, puis réécrit le fichier d'un coup.
    """
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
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
    stale_days = max(0.0, float(cfg.get("stale_days") or 0))
    if rows and cfg.get("verify_links", True):
        vstats = verify_rows(rows, cfg, store)
        interrupted = bool(vstats["interrompu"])
        confirmations = _confirmations(cfg)
        oldest = time.time() - stale_days * 86400 if stale_days else 0.0
        keep: list[dict[str, str]] = []
        for row in rows:
            st = row.get("statut")
            if st == ST_OVER:
                removed[ST_OVER] += 1
                continue
            if st == ST_DEAD and _int(row.get("echecs")) >= confirmations:
                removed["mort"] += 1
                continue
            # Plus vue en ligne depuis `stale_days` et impossible à confirmer depuis
            # (source qui refuse la vérification, page illisible...) : c'est fini.
            # Une ligne « ok » ou jamais vérifiée n'est pas concernée : elle sera
            # d'abord revérifiée.
            if oldest and st in (ST_DEAD, ST_UNKNOWN) and 0 < last_online(row) < oldest:
                removed["perime"] += 1
                continue
            if st == ST_DEAD:
                pending_dead += 1
            keep.append(row)
        rows = keep

        parts = []
        if seen_live:
            parts.append(f"{seen_live} en ligne d'après la recherche")
        checked = vstats[ST_OK] + vstats[ST_DEAD] + vstats[ST_UNKNOWN]
        if checked:
            sub = [f"{vstats[ST_OK]} ok"]
            if vstats[ST_DEAD]:
                sub.append(f"{vstats[ST_DEAD]} mort(s)")
            if vstats[ST_UNKNOWN]:
                sub.append(f"{vstats[ST_UNKNOWN]} incertain(s)")
            parts.append("vérifiés : " + ", ".join(sub))
        if vstats["non_testes"]:
            parts.append(f"{vstats['non_testes']} non testé(s) (refus/réseau)")
        if vstats["reportes"]:
            parts.append(f"{vstats['reportes']} à la passe suivante")
        if parts:
            print("  Liens : " + " · ".join(parts))

    if not rows and not path.exists():
        if interrupted:
            raise KeyboardInterrupt
        return
    if save_csv_rows(path, rows):
        msg = f"  CSV {path.name} : {len(rows)} ligne(s)"
        extra = []
        if stats["nouveaux"]:
            extra.append(f"+{stats['nouveaux']} nouvelle(s)")
        if stats["mis_a_jour"]:
            extra.append(f"{stats['mis_a_jour']} mise(s) à jour")
        if stats["republies"]:
            extra.append(f"{stats['republies']} republiée(s) (lien remplacé)")
        if stats["doublons"]:
            extra.append(f"{stats['doublons']} doublon(s) fusionné(s)")
        if removed["mort"]:
            extra.append(f"{removed['mort']} morte(s)/vendue(s) retirée(s)")
        if removed[ST_OVER]:
            extra.append(f"{removed[ST_OVER]} retirée(s) car le prix dépasse maintenant le budget")
        if removed["perime"]:
            extra.append(f"{removed['perime']} retirée(s) car plus vue(s) en ligne depuis {stale_days:g} j")
        if pending_dead:
            extra.append(f"{pending_dead} mort(s) à confirmer")
        print(msg + (" — " + ", ".join(extra) if extra else ""))

        counts: dict[str, int] = {}
        for row in rows:
            st = row.get("statut") or "non vérifié"
            counts[st] = counts.get(st, 0) + 1
        order = [ST_OK, ST_DEAD, ST_UNKNOWN, "non vérifié"]
        print("  Statuts : " + ", ".join(f"{counts[k]} {k}" for k in order if counts.get(k)))
        if pending_dead:
            print(
                f"  Les liens « mort » sont revérifiés après {cfg.get('verify_dead_retry_minutes', 30)} min"
                " et retirés s'ils le sont toujours."
            )
    if interrupted:
        raise KeyboardInterrupt


def notify_discord(webhook: str, deals: list[Deal], cfg: dict[str, Any]) -> None:
    if not webhook:
        return
    for d in deals[:10]:
        payload = {
            "embeds": [
                {
                    "title": truncate(d.title, 240),
                    "url": d.url,
                    "color": 0x2ECC71 if d.score >= 82 else 0xF1C40F,
                    "fields": [
                        {"name": "Prix total", "value": f"{d.total:.0f} €", "inline": True},
                        {"name": "Jeux", "value": str(d.games), "inline": True},
                        {"name": "Score", "value": f"{d.score:.0f}/100", "inline": True},
                        {"name": "Source", "value": d.source, "inline": True},
                        {"name": "Modèle", "value": d.model or "?", "inline": True},
                    ],
                    "footer": {"text": where(d)[:60]},
                }
            ]
        }
        try:
            _requests.post(webhook, json=payload, timeout=15) if _requests else None
        except Exception as e:
            print(f"  [!] Discord: {e}", file=sys.stderr)


def run_once(cfg: dict[str, Any], show_all: bool) -> list[Deal]:
    state = Path(cfg["state_file"])
    seen = load_seen(state)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    store = StateStore(cfg["session_file"])
    if "_geo" not in cfg:  # une fois par lancement (en --watch : pas à chaque passe)
        geo = cfg["_geo"] = resolve_location(cfg, store)
        if geo:
            others = [s for s in ("vinted", "ebay") if cfg["sources"].get(s)]
            print(
                f"→ Zone : {geo['label']}, {float(cfg.get('radius_km') or 0) or 1:g} km autour — Leboncoin"
                + (" (Vinted/eBay : toute la France, envoi postal)" if others else "")
            )
    fetchers = [
        ("leboncoin", "Leboncoin", fetch_leboncoin),
        ("vinted", "Vinted", fetch_vinted),
        ("ebay", "eBay", fetch_ebay),
    ]
    raw: list[Deal] = []
    for name, shown, fetch in shuffled(fetchers):  # pas toujours le même ordre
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
    # Tout ce que les recherches viennent de renvoyer est en ligne, filtré ou non :
    # ces lignes du CSV sont « vérifiées » sans ouvrir leur page.
    live = {k for k in (listing_key(d.url) for d in raw if d.url) if k}
    deals = filter_deals(raw, cfg)
    cfg["_all_deals"] = list(deals)

    hidden = 0
    if not show_all:
        fresh = []
        for d in deals:
            if d.key() not in seen:
                seen[d.key()] = now
                fresh.append(d)
        hidden = len(deals) - len(fresh)
        deals = fresh
        if hidden:
            print(f"  {hidden} annonce(s) déjà vue(s) masquée(s)  (--all pour tout afficher)")
    else:
        for d in deals:
            seen.setdefault(d.key(), now)

    for d in deals:
        d.found_at = now

    save_seen(state, seen)
    cfg["_hidden"] = hidden
    # Le CSV reçoit toutes les annonces de la passe, pas seulement les nouvelles du
    # terminal : les déjà vues y sont rafraîchies (prix, statut) au lieu d'être ignorées,
    # et une annonce absente du CSV (fichier supprimé, faux « mort ») y revient.
    update_csv(Path(cfg["csv_file"]), cfg["_all_deals"], cfg, store, live=live)
    if deals:
        notify_discord(cfg["discord_webhook"], deals, cfg)
    return deals


def build_config(args: argparse.Namespace) -> dict[str, Any]:
    cfg = json.loads(json.dumps(CONFIG))  # copie profonde
    if args.max_price is not None:
        cfg["budget_max"] = float(args.max_price)
    if args.min_price is not None:
        cfg["min_price"] = float(args.min_price)
    if args.no_games:
        cfg["require_games"] = False
    if args.require_games:
        cfg["require_games"] = True
    if args.two_controllers:
        cfg["require_controller"] = True
    if args.min_score is not None:
        cfg["min_score"] = args.min_score
    if args.pages is not None:
        cfg["lbc_pages"] = args.pages
        cfg["vinted_pages"] = args.pages
        cfg["ebay_pages"] = args.pages
    if args.department:
        cfg["lbc_department"] = args.department
    if args.location is not None:
        cfg["location"] = args.location
        cfg["location_coords"] = None  # la ville donnée en ligne de commande l'emporte
    if args.radius is not None:
        cfg["radius_km"] = args.radius
    if args.discord:
        cfg["discord_webhook"] = args.discord
    if args.csv:
        cfg["csv_file"] = args.csv
    if args.json_out:
        cfg["_json_out"] = args.json_out
    if args.proxy:
        cfg["proxy"] = args.proxy
    if args.ignore_cooldown:
        cfg["_ignore_cooldown"] = True
    if args.no_verify:
        cfg["verify_links"] = False
    if args.verify_all:
        cfg["_verify_all"] = True
    if args.verify_max is not None:
        cfg["verify_max"] = args.verify_max
    if args.sources:
        wanted = {s.strip().lower() for s in args.sources.split(",") if s.strip()}
        for k in cfg["sources"]:
            cfg["sources"][k] = k in wanted
        unknown = wanted - set(cfg["sources"])
        if unknown:
            print(f"  [!] Source(s) inconnue(s): {', '.join(sorted(unknown))}", file=sys.stderr)
    return cfg


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            # line_buffering : redirigée vers un fichier (> log.txt, tâche planifiée),
            # la sortie serait sinon retenue par blocs de 8 Ko et resterait vide
            # pendant toute une vérification (et perdue si le processus est tué).
            sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
            sys.stderr.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        except Exception:
            pass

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
    p.add_argument("--discord", help="webhook Discord pour les alertes")
    p.add_argument("--csv", help="fichier CSV de sortie")
    p.add_argument("--json", dest="json_out", help="export JSON de cette passe")
    p.add_argument("--all", action="store_true", help="afficher aussi les annonces déjà vues")
    p.add_argument("--watch", type=int, metavar="SEC", help="boucle toutes les N secondes")
    p.add_argument("--proxy", help="proxy HTTP(S)/SOCKS, ex: http://user:pass@hote:port (ou env PS5_PROXY)")
    p.add_argument("--ignore-cooldown", action="store_true",
                   help="interroger aussi les sources mises en pause après un blocage (déconseillé)")
    p.add_argument("--no-verify", action="store_true",
                   help="ne pas vérifier les liens du CSV (écriture plus rapide)")
    p.add_argument("--verify-all", action="store_true",
                   help="revérifier tous les liens du CSV, même ceux vus récemment (lent)")
    p.add_argument("--verify-max", type=int, metavar="N",
                   help="nombre max de liens vérifiés par passe (0 = illimité)")
    p.add_argument("--verify-only", action="store_true",
                   help="ne pas scraper : dédoublonner et vérifier le CSV existant, puis sortir")
    args = p.parse_args(argv)

    cfg = build_config(args)
    # Un verrou pour tous les fichiers d'état (CSV, seen.json, session), posé à côté d'eux.
    lock = RunLock(Path(cfg["session_file"]).with_name("ps5_deal_finder.lock"))
    busy = (
        f"  [!] Une autre instance de ps5_deal_finder tourne déjà ({lock.holder()}) sur ces"
        " fichiers. Deux passes en même temps vérifieraient les mêmes liens et la dernière"
        " écraserait le CSV de l'autre : attends qu'elle finisse ou arrête-la."
    )

    if args.verify_only:
        csv_path = Path(cfg["csv_file"])
        if not csv_path.exists():
            print(f"  [!] {csv_path} n'existe pas encore : lance d'abord une passe normale.")
            return 1
        if not lock.acquire():
            print(busy, file=sys.stderr)
            return 1
        print(f"→ Nettoyage de {csv_path} (dédoublonnage + liens)")
        try:
            update_csv(csv_path, [], cfg, StateStore(cfg["session_file"]))
        except KeyboardInterrupt:
            print("Stop.")
            return 130
        finally:
            lock.release()
        return 0

    if args.watch:
        base = max(30, args.watch)
        jit = float(cfg.get("watch_jitter") or 0)
        print(f"Surveillance toutes les ~{base}s (±{jit:.0%}) — Ctrl+C pour arrêter.")
        try:
            while True:
                print(f"\n===== {datetime.now():%Y-%m-%d %H:%M:%S} =====")
                # Verrou pris passe par passe, pas pendant l'attente : un --verify-only
                # lancé à la main entre deux passes reste possible.
                if not lock.acquire():
                    print(f"  Passe sautée : une autre instance tourne ({lock.holder()}).")
                else:
                    try:
                        deals = run_once(cfg, show_all=False)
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
    else:
        if not lock.acquire():
            print(busy, file=sys.stderr)
            return 1
        try:
            deals = run_once(cfg, show_all=args.all)
        except KeyboardInterrupt:  # le CSV a déjà été enregistré avant de remonter jusqu'ici
            print("Stop.")
            return 130
        except LocationError as e:
            print(f"  [!] Localisation : {e}", file=sys.stderr)
            return 2
        finally:
            lock.release()
        print_table(deals, cfg)
        if args.json_out:
            export = cfg.get("_all_deals", deals)
            Path(args.json_out).write_text(
                json.dumps([d.__dict__ | {"total": d.total} for d in export], indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            print(f"  JSON écrit dans {args.json_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())