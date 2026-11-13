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

Avertissement : scraping = respecter les CGU de chaque site, rester à faible
débit (le script temporise entre les requêtes) et n'utiliser les données que
pour un usage personnel.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import random
import re
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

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

    # ---------- Sources ----------
    "sources": {
        "leboncoin": True,
        "vinted": True,
        "ebay": True,
    },

    # ---------- Leboncoin ----------
    "lbc_categories": ["43"],   # 43 = Electronique > Consoles, 84 = Jeux video, "0" = toutes
    "lbc_department": None,     # ex: "75", "69", "33" ... None = toute la France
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
    "timeout": 30,
    "state_file": "seen.json",    # mémoire des annonces déjà vues
    "csv_file": "ps5_deals.csv",  # export cumulatif
    "discord_webhook": os.getenv("DISCORD_WEBHOOK", ""),  # optionnel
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
    r"g29|g920|g923|t150|t248|t300|simulateur|racing|casque|ecran|écran|moniteur|"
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
    r"\b(panne|pannes|hs|hors\s*service|en\s*l\s*etat|en\s*l\s*état|"
    r"ne\s*fonctionne\s*(pas|plus)|ne\s*s\s*allume\s*(pas|plus)|"
    r"pour\s*pieces|pour\s*pièces|pour\s*reparation|pour\s*réparation|"
    r"casse|cassée|casse|cassé|defectueu|défectueu|fissure|raye|rayée|"
    r"bloque|bloqué|brick|surchauffe|bruit\s*bizarre|"
    r"carte\s*m[eè]re|a\s*changer|à\s*changer|a\s*reparer|à\s*réparer|"
    r"ne\s*lit\s*plus|ecran\s*casse|écran\s*cassé)\b"
)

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
    print("Il faut installler les dépendances :  pip install -r requirements.txt")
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

    DESKTOP_PROFILES = [DEFAULT_CHROME, DEFAULT_EDGE, DEFAULT_SAFARI, DEFAULT_FIREFOX]
    MOBILE_PROFILES = [DEFAULT_CHROME_ANDROID, DEFAULT_SAFARI_IOS]
except Exception:  # pragma: no cover
    DESKTOP_PROFILES = ["chrome", "edge", "safari", "firefox"]
    MOBILE_PROFILES = ["chrome_android", "safari_ios"]


def new_session(impersonate=None):
    """Session HTTP avec empreinte navigateur (curl_cffi) ou session requests.

    Si `impersonate` est None, un profil desktop est tiré au hasard : c'est la
    "rotation" utile ici. Attention : curl_cffi ne rejoue pas de JS, il ne
    résout donc pas un challenge DataDome/captcha — il rend juste la requête
    indiscernable d'un vrai navigateur au niveau transport.
    """
    if _HAS_CURL:
        return _curl_requests.Session(impersonate=impersonate or random.choice(DESKTOP_PROFILES))
    return _requests.Session()


def rotate_session(session, mobile: bool = False):
    """Ferme la session et en ouvre une avec un autre profil d'empreinte."""
    try:
        session.close()
    except Exception:
        pass
    pool = MOBILE_PROFILES if mobile else DESKTOP_PROFILES
    return new_session(random.choice(pool))



def polite_sleep(lo: float | None = None, hi: float | None = None) -> None:
    a, b = CONFIG["request_delay"]
    time.sleep(random.uniform(a if lo is None else lo, b if hi is None else hi))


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

    @property
    def total(self) -> float:
        return round(self.price + self.shipping, 2)

    @property
    def price_per_game(self) -> float | None:
        if self.games <= 0:
            return None
        return round(self.total / (self.games + 1), 2)  # +1 = la console

    def key(self) -> str:
        return f"{self.source}:{self.uid}"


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
    t = norm(text)
    n = 0
    for m in re.finditer(r"(\d{1,2})\s*(?:jeux|games|jeu|game)\b", t):
        try:
            n = max(n, int(m.group(1)))
        except ValueError:
            pass
    if n == 0 and GAMES_RE.search(t):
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
        m = ACCESSORY_RE.search(t)
        if m:
            return False, f"accessoire/jeu ({m.group(0)})"
        # titre du genre "FC 25 PS5" ou "Elden Ring PS5" sans mot console
        if KNOWN_GAMES.search(t) and not GAMES_RE.search(t):
            return False, "jeu seul"
        # ni "console" ni indice de modèle + prix bas => jeu / accessoire / disque
        if not detect_model(t) and price < cfg.get("min_price_no_console_word", 260):
            return False, "titre sans 'console' et prix bas"

    if cfg["require_working"]:
        m = BROKEN_RE.search(t) or BROKEN_RE.search(d[:400])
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
LBC_APP_UA = "LBC;Android;14;SM-S918B;phone;0123456789ABCDEF;wifi;101.44.0"


