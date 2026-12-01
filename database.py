"""
database.py — Conexión a Supabase para app.py.
url = st.secrets.get("SUPABASE_URL", os.environ.get("SUPABASE_URL", ""))
st.write(repr(url))  # repr muestra espacios/saltos de línea ocultos
app.py hace:  from database import conectar
              sb = conectar()

Lee SUPABASE_URL y SUPABASE_KEY de los Secrets de Streamlit (o de variables
de entorno). El cliente se crea UNA sola vez y se reutiliza (más rápido).
"""
import os

import streamlit as st
from supabase import Client, create_client


def _leer(nombre):
    try:
        valor = st.secrets.get(nombre)
    except Exception:
        valor = None
    return valor or os.environ.get(nombre)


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
    return _cliente(str(url).strip(), str(key).strip())
