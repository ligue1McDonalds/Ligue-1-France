"""
escudos_map.py — Escudos de los 18 clubes de la Ligue 1 McDonald's 2026-27.

Lo usa app.py así:   from escudos_map import url_escudo
                     src = url_escudo("Olympique de Marseille") or ""

url_escudo(nombre) devuelve una URL (o un data-URI) lista para usar en <img src>,
o "" si no reconoce el equipo / no hay escudo disponible.

Orden en que se busca cada escudo:
  1. Carpeta local `escudos/` junto a este archivo, con un archivo llamado como
     la clave del club (ej.: escudos/psg.png, escudos/om.svg). Si existe, gana.
  2. LOGOS_MANUAL: URLs que quieras fijar a mano (más abajo).
  3. Wikipedia (API pageimages): trae la imagen principal del artículo de cada
     club, que es su escudo. Se pide TODO en una sola llamada y se cachea en
     memoria y en disco (escudos_cache.json), así no depende de nombres de
     archivo que cambian cuando un club actualiza su logo.

Clubes 2026-27: Angers, Auxerre, Brest, Le Havre, Le Mans, Lens, Lille,
Lorient, Lyon, Marseille, Monaco, Nice, Paris FC, PSG, Rennes, Strasbourg,
Toulouse, Troyes.

Probar a mano:  python escudos_map.py
"""
import base64
import json
import re
import time
import unicodedata
from pathlib import Path

import requests

_DIR = Path(__file__).parent
_CARPETA_LOCAL = _DIR / "escudos"
_ARCHIVO_CACHE = _DIR / "escudos_cache.json"

# clave -> (nombre para mostrar, título del artículo en Wikipedia en inglés)
CLUBES = {
    "angers":     ("Angers SCO",              "Angers SCO"),
    "auxerre":    ("AJ Auxerre",              "AJ Auxerre"),
    "brest":      ("Stade Brestois 29",       "Stade Brestois 29"),
    "lehavre":    ("Le Havre AC",             "Le Havre AC"),
    "lemans":     ("Le Mans FC",              "Le Mans FC"),
    "lens":       ("RC Lens",                 "RC Lens"),
    "lille":      ("LOSC Lille",              "Lille OSC"),
    "lorient":    ("FC Lorient",              "FC Lorient"),
    "lyon":       ("Olympique Lyonnais",      "Olympique Lyonnais"),
    "marseille":  ("Olympique de Marseille",  "Olympique de Marseille"),
    "monaco":     ("AS Monaco",               "AS Monaco FC"),
    "nice":       ("OGC Nice",                "OGC Nice"),
    "parisfc":    ("Paris FC",                "Paris FC"),
    "psg":        ("Paris Saint-Germain",     "Paris Saint-Germain FC"),
    "rennes":     ("Stade Rennais",           "Stade Rennais FC"),
    "strasbourg": ("RC Strasbourg Alsace",    "RC Strasbourg Alsace"),
    "toulouse":   ("Toulouse FC",             "Toulouse FC"),
    "troyes":     ("ESTAC Troyes",            "ES Troyes AC"),
}

# Si algún escudo sale mal, pegá acá la URL que prefieras: {"clave": "https://..."}
LOGOS_MANUAL = {}

# Variantes de nombre (ya normalizadas: minúsculas, sin tildes ni signos) -> clave.
ALIAS = {
    "angers": "angers", "angers sco": "angers", "sco angers": "angers", "sco": "angers",
    "auxerre": "auxerre", "aj auxerre": "auxerre", "aja": "auxerre",
    "brest": "brest", "stade brestois": "brest", "stade brestois 29": "brest", "sb29": "brest",
    "le havre": "lehavre", "le havre ac": "lehavre", "havre": "lehavre", "hac": "lehavre",
    "le mans": "lemans", "le mans fc": "lemans", "mans": "lemans", "mans fc": "lemans",
    "lens": "lens", "rc lens": "lens", "racing club de lens": "lens", "rcl": "lens",
    "lille": "lille", "losc": "lille", "losc lille": "lille", "lille osc": "lille",
    "lorient": "lorient", "fc lorient": "lorient",
    "lyon": "lyon", "ol": "lyon", "olympique lyonnais": "lyon", "olympique de lyon": "lyon",
    "marseille": "marseille", "om": "marseille", "olympique de marseille": "marseille",
    "olympique marseille": "marseille",
    "monaco": "monaco", "as monaco": "monaco", "as monaco fc": "monaco", "asm": "monaco",
    "nice": "nice", "ogc nice": "nice", "ogcn": "nice",
    "paris fc": "parisfc", "pfc": "parisfc",
    "psg": "psg", "paris sg": "psg", "paris saint germain": "psg",
    "paris saint germain fc": "psg", "paris st germain": "psg",
    "rennes": "rennes", "stade rennais": "rennes", "stade rennais fc": "rennes", "srfc": "rennes",
    "strasbourg": "strasbourg", "rc strasbourg": "strasbourg", "rcsa": "strasbourg",
    "rc strasbourg alsace": "strasbourg", "racing strasbourg": "strasbourg",
    "racing club de strasbourg alsace": "strasbourg",
    "toulouse": "toulouse", "toulouse fc": "toulouse", "tfc": "toulouse",
    "troyes": "troyes", "estac": "troyes", "estac troyes": "troyes", "es troyes ac": "troyes",
    "troyes estac": "troyes",
}