def fetch_leboncoin(cfg: dict[str, Any]) -> list[Deal]:
    deals: list[Deal] = []
    session = new_session(random.choice(MOBILE_PROFILES))
    headers = {
        "User-Agent": LBC_APP_UA,
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-site",
    }
    for query in cfg["queries"]["leboncoin"]:
        for cat in cfg["lbc_categories"]:
            for page in range(1, cfg["lbc_pages"] + 1):
                payload: dict[str, Any] = {
                    "filters": {
                        "category": {"id": str(cat)},
                        "enums": {"ad_type": ["offer"]},
                        "keywords": {"text": query},
                        "ranges": {"price": {"min": int(cfg["min_price"]), "max": int(cfg["budget_max"])}},
                        "location": {},
                    },
                    "limit": 35,
                    "limit_alu": 0,
                    "offset": 35 * (page - 1),
                    "disable_total": True,
                    "extend": True,
                    "listing_source": "direct-search" if page == 1 else "pagination",
                    "sort_by": cfg["lbc_sort"] or "price",
                    "sort_order": "asc" if (cfg["lbc_sort"] or "price") == "price" else "desc",
                }
                if cfg["lbc_department"]:
                    payload["filters"]["location"] = {
                        "locations": [
                            {"locationType": "department", "department_id": str(cfg["lbc_department"])}
                        ]
                    }
                if cfg["lbc_owner"] in ("private", "pro"):
                    payload["owner_type"] = cfg["lbc_owner"]

                try:
                    r = session.post(
                        "https://api.leboncoin.fr/finder/search",
                        json=payload,
                        headers=headers,
                        timeout=cfg["timeout"],
                    )
                except Exception as e:
                    print(f"  [!] Leboncoin réseau: {e}", file=sys.stderr)
                    return deals

                # 403 DataDome : on rejoue avec une autre empreinte TLS/HTTP2
                tries = 0
                while r.status_code in (403, 429) and tries < 2:
                    tries += 1
                    print(f"  [!] Leboncoin {r.status_code} -> rotation d'empreinte ({tries}/2)", file=sys.stderr)
                    polite_sleep(1.5, 3.5)
                    session = rotate_session(session, mobile=True)
                    try:
                        r = session.post(
                            "https://api.leboncoin.fr/finder/search",
                            json=payload,
                            headers=headers,
                            timeout=cfg["timeout"],
                        )
                    except Exception as e:
                        print(f"  [!] Leboncoin réseau: {e}", file=sys.stderr)
                        return deals

                if r.status_code == 403:
                    print(
                        "  [!] Leboncoin 403 (DataDome) même après rotation : c'est l'IP qui est "
                        "scorée, pas l'empreinte. Change d'IP / attends, ou lance avec --sources vinted,ebay",
                        file=sys.stderr,
                    )
                    return deals
                if r.status_code != 200:
                    print(f"  [!] Leboncoin HTTP {r.status_code}", file=sys.stderr)
                    break

                ads = (r.json() or {}).get("ads") or []
                if not ads:
                    break
                for ad in ads:
                    price = (ad.get("price_cents") or 0) / 100.0
                    if not price:
                        p = ad.get("price") or []
                        price = float(p[0]) if p else 0.0
                    loc = ad.get("location") or {}
                    deals.append(
                        Deal(
                            source="leboncoin",
                            uid=str(ad.get("list_id")),
                            title=(ad.get("subject") or "").strip(),
                            price=price,
                            url=ad.get("url") or "",
                            location=" ".join(
                                x for x in [loc.get("city"), str(loc.get("zipcode") or "")] if x
                            ),
                            description=(ad.get("body") or "")[:1200],
                        )
                    )
                polite_sleep()
    try:
        session.close()
    except Exception:
        pass
    return deals


