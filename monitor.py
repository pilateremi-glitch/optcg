#!/usr/bin/env python3
"""
Restock Watcher TCG — Pokémon & One Piece (FR / BE / LU)
Surveille les boutiques en ligne et envoie une alerte Telegram dès qu'un
produit scellé repasse en stock à un prix retail (ou légèrement au-dessus).

Usage :
  python monitor.py                         # 1 passage
  python monitor.py --duree 270 --intervalle 60   # boucle 4 min 30, check chaque minute
  python monitor.py --test-telegram         # envoie un message de test
"""
import argparse
import html
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin

import requests
import yaml
from bs4 import BeautifulSoup

ICI = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(ICI, "state.json")
CONFIG_FILE = os.path.join(ICI, "config.yaml")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.8",
}
TIMEOUT = 20
BLOQUE_MOTS = ("captcha", "cf-challenge", "datadome", "access denied", "are you a robot")

session = requests.Session()
session.headers.update(HEADERS)


# ───────────────────────── utilitaires ─────────────────────────
def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def charger_config():
    with open(CONFIG_FILE, encoding="utf-8") as f:
        return yaml.safe_load(f)


def charger_state():
    if not os.path.exists(STATE_FILE):
        return None
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def sauver_state(state):
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
    os.replace(tmp, STATE_FILE)


def to_float(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).replace("\xa0", "").replace("€", "").replace(" ", "").strip()
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".")
    else:
        s = s.replace(",", ".")
    try:
        return float(re.findall(r"\d+(?:\.\d+)?", s)[0])
    except (IndexError, ValueError):
        return None


class Bloque(Exception):
    pass


def get(url, **kw):
    r = session.get(url, timeout=TIMEOUT, **kw)
    if r.status_code in (403, 429, 503):
        raise Bloque(f"HTTP {r.status_code}")
    txt_debut = r.text[:3000].lower() if "text/html" in r.headers.get("content-type", "") else ""
    if any(m in txt_debut for m in BLOQUE_MOTS):
        raise Bloque("protection anti-bot")
    return r


# ───────────────────────── classification ─────────────────────────
class Classifieur:
    def __init__(self, cfg):
        self.tol = 1 + cfg.get("tolerance_pourcent", 15) / 100
        self.exclure = [re.compile(p, re.I) for p in cfg.get("exclure", [])]
        self.jeux = []
        for nom, j in cfg["jeux"].items():
            self.jeux.append({
                "nom": nom,
                "detect": re.compile(j["detecter"], re.I),
                "regles": [(re.compile(r["motif"], re.I), float(r["prix_ref"]), r["nom"])
                           for r in j["categories"]],
            })

    def analyser(self, titre, prix):
        """Retourne (jeu, categorie, prix_ref, ok_prix) ou None si pas un scellé ciblé."""
        if any(p.search(titre) for p in self.exclure):
            return None
        for j in self.jeux:
            if not j["detect"].search(titre):
                continue
            for motif, ref, nom in j["regles"]:
                if motif.search(titre):
                    ok = prix is not None and prix <= ref * self.tol
                    return j["nom"], nom, ref, ok
            return None  # bon jeu mais type de produit non reconnu
        return None


# ───────────────────────── extracteurs par plateforme ─────────────────────────
def shopify(base, boutique):
    produits = []
    chemins = boutique.get("collections") or [""]
    for coll in chemins:
        prefix = f"{base}/collections/{coll}" if coll else base
        for page in range(1, boutique.get("pages_max", 4) + 1):
            r = get(f"{prefix}/products.json", params={"limit": 250, "page": page})
            if r.status_code != 200:
                raise ValueError("pas shopify")
            data = r.json().get("products", [])
            if not data:
                break
            for p in data:
                for v in p.get("variants", []):
                    titre = p["title"] + ("" if v.get("title") in (None, "Default Title") else f" - {v['title']}")
                    produits.append({
                        "id": f"{p['id']}-{v['id']}",
                        "titre": titre,
                        "prix": to_float(v.get("price")),
                        "stock": bool(v.get("available")),
                        "url": f"{base}/products/{p['handle']}",
                    })
            if len(data) < 250:
                break
    return produits


def woocommerce(base, boutique, mots):
    produits = []
    for mot in mots:
        r = get(f"{base}/wp-json/wc/store/v1/products", params={"search": mot, "per_page": 100})
        if r.status_code != 200 or not r.headers.get("content-type", "").startswith("application/json"):
            raise ValueError("pas woocommerce")
        for p in r.json():
            pr = p.get("prices", {})
            unit = int(pr.get("currency_minor_unit", 2))
            prix = to_float(pr.get("price"))
            prix = prix / (10 ** unit) if prix is not None else None
            produits.append({
                "id": str(p["id"]),
                "titre": BeautifulSoup(p.get("name", ""), "html.parser").get_text(),
                "prix": prix,
                "stock": bool(p.get("is_in_stock")),
                "url": p.get("permalink"),
            })
    return produits


def _jsonld_produits(obj, url_page, out):
    if isinstance(obj, list):
        for o in obj:
            _jsonld_produits(o, url_page, out)
        return
    if not isinstance(obj, dict):
        return
    for k in ("@graph", "itemListElement", "item"):
        if k in obj:
            _jsonld_produits(obj[k], url_page, out)
    t = obj.get("@type")
    if t == "Product" or (isinstance(t, list) and "Product" in t):
        offers = obj.get("offers") or {}
        if isinstance(offers, list):
            offers = offers[0] if offers else {}
        if offers.get("@type") == "AggregateOffer" and "offers" in offers:
            sub = offers["offers"]
            offers = sub[0] if isinstance(sub, list) and sub else offers
        dispo = str(offers.get("availability", "")).lower()
        prix = to_float(offers.get("price") or offers.get("lowPrice"))
        url = urljoin(url_page, obj.get("url") or offers.get("url") or url_page)
        out.append({
            "id": obj.get("sku") or obj.get("gtin13") or url,
            "titre": obj.get("name", ""),
            "prix": prix,
            "stock": "instock" in dispo or "limitedavailability" in dispo,
            "url": url,
        })