_EXT_LOCALES = {".png": "image/png", ".svg": "image/svg+xml", ".webp": "image/webp",
                ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}
_API = "https://en.wikipedia.org/w/api.php"
_REINTENTO_SEG = 120          # si Wikipedia falla, no insistir antes de este tiempo

_cache = {}                   # clave -> url (se llena con Wikipedia o el cache en disco)
_cache_cargado = False
_ultimo_intento = 0.0


def _normalizar(nombre) -> str:
    s = unicodedata.normalize("NFD", str(nombre or ""))
    s = "".join(c for c in s if unicodedata.category(c) != "Mn").lower()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", s)).strip()


def clave_de(nombre):
    """Devuelve la clave canónica del club (ej. 'psg') o None si no lo reconoce."""
    n = _normalizar(nombre)
    if not n:
        return None
    if n in ALIAS:
        return ALIAS[n]
    # Búsqueda aproximada: algún alias contenido como palabra(s) completas dentro del nombre.
    mejor, largo = None, 0
    for alias, clave in ALIAS.items():
        if len(alias) > largo and re.search(rf"(^| ){re.escape(alias)}( |$)", n):
            mejor, largo = clave, len(alias)
    return mejor


def nombre_oficial(nombre):
    clave = clave_de(nombre)
    return CLUBES[clave][0] if clave else None


def _local(clave):
    for ext, mime in _EXT_LOCALES.items():
        f = _CARPETA_LOCAL / f"{clave}{ext}"
        if f.is_file():
            try:
                return f"data:{mime};base64," + base64.b64encode(f.read_bytes()).decode()
            except OSError:
                return ""
    return ""


def _descargar_de_wikipedia():
    """Una sola llamada a la API para los 18 clubes. Devuelve {clave: url}."""
    titulos = "|".join(t for _, t in CLUBES.values())
    r = requests.get(
        _API,
        params={
            "action": "query", "format": "json", "prop": "pageimages",
            "piprop": "thumbnail", "pithumbsize": 256, "redirects": 1,
            "titles": titulos,
        },
        headers={"User-Agent": "ProdeLigue1/1.0 (app Streamlit de pronosticos)"},
        timeout=6,
    )
    r.raise_for_status()
    q = r.json()["query"]
    norm = {x["from"]: x["to"] for x in q.get("normalized", [])}
    redir = {x["from"]: x["to"] for x in q.get("redirects", [])}
    url_por_titulo = {
        p["title"]: (p.get("thumbnail") or {}).get("source", "")
        for p in q.get("pages", {}).values()
    }
    salida = {}
    for clave, (_, titulo) in CLUBES.items():
        t = norm.get(titulo, titulo)
        t = redir.get(t, t)
        if url_por_titulo.get(t):
            salida[clave] = url_por_titulo[t]
    return salida


def _asegurar_cache():
    global _cache_cargado, _ultimo_intento
    if not _cache_cargado:
        _cache_cargado = True
        try:
            _cache.update(json.loads(_ARCHIVO_CACHE.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
    faltan = [c for c in CLUBES if c not in _cache]
    if faltan and time.time() - _ultimo_intento > _REINTENTO_SEG:
        _ultimo_intento = time.time()
        try:
            _cache.update(_descargar_de_wikipedia())
            try:
                _ARCHIVO_CACHE.write_text(json.dumps(_cache, ensure_ascii=False), encoding="utf-8")
            except OSError:
                pass
        except Exception:
            pass  # sin red o Wikipedia caída: seguimos con lo que haya


def url_escudo(nombre) -> str:
    """URL (o data-URI) del escudo del equipo, o "" si no se encuentra."""
    clave = clave_de(nombre)
    if not clave:
        return ""
    return _local(clave) or LOGOS_MANUAL.get(clave) or (_asegurar_cache() or _cache.get(clave, ""))


if __name__ == "__main__":
    for k, (nom, _) in CLUBES.items():
        u = url_escudo(nom)
        print(f"{'OK ' if u else 'FALTA'}  {nom:26s} {u[:90]}")