# =============================================================================
#  SOURCE : Vinted (API interne svc-catalogue)
# =============================================================================
def fetch_vinted(cfg: dict[str, Any]) -> list[Deal]:
    deals: list[Deal] = []
    base = cfg["vinted_domain"].rstrip("/")
    api = base.replace("https://www.", "https://api.")
    session = new_session()

    def bootstrap(sess):
        """Récupère cookies (access_token_web / anon_id) + CSRF comme le ferait le site."""
        home = sess.get(base + "/", timeout=cfg["timeout"])
        csrf_v = None
        m = re.search(r'"CSRF_TOKEN"\s*:\s*"([^"]+)"', home.text or "")
        if m:
            csrf_v = m.group(1)
        anon_v = sess.cookies.get("anon_id") if hasattr(sess, "cookies") else None
        return csrf_v, anon_v

    try:
        csrf, anon = bootstrap(session)
    except Exception as e:
        print(f"  [!] Vinted réseau: {e}", file=sys.stderr)
        return deals

    headers = {
        # Pas de User-Agent ici : curl_cffi le cale sur le profil TLS choisi
        # (UA + Sec-CH-UA + ordre des headers cohérents). En fallback requests,
        # on met le UA configuré.
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "fr-FR,en;q=0.5",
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
    if csrf:
        headers["X-Csrf-Token"] = csrf
    if anon:
        headers["X-Anon-Id"] = str(anon)

    for query in cfg["queries"]["vinted"]:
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
            try:
                r = session.get(f"{api}/svc-catalogue/items", params=params, headers=headers, timeout=cfg["timeout"])
            except Exception as e:
                print(f"  [!] Vinted réseau: {e}", file=sys.stderr)
                return deals

            # 401/403 : nouveau profil TLS + nouveaux cookies, puis un retry
            if r.status_code in (401, 403):
                print(f"  [!] Vinted {r.status_code} -> rotation d'empreinte + nouveaux cookies", file=sys.stderr)
                polite_sleep(1.5, 3.5)
                session = rotate_session(session)
                try:
                    csrf, anon = bootstrap(session)
                    headers.pop("X-Csrf-Token", None)
                    headers.pop("X-Anon-Id", None)
                    if csrf:
                        headers["X-Csrf-Token"] = csrf
                    if anon:
                        headers["X-Anon-Id"] = str(anon)
                    r = session.get(f"{api}/svc-catalogue/items", params=params, headers=headers, timeout=cfg["timeout"])
                except Exception as e:
                    print(f"  [!] Vinted réseau: {e}", file=sys.stderr)
                    return deals

            if r.status_code != 200:
                print(f"  [!] Vinted HTTP {r.status_code} (cookie/anti-bot ?)", file=sys.stderr)
                break
            items = (r.json() or {}).get("items") or []
            if not items:
                break
            for it in items:
                price = float((it.get("price") or {}).get("amount") or 0)
                total = float((it.get("total_item_price") or {}).get("amount") or price)
                deals.append(
                    Deal(
                        source="vinted",
                        uid=str(it.get("id")),
                        title=(it.get("title") or "").strip(),
                        price=price,
                        shipping=max(0.0, round(total - price, 2)),
                        url=base + (it.get("url") or ""),
                        description=f"{it.get('brand_title') or ''} {it.get('status') or ''}".strip(),
                    )
                )
            polite_sleep()
    try:
        session.close()
    except Exception:
        pass
    return deals


# =============================================================================
#  SOURCE : eBay (Browse API officielle, sinon scraping HTML)
# =============================================================================
def _ebay_token(cfg: dict[str, Any]) -> str | None:
    cid, secret = cfg.get("ebay_client_id"), cfg.get("ebay_client_secret")
    if not cid or not secret:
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
                    )
                )
            offset += len(items)
            polite_sleep()
    return deals


