"""
database.py — Conexión a Supabase para app.py.
"""
import os
import re

import streamlit as st
from supabase import Client, create_client


def _leer(nombre):
    try:
        valor = st.secrets.get(nombre)
    except Exception:
        valor = None
    return valor or os.environ.get(nombre)


def _normalizar_url(url: str) -> str:
    url = str(url).strip().strip('"').strip("'")
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    url = re.sub(r"/rest/v1/?$", "", url.rstrip("/"))
    return url.rstrip("/")


@st.cache_resource(show_spinner=False)
def _cliente(url: str, key: str) -> Client:
    return create_client(url, key)


def conectar() -> Client:
    url = _leer("SUPABASE_URL")
    key = _leer("SUPABASE_KEY")
    if not url or not key:
        raise RuntimeError(
            "Faltan SUPABASE_URL y/o SUPABASE_KEY en los Secrets de Streamlit."
        )
    return _cliente(_normalizar_url(url), str(key).strip())