def page(boutique):
    """Pages produits ou catégories classiques : lecture des données JSON-LD (schema.org)."""
    produits = []
    for url in boutique.get("urls", []):
        r = get(url)
        soup = BeautifulSoup(r.text, "html.parser")
        trouves = []
        for s in soup.find_all("script", type="application/ld+json"):
            try:
                _jsonld_produits(json.loads(s.string or ""), url, trouves)
            except Exception:
                continue
        if not trouves:
            log(f"   ⚠️ {url} : aucune donnée produit lisible")
        produits += trouves
    return produits


def scanner(boutique, mots_recherche):
    nom = boutique["nom"]
    base = boutique.get("url", "").rstrip("/")
    typ = boutique.get("type", "auto")
    try:
        if typ == "page":
            return nom, page(boutique), "page"
        if typ in ("shopify", "auto"):
            try:
                return nom, shopify(base, boutique), "shopify"
            except (ValueError, json.JSONDecodeError):
                if typ == "shopify":
                    raise
        if typ in ("woocommerce", "auto"):
            try:
                return nom, woocommerce(base, boutique, mots_recherche), "woocommerce"
            except (ValueError, json.JSONDecodeError):
                if typ == "woocommerce":
                    raise
        return nom, None, "plateforme non détectée → passe-la en type: page avec des URLs"
    except Bloque as e:
        return nom, None, f"bloqué ({e}), ignoré"
    except Exception as e:
        return nom, None, f"erreur : {type(e).__name__} {str(e)[:80]}"


# ───────────────────────── Telegram ─────────────────────────
def telegram(texte):
    token, chat = os.getenv("TELEGRAM_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat:
        log("   (Telegram non configuré) " + re.sub("<[^>]+>", "", texte).replace("\n", " | "))
        return
    for c in [x.strip() for x in chat.split(",") if x.strip()]:
        try:
            session.post(f"https://api.telegram.org/bot{token}/sendMessage", timeout=TIMEOUT, json={
                "chat_id": c, "text": texte, "parse_mode": "HTML", "disable_web_page_preview": False,
            })
        except Exception as e:
            log(f"   Telegram erreur : {e}")


def message_alerte(p, boutique, jeu, cat, ref):
    ecart = (p["prix"] / ref - 1) * 100 if p["prix"] else 0
    emoji = "🔥" if ecart <= 0 else "🟢"
    drapeau = {"pokemon": "⚡ Pokémon", "onepiece": "🏴‍☠️ One Piece"}.get(jeu, jeu)
    return (f"{emoji} <b>RESTOCK</b> · {drapeau}\n"
            f"<b>{html.escape(p['titre'])}</b>\n"
            f"💶 {p['prix']:.2f} € (retail ≈ {ref:.0f} €, {ecart:+.0f} %)\n"
            f"📦 {html.escape(cat)} · 🏪 {html.escape(boutique)}\n"
            f"👉 {html.escape(p['url'])}")


# ───────────────────────── boucle principale ─────────────────────────
def passage(cfg, clf, state):
    premier = state is None
    state = state or {}
    mots = cfg.get("mots_recherche", ["pokemon", "one piece"])
    boutiques = [b for b in cfg["boutiques"] if b.get("actif", True)]
    alertes, suivis = 0, 0

    with ThreadPoolExecutor(max_workers=10) as ex:
        resultats = list(ex.map(lambda b: scanner(b, mots), boutiques))

    for nom, produits, info in resultats:
        if produits is None:
            log(f"❌ {nom} : {info}")
            continue
        cibles = 0
        for p in produits:
            a = clf.analyser(p["titre"], p["prix"])
            if not a:
                continue
            jeu, cat, ref, ok_prix = a
            cibles += 1
            cle = f"{nom}|{p['id']}"
            eligible = p["stock"] and ok_prix
            avant = state.get(cle, {}).get("e", False)
            if eligible and not avant and not premier:
                telegram(message_alerte(p, nom, jeu, cat, ref))
                alertes += 1
            state[cle] = {"e": eligible, "t": int(time.time())}
        suivis += cibles
        log(f"✅ {nom} [{info}] : {len(produits)} produits, {cibles} scellés ciblés")

    # nettoyage des produits disparus depuis 30 jours
    limite = time.time() - 30 * 86400
    state = {k: v for k, v in state.items() if v.get("t", 0) > limite}

    if premier:
        telegram(f"✅ <b>Surveillance démarrée</b>\n{suivis} produits Pokémon / One Piece suivis "
                 f"sur {len(boutiques)} boutiques. Les alertes arrivent dès le prochain restock.")
    log(f"→ {alertes} alerte(s) envoyée(s)")
    return state


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--duree", type=int, default=0, help="durée totale en secondes (0 = un seul passage)")
    ap.add_argument("--intervalle", type=int, default=60, help="secondes entre deux passages")
    ap.add_argument("--test-telegram", action="store_true")
    args = ap.parse_args()

    if args.test_telegram:
        telegram("🧪 Test OK : ton bot Restock TCG fonctionne !")
        return

    cfg = charger_config()
    clf = Classifieur(cfg)
    fin = time.time() + args.duree
    while True:
        debut = time.time()
        state = passage(cfg, clf, charger_state())
        sauver_state(state)
        if time.time() + args.intervalle > fin:
            break
        time.sleep(max(0, args.intervalle - (time.time() - debut)))


if __name__ == "__main__":
    main()