def fetch_ebay_html(cfg: dict[str, Any]) -> list[Deal]:
    """Fallback : parse les pages de résultats ebay.fr (peut être bloqué -> 403)."""
    from bs4 import BeautifulSoup

    deals: list[Deal] = []
    session = new_session()
    headers = {
        "Accept-Language": "fr-FR,fr;q=0.9",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }
    if not _HAS_CURL:
        headers["User-Agent"] = cfg["user_agent"]
    for query in cfg["queries"]["ebay"]:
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
            try:
                r = session.get("https://www.ebay.fr/sch/i.html", params=params, headers=headers, timeout=cfg["timeout"])
            except Exception as e:
                print(f"  [!] eBay réseau: {e}", file=sys.stderr)
                return deals

            tries = 0
            while r.status_code in (403, 429) and tries < 2:
                tries += 1
                print(f"  [!] eBay {r.status_code} -> rotation d'empreinte ({tries}/2)", file=sys.stderr)
                polite_sleep(1.5, 3.5)
                session = rotate_session(session)
                try:
                    r = session.get("https://www.ebay.fr/sch/i.html", params=params, headers=headers, timeout=cfg["timeout"])
                except Exception as e:
                    print(f"  [!] eBay réseau: {e}", file=sys.stderr)
                    return deals

            if r.status_code != 200:
                print(
                    f"  [!] eBay HTML HTTP {r.status_code} (anti-bot). "
                    "Renseigne EBAY_CLIENT_ID/SECRET pour utiliser l'API officielle.",
                    file=sys.stderr,
                )
                return deals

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
    try:
        session.close()
    except Exception:
        pass
    return deals


def fetch_ebay(cfg: dict[str, Any]) -> list[Deal]:
    token = _ebay_token(cfg)
    if token:
        print("  eBay: API officielle Browse")
        return fetch_ebay_api(cfg, token)
    print("  eBay: scraping HTML (renseigne EBAY_CLIENT_ID/SECRET pour l'API officielle)")
    return fetch_ebay_html(cfg)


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
    for d in raw:
        d.title = re.sub(r"\s+", " ", d.title).strip()
        if not d.title:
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
        if d.location:
            extra.append(d.location)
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


def write_csv(path: Path, deals: list[Deal]) -> None:
    new = not path.exists()
    with path.open("a", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";")
        if new:
            w.writerow(
                ["vu_le", "source", "score", "prix", "livraison", "total", "jeux", "modele", "titre", "ville", "url"]
            )
        for d in deals:
            w.writerow(
                [d.found_at, d.source, d.score, f"{d.price:.2f}", f"{d.shipping:.2f}", f"{d.total:.2f}",
                 d.games, d.model, d.title, d.location, d.url]
            )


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
                    "footer": {"text": (d.location or "")[:60]},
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

    raw: list[Deal] = []
    if cfg["sources"]["leboncoin"]:
        print("→ Leboncoin")
        raw += fetch_leboncoin(cfg)
    if cfg["sources"]["vinted"]:
        print("→ Vinted")
        raw += fetch_vinted(cfg)
    if cfg["sources"]["ebay"]:
        print("→ eBay")
        raw += fetch_ebay(cfg)

    print(f"  {len(raw)} annonces brutes récupérées")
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
    if deals:
        write_csv(Path(cfg["csv_file"]), deals)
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
    if args.discord:
        cfg["discord_webhook"] = args.discord
    if args.csv:
        cfg["csv_file"] = args.csv
    if args.json_out:
        cfg["_json_out"] = args.json_out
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
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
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
    p.add_argument("--discord", help="webhook Discord pour les alertes")
    p.add_argument("--csv", help="fichier CSV de sortie")
    p.add_argument("--json", dest="json_out", help="export JSON de cette passe")
    p.add_argument("--all", action="store_true", help="afficher aussi les annonces déjà vues")
    p.add_argument("--watch", type=int, metavar="SEC", help="boucle toutes les N secondes")
    args = p.parse_args(argv)

    cfg = build_config(args)

    if args.watch:
        print(f"Surveillance toutes les {args.watch}s — Ctrl+C pour arrêter.")
        while True:
            try:
                print(f"\n===== {datetime.now():%Y-%m-%d %H:%M:%S} =====")
                deals = run_once(cfg, show_all=False)
                if deals:
                    print_table(deals, cfg)
            except KeyboardInterrupt:
                print("\nStop.")
                return 0
            except Exception as e:
                print(f"  [!] Erreur: {e}", file=sys.stderr)
            time.sleep(max(30, args.watch))
    else:
        deals = run_once(cfg, show_all=args.all)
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