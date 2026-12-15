"""
app.py — PÁGINA PRINCIPAL · Prode Ligue 1 McDonald's (fútbol francés)
Este archivo es el principal (app.py) e incluye íntegro el contenido de
01_Facture_Numérique.py (Boleta digital). Arriba de todo tiene la barra de la
Ligue 1 (logo, CALENDAR, FACTURE NUMÉRIQUE y los botones LOGIN / PASS a la
vista, SIN menú lateral) y la tira de partidos de la fecha vigente (se lee de la tabla `partidos` de
Supabase; el SQL para crear las tablas está en supabase_ligue1.sql). LOGIN abre
el ingreso (jugador / admin) y PASS abre la creación de cuenta.

Adaptación a la Ligue 1 McDonald's: una sola tabla de 18 equipos y 34 fechas
(sin Zona A / Zona B / Interzonal). En la tabla `partidos` la columna `zona`
puede quedar vacía o valer "Ligue 1": el código la trata como una única zona
y no muestra pestañas de zona. Los horarios cargados en `partidos.hora` se
interpretan en hora argentina (ver TZ_ARG). El fondo se busca en
Ligue1_2026.png (opcional; si no está, queda el degradé oscuro).

Cambios:
  - Boleta usa marcador exacto (goles local / goles visitante); el signo
    (1/X/2) se deriva automáticamente a partir del marcador cargado.
  - Sistema de puntaje: 1 punto por acertar el signo (Local/Empate/Visitante),
    3 puntos en total si se acierta el marcador exacto.
  - Admin puede eliminar participantes con confirmación
  - Admin puede resetear (borrar) la lista completa de participantes
  - Resultado se guarda como goles y se refleja en 01_Resultados.py
  - Botón flotante redondo de WhatsApp (solo jugadores logueados): envía/comparte
    por WhatsApp el listado detallado de los pronósticos cargados hasta el momento

IMPORTANTE: la tabla `pronosticos` en Supabase necesita las columnas
`goles_local_pred` (int, nullable) y `goles_visitante_pred` (int, nullable)
además de las existentes `signo_pred` y `puntos`. Si no existen, correr:

    ALTER TABLE pronosticos ADD COLUMN goles_local_pred integer;
    ALTER TABLE pronosticos ADD COLUMN goles_visitante_pred integer;

También necesita la columna `sin_marcador` (boolean), que indica si el
pronóstico se guardó eligiendo solo el signo (Local/Empate/Visitante) sin
cargar un marcador exacto a mano, para que la boleta siga mostrando "–" en
los goles aunque se recargue la página o se vuelva a entrar otro día. Si no
existe, correr:

    ALTER TABLE pronosticos ADD COLUMN sin_marcador boolean DEFAULT false;

También, para que el admin pueda VER la contraseña actual de cada jugador
(no solo resetearla), la tabla `jugadores` necesita guardar la contraseña
en texto plano además del hash. Si no existe, correr:

    ALTER TABLE jugadores ADD COLUMN password_plano text;

Nota de seguridad: guardar la contraseña en texto plano permite que el
admin la vea, pero es menos seguro que solo guardar el hash. Se usa acá
porque es un prode privado entre amigos/familia, no una app con datos
sensibles. Los jugadores creados o con contraseña reseteada ANTES de este
cambio no van a tener `password_plano` cargado hasta que se les resetee
o modifique la contraseña una vez.

También, para poder transferirle el premio a cada jugador en caso de que
gane, la tabla `jugadores` necesita guardar su Alias o CBU. Si no existe,
correr:

    ALTER TABLE jugadores ADD COLUMN alias_cbu text;

También, para que el admin le pueda cargar una foto de perfil a cada
participante desde la card (en vez del círculo de iniciales), la tabla
`jugadores` necesita una columna para guardarla. Se guarda como JPEG
comprimido en base64 (no requiere crear un bucket de Storage aparte). Si
no existe, correr:

    ALTER TABLE jugadores ADD COLUMN foto_base64 text;

También, para que el admin pueda habilitar/deshabilitar con un botón que
los jugadores carguen/editen el marcador exacto (goles) de sus
pronósticos (los picks de 1/X/2 siguen funcionando igual), hace falta
una tabla chica de configuración de la app. Si no existe, correr:

    CREATE TABLE IF NOT EXISTS configuracion_app (
        id integer PRIMARY KEY DEFAULT 1,
        boleta_habilitada boolean NOT NULL DEFAULT true
    );
    INSERT INTO configuracion_app (id, boleta_habilitada)
    VALUES (1, true)
    ON CONFLICT (id) DO NOTHING;
"""
import base64
import hashlib
import html as _html
import json
import os
import secrets
import string
import unicodedata
import urllib.parse
from collections import Counter
from contextlib import nullcontext
from concurrent.futures import ThreadPoolExecutor, TimeoutError as _FutureTimeoutError
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
from zoneinfo import ZoneInfo

import re
import streamlit as st
import streamlit.components.v1 as components
from PIL import Image, ImageOps  # ya es dependencia de Streamlit, no hace falta instalar nada nuevo
from database import conectar
from escudos_map import url_escudo

# ══════════════════════════════════════════════════════════════════════════
# PAGOS — Mercado Pago ELIMINADO.
# Por ahora la inscripción se marca como pagada A MANO desde el Panel Admin
# (botón "Marcar como pagada (manual)"). Cuando se agregue PayPal, se
# reemplazan las funciones de más abajo.
# ══════════════════════════════════════════════════════════════════════════

# Pool chico para poder ponerle un límite de tiempo duro a llamadas lentas
# (por ejemplo a Supabase) y no colgar toda la página.
_mp_executor = ThreadPoolExecutor(max_workers=4)


def _con_timeout(func, *args, timeout=8, **kwargs):
    """Ejecuta `func(*args, **kwargs)` con un límite de tiempo duro: si no
    contesta en `timeout` segundos, se abandona la espera para no colgar
    la página."""
    future = _mp_executor.submit(func, *args, **kwargs)
    try:
        return future.result(timeout=timeout)
    except _FutureTimeoutError:
        raise TimeoutError(
            f"La operación no respondió en {timeout}s (se abandonó la espera "
            "para no colgar la página)."
        )


def verificar_pago(*args, **kwargs) -> bool:
    """Sin pasarela de pago por ahora: nunca habilita a nadie automáticamente."""
    return False


def verificar_pago_por_referencia(*args, **kwargs) -> bool:
    """Sin pasarela de pago por ahora: nunca habilita a nadie automáticamente."""
    return False


@st.cache_data(show_spinner=False)
def _fondo_pagina_datauri():
    """
    Busca Ligue1_2026.png junto a este script (o en subcarpetas 'assets'/'static'
    del proyecto) y la devuelve como data URI en base64, para usarla de fondo
    sin depender de un link externo. Si no la encuentra, devuelve None y la
    página queda solo con el degradé oscuro.
    """
    candidatos = [
        Path(__file__).parent / "Ligue1_2026.png",
        Path(__file__).parent / "assets" / "Ligue1_2026.png",
        Path(__file__).parent / "static" / "Ligue1_2026.png",
        Path(__file__).parent.parent / "Ligue1_2026.png",
    ]
    for ruta in candidatos:
        try:
            if ruta.is_file():
                b64 = base64.b64encode(ruta.read_bytes()).decode()
                return f"data:image/png;base64,{b64}"
        except Exception:
            pass
    return None


_fondo_uri = _fondo_pagina_datauri()
# Capa de imagen del fondo (vacía si no hay imagen: queda solo el degradé).
_CSS_FONDO_IMG = f", url('{_fondo_uri}')" if _fondo_uri else ""


def _rol_de_supabase_key():
    """Decodifica el JWT de SUPABASE_KEY (sin validar firma) solo para
    mostrar el campo 'role' (anon / service_role) y así diagnosticar
    a simple vista qué key está usando realmente la app en este momento."""
    key = os.environ.get("SUPABASE_KEY", "")
    if not key:
        try:
            key = st.secrets.get("SUPABASE_KEY", "")
        except Exception:
            key = ""
    if not key or key.count(".") != 2:
        return None, None
    try:
        payload_b64 = key.split(".")[1]
        payload_b64 += "=" * (-len(payload_b64) % 4)  # padding
        payload = json.loads(base64.urlsafe_b64decode(payload_b64))
        return payload.get("role"), key[-6:]
    except Exception:
        return None, key[-6:] if key else None

st.set_page_config(
    page_title="Ligue 1 McDonald's · Facture Numérique",
    page_icon="⚽",
    layout="wide",
    initial_sidebar_state="collapsed",
)

st.markdown(
    """
    <style>
    @import url('https://fonts.googleapis.com/css2?family=Bebas+Neue&family=Inter:wght@400;500;600&display=swap');

    [data-testid="stAppViewContainer"] {
        background-image:
            linear-gradient(160deg, rgba(9,12,22,0.87) 0%, rgba(13,17,32,0.84) 45%, rgba(7,9,16,0.90) 100%)__FONDO_IMG__;
        background-size: cover, cover;
        background-position: center, center;
        background-repeat: no-repeat, no-repeat;
        background-attachment: fixed, fixed;
        background-color: #0b0f19;
    }
    [data-testid="stHeader"] { background: transparent !important; }
    [data-testid="stVerticalBlock"] { position: relative; z-index: 1; }

    h1, h2, h3 { font-family: 'Bebas Neue', sans-serif !important; letter-spacing: 1px; }

    /* ═══════════ TABS DE ZONA — estilo glass / blur 2026 ═══════════ */
    [data-testid="stTabs"] [data-baseweb="tab-list"] {
        display: inline-flex;
        gap: 6px;
        background: rgba(255,255,255,0.045);
        border: 1px solid rgba(255,255,255,0.09);
        border-radius: 999px;
        padding: 6px;
        backdrop-filter: blur(22px) saturate(180%);
        -webkit-backdrop-filter: blur(22px) saturate(180%);
        box-shadow: 0 8px 32px rgba(0,0,0,0.35), inset 0 1px 0 rgba(255,255,255,0.06);
        margin-bottom: 18px;
    }
    [data-testid="stTabs"] [data-baseweb="tab-highlight"] { display: none !important; }
    [data-testid="stTabs"] [data-baseweb="tab-border"] { display: none !important; }
    [data-testid="stTabs"] button[data-baseweb="tab"],
    [data-testid="stTabs"] [data-testid="stTab"] {
        font-family: 'Bebas Neue', sans-serif !important;
        font-size: 1.05rem !important;
        letter-spacing: 0.06em !important;
        color: rgba(255,255,255,0.55) !important;
        background: transparent !important;
        border: 1px solid transparent !important;
        border-radius: 999px !important;
        padding: 9px 24px !important;
        margin: 0 !important;
        transition: all .22s ease !important;
    }
    [data-testid="stTabs"] button[data-baseweb="tab"]:hover,
    [data-testid="stTabs"] [data-testid="stTab"]:hover {
        color: #fff !important;
        background: rgba(255,255,255,0.07) !important;
    }
    [data-testid="stTabs"] button[data-baseweb="tab"][aria-selected="true"],
    [data-testid="stTabs"] [data-testid="stTab"][aria-selected="true"] {
        color: #e8c96b !important;
        background: linear-gradient(135deg, rgba(232,201,107,0.28) 0%, rgba(232,201,107,0.08) 100%) !important;
        border: 1px solid rgba(232,201,107,0.45) !important;
        box-shadow: 0 4px 18px rgba(232,201,107,0.22), inset 0 1px 0 rgba(255,255,255,0.12) !important;
    }
    [data-testid="stTabs"] [data-baseweb="tab-panel"] { padding-top: 4px; }

    .titulo-pagina {
        font-family: 'Bebas Neue', sans-serif;
        font-size: 40px; color: #e8c96b; text-align: center;
        letter-spacing: 3px; margin-bottom: 4px;
    }
    .subtitulo-pagina {
        text-align: center; color: #94a3b8; font-size: 0.9rem;
        margin-bottom: 24px; font-family: 'Inter', sans-serif;
    }
    .fila-equipo {
        display: flex; align-items: center; gap: 8px;
        flex: 1; font-size: 0.9rem; font-family: 'Inter', sans-serif;
    }
    .fila-equipo.derecha { justify-content: flex-end; text-align: right; }
    .fila-escudo { width: 40px; height: 40px; object-fit: contain; }
    .forma-dots {
        display: inline-flex; align-items: center; gap: 3px;
        flex-shrink: 0;
    }
    .forma-punto {
        width: 7px; height: 7px; border-radius: 50%;
        display: inline-block; box-shadow: 0 0 0 1px rgba(0,0,0,0.25);
    }
    .fila-meta {
        font-size: 0.7rem; color: #64748b; text-align: center;
        margin-bottom: 2px; font-family: 'Inter', sans-serif;
    }

    /* Badges */
    .badge-1   { background:rgba(59,130,246,0.18); color:#60a5fa;   border-radius:10px; padding:3px 12px; font-size:0.78rem; font-weight:700; }
    .badge-x   { background:rgba(148,163,184,0.18); color:#94a3b8;  border-radius:10px; padding:3px 12px; font-size:0.78rem; font-weight:700; }
    .badge-2   { background:rgba(239,68,68,0.18);  color:#f87171;   border-radius:10px; padding:3px 12px; font-size:0.78rem; font-weight:700; }
    .badge-ok  { background:rgba(74,222,128,0.15); color:#4ade80;   border-radius:10px; padding:3px 10px; font-size:0.72rem; }
    .badge-pts { background:rgba(232,201,107,0.18);color:#e8c96b;   border-radius:10px; padding:3px 10px; font-size:0.72rem; margin-left:6px; }
    .badge-sin { background:rgba(148,163,184,0.15);color:#94a3b8;   border-radius:10px; padding:3px 10px; font-size:0.72rem; }
    .badge-admin { background:rgba(239,68,68,0.15);color:#f87171;   border-radius:10px; padding:2px 10px; font-size:0.72rem; }

    /* ═══════════ CARD DE PARTICIPANTE (panel admin → Jugadores) ═══════════ */
    .tp-avatar-admin {
        flex-shrink: 0;
        width: 72px; height: 72px; border-radius: 50%;
        display: flex; align-items: center; justify-content: center;
        font-family: 'Bebas Neue', sans-serif; font-size: 1.9rem; color: #0b0f19;
        background: linear-gradient(135deg, #e8c96b 0%, #c9a54a 100%);
        background-size: cover; background-position: center;
        box-shadow: 0 4px 14px rgba(232,201,107,0.35);
        border: 2px solid rgba(232,201,107,0.4);
        margin: 0 auto 6px auto;
    }
    .tp-rank-box {
        text-align: center; padding: 10px 8px; border-radius: 14px;
        background: linear-gradient(135deg, rgba(232,201,107,0.14) 0%, rgba(232,201,107,0.03) 100%);
        border: 1px solid rgba(232,201,107,0.3);
    }
    .tp-rank-num {
        font-family: 'Bebas Neue', sans-serif; font-size: 2.4rem; line-height: 1;
        color: #e8c96b; letter-spacing: 1px;
    }
    .tp-rank-label {
        font-family: 'Inter', sans-serif; font-size: 0.68rem; font-weight: 600;
        text-transform: uppercase; letter-spacing: 0.06em; color: #94a3b8;
        margin-top: 2px;
    }
    .tp-rank-pts {
        font-family: 'Inter', sans-serif; font-size: 0.78rem; color: #cbd5e1;
        margin-top: 4px;
    }
    .tp-aciertos-wrap {
        display: flex; flex-wrap: wrap; gap: 6px; margin-top: 4px;
    }
    .tp-acierto-chip {
        font-family: 'Inter', sans-serif; font-size: 0.72rem; font-weight: 600;
        border-radius: 8px; padding: 4px 9px;
        background: rgba(148,163,184,0.12); color: #cbd5e1;
        border: 1px solid rgba(148,163,184,0.18);
        white-space: nowrap;
    }
    .tp-acierto-chip.tp-buena { background: rgba(74,222,128,0.13); color: #4ade80; border-color: rgba(74,222,128,0.25); }
    .tp-acierto-chip.tp-mala  { background: rgba(239,68,68,0.12);  color: #f87171; border-color: rgba(239,68,68,0.22); }

    /* ═══════════ CARD DE PARTICIPANTE v2 (admin + jugador) ═══════════ */
    .pc-card {
        position: relative; overflow: hidden;
        margin: 4px 0 16px 0; padding: 18px 20px; border-radius: 20px;
        background: linear-gradient(135deg, rgba(255,255,255,0.075) 0%, rgba(255,255,255,0.02) 100%);
        border: 1px solid rgba(232,201,107,0.25);
        backdrop-filter: blur(22px) saturate(180%);
        -webkit-backdrop-filter: blur(22px) saturate(180%);
        box-shadow: 0 8px 32px rgba(0,0,0,0.35), inset 0 1px 0 rgba(255,255,255,0.08);
        font-family: 'Inter', sans-serif;
    }
    .pc-card::before {
        content: ""; position: absolute; inset: 0; pointer-events: none;
        background: radial-gradient(circle at 0% 0%, rgba(232,201,107,0.16), transparent 55%);
    }
    .pc-card > * { position: relative; z-index: 1; }
    .pc-head { display: flex; align-items: center; gap: 16px; }
    .pc-avatar {
        flex-shrink: 0; width: 78px; height: 78px; border-radius: 50%;
        display: flex; align-items: center; justify-content: center;
        font-family: 'Bebas Neue', sans-serif; font-size: 2rem; color: #0b0f19;
        background: linear-gradient(135deg, #e8c96b 0%, #c9a54a 100%);
        background-size: cover; background-position: center;
        border: 2px solid rgba(232,201,107,0.6);
        box-shadow: 0 0 0 4px rgba(232,201,107,0.12), 0 6px 18px rgba(232,201,107,0.30);
    }
    .pc-id { min-width: 0; flex: 1; }
    .pc-saludo {
        font-size: 0.7rem; font-weight: 600; letter-spacing: 0.08em;
        text-transform: uppercase; color: #94a3b8; margin: 0 0 2px 0;
    }
    .pc-nombre {
        font-family: 'Bebas Neue', sans-serif; font-size: 1.75rem; color: #f1f5f9;
        letter-spacing: 0.5px; line-height: 1.05; margin: 0; overflow-wrap: anywhere;
    }
    .pc-user { font-size: 0.82rem; color: #e8c96b; margin: 2px 0 0 0; }
    .pc-tags { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 9px; }
    .pc-tag {
        font-size: 0.7rem; font-weight: 600; padding: 4px 11px; border-radius: 999px;
        white-space: nowrap; background: rgba(148,163,184,0.14); color: #cbd5e1;
        border: 1px solid rgba(148,163,184,0.25);
    }
    .pc-tag.pc-ok   { background: rgba(74,222,128,0.14); color: #4ade80; border-color: rgba(74,222,128,0.3); }
    .pc-tag.pc-warn { background: rgba(232,201,107,0.14); color: #e8c96b; border-color: rgba(232,201,107,0.3); }
    .pc-tag.pc-bad  { background: rgba(239,68,68,0.12); color: #f87171; border-color: rgba(239,68,68,0.25); }

    .pc-rank {
        flex-shrink: 0; min-width: 104px; text-align: center; padding: 10px 14px;
        border-radius: 16px; background: rgba(232,201,107,0.10);
        border: 1px solid rgba(232,201,107,0.32);
    }
    .pc-rank-pos {
        font-family: 'Bebas Neue', sans-serif; font-size: 2.5rem; line-height: 1;
        color: #e8c96b; letter-spacing: 1px; white-space: nowrap;
    }
    .pc-rank-sub { font-size: 0.68rem; color: #94a3b8; margin-top: 3px; line-height: 1.3; }
    .pc-rank.pc-r1 { background: rgba(232,201,107,0.20); border-color: rgba(232,201,107,0.6); box-shadow: 0 0 22px rgba(232,201,107,0.25); }
    .pc-rank.pc-r2 { background: rgba(203,213,225,0.12); border-color: rgba(203,213,225,0.4); }
    .pc-rank.pc-r2 .pc-rank-pos { color: #e2e8f0; }
    .pc-rank.pc-r3 { background: rgba(214,149,91,0.13); border-color: rgba(214,149,91,0.42); }
    .pc-rank.pc-r3 .pc-rank-pos { color: #e0a56b; }
    .pc-rank.pc-rank-off { background: rgba(148,163,184,0.08); border-color: rgba(148,163,184,0.2); }

    .pc-stats { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; margin-top: 16px; }
    .pc-stat {
        padding: 10px 12px; border-radius: 14px;
        background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.08);
    }
    .pc-stat-val { font-family: 'Bebas Neue', sans-serif; font-size: 1.8rem; line-height: 1; color: #f1f5f9; letter-spacing: 0.5px; }
    .pc-stat.pc-gold { border-color: rgba(232,201,107,0.3); background: rgba(232,201,107,0.08); }
    .pc-stat.pc-gold .pc-stat-val { color: #e8c96b; }
    .pc-stat-lab { font-size: 0.68rem; color: #94a3b8; margin-top: 4px; }

    .pc-sec { font-size: 0.74rem; font-weight: 600; color: #94a3b8; margin: 18px 0 2px 2px; }
    .pc-zona {
        margin-top: 10px; padding: 12px 14px; border-radius: 14px;
        background: rgba(255,255,255,0.035); border: 1px solid rgba(255,255,255,0.08);
        border-left: 3px solid var(--zc, #e8c96b);
    }
    .pc-zona-top { display: flex; justify-content: space-between; align-items: baseline; gap: 8px; flex-wrap: wrap; }
    .pc-zona-nombre { font-family: 'Bebas Neue', sans-serif; font-size: 1.25rem; letter-spacing: 0.06em; color: var(--zc, #e8c96b); }
    .pc-zona-res { font-size: 0.75rem; color: #94a3b8; }
    .pc-zona-res b { color: #f1f5f9; }
    .pc-bar { height: 6px; border-radius: 999px; background: rgba(255,255,255,0.08); margin: 8px 0 10px 0; overflow: hidden; }
    .pc-bar > span { display: block; height: 100%; border-radius: 999px; background: var(--zc, #e8c96b); }
    .pc-fechas { display: flex; flex-wrap: wrap; gap: 6px; }
    .pc-fchip {
        font-size: 0.72rem; font-weight: 600; border-radius: 8px; padding: 4px 9px; white-space: nowrap;
        background: rgba(232,201,107,0.10); color: #e8c96b; border: 1px solid rgba(232,201,107,0.2);
    }
    .pc-fchip.pc-f-full { background: rgba(74,222,128,0.13); color: #4ade80; border-color: rgba(74,222,128,0.25); }
    .pc-fchip.pc-f-zero { background: rgba(239,68,68,0.12); color: #f87171; border-color: rgba(239,68,68,0.22); }
    .pc-vacio { font-size: 0.76rem; color: #64748b; }

    .pc-mes {
        display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
        margin-top: 16px; padding: 9px 14px; border-radius: 12px;
        background: linear-gradient(90deg, rgba(232,201,107,0.16) 0%, rgba(232,201,107,0.03) 100%);
        border: 1px solid rgba(232,201,107,0.28);
    }
    .pc-mes-nombre { font-family: 'Bebas Neue', sans-serif; font-size: 1.2rem; letter-spacing: 0.08em; color: #e8c96b; }
    .pc-mes-nota { font-size: 0.72rem; color: #94a3b8; }

    /* Foto: ícono de subir al lado del círculo (en vez de un uploader con botón) */
    [class*="st-key-cardbox_"] { position: relative; }
    [class*="st-key-fotoup_"] {
        position: absolute !important; left: 72px; top: 74px; width: 34px !important; z-index: 6;
    }
    [class*="st-key-fotoup_"] [data-testid="stFileUploader"] > label,
    [class*="st-key-fotoup_"] [data-testid="stFileUploaderDropzoneInstructions"],
    [class*="st-key-fotoup_"] [data-testid="stFileUploaderFile"],
    [class*="st-key-fotoup_"] [data-testid="stFileUploaderFileList"] { display: none !important; }
    [class*="st-key-fotoup_"] [data-testid="stFileUploaderDropzone"] {
        padding: 0 !important; min-height: 0 !important; background: transparent !important; border: 0 !important;
        width: 34px; height: 34px;
    }
    [class*="st-key-fotoup_"] button {
        width: 34px !important; height: 34px !important; min-height: 0 !important; padding: 0 !important;
        border-radius: 50% !important; font-size: 0 !important; color: transparent !important;
        background-color: #e8c96b !important; border: 3px solid #0b0f19 !important;
        background-repeat: no-repeat !important; background-position: center !important; background-size: 16px !important;
        background-image: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%230b0f19' stroke-width='2.6' stroke-linecap='round' stroke-linejoin='round'><path d='M12 16V4M7 9l5-5 5 5M4 20h16'/></svg>") !important;
        box-shadow: 0 3px 10px rgba(0,0,0,0.45) !important; cursor: pointer;
    }
    [class*="st-key-fotoup_"] button * { font-size: 0 !important; }
    [class*="st-key-fotoup_"] button:hover { background-color: #f3d98a !important; }
    [class*="st-key-fotodel_"] { position: absolute !important; left: 84px; top: 14px; width: 24px !important; z-index: 6; }
    [class*="st-key-fotodel_"] button {
        width: 24px !important; height: 24px !important; min-height: 0 !important; padding: 0 !important;
        border-radius: 50% !important; background: rgba(15,23,42,0.92) !important;
        border: 1px solid rgba(248,113,113,0.5) !important;
    }
    [class*="st-key-fotodel_"] button p { font-size: 11px !important; line-height: 1 !important; margin: 0 !important; color: #f87171 !important; }
    @media (max-width: 640px) {
        .pc-head { flex-wrap: wrap; }
        .pc-rank { margin-left: auto; }
        .pc-stats { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    }

    /* ═══════════ TARJETA DE PERFIL — usuario + Alias/CBU (glass) ═══════════ */
    .tarjeta-perfil {
        position: relative;
        display: flex;
        align-items: center;
        gap: 16px;
        padding: 18px 24px;
        margin-bottom: 22px;
        border-radius: 20px;
        background: linear-gradient(135deg, rgba(255,255,255,0.075) 0%, rgba(255,255,255,0.02) 100%);
        border: 1px solid rgba(232,201,107,0.25);
        backdrop-filter: blur(22px) saturate(180%);
        -webkit-backdrop-filter: blur(22px) saturate(180%);
        box-shadow: 0 8px 32px rgba(0,0,0,0.35), inset 0 1px 0 rgba(255,255,255,0.08);
        overflow: hidden;
    }
    .tarjeta-perfil::before {
        content: "";
        position: absolute; inset: 0;
        background: radial-gradient(circle at 0% 0%, rgba(232,201,107,0.16), transparent 55%);
        pointer-events: none;
    }
    .tp-avatar {
        flex-shrink: 0;
        width: 54px; height: 54px; border-radius: 50%;
        display: flex; align-items: center; justify-content: center;
        font-family: 'Bebas Neue', sans-serif; font-size: 1.5rem; color: #0b0f19;
        background: linear-gradient(135deg, #e8c96b 0%, #c9a54a 100%);
        box-shadow: 0 4px 14px rgba(232,201,107,0.35);
        position: relative; z-index: 1;
    }
    .tp-texto { position: relative; z-index: 1; }
    .tp-saludo {
        font-family: 'Inter', sans-serif; font-size: 0.72rem; font-weight: 600;
        text-transform: uppercase; letter-spacing: 0.08em; color: #94a3b8;
        margin: 0 0 2px 0;
    }
    .tp-nombre {
        font-family: 'Bebas Neue', sans-serif; font-size: 1.5rem; color: #f1f5f9;
        letter-spacing: 0.5px; line-height: 1.1; margin: 0;
    }
    .tp-username {
        font-family: 'Inter', sans-serif; font-size: 0.82rem; color: #e8c96b;
        margin: 2px 0 0 0;
    }
    .tp-chips {
        margin-left: auto; flex-shrink: 0; position: relative; z-index: 1;
        display: flex; flex-direction: column; gap: 6px; align-items: flex-end;
    }
    .tp-premio-chip {
        display: flex; align-items: center; gap: 6px;
        font-family: 'Inter', sans-serif; font-size: 0.72rem; font-weight: 600;
        padding: 6px 14px; border-radius: 999px; white-space: nowrap;
    }
    .tp-premio-ok {
        background: rgba(74,222,128,0.15); color: #4ade80;
        border: 1px solid rgba(74,222,128,0.3);
    }
    .tp-premio-pendiente {
        background: rgba(232,201,107,0.14); color: #e8c96b;
        border: 1px solid rgba(232,201,107,0.3);
    }
    @media (max-width: 640px) {
        .tarjeta-perfil { flex-wrap: wrap; }
        .tp-chips { margin-left: 0; align-items: flex-start; }
    }

    /* Selector 1/X/2 */
    .opcion-1x2 {
        display: flex; gap: 6px; align-items: center; flex-wrap: wrap;
    }

    /* Cajas de selección rápida Local / Empate / Visitante */
    div.pick1x2-marker + div[data-testid="stHorizontalBlock"] {
        gap: 10px;
    }
    div.pick1x2-marker + div[data-testid="stHorizontalBlock"] div[data-testid="stButton"] button {
        position: relative;
        backdrop-filter: blur(14px) saturate(160%);
        -webkit-backdrop-filter: blur(14px) saturate(160%);
        background: linear-gradient(150deg, rgba(255,255,255,0.07), rgba(255,255,255,0.015) 70%);
        border: 1.5px dashed rgba(148,163,184,0.35);
        border-radius: 18px;
        min-height: 64px;
        width: 100%;
        display: flex;
        align-items: center;
        justify-content: center;
        text-align: center;
        white-space: normal;
        word-break: break-word;
        line-height: 1.15;
        padding: 6px 8px;
        font-size: 0.92rem;
        font-weight: 700;
        text-transform: uppercase;
        letter-spacing: 0.03em;
        font-family: 'Inter', sans-serif;
        color: rgba(148,163,184,0.75);
        box-shadow: 0 4px 18px rgba(0,0,0,0.18), inset 0 1px 0 rgba(255,255,255,0.05);
        transition: transform 0.18s cubic-bezier(.34,1.56,.64,1),
                    border-color 0.18s ease, box-shadow 0.22s ease,
                    background 0.18s ease, color 0.18s ease;
    }
    div.pick1x2-marker + div[data-testid="stHorizontalBlock"] div[data-testid="stButton"] button:hover {
        border-color: rgba(232,201,107,0.8);
        background: linear-gradient(150deg, rgba(232,201,107,0.14), rgba(232,201,107,0.02) 70%);
        color: #e8c96b;
        transform: translateY(-3px) scale(1.015);
        box-shadow: 0 10px 24px rgba(232,201,107,0.18), inset 0 1px 0 rgba(255,255,255,0.06);
    }
    div.pick1x2-marker + div[data-testid="stHorizontalBlock"] div[data-testid="stButton"] button:active {
        transform: translateY(0) scale(0.97);
    }
    div.pick1x2-marker + div[data-testid="stHorizontalBlock"] div[data-testid="stButton"] button[kind="primary"] {
        border: 1.5px solid #4ade80;
        background: linear-gradient(150deg, rgba(74,222,128,0.24), rgba(74,222,128,0.04) 70%);
        color: #4ade80;
        text-shadow: 0 0 20px rgba(74,222,128,0.65);
        box-shadow: 0 0 0 3px rgba(74,222,128,0.12), 0 10px 26px rgba(74,222,128,0.28),
                    inset 0 1px 0 rgba(255,255,255,0.08);
        transform: scale(1.045);
        animation: pick1x2-pop 0.28s cubic-bezier(.34,1.56,.64,1);
    }
    div.pick1x2-marker + div[data-testid="stHorizontalBlock"] div[data-testid="stButton"] button[kind="primary"]:hover {
        transform: translateY(-2px) scale(1.06);
    }
    @keyframes pick1x2-pop {
        0%   { transform: scale(0.88); }
        65%  { transform: scale(1.09); }
        100% { transform: scale(1.045); }
    }
    </style>
    """.replace("__FONDO_IMG__", _CSS_FONDO_IMG),
    unsafe_allow_html=True,
)

# ══════════════════════════════════════════════════════════════════════════
# LIGUE 1 McDONALD'S — BARRA SUPERIOR + TIRA DE PARTIDOS
# Réplica de la barra de la Ligue 1: logo, CALENDAR, FACTURE NUMÉRIQUE y los
# botones LOGIN / PASS a la vista (no en un menú desplegable), más la tira de
# partidos con día, horario y escudos.
#
# Los escudos son SVG VECTORIALES embebidos (comprimidos con zlib + base64) para
# que este archivo sea autocontenido: se ven nítidos a cualquier tamaño y con
# fondo transparente. Cada escudo se define UNA sola vez en CSS (clase
# `.l1-crest.c-<clave>`) y el HTML de cada partido solo referencia esa clase.
# Si querés cambiar alguno, poné `assets/escudos_ligue1/<clave>.svg` (ej.
# `psg.svg`) y se usa en lugar del embebido. El logo de la Ligue 1 sigue siendo
# un PNG (`assets/logo_ligue1.png` lo reemplaza).
# ══════════════════════════════════════════════════════════════════════════
_L1_LOGO_B64 = (
        "iVBORw0KGgoAAAANSUhEUgAAANQAAAA6CAMAAAD/TofYAAABgFBMVEX///////7+/v39/fr8/Pv8/Pn7+/r6+/f6+vr6"
        "+vj6+vb5+fj4+Pf5+fb39/X29vX19fP19Pb09PLy8vDu7u3s7Ovp6ejm5uTj4+Lg4N7c3NvW1tTX0KrLy8nFxcS/v765"
        "ubf/xgD/vgD9vQDeuUf0sAC1sKDgoALJkAWqqqifn56ZmZeOjoytgh2XbQmBgYB7dml3d3VxcW9tbWtpaWZjY2BxVhZb"
        "W1lUVVNMTEpUQhZGRD1AQD47Ozk/OCY4ODY2NjQ2NC04LxoyMjAuListKyUqKigpJyImJiQnJB4lJSQlJSMlJSIlJB4k"
        "JCMkJCIkJCEkIx4jJB8jIyIjIyEjIyAjIh8iIiEiIiAiIh8iIh4iIR8hIiAhISAhIR8hIR4gIR8hIB8gIB8gIB4gIB0g"
        "Hx8fIB8fHx8fHx0fHxweHyAeHh4eHhweHhsdHiAdHRsdHRobHSAcHB4cHBocHBkaHCEbGx0bGxkaGhkaGhgZGhsWGiEX"
        "FxUUFhkREhEHCApgfqpUAAAVYUlEQVR42tWa/VfaSrfHQ6BUCwUewnsWL9Xl0gDKAkSIQGEBB0Oppd5GTjg8ppb0akQk"
        "9VBXDqs89F+/eya8BLVP7T33h+fu09OSIST5ZPbs/d0zQ4j/ISYIPN9qchzXksbTyYA//RvXIv4zgIQzUZJkRR2PVZmr"
        "Fks1Xvz/DSVADzXftXhRVsaTyZdafj+RzP8uC6Lwd6CEp79Qzf5P+0iUBqPxeHwj8VytXGCzqXiEZnKK2vpbUODMYPce"
        "9UEj+HxrZtC+MhR4XYOg++Hs89KER/qIawqyOpmob2ulfCYZY0J0wONl2Mm4+ZCp0wbr3GvsPmwlxI/yYHA1kGVJ3wwO"
        "PgDTN0oDZaQiGymDZfP8PGlxLF/B8aU0/3w10Oxq9WqzS47Gk/GV1kOZZCIaoV0kQZgDscKjUL2Lfv+i9/NWAt/7MzzV"
        "6h2BStaBwjsXJTSOwUaKLLQWbx2dd7n8MVznszxnxJ+XJon33/IV9NFfNdRD0UgkSPs9lAWgqHCiNFZbwv1uOu2cX1yc"
        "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"
)

_L1_ESCUDOS_SVGZ = {
    "brest": (
        "eNrtW11z3Ma1/Cso5sV+AIT5Hii2q3j14oe4blyp6H0NUSLvBUUtl6Zs/vp09xksl9RGlh2xklSpJO1ggcFg5pw+ffoMVt/s"
        "bt90v1wub3ffnpzf3Lx7/uzZ+/fvh/dhuLp+88yP4/gMPU6624uz9/9z9cu3J/04jFNnn3Wchhy7qY5D9SffffPq7PWue7W5"
        "2fS7q5+v5zMbcocxX19d3fy0WZZ+uXpztRvmGb3n5eLdXzc3593Fq29Pfjrp1u9/f3txg9n8vDu7/tu7zXz2v2//vjtD/3fs"
        "i64/hDiMvgspDiGc84u7jWkI6XtduDt59t03z9bBHj1m8wceU4dY18e4wR9/yjOu/btv3mj4nmNg6Ovlqz9tvj75VJN0N9eb"
        "t7vXV9eX355cbm6uL375yoehji53I/7065eedi+hm5ILw5i+Ppw0Os79UHpMsQ+Y+OB9n4Y8dW6IL/ppqFPvhuR654ba+yHj"
        "qKDjlGf2jLgDt7rexyGXzpVhjH1I8O6CB+EKnufw9wWuuNz7OuTUuYyhYKSo/s5Gw0M9nhlSn/G180NMfCZmD0/lU4fOUavS"
        "n5Nud/PrAuO8vliW53/ywb3245/5pb+Cby5ufn3u7Ov1z8vZ87dXb+/Orq/+vLu5vvp/fT17YDwdLpubs6+Skw8n2GH6Wi57"
        "c8xJP/0bnJRoHlgnFFgn+N6NQ/SwjoOfnB9S6GLvYEVvba0dcXfew4bokIfieGEaIhoPn9q9vU9Dyjaih+mjnhLcMAU81Hwc"
        "Qk8/Y6YTfJTw2QPTpbk4NhfTY+wS+8FuOuKos1du9vFzOCoDOhWOCiAUOeqhsSKXi+CLMNjosDw3EcywzVDjxuGaMyQBdwAm"
        "FpBoqYRYyKE3VOI8o4IdOnZ4QZRzLE+jRRs+jAOHmrXmEcEQAXN4I9FQHMYP5XEwDDGoT+nbXUcs9fr1689iJuAFVvLDdNRI"
        "jMYBAZ3obj+MBUYqsFGqsNGAi/xY7YTVORnpyDUYdIbJCiBAtkjigSE6jJenngMO5JcKk0bBL+AO+MLTgJO/hXXyIiwF2pzc"
        "idYs5QRAu/1pMZWZpGitmh6aq9cUXNj2jK8RX/Pg3QZraBbAtSFM89ghpHiMUOLH6ZD2RoKdBYv1no6d/VYYI5IYgYNPl+g4"
        "TAVADIl3ZZ21NtWFmMIsZyEKIPKwaJiGhPujPx/cbIGH7riLnynt0NF6ZDgi/kBCx/QWzoiWPic0OQ89jz7INjecQdzgUV5u"
        "Sfzk4fkQt4ZofMvmuYqegnfY4t4x2MVw0zfog4JomsomqcH0Kh6dtlywfM5Ukk9955vFYAfMfLEhXN7a2pN1TOf4t9hTEX2c"
        "cWA3r8bXl/jgravfHO0o9D3yHGyDFdjAjmYIZgYezaPO+6CBY2v4rELjF7IovnjzBW6BYeNl7+iyeY8V2KaqiZ5rAPYxP7gb"
        "0+YsBk2JnzGtcGB//L3EM+G1zZAHSxeOnTAc+iGCMHic6MZ7nJG4YILImcPCXLFyKRsnZHh5EwB2i9bMOWkV8gFtJlOlQxsR"
        "ZIJqlm1E+zoKzb3zoHzG6QIKGU5mBiXkY+ZJfJYHqwAIogfWMf1JiKG9gaUIs7lJfomG8Qjz32IAQh9j7uGFJ4W/9Ay7oT70"
        "Jz3OYaq50duMhbBtm7QGAILCIvCR+Qyw1tAAtwyshqCRBtcUCbHUTFBlgvqBMc6Rx7cKp86i5unkCogdjMW4Lh8Q/I5BBmmH"
        "cMdyGO9cl3PWjomkGy01uTgTbzVQ9hU6e3+wqV1tdAVLTZAfNNvfBAlB7pKUD/ciYQajjyhWES9QywAcUyYYNXpszaZ0ZXVZ"
        "LBr7JaD74HRkYg474g+IImWgjekHJueJ1GFsxU8HjIzFwthlsidSGntX8kFrDwbHeHgAZ+k3UzcdrJBaZ+eU/bOZAUi6RKoC"
        "YG8NDaSyFuIjuzHtt/RGgwPaEEdJhp5pKMclIw9SIyMMeyaYpc26N9acGTGpUIB5PhdPoypL0BpYV2fqG9KPAduTg9JQ8tPh"
        "CtaryoRHcHUrYuyEfCYJNd34Egv5HheBpfViaI2ig8vm1ymzbOC3nFlq5DVFWIQ5o2zHhEHxBRCmvlhIOpYNSaSc6T9+Iu6b"
        "KalN3GzgLiIxXrdkQtxRsY3enBpATCxFKRIdRVCpPApr1FYOwVFfwPCALIeTIyicHi1P5Im6CA5hfRSGxOoJoFBCUXIIdCTS"
        "96wYoT7QQsmDruWm0VmeH4mqaLxSmAMy00lOlhBwSFyVXnFNsDKe/XopW8vyi56RiJr3zOSEVs53abaO5zRZr5BMCjZgrkb5"
        "BkcTlevqDZohijuQl6tFQabN/UvIX6XmZvUil9+26oOXxZN2sWoCT1nAIciE3AfAvRwbG7uiDFIs3RTEn/tR56lZB9+MIeoB"
        "2THqilUCpW/6g/ZoviNI8ShP59IhzvIjol7E1Gxhln8hDUecgA0DhXIGJVLREQy4hRkaca7nM/y3gh2SpgunB/kNpQ2iYtiz"
        "JMBcf+ylO5W8qAhhZTXQTy9BLKfo5NbMiy6Snc5mJjXZ76NG53n8hElrBP3JRWM+4iMZm9Re1kgUyrZj8xibWYSOatMz1CZG"
        "rbfCzTeMm58UV9JgQfFTKISCgL5YIkfxzOIkF2YhBZJqtNm8Jy1PJsgKcJbZUfsUyHbeiaSbXqKMIgwyI51A+HEonBscirxw"
        "eu8wSHOq2hckeysUWLQDN4KlQWYs38Nrf9EyMK5z5iawkc0pWi//1Fsh0anC9scqbNYW5CYxK42TpTU3VhEY2Lqmk5AUqJ+K"
        "gkNLnMklzhL/5JQjmDkpGJvfiwgSJji9FyD2YDFzb2qj2IBur1JE6KTCsAjpIHAmXinhUu2uaXNfY4CsRYkHARYkKFatyhOx"
        "6c4QLc7qmia4VPKcfJcMoBkkrxKBMlyqP+0QtJh1mlgeSdyDcBKL2hejRtQ64tO603YnJybAo1IRldQDrSjepzyZlpYsPk0j"
        "OpOI/pMlojeJWCQRfdOI1jJwOUyse2n2h5ViWJVivN0XfK6YUvRNIca1Pa4UGytYNncHc2or/52SMfyWZCy/oRgnKcb0xxXj"
        "Z9plAracM2zVD7C1CV3Ym3KUDDpN3borgoVRr8w48EXf1+w4cdct+VtyICVXnFg4ZwZ4pNDaemJx7GBW0AmlUko40/YZ6H+Z"
        "Kp/CErTGPYdcQspMkmcoE53Il4/HyaSWFhcJAZPc1ZZQtL2ynKCYwB9wXqcPG5KbLf1adk8SbgQSPqoVH6h0C3fMciJVVI00"
        "1NkbVYShwPNwpA4wmBRzZbT12v1Sgcqjcw4Zthwzy6AwRfV3l9qfLzKi9hVBxPdmJ0pQbIO2KL9nSkht/UzMd0AZi7ot4cPt"
        "DG+kXCXxMfuh0uKJYwvxk57uPXeJ1VCdBnPuJPjabMnC+4PQSs8NSns37dGQQaRV20/77a4opmn7NNPOeMi2XjyiOFlWrhwN"
        "AcFtM5cZeLBcfQkE0AEFnbzkWKRVe71WAOxswyvblkDWjttOjNT2jBYiiNIjk6EYf1QTe0PSRYSv3k50tg+kswJdSVQowC4N"
        "IVXAYK6bw750KmfQ8c9qhML50ADFrBiDtAYav99A0KZK5n6/NvqdvQSowmawI0KQ/auokFe4ZU+Y8GixmsLP2vuL7K4LWQeU"
        "omIw0ibRz81bR14pKKk9CbnI7ZUbiIIg5yCIFD5KQck7w2RHjucJ7KzN9diRuQhPqwK8SS1WYWqYFJUyAUkV8Z7bzPuswhtU"
        "QbO6VF7XLiM3eDjSIndTVbR92njfklLFvH7d66MbkdD3VT9hSs4v5AInKiBqFdBUDJSGZGsCymv/Mq9Hk3weJoGocBvSanyV"
        "B6oGJMdp8yXYEaDOFyzNRqzxJkUbPQ66UrWGQSr7Kh0pPxQdECuYH/IVbw56yyLn5a1tfDJRDYSSr6vopbUlfsNOiSfadohL"
        "s9JVMEcA97RgYTqm0ThJ4leAY+2JkgpsiHYr4umkuTcrjbvG7JEbLzHZ/mW1PWsu0YSfVReRZTyarSoSsi7slhvr8DVi5YsI"
        "ZhIS4ij25aB24JqK5Gxdb/KD0yp2ivaPuWn8LGcJdczvuEZyp13Xg+hsT5mT8lYOQ5+lFv2U/nFx2mIdwyYhlZamMb1tAlIR"
        "aeO5MiVH2yOvEhbaD6fmAV4j1+e4BTbrfWmySBuqEg1ahT5PFhPCep3HeoJiCuJ2X75pW17bm2N7ZxAtTxS6wMfNPbEEcqUS"
        "jpmIzg8kRttK0dsGV6m7lL+YIhzjVYJCBU6VJuckvR0ESWJ6VPKMAlavjdwhRRZQxCJVPTJFSwAGetNAVUzCEfQh64BTEaKa"
        "eNK0RTDTJV9yJnBH4FsIc/yTlz2goC4UOvK/QMrc/Ru0zN1/gJi5+6JmvqiZL2rmi5r5oma+qJn/EjVz9xE5c/dQz1CfrFpl"
        "1Tb2tX9/8erm/DmMVtczy8Xbs3nz7vlPP9/cHJ77v6uLt88vL27Ortez+rJcoIE4aufu1VI78WqzO99cX29+/TwqifFYu3uV"
        "5Cyhxc8rk8KBTCovDKoAm3wxXlrGDnwB94GmievRgXSKe+lk7FCbdOL87o+CoKa9b2cHVE2X9vIMnvZPoI7cv7bVU5s2Kk0b"
        "1XttxNBrgD2qjWBMt9Ch9TdlkYddxgeyqByRRaHJovqpsihRFpUHsih/IItKk0XBZFH457KoGC9O8aEqMu7/VFXkj6qi/IEq"
        "So9UkTdV5NsvgJosKpJF7qEsyntZZAn4XhblR7Joq8xiCOeryZEbyYgLvseENdjQwfPn1kb5uDbaKq1AT5gqOhRFXXuFPobH"
        "yigfU0bT71VG4XcKo+kThRGZxzdhlPfCKO2FUfoNYeQPhVH9QBjljwuj1IRRkPBxsykTwlUvplorbVTUJX9cG4VVG/lVG+Wm"
        "jaq0UTHFEu21TbGKw8mdiT6gNnmsjbbtdbZ+4WCvpN0qi8LHZBHfxWY7eCyL6oEssh/GPVZFALvK4CyHpYM2bscDRbQIGQei"
        "yJNo4qQpNA1UZFP7Xaz9IMLZj3dNHBWJI/02cpz0kwH9cqdpI3dMHEWVnV5uqG4vjyozwiN55PRafq+M/ANlFPfKSMauRdik"
        "R5jbpKqpnUP7RY3ojgO4ZKMVk0llr5JgHgWu/ey78LfRZIJpFUkTr7pVJYVVJcXHKqnqdWuKv0slbUdR3D/Z7Kkf2ez5XG+t"
        "mBQlYsIHP0PQj49anHMhEJLh7mmmgfCCGiigyf1/OOB/ofnuH/wmWA0="
    ),
    "paris_fc": (
        "eNrdWstyG8kR/JUO7EU6TLPfD1nUwRf7ovDBux8wHAIiwwAhPLSk9PXOrJ4hCRJckTIVsevgAphHT3dVVlZWTWvf737/pG5W"
        "y6vd6exiv//87uTk+vpaX3u93n46ccaYE4yYqd8v59d/X9+czowyKiVdispV+zz78P58vtip837fd7v1l+0wbxPtMNNivd6f"
        "9ctlt1x/Wu/0MGD08vJq3m//se3PL+dXe3V5fjrD9Df2dOZq0jbi2J3OvDHa4/grrnc+WV09ThxPstPWzdSncYZft/3VbrHe"
        "rk5nq36/vbx5YzFLqEXR0m466bw12jjVOVO1K2/vJvjt6nIP57/s5tt/f+6H+b+uftvNYehuv/6s1ovFbr6H1zO1239dwjde"
        "7ob1cr1998tisZidPBhpj46Mjn8cfHIIwFFAFhMgWVfXAHG16HqLR9LxFg54GP5qcPT+zJ8Nz4VjPsKRwY+RHrbqfEsPnLgJ"
        "jnb8Z0BjOBvm5/YRINqko8Pndu7n8fFwcv0Y1m7hF/7I8Hp8+MC/x8NdfnYk9UuGPjH27LgVJRwfbhZ24R4PP+7i+XC+mB/B"
        "ux63ZbBDHvpn8vXMnpXn8/V8St+ibb5LXx6PhPXQz4mxzuuc/moJ7BL/ngvIcAdIclMGQ9PLBEjw2t4K/HjyZwDEmFqG4ZmY"
        "mD7bM/9cTPoRkwRdryMmLt1pfHA63HJkPPl/goQH/fIAkrOZGm7GsgdFGL5KrkRdMfmWUOnwkkRxyeQDEDBTeCkIePSoZ9a4"
        "FOtzRdL0ZuHOBYdDv3GB7dOH95/7/YUCBh9T1jEom6qOdTCdNrHTznVIF1PhVAod1MOXzmvXRTjcASAXuorMgqs6y9GOh9ap"
        "qEOAwujsFVBwaejQPBWF9qED61QwumApwhNBQ6sypEgVDFQyqzzEAdmNh4gAwGUawxbOmjvcwJT49p7HAU8FlKHOBV0j50md"
        "x2Twx3fUPRRujiuo4I4Hd2q+uFwu333ZLt/80r/9226/Xf9n3l1fnu8v3o2RdQE1f38Xdzlc9vv5m06nhJgHeFbfEuc7PLEm"
        "3CkwtwxkRVFYuXYBXwraGwEo7VXe6+C7rAGAXHEYlwTeEMdD7YMyHfGh906gJ96Z4bE4d+JcQEEj6oUDfOwChi0RSayE6j90"
        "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"
        "1nUprpadM8IJE6U4hR97G3kNMPn/jnz4L34KaBY="
    ),
    "angers": (
        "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"
        "8n+BR/8+fPkXa9Cpow=="
    ),
    "lens": (
        "eNrtXcmyHDd2/ZUMeo1kYgY6JC3cGy2aWy64o0qiqiPqmR395FKbDv+7zzkXOTyqqKHtCHuRm0cgKxPDHc+9wA1+9Xz/cfrH"
        "0+3fnr9+df3pp7/96fXrn3/+ef45zh///uPrsCzLa7zxarr/9Yef//XjP75+tUzLlGpd5hanknyfQ3v1zVff//Dhefr+/U/v"
        "3fPHf//75Qcb7Bmjffj48afv3t9u7vbxx4/P8+WCt59/+o/bD9/Ml9uz8//54a+325/+5cOHD//11Wv74avXHO6br/72/qfr"
        "9P3Xr96EUNscMF8sy7yUP7cF0/op59Tm7rmg0PocK1qh+Tjn9Db4Ntf6lxBbnGOblhseNz95PJxCrHEuaQq+zD3fQ+5pbuGy"
        "TD7VPNfmxvihxoxRnabPZYo5lbm0m/NLnXOccsdi0ClzdmiH+O7VdLm9fwYptbVXrw97SHnBCsb6ONeSl7lXl1KefG9ljt75"
        "UD03FOqCjdW/+Br9vKQJz9Pc07c2xqdXk+j09Ssj3ffluxJfToZt5zn7qXjMluKf/eJFnxw5aZxCqXPIU/K1zy2vXVvb23U2"
        "XyLIdPM5gIRTit5jyAuo0UXJHmYfXGp1jiBNadxAxfrTlAPo2t59tsz2nf/e/3Bc5pOWWSP3NzeX5pQdVvsXj+/TFDF76/eQ"
        "uEbjTtBcFcRaQKSSwAVwMWDVXEICt8CdlPU0zyFNaPfi1L7oc59dbW324zN0IeJYetj6Y5i3Nv2nJzeHAE5joeUP0TH1XyNk"
        "TS8ICTESIesjQj4FD2GOLsZlmX3dZKdRdvDpEJ8wxCcM8WlDfOLn4vO0OKxomUv/1hb8NpUAClFZMGvXNtot+BDY89COlO41"
        "LNCBTy/FrEP2Oz4IPYKP19A7xPdGGXap4/UryIkh46cnLBDsSAmcuoaK8fvNY1yXln51oeOl9AnygB+yKzFBC/EtONmgyQXj"
        "dKjz3WGdBe/Hsj6tkIT9MTbT7iDOnNo1loitYS2puUgJujoYD5/BUZtmquBlD1cRJ+DFyjXXiuVUqHnAix70hKi0BKsTrj43"
        "WI07PgdV22VxmQqN/UWuA/aEGjHaz2xjw3jDnuMvn9/t4ytGTPmWwpyri7AmvUIesFZHIYzceeN2qrUKBL5PC94kez0FxWXs"
        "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"
        "ezswtEqfz4pd3F675I61S+5QvOQeFC85q4S6WW2RlexEVXWlchuXZrGJ1NfrWOPSotlG3dawNuxTX0t2JgmOKnYYffJoWhU7"
        "TkVSa82OBU2sYnoTQ9a1bFXQvKhMcqM0STU00sJDeY0b9TXdIl7eCl5rbNzLIhveh+AdEWVTL+NIaSFBlr4TZ+mfEQdErVHL"
        "LmtpF1FcW5Ml8o92aj985VrdFQTSOw81JQN2UOqG7bPksEqhwnUtj1LR1DQ4YHwpD7g8SpqwYF6Gsfar31uv+6CK1XtdM31R"
        "P5hvwev+hLOKwUl1CIQtxwLC/5sS2Q8fLnVZ/t+XyH5XffT5LJE9S2TPEtmzRPYskT1LZM8S2bNE9iyRPUtkzxLZs0T2LJE9"
        "S2TPEtmzRPYskT1LZM8S2bNE9iyRPUtkzxLZs0T2LJE9S2TPEtmzRPYskT1LZM8S2bNE9iyRPUtkzxLZs0T2LJE9S2TPEtmz"
        "RPYskT1LZM8S2bNE9iyRPUtkzxLZs0T2LJE9S2TPEtmzRPYskT1LZM8S2bNE9iyR/d8okeV/k/vNfwM5h4Wz"
    ),
    "le_havre": (
        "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"
        "LQ2SxzZqvG396sNNnwvy87exv/0vW9scoA=="
    ),
    "strasbourg": (
        "eNrNm92S3MhxhV8FMb6RLoBF/VdRoiLs+73yE7Sx5JJ2D2c5TXG1fHqf7xSGHHLtCEvrkHTBnmp0oVCVPydPZoJ/vH38cfnL"
        "/fXd7eXdmw8ffnrx3Xc///zz9nPaHh5//C7u+/6dZtwx5cXtp8vx6uXdT4+vbq8eP766Wz6+ffXzvz385eXdvuxL2/3v7k9/"
        "/HH54fLhst4e/vzIfJa9ad3XDw8f/uNyva7Xhx8fbttx3C0fHi/vbq8fHu9f3t1fPjy+/cvvwhZzG31hxZUvfc/LmvsW2hJS"
        "iVv5vZ7w0+XDm+WHl3ffpzA2TQh7T1s71lDyVtOyr7HvW85riGXrT1/8J92eXSvL85/K4duLnuzvdfHU8PTtvGVfPC2uz39N"
        "6/NJ6W65ffjlqrO/fnu9vvgXSfEPjNYHSfDth19ehPn18c/XVy/ePbz79Orx4Q+3D48P/+Wvr+6++x+PGLbKEdOWG0dsfUtF"
        "u8hbr0/f/AcBeFpf/Gs/f12eTyoLU3xYvrY5tT19O+fsy3zefEyfl/P6fFL+5rCvX7/+qw97vH08rq+WQ6bk45a75fjl5d3a"
        "97TFdrc8vryLNW0jfH7W14sj4vH6VfqrHnyO15/f/vDhzYtt7y3n0crT5evbd6+Oy08vHh/+/O6H5xf/8+Htu6+v3r/98Orx"
        "+lZ/XuSnaz9cbm8uj4+XX756FlcfXr++vfrwYn+69nm7X/nD7bhcX/0uyAl+j4S++/GZSYQgzdVl1C6DvCCZJtXoz/SbsJay"
        "Rassj2vSlx2Db/Kmf/315KVEaXipqW7j0/8q3x+O+Drl3yLf8E8i2C9AUz6jTDHE6I8gRqJNv3/ugfch7VuPS23g0Zq3vS5l"
        "G0MuufW0RIntPkQUEspW26rZe1sbF5KcUTcMzY/6ectxAXz6VjRt46cUv0wKQjk5adlC1orSk9xOU5OmtiUzK8YtJC4ObTVu"
        "sa9B13mOPFfrBJb2xva5RIxrynr2sW67rm+trtK79L1G4KHo46phkEXocZeyTJkIP+a1mrhTe9biul0DbVDH0xjIAPFsilpZ"
        "i7WynpeDFkjCxq0P7V7wJSmNtWjqVdZYdUKtG9hzrppaw6JrVVIoadHpAqPBmeM6tAajVcfJelh4rw0XodhWO6eQtQsXMfEg"
        "LWmnemBh71pZv8Srjsfs1o5tZA4m2eEeW+NIEVGUcJGsFv6dx9fF1A+2xkQtyfI5rlXC3AZ3D07dI3osunMwSfqt0u11xf/0"
        "oGPjJLtweBuyiB0hSTQ7ysjAqnRjbRXdgVQTa2stluYm1MK+BrIsTavvAb12AX9bHX8wjGVIPdpa/3Rft5axJMlQljQkNu23"
        "a1bLCKZoxHa1J2E3x+F8UUuFyqQ6J3U/cWzt0z3nFeBrkQNJYsAyQnZtfXnTqVz0nSCljwlBcidOEMehFQfS2/M6/WPrWT9n"
        "/KDmmxZR+GwaIsA1SOTxYLc6Oqf+7EDaLFuslV84cm+YrjfQK/IpV+ai+xEP6y3gRAkr1M+skLDMcMn2qHZqG11LJtLXajOv"
        "moKMolda2nRzhMi0nhf7QeGuivtp+pAhWkU4ug686nHYYMFsfDd2WVFoQOx7+nS/2mripBoNR2/aLv7lc0p12hgPy1zUESsj"
        "ybhgVbU8n8nF5bzY2FY0Qggzztt3NC8Z86CsI7X+6fvQQf4xMOZr5gQ6dJWa4Rv6JVsae9IWik4kDJRCEWoHEbQHhIntlIjk"
        "M86wFwOPfFMyad1KGycWoiQZa8As0AVomDHv5rMWbbvmi8SNyM/ohBZk3Yc9WDvag6Q0cKQEv0Ms2r5QTJOaFtWxccFVQW1U"
        "WW9m/7LhwFYEFolpAUFpG7ugWxsHaBNegKKt1oFdTXUPTtV4YLRwKyg8hGg7vIunrEbEDMwI+5s0q9+q/QK3qPaV8zhyug4W"
        "H2UKeaCLbjtSDN6gYdolAIID7EKQBBbJQyZc8EQjXrzk0yKnDWsj2oHNPtuPFR5A/GGQQaIBKBvdrmRPrtaStiZf1Wo2pbka"
        "5uaQcBACsIE47Ux+wcpBKJ6zIwHuHawOuXPgIJIjkcdwMhBAsc2euFBtMLUaWzuiVdAoVddtXtmWsMebVgBDgDWh9hAe3QNC"
        "A4DFUQbkHWsopqfTqIeAXhejTDCY3mOB3h9mL3EQYMSNmV2WjYgUWaYSKmTiOIAMhcmV0KppTAZVZP+gUIBJCcWmZdklcRgc"
        "oVuAK67OVhygWC9M1GwYquykcxvWhvj4cJws2bq0w4sAy58Uu3VJ4UnC4+klT/aBApP23YkarHjRDvHQL5HbxoCe/e+zfThC"
        "puVr7INbKFbbcAIaCJYmkFV8wwIr0W7QscIue5ZKKqqQfrQfGxV31gwZwKqbaRFhwnhNlMXVJUgZTku482lTHeFWzhyA/oyH"
        "tPqraNIwvkSOBg4UcwoEnAwjAHjldnFcAK+gs85Z2Q8/lH6f44xuXa4nCIBzDAIsOCA0kMYybtcA0QMkYFXCBg/uBNtkalEu"
        "3wowQygU54iZwbDEySPkYCOUJtJFpIcn2e/GVDT2+/Vqi9k5wHTM+5Eg7B1PyGAH20OIQhHv0zEocD0AtELSAf2R7FL+lfNJ"
        "lQ6ZOG2Mk0clpAgrhSciKx1TwkGMGgwE2ZqDojzz2xUlNqP+iPdpGit6hPZhAJilUCKRYp/Hj8BwIePekhmvbteNwkzYtPYe"
        "gUbilBm2LKJheiQ82F24VqeufbIJggnBvZoKA6TTjPF5dF0Bv+RHmnDbO4fxbPIyyKuujWbcYnGQogMHJrIOUwXGrbhoQEZU"
        "RsSGrCKbcvSI4T4FnD0e8WQZhDtDnBknAh43zBfBgzj4GSaHrdRq9ik4+XSPZ5i7S+OOLsXMC5cZZwQiW2CbmQdolywPXyJU"
        "gBHN/Nt0iOCvmKzHkQ/GwywgEnwHpNrnDJBGyeKiw2Cf7clgpmfUGZrqaaWB9AeobGwsZlNZyJpcDmYCI9K69Qp0ZQNRQUTa"
        "Hfz1033qkKiMSvVQDtiPgC1KaHmZbpdNFhxgm+G1Fg5KWEjYolkpskxTxmD57hSD+JJN15XsJGZJiOgL5ovirqtrIzxWcsGV"
        "wHL0phA6irmyszKOjomD0h3W7EwE0E9GNkhoJo4n7MuitCVm+A7k9grP9UUTr2haksEEYaGupiNtE72YE63XYU/b+r14TDU9"
        "HOBYxlgb2RBgaTQwBw08KZFvOgU8p0EzJrHAQhabwQDTBizm8zTyDTtXyNA1wic27eCmZ+OS/QBvYWzTzFCd7fdCSsi/p7Bj"
        "7wrjMD807V0zpBG261zJvAtjx0yrMyBbIia2G3w5MqBWnGabmNn9ZwlqB4icFvvsYzJpwC5NXhSfctOKdYr+kDHO0wI/0BMn"
        "BOeSk/yQRF1JFMx+BY0n49E0iVoQ3MwjxkUfDE6gtqkGEo3gLeCuJ3gHwB5SfqZA+PmTMZ+sSWcdxMIdrFX2mryh4mcbcdgK"
        "vHl1blOkt+DSgZEGvIikwSR5OFfCwBCfdh9nHhybPYOkPftpQliDXcSe4uSFZPPOHGb9whyhIi4nldE4vJMCAYouV1h1zncx"
        "YOFKAucxyyWe/KRJIjteLW8Xz3deEDAix11jKHlpJmqB1QVrllFkKhFGky56hSViRrvT553tuT6JolaT9W5Gu5vfA4oFHtJ9"
        "ZljMN3nEmMSmpiPPVM3krZrM4PJok+wEzGwuoVAprc7gtC0ddHfBIcATB8STu9kxK8z9NlALZsy5nFAimDJjEPAOTEN+l2gs"
        "wqFSniwv7Q54DoVxBh2SuPdoESO0mDByKidjmKOtYWY0REu5wnUGPeUMuzncOtUQBOPZ4aF9U+XAXbnVrEqqYufJ6j7hEpln"
        "WIxNzmSjTC+SdYprOe1L8Uy4Ae40dVywI6MA4BHmPU7BdpNSCL3V2kgbiGplTLsDogtc0xljm2UWKtlYpI0/mNcOMeTg6tOX"
        "qtUyCz/deO1/T75qyYaDdGj6mkiDeVe2mzTLW4zVwBOy6R/iV1YcOE8vx6zGjEnYcSg2Cgp1cCROFkb4AZ5tmJWIGNu9U7ak"
        "D+AIM00Hgo9OMiwzx7VuzGMb0lxAE7XOspJjT5Fpzmg6gvObThpuYiUAIS8h2FlzaVYbdsfF4axvdXbK/TM/MEKStm/ZvB4D"
        "5hnkXPHAXq3ohLWLADon4bdx+ZoJ1BmKHOS6/32+3szCjmyZVwg2sKG/CK0oY+dckG+B0jhNVbZv1BE9LE4Rscph411de6BK"
        "Cyu9YV8w05U8CA1/Q8vD1HMj0Suf7cAngmwQztBldTEQKh6DE7yCmdunBc2NauTuuPfczEzy06xHfP1MV5tKuVfYgpvSmjlm"
        "QpKiMxJHnTALUtGVg7n6elaBIzpzgovXh+HyIhSlzIxcV2fui+dQbXEpmlkZWRaz3nqmauy+UzlwzcX3p29TK5sBSlGgdy1a"
        "53e1wwksWuuz3kZEwn+5Izmnwvtquocday/FDTgiWnEfyZzCtXVMyrWseNVUF02S6X0xbeozT47OSlAPrDXO2nG2eQ7XJM+C"
        "3EyzcTdge/eatdqBZnWjrn4K2xQo1Vl+3U82Q9BkW8PquB94ZCL/XRzGZfQQvjTDFyBqR6AK7oqkwc35Z4Z8W43d1ZS5h2Cb"
        "GpO/0ne5p4ywQ9nGWXFajQLBPHYgFvjn9HqnH2kevnwTv8hMbVWTwFPlcV3NVWwX23V3v7rK5phNzbZjAfXT/TwR1nXMQnN0"
        "ucaFiDrFgcLqrxLGMsv23Ql7NBKmWbgpNlBZS58luJDXkyQHcoDsNNck95om9Wum/K4c7+lME1wA3eIUpdSnU12KSVl9Sq+N"
        "4yRJ5YlrLrM4l2aF7nMJbDnTzupkwrXStKARDoqOltkIm6VygxN7dP3hWedjlk8m+JjszFw5zSLVbq+LV/NWx+QDvgDccDCJ"
        "ZEeHbmcsJwZxhVGBIEQXBNazdWJy4K5QdOKOI8bf2lD9G9vqX7W86CspF1FkBFfcJhmAxHtkCZ6ZTSkpDiQKzQzfzRhX71xu"
        "a25O9au7JABhIXWwF1MhKKsr0WHyQ+HR+zBToBkB8uTi2dymuEdExMR7ZhH3mcooaawuDqXZ/R6TtLsFEknjnISkaW/BKZgf"
        "GyfEaf0x8SY4VOXTXZykppkUdZ4zDNeBAnx0OhWc4VPtM9GbPbnkXA7gWavc7/2Z5pgoUw87usF72F2oerQC5FYfI+wmr6FR"
        "OpmfEwCCu3rctof32ixITNFyC0ekBkovqOykMQ2WRJWtUyhRFopDR5doQQoh0DFZTnDXbEANXN0lL+9zKMl03jKQH0UaC4qG"
        "vbisZfNNwSzWlZoM1C91NyQC6Uvrk+B3ZrjnprQmw/Myq2nNMHsKEAZXZTsRWLSbvNP4NStY6JAMxQ0s5XPRDRIL/So7kgiO"
        "ym19c4VChkUByW2EZSrIbc/dVJEejel5WUywp482iCavOUAbC3g7h9AB8KZk9/C0zU7o0PHjkmGva9aJB2No3O4+A2cET6ur"
        "H3YBcw4XstKvlbqiPu26766I5xloqSJ3V0+lbHoTge7p+SU5PdnXGk6WCasmUZSYKLNA3WYRsuFuwQUIIxgvBUBW6LslqgaN"
        "SjiGxbn2s3E8i13k1NiA3wuhHlPct5iZHOWJYtxc3WnQ4CKlfyZBozrykpDP3HAnOCnuh1kKo+vxHn+dBNil42OS0+zix37W"
        "6iOHIB3R8KLc7qkoNchslLPTHddlfUYS3zLTmRyshA2edJ3lQF08cB6zpHnB/XiH+Fx/6+s6/w+AG6nnywmazJhJUtgloJvP"
        "deHkjEZpz3C4Blk0nyQF/Kjtq+lxJqDjnyCWfB9FDcVAOy8LuT6rlG53M5RONzHUrCyT0FGbOWaxL84Sf5zheHLrcpbYTYdd"
        "Hm7mdWCGW9lyIMJIWt2YNod3hSZRyrQtd6I4SOE8PZzvMfgNAZeOsjPAOhNATGZuxYEJck9e7NKJbH6j55Q/9wF4rMgHk2YQ"
        "6mxWBMplT+fL34Qhp07PolCHJMEo2YALA8m1yXYOXQbh1S937lzhBBLLbHEgwNUFgjZ7Zh2BSH7NRWEClctUnWoZbwwo+FA5"
        "dL2zkokOWraCKarg6Snu7O7VJ2qWR4S663J26cRQVF1/6+Or23gDbxaqM61bMgZkSHtcKLvKbOntO9zEWXFw+xZIVbRpDh8V"
        "QOB1unUGnnbyXqJc8RsNWqo79vD7bPCRd1JCrWD8Xmd+ORs9fg1lZ372evUsffc02+UuYVeXKvps03iL5JtYxgwiWiCdr//Q"
        "juTW2twIcyhP7KBpwjAv9zi66a1IQnKxKh1y1cHyWcCqTG1APqFIInbJi4yOKoKyHZORXF3u9+fZQ93hN4GyRT/O+Js41Nqd"
        "ZQ8nXI4555fkbsdOvOkUX5RL6O5K8E+upNDaDcf0QFhIdfCoZ5K3FhpQl1RoU/DxREnOyNEO91vd8nevBq2KeIX5pg5adxrv"
        "PbKedMsLMWGO3hOxKKmRO9liHJccHuB71qLZpIt0rRA92uxPusRa3ZxxnVxQ4Rp5sD/Ky8dspqS7//Nbqf9wxMzNRckm6x7t"
        "2E1LJLyGUPbsRi41Dw9vjP2bB/PiseNqY3m6vMyfyo3xuY4v/uMj3/ep+S2IXmV+sE0ALuxG/+zKx/nFf9Lt2TUyrmc/nd+W"
        "bDZ9fpk//XvGkQMPWb48759B0ykaenb5+9Em4wwuIga/tpO4NIj93cFmpFmZBqJaPcdECHcWaZTas3DDGE8eH6i3UbgogC9Z"
        "BLUPv/xW0xxBNmVnbaYJpc1yxfnTKDcXasByT3HuTghzwQVWPUcdPjwLHd6ofqH+UtKcE4j0/h2cmCWRG+HNFaacnoaF7Ht3"
        "OTJwNgFwNGunTgOYIIjdJRO7+U4CVs5R4EWL2zoH5rLh8zjB67OBzVthv8dTJo6sjBW7SwK84cZLm7d1vhdKO/f50NGIJIFk"
        "yG0L9k2VmOJ6rGev6RxFx7Kd09D9HW7kOjV6Nn6DvQe/Lge/n/2i+YZDpQ3WP67ChSzR5PkOmjLxbhrfb23SBWhE9xtF5aPw"
        "fbxRQI28n0LkaOfbfW2OlDNI/K5bDViRS7CM3nC4mUvPjdRZrZkjkoMbLQczgC+DYBPLvDjnV2RaP87eg8KJA9zqsD6Hikoj"
        "3aILuHm2I/1ej8dvRFjirU5Dynl2aBrNrnPU6pfRG2Kb04fdb8XHp9bu07BOjUiU7ro0hG290DfS8DZfnZkxE/bkl1KSS8PR"
        "L0Ek9/WSa34e/wo18xj17w+cULK+tEgMf4Mlpfwx8Y7v1V0297g+Esnr1b3v6l4DTZNZSAk2XapYSDZ9JN63fLXiScc+ElZK"
        "vPltLvfjAiSHCgevOL9JROhrnnbAm5z4GbU6UYw5RJ1/Y9z9+wqV/+Typ/8GWLj/aA=="
    ),
    "le_mans": (
        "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"
    ),
    "lille": (
        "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"
    ),
    "nice": (
        "eNrtfctuJEty5a8E7qwjO/0dMVALqNGGi7q7QS16l5PdrRSQVIuqVvagvn78nGPu4Z5k8UqCMJsZXBYvmcyMh4e5PY6ZHfu7"
        "749/XP736/2fv//+l9tf//ov//13v/vb3/52+ls4/eVf//F3/nw+/66+45fl8U9/+tv/+Mv//v0v5+W8uLSd0uL2dEq//P3f"
        "/cvlr7flz/90v//+l//mg/uzP/+y/PH3v/zqYj6V+t70fXV4+6ms6bQt/rSv5RRXf9pWF08ef6x/KIt9f9TXbqu/r/Xv9a/8"
        "fnFuqV889xrqJ8K9fqsfxX94U+FR6pc7RZzpFG/ujo86fAv4lk+5vu+2Onw01L/okwkfxvf6UuT39Kg/3fGGk7ud9vtpr58N"
        "p4gXEj72qJ90l7xkXtAZB/Cneth6AnerH6qfx2+Blx95cJyfr4RbPXZdgXq4gmuq3wqvvN7yKd3tbm46Qn19r3fjuXqhLssp"
        "69Vkb6i3jaPWP+Ka6oHxc6yHr4tcz4yf6+H2izvXB1H/8XoXnHqvS+03fOke6pot+bRdz0v9pFtwpUtdtvovr/Xul/qk6rHx"
        "QP25vuTran7Z9qV+6ZgulmWL9Q54CVjzeslbPXH909nesrodR4XshB1fOjUOGs5XrFDCnZ5P9k63QUzqlV6287Kd25mwXrHg"
        "WtdYpSHVM8atfktYu/oHXjvuCJcQTfYiP1slrt5lxjnKXbLiTvnmAtau/qE+hHoHya7+FK51ITMuLJrAZpzslC71NuxyPITu"
        "Wo+Vcby1PqUqoKG+Ld/5XveGS9khC3Ut7/VpQypx3CsfHYXRmzTWz93xpMNlX/b+ZHDqcjVR5/nqyQJOdvN3j+2xLZstsYdM"
        "3Ov/6o33g7hFL+MOdCQck5ckua+nCfUa3Rohk/UEi+4HuxXH3OpiLVoOLAi2WKpr4SGcw97EUXI92nHxeKc2Ik5bP4wbwNEd"
        "bmDhRg7LKV7iEu0j9T2Lx9royuq1FpyGj6s+dPtDhjgt1AF1SSHwedEKVuE9hW8eQl+fcxMayNgpXp1Wb4GQ7lUUPG8y1EPU"
        "C6sbY8MTW1K9q7K07UItdkpv2IylXniVyvr/fCiAukg4RoAGoAjgt+0FkklhqvKHp8VnXB+Lw6NvP+HoK8Sx/1AfC5+6p2Q0"
        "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"
        "P+31DGEBGoRzubzu5wmgNN+t/vnL8WKoF0RLp1Jtq/y5fBBavtGpdKw+dKi+Q7Acvozpcl/1fWSZIfCB+dzJ3IT56bge/Kpa"
        "ZrvM6XMPoduWIbfJPZFUbvZBXJpeHSx9iLbI+TJ4Gkybl6kzgcacefq84au9VuXOUlZ2JEtyfLA29WF/p3oSwFQdmC+jd1P9"
        "ir3a8steF2c/MEdi91Wi8NXSs2XZn1UtK1DrLf/4dTur6PpdqcD/SvslxV/46/qv/3b/0+9/+dPjT//8lz/+0cqYsNtTvf6r"
        "jIVn0wWsOisoaUt3OpIs5VhUTZAWlp0kVrAQJLVKSyhKNlNAoaiuODE6O4A1xgQ4oTM0nNEKi4PrDng7bZJEfPLagojCFG5Q"
        "WebimQHhrvaE5KqMwo2uH1hZu8GMM5YmEELLP62fCKywzPV039UV8B+tZn5XJIzLelfOPEE0cNQpNX/4rLwMMMPiUDk7wPg4"
        "Bc7f/S/66FCG+K/lp9hBcUD/dKoJZh4BxOpZa7DSSb8MHxYyKHOE3hcHlTa5T9vdSRdNf4EXNpSgAOipdr8qnDA9eiawANgP"
        "aTM8diX2UMP3NdDLLNbPcNmqeLUdD5uEcuZdG2+oecFNBiUY4sZ/dkYijeGe8WxYgz0meGE+ypvgC6cum7t6bvxU6wJXG7We"
        "3Sulj08NsK9PEGq0qhR5bZeqQcORr/ICwBbXS0LZtnBIEFuUTuXHTwXW0ylM9dF8Z50BSgTjFQKAkuEaXdUw1z+cUtPwV8pn"
        "UvYampQFbqBVTQFs8uByKYWeRsfdekrG/bwIy+U29tyxhGym1P9GfJW15RnXx+IFITBO3sOO7UrAmIsElVcN/26AkCqRojlv"
        "Xz2ex9meVn7xWe4OUiFFNRMn/+n+CoHLmMdGnVVJ77S0kBr15ribLuqEV4e0NAB5Zc0UrgUFQXnAv5A+gUj2AqlFZzki0KWo"
        "rnZaVKZkuovrmBD3aiwZClvYsASX7NOHDA8uqt6uquLDj8LiuTe1/KgaWN5IUK1xq1U82pEcjYG7B2uwO5xcv9C/ZQEiDotC"
        "1zlNv35aP+i6HqZOYoZmpZhpU0sLX7W7ZHiCvn+ny5kFVjxn1ribvhuoQqzlvT4G+sug6NOdghJHz60Srd6L/ocbum9cd+fi"
        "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"
    ),
    "troyes": (
        "eNrVW9uOW0d2/ZVCz0vyUEen7lWGZSBRgPglSABh/OAXg2Kz1ULYalNstz0O5oPmO+bHZq1Vh+zDi9yMZBkJqCbPpU6dqn1b"
        "a+8qfb19fGt+uVu/3768un14+PGrFy9+/vnn4ecw3H94+8KP4/gCLa56k69+Wb97/9/nGrrW2gvdvTLvrl9evVqsNz+tfvBX"
        "5vHd6ud/vf/l5ZVNQ2gG39G0FoexGufdOKR89c3X16ubrblePCzs9v6nD8tVf8UW77i5v394s1iv7fr+7f12WC7RGq9ZLT78"
        "+4fF9bvV+we9799Wb3G6uL7/Yfvu/Q/v7+/efFj9UDBs9/LKpaHw0L+8ys0N3l2Zv+ByaHkoAce8XsMQ41UfwvvF3WrWo0GP"
        "pvdo0M3b6bV/fv/uATL7abv68PrHxXL1n+//vF1hcNuH+x/N/c3NdvXw8mq8Mjy3y/v1/YeXV3+6ubm5enHUZhjjcat8E1bL"
        "04bOHzW8Xl2XN9enDX04avimLWoZTxuGctSw5tzGeqZhPW7ocxzP9FjCBVN2R23yIr7pnb041O3luq5d11Rq813ZrcQhpK7s"
        "DCPgHKjs5AKt7lll1y+h7HAqx3BOju2o3bK2mzPtvoAkW5dkhKvs3GZ3TEk6l8vQyiRKSNI/L8n2mZKMMeVanp38eDM2lz5r"
        "8s5Ns6eNuMmOxkZ1yIySG2Ke5p7D0MLzk2eXnzX765GfM17uLmxIJzhsmPk5bZiOI9Gq8vM7efnU5tN1M3bdlDDk0FWTyjiM"
        "oetmpw/F80lPz+pm/BI+7o+j6s2Sn9OGJ4E/8XNGLxeqJdULFZ0vs5yPG9gnKzHu/AvxOOz8y/XYLAdLQ9s5GJTrL1Bi/CPi"
        "9DLzc8YTjnX4xvPzrCifmn26P/guywyYyxO/iePgYhdlzG0vyjL6IbUL/MF/CVkez30F3nKO35ywlhU+1xeQkUXFp/xOYer3"
        "0Ex4BkPHOtL5qRo/RoWwZ1UTPlM12dXwJv0RIJp/e/YtNPl1J95lIEA+N/v8mZMP1/nNwj0/+THWmi+ZvHKdr24/rG7w2Mci"
        "3cejoJ18l07q0+S83g85dxlVVwfXJueF7KCRC+Lgi8t1lCa+jOCxB9OAhGhKjgpI3pj6+yuuE1mee3/6IrHjJHgs+TkTFE6i"
        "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"
    ),
    "psg": (
        "eNrNWMtyIzcS/BUE97I+AGq8AdnjCPu0F1/33u6RhhPbHA5FWrL19ZuZoESJvvngcWgGROPVqKyqrKr+4fj4yfy+W78cP2y2"
        "p9PX25ubp6cn9xTd/uHTTZim6QYrNubx893Tz/vfP2wmM5naXUyj3fz4w9f5tDUfP2x+sSW7Wk3OLvXFBu9aNZON3ZVqfHXt"
        "3FV75IB5M/C2tZdJexmwbwfUbszH+TTb4/63h+Vu3P8IAe73+9Ov87radf9pf3TLsjHH0x8rVtx/Xtfbf01T8nX6ng92/3Ve"
        "Pp/+uPXj8eG39e72y/7L893D/vvj6WH/Pz3enfv26fPH0/bWu5p6rL3EjTk9zF+O9/uH3YeNuut8uvu3n4BBMlZQfLe5uQKp"
        "BZMbwJtjccWoIayTDcVN2fjJ1W6u58YoV6TrOe5omspLcT0bNb64YN7uUv/ou5u6ja7FMWy1mY192dHsmMEiTGv962jWKt3m"
        "ZZn6O9zCpTLH7CLUqBZD+IO9YEE272c4N1nNXKnn/v7+2+hmZ2txKZoC2+rOF8gP6FwuaHo6WMjnkg2u4jHvXM42u36wrkOX"
        "HrM9uNJWi4YgxjiHZPBvyApvAIqAa3UeZ6Q54NhyngTQQN/FsnqXG9eGgyfWLkBLzkeLueddaNBsbAtXYiRwX+V8NcnFzEee"
        "EDrulBe+jTJMAfcMzUpXlbPJeajR+Y438ezscUgrLvPEnnHExAtPBW+aInu8U9dVCvdwebK4tKsRb4iJp+HYFtCEuFIWWNLs"
        "aZovNuo6jJrnFVf1f4xjuw5eYJHj+CJrDbAyl8AcsBecFyoxwoqgB4gUiXWjrHFBM9CFMESyoMOFNe5smgABjisZTepS4Ayc"
        "Df8P/PEurpjCStXAlbDxeZfZzRgBjFQfbYGPzQMXX3QP44ehwACEQKpHPgFePAD2utKLoB5P3RWPZgoHV4B6kWyEageXSrg2"
        "wI9b7G5X1yNIk9/y4PYMR6v4/W9pLm+DiyuV5jPsxbchRsQ9EyWJ8vNFCNLrMI7X5dGJ5BRAQbTiAFYXZ29Li4mP8Px6cB2i"
        "yQCo8gkXgHFPxAi2GXFQcynMNMbwwlRwQYuTKXo2mPYHoEc1YwYhIv5THP4XCxpGxOoJQi6UnHaVCxrSWiAmGbCSA9scYCf+"
        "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"
    ),
    "lorient": (
        "eNrdm8mS3EaShl8FVnOZOQSI2CPYrT5MX3QYXefQNyhFMmWTqVIxq5Pqevr5P49cKovUmDTWSxlFAYXEEohw/313/PFw/DD9"
        "st/9dPjmbvv4+PPbN28+ffo0f4rz/ccPb8KyLG90xx23vD38vG7efXP388d3h3cfj+/upuOP7z795/0v39wt0zLlXOceprYs"
        "d3/648/r43b64Zu7fU5xbt6FtMwxuTj5uW5cK3NPU2pzcz7VOdTJ+zpn/ap9jnEKS5pTcaHMrU81zC2ejn3yczgf12VOem9p"
        "s9eFObbJ5zYvgR852o8ednOe4hzCIesgzDlPerjolC+r74ueYbfYvzCXqnfPvu7C3DWpOcWNXq7X6GzTkFqln5uutLnmNbU8"
        "sY2nfehz08vrXPsmZ01K5xbv+lzauBidXZyin5fkNERiuEWnm4gzhnY2tL3f8f6Ddjpa5lxtfs7mt/FzzG4untVkx2quR1qy"
        "d6x5M3vd1I0ewfWxBDs22sRpcZpW0J8u6g96wwOxqrsY5qXAKZ3qYU56JvN+Y5F4AIvqX+6mH9bH1R3u//oRaICggyD0/v7+"
        "8ft1t3O7+w/3h3mzuZsOj3/b6Y73P+52b//t/fv3f+DI3QtSPz7+7a0fPz/+dffu7U/3Pz29+3j/h8Pjx/v/sZ/vTsfu048/"
        "PG7fprmEVOLd9Phx/enw/v7jXkBbHz/++Mu/iy78Zwxx5x8upTL7OCVNPef/uHvzDJ9V60zib0+inCuwXTSsq08FwmlnvHWi"
        "PbicQz5o7VOHFHk5YSEK06ExTnM1zrWAgpyd10mfx4+D632uYsOc0+mCswsbFxeILL7biM3gcHN80FJC1B3d5uFsHhtNzIkU"
        "SeeWZlOH/ZUJS6w0G9c6bB3HHvEUVp3kJRZhqTcXdM4D+Tgverjo9j9XCWzXBBfurgn+T6UiM6cfPhawZYKXxuDTGPzmxwuO"
        "++998fl1MP27k1LyzUsY/lwAuettDknKxoswSEnyUxVjxHXQ/23MddPmkl3V4vrEAFq8ZKqIvwwgiIj1PbxY97u11OX7V7Lu"
        "lEzsvRdG41qlNNhMfblWUZ3SkhtXwlzrJFWlFS76MwUhDExUoU2iIvWwliVObONhk46URZONlEhH5+VJ6KsZcIuUPmtSghi6"
        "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"
    ),
    "auxerre": (
        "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"
        "f+v78X9Pkr/n"
    ),
    "marseille": (
        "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"
    ),
    "toulouse": (
        "eNrdncmWI0dyrl8lTt2NtIhg+OxBiVrcVS/EFc/h4u5SYLGTRwCrk1kCW/X0177fPABk1sipWZLUBUQGInwwN/ttcHPjvz6e"
        "/zr9/XT88fGrF/evX//tyy+++Pnnn5ef0/Lqp79+Edd1/cKeeMEjXz7+7e7w8qsXf/vp5ePLn84vX0znH17+/H9f/f2rF+u0"
        "TnXVvxf/9q9/u3t9P3331Yuvc1nnUJaYD/Yd8xLrHNZ1aXmOsez/vrHf0raUaTz76I9M9tPtP38zTeOtF9N3d6/v5sdX//UT"
        "Y2Lojzb271+9ev0fd8fjfHz111ePy+HwYnp8/d9He+L7H47HL/9P6rHn7/+FP+ZXNp0fXv/3l8H//Om/ji+//PHVj29e/vTq"
        "Xx5f//TqP/Xny3E9//zDd6/vv4xLyCVuL6bXP939+Pj9q59OX7043b3+6Ye//1NYEv83QYz5+kds21K3f37xxS1hclq2eEOb"
        "ddnmrS9rmGPo/PTk65u6rN2oVK3zya95cwprXtZtimtaandC6fJxvK0WpydNPaPH99//dmK030qM1Jaer8QIbSl53sqSbMxx"
        "6eMrj7++sc9gjJTi0vo0/hjkaEuuU9jaUkUNXT2Ot63BaLS6aSr/MczxW+mRalh605yS0aOVpc52KzoH9PHVxl/f9L4EW+rV"
        "SDP5td6cQt6WHIxAYakuTePS2zdZXVKdbjv73XmjruU30oIlhYXbsvXz3OuS8zGkpRk72+zaFPt+Xb+1X7fjfHPnzanmJTG5"
        "DqvkaG8bey2lfxvsyx6+uXV52GgU/NnJrvM5Jvs5jWd1K7w5hdVoP/W41HLu27Lm48ywAgPaug/Cr89zNCnd2vF6b3vzjNJ1"
        "K6H3Px2VkiF4iMZu/TBv1RgOSG5GlTg1Q5K8/+Ff34A1NqPsN3l5XO53vI2b38cd72O6dndaJ2Pcw2asaEML1Z6yLvOS4/6H"
        "f32T9Ej2e+px/JwSK+w/73/Yz3HtS7y94Ze/v9z3uqbylJh56XNZtnw/56W2s/FAvQ+rQdsZ7uz9Lzzx/07GEJ0Hg8n6lBZT"
        "AMuapmJcZjeNALpKS2IxdB2XFOb99/Boj292VfRO09XBdIDRsSDfEdrril9ONpYS5m1p5a5MRUxhawwCLCkf7G2t+bpko/Ky"
        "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"
        "VTtaJRorVivZmm/YJUscZacsB/s+2HNblJAbSyphQEHb2s57muA2gn3jvq7uebcf9KqXDxz+Z1MD3xblOm5p3pucL7+dVLgc"
        "mGlXqckXqYm71PRnUpOH1JRLSMeLNuu//PIesakfFZuyi014r9RIKi9Co/ysIr3IgJrS9t4vMmRrpHUZpfy1aThSjchUSf4f"
        "cwjFa/5zekonHMQz92Gc2Ar6D2TEy8Je1rX0U5MOX315f8eGvw5ZR3uKXPJfLOj9vYKe3ifn5f1yniTn4S1Br08FPXyqpNft"
        "KurhY7LeXdbJ7TCk1n+j6ErfdqHvU2GPF2GPLu3tY9KudGuz7BDjNGSuyMy6CHz6FIFPV4GPHxP4NqSzfaLAt6vA913g+wcE"
        "vn9E4PMu8GHbJT5/TOLreyU+/RqJr7vE1yHx+S2Jz0Piw42WfLfIxyHxocCpJHI9Z6b6R0hO/ZjkxD9Hcto/RnI+pid/rdjk"
        "W7Hpv0Fsfh89mT+gJ3+D1OQ/WGriJ0vNHPw/48bhuvbZGdTvnHJ7a8q/0J7+lTVy/lzXmv+46L/9f4Ds7wQ="
    ),
    "rennes": (
        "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"
    ),
    "lyon": (
        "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"
    ),
    "monaco": (
        "eNqVmkuTJMdxhP9K2epchcp3poygmaSLDsSV91aTwNCsR+ByoQFtf73886ge7gIkTbLd6a6uyspHZISHR0T+5tPbD9tfXx//"
        "/enbDy8//fTnf/3mm59//vn4uRw//uWHb/J5nt+oxYft7U9//Pnff/zrtx/O7dzqWY6etnGeH377mx+27//0eHz74V/uaZXy"
        "/YftD7efbvunH//nL/c/Rp+f1On3P/7403/dHo/98eMPP3467ne9+efbTy/bH7798F0++3Hm7XxL6je/pHrk/DaP0l52rhP3"
        "S7qldrTNH0wibSkdrWxqMSu3x/PTT3ddLzevxfefn3972vf3p1/3ex51MXJ7pONs+1Hq284UntPZNbfuaabfn59f9zyPpsEl"
        "lTmP3Ld6lHLLuW38ndFr1itbW0e975q3/u05aYVHzXtJh9ZQHvuRpwbT5I6uuR1TfZSNv5hzyUfb6zqaOk7JfzFh3TvrriFq"
        "+vxaNYXtvH3dopVDU1GLtf26z819Phh2bBqWeSDv1c+NP//zLHdE/euF1V0LK+uzNjIdQ3qh1dzHMSbPJSU3iqsyJAet9NTs"
        "jpTvuupbYS/Yy3msqWnkQeNa1a5nSTPp6dB35nsi3l1LpQPdmNzIYz9WuZou7YAaLK1lZf1cGqA3yV1LbUeue9m0DxKl5I8S"
        "6V0vPDF20UYevehK/fnq6Fp98uB1cJ+P4aZ7PvLSx2x7P6JDdndImKxEw2oiaq8F6psGJxPd0ZydrdcSEGrevaZReTKZqTRh"
        "aCeQEVqaaaq/E82QBPcsXR5azdRq5jH6Jv1sumZhn1/TuSSwXjTEPWsSEkybktc5UW7NNvmVeSS0jsujzFsq2in9XRaixa9n"
        "my7L2VmNNEUvDCanizakotqInC5tKLKSPa9j1Qd6NKVu6l7rTwM7SQvdZJvYtCl70fZ9peXRxUYXUhM1r9obfc8RUlr9qL+c"
        "6UK0Upg10WEJUcNpu7XmzDz73mSPNOhNUtRNTaOlD998gUApdVbbTkn6o3ZM/UpaWP9DW9Doj0XxJBcMsKGZkry0ZR19PjBZ"
        "1OUuPbH+atzt0iEpttaUsW/tjvUwq3upgLoaDIT6aEXargfTli0facVcD5BgoS07+6fNn1YFVC2jNHnckc9uQBl+b1ixz4Nu"
        "uZK81bkQtrARqLwmr7W2weqYXMWYmq4yVpOs+ExRr6hHripX2Fym2emnfKwcb1V6Vifc07uIbOvS7hsAk5/YuqOHWjUW6b+4"
        "y8pAbsn1/Y5w8EDa3X9xt8owyi7UHAtBsbMZccwlUVbbLG+2PYw070YASZ1nk5Y8ymFfyfbVFuI7FwCPeTfQfElwqJvsttwq"
        "Du/C0VLZC5nhKB+RqOEr87o28TUN9Gc7eSQ7P7NNTk3+7as+pEFrG+muJWvTUZMqgWiWXY5FfrUKSzKqPOm7ld2OTIK3JmzX"
        "chZ7Vub7laRDf3JjvMnIkv2vpKfhBRpfCzqj+r/eEPBo+8XuYcrtIU0A23qoruYzvfO7dx4EuJQho7OrxJWURqbVxoU34Jo0"
        "/ZG9o2jLZRE5dHE3DHigUu5S5i5IGtjbEKLvRTgQmiznI02eUgUBhdoVmrUOfrUwBe4KkZFRqEsO49HWhPxsW3KR3cbH5KQU"
        "Whazrbw12o7OCdCGrLhqR5rsONzEaQx354F0D3wL3UkienRP3hJhUAbW1EbqI4SopxQDm83TGKO27aY11XHpSQ79aq89oVVo"
        "xbiVIRf65ClNeyzDY5sqtsLHOzXqfl7uBUfB8JbDaWwtYxdMoWqSjOC90FH+yNZYfTT5NbgNEmBbiYtZrjte5wnIDW8rcCEB"
        "TW2+vti/zn6AG3PcvtS1jJbjE/z3rmvIMdVf3EdF1Pt6hMBzsIOFalWsU6uzP+eqPxWwSN7J25+hClIFNqcYjatxQrYrKtnR"
        "JD6C3CCvyafkILH0pz9rpmNaz9Yb/9+lKyvKeLSV4Q7nTcbQ+5ePd3BT5OnJn+hqc09/b+y+eWy0Tsvr4a0X08dlh5vAGUpT"
        "CjKyS5cx268Lq0S6MJyFSNSu3b4S5Rbw3crfkfxmyX+1RzgbO1+IyoS1iF5ZRbM9rYlGbFr3FuGiutVkfxrB/lQX7CteCSIk"
        "ogoiL+zw7HeTGxRzYqtib1JiMKW4a/lXMYzK9tbjC/GauWvuv7QGkGfUV0GeWk+J+C0hy4dowIDlTUNBhkWiSKiVb3VzGW00"
        "egYIw4HtBDDhEaxHnnUAGGC73oFpasCBsWjGCS9AG31MlFLoDhbptpokXuVl0SnBjQcduDw3AA/P9PskQpQfyxOcGQfemWqT"
        "4otqYgGDeVT9znwlo6hIwxbvZLRATuTAp5xwHtwxV0wa0rtstmrdUTMkgBPXFCYuiBBnAOGmOp1hJb3+Gab0zQ8XW/plsPft"
        "h9ek1lLTrIWK8EnU2cPpwqRD09TuJW7ItUrZtM+QbentItLT9xhMXpsmG9GuAfmahNhKYxZrBKMYrI5ZOY7DDWDieoiu0Ttk"
        "j15lOZp4g5uIV+Efh10tsZnwiQBBY9mngiXMg9eAtga2OBjgCdZxQlXtFXK7bmU4TLXp0OvSfPpNbz+tLbHSh0ZuKMwWcV7Q"
        "Qdne9eppXx2u0CaMl5cATDJl9yW+e+e+dlxKyapY4sLpgACdZSLPRrgzcOUEQSLJGYtmcxv6lwgVEk5WX1A+6FnwkzbZK/3u"
        "d8CKMCdFoFCsdi1Ch/OEC++mKiYHjJPtw5sjud1E0TFa8SSw/kr0VsxzffWkJilio7hVcGAVn5QiYPDTWeIeXOlqttxMMRJf"
        "BAMnndpOT2RT8NberqxbclkdLLtuyWjVTIrBFwue+Cp12bD+hsGxSYwMVOJUtO4GtRNyL4crurJamBY43BSdYBeIYEfEk475"
        "Kn7EoRD0afeO4yjAPJRL/ilj2JafGTfhJMEQjnA4ukwwJd/e4z4oa4CdT/7qYLle2JxYR4muEeDyljC/7PsFmbDSzIPsZqwS"
        "CamPZtpmosPi2RV68ZPhxwhiWSx79QaxTHZZjJgd2BFtyvGB1KGBhCA8Lm7DHlS3q56iQ2Z3wUV/9lpgE52eWjfR3C8NaO15"
        "VS1u5lH8NMWaUIdbUTjCXzi0cWF8q/9hMN7qJLgkDE0O0BRyNlIfD1bTQO+T9RI1pfhWxzbEzPMT49plXCXCURNvEihqIzbX"
        "CNxPVB8y2Zl8txEXYb843KKv4PNErsQ9EdeiBTwjYMOlSm50Vjb0phA64nBHCSsSV5T1vrv3ASNVECpjIJflvEc31FhrxMsi"
        "T9J4N9dQ9QSXKKQ//OzERW/N7jqDwy1FLga8fl6NElcdF7QuS4RJdvPjJWzyiIauYj820FOQOtwYYZ69cQWNFpkaBoN00Cvp"
        "DVwTTqRi1eGLQUg9ykA5tJhusz0dCSW44uf3gP5yUd9/f/mnrH1vZCmWw8IzHFSNqwi+VwvllE+W8iqc9mYDKeHSM4G0NnAS"
        "KzTvAknAozm3wAwkGnCB/UN1x8by9YLEOdGpZarASAw3mIm7X+i6hl01dG8lRzJ2PCa2RgLtEkwMHcdqMz0NcxIHakA8RMWR"
        "hz2UpZgiSQM8leFEWPcdh4lwngWXIAM1kGM2CwpoxMNOZCCHNZ108mYMUyYoZiETwWawK+Dw6BcDAbhETYeJJBR1OkqOb7ds"
        "cjXNzISsLNROnnUyQkISQ4qsYCCSC4bS5P0LUE3OCJK1yE74AbmlRf4BfQ9i7ARXJDd8h7i0+6puV2CdyFyM8Xw6c1w5jumo"
        "XInxE6RhWUenU5X2JtvlPJZNhrea03Eo99ZCyyv3O942IyobVcep2FN2PhYzr9F3Y89apDwHmzaZvjMqpcSsC7PJJmuRYCp4"
        "D6ee0nQiQeL7CN5U8x28zCM5uhxbhCVBc8ggnDjb7qzCDFeEHMz1PYcVfqxFrtQUbAVCehtwYQ7FgN1qFkcay8tt4SAvr5Hs"
        "W+1I4TwYTUXhKvYSQsITDa/qymjg7nEgiv07zgvlzs6SDCeANDKed2+aRVZY1LCOfpdF4cPwIVYpSL2LC9cP9GuSfwauHXST"
        "I5SN4xYNKc68JhJtlQsUvuzLbLrnSBWBSdMKLzl2knCLzKimjnmjwb4zMGbCuitb2p0YiSEcb0YuD9wlP+kwl5m09U4mz92T"
        "zCsSyrRzwiQCrwp0Aw7TGG4W47RXixwvPne04BLViVt8la07G4X2cEctLqZHXyyJpJPzruDxDLcEzANzESqd0c8+HdpVUyhX"
        "DgiAqnPUjpqK0dTiBV61nr8D1OeZ//i3WEKMKFfnGCOJNpyJdUAE3uFj5hUnFwOApomFTW4XIK0SXUvJoAMbwgdbtE5ghD2F"
        "tBrsNZRaLyyN4AEjBgexLcLJgIwBPo0rTLPHnE6gQu/X8vScQKfpdpmVDLHH9IrR2eCs6dh1uMRQsV0yY7pPoiQxiUYcYBDw"
        "HCvNR7limuVemXHKAcdkwVrEOpnhqxe6GJGX5grMWTWysYR/DrvSmwQlEJZRjEgLEU1WLLia46YOPj3CxEukThfosIrLKOaW"
        "BmcUzonAcvF+Uqk4MHvWwuIQghmo4XoPRE5mdsO4vXuRvmff1yMn6BDAkcVs0bHzOGYqpOPAoxm40cI7GjBngMrA5zWyhA0t"
        "Duw5cerDRAN6GsUkdNdgZQJ5mv/DLEcKnHM4mk3GFyDbjKL+3fmdbbzSjhu5y/f6o/Nu5K9wwZeJY0UzKigGtYtPOZ/rzIpz"
        "+wn7zJHQhqfzZybfzZVNfb1abvGRgMrAYVZq6j38pvtBSObUCfhu8Ss7/T0s8vb8GMYOnuEFlsk/wl7LrMc8/74nEvsgMlQ8"
        "kkDGd4xWHTgt6KlU85rqyaQUDJ1QUz0guzdm8giyuxyISO2NTBgH6EOvVucKlnW2k+BhUfcisdGAtEHaUlALeYoQQZbM1KeL"
        "RwS6l5joxrZZXF+NMtychvsvUJcQPlA3UY9l7+1Anb0K9x6ouvWLjZNQKGyc8x7O1J88rQ7egAgnj50TQQNw+MvVzek62cVq"
        "Ww+1jVyPyRbWvmNF9l9O/kzYHck+uxKj4B4wyJM0Pv+fa/D/gDF/VxpOYStVIv5PQGfcOqtN4+mVoqxE9fBkSi0HxWsBkNpF"
        "fP/FmKaT+mCFAcKV8Eq4W4tTKyQrXIZozmZ3J/6lS32aIEXGs5E5gErcsWRp3SKHqn77cvkkMlh2FLdMzWE9C4pGdTnw+ijB"
        "uca41ZOCzDM1W+Bt0ho1WC5MGqAiE0TR+roo7xdBe0BvZkoDw9zknWo/MN6vcDSER8v4zILN+GokFYoTuVHcZlBDE8Jb7ckw"
        "W7gcl81ayG7OIL05ituROrdQgSyLa0RFz4V32lPLBFFxnK6S0rA/YRw4Ge7JmLBFWsDBgHkbtUMAJqpE1F9A3W6qYQqbh2HI"
        "Rx/2a0WAUoll79eyzUPsqQxn43k1ghrDwK4XZ42p5hAtncZuPC9SXHg2pKlvhTzMlYT3uQSMlCrHw1UiKjR3CtAuCqUtosG2"
        "DpfEoD+DQxgpov+i/gbHFfKzv8M0rlPXRg0/glCuGg1nBdIj+J18bqvOpMRqe/JyagvBlEtSKYpdKz/dXzg/8xtnUN6c+rmf"
        "Fg4BFHQKgjipZJd/RqK+I92gRVHtedECe33jYMZKt1qk9uV8nv3A7++FQG1TjOy/qwhgsOmnpk3OLznVUz+/ZoyNczrnecjM"
        "vn5nUSWpuN4q8fJ3PeBkjaw7ubYdKcjfx+w+v+7uSl3mCjmAcWSXDp2Vuja+lOAQ9YrAtPVoryNl5y6dpzGWuOofbVyscA29"
        "IOwcCbwoEeA9rywS0ofEOx3oZI3L5q4TDpdDnpP9JwkGM4Hc57MG2Ygw3hR+zXkrhC2XFsESYaGPIIGTCDlqoSecQDsi37Hi"
        "3lvFCm7itc+CmAlJ53BJxZZfIMT1bdcwOUKahDEQR1R7NdTF9ZJkdU/zRUhd3nDI9eYnz9pJkKCzv6bkfLBrUi87P/LD1i/d"
        "f5FTeKPyMl5Ie7050fWCsDgRdXb1nr2j9Sqm1Si9Vg4Y5fayfKDKQVThV8oPjgv5F0uZN9Lp7+dPgtKx2lKddNpdPYVFGyCo"
        "bnx+rYCkD2chMuzQsUKPwwoubqzkSTL4csFlaZbL6bbEIQDYDBsOuTnQB80YC3ihfPsw2aK0UD5eLaYz5Or6cbHadEua8fk+"
        "cecpmkvFpGtY3GReYggU21tMdbZHxzISTbSfD1Jv788fjnDip0s4X26Y+aZT6I89svA9f/5O9iqfpJGoYFW2LPUXigIxNMyC"
        "LXR2xT+kDe0mUvLeqY8ZpfU7KTJOd6bPryXyPa1qUr8jpXjik1/IIz+coBSMatfVFparH+sFCbTbs1j/XuZsrqIscMChlZv0"
        "zR+X7OBJHDkSl3iq/RlZdg3ycMQt6bvg274wDJiqD3KIcB05zgN1y+V0ZtzHPiL+JEUUR+W2ddU66kdnIU9nHyCbDwdMPrmD"
        "K+hfih48Pn2+RIo+nWXnwNcdA6issof2yZjjMpspnD5IpQnHz+QahK8/pR4Ti9rn7IJ8DjCwX6y1Ou/rlAqPBcInFDDdnZg6"
        "twsCO7m95FM/clFcOJfpIyJvsKnHtUKoouv1DvMEhXcn/Zz6J18WIuvXUbGE52YcQ60LAK4ioNGPPcoO7MoZBYooCov7n7bf"
        "FJjUaiSQR7mzmOa+wT4q9ZCI6qtXgCM5LyN5sjGOMlAprPh8XlMbplqdHI7h6jLkJS0H1LhaEuGd8y8ewB/vNXh4uHl9xX0n"
        "crS5fwU8xU7dO1qiPN+aD+Zcl8k5vROuQu6RLLmTeVGX5vJjchUBclhAKzJwJfya7ZBqoSb8JNOO5BJkOjnNlO0XB0cXUFIt"
        "43TywZ/xCumA5Mp9HCnI7zY0ot4KsiZnBe/JidU4qGTX6oDG3PNN87k5m+mP65gQ/taMc23r3cKcjwduSOb45CPZCnGKv4kO"
        "qu2041zO7cbHZdqnq1UcPgxXJcsxuelEos6fmxg5kVZ8+qldmavkIykp3eOUgYscPnTA4a29RNmPmXHmauZbYb3+uM5bRSVr"
        "vEOKw3rdFGODzqTw+KiLbP6KGpw5QIcFbWIo00mFhlKksPL3kM+X0sA8PxkDMmeVt/fb17XzhOO65PbdvcApZeoQBZ9pIC5H"
        "Uz6/klSSatZ79ZHJFonj4tS0K/mXlfc4IoKR+TAHqUBfkGuLJ3EgQC0xdViSNN/G7ZLgistPRjrSA0w1oBPQwARhNWHi7TJx"
        "zMsmHYc/COppduUu7j5J5bAtsZ8nsjqnr/4/sSlHz3/7v/dkOko="
    ),
}

_L1_NOMBRES = {
    "brest": "Stade Brestois",
    "paris_fc": "Paris FC",
    "angers": "Angers SCO",
    "lens": "RC Lens",
    "le_havre": "Le Havre AC",
    "strasbourg": "RC Strasbourg",
    "le_mans": "Le Mans FC",
    "lille": "LOSC Lille",
    "nice": "OGC Nice",
    "troyes": "ESTAC Troyes",
    "psg": "Paris Saint-Germain",
    "lorient": "FC Lorient",
    "auxerre": "AJ Auxerre",
    "marseille": "Olympique de Marseille",
    "toulouse": "Toulouse FC",
    "rennes": "Stade Rennais",
    "lyon": "Olympique Lyonnais",
    "monaco": "AS Monaco"
}

# Tira de partidos de RESPALDO (día, [(local, visitante, horario o marcador)]):
# solo se usa si la tabla `partidos` de Supabase está vacía o no responde.
# Con partidos cargados en Supabase, la tira los muestra automáticamente.
_L1_TIRA = [
    ("FRI 27 NOVEMBER", [
        ("brest", "paris_fc", "1-0"),
    ]),
    ("SAT 28 NOVEMBER", [
        ("angers", "lens", "1:15 PM"),
        ("le_havre", "strasbourg", "4:45 PM"),
        ("le_mans", "lille", "4:45 PM"),
        ("nice", "troyes", "4:45 PM"),
        ("psg", "lorient", "4:45 PM"),
    ]),
    ("SUN 29 NOVEMBER", [
        ("auxerre", "marseille", "11 AM"),
        ("toulouse", "rennes", "1:15 PM"),
        ("lyon", "monaco", "4:45 PM"),
    ]),
]


@st.cache_data(show_spinner=False)
def _l1_uri(ruta_rel, b64):
    """data-URI de un PNG: usa el archivo de `assets/` si existe (alta
    resolución); si no, el embebido."""
    base = Path(__file__).parent
    for carpeta in (base, base / "assets"):
        try:
            ruta = carpeta / ruta_rel
            if ruta.is_file():
                return "data:image/png;base64," + base64.b64encode(ruta.read_bytes()).decode()
        except Exception:
            pass
    return "data:image/png;base64," + b64


@st.cache_data(show_spinner=False)
def _l1_izquierda_html():
    """Logo + navegación de la barra (CALENDAR activo con su marca rosa)."""
    logo = _l1_uri("logo_ligue1.png", _L1_LOGO_B64)
    return (
        '<div class="l1-left">'
        f'<img class="l1-logo" src="{logo}" alt="Ligue 1 McDonald’s">'
        "</div>"
    )


# Alias (normalizados: minúsculas, sin tildes ni signos) → clave del escudo.
# Sirve para reconocer el nombre del club tal como esté cargado en la columna
# `equipo_local` / `equipo_visitante` de la tabla `partidos`.
_L1_ALIAS = {
    "brest": "brest", "stade brestois": "brest", "stade brestois 29": "brest", "sb29": "brest",
    "paris fc": "paris_fc", "pfc": "paris_fc",
    "angers": "angers", "angers sco": "angers", "sco": "angers",
    "lens": "lens", "rc lens": "lens",
    "le havre": "le_havre", "le havre ac": "le_havre", "havre ac": "le_havre", "hac": "le_havre",
    "strasbourg": "strasbourg", "rc strasbourg": "strasbourg",
    "rc strasbourg alsace": "strasbourg", "racing strasbourg": "strasbourg",
    "le mans": "le_mans", "le mans fc": "le_mans", "mans": "le_mans",
    "lille": "lille", "losc": "lille", "losc lille": "lille",
    "nice": "nice", "ogc nice": "nice",
    "troyes": "troyes", "estac": "troyes", "estac troyes": "troyes",
    "psg": "psg", "paris sg": "psg", "paris saint germain": "psg", "paris": "psg",
    "lorient": "lorient", "fc lorient": "lorient",
    "auxerre": "auxerre", "aj auxerre": "auxerre",
    "marseille": "marseille", "olympique de marseille": "marseille",
    "olympique marseille": "marseille", "om": "marseille",
    "toulouse": "toulouse", "toulouse fc": "toulouse", "tfc": "toulouse",
    "rennes": "rennes", "stade rennais": "rennes", "stade rennais fc": "rennes",
    "lyon": "lyon", "olympique lyonnais": "lyon", "ol": "lyon",
    "monaco": "monaco", "as monaco": "monaco",
}
_L1_DIAS = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]
_L1_MESES = ["JANUARY", "FEBRUARY", "MARCH", "APRIL", "MAY", "JUNE", "JULY",
             "AUGUST", "SEPTEMBER", "OCTOBER", "NOVEMBER", "DECEMBER"]


def _l1_norm(nombre):
    import re as _re
    import unicodedata as _ud
    n = _ud.normalize("NFKD", str(nombre or "")).encode("ascii", "ignore").decode().lower()
    return _re.sub(r"[^a-z0-9]+", " ", n).strip()


for _slug, _nom in _L1_NOMBRES.items():
    _L1_ALIAS.setdefault(_l1_norm(_nom), _slug)


def _l1_slug(nombre):
    """Clave del escudo para un nombre de club. Primero busca el alias exacto;
    si el nombre cargado en la tabla `partidos` es distinto (ej. "Paris Saint-
    Germain FC", "Olympique Lyonnais 1950"), busca un alias contenido dentro
    del nombre y, como último recurso, el más parecido."""
    n = _l1_norm(nombre)
    if not n:
        return None
    if n in _L1_ALIAS:
        return _L1_ALIAS[n]
    tokens = n.split()
    for alias in sorted(_L1_ALIAS, key=lambda a: -len(a)):
        at = alias.split()
        if any(tokens[i:i + len(at)] == at for i in range(len(tokens) - len(at) + 1)):
            return _L1_ALIAS[alias]
    import difflib as _dl
    cerca = _dl.get_close_matches(n, list(_L1_ALIAS), n=1, cutoff=0.8)
    return _L1_ALIAS[cerca[0]] if cerca else None


@st.cache_data(show_spinner=False)
def _l1_svg_escudo(slug):
    """Texto SVG del escudo de un club: primero `assets/escudos_ligue1/<slug>.svg`
    si existe; si no, el embebido en `_L1_ESCUDOS_SVGZ`."""
    import zlib
    base = Path(__file__).parent
    for carpeta in (base, base / "assets"):
        try:
            ruta = carpeta / "escudos_ligue1" / f"{slug}.svg"
            if ruta.is_file():
                return ruta.read_text(encoding="utf-8")
        except Exception:
            pass
    z = _L1_ESCUDOS_SVGZ.get(slug)
    if not z:
        return ""
    return zlib.decompress(base64.b64decode(z)).decode("utf-8")


def _escudo_src(nombre):
    """data-URI SVG del escudo de un club (o la URL de `escudos_map.url_escudo`
    si el club no está entre los 18 embebidos)."""
    slug = _l1_slug(nombre)
    if slug in _L1_ESCUDOS_SVGZ:
        svg = _l1_svg_escudo(slug)
        if svg:
            return "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode("ascii")
    try:
        return url_escudo(nombre) or ""
    except Exception:
        return ""


@st.cache_data(show_spinner=False)
def _l1_css_escudos():
    """Un único bloque <style> con los 18 escudos SVG como background-image.
    Así el HTML de cada partido (tira, calendario, jornada y boleta) pesa unos
    pocos bytes en vez de repetir el SVG completo en cada fila."""
    reglas = []
    for slug in _L1_NOMBRES:
        svg = _l1_svg_escudo(slug)
        if not svg:
            continue
        b64 = base64.b64encode(svg.encode("utf-8")).decode("ascii")
        reglas.append(
            f'.l1-crest.c-{slug}{{background-image:url("data:image/svg+xml;base64,{b64}");}}'
        )
    return (
        "<style>.l1-crest{display:inline-block;flex:0 0 auto;vertical-align:middle;"
        "background-repeat:no-repeat;background-position:center;background-size:contain;}"
        + "".join(reglas) + "</style>"
    )


st.markdown(_l1_css_escudos(), unsafe_allow_html=True)


def _escudo_html(nombre, px=32):
    """HTML del escudo de un club, vectorial y con fondo transparente, de
    `px` x `px` (se escala con `contain`, sin deformarse). Si el club no es
    uno de los 18 embebidos, cae a `url_escudo` y, por último, a 🛡️."""
    n = _html.escape(str(nombre))
    slug = _l1_slug(nombre)
    if slug in _L1_ESCUDOS_SVGZ and _l1_svg_escudo(slug):
        return (
            f'<span class="l1-crest c-{slug}" role="img" aria-label="{n}" title="{n}" '
            f'style="width:{px}px;height:{px}px;"></span>'
        )
    try:
        src = url_escudo(nombre) or ""
    except Exception:
        src = ""
    if src:
        return (
            f'<img src="{src}" alt="{n}" title="{n}" '
            f'style="width:{px}px;height:{px}px;object-fit:contain;flex:0 0 auto;">'
        )
    return (
        f'<span title="{n}" style="display:inline-block;width:{px}px;'
        'text-align:center;opacity:.65;">🛡️</span>'
    )


def _l1_hora_12(h):
    """16:45 → '4:45 PM' · 11:00 → '11 AM' (como la barra de la Ligue 1)."""
    h12 = h.hour % 12 or 12
    ampm = "AM" if h.hour < 12 else "PM"
    return f"{h12} {ampm}" if h.minute == 0 else f"{h12}:{h.minute:02d} {ampm}"


# Los horarios de `partidos.hora` se cargan en HORA ARGENTINA. Cada persona los ve
# en el horario de su idioma: Español → Argentina · Français → Francia (París) ·
# English → Reino Unido (Londres). Cierre de pronósticos y panel admin siguen en ARG.
_TZ_POR_IDIOMA = {
    #        zona                             etiqueta larga (tira)                chip corto
    "es": ("America/Argentina/Buenos_Aires", "KICK-OFF · HORA ARG",               "KICK-OFF · ARG"),
    "fr": ("Europe/Paris",                   "COUP D’ENVOI · HEURE FRANCE",       "COUP D’ENVOI · FRANCE"),
    "en": ("Europe/London",                  "KICK-OFF · UK TIME",                "KICK-OFF · UK"),
}


def _l1_lang_vista():
    try:
        l = st.session_state.get("lang", LANG_DEFECTO)
    except Exception:
        l = LANG_DEFECTO
    return l if l in _TZ_POR_IDIOMA else "es"


def _l1_hora_local(fecha_obj, hora_obj, lang=None):
    """(fecha, hora) cargadas en hora argentina → (fecha, hora) en el horario del
    idioma elegido (puede cambiar también el día, p. ej. 21:00 ARG = 01:00 París)."""
    if fecha_obj is None or hora_obj is None:
        return fecha_obj, hora_obj
    zona = _TZ_POR_IDIOMA.get(lang or _l1_lang_vista(), _TZ_POR_IDIOMA["es"])[0]
    try:
        dt = datetime.combine(fecha_obj, hora_obj, tzinfo=TZ_ARG).astimezone(ZoneInfo(zona))
    except Exception:
        return fecha_obj, hora_obj
    return dt.date(), dt.time().replace(second=0, microsecond=0)


def _l1_etiqueta_horario(corta=False, lang=None):
    t = _TZ_POR_IDIOMA.get(lang or _l1_lang_vista(), _TZ_POR_IDIOMA["es"])
    return t[2] if corta else t[1]


def _l1_fecha_vigente(por_fecha):
    """Número de la FECHA (jornada) que hay que mostrar: la primera cuyo último
    partido es de hoy o de un día futuro (o sea, la que se está jugando o la
    próxima). Se decide solo por las fechas del calendario, no por si ya hay
    goles cargados. Si todas ya pasaron, la última."""
    hoy = datetime.now(TZ_ARG).date()
    candidatas = []
    for f, ps in por_fecha.items():
        dias = [d for d in (_parsear_fecha(p.get("fecha_partido")) for p in ps) if d]
        if dias and max(dias) >= hoy:
            candidatas.append(f)
    return min(candidatas) if candidatas else max(por_fecha)


@st.cache_data(ttl=30, show_spinner=False)
def _l1_partidos_tira(lang="es"):
    """Partidos de la FECHA VIGENTE leídos de la tabla `partidos` de Supabase,
    como [(etiqueta_dia, [(local, visitante, texto)])]. Devuelve None si la
    tabla está vacía o no se pudo leer (en ese caso se usa `_L1_TIRA`).

    Fecha vigente = la fecha con partidos sin resultado cuyo día más cercano
    queda más próximo a hoy (así un partido suspendido de una fecha vieja no
    la "traba"). Si ya están todas jugadas, la última. Los horarios se leen en
    hora argentina (TZ_ARG), igual que el resto de la app."""
    try:
        filas = sb.table("partidos").select("*").execute().data or []
    except Exception:
        return None

    por_fecha = {}
    for p in filas:
        try:
            por_fecha.setdefault(int(p["fecha_numero"]), []).append(p)
        except (KeyError, TypeError, ValueError):
            continue
    if not por_fecha:
        return None

    def _pendiente(p):
        return p.get("goles_local") is None or p.get("goles_visitante") is None

    vigente = _l1_fecha_vigente(por_fecha)

    partidos = sorted(
        por_fecha[vigente],
        key=lambda p: (
            _parsear_fecha(p.get("fecha_partido")) or datetime.max.date(),
            _parsear_hora(p.get("hora")) or datetime.max.time(),
            str(p.get("equipo_local")),
        ),
    )
    grupos = {}
    for p in partidos:
        d, h = _l1_hora_local(_parsear_fecha(p.get("fecha_partido")), _parsear_hora(p.get("hora")), lang)
        etiqueta = f"{_L1_DIAS[d.weekday()]} {d.day} {_L1_MESES[d.month - 1]}" if d else "DATE TBC"
        if not _pendiente(p):
            texto = f"{p['goles_local']}-{p['goles_visitante']}"
        else:
            texto = _l1_hora_12(h) if h else "TBC"
        extra = {
            "jugado": not _pendiente(p),
            "gl": p.get("goles_local"), "gv": p.get("goles_visitante"),
            "hora": _l1_hora_12(h) if h else "TBC",
            "dia": etiqueta, "fecha": vigente,
            "estadio": str(p.get("estadio") or "").strip(),
            "id": p.get("id"),
        }
        grupos.setdefault(etiqueta, []).append((p["equipo_local"], p["equipo_visitante"], texto, extra))
    return list(grupos.items())


# Pictogramas vectoriales (SVG de trazo, heredan el color con currentColor)
_L1_ICONOS = {
    "cal": '<rect x="3" y="5" width="18" height="16" rx="4"/><path d="M3 10h18M8 3v4M16 3v4"/>'
           '<circle cx="8.5" cy="14.5" r=".9" fill="currentColor"/><circle cx="12" cy="14.5" r=".9" fill="currentColor"/>'
           '<circle cx="15.5" cy="14.5" r=".9" fill="currentColor"/><circle cx="8.5" cy="17.8" r=".9" fill="currentColor"/>'
           '<circle cx="12" cy="17.8" r=".9" fill="currentColor"/>',
    "estadio": '<path d="M3 9c0-2 4-3.5 9-3.5s9 1.5 9 3.5v6c0 2-4 3.5-9 3.5S3 17 3 15z"/>'
               '<path d="M3 9c0 2 4 3.5 9 3.5S21 11 21 9"/><path d="M8 13v4.8M12 13.4v5M16 13v4.8"/>',
    "reloj": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3.5 2"/>',
    "balon": '<circle cx="12" cy="12" r="9"/><path d="M12 8.5l3.3 2.4-1.3 3.9h-4l-1.3-3.9z"/>'
             '<path d="M12 8.5V3.6M15.3 10.9l4.6-1.5M14 14.8l2.9 4M10 14.8l-2.9 4M8.7 10.9L4.1 9.4"/>',
    "pito": '<path d="M3 11a5 5 0 015-5h8a5 5 0 010 10h-3l-2 3-1.5-3H8a5 5 0 01-5-5z"/><circle cx="16" cy="10.5" r="1.3"/>',
}


def _l1_ico(nombre, px=18):
    return (
        f'<svg class="l1-ico" viewBox="0 0 24 24" width="{px}" height="{px}" fill="none" '
        'stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" '
        f'aria-hidden="true">{_L1_ICONOS[nombre]}</svg>'
    )


# Nombres cortos de los clubes (card de la tira y tabla de posiciones)
_L1_CORTO = {
    "psg": "PSG", "paris_fc": "Paris FC", "marseille": "OM", "brest": "Brest",
    "lille": "LOSC", "nice": "OGC Nice", "lyon": "OL", "monaco": "AS Monaco",
    "lens": "RC Lens", "toulouse": "Toulouse FC", "rennes": "Rennes",
    "lorient": "FC Lorient", "le_mans": "Le Mans FC", "strasbourg": "Strasbourg",
    "troyes": "Troyes", "auxerre": "AJ Auxerre", "angers": "Angers SCO",
    "le_havre": "Havre AC",
}

# Estadios de RESPALDO (por club local) para la card grande de la tira. Si la
# tabla `partidos` tiene la columna `estadio` cargada, esa tiene prioridad.
_L1_ESTADIOS = {
    "psg": "Parc des Princes", "paris_fc": "Stade Jean-Bouin", "marseille": "Orange Vélodrome",
    "brest": "Stade Francis-Le Blé", "lille": "Decathlon Arena – Stade Pierre-Mauroy",
    "nice": "Allianz Riviera", "lyon": "Groupama Stadium", "monaco": "Stade Louis II",
    "lens": "Stade Bollaert-Delelis", "toulouse": "Stadium de Toulouse", "rennes": "Roazhon Park",
    "lorient": "Stade du Moustoir", "le_mans": "MMArena", "strasbourg": "Stade de la Meinau",
    "troyes": "Stade de l'Aube", "auxerre": "Stade de l'Abbé-Deschamps",
    "angers": "Stade Raymond-Kopa", "le_havre": "Stade Océane",
}


def _l1_tira_html():
    """Tira de partidos que corre sola de un lado a otro (se frena al pasar el
    mouse). Cada partido, al pasarle el mouse, se agranda en una card grande con
    escudos, marcador u horario, fecha y estadio. Sale de la tabla `partidos`;
    si está vacía, de la lista fija `_L1_TIRA`."""
    def _esc(nombre):
        return f'<span class="l1-esc">{_escudo_html(nombre, 26)}</span>'

    dias = _l1_partidos_tira(_l1_lang_vista())
    if not dias:
        dias = [
            (dia, [(_L1_NOMBRES[a], _L1_NOMBRES[b], txt, {"jugado": "-" in txt, "hora": txt,
                    "dia": dia, "estadio": ""}) for a, b, txt in ps])
            for dia, ps in _L1_TIRA
        ]

    def _card(local, visitante, extra):
        e = _html.escape
        estadio = extra.get("estadio") or _L1_ESTADIOS.get(_l1_slug(local) or "", "")
        if extra.get("jugado") and extra.get("gl") is not None:
            centro = f'<div class="l1-c-score">{e(str(extra["gl"]))}<i>-</i>{e(str(extra["gv"]))}</div>' \
                     f'<div class="l1-c-estado">{_l1_ico("pito", 13)}FULL TIME</div>'
        elif extra.get("jugado"):
            centro = f'<div class="l1-c-score">{e(str(extra.get("hora", "")))}</div>' \
                     f'<div class="l1-c-estado">{_l1_ico("pito", 13)}FULL TIME</div>'
        else:
            centro = f'<div class="l1-c-score">{e(str(extra.get("hora", "TBC")))}</div>' \
                     f'<div class="l1-c-estado">{_l1_ico("reloj", 13)}{_l1_etiqueta_horario()}</div>'
        fecha = f'MATCHDAY {extra["fecha"]}' if extra.get("fecha") else "LIGUE 1"
        return (
            '<div class="l1-card">'
            f'<div class="l1-c-top"><span>LIGUE 1 McDONALD’S</span><span>{e(fecha)}</span></div>'
            '<div class="l1-c-body">'
            f'<div class="l1-c-eq">{_escudo_html(local, 64)}<b>{e(_L1_CORTO.get(_l1_slug(local) or "", str(local)))}</b></div>'
            f'<div class="l1-c-mid">{centro}</div>'
            f'<div class="l1-c-eq">{_escudo_html(visitante, 64)}<b>{e(_L1_CORTO.get(_l1_slug(visitante) or "", str(visitante)))}</b></div>'
            "</div>"
            '<div class="l1-c-pie">'
            f'<span>{_l1_ico("cal", 20)}{e(str(extra.get("dia", "")))}</span>'
            + (f'<span>{_l1_ico("estadio", 20)}{e(estadio)}</span>' if estadio else "")
            + "</div>"
            + ('<div class="qp-hint-bar">PRONOSTICAR</div>' if extra.get("id") is not None else "")
            + "</div>"
        )

    tarjetas = []
    for dia, partidos in dias:
        celdas = []
        for local, visitante, texto, extra in partidos:
            _qid = extra.get("id")
            _qcls = f" qp-k qp-t-{_qp_slug(_qid)}" if _qid is not None else ""
            celdas.append(
                f'<div class="l1-m{_qcls}">{_esc(local)}'
                f'<span class="l1-hora">{_html.escape(str(texto))}</span>{_esc(visitante)}'
                f'{_card(local, visitante, extra)}</div>'
            )
        tarjetas.append(
            f'<div class="l1-day"><span class="l1-dia">{_html.escape(dia)}</span>'
            f'<div class="l1-row">{"".join(celdas)}</div></div>'
        )
    grupo = "".join(tarjetas)
    return (
        '<div class="l1-tira" id="calendar"><div class="l1-track">'
        f'<div class="l1-grp">{grupo}</div>'
        f'<div class="l1-grp" aria-hidden="true">{grupo}</div>'
        "</div></div>"
    )


st.markdown(
    """
    <style>
    @import url('https://fonts.googleapis.com/css2?family=Sofia+Sans+Extra+Condensed:wght@600;700;800&display=swap');

    /* Sin barra superior de Streamlit ni menú lateral: la navegación, el
       LOGIN y el PASS viven en la barra de la Ligue 1. */
    header[data-testid="stHeader"], [data-testid="stToolbar"], [data-testid="stDecoration"],
    [data-testid="stSidebar"], [data-testid="stSidebarCollapsedControl"],
    [data-testid="collapsedControl"] { display: none !important; }
    [data-testid="stMainBlockContainer"], .block-container { padding-top: 0 !important; }
    [data-testid="stMain"] { overflow-x: hidden; }

    /* Franja negra de ancho completo que contiene barra + tira */
    /* los bloques <style> ocupaban espacio (gap) arriba de la barra: se colapsan */
    [data-testid="stElementContainer"]:has(> [data-testid="stMarkdown"] style),
    [data-testid="stElementContainer"]:has(style) { display: none !important; }
    .st-key-l1_top {
        background: #0E0E0E; width: 100vw !important; max-width: 100vw !important;
        margin-left: calc(50% - 50vw) !important;
        padding: 4px 6px 14px 6px; box-sizing: border-box; gap: 0 !important;
        margin-bottom: 14px;
    }

    /* La franja de arriba (barra + tira + card grande del partido) SIEMPRE por
       encima de todo lo que figure abajo (perfil, boleta, tablas, etc.). */
    .st-key-l1_top { position: relative !important; z-index: 9999 !important; overflow: visible !important; }
    [data-testid="stElementContainer"]:has(> .st-key-l1_top),
    [data-testid="stLayoutWrapper"]:has(> .st-key-l1_top) { position: relative; z-index: 9999; }

    /* Barra */
    .st-key-l1_header {
        background: #21211F; height: 80px !important; min-height: 80px !important; box-sizing: border-box;
        display: flex; flex-direction: row !important; flex-wrap: nowrap !important;
        align-items: center; gap: 0 !important; padding: 0 64px 0 29px;
    }
    .st-key-l1_header > div { width: auto !important; min-width: 0; flex: 0 0 auto; }
    .st-key-l1_header > div:first-child { flex: 1 1 auto; }
    .l1-left { display: flex; align-items: center; }
    .l1-logo { display: block; width: 106px; height: 29px; }
    .l1-nav {
        font: 700 22.7px/1 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif;
        color: #fff !important; text-decoration: none !important; white-space: nowrap;
        display: inline-flex; align-items: center;
    }
    .l1-nav + .l1-nav { margin-left: 36px; }
    .l1-act { margin-left: 31px; }
    .l1-mark {
        display: inline-block; width: 6px; height: 8px; background: #FF80E1;
        transform: skewX(-18deg); margin-right: 10px;
    }

    /* CALENDAR / FACTURE NUMÉRIQUE: botones con look de texto */
    .st-key-l1_left { display: flex !important; flex-direction: row !important; flex-wrap: nowrap !important;
        align-items: center; gap: 0 !important; }
    .st-key-l1_left > div { width: auto !important; min-width: 0; flex: 0 0 auto; }
    [class*="st-key-l1_nav"] { width: auto !important; flex: 0 0 auto !important; }
    .st-key-l1_nav_cal { margin-left: 40px !important; }
    .st-key-l1_nav_fact { margin-left: 34px !important; }
    .st-key-l1_nav_rank { margin-left: 34px !important; }

    /* Logo alineado con el menú: todos los ítems de la izquierda comparten la
       misma altura y se centran verticalmente en la barra. */
    .st-key-l1_left { align-items: center !important; align-self: center; }
    .st-key-l1_left > * { display: flex !important; align-items: center !important; height: 40px !important;
        margin-top: 0 !important; margin-bottom: 0 !important; padding-top: 0 !important; padding-bottom: 0 !important; }
    .st-key-l1_left [data-testid="stMarkdown"], .st-key-l1_left [data-testid="stMarkdownContainer"] {
        display: flex; align-items: center; height: 40px; margin: 0 !important; padding: 0 !important; }
    /* El bloque del logo tiene ancho propio fijo: el menú nunca se le encima. */
    .st-key-l1_left > *:first-child { flex: 0 0 106px !important; width: 106px !important; min-width: 106px !important; }
    .st-key-l1_left > *:first-child [data-testid="stMarkdown"],
    .st-key-l1_left > *:first-child [data-testid="stMarkdownContainer"] { flex: 0 0 106px; width: 106px; min-width: 106px; }
    .l1-left { display: flex; align-items: center; flex: 0 0 106px; width: 106px; min-width: 106px; height: 40px; margin: 0; padding: 0; }
    .l1-logo { display: block; flex: 0 0 106px; width: 106px; min-width: 106px; margin: 0; position: relative; top: var(--l1-logo-y, 0px); }

    [class*="st-key-l1_nav"] button, [class*="st-key-l1_nav"] button:hover,
    [class*="st-key-l1_nav"] button:focus, [class*="st-key-l1_nav"] button:active {
        background: transparent !important; border: 0 !important; box-shadow: none !important;
        padding: 0 !important; min-height: 0 !important; width: auto !important; color: #fff !important;
    }
    [class*="st-key-l1_nav"] button, [class*="st-key-l1_nav"] button * {
        font: 700 22.7px/1 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif !important;
        letter-spacing: 0 !important; color: #fff !important;
    }
    [class*="st-key-l1_nav"] button p {
        margin: 0 !important; white-space: nowrap; display: inline-flex; align-items: center; height: 24px;
    }
    [class*="st-key-l1_nav"] button:hover p, [class*="st-key-l1_nav"] button:hover p * { color: #FF80E1 !important; }
    /* Cuadradito rosa: siempre en CALENDAR (activo) y en cualquier ítem al pasar el mouse.
       El espacio está reservado en todos, así los textos quedan alineados. */
    [class*="st-key-l1_nav"] button p::before {
        content: ""; display: inline-block; width: 6px; height: 8px; background: #FF80E1;
        transform: skewX(-18deg); margin-right: 10px; opacity: 0; transition: opacity .15s;
    }
    [class*="st-key-l1_nav"] button:hover p::before, .st-key-l1_nav_cal button p::before { opacity: 1; }

    /* Menú de 3 puntitos (solo celular) */
    .st-key-l1_menu_movil { display: none; flex: 0 0 auto !important; margin-left: 8px; }
    .st-key-l1_menu_movil button, .st-key-l1_menu_movil button:hover, .st-key-l1_menu_movil button:focus {
        background: transparent !important; border: 0 !important; box-shadow: none !important;
        padding: 0 6px !important; min-height: 0 !important; color: #fff !important;
    }
    .st-key-l1_menu_movil button p { font: 800 30px/1 'Sofia Sans Extra Condensed', sans-serif !important; color: #fff !important; margin: 0; }
    .st-key-l1_menu_movil button svg, .st-key-l1_menu_movil [data-testid="stPopoverButton"] > div:last-child { display: none !important; }
    .st-key-l1_menu_movil button:hover p { color: #FF80E1 !important; }
    [class*="st-key-l1_mnav"] button, [class*="st-key-l1_mnav"] button:hover, [class*="st-key-l1_mnav"] button:focus {
        background: transparent !important; border: 0 !important; box-shadow: none !important;
        justify-content: flex-start !important; padding: 8px 4px !important;
    }
    [class*="st-key-l1_mnav"] button p {
        font: 700 22px/1 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif !important; color: #fff !important;
        display: inline-flex; align-items: center; margin: 0;
    }
    [class*="st-key-l1_mnav"] button p::before {
        content: ""; display: inline-block; width: 6px; height: 8px; background: #FF80E1;
        transform: skewX(-18deg); margin-right: 10px; opacity: 0; transition: opacity .15s;
    }
    [class*="st-key-l1_mnav"] button:hover p::before, .st-key-l1_mnav_cal button p::before { opacity: 1; }
    [class*="st-key-l1_mnav"] button:hover p { color: #FF80E1 !important; }

    /* Botones LOGIN / PASS: paralelogramo relleno + gemelo con borde */
    [class*="st-key-l1_b1"], [class*="st-key-l1_b2"] { width: 137px !important; flex: 0 0 137px !important; }
    [class*="st-key-l1_b1"] { margin-right: 25px; margin-left: 14px; }
    [class*="st-key-l1_b1"] button, [class*="st-key-l1_b2"] button, .l1-chip {
        position: relative; display: flex; align-items: center; justify-content: center;
        width: 61px; min-width: 0; height: 40px; min-height: 0; padding: 0; margin: 0;
        border: 0 !important; border-radius: 3px; box-shadow: none !important;
        transform: skewX(-15deg); overflow: visible; line-height: 1;
    }
    [class*="st-key-l1_b1"] button, [class*="st-key-l1_b1"] button:hover,
    [class*="st-key-l1_b1"] button:focus, [class*="st-key-l1_b1"] button:active { background: #005FFF !important; top: 3px; }
    [class*="st-key-l1_b2"] button, [class*="st-key-l1_b2"] button:hover,
    [class*="st-key-l1_b2"] button:focus, [class*="st-key-l1_b2"] button:active,
    .l1-chip { background: #EDDECB !important; top: 5px; }
    [class*="st-key-l1_b1"] button:hover, [class*="st-key-l1_b2"] button:hover { filter: brightness(1.08); }
    [class*="st-key-l1_b1"] button::after, [class*="st-key-l1_b2"] button::after, .l1-chip::after {
        content: ""; position: absolute; left: 76px; top: 1px; width: 61px; height: 40px;
        box-sizing: border-box; border: 2px solid #005FFF; border-radius: 3px; pointer-events: none;
    }
    [class*="st-key-l1_b2"] button::after, .l1-chip::after { border-color: #FF011A; }
    [class*="st-key-l1_b1"] button p, [class*="st-key-l1_b2"] button p, .l1-chip span {
        font: 700 18px/1 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif;
        letter-spacing: 0; margin: 0; transform: skewX(15deg); white-space: nowrap;
    }
    [class*="st-key-l1_b1"] button p { color: #fff !important; }
    [class*="st-key-l1_b2"] button p, .l1-chip span { color: #FF011A !important; }
    [class*="st-key-l1_b2_nombre"] button p { font-size: 14px !important; letter-spacing: 0.3px; }
    [class*="st-key-l1_b1"] [data-testid="stMarkdownContainer"],
    [class*="st-key-l1_b2"] [data-testid="stMarkdownContainer"] { width: auto; }

    /* Tira de partidos: corre sola de un lado a otro y se frena al pasar el mouse */
    .l1-tira { margin: 0; padding-top: 0; overflow: visible; position: relative; }
    .l1-track { display: flex; width: max-content; will-change: transform; animation: l1-correr 60s linear infinite; }
    .l1-tira:hover .l1-track { animation-play-state: paused; }
    @keyframes l1-correr { from { transform: translateX(0); } to { transform: translateX(-50%); } }
    .l1-grp { display: flex; gap: 4px; padding-right: 4px; flex: 0 0 auto; min-width: 100vw; box-sizing: border-box; }
    .l1-m {
        position: relative; flex: 1 0 143px; height: 41px; box-sizing: border-box;
        background: #21211F; display: flex; align-items: center; justify-content: center; gap: 11px;
        transition: background .2s; cursor: pointer;
    }
    .l1-m:hover { background: #2E2E2B; z-index: 70; box-shadow: inset 0 -3px 0 #FF80E1; }
    /* Cada día = bloque propio (etiqueta + sus partidos). La etiqueta está en el
       flujo normal, así nunca pisa a la del día siguiente ni tapa partidos. */
    .l1-day { display: flex; flex-direction: column; flex: 1 0 auto; min-width: 0; }
    .l1-row { display: flex; gap: 4px; flex: 1 1 auto; }
    .l1-dia {
        display: block; height: 26px; padding: 3px 12px 0 0; box-sizing: border-box;
        white-space: nowrap; color: #A9A7A2;
        font: 700 16px/1 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif;
    }
    /* Card grande al pasar el mouse */
    .l1-card {
        position: absolute; left: 50%; top: -6px; width: 340px; box-sizing: border-box; z-index: 80;
        background: #1B1B1A; border: 1px solid rgba(255,128,225,.55); border-radius: 12px;
        box-shadow: 0 18px 50px rgba(0,0,0,.65), 0 0 26px rgba(255,128,225,.25);
        opacity: 0; visibility: hidden; transform: translateX(-50%) translateY(-6px) scale(.85);
        transform-origin: top center; pointer-events: none; overflow: hidden;
        transition: opacity .22s, transform .22s, visibility .22s;
        font-family: 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif; color: #fff;
    }
    .l1-m:hover .l1-card { opacity: 1; visibility: visible; transform: translateX(-50%) translateY(0) scale(1); }
    .l1-c-top { display: flex; justify-content: space-between; padding: 11px 16px; background: #FF80E1;
        color: #0E0E0E; font-weight: 800; font-size: 14px; letter-spacing: .3px; }
    .l1-c-body { display: grid; grid-template-columns: 1fr auto 1fr; align-items: center; gap: 8px; padding: 20px 14px 14px; }
    .l1-c-eq { display: flex; flex-direction: column; align-items: center; gap: 8px; text-align: center; min-width: 0; }
    .l1-c-eq b { font-weight: 700; font-size: 18px; line-height: 1.05; }
    .l1-c-mid { text-align: center; }
    .l1-c-score { font-weight: 800; font-size: 42px; line-height: 1; letter-spacing: -1.5px; white-space: nowrap; }
    .l1-c-score i { font-style: normal; color: #FF80E1; margin: 0 4px; }
    .l1-c-estado { display: flex; align-items: center; justify-content: center; gap: 5px; margin-top: 6px; font-weight: 700; font-size: 12px; color: #8FA3AD; letter-spacing: .5px; white-space: nowrap; }
    .l1-c-pie { display: flex; flex-direction: column; gap: 4px; align-items: center; padding: 12px 16px 16px;
        border-top: 1px solid rgba(255,255,255,.1); font-weight: 700; font-size: 15px; color: #C9C7C2; text-align: center; }
    .l1-esc { flex: 0 0 26px; width: 26px; height: 26px; display: flex; align-items: center; justify-content: center; }
    .l1-esc-vacio { font-size: 18px; opacity: .65; }
    .l1-esc img { display: block; width: 26px; height: 26px; object-fit: contain; }
    .l1-hora {
        font: 700 22.7px/1 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif;
        color: #F7F7F6; letter-spacing: -1.4px; word-spacing: 1px; white-space: nowrap;
    }

    /* CELULAR / TÁCTIL: la tira corre sola (un script mueve el scroll; se frena al
       tocarla) y además se desliza con el dedo; la card grande se muestra FIJA,
       centrada y siempre dentro de la pantalla, por encima de todo. */
    @media (max-width: 760px), (hover: none) {
        .l1-tira { overflow-x: auto; overflow-y: hidden; -webkit-overflow-scrolling: touch;
            scrollbar-width: none; overscroll-behavior-x: contain; }
        .l1-tira::-webkit-scrollbar { display: none; }
        .l1-track { animation: none !important; transform: none !important; will-change: auto; }
        .l1-grp { min-width: 100vw; padding-right: 4px; }
        .l1-day { flex: 0 0 auto; }
        .l1-m { flex: 0 0 150px; padding: 0 6px; }
        .l1-card {
            position: fixed; left: 50%; top: 92px; width: min(340px, calc(100vw - 24px));
            transform: translateX(-50%) translateY(-6px) scale(.92); z-index: 10000;
        }
        .l1-m:hover .l1-card { transform: translateX(-50%) translateY(0) scale(1); }
    }

    /* Menú de la izquierda (CALENDAR / FACTURE / RANKING) → pasa al desplegable ⋮
       cuando no entra: así nunca se encima con LOGIN / PASS. (!important porque
       `.st-key-l1_left > *` fuerza display:flex.) */
    @media (max-width: 1340px) {
        .l1-nav, [class*="st-key-l1_nav"], .st-key-l1_left > [class*="st-key-l1_nav"] { display: none !important; }
        .st-key-l1_menu_movil { display: block !important; margin-left: 22px !important; width: 30px !important;
            flex: 0 0 30px !important; position: relative; z-index: 5; }
    }
    @media (max-width: 940px) {
        [class*="st-key-l1_b1"] button::after, [class*="st-key-l1_b2"] button::after, .l1-chip::after { display: none; }
        [class*="st-key-l1_b1"], [class*="st-key-l1_b2"] { width: 66px !important; flex: 0 0 66px !important; }
        [class*="st-key-l1_b1"] { margin-right: 14px !important; }
    }

    @media (max-width: 760px) {
        .st-key-l1_header { padding: 0 12px 0 14px; }
        [class*="st-key-l1_b1"], [class*="st-key-l1_b2"] { width: 66px !important; flex: 0 0 66px !important; }
        [class*="st-key-l1_b1"] { margin-right: 14px !important; }
        .st-key-l1_left > *:first-child { flex: 0 0 96px !important; width: 96px !important; min-width: 96px !important; }
        .l1-left, .l1-logo { width: 96px !important; min-width: 96px !important; flex: 0 0 96px !important; }
        [class*="st-key-l1_b1"] button::after, [class*="st-key-l1_b2"] button::after, .l1-chip::after { display: none; }
    }
    </style>
    """,
    unsafe_allow_html=True,
)

# Lugar reservado ARRIBA DE TODO para la barra + la tira. Se completa más
# abajo (cuando ya se sabe si hay sesión iniciada), pero queda siempre primero.
# ══════════════════════════════════════════════════════════════════════════
# IDIOMAS — Français · English (UK) · Español
# El menú del globo (arriba a la derecha; en el celular, dentro de ⋮) cambia
# TODA la app. La lógica de la app sigue en español: lo que se traduce es lo
# que se VE (textos, placeholders, tooltips), con un traductor que corre en el
# navegador a partir del diccionario `_I18N_TXT`. Para cambiar el idioma con el
# que arranca la app, editar LANG_DEFECTO ("es", "fr" o "en"); también se puede
# abrir con ?lang=fr / ?lang=en / ?lang=es en la URL.
# Para agregar o corregir una traducción basta con tocar una línea de
# `_I18N_TXT`  (formato:  texto original||francés||inglés||español).
# ══════════════════════════════════════════════════════════════════════════
import re as _re_i18n

LANG_DEFECTO = "es"
_IDIOMAS = {"fr": ("FR", "Français"), "en": ("EN", "English (UK)"), "es": ("ES", "Español")}

_I18N_TXT = r'''
# formato: clave||fr||en||es(opcional)   · "=" = sin cambios · "@" = solo si todo el texto del nodo es la clave · "!" = distingue mayúsculas
# ─── barra superior / navegación ───
!CALENDAR||CALENDRIER||=||CALENDARIO
FACTURE NUMÉRIQUE||=||DIGITAL SLIP||BOLETA DIGITAL
!LOGIN||CONNEXION||LOG IN||INGRESAR
!PASS||PASS||PASS||PASE
SALIR||QUITTER||LOG OUT||=
JUGADOR||JOUEUR||PLAYER||=
Cerrar sesión||Se déconnecter||Log out||=
Idioma||Langue||Language||=
# ─── días / meses / fechas ───
!MON||LUN||=||LUN
!TUE||MAR||=||MAR
!WED||MER||=||MIÉ
!THU||JEU||=||JUE
!FRI||VEN||=||VIE
!SAT||SAM||=||SÁB
!SUN||DIM||=||DOM
!JANUARY||JANVIER||=||ENERO
!FEBRUARY||FÉVRIER||=||FEBRERO
!MARCH||MARS||=||MARZO
!APRIL||AVRIL||=||ABRIL
!MAY||MAI||=||MAYO
!JUNE||JUIN||=||JUNIO
!JULY||JUILLET||=||JULIO
!AUGUST||AOÛT||=||AGOSTO
!SEPTEMBER||SEPTEMBRE||=||SEPTIEMBRE
!OCTOBER||OCTOBRE||=||OCTUBRE
!NOVEMBER||NOVEMBRE||=||NOVIEMBRE
!DECEMBER||DÉCEMBRE||=||DICIEMBRE
!JAN||JAN||=||ENE
!FEB||FÉV||=||FEB
!MAR||MAR||=||MAR
!APR||AVR||=||ABR
!JUN||JUIN||=||JUN
!JUL||JUIL||=||JUL
!AUG||AOÛ||=||AGO
!SEP||SEP||=||SEP
!OCT||OCT||=||OCT
!NOV||NOV||=||NOV
!DEC||DÉC||=||DIC
Enero||Janvier||January
Febrero||Février||February
Marzo||Mars||March
Abril||Avril||April
Mayo||Mai||May
Junio||Juin||June
Julio||Juillet||July
Agosto||Août||August
Septiembre||Septembre||September
Octubre||Octobre||October
Noviembre||Novembre||November
Diciembre||Décembre||December
!DATE TBC||DATE À CONFIRMER||=||FECHA A CONFIRMAR
!TBC||À CONFIRMER||=||A CONFIRMAR
Fecha a confirmar||Date à confirmer||Date to be confirmed
!MATCHDAY||JOURNÉE||=||JORNADA
!FULL TIME||FIN DU MATCH||=||FINAL
!KICK-OFF · HORA ARG||COUP D’ENVOI · HEURE ARG||KICK-OFF · ARG TIME||INICIO · HORA ARG
!KICK-OFF · ARG||COUP D’ENVOI · ARG||=||INICIO · ARG
# ─── calendario ───
Calendario||Calendrier||Calendar
PRONOSTICAR||PRONOSTIQUER||PREDICT||=
PRONÓSTICOS||PRONOSTICS||PREDICTIONS||=
PRONÓSTICOS POR PARTIDO||PRONOSTICS PAR MATCH||PREDICTIONS BY MATCH||=
se revelan cuando arranca cada partido||dévoilés au coup d’envoi de chaque match||revealed at kick-off of each match||=
¿QUIÉN APOSTÓ A QUÉ?||QUI A PARIÉ SUR QUOI ?||WHO PREDICTED WHAT?||=
¿CÓMO VIENEN LOS PRONÓSTICOS?||OÙ EN SONT LES PRONOSTICS ?||HOW ARE THE PREDICTIONS SHAPING UP?||=
Nombres ocultos: se revelan solos cuando arranca el partido.||Noms masqués : dévoilés automatiquement au coup d’envoi.||Names hidden: revealed automatically at kick-off.||=
PRÓXIMA||PROCHAINE||UPCOMING||=
Todavía no hay partidos cargados.||Aucun match pour l’instant.||No matches loaded yet.||=
Antes del partido||Avant le match||Before the match||=
solo se ve cuántos eligieron 1 / X / 2.||seul le nombre de choix pour 1 / N / 2 est visible.||only the number of picks for 1 / X / 2 is shown.||=
Desde el pitazo inicial||Dès le coup d’envoi||From kick-off||=
se revela quién apostó a qué y con qué marcador.||on dévoile qui a parié sur quoi, et avec quel score.||it is revealed who predicted what, and with which score.||=
GANADORES Y TABLA POR JORNADA||VAINQUEURS ET CLASSEMENT PAR JOURNÉE||WINNERS AND TABLE BY MATCHDAY||=
VER TABLA COMPLETA · cómo quedaron las posiciones||VOIR LE CLASSEMENT COMPLET · évolution des positions||FULL TABLE · how the positions changed||=
TU PRONÓSTICO||TON PRONOSTIC||YOUR PREDICTION||=
‹ Volver al calendario||‹ Retour au calendrier||‹ Back to calendar||=
Para pronosticar este partido tenés que ingresar.||Pour pronostiquer ce match, connecte-toi.||You need to log in to predict this match.||=
Entrá con tu usuario, o creá tu cuenta en un minuto. Después te volvemos a traer acá.||Connecte-toi, ou crée ton compte en une minute. On te ramène ici ensuite.||Log in, or create your account in a minute. We'll bring you back here afterwards.||=
Todavía no pronosticaste este partido||Tu n’as pas encore pronostiqué ce match||You haven't predicted this match yet||=
GUARDAR MARCADOR||ENREGISTRER LE SCORE||SAVE SCORE||=
Opcional · marcador exacto (3 pts)||Optionnel · score exact (3 pts)||Optional · exact score (3 pts)||=
Jornada||Journée||Matchday
JORNADA||JOURNÉE||MATCHDAY
partidos||matchs||matches
jugados||joués||played
Estadio a confirmar||Stade à confirmer||Stadium to be confirmed
Todavía no hay partidos cargados en la tabla||Aucun match n’est encore chargé dans la table||No matches have been loaded into the table yet:
# ─── tabla de posiciones ───
@J.||J.||P.||PJ
@G-N-P||G-N-P||W-D-L||G-E-P
# ─── ranking / tarjeta del jugador ───
Sesión iniciada||Connecté||Signed in||=
Fuera del||Hors du||Outside the
Sin fechas||Aucune journée||No matchdays
asignadas||assignée||assigned
Sin puntos||Aucun point||No points
todavía||pour l’instant||yet
¡Líder!||Leader !||Leader!
Puntos del mes||Points du mois||Points this month
Marcador exacto (3 pts)||Score exact (3 pts)||Exact score (3 pts)
Solo signo (1 pt)||Résultat seul (1 pt)||Outcome only (1 pt)
Del líder||Du leader||From the leader
Ranking y puntos del mes||Ranking et points du mois||Ranking and points this month
Todavía no hay fechas asignadas a este mes||Aucune journée n’est encore assignée à ce mois||No matchdays have been assigned to this month yet
Sin resultados de este mes todavía||Aucun résultat ce mois-ci pour l’instant||No results this month yet
Aciertos por fecha||Pronostics justes par journée||Correct picks by matchday
aciertos||pronostics justes||correct picks
Boleta||Bulletin||Slip
Cambiar mi foto||Changer ma photo||Change my photo
Quitar mi foto||Retirer ma photo||Remove my photo
Foto actualizada.||Photo mise à jour.||Photo updated.
Foto eliminada.||Photo supprimée.||Photo removed.
No se pudo guardar la foto. Probá de nuevo o avisale al admin.||Impossible d’enregistrer la photo. Réessaie ou préviens l’admin.||The photo could not be saved. Try again or let the admin know.
No pudimos procesar esa imagen: ||Impossible de traiter cette image : ||We couldn’t process that image: 
No se pudo quitar la foto. Probá de nuevo.||Impossible de retirer la photo. Réessaie.||The photo could not be removed. Try again.
Alias/CBU cargado||Alias/CBU enregistré||Alias/CBU saved
Falta cargar Alias/CBU||Alias/CBU à renseigner||Alias/CBU still to be added
PAGA||PAYÉE||PAID
PENDIENTE||EN ATTENTE||PENDING
Alias / CBU para cobrar el premio (ya cargado, tocá para editar)||Alias / CBU pour recevoir le prix (déjà enregistré, touche pour modifier)||Alias / CBU to receive your prize (already saved, tap to edit)
Alias / CBU para cobrar el premio||Alias / CBU pour recevoir le prix||Alias / CBU to receive your prize
Cargá tu Alias o CBU de Mercado Pago / banco. Es lo que el admin va a usar para transferirte el premio si ganás, así que revisalo bien antes de guardar.||Renseigne ton Alias ou CBU Mercado Pago / banque. C’est ce que l’admin utilisera pour te virer le prix si tu gagnes, alors vérifie-le bien avant d’enregistrer.||Enter your Mercado Pago / bank Alias or CBU. The admin will use it to transfer your prize if you win, so check it carefully before saving.
Alias o CBU||Alias ou CBU||Alias or CBU
Ej: juan.perez.mp||Ex. : juan.perez.mp||E.g. juan.perez.mp
Guardar Alias/CBU||Enregistrer l’Alias/CBU||Save Alias/CBU
Escribí un Alias o CBU antes de guardar.||Saisis un Alias ou CBU avant d’enregistrer.||Enter an Alias or CBU before saving.
Alias/CBU guardado.||Alias/CBU enregistré.||Alias/CBU saved.
Tu participación está pausada por el administrador: no vas a aparecer en el ranking ni contar para el pozo mientras dure la pausa, pero podés seguir cargando/editando tu boleta con normalidad.||Ta participation est suspendue par l’administrateur : tu n’apparaîtras pas au ranking et ne compteras pas pour la cagnotte pendant la pause, mais tu peux continuer à remplir/modifier ton bulletin normalement.||Your participation has been paused by the administrator: you won’t appear in the ranking or count towards the pot during the pause, but you can keep filling in and editing your slip as normal.
Tu participación está pausada por el administrador para esta instancia del Prode. Si creés que es un error, consultale al admin.||Ta participation est suspendue par l’administrateur pour cette édition du Prode. Si tu penses que c’est une erreur, demande à l’admin.||Your participation has been paused by the administrator for this round of the Prode. If you think this is a mistake, ask the admin.
Tu inscripción todavía no está confirmada. El organizador te va a habilitar apenas registre tu pago. Cuando estés habilitado vas a poder cargar tu boleta y participar.||Ton inscription n’est pas encore confirmée. L’organisateur t’activera dès qu’il aura enregistré ton paiement. Une fois activé, tu pourras remplir ton bulletin et participer.||Your registration is not confirmed yet. The organiser will enable you as soon as your payment is recorded. Once enabled, you’ll be able to fill in your slip and take part.
Iniciá sesión con LOGIN, creá tu cuenta con PASS, o entrá como Admin desde LOGIN para acceder a la Boleta Digital.||Connecte-toi avec CONNEXION, crée ton compte avec PASS, ou entre en tant qu’Admin depuis CONNEXION pour accéder au Bulletin numérique.||Log in with LOG IN, create your account with PASS, or enter as Admin from LOG IN to access the Digital Slip.||Iniciá sesión con INGRESAR, creá tu cuenta con PASE, o entrá como Admin desde INGRESAR para acceder a la Boleta Digital.
# ─── ingresar / crear cuenta / admin ───
Ingresar como:||Se connecter en tant que :||Log in as:
Ingresar||Connexion||Log in
Usuario admin||Identifiant admin||Admin username
Contraseña actual||Mot de passe actuel||Current password
Nueva contraseña (a elección)||Nouveau mot de passe (au choix)||New password (your choice)
Nueva contraseña para||Nouveau mot de passe pour||New password for
Contraseña de||Mot de passe de||Password for
Contraseña||Mot de passe||Password
Usuario o contraseña de admin incorrectos.||Identifiant ou mot de passe admin incorrect.||Incorrect admin username or password.
Usuario o contraseña incorrectos.||Identifiant ou mot de passe incorrect.||Incorrect username or password.
Usuario||Identifiant||Username
Error al ingresar: ||Erreur de connexion : ||Login error: 
Crear cuenta||Créer un compte||Create account
Tu nombre||Ton nom||Your name
Elegí un usuario||Choisis un identifiant||Choose a username
Elegí una contraseña||Choisis un mot de passe||Choose a password
Completá nombre, usuario y contraseña.||Renseigne ton nom, ton identifiant et ton mot de passe.||Enter your name, username and password.
Ese usuario ya existe, elegí otro.||Cet identifiant existe déjà, choisis-en un autre.||That username already exists, please choose another.
¡Cuenta creada! Ya podés cargar tu boleta.||Compte créé ! Tu peux maintenant remplir ton bulletin.||Account created! You can now fill in your slip.
Error al crear la cuenta: ||Erreur lors de la création du compte : ||Error creating the account: 
Panel Admin||Panneau admin||Admin panel
ADMIN ACTIVO||ADMIN ACTIF||ADMIN ACTIVE
Supabase key activa: ||Clé Supabase active : ||Active Supabase key: 
 — NO es service_role|| — n’est PAS service_role|| — is NOT service_role
No se pudo leer/decodificar SUPABASE_KEY||Impossible de lire/décoder SUPABASE_KEY||Could not read/decode SUPABASE_KEY
Marcador exacto habilitado||Score exact activé||Exact score enabled
Deshabilitar carga de marcador exacto||Désactiver la saisie du score exact||Disable exact score entry
Los jugadores dejan de poder cargar/editar el marcador exacto (goles). Los picks de 1/X/2 siguen funcionando normal. Vos como admin no te ves afectado.||Les joueurs ne peuvent plus saisir/modifier le score exact (buts). Les choix 1/X/2 fonctionnent normalement. En tant qu’admin, tu n’es pas concerné.||Players can no longer enter/edit the exact score (goals). 1/X/2 picks keep working as normal. You, as admin, are not affected.
Marcador exacto DESHABILITADO||Score exact DÉSACTIVÉ||Exact score DISABLED
Habilitar carga de marcador exacto||Activer la saisie du score exact||Enable exact score entry
Los jugadores vuelven a poder cargar/editar el marcador exacto normalmente.||Les joueurs peuvent de nouveau saisir/modifier le score exact normalement.||Players can enter/edit the exact score as normal again.
# ─── pagos (mensajes heredados) ───
¡Pago acreditado! Ya podés participar — bienvenido de nuevo.||Paiement crédité ! Tu peux participer — bon retour.||Payment received! You can now take part — welcome back.
No pudimos confirmar el pago todavía. Si ya pagaste, esperá unos segundos y volvé a entrar, o usá el botón 'Ya pagué, verificar ahora' más abajo.||Nous n’avons pas encore pu confirmer le paiement. Si tu as déjà payé, attends quelques secondes et reconnecte-toi, ou utilise le bouton « J’ai payé, vérifier maintenant » ci-dessous.||We couldn’t confirm the payment yet. If you’ve already paid, wait a few seconds and log in again, or use the “I’ve paid, check now” button below.
Tu pago está pendiente de acreditación. Volvé a entrar en unos minutos.||Ton paiement est en attente de crédit. Reconnecte-toi dans quelques minutes.||Your payment is awaiting confirmation. Log in again in a few minutes.
El pago no se pudo procesar. Podés intentarlo de nuevo desde acá abajo.||Le paiement n’a pas pu être traité. Tu peux réessayer ci-dessous.||The payment could not be processed. You can try again below.
Te volvimos a loguear automáticamente. Si ya pagaste, puede tardar unos segundos en acreditarse — usá el botón 'Ya pagué, verificar ahora' más abajo si hace falta.||Nous t’avons reconnecté automatiquement. Si tu as déjà payé, le crédit peut prendre quelques secondes — utilise le bouton « J’ai payé, vérifier maintenant » ci-dessous si besoin.||We’ve logged you back in automatically. If you’ve already paid, it may take a few seconds to be credited — use the “I’ve paid, check now” button below if needed.
# ─── boleta: signos y estados ───
Empate (X)||Nul (X)||Draw (X)
Local (1)||Domicile (1)||Home (1)
Visitante (2)||Extérieur (2)||Away (2)
1 · LOCAL||1 · DOMICILE||1 · HOME
X · EMPATE||X · NUL||X · DRAW
2 · VISITANTE||2 · EXTÉRIEUR||2 · AWAY
2 · VISIT.||2 · EXT.||2 · AWAY
Sin pronóstico||Aucun pronostic||No prediction
Empató||A fait match nul||Drew
Ganó||A gagné||Won
Perdió||A perdu||Lost
Tu pronóstico: ||Ton pronostic : ||Your prediction: 
Pronósticos cerrados (desde||Pronostics clôturés (depuis||Predictions closed (from
 min. antes del partido)|| min avant le match)|| min before kick-off)
Cierre de pronóstico: ||Clôture des pronostics : ||Prediction deadline: 
 (ARG) · Ahora: || (ARG) · Maintenant : || (ARG) · Now: 
Resultado exacto||Score exact||Exact score
Acertaste el signo||Résultat correct||Correct outcome
No acertaste · Resultado: ||Raté · Résultat : ||Missed · Result: 
Sin pronóstico · Fue: ||Aucun pronostic · C’était : ||No prediction · It was: 
Tocá para cargar el marcador exacto||Touche pour saisir le score exact||Tap to enter the exact score
Deshabilitado||Désactivé||Disabled
Goles local||Buts domicile||Home goals
Goles visitante||Buts extérieur||Away goals
Goles ||Buts ||Goals 
Fecha ||Journée ||Matchday 
Todavía no hay partidos cargados.||Aucun match n’est encore chargé.||No matches have been loaded yet.
No se pudieron cargar los partidos: ||Impossible de charger les matchs : ||Matches could not be loaded: 
Cierre automático de pronósticos por horario: activo.||Clôture automatique des pronostics selon l’horaire : activée.||Automatic prediction cut-off by kick-off time: active.
Este partido ya arrancó (o está a punto de arrancar) y el plazo para pronosticarlo se cerró. No se guardó el cambio.||Ce match a déjà commencé (ou est sur le point de commencer) et le délai pour pronostiquer est clos. La modification n’a pas été enregistrée.||This match has already started (or is about to) and the deadline to predict it has passed. The change was not saved.
No se guardó (0 filas afectadas). Probablemente RLS está bloqueando el UPDATE en 'pronosticos' para la key usada.||Non enregistré (0 ligne affectée). RLS bloque probablement l’UPDATE sur « pronosticos » pour la clé utilisée.||Not saved (0 rows affected). RLS is probably blocking the UPDATE on 'pronosticos' for the key used.
No se guardó (0 filas insertadas). Probablemente RLS está bloqueando el INSERT en 'pronosticos' para la key usada.||Non enregistré (0 ligne insérée). RLS bloque probablement l’INSERT sur « pronosticos » pour la clé utilisée.||Not saved (0 rows inserted). RLS is probably blocking the INSERT on 'pronosticos' for the key used.
Pronóstico guardado: ||Pronostic enregistré : ||Prediction saved: 
No se pudo guardar: ||Impossible d’enregistrer : ||Could not save: 
Se ejecutó el borrado pero el pronóstico sigue en la base. Revisar RLS (policy de DELETE).||La suppression a été exécutée mais le pronostic est toujours en base. Vérifier RLS (policy DELETE).||The delete ran but the prediction is still in the database. Check RLS (DELETE policy).
Pronóstico reseteado.||Pronostic réinitialisé.||Prediction reset.
No se pudo resetear: ||Impossible de réinitialiser : ||Could not reset: 
Resetear||Réinitialiser||Reset
Borra el pronóstico cargado para este partido.||Efface le pronostic saisi pour ce match.||Deletes the prediction entered for this match.
# ─── admin: reseteos / resultados ───
los pronósticos de||les pronostics de||the predictions of
en la Fecha||dans la Journée||in Matchday
Se borran su marcador, signo y puntos de esos partidos,||Leur score, résultat et points pour ces matchs seront effacés,||Their score, outcome and points for those matches will be deleted,
incluso los que ya se jugaron||y compris ceux déjà joués||including those already played
No se puede deshacer.||Cette action est irréversible.||This cannot be undone.
TODOS||TOUS||ALL
¿Resetear||Réinitialiser||Reset
Sí, resetear esta boleta||Oui, réinitialiser ce bulletin||Yes, reset this slip
Se ejecutó el reseteo pero quedaron||La réinitialisation a été exécutée mais il reste||The reset ran but there are still
pronósticos sin borrar en la base. Revisar RLS (policy de DELETE) o restricciones de foreign key.||pronostics non supprimés en base. Vérifier RLS (policy DELETE) ou les contraintes de clé étrangère.||predictions not deleted in the database. Check RLS (DELETE policy) or foreign key constraints.
 reseteada en la Fecha || réinitialisé dans la Journée || reset in Matchday 
Boleta de ||Bulletin de ||Slip of 
Error al resetear la boleta: ||Erreur lors de la réinitialisation du bulletin : ||Error resetting the slip: 
Resetear boleta de este jugador en esta fecha (incluso ya jugada)||Réinitialiser le bulletin de ce joueur pour cette journée (même déjà jouée)||Reset this player’s slip for this matchday (even if already played)
Borra el marcador, signo y puntos que cargó||Efface le score, le résultat et les points saisis par||Deletes the score, outcome and points entered by
 para TODOS los partidos de esta fecha, aunque ya se hayan jugado.|| pour TOUS les matchs de cette journée, même déjà joués.|| for ALL matches of this matchday, even if already played.
Jugadores registrados||Joueurs inscrits||Registered players
Jugadores||Joueurs||Players
Boletas de Jugadores||Bulletins des joueurs||Player slips
Meses (Ranking)||Mois (Ranking)||Months (Ranking)
Cargá el resultado real de cada partido. Los pronósticos se comparan automáticamente: 1 punto si acertaron el signo (1/X/2), 3 puntos en total si acertaron el marcador exacto.||Saisis le résultat réel de chaque match. Les pronostics sont comparés automatiquement : 1 point pour le bon résultat (1/X/2), 3 points au total pour le score exact.||Enter the real result of each match. Predictions are compared automatically: 1 point for the correct outcome (1/X/2), 3 points in total for the exact score.
los partidos de la Fecha||les matchs de la Journée||the matches of Matchday
Se borran los resultados y los puntos ya asignados de esos partidos,||Les résultats et les points déjà attribués pour ces matchs seront effacés,||The results and points already awarded for those matches will be deleted,
Sí, resetear toda la fecha||Oui, réinitialiser toute la journée||Yes, reset the whole matchday
Reseteando toda la Fecha||Réinitialisation de toute la Journée||Resetting the whole Matchday
Se ejecutó el reseteo pero los partidos||La réinitialisation a été exécutée mais les matchs||The reset ran but the matches
 siguen con resultado cargado en la base. Revisar RLS/triggers.|| ont toujours un résultat en base. Vérifier RLS/triggers.|| still have a result in the database. Check RLS/triggers.
 reseteada por completo.|| entièrement réinitialisée.|| fully reset.
Error al resetear la fecha: ||Erreur lors de la réinitialisation de la journée : ||Error resetting the matchday: 
Resetear TODA la fecha (incluso ya jugada)||Réinitialiser TOUTE la journée (même déjà jouée)||Reset the WHOLE matchday (even if already played)
Borra el resultado y los puntos de TODOS los partidos de esta fecha, aunque ya se hayan jugado y cargado.||Efface le résultat et les points de TOUS les matchs de cette journée, même déjà joués et saisis.||Deletes the result and points of ALL matches of this matchday, even if already played and entered.
Resultado: ||Résultat : ||Result: 
Sin resultado||Sans résultat||No result
Guardar||Enregistrer||Save
Guardando resultado y recalculando puntos…||Enregistrement du résultat et recalcul des points…||Saving result and recalculating points…
Verifiqué con un SELECT fresco después del UPDATE y el valor en la base sigue siendo el viejo. El UPDATE NO se aplicó de verdad (no es solo un tema de respuesta vacía).||J’ai vérifié avec un SELECT frais après l’UPDATE et la valeur en base est toujours l’ancienne. L’UPDATE n’a PAS vraiment été appliqué (ce n’est pas juste une réponse vide).||I checked with a fresh SELECT after the UPDATE and the value in the database is still the old one. The UPDATE was NOT really applied (it isn’t just an empty response).
Fila encontrada en la base: ||Ligne trouvée en base : ||Row found in the database: 
 pronóstico(s) de este partido no tienen jugador_id/partido_id/signo_pred válidos (id: || pronostic(s) de ce match n’ont pas de jugador_id/partido_id/signo_pred valides (id : || prediction(s) for this match don’t have a valid jugador_id/partido_id/signo_pred (id: 
). No se les calculó puntaje (no son boletas reales de nadie). Convendría revisarlos y borrarlos a mano en Supabase si son basura.||). Aucun score calculé (ce ne sont les bulletins de personne). Il vaudrait mieux les vérifier et les supprimer à la main dans Supabase s’ils sont inutiles.||). No score was calculated (they aren’t anyone’s real slips). It would be worth checking and deleting them by hand in Supabase if they’re junk.
El guardado de puntos en lote falló y se guardó de a uno como respaldo. Error original: ||L’enregistrement groupé des points a échoué et a été fait un par un en secours. Erreur d’origine : ||The bulk save of points failed and was done one by one as a fallback. Original error: 
Resultado guardado: ||Résultat enregistré : ||Result saved: 
Error al guardar: ||Erreur lors de l’enregistrement : ||Error saving: 
Resetear partido||Réinitialiser le match||Reset match
Vuelve el partido a 'no disputado': borra el resultado y los puntos ya asignados (funciona aunque ya se haya jugado).||Remet le match à « non disputé » : efface le résultat et les points déjà attribués (fonctionne même si le match a déjà été joué).||Sets the match back to 'not played': deletes the result and points already awarded (works even if it has already been played).
Reseteando partido…||Réinitialisation du match…||Resetting match…
Se intentó resetear el partido pero el valor en la base sigue siendo el viejo: ||On a tenté de réinitialiser le match mais la valeur en base est toujours l’ancienne : ||An attempt was made to reset the match but the value in the database is still the old one: 
Revisar RLS/triggers.||Vérifier RLS/triggers.||Check RLS/triggers.
 reseteado a no disputado.|| remis à « non disputé ».|| reset to not played.
Partido ||Match ||Match 
Modificar horario — ||Modifier l’horaire — ||Change kick-off time — 
Fecha del partido||Date du match||Match date
Hora del partido||Heure du match||Match time
Guardar horario||Enregistrer l’horaire||Save kick-off time
Guardando horario…||Enregistrement de l’horaire…||Saving kick-off time…
Se ejecutó el guardado pero el horario en la base sigue distinto: ||L’enregistrement a été exécuté mais l’horaire en base est toujours différent : ||The save ran but the time in the database is still different: 
Horario actualizado: ||Horaire mis à jour : ||Time updated: 
Error al actualizar el horario: ||Erreur lors de la mise à jour de l’horaire : ||Error updating the time: 
No se pudo interpretar fecha/hora del partido||Impossible d’interpréter la date/heure du match||Could not interpret the match date/time
# ─── admin: jugadores ───
Crear jugador manualmente||Créer un joueur manuellement||Create player manually
Nombre||Nom||Name
Crear jugador (contraseña autogenerada)||Créer le joueur (mot de passe généré automatiquement)||Create player (auto-generated password)
Completá nombre y usuario.||Renseigne le nom et l’identifiant.||Enter a name and username.
Ese usuario ya existe.||Cet identifiant existe déjà.||That username already exists.
Jugador creado. Usuario: ||Joueur créé. Identifiant : ||Player created. Username: 
 · Contraseña: || · Mot de passe : || · Password: 
(copiala ahora).||(copie-le maintenant).||(copy it now).
Error al crear jugador: ||Erreur lors de la création du joueur : ||Error creating player: 
Resetear lista completa de participantes||Réinitialiser la liste complète des participants||Reset the full list of participants
La acción es irreversible.||Cette action est irréversible.||This action is irreversible.
Eliminar TODOS los participantes||Supprimer TOUS les participants||Delete ALL participants
¿Estás seguro? Esta acción no se puede deshacer.||Tu es sûr ? Cette action est irréversible.||Are you sure? This cannot be undone.
Sí, eliminar todo||Oui, tout supprimer||Yes, delete everything
Se ejecutó el borrado pero todavía quedan||La suppression a été exécutée mais il reste encore||The delete ran but there are still
 jugadores en la base. Revisar RLS (policy de DELETE) o restricciones de foreign key.|| joueurs en base. Vérifier RLS (policy DELETE) ou les contraintes de clé étrangère.|| players in the database. Check RLS (DELETE policy) or foreign key constraints.
Lista de participantes reseteada.||Liste des participants réinitialisée.||Participant list reset.
Error al resetear: ||Erreur lors de la réinitialisation : ||Error resetting: 
Cancelar||Annuler||Cancel
Marcar a todos como NO pagada la inscripción||Marquer l’inscription de tous comme NON payée||Mark everyone’s registration as NOT paid
Marcar TODOS como NO pagado||Marquer TOUS comme NON payé||Mark ALL as NOT paid
Sí, marcar a todos como NO pagado||Oui, marquer tous comme NON payé||Yes, mark everyone as NOT paid
Se ejecutó la acción pero los jugadores||L’action a été exécutée mais les joueurs||The action ran but the players
 siguen marcados como pagados en la base. Revisar RLS/triggers.|| sont toujours marqués comme payés en base. Vérifier RLS/triggers.|| are still marked as paid in the database. Check RLS/triggers.
Todos los jugadores quedaron como NO pagado.||Tous les joueurs sont maintenant NON payés.||All players are now marked as NOT paid.
Error al actualizar los pagos: ||Erreur lors de la mise à jour des paiements : ||Error updating payments: 
Para poder cargarle una foto a cada participante, corré una vez en Supabase: ||Pour pouvoir ajouter une photo à chaque participant, exécute une fois dans Supabase : ||To be able to add a photo to each participant, run this once in Supabase: 
Participantes habilitados para el pozo: ||Participants éligibles pour la cagnotte : ||Participants eligible for the pot: 
No se pudieron cargar los puntos para el ranking: ||Impossible de charger les points pour le ranking : ||Could not load the points for the ranking: 
Datos de ||Données de ||Data for 
 en la pestaña «Meses (Ranking)». Asignalas ahí para que las cards muestren datos del mes.|| dans l’onglet « Mois (Ranking) ». Assigne-les là pour que les cartes affichent les données du mois.|| in the “Months (Ranking)” tab. Assign them there so the cards show the month’s data.
No hay fechas asignadas a ||Aucune journée assignée à ||No matchdays assigned to 
Pausado||Suspendu||Paused
Inscripción paga||Inscription payée||Registration paid
Sin pagar||Non payé||Unpaid
Sin Alias/CBU||Sans Alias/CBU||No Alias/CBU
Cambiar foto||Changer la photo||Change photo
Foto de ||Photo de ||Photo of 
La foto no quedó guardada en la base. Revisar RLS (policy de UPDATE).||La photo n’a pas été enregistrée en base. Vérifier RLS (policy UPDATE).||The photo wasn’t saved in the database. Check RLS (UPDATE policy).
No se pudo guardar la foto: ||Impossible d’enregistrer la photo : ||Could not save the photo: 
Quitar foto||Retirer la photo||Remove photo
Inscripción pagada||Inscription payée||Registration paid
Marcar como NO pagada||Marquer comme NON payée||Mark as NOT paid
Inscripción NO pagada||Inscription NON payée||Registration NOT paid
Marcar como pagada (manual)||Marquer comme payée (manuel)||Mark as paid (manual)
Alias / CBU para transferir el premio||Alias / CBU pour virer le prix||Alias / CBU to transfer the prize
Todavía no cargó Alias/CBU.||Alias/CBU pas encore renseigné.||Alias/CBU not added yet.
Corregir Alias/CBU||Corriger l’Alias/CBU||Edit Alias/CBU
Alias/CBU de ||Alias/CBU de ||Alias/CBU of 
Visible y habilitado para participar||Visible et autorisé à participer||Visible and enabled to take part
Ocultar / pausar participante||Masquer / suspendre le participant||Hide / pause participant
Oculto / pausado (no cuenta para el pozo, no puede jugar)||Masqué / suspendu (ne compte pas pour la cagnotte, ne peut pas jouer)||Hidden / paused (doesn’t count towards the pot, can’t play)
Guardar cambios||Enregistrer les modifications||Save changes
Nombre y usuario no pueden quedar vacíos.||Le nom et l’identifiant ne peuvent pas être vides.||Name and username cannot be empty.
Ese usuario ya lo está usando otro jugador.||Cet identifiant est déjà utilisé par un autre joueur.||That username is already used by another player.
Datos actualizados.||Données mises à jour.||Details updated.
Error al actualizar: ||Erreur lors de la mise à jour : ||Error updating: 
No disponible (se creó/reseteó antes de guardar la contraseña en texto plano). Establecé una nueva abajo para poder verla.||Non disponible (créé/réinitialisé avant l’enregistrement du mot de passe en clair). Définis-en un nouveau ci-dessous pour pouvoir le voir.||Not available (created/reset before passwords were stored in plain text). Set a new one below to be able to see it.
Establecer esta contraseña||Définir ce mot de passe||Set this password
Escribí una contraseña.||Saisis un mot de passe.||Enter a password.
Generar contraseña aleatoria||Générer un mot de passe aléatoire||Generate random password
¿Eliminar||Supprimer||Delete
Sí, eliminar||Oui, supprimer||Yes, delete
sigue en la base. Revisar RLS (policy de DELETE) o FKs.||est toujours en base. Vérifier RLS (policy DELETE) ou les clés étrangères.||is still in the database. Check RLS (DELETE policy) or FKs.
Se ejecutó el borrado pero||La suppression a été exécutée mais||The delete ran but
Jugador ||Joueur ||Player 
Error al eliminar: ||Erreur lors de la suppression : ||Error deleting: 
Eliminar jugador||Supprimer le joueur||Delete player
No se pudo listar jugadores: ||Impossible de lister les joueurs : ||Could not list players: 
Todavía no hay jugadores registrados.||Aucun joueur n’est encore inscrit.||No players registered yet.
Ver boleta de:||Voir le bulletin de :||View slip of:
Permitir editar esta boleta como admin||Autoriser la modification de ce bulletin en tant qu’admin||Allow editing this slip as admin
Asigná cada Fecha (jornada) al mes que corresponda. Esto se usa para mostrar un ranking separado por mes en la página de Ranking, además del ranking general.||Assigne chaque Journée au mois correspondant. Cela sert à afficher un ranking séparé par mois dans la page Ranking, en plus du ranking général.||Assign each Matchday to its corresponding month. This is used to show a separate ranking per month on the Ranking page, in addition to the overall ranking.
Todavía no hay partidos/fechas cargados en el fixture.||Aucun match/journée n’est encore chargé dans le calendrier.||No matches/matchdays have been loaded into the fixture list yet.
No se pudo leer la tabla `fecha_mes_map`: ||Impossible de lire la table `fecha_mes_map` : ||Could not read the `fecha_mes_map` table: 
¿Corriste el SQL que la crea? Revisá||As-tu exécuté le SQL qui la crée ? Vérifie||Did you run the SQL that creates it? Check
Meses ya usados:||Mois déjà utilisés :||Months already used:
 → mes|| → mois|| → month
Ej: Agosto 2026||Ex. : Août 2026||E.g. August 2026
Guardar asignación de meses||Enregistrer l’assignation des mois||Save month assignment
Asignación de meses guardada.||Assignation des mois enregistrée.||Month assignment saved.
# ─── genéricos (fragmentos sueltos) ───
Error al||Erreur lors de||Error while
No se pudo||Impossible de||Could not
Revisar RLS||Vérifier RLS||Check RLS
Todavía no||Pas encore||Not yet
# ─── WhatsApp ───
Mi boleta · Prode Ligue 1 McDonald's||Mon bulletin · Prode Ligue 1 McDonald's||My slip · Ligue 1 McDonald's Prode
Enviada el ||Envoyé le ||Sent on 
 hs|| h|| 
Gana ||Victoire de ||Win for 
Empate||Match nul||Draw
 cargados)|| saisis)|| entered)
Ligue 1 · Fecha ||Ligue 1 · Journée ||Ligue 1 · Matchday 
Todavía no cargué ningún pronóstico||Je n’ai encore saisi aucun pronostic||I haven’t entered any predictions yet
 pronósticos cargados|| pronostics saisis|| predictions entered
Enviar mis pronósticos por WhatsApp||Envoyer mes pronostics par WhatsApp||Send my predictions via WhatsApp
Total: ||Total : ||Total: 
# ─── textos propios de Streamlit (inglés → idioma elegido) ───
Browse files||Parcourir les fichiers||=||Buscar archivos
Drag and drop file here||Glissez-déposez un fichier ici||=||Arrastrá y soltá un archivo acá
Press Enter to apply||Appuyez sur Entrée pour valider||=||Presioná Enter para aplicar
No results||Aucun résultat||=||Sin resultados

Error al conectar con la base de datos: ||Erreur de connexion à la base de données : ||Error connecting to the database: 
Cargar Resultados||Saisir les résultats||Enter results
GANADORES POR JORNADA||GAGNANTS PAR JOURNÉE||WINNERS BY MATCHDAY
GANADORES||GAGNANTS||WINNERS
registro fecha a fecha||historique journée par journée||matchday-by-matchday record
EN JUEGO||EN COURS||IN PLAY
CERRADA||TERMINÉE||FINISHED
Sin ganador todavía||Pas encore de gagnant||No winner yet
Todavía no hay jornadas con ganador||Aucune journée avec gagnant pour l’instant||No matchdays with a winner yet
puntos de la jornada||points de la journée||points for the matchday
se renueva fecha a fecha||se renouvelle à chaque journée||renews every matchday
Efectividad (aciertos sobre partidos jugados)||Taux de réussite (pronostics justes sur matchs joués)||Success rate (correct picks out of matches played)
efectividad: aciertos sobre partidos jugados.||taux de réussite : pronostics justes sur matchs joués.||success rate: correct picks out of matches played.
Esto ||Cela ||This 
elimina TODOS los jugadores y sus pronósticos||supprime TOUS les joueurs et leurs pronostics||deletes ALL players and their predictions
Pone||Met||Sets
@a||pour||for
 los jugadores de una sola vez, en vez de tener que desmarcarlos uno por uno. Útil para arrancar una nueva instancia/mes del Prode desde cero en materia de pagos. No toca el estado de pausado/activo de nadie. Los pagos de Mercado Pago ya registrados quedan como "usados": no vuelven a habilitar a nadie automáticamente.|| les joueurs en une seule fois, au lieu de les décocher un par un. Utile pour repartir de zéro côté paiements sur une nouvelle édition/mois du Prode. Ne modifie pas l’état suspendu/actif de qui que ce soit. Les paiements Mercado Pago déjà enregistrés sont marqués comme « utilisés » : ils ne réactivent plus personne automatiquement.|| players at once, instead of unticking them one by one. Useful for starting a new round/month of the Prode from scratch as far as payments go. It doesn’t touch anyone’s paused/active status. Mercado Pago payments already recorded are marked as “used”: they no longer re-enable anyone automatically.
¿Confirmás marcar a||Confirmes-tu marquer||Do you confirm marking
 los jugadores como NO pagada la inscripción? Van a dejar de poder cargar boleta hasta que vuelvan a pagar (o hasta que los marques pagados de nuevo).|| les joueurs comme inscription NON payée ? Ils ne pourront plus remplir de bulletin tant qu’ils n’auront pas payé de nouveau (ou tant que tu ne les remarqueras pas comme payés).|| players as NOT paid? They will no longer be able to fill in a slip until they pay again (or until you mark them as paid again).
(no del ranking general). Puntos = suma de lo ganado en cada partido de las fechas asignadas a este mes en la pestaña «Meses» (1 por acertar el signo, 3 por el marcador exacto). Solo entran jugadores con inscripción paga y activos. Mismos puntos = misma posición (1°, 2°, 2°, 4°…).||(pas du ranking général). Points = somme des points gagnés à chaque match des journées assignées à ce mois dans l’onglet « Mois » (1 pour le bon résultat, 3 pour le score exact). Seuls les joueurs inscrits payants et actifs comptent. Mêmes points = même position (1er, 2e, 2e, 4e…).||(not the overall ranking). Points = sum of what was won in each match of the matchdays assigned to this month in the “Months” tab (1 for the correct outcome, 3 for the exact score). Only paid-up, active players count. Same points = same position (1st, 2nd, 2nd, 4th…).
Con service_role esto descarta RLS. Revisar: ¿el 'id' que usa esta fila realmente existe en la tabla? ¿hay un trigger en 'partidos' que revierte el cambio? ¿la app está apuntando a otro proyecto/URL de Supabase distinto al que estás mirando en el dashboard?||Avec service_role, RLS est exclu. Vérifier : l’« id » de cette ligne existe-t-il vraiment dans la table ? Y a-t-il un trigger sur « partidos » qui annule la modification ? L’app pointe-t-elle vers un autre projet/URL Supabase que celui que tu regardes dans le dashboard ?||With service_role this rules out RLS. Check: does the 'id' used by this row really exist in the table? Is there a trigger on 'partidos' reverting the change? Is the app pointing to a different Supabase project/URL from the one you’re looking at in the dashboard?
Datos de||Données de||Data for
# ─── agregados del archivo nuevo (login, RANKING, posiciones, boleta) ───
BIENVENIDO||BIENVENUE||WELCOME
DE VUELTA||DE RETOUR||BACK
Ingresar como||Se connecter en tant que||Log in as
tu usuario||ton identifiant||your username
¿Todavía no tenés cuenta?||Pas encore de compte ?||Don’t have an account yet?
¿Ya tenés cuenta?||Tu as déjà un compte ?||Already have an account?
CREÁ||CRÉE||CREATE
TU CUENTA||TON COMPTE||YOUR ACCOUNT
TU PASE AL PRODE||TON PASS POUR LE PRODE||YOUR PASS TO THE PRODE
Nombre y apellido||Prénom et nom||First name and surname
sin espacios||sans espaces||no spaces
POSICIONES||CLASSEMENT||STANDINGS
RANKING DE PARTICIPANTES||RANKING DES PARTICIPANTS||PARTICIPANTS’ RANKING
Participante||Participant||Participant
Todavía no hay participantes||Aucun participant pour l’instant||No participants yet
1 punto||1 point||1 point
 si acertás el signo (Local / Empate / Visitante). || si tu trouves le résultat (Domicile / Nul / Extérieur). || if you get the outcome right (Home / Draw / Away). 
3 puntos en total||3 points au total||3 points in total
 si acertás el resultado exacto.|| si tu trouves le score exact.|| if you get the exact score right.
CERRADO||CLÔTURÉ||CLOSED
Signo acertado: 1 pt||Résultat juste : 1 pt||Correct outcome: 1 pt
Marcador exacto: 3 pts||Score exact : 3 pts||Exact score: 3 pts
MI||MON||MY
Local||Domicile||Home
Visitante||Extérieur||Away
Boletas||Bulletins||Slips
Ranking y puntos del mes||Ranking et points du mois||Ranking and points this month
# ─── palabras sueltas (respaldo para cualquier texto no cubierto arriba) ───
pronósticos||pronostics||predictions
pronóstico||pronostic||prediction
partido||match||match
jugadores||joueurs||players
jugador||joueur||player
resultados||résultats||results
resultado||résultat||result
marcador||score||score
signo||résultat||outcome
puntos||points||points
punto||point||point
fechas||journées||matchdays
fecha||journée||matchday
meses||mois||months
mes||mois||month
participantes||participants||participants
participante||participant||participant
aciertos||pronostics justes||correct picks
guardado||enregistré||saved
guardar||enregistrer||save
cargados||saisis||entered
cargado||saisi||entered
cargar||saisir||enter
borrar||effacer||delete
eliminar||supprimer||delete
cuenta||compte||account
La operación no respondió en ||L’opération n’a pas répondu en ||The operation did not respond within 
s (se abandonó la espera para no colgar la página).||s (attente abandonnée pour ne pas bloquer la page).||s (waiting was abandoned so the page would not hang).
Ya pagué, verificar ahora||J’ai payé, vérifier maintenant||I’ve paid, check now'''


@st.cache_data(show_spinner=False)
def _i18n_tabla(lang):
    """Diccionario del idioma `lang` → {"exact": [...], "ci": [...], "node": {...}}."""
    idx = {"fr": 1, "en": 2, "es": 3}[lang]
    exact, ci, node = [], [], {}
    for ln in _I18N_TXT.split("\n"):
        if not ln.strip() or ln.lstrip().startswith("#"):
            continue
        p = ln.split("||")
        if len(p) < 3:
            continue
        clave = p[0]
        val = p[idx] if len(p) > idx else None
        if val is None or val == "=":
            continue
        if clave.startswith("@"):
            node[clave[1:]] = val
        elif clave.startswith("!"):
            exact.append([clave[1:], val])
        else:
            ci.append([clave, val])
    return {"exact": exact, "ci": ci, "node": node, "lang": lang}


@st.cache_resource(show_spinner=False)
def _i18n_regex(lang):
    t = _i18n_tabla(lang)

    def pat(k):
        a = r"(?<!\w)" if k[:1].isalnum() else ""
        b = r"(?!\w)" if k[-1:].isalnum() else ""
        return a + _re_i18n.escape(k) + b

    def build(lst, fl):
        if not lst:
            return None
        return _re_i18n.compile("|".join(pat(k) for k, _ in sorted(lst, key=lambda e: -len(e[0]))), fl)

    return (
        build(t["ci"], _re_i18n.I), build(t["exact"], 0),
        {k: v for k, v in t["ci"]}, {k.lower(): (v.lower() if len(k) > 1 and k == k.upper() and k != k.lower() else v) for k, v in t["ci"]},
        {k: v for k, v in t["exact"]},
    )


def _i18n_aplicar(texto, lang=None):
    """Traduce un texto del lado del servidor (p. ej. el mensaje de WhatsApp)."""
    lang = lang or st.session_state.get("lang", LANG_DEFECTO)
    texto = str(texto)
    rx_ci, rx_ex, cs, lo, ex = _i18n_regex(lang)
    t = _i18n_tabla(lang)

    def cb(m):
        s = m.group(0)
        if s in cs:
            return cs[s]
        v = lo.get(s.lower())
        if v is None:
            return s
        if len(s) > 1 and s == s.upper() and s != s.lower():
            return v.upper()
        c = s[:1]
        if c != c.lower():
            return v[:1].upper() + v[1:]
        if c != c.upper():
            return v[:1].lower() + v[1:]
        return v

    if rx_ci:
        texto = rx_ci.sub(cb, texto)
    if rx_ex:
        texto = rx_ex.sub(lambda m: ex.get(m.group(0), m.group(0)), texto)
    return texto


# Traductor del navegador (se inyecta en la página principal; observa el DOM y
# traduce textos, placeholders, tooltips y opciones de los desplegables).
_I18N_JS = r"""
(function () {
  var D = __DATA__, W = window, doc = document, L = D.lang;
  try { if (W.__l1i18n) W.__l1i18n.stop(); } catch (e) {}
  var ALNUM = '\\p{L}\\p{N}_';
  function esc(s) { return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); }
  function isAl(c) { return /[\p{L}\p{N}_]/u.test(c); }
  function pat(k, nolb) {
    return ((!nolb && isAl(k.charAt(0))) ? '(?<![' + ALNUM + '])' : '') + esc(k) +
           (isAl(k.charAt(k.length - 1)) ? '(?![' + ALNUM + '])' : '');
  }
  function build(list, fl, nolb) {
    if (!list.length) return null;
    var s = list.slice().sort(function (a, b) { return b[0].length - a[0].length; });
    return new RegExp(s.map(function (e) { return pat(e[0], nolb); }).join('|'), fl);
  }
  try { doc.documentElement.setAttribute('lang', L === 'en' ? 'en-GB' : L); } catch (e) {}
  var RX_CI, RX_EX;
  try { RX_CI = build(D.ci, 'giu'); RX_EX = build(D.exact, 'gu'); }
  catch (e) { RX_CI = build(D.ci, 'giu', true); RX_EX = build(D.exact, 'gu', true); }
  var cs = {}, lo = {}, ex = {};
  D.ci.forEach(function (e) { cs[e[0]] = e[1]; lo[e[0].toLowerCase()] = (e[0].length > 1 && e[0] === e[0].toUpperCase() && e[0] !== e[0].toLowerCase()) ? e[1].toLowerCase() : e[1]; });
  D.exact.forEach(function (e) { ex[e[0]] = e[1]; });
  var has = Object.prototype.hasOwnProperty;
  function cb(m) {
    if (has.call(cs, m)) return cs[m];
    var v = lo[m.toLowerCase()];
    if (v === undefined) return m;
    if (m.length > 1 && m === m.toUpperCase() && m !== m.toLowerCase()) return v.toUpperCase();
    var c = m.charAt(0);
    if (c !== c.toLowerCase()) return v.charAt(0).toUpperCase() + v.slice(1);
    if (c !== c.toUpperCase()) return v.charAt(0).toLowerCase() + v.slice(1);
    return v;
  }
  function hora(s) {
    return s.replace(/(\d{1,2})(?::(\d{2}))?\s?(AM|PM)\b/g, function (m, h, mi, ap) {
      h = parseInt(h, 10); mi = mi || '00';
      if (L === 'en') return h + (mi === '00' ? '' : ':' + mi) + ap.toLowerCase();
      var H = ap === 'PM' ? (h % 12) + 12 : (h % 12);
      if (L === 'fr') return H + 'h' + (mi === '00' ? '' : mi);
      return (H < 10 ? '0' : '') + H + ':' + mi;
    });
  }
  function tr(s) {
    if (!s) return s;
    var t = s.trim();
    if (!t) return s;
    if (has.call(D.node, t)) return s.replace(t, D.node[t]);
    var o = s;
    var m1 = /^(\s*)de (\d+)(\s*)$/.exec(o);
    if (m1) { return m1[1] + (L === 'fr' ? 'sur ' : L === 'en' ? 'of ' : 'de ') + m1[2] + m1[3]; }
    o = o.replace(/^F(\d+) · /, function (m, n) { return (L === 'fr' ? 'J' : L === 'en' ? 'MD' : 'F') + n + ' · '; });
    o = hora(o);
    if (RX_CI) o = o.replace(RX_CI, cb);
    if (RX_EX) o = o.replace(RX_EX, function (m) { return ex[m] !== undefined ? ex[m] : m; });
    return o;
  }
  var OR = W.__l1or || (W.__l1or = new WeakMap());
  var OA = W.__l1oa || (W.__l1oa = new WeakMap());
  var ATTRS = ['placeholder', 'title', 'aria-label', 'alt'];
  function doText(n) {
    var v = n.nodeValue; if (v == null) return;
    var p = n.parentNode; if (!p) return;
    var tg = p.nodeName;
    if (tg === 'SCRIPT' || tg === 'STYLE' || tg === 'TEXTAREA' || tg === 'NOSCRIPT' || tg === 'CODE' || tg === 'PRE') return;
    var rec = OR.get(n), src = v;
    if (rec && rec.out === v) src = rec.src;
    var o = tr(src);
    if (o !== v) n.nodeValue = o;
    OR.set(n, { src: src, out: o });
  }
  function doEl(el) {
    for (var i = 0; i < ATTRS.length; i++) {
      var a = ATTRS[i];
      if (!el.hasAttribute || !el.hasAttribute(a)) continue;
      var v = el.getAttribute(a), all = OA.get(el) || {}, rec = all[a];
      var src = (rec && rec.out === v) ? rec.src : v;
      var o = tr(src);
      if (o !== v) el.setAttribute(a, o);
      all[a] = { src: src, out: o }; OA.set(el, all);
    }
  }
  function walk(root) {
    if (root.nodeType === 3) { doText(root); return; }
    if (root.nodeType !== 1) return;
    if (root.nodeName === 'SCRIPT' || root.nodeName === 'STYLE') return;
    doEl(root);
    var tw = doc.createTreeWalker(root, 5, null), n;
    while ((n = tw.nextNode())) { if (n.nodeType === 3) doText(n); else doEl(n); }
  }
  var queue = new Set(), pending = false;
  function flush() {
    pending = false;
    var q = Array.from(queue); queue.clear();
    q.forEach(function (n) { walk(n); });
    mo.takeRecords();
  }
  var mo = new MutationObserver(function (muts) {
    muts.forEach(function (m) {
      if (m.type === 'childList') m.addedNodes.forEach(function (n) { queue.add(n); });
      else queue.add(m.target);
    });
    if (!pending) { pending = true; Promise.resolve().then(flush); }
  });
  W.__l1i18n = { stop: function () { try { mo.disconnect(); } catch (e) {} } };
  walk(doc.body);
  mo.observe(doc.body, { childList: true, subtree: true, characterData: true,
                         attributes: true, attributeFilter: ATTRS });
})();
"""


def _i18n_inyectar():
    """Inyecta el traductor del navegador (una vez por corrida del script)."""
    datos = _i18n_tabla(st.session_state["lang"])
    js = _I18N_JS.replace("__DATA__", json.dumps(datos, ensure_ascii=False))
    lit = json.dumps(js).replace("</", "<\\/")
    components.html(
        "<script>(function(){try{var d=window.parent.document;var o=d.getElementById('l1-i18n-js');"
        "if(o)o.remove();var s=d.createElement('script');s.id='l1-i18n-js';"
        "s.textContent=" + lit + ";d.head.appendChild(s);}catch(e){}})();</script>",
        height=0,
    )


if "lang" not in st.session_state:
    _q_lang = st.query_params.get("lang")
    st.session_state["lang"] = _q_lang if _q_lang in _IDIOMAS else LANG_DEFECTO


def _set_lang(cod):
    st.session_state["lang"] = cod
    try:
        st.query_params["lang"] = cod
    except Exception:
        pass


# Banderas vectoriales: Francia, Inglaterra (cruz de San Jorge) y Argentina (Sol de Mayo)
_FLAGS_SVG = {
    "fr": '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 30 20"><rect width="10" height="20" fill="#0055A4"/>'
          '<rect x="10" width="10" height="20" fill="#FFFFFF"/><rect x="20" width="10" height="20" fill="#EF4135"/></svg>',
    "en": '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 30 20"><rect width="30" height="20" fill="#FFFFFF"/>'
          '<rect x="12.5" width="5" height="20" fill="#CE1124"/><rect y="7.5" width="30" height="5" fill="#CE1124"/></svg>',
    "es": '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 30 20"><rect width="30" height="20" fill="#74ACDF"/>'
          '<rect y="6.67" width="30" height="6.66" fill="#FFFFFF"/><circle cx="15" cy="10" r="2.1" fill="#F6B40E"/>'
          '<g stroke="#F6B40E" stroke-width=".55" stroke-linecap="round">'
          '<path d="M18 10h1M17.12 7.88l.71-.71M15 7V6M12.88 7.88l-.71-.71M12 10h-1M12.88 12.12l-.71.71M15 13v1M17.12 12.12l.71.71"/>'
          '</g></svg>',
}
_FLAGS_URI = {k: "data:image/svg+xml;base64," + base64.b64encode(v.encode()).decode() for k, v in _FLAGS_SVG.items()}
_CHEVRON_LANG = (
    '<svg class="l1-dd-ico" viewBox="0 0 24 24" width="11" height="11" fill="none" stroke="#fff" '
    'stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="5 9 12 16 19 9"/></svg>'
)


def _l1_menu_idioma():
    """Menú de idioma (PC): recuadro blur con la bandera actual; al pasar el mouse
    se pone rosa, destella y despliega una card blur con las 3 banderas."""
    lang = st.session_state["lang"]
    with st.container(key="l1_lang"):
        st.markdown(
            '<div class="l1-lg-btn"><span class="l1-dd-shine"></span>'
            f'<img class="l1-flag" src="{_FLAGS_URI[lang]}" alt="">'
            f'<span class="l1-lg-abrev">{_IDIOMAS[lang][0]}</span>{_CHEVRON_LANG}</div>',
            unsafe_allow_html=True,
        )
        with st.container(key="l1_lang_panel"):
            for cod, (_, nombre) in _IDIOMAS.items():
                activo = "on_" if lang == cod else ""
                st.button(nombre, key=f"l1_lg_{activo}{cod}", on_click=_set_lang, args=(cod,))


def _l1_menu_idioma_movil():
    """Mismos 3 idiomas dentro del menú ⋮ (celular)."""
    lang = st.session_state["lang"]
    for cod, (_, nombre) in _IDIOMAS.items():
        activo = "on_" if lang == cod else ""
        st.button(nombre, key=f"l1_mnav_lg_{activo}{cod}", on_click=_set_lang, args=(cod,))


_css_flags = "".join(
    f'[class*="st-key-l1_lg_{c}"] button p::before, [class*="st-key-l1_lg_on_{c}"] button p::before, '
    f'[class*="st-key-l1_mnav_lg_{c}"] button p::before, [class*="st-key-l1_mnav_lg_on_{c}"] button p::before '
    f'{{ background-image: url("{_FLAGS_URI[c]}") !important; }}\n'
    for c in _IDIOMAS
)

st.markdown(
    """
    <style>
    /* ── Menú de idioma: recuadro blur + card blur con banderas ── */
    .st-key-l1_lang { position: relative; flex: 0 0 auto !important; margin-right: 64px !important; z-index: 70; }
    .l1-lg-btn { position: relative; overflow: hidden; height: 24px; display: flex; align-items: center; gap: 5px;
        padding: 0 7px; border-radius: 7px; cursor: pointer; color: #fff;
        background: rgba(255,255,255,.10); border: 1px solid rgba(255,255,255,.25);
        -webkit-backdrop-filter: blur(10px) saturate(140%); backdrop-filter: blur(10px) saturate(140%);
        box-shadow: 0 4px 18px rgba(0,0,0,.25);
        transition: background .25s, border-color .25s, box-shadow .25s; }
    .l1-lg-btn .l1-dd-ico { position: relative; z-index: 2; transition: transform .3s ease; width: 9px !important; height: 9px !important; }
    .l1-lg-btn { box-shadow: 0 2px 10px rgba(0,0,0,.22) !important; }
    .l1-flag { position: relative; z-index: 2; width: 16px; height: 11px; border-radius: 2px; display: block;
        box-shadow: 0 0 0 1px rgba(255,255,255,.35), 0 1px 4px rgba(0,0,0,.4); }
    .l1-lg-abrev { position: relative; z-index: 2; font: 700 13px/1 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif;
        letter-spacing: .4px; }
    .st-key-l1_lang:hover .l1-lg-btn, .st-key-l1_lang:focus-within .l1-lg-btn {
        background: rgba(255,128,225,.88); border-color: #FF80E1; box-shadow: 0 0 22px rgba(255,128,225,.65); }
    .st-key-l1_lang:hover .l1-dd-ico, .st-key-l1_lang:focus-within .l1-dd-ico { transform: rotate(180deg); }
    .st-key-l1_lang:hover .l1-dd-shine, .st-key-l1_lang:focus-within .l1-dd-shine { animation: l1-destello .8s ease; }
    .st-key-l1_lang_panel { position: absolute !important; top: calc(100% + 6px); right: 0; min-width: 138px; z-index: 80;
        padding: 6px !important; gap: 1px !important; border-radius: 10px; box-sizing: border-box;
        background: rgba(24,24,23,.72); border: 1px solid rgba(255,255,255,.2);
        -webkit-backdrop-filter: blur(16px) saturate(150%); backdrop-filter: blur(16px) saturate(150%);
        box-shadow: 0 18px 44px rgba(0,0,0,.55);
        opacity: 0; visibility: hidden; transform: translateY(-8px);
        transition: opacity .25s, transform .25s, visibility .25s; }
    .st-key-l1_lang:hover .st-key-l1_lang_panel, .st-key-l1_lang:focus-within .st-key-l1_lang_panel {
        opacity: 1; visibility: visible; transform: none; }
    [class*="st-key-l1_lg_"] button, [class*="st-key-l1_lg_"] button:hover, [class*="st-key-l1_lg_"] button:focus,
    [class*="st-key-l1_mnav_lg_"] button, [class*="st-key-l1_mnav_lg_"] button:hover, [class*="st-key-l1_mnav_lg_"] button:focus {
        background: transparent !important; border: 0 !important; box-shadow: none !important;
        justify-content: flex-start !important; width: 100% !important; padding: 5px 8px !important;
        border-radius: 6px !important; min-height: 0 !important; }
    [class*="st-key-l1_lg_"] button p, [class*="st-key-l1_mnav_lg_"] button p {
        font: 600 15px/1 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif !important; color: #fff !important;
        display: inline-flex; align-items: center; margin: 0; white-space: nowrap; }
    [class*="st-key-l1_lg_"] button p::before, [class*="st-key-l1_mnav_lg_"] button p::before {
        content: ""; width: 18px; height: 12px; margin-right: 9px; border-radius: 2px; flex: 0 0 auto;
        background-size: cover; background-position: center; background-repeat: no-repeat;
        box-shadow: 0 0 0 1px rgba(255,255,255,.3), 0 2px 6px rgba(0,0,0,.4); opacity: 1; transform: none; }
    [class*="st-key-l1_lg_"] button:hover, [class*="st-key-l1_mnav_lg_"] button:hover { background: rgba(255,128,225,.18) !important; }
    [class*="st-key-l1_lg_"] button:hover p, [class*="st-key-l1_mnav_lg_"] button:hover p { color: #FF80E1 !important; }
    [class*="st-key-l1_lg_on_"] button, [class*="st-key-l1_mnav_lg_on_"] button {
        background: rgba(255,128,225,.14) !important; box-shadow: inset 3px 0 0 #FF80E1 !important; }
    __FLAGS__
    /* ── Pastilla compacta: el ancho lo manda el contenido (bandera + sigla + flecha) ── */
    .st-key-l1_lang { width: max-content !important; flex: 0 0 auto !important; overflow: visible !important; }
    .st-key-l1_lang > div { width: max-content !important; }
    [data-testid="stElementContainer"]:has(> .st-key-l1_lang_panel),
    [data-testid="stLayoutWrapper"]:has(> .st-key-l1_lang_panel) { width: 0 !important; height: 0 !important; min-width: 0 !important;
        margin: 0 !important; padding: 0 !important; overflow: visible !important; }
    .l1-lg-btn { width: max-content !important; height: 26px !important; padding: 0 9px 0 8px !important; gap: 7px !important;
        justify-content: center; border-radius: 999px !important;
        background: linear-gradient(180deg, rgba(255,255,255,.16), rgba(255,255,255,.06)) !important;
        border: 1px solid rgba(255,255,255,.22) !important; }
    .l1-flag { width: 17px !important; height: 12px !important; border-radius: 2.5px !important; }
    .l1-lg-abrev { font: 700 13px/1 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif !important; letter-spacing: .8px !important;
        padding-right: 7px; border-right: 1px solid rgba(255,255,255,.28); height: 12px; display: inline-flex; align-items: center; }
    .l1-lg-btn .l1-dd-ico { width: 8px !important; height: 8px !important; opacity: .9; }
    .st-key-l1_lang_panel { border-radius: 12px !important; min-width: 132px !important; }
    @media (max-width: 760px) { .st-key-l1_lang { display: none !important; } }
    @media (max-width: 1180px) { .st-key-l1_lang { margin-right: 52px !important; } }
    @media (max-width: 940px) { .st-key-l1_lang { margin-right: 40px !important; } }
    </style>
    """.replace("__FLAGS__", _css_flags),
    unsafe_allow_html=True,
)


_l1_slot = st.container(key="l1_top")

try:
    sb = conectar()
except Exception as e:
    st.error(f"Error al conectar con la base de datos: {e}")
    st.stop()


# ══════════════════════════════════════════════════════════════════════════
# HELPERS
# ══════════════════════════════════════════════════════════════════════════
ADMIN_USERNAME = "admin"
ADMIN_PASSWORD = st.secrets.get("ADMIN_PASSWORD", "aleotero")


def _hash_pwd(pwd: str) -> str:
    return hashlib.sha256(pwd.encode()).hexdigest()


def _generar_password(largo: int = 8) -> str:
    chars = string.ascii_letters + string.digits
    return "".join(secrets.choice(chars) for _ in range(largo))


# ══════════════════════════════════════════════════════════════════════════
# CARD DE PARTICIPANTE — foto, ranking y resumen por zona
# Helpers compartidos entre el panel admin (pestaña Jugadores) y la tarjeta
# que ve cada jugador al loguearse.
# ══════════════════════════════════════════════════════════════════════════
ZONA_UNICA = "Ligue 1"  # la Ligue 1 es una sola tabla: no hay zonas
_COLORES_ZONA = {ZONA_UNICA: "#e8c96b"}
_MEDALLAS = {1: "🥇", 2: "🥈", 3: "🥉"}


def _traer_todo(tabla, columnas, orden="id"):
    """Trae TODAS las filas de una tabla paginando de a tandas.

    Supabase/PostgREST devuelve como máximo ~1000 filas por consulta. La tabla
    `pronosticos` crece (jugadores × partidos), así que una consulta simple
    corta los datos en silencio y el ranking sale con puntos de menos. Acá se
    pide por páginas hasta que no vengan más filas."""
    filas, desde = [], 0
    for _ in range(100):  # tope de seguridad
        lote = (
            sb.table(tabla).select(columnas).order(orden)
            .range(desde, desde + 999).execute().data or []
        )
        if not lote:
            break
        filas.extend(lote)
        desde += len(lote)
    return filas


def _norm_mes(s) -> str:
    s = unicodedata.normalize("NFD", str(s or ""))
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return " ".join(s.lower().split())


@st.cache_data(ttl=30)
def _fechas_del_mes(mes_label):
    """Números de Fecha asignados a un mes en la pestaña 'Meses' del admin
    (tabla `fecha_mes_map`), el mismo origen que usa el ranking mensual.
    Compara sin importar mayúsculas ni tildes, y acepta tanto "Octubre 2026"
    como solo "Octubre"."""
    try:
        filas = sb.table("fecha_mes_map").select("fecha_numero, mes").execute().data or []
    except Exception:
        return []
    objetivos = {_norm_mes(mes_label), _norm_mes(str(mes_label).split()[0] if mes_label else "")}
    return sorted({
        int(r["fecha_numero"]) for r in filas
        if r.get("fecha_numero") is not None and _norm_mes(r.get("mes")) in objetivos
    })


def _ids_partidos_de_fechas(partidos, fechas):
    fechas = set(fechas)
    return {
        p["id"] for p in partidos
        if p.get("fecha_numero") is not None and int(p["fecha_numero"]) in fechas
    }


def _calcular_ranking(jugadores, filas_puntos, partido_ids=None):
    """Ranking del prode (del MES si se pasa `partido_ids`).

    - Puntos de cada jugador = suma de `pronosticos.puntos` de los partidos
      incluidos (1 por acertar el signo, 3 por el marcador exacto).
    - Si `partido_ids` no es None, solo cuentan esos partidos (los de las
      fechas asignadas al mes actual).
    - Entran solo jugadores con inscripción paga y activos (como el pozo).
    - Orden: más puntos primero. Mismos puntos = misma posición (1°, 2°, 2°, 4°).
    """
    stats = {}
    for r in filas_puntos:
        if partido_ids is not None and r.get("partido_id") not in partido_ids:
            continue
        pts = r.get("puntos")
        if not pts:
            continue
        s = stats.setdefault(r.get("jugador_id"), {"puntos": 0, "exactos": 0, "signos": 0})
        s["puntos"] += pts
        if pts >= 3:
            s["exactos"] += 1
        else:
            s["signos"] += 1

    habilitados = [j for j in jugadores if j.get("pagado") and j.get("activo", True)]
    habilitados.sort(
        key=lambda j: (-stats.get(j["id"], {}).get("puntos", 0), (j.get("nombre") or "").lower())
    )
    posicion, pts_prev, pos_prev = {}, None, 0
    for i, j in enumerate(habilitados, start=1):
        p = stats.get(j["id"], {}).get("puntos", 0)
        if p != pts_prev:
            pos_prev, pts_prev = i, p
        posicion[j["id"]] = pos_prev
    lider = stats.get(habilitados[0]["id"], {}).get("puntos", 0) if habilitados else 0
    return {
        "stats": stats,
        "posicion": posicion,
        "total": len(habilitados),
        "lider_puntos": lider,
    }


@st.cache_data(ttl=15)
def _ranking_mes(mes_label):
    """Ranking del mes indicado (ej. "Octubre 2026") para la tarjeta del jugador."""
    jugadores = _traer_todo("jugadores", "id, nombre, pagado, activo")
    filas = _traer_todo("pronosticos", "jugador_id, partido_id, puntos")
    partidos = _traer_todo("partidos", "id, fecha_numero")
    fechas = _fechas_del_mes(mes_label)
    rk = _calcular_ranking(jugadores, filas, _ids_partidos_de_fechas(partidos, fechas))
    rk["mes"] = mes_label
    rk["sin_fechas"] = not fechas
    return rk


def _procesar_foto_subida(archivo) -> str:
    """Foto subida → JPEG cuadrado 320×320 en base64 (respeta la rotación del celular)."""
    img = Image.open(archivo)
    img = ImageOps.exif_transpose(img).convert("RGB")
    img = ImageOps.fit(img, (320, 320), Image.LANCZOS)
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=82, optimize=True)
    return base64.b64encode(buf.getvalue()).decode("utf-8")


def _guardar_foto_jugador(jugador_id, foto_b64) -> bool:
    """Guarda (o borra, con None) la foto y verifica con un SELECT fresco que
    realmente quedó en la base (por si RLS descarta el UPDATE sin error)."""
    sb.table("jugadores").update({"foto_base64": foto_b64}).eq("id", jugador_id).execute()
    r = sb.table("jugadores").select("foto_base64").eq("id", jugador_id).execute().data
    return bool(r) and ((r[0].get("foto_base64") or None) == (foto_b64 or None))


def _resumen_zonas_html(pron_j, jugados_zf, zonas_orden, mes_label=""):
    """Aciertos del jugador por fecha (Ligue 1: una sola tabla, sin zonas)."""
    _sufijo = f" de {_html.escape(str(mes_label))}" if mes_label else ""
    bloques = [f'<div class="pc-sec">Aciertos por fecha{_sufijo}</div>']
    for zona in zonas_orden:
        color = _COLORES_ZONA.get(zona, "#e8c96b")
        titulo = str(zona)  # no usar etiqueta_zona: todavía no está definida acá
        fechas = jugados_zf.get(zona, {})
        if not fechas:
            bloques.append(
                f'<div class="pc-zona" style="--zc:{color};"><div class="pc-zona-top">'
                f'<span class="pc-zona-nombre">{_html.escape(str(titulo))}</span>'
                f'<span class="pc-vacio">Sin resultados de este mes todavía</span></div></div>'
            )
            continue
        tot_jug = tot_ac = tot_pts = 0
        chips = []
        for fecha in sorted(fechas, key=int):
            ids = fechas[fecha]
            ac = sum(1 for pid in ids if pron_j.get(pid) not in (None, 0))
            pts = sum((pron_j.get(pid) or 0) for pid in ids)
            tot_jug += len(ids)
            tot_ac += ac
            tot_pts += pts
            clase = "pc-f-full" if ac == len(ids) else ("pc-f-zero" if ac == 0 else "")
            chips.append(
                f'<span class="pc-fchip {clase}" title="{pts} pts">F{fecha} · {ac}/{len(ids)}</span>'
            )
        pct = round(100 * tot_ac / tot_jug) if tot_jug else 0
        bloques.append(
            f'<div class="pc-zona" style="--zc:{color};"><div class="pc-zona-top">'
            f'<span class="pc-zona-nombre">{_html.escape(str(titulo))}</span>'
            f'<span class="pc-zona-res"><b>{tot_ac}/{tot_jug}</b> aciertos · <b>{tot_pts}</b> pts</span></div>'
            f'<div class="pc-bar"><span style="width:{pct}%;"></span></div>'
            f'<div class="pc-fechas">{"".join(chips)}</div></div>'
        )
    return "".join(bloques)


@st.cache_data(ttl=15)
def _zonas_html_perfil(jugador_id, mes_label):
    """Mismo resumen de aciertos por fecha
    que ve el admin en la card de cada participante, pero para UN jugador (el
    que está logueado). Se arma con `_resumen_zonas_html`, así que se ve y
    cuenta exactamente igual: solo partidos YA JUGADOS de las fechas asignadas
    al mes en curso.

    Está autocontenido (consulta sus propios datos) porque la card del perfil
    se dibuja más arriba en el archivo que `cargar_partidos` y
    `agrupar_por_zona_fecha`, que todavía no están definidas en ese punto.
    """
    fechas_mes = set(_fechas_del_mes(mes_label))
    partidos = _traer_todo("partidos", "id, zona, fecha_numero, goles_local, goles_visitante")
    filas = (
        sb.table("pronosticos")
        .select("partido_id, puntos")
        .eq("jugador_id", jugador_id)
        .execute()
        .data
        or []
    )
    pron_j = {r.get("partido_id"): r.get("puntos") for r in filas}

    por_zona = {}
    for p in partidos:
        if p.get("fecha_numero") is None:
            continue
        por_zona.setdefault(p.get("zona") or ZONA_UNICA, {}).setdefault(p["fecha_numero"], []).append(p)
    zonas_orden = sorted(por_zona.keys(), key=str)

    jugados_zf = {}  # zona -> fecha -> [partido_id jugados]
    for z in zonas_orden:
        for f in sorted(por_zona[z].keys(), key=int):
            if int(f) not in fechas_mes:
                continue
            ids = [
                p["id"] for p in por_zona[z][f]
                if p.get("goles_local") is not None and p.get("goles_visitante") is not None
            ]
            if ids:
                jugados_zf.setdefault(z, {})[f] = ids

    return _resumen_zonas_html(pron_j, jugados_zf, zonas_orden, mes_label)


def _card_participante_html(nombre, username, foto, rk, jid, saludo=None, tags_html="", zonas_html=""):
    esc = _html.escape
    nombre = nombre or ""
    iniciales = "".join(p[0] for p in nombre.split()[:2]).upper() or "?"
    if foto:
        estilo = "background-image:url('data:image/jpeg;base64," + foto + "');"
        avatar = '<div class="pc-avatar" style="' + estilo + '"></div>'
    else:
        avatar = f'<div class="pc-avatar">{esc(iniciales)}</div>'

    mes = esc((rk.get("mes") or "").upper())
    sin_fechas = bool(rk.get("sin_fechas"))
    sin_puntos = not rk.get("lider_puntos")
    pos = rk["posicion"].get(jid)

    if pos and not sin_fechas and not sin_puntos:
        clase_rank = f"pc-r{pos}" if pos <= 3 else ""
        rank = (
            f'<div class="pc-rank {clase_rank}">'
            f'<div class="pc-rank-pos">{_MEDALLAS.get(pos, "")} {pos}°</div>'
            f'<div class="pc-rank-sub">de {rk["total"]}</div></div>'
        )
    else:
        if not pos:
            msg = "Fuera del<br>ranking"
        elif sin_fechas:
            msg = "Sin fechas<br>asignadas"
        else:
            msg = "Sin puntos<br>todavía"
        rank = f'<div class="pc-rank pc-rank-off"><div class="pc-rank-sub">{msg}</div></div>'

    s = rk["stats"].get(jid, {})
    pts = s.get("puntos", 0)
    if not pos or sin_puntos:
        dif = "—"
    elif pos == 1:
        dif = "¡Líder!"
    else:
        dif = f"-{max(rk['lider_puntos'] - pts, 0)}"
    items = [
        (pts, "Puntos del mes", True),
        (s.get("exactos", 0), "Marcador exacto (3 pts)", False),
        (s.get("signos", 0), "Solo signo (1 pt)", False),
        (dif, "Del líder", False),
    ]
    stats_html = '<div class="pc-stats">' + "".join(
        f'<div class="pc-stat{" pc-gold" if oro else ""}"><div class="pc-stat-val">{v}</div>'
        f'<div class="pc-stat-lab">{lab}</div></div>'
        for v, lab, oro in items
    ) + "</div>"

    nota_mes = "Todavía no hay fechas asignadas a este mes" if sin_fechas else "Ranking y puntos del mes"
    banner = (
        f'<div class="pc-mes"><span class="pc-mes-nombre">📅 {mes}</span>'
        f'<span class="pc-mes-nota">{nota_mes}</span></div>'
    )

    saludo_html = f'<p class="pc-saludo">{esc(saludo)}</p>' if saludo else ""
    tags = f'<div class="pc-tags">{tags_html}</div>' if tags_html else ""
    return (
        '<div class="pc-card"><div class="pc-head">' + avatar
        + '<div class="pc-id">' + saludo_html
        + f'<p class="pc-nombre">{esc(nombre)}</p><p class="pc-user">@{esc(username or "")}</p>'
        + tags + "</div>" + rank + "</div>" + banner + stats_html + zonas_html + "</div>"
    )


@st.cache_data(ttl=10)
def _cargar_config_app():
    """
    Trae la config global de la app (fila única, id=1) desde la tabla
    `configuracion_app`. Si la tabla todavía no existe (instalación vieja
    que no corrió el CREATE TABLE de más arriba) o la fila no está, no
    rompemos la página: devolvemos el default (boleta habilitada) para
    no bloquear a nadie por un problema de configuración.
    """
    try:
        res = sb.table("configuracion_app").select("*").eq("id", 1).execute()
        if res.data:
            return res.data[0]
    except Exception:
        pass
    return {"id": 1, "boleta_habilitada": True}


def _set_boleta_habilitada(valor: bool):
    """Prende/apaga, desde el admin, si los jugadores pueden cargar/editar
    el marcador exacto (goles) de sus pronósticos. Los picks de 1/X/2 no
    se ven afectados. Hace upsert por si la fila id=1 todavía no existe."""
    sb.table("configuracion_app").upsert(
        {"id": 1, "boleta_habilitada": valor}
    ).execute()
    _cargar_config_app.clear()


# Los horarios de `partidos.hora` se cargan en HORA ARGENTINA (como los ven los
# jugadores). Si preferís cargarlos en hora de París, cambiá por
# ZoneInfo("Europe/Paris") (y el texto "(ARG)" del cierre de pronóstico).
TZ_ARG = ZoneInfo("America/Argentina/Buenos_Aires")
MINUTOS_CIERRE_ANTES = 5


def _horario_confirmado(p) -> bool:
    """True si el partido tiene fecha Y hora cargadas (confirmadas)."""
    return bool(p.get("fecha_partido")) and bool(p.get("hora"))


# Formatos de fecha y hora aceptados, para bancar cómo sea que esté
# cargado el dato en la base (texto libre, date/time de Postgres, etc.)
_FORMATOS_FECHA = [
    "%Y-%m-%d",   # 2026-07-25 (ISO, lo que devuelve Postgres normalmente)
    "%d/%m/%Y",   # 25/07/2026 (formato argentino)
    "%d-%m-%Y",   # 25-07-2026
    "%Y/%m/%d",   # 2026/07/25
    "%d/%m/%y",   # 25/07/26
]
_FORMATOS_HORA = [
    "%H:%M:%S",   # 20:00:00 (time de Postgres)
    "%H:%M",      # 20:00
    "%H.%M",      # 20.00
    "%Hhs",       # 20hs
    "%H",         # 20
]


def _parsear_fecha(fecha_raw):
    fecha_str = str(fecha_raw).strip()
    # Si viene como timestamp ISO ("2026-07-25T00:00:00" o con espacio),
    # nos quedamos solo con la parte de fecha.
    fecha_str = fecha_str.split("T")[0].split(" ")[0]
    for fmt in _FORMATOS_FECHA:
        try:
            return datetime.strptime(fecha_str, fmt).date()
        except ValueError:
            continue
    return None


def _parsear_hora(hora_raw):
    hora_str = str(hora_raw).strip()
    for fmt in _FORMATOS_HORA:
        try:
            return datetime.strptime(hora_str, fmt).time()
        except ValueError:
            continue
    return None


def _momento_cierre(p):
    """
    Devuelve (datetime_cierre, error) donde datetime_cierre es el momento
    (con tz Argentina) a partir del cual se cierra el pronóstico para ese
    partido (kickoff - MINUTOS_CIERRE_ANTES minutos), o None si no se pudo
    calcular. `error` trae un mensaje si fecha/hora estaban cargadas pero no
    se pudieron interpretar (para poder mostrarlo y detectar el problema,
    en vez de fallar en silencio).
    """
    if not _horario_confirmado(p):
        return None, None

    fecha_obj = _parsear_fecha(p["fecha_partido"])
    hora_obj = _parsear_hora(p["hora"])

    if fecha_obj is None or hora_obj is None:
        return None, (
            f"No se pudo interpretar fecha/hora del partido "
            f"(fecha_partido={p.get('fecha_partido')!r}, hora={p.get('hora')!r})."
        )

    kickoff = datetime.combine(fecha_obj, hora_obj, tzinfo=TZ_ARG)
    return kickoff - timedelta(minutes=MINUTOS_CIERRE_ANTES), None


def _pronostico_cerrado(p) -> bool:
    """
    True si, con fecha/hora confirmada, ya estamos dentro de la ventana de
    cierre (a partir de MINUTOS_CIERRE_ANTES minutos antes del partido, hora
    de Argentina). Si no hay fecha/hora confirmada, nunca se cierra por esta
    vía (solo se cierra cuando el partido ya fue jugado).

    Si hay fecha/hora cargadas pero no se pudieron interpretar, se cierra
    igual por seguridad (mejor bloquear de más que dejar pronosticar un
    partido que ya empezó por un problema de formato).
    """
    cierre, error = _momento_cierre(p)
    if cierre is None:
        return error is not None  # confirmado pero ilegible -> cerrar por seguridad
    ahora = datetime.now(TZ_ARG)
    return ahora >= cierre


def _signo_a_texto(signo):
    """Convierte 1/X/2 a texto descriptivo."""
    return {"1": "Local (1)", "X": "Empate (X)", "2": "Visitante (2)"}.get(signo, signo or "—")


def _badge_signo(signo):
    """Devuelve HTML del badge según signo."""
    if signo == "1":
        return '<span class="badge-1">1 · LOCAL</span>'
    if signo == "X":
        return '<span class="badge-x">X · EMPATE</span>'
    if signo == "2":
        return '<span class="badge-2">2 · VISIT.</span>'
    return '<span class="badge-sin">Sin pronóstico</span>'


# ══════════════════════════════════════════════════════════════════════════
# BOTÓN FLOTANTE DE WHATSAPP — enviarse / compartir los pronósticos
# ══════════════════════════════════════════════════════════════════════════
# Ícono oficial de WhatsApp (blanco) embebido como data-URI: así no depende
# de ningún recurso externo ni de que Streamlit deje pasar un <svg> inline.
_WA_ICONO_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><path fill="#ffffff" '
    'd="M17.472 14.382c-.297-.149-1.758-.867-2.03-.967-.273-.099-.471-.148-.67.15-.197.297-.767.966-.94 1.164-.173.199-.347.223-.644.075-.3-.15-1.263-.465-2.403-1.485-.888-.795-1.484-1.77-1.66-2.07-.174-.3-.019-.465.13-.615.136-.135.301-.345.451-.52.146-.181.194-.301.297-.496.1-.21.049-.375-.025-.524-.075-.15-.672-1.62-.922-2.206-.24-.584-.487-.51-.672-.51-.172-.015-.371-.015-.571-.015-.2 0-.523.074-.797.359-.273.3-1.045 1.02-1.045 2.475s1.07 2.865 1.219 3.075c.149.18 2.095 3.195 5.076 4.483.709.3 1.263.489 1.694.626.712.226 1.36.194 1.872.118.571-.085 1.758-.719 2.006-1.413.248-.696.248-1.289.173-1.414-.074-.127-.272-.202-.57-.347'
    'm-5.421 7.403h-.004a9.87 9.87 0 01-5.031-1.378l-.361-.214-3.741.982.998-3.648-.235-.374a9.86 9.86 0 01-1.51-5.26c.001-5.45 4.436-9.884 9.888-9.884 2.64 0 5.122 1.03 6.988 2.898a9.825 9.825 0 012.893 6.994c-.003 5.45-4.437 9.884-9.885 9.884'
    'm8.413-18.297A11.815 11.815 0 0012.05 0C5.495 0 .16 5.335.157 11.892c0 2.096.547 4.142 1.588 5.945L.057 24l6.305-1.654a11.882 11.882 0 005.683 1.448h.005c6.554 0 11.89-5.335 11.893-11.893a11.821 11.821 0 00-3.48-8.413Z"/></svg>'
)
_WA_ICONO_URI = "data:image/svg+xml;base64," + base64.b64encode(_WA_ICONO_SVG.encode("utf-8")).decode("ascii")

# Largo máximo (ya url-encodeado) del link de WhatsApp. Los links wa.me con
# texto prearmado funcionan bien hasta varios miles de caracteres; con los
# ~15 pronósticos de una fecha el mensaje queda MUY por debajo de este tope,
# que existe solo como red de seguridad.
_WA_MAX_URL_CHARS = 6000


def _fechas_a_compartir(pron, por_zona):
    """Devuelve el conjunto de números de Fecha (jornada) que se comparten por
    WhatsApp. Es un conjunto único de fechas para toda la Ligue 1.

    Son las fechas donde el jugador tiene al menos un pronóstico sobre un
    partido todavía sin resultado (incluye los partidos ya jugados de esas
    mismas fechas, para que el listado siga completo durante la jornada). Si
    no tiene ninguno pendiente, se usa la última fecha en la que pronosticó.
    """
    pendientes, con_pron = set(), set()
    for fechas_de_zona in por_zona.values():
        for fecha, partidos in fechas_de_zona.items():
            for p in partidos:
                pr = pron.get(p["id"])
                if not pr or pr.get("signo_pred") is None:
                    continue
                con_pron.add(int(fecha))
                if p.get("goles_local") is None or p.get("goles_visitante") is None:
                    pendientes.add(int(fecha))
    if pendientes:
        return pendientes
    return {max(con_pron)} if con_pron else set()


def _texto_whatsapp_pronosticos(nombre, pron, por_zona, zonas_orden):
    """Arma el mensaje (con formato de WhatsApp: *negrita*) con el listado
    detallado de los pronósticos que el jugador tiene cargados AHORA en la
    fecha vigente de la Ligue 1.

    Si el pronóstico se cargó eligiendo solo 1/X/2 (sin_marcador), se muestra
    el signo; si se cargó marcador exacto, se muestra el marcador.
    """
    ahora = datetime.now(TZ_ARG).strftime("%d/%m/%Y %H:%M")
    cabecera = [
        "🏆 *Mi boleta · Prode Ligue 1 McDonald's*",
        f"👤 {nombre}",
        f"🕒 Enviada el {ahora} hs",
    ]

    bloques = []  # [(titulo, [linea, ...])]
    fechas_sel = _fechas_a_compartir(pron, por_zona)
    for fecha_n in sorted(fechas_sel):
        for zona in zonas_orden:
            fechas_de_zona = por_zona.get(zona, {})
            clave = next((f for f in fechas_de_zona if int(f) == fecha_n), None)
            if clave is None:
                continue
            partidos = sorted(
                fechas_de_zona[clave],
                key=lambda p: (p.get("fecha_partido") or "9999-99-99", p.get("hora") or "99:99"),
            )
            lineas = []
            for p in partidos:
                pr = pron.get(p["id"])
                if not pr or pr.get("signo_pred") is None:
                    continue
                local, visitante = p["equipo_local"], p["equipo_visitante"]
                if pr.get("sin_marcador"):
                    texto_signo = {
                        "1": f"Gana {local}",
                        "X": "Empate",
                        "2": f"Gana {visitante}",
                    }.get(pr["signo_pred"], "—")
                    lineas.append(f"{local} vs {visitante} → *{texto_signo}*")
                else:
                    gl, gv = pr.get("goles_local_pred"), pr.get("goles_visitante_pred")
                    lineas.append(f"{local} *{gl} - {gv}* {visitante}")
            if lineas:
                titulo = f"*Ligue 1 · Fecha {clave}* ({len(lineas)}/{len(partidos)} cargados)"
                bloques.append((titulo, lineas))

    def _armar(bloques_):
        partes = list(cabecera)
        n = 0
        for titulo, lineas in bloques_:
            partes.append("")
            partes.append(titulo)
            for ln in lineas:
                n += 1
                partes.append(f"{n}. {ln}")
        if n == 0:
            partes += ["", "Todavía no cargué ningún pronóstico 😅"]
        else:
            partes += ["", f"✅ Total: {n} pronósticos cargados"]
        return "\n".join(partes), n

    texto, _ = _armar(bloques)

    # Red de seguridad por largo: si por algún motivo el mensaje no entra en
    # el link, se recortan las últimas líneas (en la práctica no pasa).
    while len(urllib.parse.quote(texto, safe="")) > _WA_MAX_URL_CHARS and bloques:
        titulo, lineas = bloques[-1]
        if len(lineas) > 1:
            bloques[-1] = (titulo, lineas[:-1])
        else:
            bloques.pop()
        texto, _ = _armar(bloques)
    return _i18n_aplicar(texto)


def _boton_whatsapp_flotante(nombre, pron, por_zona, zonas_orden):
    """Dibuja el ícono redondo y flotante de WhatsApp (abajo a la derecha).

    Al tocarlo abre WhatsApp con el listado de pronósticos ya escrito, para
    que el jugador elija a quién mandarlo (incluido su propio chat, "Tú"/
    "Mensajes guardados") o lo comparta. Se usa un link `wa.me` normal, que
    funciona igual en celular (abre la app) y en computadora (WhatsApp Web).
    """
    texto = _texto_whatsapp_pronosticos(nombre, pron, por_zona, zonas_orden)
    url = "https://wa.me/?text=" + urllib.parse.quote(texto, safe="")
    # OJO: sin líneas en blanco ni sangría dentro de este HTML, para que el
    # parser de Markdown de Streamlit no lo interprete como bloque de código.
    html_boton = (
        "<style>"
        ".wa-float{position:fixed;right:18px;bottom:calc(120px + env(safe-area-inset-bottom,0px));"
        "width:60px;height:60px;border-radius:50%;background-color:#25D366;"
        f"background-image:url('{_WA_ICONO_URI}');background-repeat:no-repeat;"
        "background-position:center;background-size:34px 34px;"
        "box-shadow:0 6px 18px rgba(0,0,0,.4);z-index:999990;display:block;"
        "text-decoration:none;border:0;transition:transform .15s ease,box-shadow .15s ease;"
        "animation:wa-pulso 2.6s ease-out infinite;}"
        ".wa-float:hover{transform:scale(1.08);box-shadow:0 8px 22px rgba(0,0,0,.5);}"
        ".wa-float:active{transform:scale(.95);}"
        "@keyframes wa-pulso{0%{box-shadow:0 6px 18px rgba(0,0,0,.4),0 0 0 0 rgba(37,211,102,.55);}"
        "70%{box-shadow:0 6px 18px rgba(0,0,0,.4),0 0 0 16px rgba(37,211,102,0);}"
        "100%{box-shadow:0 6px 18px rgba(0,0,0,.4),0 0 0 0 rgba(37,211,102,0);}}"
        "@media (prefers-reduced-motion:reduce){.wa-float{animation:none;}}"
        "</style>"
        f'<a class="wa-float" href="{_html.escape(url, quote=True)}" target="_blank" '
        'rel="noopener noreferrer" title="Enviar mis pronósticos por WhatsApp" '
        'aria-label="Enviar mis pronósticos por WhatsApp"></a>'
    )
    st.markdown(html_boton, unsafe_allow_html=True)


# ══════════════════════════════════════════════════════════════════════════
# ESTADO DE SESIÓN
# ══════════════════════════════════════════════════════════════════════════
# Marcador para saber si esta es la PRIMERA corrida del script en esta
# sesión de navegador (recién abrió/recargó la página) o si es un rerun
# interno posterior (por ejemplo, el que dispara "Cerrar sesión" con
# st.rerun(), que NO recarga el navegador). Lo necesitamos para que la
# red de seguridad de recuperación de pago (más abajo) solo intente
# redirigir en una carga de página realmente nueva, y no se "gaste" su
# único intento en un rerun interno donde el usuario ni se enteró.
_es_primera_carga_de_sesion = "_visita_inicial_procesada" not in st.session_state
st.session_state["_visita_inicial_procesada"] = True

for key, default in [
    ("es_admin", False),
    ("jugador_id", None),
    ("jugador_nombre", None),
    ("confirmar_eliminar_id", None),
    ("confirmar_reset_all", False),
    ("confirmar_reset_fecha", None),
    ("confirmar_reset_boleta_fecha", None),
    ("_recien_logueado", False),
    ("confirmar_marcar_no_pagado_todos", False),
]:
    if key not in st.session_state:
        st.session_state[key] = default


def _cerrar_sesion():
    st.session_state.es_admin = False
    st.session_state.jugador_id = None
    st.session_state.jugador_nombre = None
    st.rerun()


def _cerrar_sidebar_automaticamente():
    """Colapsa la barra lateral vía JS justo después de loguearse (como
    jugador o admin) o de crear una cuenta nueva, para que no quede
    abierta confundiendo al usuario sobre en qué página está parado."""
    components.html(
        """
        <script>
        (function () {
            function intentarCerrar(intentos) {
                if (intentos <= 0) return;
                const doc = window.parent.document;
                let btn = doc.querySelector('[data-testid="stSidebarCollapseButton"] button');
                if (!btn) btn = doc.querySelector('[data-testid="stSidebarCollapseButton"]');
                if (!btn) {
                    const candidatos = doc.querySelectorAll('button[aria-label]');
                    for (const c of candidatos) {
                        const lbl = (c.getAttribute('aria-label') || '').toLowerCase();
                        if (lbl.includes('sidebar') || lbl.includes('collapse')) {
                            btn = c;
                            break;
                        }
                    }
                }
                if (btn) {
                    btn.click();
                } else {
                    setTimeout(function () { intentarCerrar(intentos - 1); }, 150);
                }
            }
            intentarCerrar(15);
        })();
        </script>
        """,
        height=0,
    )


# ══════════════════════════════════════════════════════════════════════════
# RETORNO DESDE MERCADO PAGO — verificar pago contra la API (no confiar
# solo en los parámetros de la URL) y RE-LOGUEAR automáticamente al
# jugador, porque el redirect de MP es una navegación nueva del
# navegador y Streamlit pierde el session_state (el login) al volver.
# ══════════════════════════════════════════════════════════════════════════
_params_mp = st.query_params
if False and "jid" in _params_mp and _params_mp.get("pago") in ("ok", "pendiente", "fallo", "recuperar"):  # (MP desactivado)
    # OJO: el id de `jugadores` en Supabase es un UUID (ej.
    # "90c5ba31-04e9-4dfe-8848-232ffdc563c0"), NO un entero. Antes acá se
    # forzaba `int(...)`, lo cual tira ValueError apenas MP vuelve con un
    # jid real y hace que la página quede colgada/rota — el usuario paga,
    # MP intenta redirigirlo solo, y esta excepción corta la ejecución
    # antes de que el resto del script (login, verificación de pago, UI)
    # llegue siquiera a correr. Por eso el "vuelve solo" nunca funcionaba
    # de verdad para nadie, aunque el link estuviera bien armado.
    _jid_mp = _params_mp["jid"]

    # Restauramos la sesión del jugador para que no tenga que volver a
    # loguearse a mano y pueda seguir jugando directo. Con timeout: si
    # Supabase no contesta rápido, no nos quedamos colgados acá tampoco.
    try:
        _jrow_mp = _con_timeout(
            lambda: sb.table("jugadores").select("id, nombre").eq("id", _jid_mp).execute().data,
            timeout=8,
        )
    except Exception:
        _jrow_mp = None

    if _jrow_mp:
        st.session_state.jugador_id = _jrow_mp[0]["id"]
        st.session_state.jugador_nombre = _jrow_mp[0]["nombre"]
        st.session_state.es_admin = False

    if _params_mp.get("pago") == "ok":
        _cid = _params_mp.get("collection_id") or _params_mp.get("payment_id")
        _pago_confirmado = False
        if _cid:
            try:
                _pago_confirmado = verificar_pago(_jid_mp, _cid)
            except Exception:
                _pago_confirmado = False
        if not _pago_confirmado:
            # Respaldo inmediato: si por lo que sea el chequeo por
            # payment_id falla (token vencido, demora de MP en propagar
            # el estado, etc.), probamos también por external_reference
            # antes de resignarnos a mostrarle el cartel de "no pudimos
            # confirmar" a alguien que sí pagó.
            try:
                _pago_confirmado = verificar_pago_por_referencia(_jid_mp)
            except Exception:
                _pago_confirmado = False

        if _pago_confirmado:
            st.session_state._recien_logueado = True
            st.success("✅ ¡Pago acreditado! Ya podés participar — bienvenido de nuevo.")
        else:
            st.warning(
                "No pudimos confirmar el pago todavía. Si ya pagaste, esperá "
                "unos segundos y volvé a entrar, o usá el botón "
                "'Ya pagué, verificar ahora' más abajo."
            )
    elif _params_mp.get("pago") == "pendiente":
        st.info("⏳ Tu pago está pendiente de acreditación. Volvé a entrar en unos minutos.")
    elif _params_mp.get("pago") == "fallo":
        st.error("❌ El pago no se pudo procesar. Podés intentarlo de nuevo desde acá abajo.")
    elif _params_mp.get("pago") == "recuperar":
        # Llegamos acá por la red de seguridad de localStorage (más abajo
        # en el script), NO por un back_url real de Mercado Pago: pasa
        # cuando el navegador/app que usó el jugador para "volver al
        # sitio" perdió los parámetros de la URL en el camino (frecuente
        # en algunos navegadores in-app de Android). No tenemos
        # payment_id acá, así que vamos directo a preguntarle a la API
        # de MP si hay un pago aprobado para este jugador.
        try:
            _pago_confirmado = verificar_pago_por_referencia(_jid_mp)
        except Exception:
            _pago_confirmado = False
        if _pago_confirmado:
            st.session_state._recien_logueado = True
            st.success("✅ ¡Pago acreditado! Ya podés participar — bienvenido de nuevo.")
        else:
            st.info(
                "Te volvimos a loguear automáticamente. Si ya pagaste, puede "
                "tardar unos segundos en acreditarse — usá el botón "
                "'Ya pagué, verificar ahora' más abajo si hace falta."
            )

    # Ya procesamos el retorno (con o sin pago confirmado): borramos el
    # aviso guardado en localStorage para que la red de seguridad de más
    # abajo no siga insistiendo en recargar la página en cada visita.
    components.html(
        """
        <script>
        try { localStorage.removeItem('prode_pago_pendiente'); } catch (e) {}
        </script>
        """,
        height=0,
    )

    st.query_params.clear()
elif (
    _es_primera_carga_de_sesion
    and not st.session_state.jugador_id
    and not st.session_state.es_admin
):
    # ── Red de seguridad extra ──────────────────────────────────────────
    # Nadie logueado, la URL actual no trae parámetros de Mercado Pago, Y
    # esta es la primera corrida del script en esta sesión de navegador
    # (recién se abrió/recargó la página — NO un rerun interno como el
    # que dispara "Cerrar sesión"). Puede ser simplemente alguien
    # entrando de cero, pero también puede ser un jugador que volvió de
    # pagar y cuyo navegador/app perdió el query string en el camino
    # (pasa en algunos navegadores in-app o apps bancarias en Android
    # antes de abrir el link externo).
    #
    # Como respaldo, si en ESTE MISMO navegador quedó guardado en
    # localStorage el jid de un pago iniciado hace poco (lo guardamos
    # nosotros mismos, más abajo, justo antes de mandarlo a pagar), lo
    # recuperamos y recargamos la página agregando ese jid a la URL para
    # que el bloque de arriba pueda re-loguearlo y verificar el pago
    # automáticamente, sin que tenga que volver a escribir usuario y
    # contraseña.
    components.html(
        """
        <script>
        (function () {
            try {
                var raw = localStorage.getItem('prode_pago_pendiente');
                if (!raw) return;
                var data = JSON.parse(raw);
                var unaHora = 60 * 60 * 1000;
                if (!data.jid || !data.ts || (Date.now() - data.ts) > unaHora) {
                    localStorage.removeItem('prode_pago_pendiente');
                    return;
                }
                // Evitamos loops: solo intentamos la recuperación una
                // vez por pestaña/sesión de navegador.
                if (sessionStorage.getItem('prode_recuperando_pago')) return;
                sessionStorage.setItem('prode_recuperando_pago', '1');

                var url = new URL(window.parent.location.href);
                url.searchParams.set('pago', 'recuperar');
                url.searchParams.set('jid', data.jid);
                var destino = url.toString();

                // El iframe de components.html está "sandboxeado" y el
                // navegador bloquea que navegue directamente a la página
                // padre (aunque tengamos allow-same-origin, no tenemos
                // allow-top-navigation). Como sí tenemos acceso al DOM
                // de la página padre por ser mismo origen, inyectamos un
                // <script> ahí: ese script pasa a correr COMO PARTE de
                // la página principal (ya no dentro del iframe
                // sandboxeado), y desde ahí sí puede redirigir sin que
                // el navegador lo bloquee.
                var s = window.parent.document.createElement("script");
                s.textContent = "window.location.href = " + JSON.stringify(destino) + ";";
                window.parent.document.head.appendChild(s);
            } catch (e) {}
        })();
        </script>
        """,
        height=0,
    )

sesion_activa = st.session_state.es_admin or st.session_state.jugador_id is not None

# ══════════════════════════════════════════════════════════════════════════
# BARRA SUPERIOR: LOGIN / PASS (antes era la barra lateral "Mi cuenta")
#   LOGIN → ingresar como jugador o admin
#   PASS  → crear cuenta (el "pase" para entrar al prode)
# Con sesión iniciada los botones pasan a ser SALIR + nombre (o ADMIN).
# ══════════════════════════════════════════════════════════════════════════
def _lg_hero(chico, titulo, ico_svg):
    return (
        '<div class="cal-hero lg-hero">'
        f'<div class="cal-hero-l"><div class="cal-hero-ico">{ico_svg}</div>'
        f'<div><small>{chico}</small><h3>{titulo}</h3></div></div></div>'
    )


_LG_ICO_USER = (
    '<svg viewBox="0 0 24 24" width="28" height="28" fill="none" stroke="#FF80E1" stroke-width="1.9" '
    'stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="8" r="4"/>'
    '<path d="M4 21c0-4.4 3.6-7 8-7s8 2.6 8 7"/></svg>'
)
_LG_ICO_PLUS = (
    '<svg viewBox="0 0 24 24" width="28" height="28" fill="none" stroke="#FF80E1" stroke-width="1.9" '
    'stroke-linecap="round" stroke-linejoin="round"><circle cx="9" cy="8" r="4"/>'
    '<path d="M2 21c0-3.9 3.1-6.5 7-6.5M18 8v8M14 12h8"/></svg>'
)


@st.dialog("Ingresar")
def _l1_dialogo_login():
    st.markdown(
        _lg_hero("LIGUE 1 McDONALD’S · FACTURE NUMÉRIQUE", "BIENVENIDO <em>DE VUELTA</em>", _LG_ICO_USER),
        unsafe_allow_html=True,
    )
    modo = st.radio(
        "Ingresar como", ["Jugador", "Admin"], key="modo_login", horizontal=True,
        label_visibility="collapsed",
    )

    with st.form("form_login_dlg", clear_on_submit=False):
        if modo == "Admin":
            user_in = st.text_input("Usuario admin", key="admin_user", placeholder="admin")
            pwd_in = st.text_input("Contraseña", type="password", key="admin_pwd", placeholder="••••••••")
        else:
            user_in = st.text_input("Usuario", key="login_user", placeholder="tu usuario")
            pwd_in = st.text_input("Contraseña", type="password", key="login_pwd", placeholder="••••••••")
        enviar = st.form_submit_button("INGRESAR", use_container_width=True, type="primary")

    if enviar:
        if modo == "Admin":
            if user_in.strip() == ADMIN_USERNAME and pwd_in == ADMIN_PASSWORD:
                st.session_state.es_admin = True
                st.session_state._recien_logueado = True
                st.rerun()
            else:
                st.error("Usuario o contraseña de admin incorrectos.")
        else:
            try:
                res = (
                    sb.table("jugadores")
                    .select("id, nombre, username, password_hash")
                    .eq("username", user_in.strip().lower())
                    .execute()
                )
                if res.data and res.data[0].get("password_hash") == _hash_pwd(pwd_in):
                    st.session_state.jugador_id     = res.data[0]["id"]
                    st.session_state.jugador_nombre = res.data[0]["nombre"]
                    st.session_state._recien_logueado = True
                    st.rerun()
                else:
                    st.error("Usuario o contraseña incorrectos.")
            except Exception as e:
                st.error(f"Error al ingresar: {e}")

    st.markdown('<div class="lg-pie"><span>¿Todavía no tenés cuenta?</span></div>', unsafe_allow_html=True)
    if st.button("CREAR CUENTA", key="lg_ir_reg", use_container_width=True):
        st.session_state["_l1_abrir"] = "pass"
        st.rerun()


@st.dialog("Crear cuenta")
def _l1_dialogo_pass():
    st.markdown(
        _lg_hero("LIGUE 1 McDONALD’S · TU PASE AL PRODE", "CREÁ <em>TU CUENTA</em>", _LG_ICO_PLUS),
        unsafe_allow_html=True,
    )
    with st.form("form_registro_dlg", clear_on_submit=False):
        nombre_new = st.text_input("Tu nombre", key="reg_nombre", placeholder="Nombre y apellido")
        user_new   = st.text_input("Elegí un usuario", key="reg_user", placeholder="sin espacios")
        pwd_new    = st.text_input("Elegí una contraseña", type="password", key="reg_pwd", placeholder="••••••••")
        enviar = st.form_submit_button("CREAR CUENTA", use_container_width=True, type="primary")

    if enviar:
        if not (nombre_new.strip() and user_new.strip() and pwd_new):
            st.warning("Completá nombre, usuario y contraseña.")
        else:
            try:
                existe = (
                    sb.table("jugadores")
                    .select("id")
                    .eq("username", user_new.strip().lower())
                    .execute()
                )
                if existe.data:
                    st.error("Ese usuario ya existe, elegí otro.")
                else:
                    nuevo = (
                        sb.table("jugadores")
                        .insert({
                            "nombre": nombre_new.strip(),
                            "username": user_new.strip().lower(),
                            "password_hash": _hash_pwd(pwd_new),
                            "password_plano": pwd_new,
                        })
                        .execute()
                    )
                    st.session_state.jugador_id     = nuevo.data[0]["id"]
                    st.session_state.jugador_nombre = nuevo.data[0]["nombre"]
                    st.session_state._recien_logueado = True
                    st.success("¡Cuenta creada! Ya podés cargar tu boleta.")
                    st.rerun()
            except Exception as e:
                st.error(f"Error al crear la cuenta: {e}")

    st.markdown('<div class="lg-pie"><span>¿Ya tenés cuenta?</span></div>', unsafe_allow_html=True)
    if st.button("INGRESAR", key="lg_ir_login", use_container_width=True):
        st.session_state["_l1_abrir"] = "login"
        st.rerun()


@st.dialog("Panel Admin")
def _l1_dialogo_admin():
    st.markdown('<span class="badge-admin">✅ ADMIN ACTIVO</span>', unsafe_allow_html=True)
    _rol_key, _tail_key = _rol_de_supabase_key()
    if _rol_key == "service_role":
        st.caption(f"🔑 Supabase key activa: `service_role` (…{_tail_key})")
    elif _rol_key:
        st.caption(f"⚠️ Supabase key activa: `{_rol_key}` (…{_tail_key}) — NO es service_role")
    else:
        st.caption("⚠️ No se pudo leer/decodificar SUPABASE_KEY")

    st.markdown("---")
    _config_app = _cargar_config_app()
    _boleta_on = bool(_config_app.get("boleta_habilitada", True))
    if _boleta_on:
        st.success("⚽ Marcador exacto habilitado")
        if st.button(
            "🔒 Deshabilitar carga de marcador exacto",
            use_container_width=True,
            help=(
                "Los jugadores dejan de poder cargar/editar el marcador "
                "exacto (goles). Los picks de 1/X/2 siguen funcionando "
                "normal. Vos como admin no te ves afectado."
            ),
        ):
            _set_boleta_habilitada(False)
            st.rerun()
    else:
        st.warning("🔒 Marcador exacto DESHABILITADO")
        if st.button(
            "⚽ Habilitar carga de marcador exacto",
            use_container_width=True,
            help="Los jugadores vuelven a poder cargar/editar el marcador exacto normalmente.",
        ):
            _set_boleta_habilitada(True)
            st.rerun()
    st.markdown("---")
    if st.button("Cerrar sesión", use_container_width=True, key="btn_cerrar_admin"):
        _cerrar_sesion()


@st.cache_data(ttl=60, show_spinner=False)
def _l1_calendario_filas():
    try:
        return sb.table("partidos").select("*").execute().data or []
    except Exception:
        return []


st.markdown(
    """
    <style>
    .l1-ico { display: inline-block; vertical-align: middle; color: #FF80E1; flex: 0 0 auto; }
    .l1-c-pie span { display: flex; align-items: center; gap: 8px; }
    .l1-card .l1-crest { filter: drop-shadow(0 0 9px rgba(255,255,255,.22)) drop-shadow(0 5px 10px rgba(0,0,0,.55)); }

    /* ── Calendario (diálogo) ── */
    div[role="dialog"]:has(.cal-hero) { background: #121211 !important; border: 1px solid rgba(255,128,225,.28); }
    .cal-hero { position: relative; overflow: hidden; display: flex; align-items: center; justify-content: space-between;
        gap: 14px; padding: 20px 22px; margin: 4px 0 6px; border-radius: 16px; color: #fff;
        background: radial-gradient(circle at 0% 0%, rgba(255,128,225,.38), transparent 58%), #1B1B1A;
        border: 1px solid rgba(255,255,255,.08);
        font-family: 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif; }
    .cal-hero-l { display: flex; align-items: center; gap: 16px; min-width: 0; }
    .cal-hero-ico { display: grid; place-items: center; width: 58px; height: 58px; border-radius: 16px; flex: 0 0 auto;
        background: rgba(255,128,225,.14); border: 1px solid rgba(255,128,225,.5); box-shadow: 0 0 22px rgba(255,128,225,.3); }
    .cal-hero small { display: block; font-weight: 700; font-size: 14px; letter-spacing: .6px; color: #A9A7A2; }
    .cal-hero h3 { margin: 2px 0 0; padding: 0; font-weight: 800; font-size: 38px; line-height: 1; letter-spacing: .3px; color: #fff; }
    .cal-hero h3 em { font-style: normal; color: #FF80E1; }
    .cal-hero-r { display: flex; flex-direction: column; gap: 6px; align-items: flex-end; flex: 0 0 auto; }
    .cal-pill { display: inline-flex; align-items: center; gap: 6px; padding: 5px 12px; border-radius: 999px;
        background: rgba(255,255,255,.08); border: 1px solid rgba(255,255,255,.14); font-weight: 700; font-size: 14px; color: #E8E6E1; }
    div[class*="st-key-cal_prev"] button, div[class*="st-key-cal_next"] button { border-radius: 12px; font-weight: 800; }

    .cal-dia { display: flex; align-items: center; gap: 10px; margin: 20px 0 12px; color: #fff;
        font: 800 21px/1 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif; letter-spacing: .4px; }
    .cal-dia::after { content: ""; flex: 1; height: 1px; background: linear-gradient(90deg, rgba(255,128,225,.5), transparent); }
    .cal-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 290px), 1fr)); gap: 14px; }
    .cal-card { background: #1B1B1A; border: 1px solid rgba(255,255,255,.08); border-radius: 16px; overflow: hidden; color: #fff;
        font-family: 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif;
        transition: transform .25s, border-color .25s, box-shadow .25s; }
    .cal-card:hover { transform: translateY(-4px); border-color: rgba(255,128,225,.65);
        box-shadow: 0 16px 36px rgba(0,0,0,.55), 0 0 24px rgba(255,128,225,.22); }
    .cal-top { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 10px 14px;
        background: #262625; font-weight: 700; font-size: 14px; color: #C9C7C2; }
    .cal-chip { display: inline-flex; align-items: center; gap: 6px; padding: 4px 11px; border-radius: 999px;
        background: #FF80E1; color: #0E0E0E; font-weight: 800; font-size: 13px; letter-spacing: .3px; }
    .cal-chip .l1-ico { color: inherit; }
    .cal-chip.pend { background: rgba(255,255,255,.12); color: #fff; }
    .cal-body { display: grid; grid-template-columns: 1fr auto 1fr; align-items: center; gap: 6px; padding: 20px 10px 14px; }
    .cal-eq { display: flex; flex-direction: column; align-items: center; gap: 9px; text-align: center; min-width: 0; }
    .cal-eq b { font-weight: 700; font-size: 18px; line-height: 1.05; }
    .cal-eq.perd b { opacity: .55; }
    .cal-eq .l1-crest { filter: drop-shadow(0 0 10px rgba(255,255,255,.24)) drop-shadow(0 6px 10px rgba(0,0,0,.55));
        transition: transform .3s, filter .3s; }
    .cal-card:hover .cal-eq .l1-crest { transform: scale(1.12);
        filter: drop-shadow(0 0 16px rgba(255,128,225,.7)) drop-shadow(0 6px 10px rgba(0,0,0,.55)); }
    .cal-score { font-weight: 800; font-size: 42px; line-height: 1; letter-spacing: -1.5px; white-space: nowrap; text-align: center; }
    .cal-score i { font-style: normal; color: #FF80E1; margin: 0 4px; }
    .cal-score.hora { font-size: 30px; }
    /* ── Ventanas de ingreso / crear cuenta ── */
    div[role="dialog"]:has(.lg-hero) { background: #121211 !important; border: 1px solid rgba(255,128,225,.28); border-radius: 16px; }
    div[role="dialog"]:has(.lg-hero) h2 { display: none; }
    .lg-hero { padding: 16px 18px; margin: 0 0 14px; }
    .lg-hero .cal-hero-ico { width: 52px; height: 52px; }
    .lg-hero h3 { font-size: 30px !important; }
    .lg-hero small { font-size: 13px; }
    div[role="dialog"]:has(.lg-hero) [data-testid="stWidgetLabel"] p {
        font: 700 15px/1 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif; letter-spacing: .4px; color: #A9A7A2; }
    div[role="dialog"]:has(.lg-hero) [data-baseweb="input"], div[role="dialog"]:has(.lg-hero) [data-baseweb="base-input"] {
        background: #1B1B1A !important; border-radius: 10px !important; }
    div[role="dialog"]:has(.lg-hero) [data-baseweb="input"] { border: 1px solid rgba(255,255,255,.12) !important; transition: border-color .2s, box-shadow .2s; }
    div[role="dialog"]:has(.lg-hero) [data-baseweb="input"]:focus-within { border-color: #FF80E1 !important; box-shadow: 0 0 0 1px #FF80E1 !important; }
    div[role="dialog"]:has(.lg-hero) input { color: #fff !important; font-size: 16px; padding-top: 11px; padding-bottom: 11px; }
    div[role="dialog"]:has(.lg-hero) input::placeholder { color: #6F6E6A !important; }
    div[role="dialog"]:has(.lg-hero) [data-testid="stForm"] { border: 0; padding: 0; }
    div[role="dialog"]:has(.lg-hero) [data-testid="InputInstructions"] { display: none; }
    div[role="dialog"]:has(.lg-hero) [data-testid="stFormSubmitButton"] button, div[role="dialog"]:has(.lg-hero) [class*="st-key-lg_ir_"] button {
        min-height: 46px; border-radius: 10px; font-family: 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif; }
    div[role="dialog"]:has(.lg-hero) [data-testid="stFormSubmitButton"] button { background: #FF80E1 !important; border: 0 !important; margin-top: 4px; }
    div[role="dialog"]:has(.lg-hero) [data-testid="stFormSubmitButton"] button p { color: #0E0E0E !important; font: 800 20px/1 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif !important; letter-spacing: .5px; }
    div[role="dialog"]:has(.lg-hero) [data-testid="stFormSubmitButton"] button:hover { filter: brightness(1.07); box-shadow: 0 0 20px rgba(255,128,225,.45); }
    div[role="dialog"]:has(.lg-hero) [class*="st-key-lg_ir_"] button { background: transparent !important; border: 1px solid rgba(255,255,255,.18) !important; }
    div[role="dialog"]:has(.lg-hero) [class*="st-key-lg_ir_"] button p { color: #E8E6E1 !important; font: 700 18px/1 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif !important; letter-spacing: .5px; }
    div[role="dialog"]:has(.lg-hero) [class*="st-key-lg_ir_"] button:hover { border-color: #FF80E1 !important; }
    div[role="dialog"]:has(.lg-hero) [class*="st-key-lg_ir_"] button:hover p { color: #FF80E1 !important; }
    .lg-pie { display: flex; align-items: center; gap: 12px; margin: 18px 0 8px; color: #8A8A88;
        font: 700 15px/1 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif; }
    .lg-pie::before, .lg-pie::after { content: ""; flex: 1; height: 1px; background: rgba(255,255,255,.1); }
    /* Jugador / Admin como botones tipo pastilla */
    div[role="dialog"]:has(.lg-hero) [data-testid="stRadio"] [role="radiogroup"] { gap: 8px; margin-bottom: 6px; }
    div[role="dialog"]:has(.lg-hero) [data-testid="stRadio"] label { flex: 1; justify-content: center; padding: 9px 14px; border-radius: 10px;
        background: #1B1B1A; border: 1px solid rgba(255,255,255,.12); cursor: pointer; transition: border-color .2s, background .2s; }
    div[role="dialog"]:has(.lg-hero) [data-testid="stRadio"] label > div:first-child { display: none; }
    div[role="dialog"]:has(.lg-hero) [data-testid="stRadio"] label p { font: 700 18px/1 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif; letter-spacing: .4px; color: #C9C7C2; }
    div[role="dialog"]:has(.lg-hero) [data-testid="stRadio"] label:hover { border-color: #FF80E1; }
    div[role="dialog"]:has(.lg-hero) [data-testid="stRadio"] label:has(input:checked) { background: #FF80E1; border-color: #FF80E1; }
    div[role="dialog"]:has(.lg-hero) [data-testid="stRadio"] label:has(input:checked) p { color: #0E0E0E; font-weight: 800; }

    .cal-pie { display: flex; align-items: center; justify-content: center; gap: 8px; padding: 11px 14px 14px;
        border-top: 1px solid rgba(255,255,255,.08); font-weight: 700; font-size: 15px; color: #C9C7C2; text-align: center; min-height: 20px; }

    /* ── Pronosticar desde la tira y el CALENDAR ── */
    .qp-k { cursor: pointer; }
    .qp-hint-bar { padding: 9px 14px; text-align: center; background: rgba(255,128,225,.12); color: #FF80E1;
        font: 800 14px/1 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif; letter-spacing: 1px; transition: background .2s, color .2s; }
    .qp-k:hover .qp-hint-bar { background: #FF80E1; color: #0E0E0E; }
    .st-key-cal_picks, .st-key-l1_tira_picks,
    [data-testid="stLayoutWrapper"]:has(> .st-key-cal_picks),
    [data-testid="stLayoutWrapper"]:has(> .st-key-l1_tira_picks),
    [data-testid="stElementContainer"]:has(> .st-key-cal_picks),
    [data-testid="stElementContainer"]:has(> .st-key-l1_tira_picks) { display: none !important; }
    .qp-lock { display: flex; flex-direction: column; gap: 4px; padding: 14px 16px; margin: 4px 0 12px; border-radius: 12px;
        background: #1B1B1A; border: 1px solid rgba(255,128,225,.4); color: #fff;
        font-family: 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif; }
    .qp-lock b { font-size: 20px; font-weight: 800; letter-spacing: .3px; }
    .qp-lock span { font-size: 16px; font-weight: 600; color: #A9A7A2; }
    .qp-estado { padding: 9px 14px; margin: 0 0 10px; border-radius: 10px; background: rgba(255,255,255,.07);
        border: 1px solid rgba(255,255,255,.12); color: #E8E6E1; text-align: center;
        font: 700 17px/1.1 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif; letter-spacing: .3px; }
    .qp-estado.ok { background: rgba(255,128,225,.14); border-color: rgba(255,128,225,.5); color: #FF80E1; }
    </style>
    """,
    unsafe_allow_html=True,
)


# ══════════════════════════════════════════════════════════════════════════
# PRONOSTICAR DESDE LA TIRA (roll over) Y DESDE EL CALENDAR
#   · Con sesión de jugador: se abre el pronóstico del partido (1 / X / 2 y,
#     si querés, el marcador exacto). Se guarda en la MISMA tabla y con las
#     MISMAS reglas que la boleta (cierre 5 min antes, 1 pt signo / 3 pts exacto).
#   · Sin sesión: se invita a ingresar (o crear cuenta) y, al loguearse, se
#     abre solo el pronóstico del partido que se había tocado.
# Las cards son HTML (no pueden llamar a Python), así que cada una lleva una
# clase `qp-k qp-t-<id>` (tira) / `qp-k qp-c-<id>` (calendar) y un script
# global (`_qp_inyectar_js`) que, al hacer click, aprieta un botón oculto de
# Streamlit (`l1_tpick_<id>` / `cal_pick_<id>`) que dispara el diálogo.
# ══════════════════════════════════════════════════════════════════════════
def _qp_slug(pid):
    return re.sub(r"[^A-Za-z0-9_-]", "-", str(pid).strip())


def _qp_buscar(slug):
    for p in _l1_calendario_filas():
        if p.get("id") is not None and _qp_slug(p["id"]) == slug:
            return p
    return None


def _qp_signo(gl, gv):
    if gl is None or gv is None:
        return None
    return "1" if gl > gv else ("X" if gl == gv else "2")


def _qp_pron_cache(jid):
    """Pronósticos del jugador. Usa el MISMO caché en memoria que la boleta
    (`_pron_cache_<id>`), así lo que se guarda acá aparece en la boleta."""
    k = f"_pron_cache_{jid}"
    if k not in st.session_state:
        try:
            res = (
                sb.table("pronosticos")
                .select("id, partido_id, signo_pred, goles_local_pred, goles_visitante_pred, puntos, sin_marcador")
                .eq("jugador_id", jid)
                .execute()
            )
            st.session_state[k] = {r["partido_id"]: r for r in (res.data or [])}
        except Exception:
            return {}
    return st.session_state[k]


def _qp_claves(slug):
    return f"qp_gl_{slug}", f"qp_gv_{slug}"


def _qp_limpiar_boleta(jid, pid):
    """Borra el estado de los widgets de ESE partido en la boleta, para que ahí
    se vea lo recién guardado desde el diálogo."""
    for pref in ("gl", "gv", "elegido", "mostrargoles"):
        try:
            st.session_state.pop(f"{pref}_propia_{jid}_{pid}", None)
        except Exception:
            pass


def _qp_guardar(p, gl, gv, sin_marcador):
    jid = st.session_state.get("jugador_id")
    if not jid:
        st.session_state["_qp_msg"] = ("err", "Tenés que ingresar para pronosticar.")
        return False
    try:
        fr = sb.table("partidos").select("*").eq("id", p["id"]).execute().data
        pf = fr[0] if fr else p
        ya_jugado = pf.get("goles_local") is not None and pf.get("goles_visitante") is not None
        # Chequeo de cierre en el momento exacto de guardar (igual que la boleta)
        if ya_jugado or _pronostico_cerrado(pf):
            st.session_state["_qp_msg"] = (
                "err",
                "🔒 Este partido ya arrancó (o está por arrancar) y el plazo para pronosticarlo se cerró. No se guardó.",
            )
            return False
        signo = _qp_signo(gl, gv)
        payload = {
            "signo_pred": signo,
            "goles_local_pred": gl,
            "goles_visitante_pred": gv,
            "sin_marcador": sin_marcador,
        }
        pron = _qp_pron_cache(jid)
        ex = pron.get(p["id"])
        if ex:
            resp = sb.table("pronosticos").update(payload).eq("id", ex["id"]).execute()
            if not (resp.data or []):
                st.session_state["_qp_msg"] = ("err", "⚠️ No se guardó (0 filas afectadas). Revisar RLS en 'pronosticos'.")
                return False
            fila_id = resp.data[0].get("id", ex["id"])
        else:
            resp = sb.table("pronosticos").insert({"jugador_id": jid, "partido_id": p["id"], **payload}).execute()
            if not (resp.data or []):
                st.session_state["_qp_msg"] = ("err", "⚠️ No se guardó (0 filas insertadas). Revisar RLS en 'pronosticos'.")
                return False
            fila_id = resp.data[0].get("id")
        pron[p["id"]] = {
            "id": fila_id, "partido_id": p["id"], "signo_pred": signo,
            "goles_local_pred": gl, "goles_visitante_pred": gv,
            "puntos": None, "sin_marcador": sin_marcador,
        }
        _qp_limpiar_boleta(jid, p["id"])
        # OJO: no usar st.toast acá: dentro de un diálogo rompe el re-render (pantalla en blanco).
        st.session_state["_qp_msg"] = ("ok", "✅ Pronóstico guardado: " + (
            _signo_a_texto(signo) if sin_marcador else f"{gl}-{gv} ({_signo_a_texto(signo)})"))
        return True
    except Exception as ex_:
        st.session_state["_qp_msg"] = ("err", f"No se pudo guardar: {ex_}")
        return False


def _qp_cb_signo(cod, p, slug):
    gl, gv = {"1": (1, 0), "X": (0, 0), "2": (0, 1)}[cod]
    glk, gvk = _qp_claves(slug)
    st.session_state[glk], st.session_state[gvk] = gl, gv
    _qp_guardar(p, gl, gv, True)


def _qp_cb_marcador(p, slug):
    glk, gvk = _qp_claves(slug)
    _qp_guardar(p, int(st.session_state.get(glk, 0)), int(st.session_state.get(gvk, 0)), False)


def _qp_cb_reset(p, slug):
    jid = st.session_state.get("jugador_id")
    pron = _qp_pron_cache(jid)
    ex = pron.get(p["id"])
    if not ex:
        return
    try:
        fr = sb.table("partidos").select("*").eq("id", p["id"]).execute().data
        pf = fr[0] if fr else p
        if (pf.get("goles_local") is not None and pf.get("goles_visitante") is not None) or _pronostico_cerrado(pf):
            st.session_state["_qp_msg"] = ("err", "🔒 El partido ya está cerrado, no se puede resetear.")
            return
        sb.table("pronosticos").delete().eq("id", ex["id"]).execute()
        if sb.table("pronosticos").select("id").eq("id", ex["id"]).execute().data:
            st.session_state["_qp_msg"] = ("err", "⚠️ El pronóstico sigue en la base. Revisar RLS (DELETE).")
            return
        pron.pop(p["id"], None)
        for k in _qp_claves(slug):
            st.session_state.pop(k, None)
        _qp_limpiar_boleta(jid, p["id"])
        st.session_state["_qp_msg"] = ("ok", "🔄 Pronóstico reseteado.")
    except Exception as ex_:
        st.session_state["_qp_msg"] = ("err", f"No se pudo resetear: {ex_}")


def _qp_cb_ir_login(slug, destino):
    st.session_state["_qp_pendiente"] = slug      # al loguearse, se abre este partido
    st.session_state["_l1_abrir"] = destino
    # (el st.rerun() lo hace quien llama: acá es un callback)


def _cal_elegir(slug):
    st.session_state["cal_pron_pid"] = slug


def _cal_volver():
    st.session_state.pop("cal_pron_pid", None)


def _qp_card_html(p):
    """Card chica con escudos + horario/marcador, arriba del pronóstico."""
    e = _html.escape
    d, h = _l1_hora_local(_parsear_fecha(p.get("fecha_partido")), _parsear_hora(p.get("hora")))
    dia = f"{_L1_DIAS[d.weekday()]} {d.day} {_L1_MESES[d.month - 1][:3]}" if d else "TBC"
    gl, gv = p.get("goles_local"), p.get("goles_visitante")
    jugado = gl is not None and gv is not None
    if jugado:
        chip = f'<span class="cal-chip">{_l1_ico("pito", 14)}FULL TIME</span>'
        centro = f'<div class="cal-score">{e(str(gl))}<i>-</i>{e(str(gv))}</div>'
    else:
        chip = f'<span class="cal-chip pend">{_l1_ico("reloj", 14)}{_l1_etiqueta_horario(True)}</span>'
        centro = f'<div class="cal-score hora">{e(_l1_hora_12(h) if h else "TBC")}</div>'
    estadio = str(p.get("estadio") or "").strip() or _L1_ESTADIOS.get(_l1_slug(p["equipo_local"]) or "", "")
    pie = f'{_l1_ico("estadio", 18)}{e(estadio)}' if estadio else f'{_l1_ico("estadio", 18)}Estadio a confirmar'
    cor = lambda n: _L1_CORTO.get(_l1_slug(n) or "", str(n))
    return (
        '<div class="cal-card" style="margin-bottom:14px">'
        f'<div class="cal-top">{chip}<span>{e(dia)}</span></div>'
        '<div class="cal-body">'
        f'<div class="cal-eq">{_escudo_html(p["equipo_local"], 64)}<b>{e(cor(p["equipo_local"]))}</b></div>'
        f'{centro}'
        f'<div class="cal-eq">{_escudo_html(p["equipo_visitante"], 64)}<b>{e(cor(p["equipo_visitante"]))}</b></div>'
        f'</div><div class="cal-pie">{pie}</div></div>'
    )


def _qp_render(p, ns):
    """Contenido del pronóstico de UN partido (sirve para el diálogo de la tira
    y para el interior del diálogo del CALENDAR)."""
    slug = _qp_slug(p["id"])
    cor = lambda n: _L1_CORTO.get(_l1_slug(n) or "", str(n))
    local, visita = cor(p["equipo_local"]), cor(p["equipo_visitante"])
    st.markdown(_qp_card_html(p), unsafe_allow_html=True)

    # ── Sin sesión: invitación a loguearse ──────────────────────────────
    if st.session_state.get("es_admin"):
        st.info("Estás como Admin: los pronósticos se cargan desde la boleta de cada jugador.")
        return
    jid = st.session_state.get("jugador_id")
    if not jid:
        st.markdown(
            '<div class="qp-lock"><b>Para pronosticar este partido tenés que ingresar.</b>'
            '<span>Entrá con tu usuario, o creá tu cuenta en un minuto. '
            'Después te volvemos a traer acá.</span></div>',
            unsafe_allow_html=True,
        )
        if st.button("INGRESAR", key=f"lg_ir_qp_login_{ns}_{slug}", use_container_width=True, type="primary"):
            _qp_cb_ir_login(slug, "login")
            st.rerun()
        if st.button("CREAR CUENTA", key=f"lg_ir_qp_pass_{ns}_{slug}", use_container_width=True):
            _qp_cb_ir_login(slug, "pass")
            st.rerun()
        return

    # ── Con sesión ──────────────────────────────────────────────────────
    msg = st.session_state.pop("_qp_msg", None)
    if msg:
        (st.error if msg[0] == "err" else st.success)(msg[1])

    pron = _qp_pron_cache(jid)
    prev = pron.get(p["id"])
    signo_prev = prev.get("signo_pred") if prev else None
    gl_prev = prev.get("goles_local_pred") if prev else None
    gv_prev = prev.get("goles_visitante_pred") if prev else None
    ya_jugado = p.get("goles_local") is not None and p.get("goles_visitante") is not None
    cerrado = (not ya_jugado) and _pronostico_cerrado(p)

    if prev:
        txt = _signo_a_texto(signo_prev)
        if not prev.get("sin_marcador") and gl_prev is not None:
            txt = f"{gl_prev}-{gv_prev} · {txt}"
        estado = f"Tu pronóstico: {_html.escape(txt)}"
    else:
        estado = "Todavía no pronosticaste este partido"
    st.markdown(f'<div class="qp-estado">{estado}</div>', unsafe_allow_html=True)

    if ya_jugado:
        pts = prev.get("puntos") if prev else None
        if prev and pts is not None:
            st.markdown(
                f'<div class="qp-estado ok">{"✅ Resultado exacto · +3 pts" if pts == 3 else "✅ Acertaste el signo · +1 pt" if pts else "❌ No acertaste · 0 pts"}</div>',
                unsafe_allow_html=True,
            )
        st.caption("Este partido ya se jugó: el pronóstico está cerrado.")
        return
    if cerrado:
        st.markdown(
            f'<div class="qp-lock"><b>🔒 Pronósticos cerrados</b><span>Se cierran {MINUTOS_CIERRE_ANTES} min. antes del partido.</span></div>',
            unsafe_allow_html=True,
        )
        return

    # 1 / X / 2
    c1, cx, c2 = st.columns(3)
    for col, cod, nombre in ((c1, "1", local), (cx, "X", "Empate"), (c2, "2", visita)):
        with col:
            sel = signo_prev == cod
            st.button(
                f"✓ {nombre}" if sel else nombre,
                key=f"qp_pick_{cod}_{ns}_{slug}",
                type="primary" if sel else "secondary",
                use_container_width=True,
                on_click=_qp_cb_signo, args=(cod, p, slug),
            )

    # Marcador exacto (opcional, 3 pts) — respeta el interruptor del admin
    if bool(_cargar_config_app().get("boleta_habilitada", True)):
        glk, gvk = _qp_claves(slug)
        st.caption("Opcional · marcador exacto (3 pts)")
        g1, g2 = st.columns(2)
        with g1:
            st.number_input(f"Goles {local}", min_value=0, max_value=15, key=glk,
                            value=int(gl_prev) if gl_prev is not None else 0)
        with g2:
            st.number_input(f"Goles {visita}", min_value=0, max_value=15, key=gvk,
                            value=int(gv_prev) if gv_prev is not None else 0)
        b1, b2 = st.columns([2, 1])
        with b1:
            st.button("GUARDAR MARCADOR", key=f"qp_save_{ns}_{slug}", use_container_width=True,
                      on_click=_qp_cb_marcador, args=(p, slug))
        with b2:
            st.button("Resetear", key=f"qp_reset_{ns}_{slug}", use_container_width=True,
                      disabled=prev is None, on_click=_qp_cb_reset, args=(p, slug))
    elif prev is not None:
        st.button("Resetear", key=f"qp_reset_{ns}_{slug}", disabled=False,
                  on_click=_qp_cb_reset, args=(p, slug))


def _qp_hero(p):
    return _lg_hero(
        f"LIGUE 1 McDONALD’S · JORNADA {_html.escape(str(p.get('fecha_numero', '')))}",
        "TU <em>PRONÓSTICO</em>",
        _l1_ico("balon", 28),
    )


@st.dialog("Pronosticar")
def _l1_dialogo_pronostico(slug):
    p = _qp_buscar(slug)
    if p is None:
        st.info("No encontramos ese partido. Probá de nuevo en unos segundos.")
        return
    st.markdown(_qp_hero(p), unsafe_allow_html=True)
    _qp_render(p, "tira")


_QP_JS = r"""
(function () {
  var W = window, d = document;
  try { if (W.__qpClick) d.removeEventListener('click', W.__qpClick, true); } catch (e) {}
  function slugDe(el, pref) {
    var cl = el.classList;
    for (var i = 0; i < cl.length; i++) { if (cl[i].indexOf(pref) === 0) return cl[i].slice(pref.length); }
    return null;
  }
  function h(e) {
    var t = e.target; if (!t || !t.closest) return;
    var el = t.closest('.qp-k'); if (!el) return;
    var s = slugDe(el, 'qp-t-'), pre = 'l1_tpick_';
    if (!s) { s = slugDe(el, 'qp-c-'); pre = 'cal_pick_'; }
    if (!s) return;
    var b = d.querySelector('.st-key-' + pre + s + ' button');
    if (b) { e.preventDefault(); e.stopPropagation(); b.click(); }
  }
  W.__qpClick = h;
  d.addEventListener('click', h, true);
})();
"""


def _qp_inyectar_js():
    lit = json.dumps(_QP_JS).replace("</", "<\\/")
    components.html(
        "<script>(function(){try{var d=window.parent.document;var o=d.getElementById('qp-click-js');"
        "if(o)o.remove();var s=d.createElement('script');s.id='qp-click-js';"
        "s.textContent=" + lit + ";d.head.appendChild(s);}catch(e){}})();</script>",
        height=0,
    )


def _cal_mover(delta, fechas):
    try:
        i = fechas.index(st.session_state.cal_jornada) + delta
    except ValueError:
        return
    if 0 <= i < len(fechas):
        st.session_state.cal_jornada = fechas[i]


@st.dialog("Calendario", width="large")
def _l1_dialogo_calendario():
    filas = _l1_calendario_filas()
    por_fecha = {}
    for p in filas:
        try:
            por_fecha.setdefault(int(p["fecha_numero"]), []).append(p)
        except (KeyError, TypeError, ValueError):
            continue
    if not por_fecha:
        st.info("Todavía no hay partidos cargados en la tabla `partidos`.")
        return

    # Modo pronóstico: se tocó una card → se muestra el pronóstico de ese partido
    # dentro del mismo diálogo (Streamlit no permite abrir un diálogo dentro de otro).
    _sel = st.session_state.get("cal_pron_pid")
    if _sel:
        _p_sel = next((q for lst in por_fecha.values() for q in lst
                       if q.get("id") is not None and _qp_slug(q["id"]) == _sel), None)
        if _p_sel is not None:
            st.button("‹ Volver al calendario", key="cal_pron_volver", on_click=_cal_volver)
            st.markdown(_qp_hero(_p_sel), unsafe_allow_html=True)
            _qp_render(_p_sel, "cal")
            return
        st.session_state.pop("cal_pron_pid", None)

    fechas = sorted(por_fecha)
    vigente = _l1_fecha_vigente(por_fecha)
    if st.session_state.get("cal_jornada") not in fechas:
        st.session_state["cal_jornada"] = vigente

    hero = st.empty()  # se completa abajo, cuando ya se sabe qué jornada se eligió
    c_prev, c_sel, c_next = st.columns([1, 5, 1], vertical_alignment="bottom")
    with c_prev:
        st.button("‹", key="cal_prev", use_container_width=True,
                  on_click=_cal_mover, args=(-1, fechas),
                  disabled=st.session_state.cal_jornada == fechas[0])
    with c_sel:
        fecha = st.selectbox("Jornada", fechas, format_func=lambda f: f"Jornada {f}", key="cal_jornada")
    with c_next:
        st.button("›", key="cal_next", use_container_width=True,
                  on_click=_cal_mover, args=(1, fechas),
                  disabled=st.session_state.cal_jornada == fechas[-1])

    partidos = sorted(
        por_fecha[fecha],
        key=lambda p: (
            _parsear_fecha(p.get("fecha_partido")) or datetime.max.date(),
            _parsear_hora(p.get("hora")) or datetime.max.time(),
            str(p.get("equipo_local")),
        ),
    )
    jugados = sum(1 for p in partidos if p.get("goles_local") is not None and p.get("goles_visitante") is not None)
    e = _html.escape
    hero.markdown(
        '<div class="cal-hero">'
        f'<div class="cal-hero-l"><div class="cal-hero-ico">{_l1_ico("cal", 30)}</div>'
        f'<div><small>LIGUE 1 McDONALD’S · 2026/27</small><h3>JORNADA <em>{fecha}</em></h3></div></div>'
        '<div class="cal-hero-r">'
        f'<span class="cal-pill">{_l1_ico("balon", 15)}{len(partidos)} partidos</span>'
        f'<span class="cal-pill">{_l1_ico("pito", 15)}{jugados} jugados</span>'
        "</div></div>",
        unsafe_allow_html=True,
    )

    def _corto(n):
        return _L1_CORTO.get(_l1_slug(n) or "", str(n))

    html_dias, grupo, ultimo_dia, primero = [], [], None, True
    for p in partidos:
        d, h = _l1_hora_local(_parsear_fecha(p.get("fecha_partido")), _parsear_hora(p.get("hora")))
        if d != ultimo_dia and not primero:
            html_dias.append(f'<div class="cal-grid">{"".join(grupo)}</div>')
            grupo = []
        if d != ultimo_dia or primero:
            dia_txt = f"{_L1_DIAS[d.weekday()]} {d.day} {_L1_MESES[d.month - 1]}" if d else "DATE TBC"
            html_dias.append(f'<div class="cal-dia">{_l1_ico("cal", 22)}{e(dia_txt)}</div>')
        ultimo_dia, primero = d, False

        hora_txt = _l1_hora_12(h) if h else "TBC"
        gl, gv = p.get("goles_local"), p.get("goles_visitante")
        jugado = gl is not None and gv is not None
        estadio = str(p.get("estadio") or "").strip() or _L1_ESTADIOS.get(_l1_slug(p["equipo_local"]) or "", "")
        dia_corto = f"{_L1_DIAS[d.weekday()]} {d.day} {_L1_MESES[d.month - 1][:3]}" if d else "TBC"
        if jugado:
            chip = f'<span class="cal-chip">{_l1_ico("pito", 14)}FULL TIME</span>'
            centro = f'<div class="cal-score">{e(str(gl))}<i>-</i>{e(str(gv))}</div>'
            try:
                gan = 1 if int(gl) > int(gv) else 2 if int(gv) > int(gl) else 0
            except (TypeError, ValueError):
                gan = 0
        else:
            chip = f'<span class="cal-chip pend">{_l1_ico("reloj", 14)}{_l1_etiqueta_horario(True)}</span>'
            centro = f'<div class="cal-score hora">{e(hora_txt)}</div>'
            gan = 0
        perd_l = " perd" if gan == 2 else ""
        perd_v = " perd" if gan == 1 else ""
        pie = (f'{_l1_ico("estadio", 18)}{e(estadio)}' if estadio else f'{_l1_ico("estadio", 18)}Estadio a confirmar')
        _qid = p.get("id")
        _qcls = f" qp-k qp-c-{_qp_slug(_qid)}" if _qid is not None else ""
        grupo.append(
            f'<div class="cal-card{_qcls}">'
            f'<div class="cal-top">{chip}<span>{e(dia_corto)}</span></div>'
            '<div class="cal-body">'
            f'<div class="cal-eq{perd_l}">{_escudo_html(p["equipo_local"], 64)}<b>{e(_corto(p["equipo_local"]))}</b></div>'
            f'{centro}'
            f'<div class="cal-eq{perd_v}">{_escudo_html(p["equipo_visitante"], 64)}<b>{e(_corto(p["equipo_visitante"]))}</b></div>'
            "</div>"
            f'<div class="cal-pie">{pie}</div>'
            + ('<div class="qp-hint-bar">PRONOSTICAR</div>' if _qid is not None else "")
            + "</div>"
        )
    if grupo:
        html_dias.append(f'<div class="cal-grid">{"".join(grupo)}</div>')
    st.markdown("".join(html_dias), unsafe_allow_html=True)
    # Botones ocultos: el click en una card (script `_qp_inyectar_js`) aprieta el suyo.
    with st.container(key="cal_picks"):
        for p in partidos:
            if p.get("id") is not None:
                _s = _qp_slug(p["id"])
                st.button("·", key=f"cal_pick_{_s}", on_click=_cal_elegir, args=(_s,))


def _l1_ir_a_ranking():
    """Lleva la pantalla hasta el desplegable RANKING y lo abre."""
    components.html(
        """
        <script>
        setTimeout(function () {
            const doc = window.parent.document;
            const el = doc.getElementById('ranking');
            if (el) {
                el.scrollIntoView({behavior: 'smooth', block: 'center'});
                setTimeout(function () { try { el.focus({preventScroll: true}); } catch (e) {} }, 350);
            }
        }, 400);
        </script>
        """,
        height=0,
    )


_L1_RUN_JS = r"""
(function () {
  var W = window, d = document;
  try { if (W.__l1run) W.__l1run.stop(); } catch (e) {}
  var S = { raf: 0, paused: false, pos: 0, sync: true, to: 0, last: 0 };
  W.__l1run = S;
  function tactil() { return W.matchMedia('(max-width: 760px), (hover: none)').matches; }
  function loop(t) {
    S.raf = W.requestAnimationFrame(loop);
    var dt = S.last ? Math.min(50, t - S.last) : 16; S.last = t;
    if (S.paused || !tactil()) { S.sync = true; return; }
    var el = d.querySelector('.l1-tira'); if (!el) return;
    var g = el.querySelector('.l1-grp'); if (!g) return;
    var w = g.offsetWidth; if (w <= el.clientWidth) return;
    if (S.sync) { S.pos = el.scrollLeft; S.sync = false; }
    S.pos += 0.03 * dt;                 // ≈ 30 px por segundo
    if (S.pos >= w) S.pos -= w;
    el.scrollLeft = S.pos;
  }
  function inTira(e) { return e.target && e.target.closest && e.target.closest('.l1-tira'); }
  function down(e) { clearTimeout(S.to); if (inTira(e)) { S.paused = true; S.to = setTimeout(function () { S.paused = false; }, 7000); } else { S.paused = false; } }
  function up(e) { if (inTira(e)) { clearTimeout(S.to); S.to = setTimeout(function () { S.paused = false; }, 4500); } }
  d.addEventListener('pointerdown', down, true);
  d.addEventListener('pointerup', up, true);
  d.addEventListener('touchstart', down, { capture: true, passive: true });
  d.addEventListener('touchend', up, { capture: true, passive: true });
  S.stop = function () {
    W.cancelAnimationFrame(S.raf); clearTimeout(S.to);
    d.removeEventListener('pointerdown', down, true); d.removeEventListener('pointerup', up, true);
    d.removeEventListener('touchstart', down, true); d.removeEventListener('touchend', up, true);
  };
  S.raf = W.requestAnimationFrame(loop);
})();
"""


def _l1_correr_tira():
    """En celular/táctil la tira de partidos corre sola (y se frena al tocarla)."""
    lit = json.dumps(_L1_RUN_JS).replace("</", "<\\/")
    components.html(
        "<script>(function(){try{var d=window.parent.document;var o=d.getElementById('l1-run-js');"
        "if(o)o.remove();var s=d.createElement('script');s.id='l1-run-js';"
        "s.textContent=" + lit + ";d.head.appendChild(s);}catch(e){}})();</script>",
        height=0,
    )


def _l1_ir_a_boleta():
    """Lleva la pantalla hasta el título BOLETA DIGITAL."""
    components.html(
        """
        <script>
        const doc = window.parent.document;
        const el = doc.getElementById('facture');
        if (el) { el.scrollIntoView({behavior: 'smooth', block: 'start'}); }
        </script>
        """,
        height=0,
    )


with _l1_slot:
    with st.container(key="l1_header"):
        with st.container(key="l1_left"):
            st.markdown(_l1_izquierda_html(), unsafe_allow_html=True)
            if st.button("CALENDAR", key="l1_nav_cal"):
                st.session_state.pop("cal_pron_pid", None)
                _l1_dialogo_calendario()
            _ir_boleta = st.button("FACTURE NUMÉRIQUE", key="l1_nav_fact")
            _ir_rank = st.button("RANKING", key="l1_nav_rank")

        _l1_menu_idioma()  # 🇫🇷 / 🏴 / 🇦🇷 — idioma de toda la app

        if st.session_state.es_admin:
            if st.button("SALIR", key="l1_b1_salir"):
                _cerrar_sesion()
            if st.button("ADMIN", key="l1_b2_admin"):
                _l1_dialogo_admin()
        elif st.session_state.jugador_id:
            if st.button("SALIR", key="l1_b1_salir"):
                _cerrar_sesion()
            # Nombre del jugador con el mismo estilo que PASS (sin acción).
            _nombre_chip = (st.session_state.jugador_nombre or "").split(" ")[0][:9].upper()
            st.button(_nombre_chip or "JUGADOR", key="l1_b2_nombre")
        else:
            if st.button("LOGIN", key="l1_b1_login"):
                _l1_dialogo_login()
            if st.button("PASS", key="l1_b2_pass"):
                _l1_dialogo_pass()

        # Menú de 3 puntitos: solo se ve en el celular (en PC está CALENDAR / FACTURE en la barra).
        _ir_boleta_m = False
        _ir_rank_m = False
        with st.container(key="l1_menu_movil"):
            with st.popover("⋮"):
                if st.button("CALENDAR", key="l1_mnav_cal"):
                    st.session_state.pop("cal_pron_pid", None)
                    _l1_dialogo_calendario()
                if st.button("FACTURE NUMÉRIQUE", key="l1_mnav_fact"):
                    _ir_boleta_m = True
                if st.button("RANKING", key="l1_mnav_rank"):
                    _ir_rank_m = True
                _l1_menu_idioma_movil()

    _i18n_inyectar()  # traduce toda la página al idioma elegido
    _l1_correr_tira()  # la tira de partidos corre siempre (también en celular)

    if _ir_rank or _ir_rank_m:
        _l1_ir_a_ranking()

    if _ir_boleta or _ir_boleta_m:
        if sesion_activa:
            _l1_ir_a_boleta()
        else:
            _l1_dialogo_login()

    _abrir = st.session_state.pop("_l1_abrir", None)
    if not sesion_activa:
        if _abrir == "pass":
            _l1_dialogo_pass()
        elif _abrir == "login":
            _l1_dialogo_login()

    st.markdown(_l1_tira_html(), unsafe_allow_html=True)

    # Pronosticar desde la tira: botones ocultos (uno por partido) que dispara el click en la card.
    _ids_tira = []
    for _dia, _ps in (_l1_partidos_tira(_l1_lang_vista()) or []):
        for _l, _v, _t, _x in _ps:
            if _x.get("id") is not None and _qp_slug(_x["id"]) not in _ids_tira:
                _ids_tira.append(_qp_slug(_x["id"]))
    with st.container(key="l1_tira_picks"):
        for _s in _ids_tira:
            if st.button("·", key=f"l1_tpick_{_s}"):
                _l1_dialogo_pronostico(_s)
    _qp_inyectar_js()

    # Si se tocó una card sin sesión y se fue a LOGIN / PASS: al loguearse se abre ese partido.
    _qp_pend = st.session_state.get("_qp_pendiente")
    if _qp_pend:
        if sesion_activa and not st.session_state.es_admin:
            st.session_state.pop("_qp_pendiente", None)
            _l1_dialogo_pronostico(_qp_pend)
        elif not _abrir:
            st.session_state.pop("_qp_pendiente", None)


# ══════════════════════════════════════════════════════════════════════════
# TABLA DE POSICIONES (portada) — se calcula sola con los goles cargados en
# la tabla `partidos` (3 pts victoria · 1 empate · 0 derrota). Desempate:
# diferencia de gol, goles a favor y nombre.
# ══════════════════════════════════════════════════════════════════════════
# Línea de color que cierra cada zona (después de la posición N)
_L1_LINEAS_TABLA = {3: "#7B2FF7", 5: "#FF6A00", 7: "#2FBF4A", 15: "#E5252A"}


@st.cache_data(ttl=30, show_spinner=False)
def _l1_tabla_posiciones():
    """Clasificación [{slug, equipo, pj, g, e, p, gf, gc, dg, pts}] ordenada.
    Incluye siempre los 18 clubes (aunque todavía no jugaron)."""
    try:
        filas = sb.table("partidos").select("*").execute().data or []
    except Exception:
        filas = []

    t = {
        s: {"slug": s, "equipo": _L1_CORTO.get(s, n), "pj": 0, "g": 0, "e": 0,
            "p": 0, "gf": 0, "gc": 0}
        for s, n in _L1_NOMBRES.items()
    }
    for p in filas:
        gl, gv = p.get("goles_local"), p.get("goles_visitante")
        if gl is None or gv is None:
            continue  # partido todavía sin resultado
        try:
            gl, gv = int(gl), int(gv)
        except (TypeError, ValueError):
            continue
        sl, sv = _l1_slug(p.get("equipo_local")), _l1_slug(p.get("equipo_visitante"))
        if sl not in t or sv not in t:
            continue
        for s, a, b in ((sl, gl, gv), (sv, gv, gl)):
            r = t[s]
            r["pj"] += 1
            r["gf"] += a
            r["gc"] += b
            if a > b:
                r["g"] += 1
            elif a == b:
                r["e"] += 1
            else:
                r["p"] += 1
    out = []
    for r in t.values():
        r["dg"] = r["gf"] - r["gc"]
        r["pts"] = r["g"] * 3 + r["e"]
        out.append(r)
    out.sort(key=lambda r: (-r["pts"], -r["dg"], -r["gf"], r["equipo"]))
    return out


def _l1_tabla_html():
    filas = []
    for i, r in enumerate(_l1_tabla_posiciones(), start=1):
        linea = _L1_LINEAS_TABLA.get(i)
        estilo = f' style="box-shadow:inset 0 -2px 0 {linea};"' if linea else ""
        filas.append(
            f'<div class="l1-pos-row"{estilo}>'
            f'<span class="l1-pos-n">{i}</span>'
            f'<span class="l1-pos-club">{_escudo_html(r["equipo"] if r["slug"] not in _L1_NOMBRES else _L1_NOMBRES[r["slug"]], 28)}'
            f'<b>{_html.escape(r["equipo"])}</b></span>'
            f'<span class="l1-pos-pts">{r["pts"]}</span>'
            f'<span class="l1-pos-j">{r["pj"]}</span>'
            f'<span class="l1-pos-gnp">{r["g"]}-{r["e"]}-{r["p"]}</span>'
            "</div>"
        )
    chevron = (
        '<svg class="l1-dd-ico" viewBox="0 0 24 24" width="22" height="22" fill="none" '
        'stroke="#fff" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round">'
        '<polyline points="5 9 12 16 19 9"/></svg>'
    )
    return (
        '<div class="l1-dd" tabindex="0">'
        f'<div class="l1-dd-btn"><span class="l1-dd-shine"></span><span class="l1-dd-lbl">POSICIONES</span>{chevron}</div>'
        '<div class="l1-pos">'
        '<div class="l1-pos-top"><div class="l1-pos-title">LIGUE 1 MCDONALD\'S</div></div>'
        '<div class="l1-pos-head"><span>#</span><span>Club</span>'
        '<span class="r">Pts</span><span class="c">J.</span><span class="c">G-N-P</span></div>'
        + "".join(filas) + "</div></div>"
    )


st.markdown(
    """
    <style>
    /* Desplegable: recuadro blur con flecha; al pasar el mouse (o tocar) se
       pone rosa, destella y despliega la tabla. Alineado a la izquierda. */
    .l1-dd { position: relative; width: 330px; max-width: 100%; margin: 0 auto 0 0;
        outline: none; z-index: 40; }
    .l1-dd-btn { position: relative; overflow: hidden; height: 46px; display: flex;
        align-items: center; justify-content: center; border-radius: 10px; cursor: pointer;
        background: rgba(255,255,255,.10); border: 1px solid rgba(255,255,255,.25);
        -webkit-backdrop-filter: blur(10px) saturate(140%); backdrop-filter: blur(10px) saturate(140%);
        box-shadow: 0 4px 18px rgba(0,0,0,.25);
        transition: background .25s, border-color .25s, box-shadow .25s; }
    .l1-dd-ico { position: relative; z-index: 2; transition: transform .3s ease; }
    .l1-dd-shine { position: absolute; top: 0; left: -60%; width: 40%; height: 100%;
        background: linear-gradient(100deg, transparent, rgba(255,255,255,.65), transparent);
        transform: skewX(-20deg); opacity: 0; pointer-events: none; }
    .l1-dd:hover .l1-dd-btn, .l1-dd:focus-within .l1-dd-btn {
        background: rgba(255,128,225,.88); border-color: #FF80E1;
        box-shadow: 0 0 22px rgba(255,128,225,.65); }
    .l1-dd:hover .l1-dd-ico, .l1-dd:focus-within .l1-dd-ico { transform: rotate(180deg); }
    .l1-dd:hover .l1-dd-shine, .l1-dd:focus-within .l1-dd-shine { animation: l1-destello .8s ease; }
    @keyframes l1-destello { 0% { left: -60%; opacity: 1; } 100% { left: 130%; opacity: 1; } }
    .l1-dd .l1-pos { position: absolute; top: 52px; left: 0; width: 100%; margin: 0;
        box-shadow: 0 14px 40px rgba(0,0,0,.55); opacity: 0; visibility: hidden;
        transform: translateY(-8px); transition: opacity .25s, transform .25s, visibility .25s; }
    .l1-dd:hover .l1-pos, .l1-dd:focus-within .l1-pos { opacity: 1; visibility: visible; transform: none; }
    .l1-pos { max-width: 330px; margin: 0; background: #1B1B1A;
        font-family: 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif; color: #fff; }
    .l1-pos-top { padding: 10px 10px 12px 10px; background: #1B1B1A; }
    .l1-pos-title { background: #FF80E1; color: #0E0E0E; width: 80%; box-sizing: border-box;
        padding: 11px 14px; font-weight: 800; font-size: 17px; line-height: 1; letter-spacing: .2px;
        text-transform: uppercase; }
    .l1-pos-head, .l1-pos-row { display: grid; align-items: center;
        grid-template-columns: 34px 1fr 38px 40px 70px; padding: 0 12px 0 14px; box-sizing: border-box; }
    .l1-pos-head { height: 34px; font-size: 13px; font-weight: 700; color: #8FA3AD; }
    .l1-pos-head .r { text-align: right; padding-right: 2px; }
    .l1-pos-head .c { text-align: center; }
    .l1-pos-row { height: 37.5px; background: #262625; }
    .l1-pos-row:nth-child(odd) { background: #21211F; }
    .l1-pos-n { font-size: 13px; font-weight: 700; color: #8A8A88; }
    .l1-pos-club { display: flex; align-items: center; gap: 10px; min-width: 0; }
    .l1-pos-club b { font-weight: 700; font-size: 17px; color: #F7F7F6; white-space: nowrap;
        overflow: hidden; text-overflow: ellipsis; }
    .l1-pos-pts { text-align: right; font-weight: 800; font-size: 18px; color: #fff; padding-right: 2px; }
    .l1-pos-j { text-align: center; font-weight: 700; font-size: 15px; color: #8FA3AD; }
    .l1-pos-gnp { text-align: center; font-weight: 700; font-size: 15px; color: #8FA3AD; white-space: nowrap; }
    </style>
    """,
    unsafe_allow_html=True,
)

@st.cache_data(ttl=20, show_spinner=False)
def _l1_ranking_html(jid=None):
    """Desplegable con el ranking de posiciones de los participantes.
    1 punto por acertar el signo · 3 puntos en total por el resultado exacto."""
    try:
        jugadores = _traer_todo("jugadores", "id, nombre, pagado, activo")
        filas = _traer_todo("pronosticos", "jugador_id, partido_id, puntos")
        # Por ahora el prode se juega por SEMANA: el ranking es el de la jornada vigente y
        # pasa solo a la siguiente cuando termina (el sistema de meses queda intacto aparte).
        partidos = _traer_todo("partidos", "id, fecha_numero, fecha_partido, goles_local, goles_visitante")
        por_fecha = {}
        for p in partidos:
            try:
                por_fecha.setdefault(int(p["fecha_numero"]), []).append(p)
            except (KeyError, TypeError, ValueError):
                continue
        jornada = _l1_fecha_vigente(por_fecha) if por_fecha else None
        pj = por_fecha.get(jornada, [])
        ids_jornada = {p["id"] for p in pj}
        jugados = sum(1 for p in pj if p.get("goles_local") is not None and p.get("goles_visitante") is not None)
        rk = _calcular_ranking(jugadores, filas, ids_jornada if jornada is not None else None)
        hab = [j for j in jugadores if j.get("pagado") and j.get("activo", True)]
        hab.sort(key=lambda j: (
            -rk["stats"].get(j["id"], {}).get("puntos", 0),
            -(rk["stats"].get(j["id"], {}).get("exactos", 0) + rk["stats"].get(j["id"], {}).get("signos", 0)),
            (j.get("nombre") or "").lower(),
        ))
    except Exception:
        hab, rk, jornada, jugados = [], {"stats": {}, "posicion": {}}, None, 0

    filas_html = []
    for j in hab:
        st_j = rk["stats"].get(j["id"], {})
        pos = rk["posicion"].get(j["id"], "-")
        yo = " l1-rk-yo" if jid is not None and j["id"] == jid else ""
        top = " l1-rk-top" if isinstance(pos, int) and pos <= 3 else ""
        aciertos = st_j.get("exactos", 0) + st_j.get("signos", 0)
        if jugados:
            pct = round(100 * aciertos / jugados)
            pct_html = f'<span class="l1-pos-pct{" l1-pct-hi" if pct >= 60 else ""}" title="Aciertos: {aciertos}/{jugados}">{pct}%</span>'
        else:
            pct_html = '<span class="l1-pos-pct">–</span>'
        filas_html.append(
            f'<div class="l1-pos-row{yo}">'
            f'<span class="l1-pos-n{top}">{pos}</span>'
            f'<span class="l1-pos-club"><b>{_html.escape(j.get("nombre") or "")}</b></span>'
            f'<span class="l1-pos-pts">{st_j.get("puntos", 0)}</span>'
            f'<span class="l1-pos-j">{st_j.get("exactos", 0)}</span>'
            f'<span class="l1-pos-j">{st_j.get("signos", 0)}</span>'
            f"{pct_html}"
            "</div>"
        )
    if not filas_html:
        filas_html = ['<div class="l1-pos-row"><span></span><span class="l1-pos-club"><b>Todavía no hay participantes</b></span></div>']

    chevron = (
        '<svg class="l1-dd-ico" viewBox="0 0 24 24" width="22" height="22" fill="none" '
        'stroke="#fff" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round">'
        '<polyline points="5 9 12 16 19 9"/></svg>'
    )
    return (
        '<div class="l1-dd l1-dd-rk" id="ranking" tabindex="0">'
        f'<div class="l1-dd-btn"><span class="l1-dd-shine"></span><span class="l1-dd-lbl">RANKING</span>{chevron}</div>'
        '<div class="l1-pos l1-rk">'
        '<div class="l1-pos-top"><div class="l1-pos-title">RANKING DE PARTICIPANTES</div>'
        + (f'<div class="l1-rk-jor"><b>JORNADA {jornada}</b> · <span>se renueva fecha a fecha</span></div>' if jornada is not None else "")
        + '</div>'
        '<div class="l1-pos-head"><span>#</span><span>Participante</span>'
        '<span class="r">Pts</span><span class="c" title="Resultado exacto (3 pts)">3P</span>'
        '<span class="c" title="Solo signo (1 pt)">1P</span>'
        '<span class="c" title="Efectividad (aciertos sobre partidos jugados)">%</span></div>'
        f'<div class="l1-rk-body">{"".join(filas_html)}</div>'
        '<div class="l1-rk-nota"><b>1 punto</b> si acertás el signo (Local / Empate / Visitante). '
        '<b>3 puntos en total</b> si acertás el resultado exacto. '
        '<b>%</b> efectividad: aciertos sobre partidos jugados.</div>'
        "</div></div>"
    )



# ══════════════════════════════════════════════════════════════════════════
# VIDEOS / HIGHLIGHTS — tercer desplegable (lado derecho en PC).
# Para agregar videos, pegá más líneas en la lista de abajo:
#   {"titulo": "Toulouse 2-0 PSG · Resumen", "url": "https://www.youtube.com/watch?v=XXXXXXXXXXX"}
# - Si el link es de YouTube, la miniatura se arma sola.
# - Si es de ligue1.com (u otra web), podés sumar "thumb": "https://...jpg" (opcional).
# - "partido" es opcional (ej. "Fecha 13") y se muestra debajo del título.
# Al tocar un video se abre en una pestaña nueva.
# ══════════════════════════════════════════════════════════════════════════
_L1_VIDEOS = [
    # {"titulo": "Título del video", "url": "https://www.youtube.com/watch?v=...", "partido": "Fecha 13"},
]
_L1_VIDEOS_WEB = "https://ligue1.com/fr/videos"
_L1_VIDEOS_YT = "https://www.youtube.com/results?search_query=Ligue+1+McDonald%27s+r%C3%A9sum%C3%A9+buts"


def _l1_yt_id(url):
    """Id de un link de YouTube (watch?v=, youtu.be/, shorts/, embed/) o None."""
    m = re.search(r"(?:youtube\.com/(?:watch\?(?:.*&)?v=|shorts/|embed/|live/)|youtu\.be/)([A-Za-z0-9_-]{11})", str(url or ""))
    return m.group(1) if m else None


@st.cache_data(ttl=20, show_spinner=False)
def _l1_ganadores_html(jid=None):
    """Registro de ganadores de cada jornada (más reciente primero). Se arma solo con los
    puntos de cada jornada: la vigente figura «EN JUEGO» con quien lidera hoy, y las
    anteriores con su ganador final (si hay empate en puntos, figuran todos)."""
    try:
        jugadores = _traer_todo("jugadores", "id, nombre, pagado, activo")
        filas = _traer_todo("pronosticos", "jugador_id, partido_id, puntos")
        partidos = _traer_todo("partidos", "id, fecha_numero, fecha_partido, goles_local, goles_visitante")
        por_fecha = {}
        for p in partidos:
            try:
                por_fecha.setdefault(int(p["fecha_numero"]), []).append(p)
            except (KeyError, TypeError, ValueError):
                continue
        vigente = _l1_fecha_vigente(por_fecha) if por_fecha else None
        nombres = {j["id"]: (j.get("nombre") or "") for j in jugadores}
        entradas = []
        pos_prev = None          # posiciones acumuladas tras la jornada anterior
        ids_acum = set()         # partidos de todas las jornadas hasta la actual
        for f in sorted(por_fecha):
            if vigente is not None and f > vigente:
                continue
            pj = por_fecha[f]
            ids_acum |= {p["id"] for p in pj}
            jug = sum(1 for p in pj if p.get("goles_local") is not None and p.get("goles_visitante") is not None)
            if jug == 0:
                continue
            rk = _calcular_ranking(jugadores, filas, {p["id"] for p in pj})
            ganadores = [
                (jid_, rk["stats"][jid_]) for jid_, pos in rk["posicion"].items()
                if pos == 1 and rk["stats"].get(jid_, {}).get("puntos", 0) > 0
            ]
            ganadores.sort(key=lambda g: nombres.get(g[0], "").lower())
            # Tabla COMPLETA tras esta jornada: puntos de la jornada + acumulado + posición
            rk_ac = _calcular_ranking(jugadores, filas, set(ids_acum))
            tabla = []
            for jid_, pos in rk_ac["posicion"].items():
                pts_j = rk["stats"].get(jid_, {}).get("puntos", 0)
                pts_a = rk_ac["stats"].get(jid_, {}).get("puntos", 0)
                mov = None if pos_prev is None else (pos_prev.get(jid_, pos) - pos)
                tabla.append((pos, jid_, pts_j, pts_a, mov))
            tabla.sort(key=lambda t: (t[0], -t[2], nombres.get(t[1], "").lower()))
            pos_prev = dict(rk_ac["posicion"])
            entradas.append((f, f == vigente, jug, ganadores, tabla))
        entradas.reverse()   # más reciente primero
    except Exception:
        entradas, nombres = [], {}

    ico_copa = (
        '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.9" '
        'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 4h8v5a4 4 0 01-8 0z"/>'
        '<path d="M8 6H5a2 2 0 002 4h1M16 6h3a2 2 0 01-2 4h-1M12 13v4M8.5 20h7M10 17h4"/></svg>'
    )
    bloques = []
    for f, en_juego, jug, ganadores, tabla in entradas:
        estado = "EN JUEGO" if en_juego else "CERRADA"
        cab = (f'<div class="l1-gn-t"><b>JORNADA {f}</b><span class="l1-gn-est{" l1-gn-vivo" if en_juego else ""}">{estado}</span></div>')
        if not ganadores:
            filas_g = '<div class="l1-pos-row l1-gn-row"><span></span><span class="l1-pos-club"><b class="l1-gn-nadie">Sin ganador todavía</b></span></div>'
        else:
            filas_g = ""
            for gid, st_g in ganadores:
                yo = " l1-rk-yo" if jid is not None and gid == jid else ""
                ac = st_g.get("exactos", 0) + st_g.get("signos", 0)
                pct = round(100 * ac / jug) if jug else 0
                filas_g += (
                    f'<div class="l1-pos-row l1-gn-row{yo}">'
                    f'<span class="l1-gn-copa">{ico_copa}</span>'
                    f'<span class="l1-pos-club"><b>{_html.escape(nombres.get(gid, ""))}</b></span>'
                    f'<span class="l1-pos-pts">{st_g.get("puntos", 0)}</span>'
                    f'<span class="l1-pos-pct{" l1-pct-hi" if pct >= 60 else ""}" title="Aciertos: {ac}/{jug}">{pct}%</span>'
                    "</div>"
                )
        filas_t = ""
        for pos, tid, pts_j, pts_a, mov in tabla:
            yo = " l1-rk-yo" if jid is not None and tid == jid else ""
            top = " l1-rk-top" if pos <= 3 else ""
            if mov is None:
                mov_html = '<span class="l1-gt-mov">–</span>'
            elif mov > 0:
                mov_html = f'<span class="l1-gt-mov l1-gt-up">▲{mov}</span>'
            elif mov < 0:
                mov_html = f'<span class="l1-gt-mov l1-gt-dn">▼{-mov}</span>'
            else:
                mov_html = '<span class="l1-gt-mov">=</span>'
            filas_t += (
                f'<div class="l1-pos-row{yo}">'
                f'<span class="l1-pos-n{top}">{pos}</span>'
                f'<span class="l1-pos-club"><b>{_html.escape(nombres.get(tid, ""))}</b></span>'
                f'<span class="l1-pos-j">+{pts_j}</span>'
                f'<span class="l1-pos-pts">{pts_a}</span>'
                f"{mov_html}</div>"
            )
        tabla_html = (
            '<details class="l1-gt"><summary>VER TABLA COMPLETA · cómo quedaron las posiciones</summary>'
            '<div class="l1-pos-head"><span>#</span><span>Participante</span>'
            '<span class="c" title="Puntos de esta jornada">Jor.</span>'
            '<span class="r" title="Puntos acumulados hasta esta jornada">Acum.</span>'
            '<span class="c" title="Posiciones que subió o bajó respecto de la jornada anterior">±</span></div>'
            f'<div class="l1-gt-body">{filas_t}</div></details>'
        ) if tabla else ""
        bloques.append(f'<div class="l1-gn-j">{cab}{filas_g}{tabla_html}</div>')
    if not bloques:
        bloques = ['<div class="l1-gn-j"><div class="l1-pos-row l1-gn-row"><span></span><span class="l1-pos-club"><b class="l1-gn-nadie">Todavía no hay jornadas con ganador</b></span></div></div>']

    chevron = (
        '<svg class="l1-dd-ico" viewBox="0 0 24 24" width="22" height="22" fill="none" '
        'stroke="#fff" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round">'
        '<polyline points="5 9 12 16 19 9"/></svg>'
    )
    return (
        '<div class="l1-dd l1-dd-gn" id="ganadores" tabindex="0">'
        f'<div class="l1-dd-btn"><span class="l1-dd-shine"></span><span class="l1-dd-lbl">GANADORES</span>{chevron}</div>'
        '<div class="l1-pos l1-gn">'
        '<div class="l1-pos-top"><div class="l1-pos-title">GANADORES Y TABLA POR JORNADA</div>'
        '<div class="l1-rk-jor"><span>registro fecha a fecha</span></div></div>'
        f'<div class="l1-gn-body">{"".join(bloques)}</div>'
        '<div class="l1-rk-nota"><b>Pts</b> puntos de la jornada · <b>%</b> efectividad: aciertos sobre partidos jugados. En la tabla completa: <b>Jor.</b> puntos de esa jornada · <b>Acum.</b> total hasta ahí · <b>±</b> posiciones ganadas o perdidas.</div>'
        "</div></div>"
    )


# ══════════════════════════════════════════════════════════════════════════
# PRONÓSTICOS POR PARTIDO — cuarto desplegable (igual que 04_Pronosticos.py del
# prode argentino, con el formato de POSICIONES / RANKING / GANADORES).
#   · Antes de que arranque el partido: solo se muestra CUÁNTOS apostaron a
#     1 / X / 2 (cantidad y %), nunca quién. Los nombres ni siquiera se
#     mandan al navegador.
#   · Desde el pitazo inicial (hora argentina) o si ya se jugó: se revela
#     quién apostó a qué, con el marcador exacto que puso cada uno y si acertó.
# Se muestran la jornada vigente y las anteriores (hasta _L1_PRON_JORNADAS).
# ══════════════════════════════════════════════════════════════════════════
_L1_PRON_JORNADAS = 5   # cuántas jornadas se listan: la vigente + las 4 anteriores


def _l1_pron_comenzo(p):
    """True si el partido ya arrancó (hora argentina) o ya tiene resultado. Sin
    fecha/hora válidas NO se considera arrancado: mejor tapar de más."""
    if p.get("goles_local") is not None and p.get("goles_visitante") is not None:
        return True
    fo, ho = _parsear_fecha(p.get("fecha_partido")), _parsear_hora(p.get("hora"))
    if fo is None or ho is None:
        return False
    return datetime.now(TZ_ARG) >= datetime.combine(fo, ho, tzinfo=TZ_ARG)


@st.cache_data(ttl=20, show_spinner=False)
def _l1_pronosticos_html(jid=None, lang="es"):
    e = _html.escape
    try:
        jugadores = _traer_todo("jugadores", "id, nombre, pagado, activo")
        filas = _traer_todo(
            "pronosticos",
            "jugador_id, partido_id, signo_pred, goles_local_pred, goles_visitante_pred, sin_marcador",
        )
        partidos = _traer_todo("partidos", "*")
        hab = {j["id"]: (j.get("nombre") or "") for j in jugadores if j.get("pagado") and j.get("activo", True)}
        por_pid = {}
        for r in filas:
            if r.get("jugador_id") in hab and r.get("signo_pred") in ("1", "X", "2"):
                por_pid.setdefault(r["partido_id"], {})[r["jugador_id"]] = r
        por_fecha = {}
        for p in partidos:
            try:
                por_fecha.setdefault(int(p["fecha_numero"]), []).append(p)
            except (KeyError, TypeError, ValueError):
                continue
        vigente = _l1_fecha_vigente(por_fecha) if por_fecha else None
        fechas = [f for f in sorted(por_fecha, reverse=True) if vigente is not None and f <= vigente][:_L1_PRON_JORNADAS]
    except Exception:
        hab, por_pid, por_fecha, vigente, fechas = {}, {}, {}, None, []

    ico_lock = (
        '<svg class="l1-pr-lockico" viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" '
        'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
        '<rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 018 0v3"/></svg>'
    )
    corto = lambda n: _L1_CORTO.get(_l1_slug(n) or "", str(n))

    def _partido_html(p):
        local, visita = p["equipo_local"], p["equipo_visitante"]
        gl, gv = p.get("goles_local"), p.get("goles_visitante")
        jugado = gl is not None and gv is not None
        revelado = _l1_pron_comenzo(p)
        signo_real = None
        if jugado:
            signo_real = "1" if gl > gv else ("X" if gl == gv else "2")
        votos = {"1": [], "X": [], "2": []}
        for uid, pr in por_pid.get(p["id"], {}).items():
            votos[pr["signo_pred"]].append((uid, pr))
        total = sum(len(v) for v in votos.values())
        sin = [uid for uid in hab if uid not in por_pid.get(p["id"], {})]

        if jugado:
            centro = f'{e(str(gl))}<i>-</i>{e(str(gv))}'
        else:
            _d, h = _l1_hora_local(_parsear_fecha(p.get("fecha_partido")), _parsear_hora(p.get("hora")), lang)
            centro = e(_l1_hora_12(h) if h else "TBC")
        cab = (
            '<summary class="l1-pr-s">'
            f'<span class="l1-pr-eq l">{e(corto(local))}<span class="l1-esc">{_escudo_html(local, 26)}</span></span>'
            f'<span class="l1-pr-mid{" jug" if jugado else ""}">{centro}</span>'
            f'<span class="l1-pr-eq r"><span class="l1-esc">{_escudo_html(visita, 26)}</span>{e(corto(visita))}</span>'
            f'<span class="l1-pr-st">{"" if revelado else ico_lock}</span>'
            "</summary>"
        )

        def _op(cod, etiqueta):
            n = len(votos[cod])
            pct = round(100 * n / total) if total else 0
            chips = ""
            if revelado and votos[cod]:
                lista = []
                for uid, pr in sorted(votos[cod], key=lambda x: hab.get(x[0], "").lower()):
                    cls = "l1-pr-chip"
                    if jugado:
                        cls += " ok" if cod == signo_real else " ko"
                    if jid is not None and uid == jid:
                        cls += " yo"
                    marc = ""
                    if pr.get("goles_local_pred") is not None and pr.get("goles_visitante_pred") is not None \
                            and not pr.get("sin_marcador"):
                        marc = f'<em>{pr["goles_local_pred"]}-{pr["goles_visitante_pred"]}</em>'
                    lista.append(f'<span class="{cls}">{e(hab.get(uid, ""))}{marc}</span>')
                chips = f'<div class="l1-pr-chips">{"".join(lista)}</div>'
            return (
                f'<div class="l1-pr-op o{cod}">'
                f'<div class="l1-pr-oh"><b class="l1-pr-sg">{cod}</b><span class="l1-pr-lb">{etiqueta}</span>'
                f'<span class="l1-pr-n">{n}</span><span class="l1-pr-pc">{pct}%</span></div>'
                f'<div class="l1-pr-bar"><i style="width:{pct}%"></i></div>{chips}</div>'
            )

        if revelado:
            titulo = "¿QUIÉN APOSTÓ A QUÉ?"
        else:
            titulo = "¿CÓMO VIENEN LOS PRONÓSTICOS?"
        cuerpo = (
            f'<div class="l1-pr-q">{titulo}</div>'
            + _op("1", e(corto(local))) + _op("X", "Empate") + _op("2", e(corto(visita)))
        )
        if sin:
            if revelado:
                nombres = "".join(
                    f'<span class="l1-pr-chip nn{" yo" if jid is not None and uid == jid else ""}">{e(hab[uid])}</span>'
                    for uid in sorted(sin, key=lambda u: hab[u].lower())
                )
                cuerpo += f'<div class="l1-pr-sin"><span>Sin pronóstico</span> <b>({len(sin)})</b></div><div class="l1-pr-chips">{nombres}</div>'
            else:
                cuerpo += f'<div class="l1-pr-sin"><span>Sin pronóstico</span> <b>({len(sin)})</b></div>'
        if not revelado:
            cuerpo += (
                f'<div class="l1-pr-lock">{ico_lock}'
                '<span>Nombres ocultos: se revelan solos cuando arranca el partido.</span></div>'
            )
        return f'<details class="l1-pr">{cab}<div class="l1-pr-c">{cuerpo}</div></details>'

    bloques = []
    for f in fechas:
        pj = sorted(
            por_fecha[f],
            key=lambda p: (
                _parsear_fecha(p.get("fecha_partido")) or datetime.max.date(),
                _parsear_hora(p.get("hora")) or datetime.max.time(),
                str(p.get("equipo_local")),
            ),
        )
        hubo = any(_l1_pron_comenzo(p) for p in pj)
        if f == vigente:
            estado, vivo = ("EN JUEGO", True) if hubo else ("PRÓXIMA", True)
        else:
            estado, vivo = "CERRADA", False
        filas_h, ultimo = [], object()
        for p in pj:
            d, _h = _l1_hora_local(_parsear_fecha(p.get("fecha_partido")), _parsear_hora(p.get("hora")), lang)
            if d != ultimo:
                filas_h.append(
                    f'<div class="l1-pr-dia">{e(f"{_L1_DIAS[d.weekday()]} {d.day} {_L1_MESES[d.month - 1]}" if d else "DATE TBC")}</div>'
                )
                ultimo = d
            filas_h.append(_partido_html(p))
        bloques.append(
            f'<details class="l1-prj"{" open" if f == vigente else ""}>'
            f'<summary class="l1-gn-t"><b>JORNADA {f}</b>'
            f'<span class="l1-gn-est{" l1-gn-vivo" if vivo else ""}">{estado}</span></summary>'
            f'{"".join(filas_h)}</details>'
        )
    if not bloques:
        bloques = ['<div class="l1-pr-vacio">Todavía no hay partidos cargados.</div>']

    chevron = (
        '<svg class="l1-dd-ico" viewBox="0 0 24 24" width="22" height="22" fill="none" '
        'stroke="#fff" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round">'
        '<polyline points="5 9 12 16 19 9"/></svg>'
    )
    return (
        '<div class="l1-dd l1-dd-pr" id="pronosticos" tabindex="0">'
        f'<div class="l1-dd-btn"><span class="l1-dd-shine"></span><span class="l1-dd-lbl">PRONÓSTICOS</span>{chevron}</div>'
        '<div class="l1-pos l1-pr-box">'
        '<div class="l1-pos-top"><div class="l1-pos-title">PRONÓSTICOS POR PARTIDO</div>'
        '<div class="l1-rk-jor"><span>se revelan cuando arranca cada partido</span></div></div>'
        f'<div class="l1-pr-body">{"".join(bloques)}</div>'
        '<div class="l1-rk-nota"><b>Antes del partido</b> solo se ve cuántos eligieron 1 / X / 2. '
        '<b>Desde el pitazo inicial</b> se revela quién apostó a qué y con qué marcador.</div>'
        "</div></div>"
    )


def _l1_videos_html():
    e = lambda x: _html.escape(str(x or ""), quote=True)
    play = (
        '<svg viewBox="0 0 24 24" width="22" height="22" fill="#fff" aria-hidden="true">'
        '<path d="M8 5.5v13a1 1 0 0 0 1.5.86l10.5-6.5a1 1 0 0 0 0-1.72L9.5 4.64A1 1 0 0 0 8 5.5z"/></svg>'
    )
    filas = []
    for v in _L1_VIDEOS:
        url = str(v.get("url") or "").strip()
        if not url.lower().startswith(("http://", "https://")):
            continue
        yt = _l1_yt_id(url)
        thumb = v.get("thumb") or (f"https://i.ytimg.com/vi/{yt}/hqdefault.jpg" if yt else "")
        fuente = "YOUTUBE" if yt else ("LIGUE1.COM" if "ligue1.com" in url.lower() else "WEB")
        img = f'<img src="{e(thumb)}" alt="" loading="lazy">' if thumb else ""
        sub = f'<span class="l1-vd-src">{fuente}</span>' + (f'<span class="l1-vd-par">{e(v.get("partido"))}</span>' if v.get("partido") else "")
        filas.append(
            f'<a class="l1-vd-row" href="{e(url)}" target="_blank" rel="noopener noreferrer">'
            f'<span class="l1-vd-th">{img}<span class="l1-vd-play">{play}</span></span>'
            f'<span class="l1-vd-tx"><b>{e(v.get("titulo") or "Video")}</b><span class="l1-vd-sub">{sub}</span></span></a>'
        )
    if not filas:
        filas = [
            f'<a class="l1-vd-row" href="{_L1_VIDEOS_WEB}" target="_blank" rel="noopener noreferrer">'
            f'<span class="l1-vd-th"><span class="l1-vd-play">{play}</span></span>'
            '<span class="l1-vd-tx"><b>Todos los goles y resúmenes de la Ligue 1</b>'
            '<span class="l1-vd-sub"><span class="l1-vd-src">LIGUE1.COM</span></span></span></a>',
            f'<a class="l1-vd-row" href="{_L1_VIDEOS_YT}" target="_blank" rel="noopener noreferrer">'
            f'<span class="l1-vd-th"><span class="l1-vd-play">{play}</span></span>'
            '<span class="l1-vd-tx"><b>Highlights de la fecha en YouTube</b>'
            '<span class="l1-vd-sub"><span class="l1-vd-src">YOUTUBE</span></span></span></a>',
        ]
    chevron = (
        '<svg class="l1-dd-ico" viewBox="0 0 24 24" width="22" height="22" fill="none" '
        'stroke="#fff" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round">'
        '<polyline points="5 9 12 16 19 9"/></svg>'
    )
    return (
        '<div class="l1-dd l1-dd-vd" id="videos" tabindex="0">'
        f'<div class="l1-dd-btn"><span class="l1-dd-shine"></span><span class="l1-dd-lbl">VIDEOS</span>{chevron}</div>'
        '<div class="l1-pos l1-vd">'
        '<div class="l1-pos-top"><div class="l1-pos-title">HIGHLIGHTS</div></div>'
        f'<div class="l1-vd-body">{"".join(filas)}</div>'
        '<div class="l1-vd-pie">'
        f'<a href="{_L1_VIDEOS_WEB}" target="_blank" rel="noopener noreferrer">LIGUE1.COM · VIDÉOS</a>'
        f'<a href="{_L1_VIDEOS_YT}" target="_blank" rel="noopener noreferrer">YOUTUBE</a>'
        "</div></div></div>"
    )


st.markdown(
    """
    <style>
    .l1-dds { display: flex; flex-wrap: wrap; gap: 14px; align-items: flex-start; }
    .l1-dds .l1-dd { margin: 0; }
    .l1-dd-lbl { position: relative; z-index: 2; margin-right: 10px; color: #fff;
        font: 700 20px/1 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif; letter-spacing: .6px; }
    .l1-rk .l1-pos-head, .l1-rk .l1-pos-row { grid-template-columns: 30px 1fr 38px 30px 30px 46px; }
    .l1-rk-jor { margin-top: 8px; font: 700 13px/1 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif; color: #8FA3AD; letter-spacing: .3px; }
    .l1-rk-jor b { color: #FF80E1; font-weight: 800; }
    /* Registro de ganadores: mismo lenguaje que el título de la tira y el indicador de jornada */
    .l1-gn .l1-pos-head, .l1-gn .l1-pos-row { grid-template-columns: 34px 1fr 40px 46px; }
    .l1-gn-body { max-height: 400px; overflow-y: auto; scrollbar-width: thin; scrollbar-color: #FF80E1 #1B1B1A; }
    .l1-gn-t { display: flex; align-items: center; gap: 10px; padding: 12px 14px 7px; background: #1B1B1A;
        font: 700 16px/1 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif; color: #A9A7A2; letter-spacing: .3px; }
    .l1-gn-t b { color: #FF80E1; font-weight: 800; }
    .l1-gn-est { margin-left: auto; padding: 3px 9px; border-radius: 999px; font-size: 12px; font-weight: 800;
        background: rgba(255,255,255,.08); color: #C9D3D8; letter-spacing: .5px; }
    .l1-gn-est.l1-gn-vivo { background: #FF80E1; color: #0E0E0E; }
    .l1-gn-j .l1-pos-row:nth-of-type(odd) { background: #21211F; }
    .l1-gn-j .l1-pos-row { background: #262625; }
    .l1-gn .l1-pos-row.l1-rk-yo { background: rgba(255,128,225,.16) !important; box-shadow: inset 3px 0 0 #FF80E1; }
    .l1-gn-copa { color: #FF80E1; display: inline-flex; align-items: center; }
    .l1-gn-nadie { color: #8FA3AD !important; font-weight: 700 !important; }
    /* Tabla completa de cada jornada (desplegable) */
    .l1-gt { background: #1B1B1A; border-top: 1px solid rgba(255,255,255,.08); }
    .l1-gt summary { cursor: pointer; padding: 9px 14px; list-style: none; color: #FF80E1;
        font: 800 14px/1 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif; letter-spacing: .6px; }
    .l1-gt summary::-webkit-details-marker { display: none; }
    .l1-gt summary::before { content: "▸ "; }
    .l1-gt[open] summary::before { content: "▾ "; }
    .l1-gt summary:hover { background: rgba(255,128,225,.10); }
    .l1-gn .l1-gt .l1-pos-head, .l1-gn .l1-gt .l1-pos-row { grid-template-columns: 34px 1fr 40px 46px 44px; }
    .l1-gt-body { max-height: 320px; overflow-y: auto; scrollbar-width: thin; scrollbar-color: #FF80E1 #1B1B1A; }
    .l1-gt-body .l1-pos-row:nth-child(odd) { background: #21211F; }
    .l1-gt-body .l1-pos-row:nth-child(even) { background: #262625; }
    .l1-gt-mov { text-align: center; font-weight: 800; font-size: 14px; color: #8FA3AD; }
    .l1-gt-up { color: #2FBF4A; }
    .l1-gt-dn { color: #E5252A; }
    .l1-pos-pct { text-align: center; font-weight: 700; font-size: 15px; color: #C9D3D8; }
    .l1-pos-pct.l1-pct-hi { color: #FF80E1; font-weight: 800; }
    .l1-rk-body { max-height: 380px; overflow-y: auto; scrollbar-width: thin; scrollbar-color: #FF80E1 #1B1B1A; }
    .l1-rk-body .l1-pos-row:nth-child(odd) { background: #21211F; }
    .l1-rk-body .l1-pos-row:nth-child(even) { background: #262625; }
    .l1-rk .l1-pos-row.l1-rk-yo { background: rgba(255,128,225,.16) !important; box-shadow: inset 3px 0 0 #FF80E1; }
    .l1-pos-n.l1-rk-top { color: #FF80E1; font-weight: 800; }
    .l1-rk-nota { padding: 11px 14px 13px; background: #1B1B1A; border-top: 1px solid rgba(255,255,255,.08);
        font: 700 14px/1.25 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif; color: #8FA3AD; }
    .l1-rk-nota b { color: #FF80E1; }
    /* VIDEOS: tercera card, pegada al borde derecho en PC */
    @media (min-width: 1100px) { .l1-dds .l1-dd-vd { margin-left: auto; } }
    .l1-vd-body { max-height: 380px; overflow-y: auto; scrollbar-width: thin; scrollbar-color: #FF80E1 #1B1B1A; }
    .l1-vd-row { display: flex; gap: 12px; align-items: center; padding: 10px 14px; text-decoration: none !important;
        background: #21211F; transition: background .2s; }
    .l1-vd-row:nth-child(even) { background: #262625; }
    .l1-vd-row:hover { background: #2E2E2B; box-shadow: inset 3px 0 0 #FF80E1; }
    .l1-vd-th { position: relative; flex: 0 0 104px; width: 104px; height: 58px; border-radius: 8px; overflow: hidden;
        background: radial-gradient(circle at 20% 0%, rgba(255,128,225,.45), transparent 65%), #1B1B1A;
        border: 1px solid rgba(255,255,255,.08); }
    .l1-vd-th img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; }
    .l1-vd-play { position: absolute; inset: 0; display: grid; place-items: center; }
    .l1-vd-play svg { width: 30px; height: 30px; padding: 6px; box-sizing: border-box; border-radius: 50%;
        background: rgba(255,128,225,.92); fill: #0E0E0E; transition: transform .2s; }
    .l1-vd-row:hover .l1-vd-play svg { transform: scale(1.14); }
    .l1-vd-tx { display: flex; flex-direction: column; gap: 6px; min-width: 0; }
    .l1-vd-tx b { font: 700 16px/1.1 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif; color: #F7F7F6;
        display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
    .l1-vd-sub { display: flex; align-items: center; gap: 8px; }
    .l1-vd-src { font: 800 12px/1 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif; letter-spacing: .5px;
        padding: 3px 7px; border-radius: 999px; background: #FF80E1; color: #0E0E0E; }
    .l1-vd-par { font: 700 14px/1 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif; color: #8FA3AD; }
    .l1-vd-pie { display: flex; gap: 8px; padding: 10px 12px 12px; background: #1B1B1A; border-top: 1px solid rgba(255,255,255,.08); }
    .l1-vd-pie a { flex: 1; text-align: center; padding: 9px 6px; border-radius: 8px; text-decoration: none !important;
        border: 1px solid rgba(255,255,255,.14); color: #E8E6E1 !important;
        font: 700 14px/1 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif; letter-spacing: .4px; transition: border-color .2s, color .2s; }
    .l1-vd-pie a:hover { border-color: #FF80E1; color: #FF80E1 !important; }
    /* PRONÓSTICOS por partido (desplegable): mismo lenguaje que GANADORES */
    .l1-pr-body { max-height: 420px; overflow-y: auto; scrollbar-width: thin; scrollbar-color: #FF80E1 #1B1B1A; }
    .l1-prj > summary { cursor: pointer; list-style: none; }
    .l1-prj > summary::-webkit-details-marker, .l1-pr > summary::-webkit-details-marker { display: none; }
    .l1-prj > summary::after { content: "▾"; color: #8FA3AD; margin-left: 4px; }
    .l1-prj:not([open]) > summary::after { content: "▸"; }
    .l1-prj > summary:hover { background: #222220; }
    .l1-pr-dia { padding: 9px 14px 5px; background: #1B1B1A; color: #A9A7A2;
        font: 700 14px/1 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif; letter-spacing: .3px; }
    .l1-pr { background: #21211F; border-bottom: 1px solid rgba(255,255,255,.05); }
    .l1-pr:nth-of-type(even) { background: #262625; }
    .l1-pr-s { display: grid; grid-template-columns: 1fr auto 1fr 20px; align-items: center; gap: 8px;
        padding: 0 10px 0 12px; height: 44px; cursor: pointer; list-style: none; box-sizing: border-box; }
    .l1-pr-s:hover { background: #2E2E2B; box-shadow: inset 3px 0 0 #FF80E1; }
    .l1-pr[open] > .l1-pr-s { background: #2E2E2B; box-shadow: inset 3px 0 0 #FF80E1; }
    .l1-pr-eq { display: flex; align-items: center; gap: 7px; min-width: 0; white-space: nowrap;
        font: 700 16px/1 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif; color: #F7F7F6; }
    .l1-pr-eq.l { justify-content: flex-end; text-align: right; }
    .l1-pr-mid { min-width: 52px; text-align: center; font: 800 19px/1 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif;
        color: #FF80E1; letter-spacing: -.3px; white-space: nowrap; }
    .l1-pr-mid.jug { color: #fff; }
    .l1-pr-mid i { font-style: normal; color: #FF80E1; margin: 0 2px; }
    .l1-pr-st { display: flex; justify-content: center; color: #8FA3AD; }
    .l1-pr-c { padding: 6px 14px 14px; background: #1B1B1A; border-top: 1px solid rgba(255,255,255,.06); }
    .l1-pr-q { padding: 8px 0 6px; text-align: center; color: #8FA3AD;
        font: 800 13px/1 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif; letter-spacing: 1px; }
    .l1-pr-op { margin: 0 0 9px; }
    .l1-pr-oh { display: flex; align-items: center; gap: 8px; font-family: 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif; }
    .l1-pr-sg { flex: 0 0 24px; height: 24px; display: grid; place-items: center; border-radius: 7px; font-weight: 800; font-size: 15px; color: #0E0E0E; }
    .l1-pr-op.o1 .l1-pr-sg { background: #2FBF4A; } .l1-pr-op.oX .l1-pr-sg { background: #C9D3D8; } .l1-pr-op.o2 .l1-pr-sg { background: #FF80E1; }
    .l1-pr-lb { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 700; font-size: 16px; color: #F7F7F6; }
    .l1-pr-n { font-weight: 800; font-size: 20px; color: #fff; }
    .l1-pr-pc { min-width: 38px; text-align: right; font-weight: 700; font-size: 14px; color: #8FA3AD; }
    .l1-pr-bar { height: 5px; margin: 4px 0 0; border-radius: 3px; background: rgba(255,255,255,.08); overflow: hidden; }
    .l1-pr-bar i { display: block; height: 100%; border-radius: 3px; }
    .l1-pr-op.o1 .l1-pr-bar i { background: #2FBF4A; } .l1-pr-op.oX .l1-pr-bar i { background: #C9D3D8; } .l1-pr-op.o2 .l1-pr-bar i { background: #FF80E1; }
    .l1-pr-chips { display: flex; flex-wrap: wrap; gap: 5px; margin: 7px 0 2px; }
    .l1-pr-chip { display: inline-flex; align-items: center; gap: 6px; padding: 3px 9px; border-radius: 999px;
        background: rgba(255,255,255,.08); border: 1px solid rgba(255,255,255,.14); color: #E8E6E1;
        font: 700 14px/1.1 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif; }
    .l1-pr-chip em { font-style: normal; font-weight: 800; color: #FF80E1; }
    .l1-pr-chip.ok { background: rgba(47,191,74,.16); border-color: rgba(47,191,74,.5); }
    .l1-pr-chip.ko { background: rgba(229,37,42,.14); border-color: rgba(229,37,42,.45); }
    .l1-pr-chip.ok em { color: #2FBF4A; } .l1-pr-chip.ko em { color: #E5252A; }
    .l1-pr-chip.nn { color: #8FA3AD; border-style: dashed; background: transparent; }
    .l1-pr-chip.yo { box-shadow: 0 0 0 1px #FF80E1; }
    .l1-pr-sin { margin: 4px 0 0; color: #8FA3AD; font: 700 14px/1 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif; }
    .l1-pr-sin b { color: #C9D3D8; }
    .l1-pr-lock { display: flex; align-items: center; gap: 8px; margin-top: 12px; padding: 10px 12px; border-radius: 10px;
        border: 1px dashed rgba(255,255,255,.2); color: #A9A7A2; background: rgba(255,255,255,.03);
        font: 700 14px/1.2 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif; }
    .l1-pr-lock .l1-pr-lockico { color: #FF80E1; flex: 0 0 auto; }
    .l1-pr-vacio { padding: 16px 14px; color: #8FA3AD; font: 700 16px/1 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif; }
    @media (max-width: 760px) { .l1-dds .l1-dd { width: 100%; } .l1-dds .l1-pos { max-width: 100%; } }
    </style>
    """,
    unsafe_allow_html=True,
)
st.markdown(
    '<div class="l1-dds">' + _l1_tabla_html() + _l1_ranking_html(st.session_state.jugador_id) + _l1_ganadores_html(st.session_state.jugador_id) + _l1_pronosticos_html(st.session_state.jugador_id, _l1_lang_vista()) + _l1_videos_html() + "</div>",
    unsafe_allow_html=True,
)


_MESES_ES = {
    1: "Enero", 2: "Febrero", 3: "Marzo", 4: "Abril",
    5: "Mayo", 6: "Junio", 7: "Julio", 8: "Agosto",
    9: "Septiembre", 10: "Octubre", 11: "Noviembre", 12: "Diciembre",
}


def _mes_actual_boleta():
    """
    Determina el mes "actual" para mostrarlo en la Boleta Mensual.

    Antes esto se calculaba buscando la Fecha (jornada) del fixture más
    cercana a hoy y fijándose a qué mes estaba asignada esa Fecha en
    `fecha_mes_map` (pestaña "Meses" del admin). El problema: si todavía
    no se habían asignado las Fechas del mes en curso en esa tabla, la
    función devolvía el último mes que SÍ estaba mapeado (ej. "Agosto"
    seguía apareciendo ya estando en Septiembre), porque buscaba la
    fecha_numero más cercana SOLO entre las que ya tenían mes asignado.

    Ahora se toma directamente el mes calendario real de hoy (según la
    hora de Argentina), así el chip de la Boleta siempre muestra el mes
    en curso apenas cambia, sin depender de que el admin haya cargado la
    asignación en `fecha_mes_map`. Esa tabla se sigue usando tal cual para
    el ranking mensual (pestaña "Meses"/página de Ranking); esto solo
    afecta el texto que se muestra acá.

    Devuelve (None, mes) donde `mes` es un string tipo "Septiembre 2026".
    """
    hoy = datetime.now(TZ_ARG).date()
    mes = f"{_MESES_ES[hoy.month]} {hoy.year}"
    return None, mes


if st.session_state._recien_logueado:
    st.session_state._recien_logueado = False
    _cerrar_sidebar_automaticamente()

st.markdown('<div id="facture"></div>', unsafe_allow_html=True)

if not sesion_activa:
    st.stop()


# ══════════════════════════════════════════════════════════════════════════
# DISEÑO LIGUE 1 PARA EL JUGADOR — perfil, hero, fechas, cards de partido y
# carga de pronósticos con el mismo lenguaje visual que el CALENDAR (#1B1B1A,
# rosa #FF80E1, Sofia Sans Extra Condensed). Solo se inyecta con un jugador
# logueado: el admin sigue viendo su panel como siempre.
# ══════════════════════════════════════════════════════════════════════════
_CSS_JUGADOR_L1 = """
<style>
:root { --l1p: #FF80E1; --l1f: 'Sofia Sans Extra Condensed', 'Bebas Neue', sans-serif; }

/* ── Tarjeta de perfil ── */
.pc-card { background: radial-gradient(circle at 0% 0%, rgba(255,128,225,.34), transparent 58%), #1B1B1A;
    border: 1px solid rgba(255,255,255,.08); border-radius: 16px; backdrop-filter: none; -webkit-backdrop-filter: none;
    box-shadow: 0 8px 24px rgba(0,0,0,.35); font-family: var(--l1f); color: #fff; }
.pc-card::before { display: none; }
.pc-avatar { font: 700 2.2rem/1 var(--l1f); color: #0E0E0E; background-color: #FF80E1;
    background-image: linear-gradient(135deg, #FF9BE9 0%, #E86CCB 100%); background-size: cover; background-position: center;
    border: 2px solid rgba(255,128,225,.75); box-shadow: 0 0 0 4px rgba(255,128,225,.14), 0 0 26px rgba(255,128,225,.38); }
.pc-saludo { font: 700 15px/1 var(--l1f); letter-spacing: .6px; color: #A9A7A2; }
.pc-nombre { font: 700 34px/1 var(--l1f); letter-spacing: .3px; color: #fff; }
.pc-user { font: 700 19px/1.1 var(--l1f); color: #FF80E1; }
.pc-tag { font: 700 14px/1 var(--l1f); letter-spacing: .2px; padding: 6px 12px; background: rgba(255,255,255,.08);
    color: #E8E6E1; border: 1px solid rgba(255,255,255,.14); }
.pc-tag.pc-ok { background: rgba(74,222,128,.14); color: #5BE38F; border-color: rgba(74,222,128,.32); }
.pc-tag.pc-warn { background: rgba(255,128,225,.14); color: #FF80E1; border-color: rgba(255,128,225,.4); }
.pc-tag.pc-bad { background: rgba(239,68,68,.14); color: #FF7A7A; border-color: rgba(239,68,68,.3); }
.pc-rank { background: rgba(255,128,225,.10); border: 1px solid rgba(255,128,225,.5); border-radius: 14px; }
.pc-rank-pos { font: 700 38px/1 var(--l1f); color: #FF80E1; }
.pc-rank-sub { font: 700 15px/1.1 var(--l1f); color: #A9A7A2; }
.pc-rank.pc-r1 { background: rgba(255,128,225,.2); border-color: #FF80E1; box-shadow: 0 0 24px rgba(255,128,225,.35); }
.pc-rank.pc-r2 { background: rgba(255,255,255,.08); border-color: rgba(255,255,255,.35); }
.pc-rank.pc-r2 .pc-rank-pos { color: #fff; }
.pc-rank.pc-r3 { background: rgba(255,170,110,.10); border-color: rgba(255,170,110,.45); }
.pc-rank.pc-r3 .pc-rank-pos { color: #FFB27A; }
.pc-rank.pc-rank-off { background: rgba(255,255,255,.05); border-color: rgba(255,255,255,.14); }
.pc-stat { background: #262625; border: 1px solid rgba(255,255,255,.06); border-radius: 10px; }
.pc-stat-val { font: 700 30px/1 var(--l1f); color: #fff; }
.pc-stat-lab { font: 700 14px/1.1 var(--l1f); color: #A9A7A2; }
.pc-stat.pc-gold { background: rgba(255,128,225,.10); border-color: rgba(255,128,225,.45); }
.pc-stat.pc-gold .pc-stat-val { color: #FF80E1; }
.pc-sec { font: 700 15px/1 var(--l1f); color: #A9A7A2; letter-spacing: .4px; }
.pc-mes { background: linear-gradient(90deg, rgba(255,128,225,.22), rgba(255,128,225,.03)); border: 1px solid rgba(255,128,225,.35); border-radius: 12px; }
.pc-mes-nombre { font: 700 19px/1 var(--l1f); letter-spacing: .4px; color: #FF80E1; }
.pc-mes-nota { font: 700 15px/1 var(--l1f); color: #A9A7A2; }
.pc-zona { --zc: #FF80E1 !important; background: #262625; border: 1px solid rgba(255,255,255,.08); border-left: 3px solid #FF80E1; border-radius: 12px; }
.pc-zona-nombre { font: 700 19px/1 var(--l1f); color: #FF80E1; letter-spacing: .4px; }
.pc-zona-res { font: 700 15px/1 var(--l1f); color: #A9A7A2; }
.pc-zona-res b { color: #fff; }
.pc-bar > span { background: #FF80E1; }
.pc-fchip { font: 700 14px/1 var(--l1f); background: rgba(255,128,225,.12); color: #FF80E1; border-color: rgba(255,128,225,.3); }
.pc-fchip.pc-f-full { background: rgba(74,222,128,.14); color: #5BE38F; border-color: rgba(74,222,128,.3); }
.pc-fchip.pc-f-zero { background: rgba(239,68,68,.14); color: #FF7A7A; border-color: rgba(239,68,68,.28); }
.pc-vacio { font: 700 15px/1 var(--l1f); color: #8A8A88; }
[class*="st-key-fotoup_"] button { background-color: #FF80E1 !important; border: 3px solid #1B1B1A !important;
    background-image: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%230E0E0E' stroke-width='2.6' stroke-linecap='round' stroke-linejoin='round'><path d='M12 16V4M7 9l5-5 5 5M4 20h16'/></svg>") !important; }
[class*="st-key-fotoup_"] button:hover { background-color: #FFA3EB !important; }
[class*="st-key-fotodel_"] button { background: #1B1B1A !important; border: 1px solid rgba(255,128,225,.55) !important; }
[class*="st-key-fotodel_"] button p { color: #FF80E1 !important; }

/* ── Acordeones (Alias/CBU y cada Fecha): finos, con marca rosa ── */
[data-testid="stExpander"] { background: #1B1B1A !important; border: 1px solid rgba(255,255,255,.07) !important;
    border-radius: 12px !important; overflow: hidden; margin: 0 0 10px 0; transition: border-color .2s; }
[data-testid="stExpander"]:hover, [data-testid="stExpander"]:has(details[open]) { border-color: rgba(255,128,225,.4) !important; }
[data-testid="stExpander"] details { border: 0 !important; background: transparent !important; }
[data-testid="stExpander"] summary { background: transparent; padding: 9px 14px; min-height: 0; transition: background .2s; }
[data-testid="stExpander"] summary:hover { background: rgba(255,255,255,.03); }
[data-testid="stExpander"] summary [data-testid="stMarkdownContainer"] p {
    font: 500 17px/1.2 var(--l1f) !important; letter-spacing: .2px; color: #E8E6E1 !important; margin: 0; }
[data-testid="stExpander"] summary [data-testid="stMarkdownContainer"] p::before {
    content: ""; display: inline-block; width: 4px; height: 11px; background: #FF80E1;
    transform: skewX(-18deg); margin-right: 10px; vertical-align: -1px; }
/* los íconos de Streamlit (flecha) conservan SU tipografía de íconos */
[data-testid="stExpander"] summary [data-testid="stIconMaterial"],
[data-testid="stExpander"] summary svg { font-family: "Material Symbols Rounded", "Material Icons" !important;
    color: #FF80E1 !important; font-size: 22px; letter-spacing: normal; font-weight: 400; }
[data-testid="stExpander"] summary [data-testid="stMarkdownContainer"] [data-testid="stIconMaterial"] {
    font-size: 20px; vertical-align: -4px; margin: 0 2px; }
[data-testid="stExpanderDetails"] { padding: 6px 12px 2px; }
[data-testid="stExpander"] [data-testid="stCaptionContainer"] { font-family: var(--l1f); font-size: 16px; font-weight: 600; color: #A9A7A2; }
[data-testid="stForm"] { border: 1px solid rgba(255,255,255,.07); border-radius: 12px; background: transparent; }

/* ── Cada partido = una card (igual que las del CALENDAR) ── */
[class*="st-key-mcard_"] { background: #1B1B1A; border: 1px solid rgba(255,255,255,.08); border-radius: 14px;
    overflow: hidden; margin: 0 0 12px 0; padding: 0; gap: 8px !important; color: #fff;
    font-family: var(--l1f); transition: border-color .25s, box-shadow .25s; }
[class*="st-key-mcard_"]:hover { border-color: rgba(255,128,225,.65);
    box-shadow: 0 10px 26px rgba(0,0,0,.45), 0 0 16px rgba(255,128,225,.16); }
[class*="st-key-mcard_"] > * { min-width: 0; }
[class*="st-key-mcard_"] > *:first-child { margin-bottom: 0 !important; }
[class*="st-key-mcard_"] > *:not(:first-child) { margin-left: 14px; margin-right: 14px; width: calc(100% - 28px) !important;
    box-sizing: border-box; max-width: calc(100% - 28px); }
[class*="st-key-mcard_"] > *:nth-child(2) { margin-top: 14px !important; }
[class*="st-key-mcard_"] [data-testid="stHorizontalBlock"] { align-items: center; }
[class*="st-key-mcard_"] [data-testid="stMarkdownContainer"] p { margin: 0; }
.badge-sin { line-height: 1; }
.badge-sin [class^="badge-"] { margin: 0 0 0 4px; padding: 3px 9px; }
[class*="st-key-mcard_"] > *:last-child { margin-bottom: 14px; }
[class*="st-key-mcard_"] .pm { margin: 0; }
[class*="st-key-mcard_"] .cal-top { font-size: 15px; }
[class*="st-key-mcard_"] .cal-eq { font-family: var(--l1f); }
[class*="st-key-mcard_"] .cal-eq b { overflow-wrap: anywhere; }
[class*="st-key-mcard_"] .cal-eq.perd b { opacity: .55; }
[class*="st-key-mcard_"] .cal-eq .forma-dots { margin-top: 2px; }
[class*="st-key-mcard_"] .cal-eq .l1-crest { transition: transform .3s, filter .3s; }
[class*="st-key-mcard_"]:hover .cal-eq .l1-crest { transform: scale(1.12);
    filter: drop-shadow(0 0 16px rgba(255,128,225,.7)) drop-shadow(0 6px 10px rgba(0,0,0,.55)); }
[class*="st-key-mcard_"] .cal-pie { border-top: 1px solid rgba(255,255,255,.08); border-bottom: 0; }

/* Local / Empate / Visitante */
[data-testid="stHorizontalBlock"]:has([class*="st-key-pick_"]) { flex-wrap: nowrap !important; gap: 8px !important; }
[data-testid="stHorizontalBlock"]:has([class*="st-key-pick_"]) > [data-testid="stColumn"] { min-width: 0 !important; flex: 1 1 0 !important; width: auto !important; }
[class*="st-key-pick_"] button { min-height: 44px; width: 100%; border-radius: 10px; padding: 6px 8px;
    background: #262625; border: 1px solid rgba(255,255,255,.12); box-shadow: none; color: #C9C7C2;
    transition: border-color .2s, background .2s, color .2s, box-shadow .2s; }
[class*="st-key-pick_"] button p { font: 600 16px/1.05 var(--l1f) !important; text-transform: uppercase; letter-spacing: .4px;
    margin: 0; white-space: normal; word-break: break-word; color: inherit !important; text-align: center; }
[class*="st-key-pick_"] button:hover { background: #2E2E2B; border-color: #FF80E1; color: #FF80E1; transform: none; }
[class*="st-key-pick_"] button[kind="primary"], [class*="st-key-pick_"] button[data-testid="stBaseButton-primary"] {
    background: #FF80E1 !important; border-color: #FF80E1 !important; color: #0E0E0E !important;
    box-shadow: 0 0 14px rgba(255,128,225,.35); transform: none; animation: none; text-shadow: none; }
[class*="st-key-pick_"] button[kind="primary"] p, [class*="st-key-pick_"] button[data-testid="stBaseButton-primary"] p { color: #0E0E0E !important; font-weight: 700 !important; }

/* Marcador exacto */
[class*="st-key-mcard_"] [data-testid="stWidgetLabel"] p, [class*="st-key-mcard_"] [data-testid="stCaptionContainer"] {
    font: 700 15px/1.1 var(--l1f) !important; color: #A9A7A2 !important; letter-spacing: .3px; }
[class*="st-key-mcard_"] [data-baseweb="input"], [class*="st-key-mcard_"] [data-baseweb="base-input"] {
    background: #262625 !important; border-radius: 10px !important; border-color: rgba(255,255,255,.12) !important; }
[class*="st-key-mcard_"] [data-baseweb="input"]:focus-within { border-color: #FF80E1 !important; box-shadow: 0 0 0 1px #FF80E1; }
[class*="st-key-mcard_"] input { font: 700 21px/1 var(--l1f) !important; color: #fff !important; text-align: center; }
[class*="st-key-mcard_"] [data-testid="stNumberInputStepUp"], [class*="st-key-mcard_"] [data-testid="stNumberInputStepDown"] {
    background: #2E2E2B !important; color: #FF80E1 !important; }
[class*="st-key-activar_"] button, [class*="st-key-resetear_"] button { min-height: 40px; border-radius: 10px;
    background: #262625; border: 1px solid rgba(255,255,255,.12); color: #E8E6E1; box-shadow: none; }
[class*="st-key-activar_"] button p, [class*="st-key-resetear_"] button p { font: 600 17px/1 var(--l1f) !important; letter-spacing: .3px; margin: 0; color: inherit !important; }
[class*="st-key-activar_"] button:hover, [class*="st-key-resetear_"] button:hover:not(:disabled) { border-color: #FF80E1; color: #FF80E1; background: #2E2E2B; }
[class*="st-key-resetear_"] button:disabled { opacity: .4; }

/* Badges y avisos */
.badge-1, .badge-x, .badge-2, .badge-ok, .badge-pts, .badge-sin, .badge-admin {
    display: inline-flex; align-items: center; gap: 4px; font: 600 14px/1 var(--l1f); letter-spacing: .3px;
    padding: 5px 11px; border-radius: 999px; margin: 2px 4px 2px 0; }
.badge-1 { background: rgba(255,128,225,.16); color: #FF80E1; border: 1px solid rgba(255,128,225,.4); }
.badge-x { background: rgba(255,255,255,.09); color: #E8E6E1; border: 1px solid rgba(255,255,255,.18); }
.badge-2 { background: rgba(77,155,255,.15); color: #6DB0FF; border: 1px solid rgba(77,155,255,.4); }
.badge-ok { background: rgba(74,222,128,.14); color: #5BE38F; border: 1px solid rgba(74,222,128,.3); }
.badge-pts { background: #FF80E1; color: #0E0E0E; font-weight: 800; margin-left: 0; }
.badge-sin { background: rgba(255,255,255,.07); color: #C9C7C2; border: 1px solid rgba(255,255,255,.12); }
.badge-admin { background: rgba(239,68,68,.14); color: #FF7A7A; border: 1px solid rgba(239,68,68,.3); }
[data-testid="stCaptionContainer"] { font-family: var(--l1f); font-weight: 700; font-size: 15px; }

/* Celular */
@media (max-width: 640px) {
    .pc-nombre { font-size: 32px; }
    .pc-stat-val { font-size: 30px; }
    [class*="st-key-pick_"] button p { font-size: 15px !important; }
    [class*="st-key-mcard_"] .cal-body { padding: 16px 8px 12px; }
    [class*="st-key-mcard_"] .cal-score { font-size: 36px; }
    [class*="st-key-mcard_"] .cal-score.hora { font-size: 26px; }
}
</style>
"""

# ══════════════════════════════════════════════════════════════════════════
# TARJETA DE PERFIL — nombre de usuario + Alias/CBU para poder cobrar el
# premio si gana. Solo se muestra a jugadores (no al admin, que no cobra
# premio). El admin puede ver/editar el Alias/CBU de cada uno desde la
# pestaña "Jugadores" para transferirle el premio a quien gane.
# ══════════════════════════════════════════════════════════════════════════
if st.session_state.jugador_id and not st.session_state.es_admin:
    st.markdown(_CSS_JUGADOR_L1, unsafe_allow_html=True)
    _foto_ok = True
    try:
        _perfil_db = (
            sb.table("jugadores")
            .select("nombre, username, alias_cbu, pagado, foto_base64")
            .eq("id", st.session_state.jugador_id)
            .execute()
            .data
        )
    except Exception:
        # Todavía no existe la columna foto_base64 (ver docstring): la tarjeta
        # sigue funcionando con iniciales y se oculta la carga de foto.
        _foto_ok = False
        _perfil_db = (
            sb.table("jugadores")
            .select("nombre, username, alias_cbu, pagado")
            .eq("id", st.session_state.jugador_id)
            .execute()
            .data
        )
    _perfil = _perfil_db[0] if _perfil_db else {}
    _alias_actual = (_perfil.get("alias_cbu") or "").strip()
    _foto_perfil = (_perfil.get("foto_base64") or "").strip() if _foto_ok else ""

    if _alias_actual:
        _chip_alias_html = '<div class="tp-premio-chip tp-premio-ok">✅ Alias/CBU cargado</div>'
    else:
        _chip_alias_html = '<div class="tp-premio-chip tp-premio-pendiente">⚠️ Falta cargar Alias/CBU</div>'

    # ── Boleta Mensual: mes actual (mismo origen que el ranking mensual) ──
    # El estado PAGA/PENDIENTE se toma del mismo campo `pagado` que ya usa
    # el resto de la app para la inscripción — no hay un pago "por mes"
    # aparte, es la misma boleta paga la que habilita todos los meses.
    _fn_mes_actual, _mes_actual = _mes_actual_boleta()
    _chip_mes_html = ""
    if _mes_actual:
        _mensual_pagada = bool(_perfil.get("pagado"))
        _clase_mes = "tp-premio-ok" if _mensual_pagada else "tp-premio-pendiente"
        _icono_mes = "✅" if _mensual_pagada else "⏳"
        _estado_mes = "PAGA" if _mensual_pagada else "PENDIENTE"
        _chip_mes_html = (
            f'<div class="tp-premio-chip {_clase_mes}">{_icono_mes} '
            f'Boleta {_mes_actual.upper()} · {_estado_mes}</div>'
        )

    _mes_lbl_perfil = _mes_actual_boleta()[1]
    try:
        _rk_perfil = _ranking_mes(_mes_lbl_perfil)
    except Exception:
        _rk_perfil = {
            "stats": {}, "posicion": {}, "total": 0, "lider_puntos": 0,
            "mes": _mes_lbl_perfil, "sin_fechas": True,
        }

    # Resumen de aciertos por fecha (igual que la card
    # del admin). Si algo falla, la card se muestra igual, sin el resumen.
    try:
        _zonas_html_perfil_seguro = _zonas_html_perfil(st.session_state.jugador_id, _mes_lbl_perfil)
    except Exception:
        _zonas_html_perfil_seguro = ""

    # El contenedor con key permite posicionar el ícono de subir foto justo
    # al lado del círculo del avatar (ver CSS "st-key-cardbox_/fotoup_/fotodel_").
    with st.container(key="cardbox_perfil"):
        st.markdown(
            _card_participante_html(
                nombre=_perfil.get("nombre", st.session_state.jugador_nombre),
                username=_perfil.get("username", ""),
                foto=_foto_perfil,
                rk=_rk_perfil,
                jid=st.session_state.jugador_id,
                saludo="Sesión iniciada",
                tags_html=_chip_alias_html + _chip_mes_html,
                zonas_html=_zonas_html_perfil_seguro,
            ),
            unsafe_allow_html=True,
        )
        if _foto_ok:
            # El contador renueva la key del uploader después de guardar para
            # que el próximo rerun no vuelva a procesar el mismo archivo.
            _ctr_key = "foto_perfil_ctr"
            _ctr = st.session_state.get(_ctr_key, 0)
            _archivo_foto = st.file_uploader(
                "Cambiar mi foto",
                type=["png", "jpg", "jpeg"],
                key=f"fotoup_perfil_{_ctr}",
                label_visibility="collapsed",
            )
            if _archivo_foto is not None:
                try:
                    if _guardar_foto_jugador(st.session_state.jugador_id, _procesar_foto_subida(_archivo_foto)):
                        st.session_state[_ctr_key] = _ctr + 1
                        st.toast("Foto actualizada.", icon="📷")
                        st.rerun()
                    else:
                        st.error("No se pudo guardar la foto. Probá de nuevo o avisale al admin.")
                except Exception as e:
                    st.error(f"No pudimos procesar esa imagen: {e}")
            if _foto_perfil and st.button("✕", key="fotodel_perfil", help="Quitar mi foto"):
                if _guardar_foto_jugador(st.session_state.jugador_id, None):
                    st.toast("Foto eliminada.", icon="🗑️")
                    st.rerun()
                else:
                    st.error("No se pudo quitar la foto. Probá de nuevo.")

    with st.expander(
        "💸 Alias / CBU para cobrar el premio" if not _alias_actual
        else "💸 Alias / CBU para cobrar el premio (ya cargado, tocá para editar)",
        expanded=not _alias_actual,
    ):
        st.caption(
            "Cargá tu Alias o CBU de Mercado Pago / banco. Es lo que el admin va "
            "a usar para transferirte el premio si ganás, así que revisalo bien "
            "antes de guardar."
        )
        with st.form("form_alias_cbu"):
            _alias_input = st.text_input(
                "Alias o CBU", value=_alias_actual, placeholder="Ej: juan.perez.mp",
                key="input_alias_cbu",
            )
            _guardar_alias = st.form_submit_button("💾 Guardar Alias/CBU", use_container_width=True)
            if _guardar_alias:
                if not _alias_input.strip():
                    st.warning("Escribí un Alias o CBU antes de guardar.")
                else:
                    sb.table("jugadores").update(
                        {"alias_cbu": _alias_input.strip()}
                    ).eq("id", st.session_state.jugador_id).execute()
                    st.toast("Alias/CBU guardado.", icon="💾")
                    st.rerun()

# ══════════════════════════════════════════════════════════════════════════
# GATEO POR PAGO Y POR ESTADO — un jugador (no-admin) solo entra si pagó.
# Si además está pausado ("activo" = False) por el admin:
#   - si YA pagó, lo dejamos entrar igual a cargar/editar su boleta y sus
#     pronósticos con normalidad (solo avisamos que no cuenta para el
#     ranking ni para el pozo mientras dure la pausa);
#   - si NO pagó, no entra (igual que cualquier jugador sin pago).
# El "no contar para ranking/pozo" ya lo maneja el resto del sistema
# filtrando por la columna "activo" (Ranking, Resultados, pozo del admin).
# ══════════════════════════════════════════════════════════════════════════
if st.session_state.jugador_id and not st.session_state.es_admin:
    _jdb = (
        sb.table("jugadores")
        .select("pagado, activo")
        .eq("id", st.session_state.jugador_id)
        .execute()
        .data
    )
    _pagado = bool(_jdb and _jdb[0].get("pagado"))
    _activo = bool(_jdb and _jdb[0].get("activo", True))

    if not _activo:
        if _pagado:
            st.info(
                "⏸️ Tu participación está pausada por el administrador: no vas "
                "a aparecer en el ranking ni contar para el pozo mientras dure "
                "la pausa, pero podés seguir cargando/editando tu boleta con "
                "normalidad."
            )
        else:
            st.warning(
                "⏸️ Tu participación está pausada por el administrador para esta "
                "instancia del Prode. Si creés que es un error, consultale al admin."
            )
            st.stop()

    if not _pagado:
        st.warning(
            "⚠️ Tu inscripción todavía no está confirmada. "
            "El organizador te va a habilitar apenas registre tu pago. "
            "Cuando estés habilitado vas a poder cargar tu boleta y participar."
        )
        st.stop()


# ══════════════════════════════════════════════════════════════════════════
# DATOS COMPARTIDOS
# ══════════════════════════════════════════════════════════════════════════
@st.cache_data(ttl=30)
def cargar_partidos():
    return sb.table("partidos").select("*").execute().data


@st.cache_data(ttl=15)
def cargar_todos_los_puntos():
    """
    Trae jugador_id, partido_id y puntos de TODOS los pronósticos en una sola
    consulta. Se usa para calcular el ranking y el resumen de aciertos por
    fecha de cada jugador en su card del panel admin, sin tener que hacer
    una consulta a Supabase por cada jugador (eso sería lento con muchos
    participantes). Se invalida junto con el resto de `st.cache_data` cada
    vez que se cargan/resetean resultados.
    """
    # Paginado: una consulta simple se corta en ~1000 filas y el ranking quedaría incompleto.
    return _traer_todo("pronosticos", "jugador_id, partido_id, puntos")


def cargar_pronosticos_de(j_id):
    res = (
        sb.table("pronosticos")
        .select("id, partido_id, signo_pred, goles_local_pred, goles_visitante_pred, puntos, sin_marcador")
        .eq("jugador_id", j_id)
        .execute()
    )
    return {row["partido_id"]: row for row in (res.data or [])}


def _pron_cache_key(j_id):
    return f"_pron_cache_{j_id}"


def _invalidar_cache_pron(j_id=None):
    """
    Invalida el caché en memoria (session_state) de pronósticos.
    Si se pasa `j_id`, borra solo el caché de ese jugador. Si no, borra el
    caché de TODOS los jugadores (para acciones masivas tipo "reset total"
    o cuando se cargan resultados y cambian los puntos de todo el mundo).
    """
    if j_id is not None:
        st.session_state.pop(_pron_cache_key(j_id), None)
    else:
        for k in list(st.session_state.keys()):
            if k.startswith("_pron_cache_"):
                del st.session_state[k]


def _invalidar_cache_resultados(incluir_puntos: bool = True):
    """
    Invalida SOLO lo que realmente cambia al cargar/resetear un resultado o
    editar el horario de un partido: la lista de partidos (`cargar_partidos`)
    y, si corresponde, el resumen de puntos (`cargar_todos_los_puntos` +
    el caché de boletas por jugador en session_state).

    Antes de esto, cada una de estas acciones llamaba a `st.cache_data.clear()`
    a secas — eso no limpia solo lo de esta página: borra de un saque el
    caché de TODA la app (ranking, dashboard, escudos, etc.), obligando a que
    la próxima vez que cualquier página pida cualquier dato tenga que
    recalcularlo/refetchearlo de cero, de forma sincrónica. Con muchos
    partidos y jugadores eso es justamente lo que se sentía como "se cuelga,
    piensa y piensa". Invalidando puntual, el resto de la app sigue sirviendo
    desde su propio caché y se refresca solo, dentro de su propio `ttl`
    (30s para partidos, 15s para puntos) — no hace falta forzarlo desde acá.
    """
    cargar_partidos.clear()
    if incluir_puntos:
        cargar_todos_los_puntos.clear()
        _invalidar_cache_pron()


def agrupar_por_zona_fecha(partidos):
    """Agrupa {zona: {fecha: [partidos]}}. En la Ligue 1 hay una sola zona:
    si `zona` viene vacía en la base, se usa ZONA_UNICA."""
    por_zona = {}
    for p in partidos:
        por_zona.setdefault(p.get("zona") or ZONA_UNICA, {}).setdefault(p["fecha_numero"], []).append(p)
    zonas_orden = sorted(por_zona.keys(), key=str)
    return por_zona, zonas_orden


def etiqueta_zona(z):
    return str(z)


def _tabs_de_zona(zonas_orden, **kwargs):
    """Pestañas por zona. Con una sola zona (Ligue 1) no se dibujan pestañas:
    se devuelve un contexto vacío para que el resto del código no cambie."""
    if len(zonas_orden) <= 1:
        return [nullcontext() for _ in zonas_orden]
    return st.tabs([etiqueta_zona(z) for z in zonas_orden], **kwargs)


_COLOR_FORMA = {"V": "#22c55e", "E": "#9ca3af", "D": "#ef4444"}  # verde / gris / rojo


def calcular_forma_reciente(partidos):
    """
    Para cada equipo, calcula el resultado (V/E/D) de sus últimos 5
    partidos YA JUGADOS (con goles cargados), ordenados del más reciente
    al más antiguo. Se usa para pintar los puntitos de racha al lado de
    cada escudo en la boleta, así el jugador tiene una idea rápida de
    cómo viene cada equipo últimamente.
    """
    jugados = [
        p for p in partidos
        if p.get("goles_local") is not None and p.get("goles_visitante") is not None
    ]
    jugados_ordenados = sorted(
        jugados, key=lambda p: (p.get("fecha_partido") or "", p.get("hora") or "")
    )

    forma = {}
    for p in jugados_ordenados:
        gl, gv = p["goles_local"], p["goles_visitante"]
        local, visitante = p["equipo_local"], p["equipo_visitante"]
        if gl > gv:
            res_local, res_visit = "V", "D"
        elif gl < gv:
            res_local, res_visit = "D", "V"
        else:
            res_local, res_visit = "E", "E"
        forma.setdefault(local, []).append(res_local)
        forma.setdefault(visitante, []).append(res_visit)

    # Nos quedamos con los últimos 5 de cada equipo, del más reciente al
    # más antiguo (los agregamos en orden cronológico, así que invertimos).
    return {equipo: list(reversed(resultados[-5:])) for equipo, resultados in forma.items()}


def _puntos_forma_html(equipo, forma_equipos):
    """HTML de los puntitos de racha (verde/gris/rojo) para un equipo."""
    resultados = forma_equipos.get(equipo) or []
    if not resultados:
        return ""
    etiquetas = {"V": "Ganó", "E": "Empató", "D": "Perdió"}
    puntos = "".join(
        f'<span class="forma-punto" style="background:{_COLOR_FORMA.get(r, "#9ca3af")};" '
        f'title="{etiquetas.get(r, r)}"></span>'
        for r in resultados
    )
    return f'<span class="forma-dots">{puntos}</span>'


def _card_partido_jugador_html(p, forma_l, forma_v, cerrado):
    """Cabecera de la card de cada partido en la boleta del jugador: el mismo
    diseño que las cards del CALENDAR (chip de estado, escudos, hora/marcador,
    estadio). Los controles para pronosticar van debajo, dentro de la misma card."""
    e = _html.escape
    local, visitante = p["equipo_local"], p["equipo_visitante"]
    d, h = _l1_hora_local(_parsear_fecha(p.get("fecha_partido")), _parsear_hora(p.get("hora")))
    dia_corto = f"{_L1_DIAS[d.weekday()]} {d.day} {_L1_MESES[d.month - 1][:3]}" if d else "DATE TBC"
    hora_txt = _l1_hora_12(h) if h else "TBC"
    gl, gv = p.get("goles_local"), p.get("goles_visitante")
    jugado = gl is not None and gv is not None
    if jugado:
        chip = f'<span class="cal-chip">{_l1_ico("pito", 14)}FULL TIME</span>'
        centro = f'<div class="cal-score">{e(str(gl))}<i>-</i>{e(str(gv))}</div>'
        try:
            gan = 1 if int(gl) > int(gv) else 2 if int(gv) > int(gl) else 0
        except (TypeError, ValueError):
            gan = 0
    else:
        if cerrado:
            chip = f'<span class="cal-chip pend">{_l1_ico("reloj", 14)}CERRADO</span>'
        else:
            chip = f'<span class="cal-chip pend">{_l1_ico("reloj", 14)}{_l1_etiqueta_horario(True)}</span>'
        centro = f'<div class="cal-score hora">{e(hora_txt)}</div>'
        gan = 0
    perd_l = " perd" if gan == 2 else ""
    perd_v = " perd" if gan == 1 else ""
    estadio = str(p.get("estadio") or "").strip() or _L1_ESTADIOS.get(_l1_slug(local) or "", "")
    pie = f'{_l1_ico("estadio", 18)}{e(estadio) if estadio else "Estadio a confirmar"}'

    def _corto(n):
        return _L1_CORTO.get(_l1_slug(n) or "", str(n))

    return (
        '<div class="pm">'
        f'<div class="cal-top">{chip}<span>{e(dia_corto)}</span></div>'
        '<div class="cal-body">'
        f'<div class="cal-eq{perd_l}">{_escudo_html(local, 64)}<b>{e(_corto(local))}</b>{forma_l}</div>'
        f'{centro}'
        f'<div class="cal-eq{perd_v}">{_escudo_html(visitante, 64)}<b>{e(_corto(visitante))}</b>{forma_v}</div>'
        "</div>"
        f'<div class="cal-pie">{pie}</div>'
        "</div>"
    )


try:
    partidos_db = cargar_partidos()
except Exception as e:
    st.error(f"No se pudieron cargar los partidos: {e}")
    st.stop()

if not partidos_db:
    st.info("Todavía no hay partidos cargados.")
    st.stop()

# Racha de los últimos 5 partidos de cada equipo (para los puntitos de
# color al lado de cada escudo). Se recalcula en cada corrida del script
# a partir de `partidos_db` (que ya tiene su propio caché de 30s), así que
# siempre está en línea con los resultados que se ven en la boleta.
forma_equipos_reciente = calcular_forma_reciente(partidos_db)


# ══════════════════════════════════════════════════════════════════════════
# RENDER DE BOLETA CON 1 / X / 2
# ══════════════════════════════════════════════════════════════════════════
def mostrar_boleta(jugador_objetivo_id, jugador_objetivo_nombre, editable: bool, key_ns: str):
    _mostrar_boleta_fragment(jugador_objetivo_id, jugador_objetivo_nombre, editable, key_ns)


@st.fragment(run_every=20)
def _mostrar_boleta_fragment(jugador_objetivo_id, jugador_objetivo_nombre, editable: bool, key_ns: str):
    """
    Todo el cuerpo de la boleta corre como un @st.fragment: al elegir un
    1/X/2, tocar los goles, resetear un pronóstico, etc., Streamlit vuelve a
    ejecutar SOLO esta parte de la página (no repite la carga de partidos,
    el CSS, la conexión a la base, el sidebar, ni las otras pestañas), así
    que cada acción del jugador se siente instantánea en vez de recargar
    todo de nuevo cada vez.

    `run_every=20`: además, este fragmento se vuelve a evaluar solo, cada
    20 segundos, para que el bloqueo de un partido por horario se refleje
    en pantalla sin que el jugador tenga que hacer nada — pero a diferencia
    del mecanismo viejo (que recargaba la página ENTERA con un
    time.sleep()+st.rerun() bloqueante), esto lo maneja Streamlit de forma
    liviana y no bloqueante, sin el "se pone lento y hay que apretar STOP"
    que generaba la recarga completa de antes. Ya no es la única barrera de
    seguridad (eso ahora se valida siempre en el momento de guardar, más
    abajo), así que si por lo que sea tarda un toque en reflejarse en
    pantalla no hay ningún riesgo: no se puede guardar nada fuera de horario
    de todas formas.
    """
    por_zona, zonas_orden = agrupar_por_zona_fecha(partidos_db)

    # Caché en memoria de los pronósticos de este jugador: se consulta la
    # base UNA sola vez por sesión y de ahí en más se actualiza en el momento
    # (in-place) cada vez que se guarda/borra un pronóstico, en vez de volver
    # a pedirle todo a la base en cada click. Esto es lo que hace que cargar
    # o cambiar un pronóstico se sienta instantáneo y no dependa de esperar
    # una consulta más a la base cada vez.
    _pk = _pron_cache_key(jugador_objetivo_id)
    if _pk not in st.session_state:
        st.session_state[_pk] = cargar_pronosticos_de(jugador_objetivo_id)
    pron = st.session_state[_pk]

    def _calcular_signo(gl, gv):
        if gl is None or gv is None:
            return None
        if gl > gv:
            return "1"
        if gl == gv:
            return "X"
        return "2"

    def _marcar_interactuado(key):
        """Callback de on_change: marca que el jugador tocó los inputs de
        goles a mano, para que la caja 1X2 correspondiente empiece a
        reflejar la selección (antes de esto, un partido sin pronosticar
        no debe mostrar ninguna caja marcada)."""
        st.session_state[key] = True

    def guardar_pronostico(partido_id, gl_pred, gv_pred, sin_marcador=False):
        """
        Guarda el pronóstico de marcador exacto (goles local/visitante).
        El signo (1/X/2) se deriva automáticamente del marcador.
        Sistema de puntaje:
          - 1 punto si acierta el signo (Local / Empate / Visitante)
          - 3 puntos en total si acierta el resultado exacto

        `sin_marcador=True` indica que el jugador eligió el signo (Local /
        Empate / Visitante) sin cargar un marcador exacto a mano: igual se
        guarda un marcador interno (necesario porque la base no admite nulos
        ahí), pero se deja registrado para que la boleta siga mostrando "–"
        en los goles la próxima vez que se abra, en vez de esos números.
        """
        try:
            # Obtener resultado real del partido para calcular puntos al instante
            partido_data = next((p for p in partidos_db if p["id"] == partido_id), {})

            # ══════════════════════════════════════════════════════════════
            # BLINDAJE DE SEGURIDAD — chequeo de cierre EN EL SERVIDOR, en el
            # momento exacto de guardar (no solo visual en la pantalla).
            #
            # Antes, el cierre de un pronóstico dependía de que la página se
            # hubiera refrescado sola a tiempo (auto-refresh). Eso es solo
            # una comodidad visual y NO es confiable al 100%: si alguien
            # deja la boleta abierta desde antes (pestaña en segundo plano,
            # el navegador frena los timers, se cae la conexión un segundo,
            # etc.), la pantalla podía seguir mostrando los botones editables
            # aunque el partido ya hubiera arrancado — y ahí sí alguien
            # podría intentar hacer trampa cargando el resultado ya sabido.
            #
            # Este chequeo re-calcula la hora ACTUAL (no la de cuando se
            # dibujó la pantalla) cada vez que se intenta guardar, así que
            # es imposible guardar un pronóstico después del cierre, más
            # allá de lo que muestre la pantalla en ese momento. El admin
            # (con "Permitir editar esta boleta como admin" activado) sigue
            # pudiendo corregir boletas manualmente incluso después del
            # cierre, a propósito.
            # ══════════════════════════════════════════════════════════════
            ya_jugado_chk = (
                partido_data.get("goles_local") is not None
                and partido_data.get("goles_visitante") is not None
            )
            if (
                not st.session_state.es_admin
                and not ya_jugado_chk
                and _pronostico_cerrado(partido_data)
            ):
                st.error(
                    "🔒 Este partido ya arrancó (o está a punto de arrancar) y el "
                    "plazo para pronosticarlo se cerró. No se guardó el cambio."
                )
                return False

            signo = _calcular_signo(gl_pred, gv_pred)
            gl_real = partido_data.get("goles_local")
            gv_real = partido_data.get("goles_visitante")
            signo_real = _calcular_signo(gl_real, gv_real)

            if signo_real is None:
                pts = None  # partido todavía no jugado
            elif sin_marcador:
                # El jugador solo eligió el signo (Local/Empate/Visitante)
                # sin cargar un marcador exacto a mano. El marcador que se
                # guarda en este caso es un placeholder interno (1-0, 0-0,
                # 0-1), así que NUNCA debe dar los 3 puntos aunque ese
                # placeholder coincida por casualidad con el resultado real:
                # como máximo se acredita 1 punto por acertar el signo.
                pts = 1 if signo == signo_real else 0
            elif gl_pred == gl_real and gv_pred == gv_real:
                pts = 3
            elif signo == signo_real:
                pts = 1
            else:
                pts = 0

            existente = pron.get(partido_id)
            payload = {
                "signo_pred": signo,
                "goles_local_pred": gl_pred,
                "goles_visitante_pred": gv_pred,
                "sin_marcador": sin_marcador,
            }
            if pts is not None:
                payload["puntos"] = pts

            if existente:
                resp = sb.table("pronosticos").update(payload).eq("id", existente["id"]).execute()
                if not (resp.data or []):
                    st.error(
                        "⚠️ No se guardó (0 filas afectadas). Probablemente RLS está "
                        "bloqueando el UPDATE en 'pronosticos' para la key usada."
                    )
                    return False
                fila_id = resp.data[0].get("id", existente["id"])
            else:
                resp = sb.table("pronosticos").insert({
                    "jugador_id": jugador_objetivo_id,
                    "partido_id": partido_id,
                    **payload,
                }).execute()
                if not (resp.data or []):
                    st.error(
                        "⚠️ No se guardó (0 filas insertadas). Probablemente RLS está "
                        "bloqueando el INSERT en 'pronosticos' para la key usada."
                    )
                    return False
                fila_id = resp.data[0].get("id")

            # Actualizamos el caché en memoria al instante (en vez de tener
            # que volver a consultar la base para reflejar este guardado).
            pron[partido_id] = {
                "id": fila_id,
                "partido_id": partido_id,
                "signo_pred": signo,
                "goles_local_pred": gl_pred,
                "goles_visitante_pred": gv_pred,
                "puntos": pts,
                "sin_marcador": sin_marcador,
            }

            st.toast(
                f"Pronóstico guardado: {gl_pred}-{gv_pred} ({_signo_a_texto(signo)})",
                icon="✅",
            )
            return True
        except Exception as e:
            st.error(f"No se pudo guardar: {e}")
            st.exception(e)
            return False

    def _autoguardar_marcador(elegido_key, gl_key, gv_key, partido_id):
        """
        Callback de on_change de los number_input de goles: además de marcar
        la caja 1X2 correspondiente, guarda el pronóstico automáticamente en
        el momento (sin que el jugador tenga que tocar aparte el botón
        "Guardar pronóstico"). Así, tanto si elige una caja 1/X/2 rápida como
        si carga el marcador exacto a mano, queda guardado al instante.
        """
        st.session_state[elegido_key] = True
        gl_val = int(st.session_state.get(gl_key, 0))
        gv_val = int(st.session_state.get(gv_key, 0))
        guardar_pronostico(partido_id, gl_val, gv_val, sin_marcador=False)

    def _elegir_signo(cod, gl_key, gv_key, elegido_key, partido_id, presets):
        """
        Callback de on_click de las cajas 1/X/2: guarda el pronóstico apenas
        se toca la caja, sin depender de un botón aparte. Usar on_click (en
        vez de leer el st.button() con un if) permite que, al vivir dentro
        de la boleta (que corre como @st.fragment), la actualización se
        confine a esa boleta en vez de recargar toda la página.
        """
        gl_preset, gv_preset = presets[cod]
        st.session_state[gl_key] = gl_preset
        st.session_state[gv_key] = gv_preset
        st.session_state[elegido_key] = True
        guardar_pronostico(partido_id, gl_preset, gv_preset, sin_marcador=True)

    def _activar_marcador_exacto(goles_key, elegido_key, partido_id):
        """Callback de on_click de los placeholders "–": activa los inputs
        numéricos y guarda de una el 0-0 inicial."""
        st.session_state[goles_key] = True
        st.session_state[elegido_key] = True
        guardar_pronostico(partido_id, 0, 0, sin_marcador=False)

    def _resetear_y_limpiar(gl_key, gv_key, elegido_key, goles_key, partido_id):
        """Callback de on_click de "Resetear": borra el pronóstico y limpia
        los inputs en pantalla, todo en el mismo paso."""
        if resetear_pronostico(partido_id):
            st.session_state.pop(gl_key, None)
            st.session_state.pop(gv_key, None)
            st.session_state[elegido_key] = False
            st.session_state[goles_key] = False

    def resetear_pronostico(partido_id):
        """
        Borra el pronóstico cargado para ese partido, para que el jugador
        pueda volver a cargarlo desde cero. Solo tiene sentido para partidos
        que todavía no se jugaron.

        Se borra la fila entera (en vez de poner sus columnas en null) porque
        `goles_local_pred` / `goles_visitante_pred` tienen restricción NOT
        NULL en la base.
        """
        try:
            existente = pron.get(partido_id)
            if not existente:
                return True  # no había nada cargado, no hay nada que resetear

            resp = sb.table("pronosticos").delete().eq("id", existente["id"]).execute()

            # Verificación real con SELECT fresco, por si la respuesta de
            # Supabase viene vacía en .data aunque el DELETE sí se haya
            # aplicado (mismo gotcha que en el resto del archivo).
            sigue = (
                sb.table("pronosticos")
                .select("id")
                .eq("id", existente["id"])
                .execute()
                .data
            )
            if sigue:
                st.error(
                    "⚠️ Se ejecutó el borrado pero el pronóstico sigue en la base. "
                    "Revisar RLS (policy de DELETE)."
                )
                return False

            st.toast("Pronóstico reseteado.", icon="🔄")
            pron.pop(partido_id, None)
            return True
        except Exception as e:
            st.error(f"No se pudo resetear: {e}")
            st.exception(e)
            return False

    # Le damos una "key" a las pestañas de zona (si hubiera más de una) para que
    # Streamlit recuerde cuál estaba abierta y no te saque de ahí cada vez
    # que se guarda un pronóstico (que dispara una recarga de la página).
    _key_tabs_zona = f"tabs_zona_{key_ns}_{jugador_objetivo_id}"
    tabs = _tabs_de_zona(zonas_orden, key=_key_tabs_zona)
    for tab, zona in zip(tabs, zonas_orden):
        with tab:
            fechas = sorted(por_zona[zona].keys(), key=int)
            for fecha in fechas:
                partidos_fecha = sorted(
                    por_zona[zona][fecha],
                    key=lambda p: (p.get("fecha_partido") or "9999-99-99", p.get("hora") or "99:99"),
                )
                cargados = sum(1 for p in partidos_fecha if p["id"] in pron)

                # Aciertos de esta fecha: igual que en el Ranking, contamos
                # sobre los partidos YA JUGADOS (con resultado cargado) de
                # esta fecha, no sobre el total — así el número tiene
                # sentido apenas arranca la fecha y no queda en "0/9" todo
                # el tiempo hasta que se jueguen todos.
                _partidos_jugados_fecha = [
                    p for p in partidos_fecha
                    if p.get("goles_local") is not None and p.get("goles_visitante") is not None
                ]
                _aciertos_fecha = sum(
                    1 for p in _partidos_jugados_fecha
                    if (pron.get(p["id"], {}) or {}).get("puntos") not in (None, 0)
                )
                _label_fecha = f"Fecha {fecha}  ·  {cargados}/{len(partidos_fecha)} pronósticos cargados"
                if _partidos_jugados_fecha:
                    _label_fecha += f"  ·  :material/trending_up: {_aciertos_fecha}/{len(_partidos_jugados_fecha)} aciertos"

                # Clave de estado del expander: así, aunque el autoguardado
                # dispare un rerun al tocar un pronóstico, el expander se
                # mantiene EXACTAMENTE como lo dejó el usuario (abierto o
                # cerrado), en vez de volver a colapsarse solo cada vez.
                _key_exp = f"exp_{key_ns}_{jugador_objetivo_id}_{zona}_{fecha}"
                if _key_exp not in st.session_state:
                    st.session_state[_key_exp] = False
                with st.expander(
                    _label_fecha,
                    expanded=st.session_state[_key_exp],
                    key=_key_exp,
                ):

                    # ── ADMIN: resetear la boleta completa de ESTE jugador ────
                    # para esta fecha, aunque los partidos ya se hayan jugado.
                    # Borra sus pronósticos (marcador, signo y puntos) de todos
                    # los partidos de la fecha; no toca el resultado real del
                    # partido ni las boletas de los demás jugadores.
                    if st.session_state.es_admin:
                        clave_boleta_fecha = f"{jugador_objetivo_id}_{zona}_{fecha}"
                        ids_partidos_fecha_boleta = [p["id"] for p in partidos_fecha]

                        if st.session_state.confirmar_reset_boleta_fecha == clave_boleta_fecha:
                            st.error(
                                f"¿Resetear **TODOS** los pronósticos de "
                                f"**{jugador_objetivo_nombre}** en la Fecha {fecha} "
                                f"({etiqueta_zona(zona)})? Se borran su marcador, "
                                "signo y puntos de esos partidos, **incluso los que "
                                "ya se jugaron**. No se puede deshacer."
                            )
                            col_sib, col_nob = st.columns(2)
                            with col_sib:
                                if st.button(
                                    "✅ Sí, resetear esta boleta",
                                    key=f"reset_boleta_fecha_si_{clave_boleta_fecha}",
                                    use_container_width=True,
                                ):
                                    try:
                                        sb.table("pronosticos").delete().eq(
                                            "jugador_id", jugador_objetivo_id
                                        ).in_("partido_id", ids_partidos_fecha_boleta).execute()

                                        # Verificación real con SELECT fresco
                                        sigue_boleta = (
                                            sb.table("pronosticos")
                                            .select("id")
                                            .eq("jugador_id", jugador_objetivo_id)
                                            .in_("partido_id", ids_partidos_fecha_boleta)
                                            .execute()
                                            .data or []
                                        )
                                        if sigue_boleta:
                                            st.error(
                                                "⚠️ Se ejecutó el reseteo pero quedaron "
                                                f"{len(sigue_boleta)} pronósticos sin borrar en "
                                                "la base. Revisar RLS (policy de DELETE) o "
                                                "restricciones de foreign key."
                                            )
                                        else:
                                            st.session_state.confirmar_reset_boleta_fecha = None
                                            for _pid in ids_partidos_fecha_boleta:
                                                pron.pop(_pid, None)
                                            st.cache_data.clear()
                                            st.toast(
                                                f"Boleta de {jugador_objetivo_nombre} "
                                                f"reseteada en la Fecha {fecha}.",
                                                icon="🔄",
                                            )
                                            st.rerun(scope="fragment")
                                    except Exception as e:
                                        st.error(f"Error al resetear la boleta: {e}")
                                        st.exception(e)
                            with col_nob:
                                if st.button(
                                    "❌ Cancelar",
                                    key=f"reset_boleta_fecha_no_{clave_boleta_fecha}",
                                    use_container_width=True,
                                ):
                                    st.session_state.confirmar_reset_boleta_fecha = None
                                    st.rerun(scope="fragment")
                        else:
                            if st.button(
                                "🔄🗓️ Resetear boleta de este jugador en esta fecha "
                                "(incluso ya jugada)",
                                key=f"reset_boleta_fecha_{clave_boleta_fecha}",
                                help=(
                                    f"Borra el marcador, signo y puntos que cargó "
                                    f"{jugador_objetivo_nombre} para TODOS los partidos "
                                    "de esta fecha, aunque ya se hayan jugado."
                                ),
                            ):
                                st.session_state.confirmar_reset_boleta_fecha = clave_boleta_fecha
                                st.rerun(scope="fragment")

                        st.markdown("<hr style='opacity:0.12;'>", unsafe_allow_html=True)

                    for p in partidos_fecha:
                        with st.container(key=f"mcard_{key_ns}_{p['id']}"):
                            local     = p["equipo_local"]
                            visitante = p["equipo_visitante"]
                            gl_real   = p.get("goles_local")
                            gv_real   = p.get("goles_visitante")
                            ya_jugado = gl_real is not None and gv_real is not None

                            # Calcular signo real del partido
                            signo_real = None
                            if ya_jugado:
                                if gl_real > gv_real:   signo_real = "1"
                                elif gl_real == gv_real: signo_real = "X"
                                else:                    signo_real = "2"

                            img_l = _escudo_html(local, 40)
                            img_v = _escudo_html(visitante, 40)
                            forma_l = _puntos_forma_html(local, forma_equipos_reciente)
                            forma_v = _puntos_forma_html(visitante, forma_equipos_reciente)

                            meta_parts = []
                            if p.get("fecha_partido"): meta_parts.append(str(p["fecha_partido"]))
                            if p.get("hora"):          meta_parts.append(str(p["hora"]))
                            if p.get("estadio"):       meta_parts.append(str(p["estadio"]))
                            meta_str = " · ".join(meta_parts) if meta_parts else "Fecha a confirmar"
                            if st.session_state.es_admin:
                                st.markdown(f'<div class="fila-meta">{meta_str}</div>', unsafe_allow_html=True)
                            else:
                                st.markdown(
                                    _card_partido_jugador_html(
                                        p, forma_l, forma_v, (not ya_jugado) and _pronostico_cerrado(p)
                                    ),
                                    unsafe_allow_html=True,
                                )

                            prev = pron.get(p["id"])
                            signo_prev = prev["signo_pred"] if prev else None

                            if st.session_state.es_admin:
                                col_local, col_vs, col_visit = st.columns([4, 3, 4])
                                with col_local:
                                    st.markdown(
                                        f'<div class="fila-equipo">{img_l}{forma_l}<span>{local}</span></div>',
                                        unsafe_allow_html=True,
                                    )
                                with col_vs:
                                    if ya_jugado:
                                        st.markdown(
                                            f'<div style="text-align:center;font-family:\'Bebas Neue\',sans-serif;'
                                            f'font-size:1.6rem;color:#e8c96b;">{gl_real} - {gv_real}</div>',
                                            unsafe_allow_html=True,
                                        )
                                    else:
                                        st.markdown(
                                            '<div style="text-align:center;font-family:\'Bebas Neue\',sans-serif;'
                                            'font-size:1.2rem;color:#475569;">VS</div>',
                                            unsafe_allow_html=True,
                                        )
                                with col_visit:
                                    st.markdown(
                                        f'<div class="fila-equipo derecha"><span>{visitante}</span>{forma_v}{img_v}</div>',
                                        unsafe_allow_html=True,
                                    )

                            # ── Predicción de marcador exacto ────────────────────
                            gl_pred_prev = prev.get("goles_local_pred") if prev else None
                            gv_pred_prev = prev.get("goles_visitante_pred") if prev else None

                            cerrado_por_horario = (not ya_jugado) and _pronostico_cerrado(p)

                            if editable and not ya_jugado and not cerrado_por_horario:
                                _gl_key = f"gl_{key_ns}_{jugador_objetivo_id}_{p['id']}"
                                _gv_key = f"gv_{key_ns}_{jugador_objetivo_id}_{p['id']}"
                                _elegido_key = f"elegido_{key_ns}_{jugador_objetivo_id}_{p['id']}"
                                _goles_key = f"mostrargoles_{key_ns}_{jugador_objetivo_id}_{p['id']}"

                                # _elegido_key: si ya se marcó una caja (Local /
                                # Empate / Visitante), para resaltarla.
                                # _goles_key: si corresponde mostrar los números
                                # del marcador exacto en vez del placeholder "–".
                                # Son independientes: se puede elegir el signo sin
                                # cargar el marcador exacto (por eso quien solo
                                # marca una caja sigue viendo "–" en los goles,
                                # incluso después de guardar y de recargar la
                                # página, gracias a la columna `sin_marcador` que
                                # se guarda en la base). Usamos setdefault (no
                                # asignación directa) para no pisar, en un rerun
                                # posterior, la elección que ya había hecho el
                                # jugador en esta sesión.
                                if gl_pred_prev is not None and gv_pred_prev is not None:
                                    _guardado_sin_marcador = bool(prev.get("sin_marcador")) if prev else False
                                    st.session_state.setdefault(_elegido_key, True)
                                    st.session_state.setdefault(_goles_key, not _guardado_sin_marcador)
                                else:
                                    st.session_state.setdefault(_elegido_key, False)
                                    st.session_state.setdefault(_goles_key, False)

                                # Valor actualmente cargado (lo que ya está en el
                                # input o el preset elegido, aunque todavía no se
                                # haya guardado) para saber qué signo corresponde.
                                _gl_actual = st.session_state.get(
                                    _gl_key, gl_pred_prev if gl_pred_prev is not None else 0
                                )
                                _gv_actual = st.session_state.get(
                                    _gv_key, gv_pred_prev if gv_pred_prev is not None else 0
                                )
                                signo_actual = _calcular_signo(_gl_actual, _gv_actual)
                                elegido_activo = st.session_state[_elegido_key]
                                mostrar_goles = st.session_state[_goles_key]

                                # Presets de marcador al elegir cada opción rápida
                                # (quedan "por debajo" para poder guardar el
                                # pronóstico aunque no se toquen los goles).
                                _presets_signo = {"1": (1, 0), "X": (0, 0), "2": (0, 1)}

                                st.markdown('<div class="pick1x2-marker"></div>', unsafe_allow_html=True)
                                col_p1, col_px, col_p2 = st.columns(3)
                                _opciones_1x2 = [
                                    (col_p1, "1", local),
                                    (col_px, "X", "Empate"),
                                    (col_p2, "2", visitante),
                                ]
                                for _col, _cod, _nombre in _opciones_1x2:
                                    with _col:
                                        _elegido = elegido_activo and signo_actual == _cod
                                        st.button(
                                            f"✓ {_nombre}" if _elegido else _nombre,
                                            key=f"pick_{_cod}_{key_ns}_{jugador_objetivo_id}_{p['id']}",
                                            type="primary" if _elegido else "secondary",
                                            use_container_width=True,
                                            on_click=_elegir_signo,
                                            args=(_cod, _gl_key, _gv_key, _elegido_key, p["id"], _presets_signo),
                                        )

                                col_gl, col_gv, col_reset, col_estado = st.columns([1, 1, 1.3, 1.6])
                                _marcador_exacto_habilitado = (
                                    st.session_state.es_admin
                                    or bool(_cargar_config_app().get("boleta_habilitada", True))
                                )
                                if not _marcador_exacto_habilitado:
                                    # El admin deshabilitó la carga de marcador
                                    # exacto: se sigue pudiendo elegir 1/X/2
                                    # arriba, pero los goles quedan bloqueados.
                                    # Si el jugador ya tenía un marcador cargado
                                    # de antes, se lo mostramos de solo lectura
                                    # (no se pierde lo que ya había cargado).
                                    gl_new_pred = st.session_state.get(
                                        _gl_key, gl_pred_prev if gl_pred_prev is not None else 0
                                    )
                                    gv_new_pred = st.session_state.get(
                                        _gv_key, gv_pred_prev if gv_pred_prev is not None else 0
                                    )
                                    with col_gl:
                                        st.caption(f"Goles {local}")
                                        if gl_pred_prev is not None:
                                            st.markdown(
                                                f"<div style='text-align:center;font-weight:600;'>{gl_pred_prev}</div>",
                                                unsafe_allow_html=True,
                                            )
                                        else:
                                            st.caption("🔒 Deshabilitado")
                                    with col_gv:
                                        st.caption(f"Goles {visitante}")
                                        if gv_pred_prev is not None:
                                            st.markdown(
                                                f"<div style='text-align:center;font-weight:600;'>{gv_pred_prev}</div>",
                                                unsafe_allow_html=True,
                                            )
                                        else:
                                            st.caption("🔒 Deshabilitado")
                                elif mostrar_goles:
                                    with col_gl:
                                        gl_new_pred = st.number_input(
                                            f"Goles {local}", min_value=0, max_value=15,
                                            value=gl_pred_prev if gl_pred_prev is not None else 0,
                                            key=_gl_key,
                                            on_change=_autoguardar_marcador,
                                            args=(_elegido_key, _gl_key, _gv_key, p["id"]),
                                        )
                                    with col_gv:
                                        gv_new_pred = st.number_input(
                                            f"Goles {visitante}", min_value=0, max_value=15,
                                            value=gv_pred_prev if gv_pred_prev is not None else 0,
                                            key=_gv_key,
                                            on_change=_autoguardar_marcador,
                                            args=(_elegido_key, _gl_key, _gv_key, p["id"]),
                                        )
                                else:
                                    # Sin marcador exacto cargado todavía: mostramos
                                    # un placeholder "–" (que puede ya tener un
                                    # signo elegido "por debajo", si se tocó una
                                    # caja Local/Empate/Visitante). Al tocarlo se
                                    # "activan" los inputs numéricos Y se guarda
                                    # de una el 0-0 inicial, para que quede
                                    # registrado en la base sin depender de que el
                                    # usuario después toque los números.
                                    gl_new_pred = st.session_state.get(_gl_key, 0)
                                    gv_new_pred = st.session_state.get(_gv_key, 0)
                                    with col_gl:
                                        st.caption(f"Goles {local}")
                                        st.button(
                                            "–", key=f"activar_gl_{key_ns}_{jugador_objetivo_id}_{p['id']}",
                                            use_container_width=True,
                                            help="Tocá para cargar el marcador exacto",
                                            on_click=_activar_marcador_exacto,
                                            args=(_goles_key, _elegido_key, p["id"]),
                                        )
                                    with col_gv:
                                        st.caption(f"Goles {visitante}")
                                        st.button(
                                            "–", key=f"activar_gv_{key_ns}_{jugador_objetivo_id}_{p['id']}",
                                            use_container_width=True,
                                            help="Tocá para cargar el marcador exacto",
                                            on_click=_activar_marcador_exacto,
                                            args=(_goles_key, _elegido_key, p["id"]),
                                        )
                                with col_reset:
                                    st.markdown("<div style='height:28px;'></div>", unsafe_allow_html=True)
                                    st.button(
                                        "🔄 Resetear",
                                        key=f"resetear_{key_ns}_{jugador_objetivo_id}_{p['id']}",
                                        use_container_width=True,
                                        disabled=(gl_pred_prev is None and gv_pred_prev is None),
                                        help="Borra el pronóstico cargado para este partido.",
                                        on_click=_resetear_y_limpiar,
                                        args=(_gl_key, _gv_key, _elegido_key, _goles_key, p["id"]),
                                    )
                                with col_estado:
                                    st.markdown("<div style='height:28px;'></div>", unsafe_allow_html=True)
                                    st.markdown(_badge_signo(signo_prev), unsafe_allow_html=True)

                            else:
                                # Solo lectura: partido ya jugado, o cerrado por
                                # horario (fecha/hora confirmada y dentro de la
                                # ventana de cierre), o boleta no editable.
                                col_pron, col_pts = st.columns([3, 2])
                                with col_pron:
                                    if gl_pred_prev is not None and gv_pred_prev is not None:
                                        st.markdown(
                                            f'<span class="badge-sin">Tu pronóstico: {gl_pred_prev} - {gv_pred_prev}</span> '
                                            + _badge_signo(signo_prev),
                                            unsafe_allow_html=True,
                                        )
                                    else:
                                        st.markdown(_badge_signo(signo_prev), unsafe_allow_html=True)
                                    if cerrado_por_horario:
                                        st.markdown(
                                            '<span class="badge-admin">🔒 Pronósticos cerrados '
                                            f'(desde {MINUTOS_CIERRE_ANTES} min. antes del partido)</span>',
                                            unsafe_allow_html=True,
                                        )
                                    if st.session_state.es_admin:
                                        _cierre_dbg, _error_dbg = _momento_cierre(p)
                                        if _error_dbg:
                                            st.caption(f"⚠️ {_error_dbg}")
                                        elif _cierre_dbg is not None:
                                            st.caption(
                                                f"🕒 Cierre de pronóstico: {_cierre_dbg.strftime('%d/%m/%Y %H:%M')} (ARG) · "
                                                f"Ahora: {datetime.now(TZ_ARG).strftime('%d/%m/%Y %H:%M')} (ARG)"
                                            )
                                with col_pts:
                                    if ya_jugado and signo_prev:
                                        pts = prev.get("puntos") if prev else None
                                        if pts == 3:
                                            st.markdown(
                                                '<span class="badge-ok">✅ Resultado exacto</span>'
                                                '<span class="badge-pts">+3 pts</span>',
                                                unsafe_allow_html=True,
                                            )
                                        elif pts and pts >= 1:
                                            st.markdown(
                                                '<span class="badge-ok">✅ Acertaste el signo</span>'
                                                '<span class="badge-pts">+1 pt</span>',
                                                unsafe_allow_html=True,
                                            )
                                        else:
                                            st.markdown(
                                                f'<span class="badge-sin">❌ No acertaste · Resultado: {_badge_signo(signo_real)}</span>',
                                                unsafe_allow_html=True,
                                            )
                                    elif ya_jugado and not signo_prev:
                                        st.markdown(
                                            f'<span class="badge-sin">Sin pronóstico · Fue: {_badge_signo(signo_real)}</span>',
                                            unsafe_allow_html=True,
                                        )

                            if st.session_state.es_admin:
                                st.markdown("<hr style='opacity:0.08;margin:8px 0;'>", unsafe_allow_html=True)

    # ── Botón flotante de WhatsApp (solo en la boleta propia del jugador) ──
    # Va al FINAL del fragmento a propósito: así, cada vez que el jugador
    # guarda o cambia un pronóstico (que re-ejecuta este fragmento), el link
    # se vuelve a armar con el listado actualizado, y nunca queda desfasado.
    if editable and not st.session_state.es_admin and key_ns == "propia":
        _boton_whatsapp_flotante(jugador_objetivo_nombre, pron, por_zona, zonas_orden)


# ══════════════════════════════════════════════════════════════════════════
# VISTA JUGADOR NORMAL
# ══════════════════════════════════════════════════════════════════════════
if not st.session_state.es_admin:
    st.markdown(
        '<div class="cal-hero">'
        f'<div class="cal-hero-l"><div class="cal-hero-ico">{_l1_ico("cal", 30)}</div>'
        '<div><small>LIGUE 1 McDONALD’S · FACTURE NUMÉRIQUE</small>'
        '<h3>MI <em>BOLETA</em></h3></div></div>'
        '<div class="cal-hero-r">'
        f'<span class="cal-pill">{_l1_ico("pito", 15)}Signo acertado: 1 pt</span>'
        f'<span class="cal-pill">{_l1_ico("balon", 15)}Marcador exacto: 3 pts</span>'
        "</div></div>",
        unsafe_allow_html=True,
    )
    mostrar_boleta(
        st.session_state.jugador_id,
        st.session_state.jugador_nombre,
        editable=True,
        key_ns="propia",
    )
    # El chequeo de cierre por horario ahora vive DENTRO del fragmento de la
    # boleta (se re-evalúa solo cada 20s, sin recargar la página completa;
    # ver el run_every en @st.fragment de _mostrar_boleta_fragment más
    # arriba), y la seguridad real está garantizada en el momento de guardar
    # (guardar_pronostico), no acá. Por eso ya no hace falta ningún
    # time.sleep()+st.rerun() bloqueante en este punto: eso era justamente
    # lo que generaba esos parpadeos de "recargando" que obligaban a
    # apretar STOP en el navegador para poder seguir usando la app con
    # normalidad.
    st.caption("🔒 Cierre automático de pronósticos por horario: activo.")
    st.stop()


# ══════════════════════════════════════════════════════════════════════════
# VISTA ADMIN
# ══════════════════════════════════════════════════════════════════════════
tab_resultados, tab_jugadores, tab_boletas, tab_meses = st.tabs(
    ["⚽ Cargar Resultados", "👥 Jugadores", "📋 Boletas de Jugadores", "🗓️ Meses (Ranking)"]
)

# ── Tab 1: resultados reales ──────────────────────────────────────────────
@st.fragment
def _tab_resultados_fragment():
    """
    Toda la pestaña 'Cargar Resultados' corre como @st.fragment: es la
    pestaña más pesada del panel admin (recorre TODOS los partidos de
    TODAS las zonas y fechas). Al aislarla en un fragmento, entrar a
    tocar algo en las otras pestañas (Jugadores, Boletas, Meses) ya no
    obliga a re-renderizar toda esta también, así el panel admin se
    siente más ágil en general.
    """
    with tab_resultados:
        st.caption(
            "Cargá el resultado real de cada partido. Los pronósticos se comparan "
            "automáticamente: 1 punto si acertaron el signo (1/X/2), 3 puntos en "
            "total si acertaron el marcador exacto."
        )
        por_zona, zonas_orden = agrupar_por_zona_fecha(partidos_db)
        tabs_r = _tabs_de_zona(zonas_orden)
        for tab, zona in zip(tabs_r, zonas_orden):
            with tab:
                fechas = sorted(por_zona[zona].keys(), key=int)
                for fecha in fechas:
                    partidos_fecha = sorted(
                        por_zona[zona][fecha],
                        key=lambda p: (p.get("fecha_partido") or "9999-99-99", p.get("hora") or "99:99"),
                    )
                    clave_fecha = f"{zona}_{fecha}"
                    # Clave en session_state para que el expander de esta Fecha
                    # se mantenga abierto después de guardar/resetear algo adentro
                    # (por defecto Streamlit lo volvería a cerrar en cada rerun).
                    _exp_fecha_key = f"exp_open_fecha_{clave_fecha}"
                    with st.expander(
                        f"Fecha {fecha}",
                        expanded=st.session_state.get(_exp_fecha_key, False),
                        key=_exp_fecha_key,
                    ):
                        ids_partidos_fecha = [p["id"] for p in partidos_fecha]

                        # ── Resetear la fecha completa (todos sus partidos) ───
                        # Solo admin (todo este bloque está dentro del guard
                        # `if not st.session_state.es_admin: st.stop()`).
                        if st.session_state.confirmar_reset_fecha == clave_fecha:
                            st.error(
                                f"¿Resetear **TODOS** los partidos de la Fecha {fecha} "
                                f"({etiqueta_zona(zona)})? Se borran los resultados y "
                                "los puntos ya asignados de esos partidos, **incluso "
                                "los que ya se jugaron**. No se puede deshacer."
                            )
                            col_sif, col_nof = st.columns(2)
                            with col_sif:
                                if st.button(
                                    "✅ Sí, resetear toda la fecha",
                                    key=f"reset_fecha_si_{clave_fecha}",
                                    use_container_width=True,
                                ):
                                  with st.spinner(f"Reseteando toda la Fecha {fecha}…"):
                                    try:
                                        sb.table("partidos").update({
                                            "goles_local":     None,
                                            "goles_visitante": None,
                                        }).in_("id", ids_partidos_fecha).execute()

                                        # Verificación real con SELECT fresco
                                        verif_fecha = (
                                            sb.table("partidos")
                                            .select("id, goles_local, goles_visitante")
                                            .in_("id", ids_partidos_fecha)
                                            .execute()
                                            .data or []
                                        )
                                        sin_resetear = [
                                            f["id"] for f in verif_fecha
                                            if f.get("goles_local") is not None or f.get("goles_visitante") is not None
                                        ]
                                        if sin_resetear:
                                            st.error(
                                                "⚠️ Se ejecutó el reseteo pero los partidos "
                                                f"{sin_resetear} siguen con resultado cargado en "
                                                "la base. Revisar RLS/triggers."
                                            )
                                            st.stop()

                                        # Borrar puntos ya asignados de todos los pronósticos
                                        # de los partidos de esta fecha (vuelven a "pendientes")
                                        sb.table("pronosticos").update({"puntos": None}).in_(
                                            "partido_id", ids_partidos_fecha
                                        ).execute()

                                        _invalidar_cache_resultados()  # incluye puntos: cambiaron todos los de esta fecha
                                        st.session_state.confirmar_reset_fecha = None
                                        st.session_state[_exp_fecha_key] = True
                                        st.toast(f"Fecha {fecha} reseteada por completo.", icon="🔄")
                                        st.rerun(scope="fragment")
                                    except Exception as e:
                                        st.error(f"Error al resetear la fecha: {e}")
                                        st.exception(e)
                            with col_nof:
                                if st.button(
                                    "❌ Cancelar",
                                    key=f"reset_fecha_no_{clave_fecha}",
                                    use_container_width=True,
                                ):
                                    st.session_state.confirmar_reset_fecha = None
                                    st.session_state[_exp_fecha_key] = True
                                    st.rerun(scope="fragment")
                        else:
                            if st.button(
                                "🔄🗓️ Resetear TODA la fecha (incluso ya jugada)",
                                key=f"reset_fecha_{clave_fecha}",
                                help=(
                                    "Borra el resultado y los puntos de TODOS los partidos "
                                    "de esta fecha, aunque ya se hayan jugado y cargado."
                                ),
                            ):
                                st.session_state.confirmar_reset_fecha = clave_fecha
                                st.session_state[_exp_fecha_key] = True
                                st.rerun(scope="fragment")

                        st.markdown("<hr style='opacity:0.12;'>", unsafe_allow_html=True)

                        for p in partidos_fecha:
                            local, visitante = p["equipo_local"], p["equipo_visitante"]
                            gl_act = p.get("goles_local")
                            gv_act = p.get("goles_visitante")

                            # Mostrar signo actual si ya está jugado
                            if gl_act is not None and gv_act is not None:
                                if gl_act > gv_act:   signo_actual = "1 · LOCAL"
                                elif gl_act == gv_act: signo_actual = "X · EMPATE"
                                else:                  signo_actual = "2 · VISITANTE"
                                st.markdown(
                                    f"**{local}** vs **{visitante}** — "
                                    f"Resultado: `{gl_act}-{gv_act}` → **{signo_actual}**"
                                )
                            else:
                                st.markdown(f"**{local}** vs **{visitante}** — *Sin resultado*")

                            c1, c2, c3, c4 = st.columns([1, 1, 1, 1])
                            with c1:
                                gl_new = st.number_input(
                                    "Goles local", min_value=0, max_value=20,
                                    value=gl_act if gl_act is not None else 0,
                                    key=f"admin_gl_{p['id']}",
                                )
                            with c2:
                                gv_new = st.number_input(
                                    "Goles visitante", min_value=0, max_value=20,
                                    value=gv_act if gv_act is not None else 0,
                                    key=f"admin_gv_{p['id']}",
                                )
                            with c3:
                                st.markdown("<div style='height:28px;'></div>", unsafe_allow_html=True)
                                if st.button("💾 Guardar", key=f"admin_save_{p['id']}", use_container_width=True):
                                  with st.spinner("Guardando resultado y recalculando puntos…"):
                                    try:
                                        resp_update = (
                                            sb.table("partidos")
                                            .update({
                                                "goles_local":     int(gl_new),
                                                "goles_visitante": int(gv_new),
                                            })
                                            .eq("id", p["id"])
                                            .execute()
                                        )

                                        filas_afectadas = resp_update.data or []

                                        # Verificación real con SELECT fresco — SOLO cuando hace
                                        # falta. `.data` puede venir vacío aunque el UPDATE sí se
                                        # haya aplicado (gotcha conocido de supabase-py con el
                                        # header Prefer/representation), pero en el caso normal
                                        # (`filas_afectadas` no vacío) el UPDATE ya confirmó el
                                        # cambio solo y este SELECT extra era un round-trip de red
                                        # de más en TODOS los guardados, no solo en el caso raro.
                                        if not filas_afectadas:
                                            verificacion = (
                                                sb.table("partidos")
                                                .select("id, goles_local, goles_visitante")
                                                .eq("id", p["id"])
                                                .execute()
                                                .data
                                            )
                                            fila_real = verificacion[0] if verificacion else None
                                            realmente_actualizado = (
                                                fila_real is not None
                                                and fila_real.get("goles_local") == int(gl_new)
                                                and fila_real.get("goles_visitante") == int(gv_new)
                                            )
                                            if not realmente_actualizado:
                                                st.error(
                                                    "⚠️ Verifiqué con un SELECT fresco después del UPDATE y el "
                                                    "valor en la base sigue siendo el viejo. El UPDATE NO se "
                                                    "aplicó de verdad (no es solo un tema de respuesta vacía).\n\n"
                                                    f"Fila encontrada en la base: `{fila_real}`\n\n"
                                                    "Con service_role esto descarta RLS. Revisar: "
                                                    "¿el 'id' que usa esta fila realmente existe en la tabla? "
                                                    "¿hay un trigger en 'partidos' que revierte el cambio? "
                                                    "¿la app está apuntando a otro proyecto/URL de Supabase "
                                                    "distinto al que estás mirando en el dashboard?"
                                                )
                                                st.stop()

                                        # Recalcular puntos de pronósticos de este partido
                                        if gl_new > gv_new:   signo_r = "1"
                                        elif gl_new == gv_new: signo_r = "X"
                                        else:                  signo_r = "2"

                                        prons = (
                                            sb.table("pronosticos")
                                            .select("id, jugador_id, partido_id, signo_pred, goles_local_pred, goles_visitante_pred, sin_marcador")
                                            .eq("partido_id", p["id"])
                                            .execute()
                                            .data or []
                                        )

                                        # Filtramos cualquier fila "fantasma"/corrupta (sin
                                        # jugador_id, partido_id o signo_pred) ANTES de calcular
                                        # puntos: una fila así no es una boleta real de nadie y
                                        # no debe recibir puntaje ni bloquear el cálculo de los
                                        # jugadores que sí pronosticaron bien.
                                        prons_validos, prons_corruptos = [], []
                                        for _pr in prons:
                                            if _pr.get("jugador_id") and _pr.get("partido_id") and _pr.get("signo_pred") is not None:
                                                prons_validos.append(_pr)
                                            else:
                                                prons_corruptos.append(_pr)

                                        # Antes esto hacía un UPDATE por cada pronóstico (uno
                                        # por jugador, uno por uno contra la base = lento con
                                        # muchos jugadores). Ahora se calculan todos los puntos
                                        # en memoria y se mandan en un solo pedido (upsert por
                                        # id), sin cambiar el resultado del cálculo.
                                        puntos_a_guardar = []
                                        for pr in prons_validos:
                                            gl_pr = pr.get("goles_local_pred")
                                            gv_pr = pr.get("goles_visitante_pred")
                                            sin_marc_pr = bool(pr.get("sin_marcador"))
                                            if sin_marc_pr:
                                                # Solo pronosticó el signo (1/X/2): tope de 1
                                                # punto, aunque el marcador placeholder guardado
                                                # coincida con el resultado real.
                                                pts = 1 if pr["signo_pred"] == signo_r else 0
                                            elif gl_pr is not None and gv_pr is not None and gl_pr == int(gl_new) and gv_pr == int(gv_new):
                                                pts = 3
                                            elif pr["signo_pred"] == signo_r:
                                                pts = 1
                                            else:
                                                pts = 0
                                            # IMPORTANTE: mandamos la fila COMPLETA, no solo
                                            # {"id", "puntos"}. Antes, si por lo que sea Postgrest
                                            # no reconocía el conflicto por "id" (típico si no se
                                            # pasa on_conflict explícito), terminaba haciendo un
                                            # INSERT nuevo en vez de un UPDATE — y ese INSERT
                                            # fallaba con "null value in column jugador_id"
                                            # porque solo veníamos mandando id y puntos. Con la
                                            # fila completa, aunque termine siendo un INSERT, no
                                            # le faltan columnas NOT NULL y no puede romper.
                                            puntos_a_guardar.append({
                                                "id": pr["id"],
                                                "jugador_id": pr["jugador_id"],
                                                "partido_id": pr["partido_id"],
                                                "signo_pred": pr["signo_pred"],
                                                "goles_local_pred": gl_pr,
                                                "goles_visitante_pred": gv_pr,
                                                "sin_marcador": sin_marc_pr,
                                                "puntos": pts,
                                            })

                                        _error_puntos_lote = None
                                        if puntos_a_guardar:
                                            try:
                                                sb.table("pronosticos").upsert(
                                                    puntos_a_guardar, on_conflict="id"
                                                ).execute()
                                            except Exception as _e_pts:
                                                # Red de seguridad: si el upsert en lote igual
                                                # falla (por ejemplo por otra fila corrupta que
                                                # no detectamos), actualizamos de a uno para no
                                                # dejar a TODOS los jugadores sin sus puntos
                                                # calculados por culpa de una sola fila rota.
                                                _error_puntos_lote = _e_pts
                                                for _fila in puntos_a_guardar:
                                                    try:
                                                        sb.table("pronosticos").update(
                                                            {"puntos": _fila["puntos"]}
                                                        ).eq("id", _fila["id"]).execute()
                                                    except Exception:
                                                        pass

                                        if prons_corruptos:
                                            _ids_corruptos = ", ".join(str(_pr.get("id")) for _pr in prons_corruptos)
                                            st.warning(
                                                f"⚠️ {len(prons_corruptos)} pronóstico(s) de este partido "
                                                f"no tienen jugador_id/partido_id/signo_pred válidos "
                                                f"(id: {_ids_corruptos}). No se les calculó puntaje "
                                                "(no son boletas reales de nadie). Convendría revisarlos "
                                                "y borrarlos a mano en Supabase si son basura."
                                            )
                                        if _error_puntos_lote is not None:
                                            st.warning(
                                                "⚠️ El guardado de puntos en lote falló y se guardó "
                                                f"de a uno como respaldo. Error original: {_error_puntos_lote}"
                                            )

                                        _invalidar_cache_resultados()  # incluye puntos: cambió el puntaje de este partido
                                        st.session_state[_exp_fecha_key] = True
                                        st.toast(f"Resultado guardado: {gl_new}-{gv_new} ({signo_r})", icon="✅")
                                        st.rerun(scope="fragment")
                                    except Exception as e:
                                        st.error(f"Error al guardar: {e}")
                                        st.exception(e)
                            with c4:
                                st.markdown("<div style='height:28px;'></div>", unsafe_allow_html=True)
                                if st.button(
                                    "🔄 Resetear partido",
                                    key=f"admin_reset_{p['id']}",
                                    use_container_width=True,
                                    help="Vuelve el partido a 'no disputado': borra el resultado y los puntos ya asignados (funciona aunque ya se haya jugado).",
                                ):
                                  with st.spinner("Reseteando partido…"):
                                    try:
                                        resp_reset = (
                                            sb.table("partidos")
                                            .update({
                                                "goles_local":     None,
                                                "goles_visitante": None,
                                            })
                                            .eq("id", p["id"])
                                            .execute()
                                        )

                                        # Verificación real con SELECT fresco — solo si el UPDATE
                                        # no vino con filas (mismo criterio que en "Guardar", ver
                                        # el comentario ahí para el detalle del gotcha).
                                        if not (resp_reset.data or []):
                                            verif_reset = (
                                                sb.table("partidos")
                                                .select("id, goles_local, goles_visitante")
                                                .eq("id", p["id"])
                                                .execute()
                                                .data
                                            )
                                            fila_reset = verif_reset[0] if verif_reset else None
                                            if not fila_reset or fila_reset.get("goles_local") is not None or fila_reset.get("goles_visitante") is not None:
                                                st.error(
                                                    "⚠️ Se intentó resetear el partido pero el valor en la base "
                                                    f"sigue siendo el viejo: `{fila_reset}`. Revisar RLS/triggers."
                                                )
                                                st.stop()

                                        # Borrar puntos ya asignados de los pronósticos de este partido
                                        # (vuelven a quedar "pendientes", como si el partido no se hubiera jugado)
                                        sb.table("pronosticos").update({"puntos": None}).eq("partido_id", p["id"]).execute()

                                        _invalidar_cache_resultados()  # incluye puntos: se borraron los de este partido
                                        st.session_state[_exp_fecha_key] = True
                                        st.toast(f"Partido {local} vs {visitante} reseteado a no disputado.", icon="🔄")
                                        st.rerun(scope="fragment")
                                    except Exception as e:
                                        st.error(f"Error al resetear: {e}")
                                        st.exception(e)

                            # ── Modificar horario manualmente ─────────────────
                            # Además de poder cargarse/corregirse directo en la
                            # base de datos, el admin puede hacerlo a mano desde
                            # acá (fecha y hora usadas para calcular el cierre
                            # del pronóstico de ese partido).
                            _exp_horario_key = f"exp_open_horario_{p['id']}"
                            with st.expander(
                                f"🕒 Modificar horario — {local} vs {visitante}",
                                expanded=st.session_state.get(_exp_horario_key, False),
                                key=_exp_horario_key,
                            ):
                                _fecha_actual_h = _parsear_fecha(p.get("fecha_partido")) or datetime.now(TZ_ARG).date()
                                _hora_actual_h = _parsear_hora(p.get("hora")) or datetime.now(TZ_ARG).time().replace(second=0, microsecond=0)
                                ch1, ch2, ch3 = st.columns([1, 1, 1])
                                with ch1:
                                    nueva_fecha_h = st.date_input(
                                        "Fecha del partido",
                                        value=_fecha_actual_h,
                                        key=f"admin_fecha_{p['id']}",
                                    )
                                with ch2:
                                    nueva_hora_h = st.time_input(
                                        "Hora del partido",
                                        value=_hora_actual_h,
                                        key=f"admin_hora_{p['id']}",
                                    )
                                with ch3:
                                    st.markdown("<div style='height:28px;'></div>", unsafe_allow_html=True)
                                    if st.button(
                                        "🕒 Guardar horario",
                                        key=f"admin_save_horario_{p['id']}",
                                        use_container_width=True,
                                    ):
                                      with st.spinner("Guardando horario…"):
                                        try:
                                            resp_hor = (
                                                sb.table("partidos")
                                                .update({
                                                    "fecha_partido": nueva_fecha_h.strftime("%Y-%m-%d"),
                                                    "hora":          nueva_hora_h.strftime("%H:%M"),
                                                })
                                                .eq("id", p["id"])
                                                .execute()
                                            )

                                            # Verificación real con SELECT fresco — solo si el
                                            # UPDATE no vino con filas (ver comentario en "Guardar").
                                            if not (resp_hor.data or []):
                                                verif_hor = (
                                                    sb.table("partidos")
                                                    .select("id, fecha_partido, hora")
                                                    .eq("id", p["id"])
                                                    .execute()
                                                    .data
                                                )
                                                fila_hor = verif_hor[0] if verif_hor else None
                                                if not fila_hor or _parsear_fecha(fila_hor.get("fecha_partido")) != nueva_fecha_h or _parsear_hora(fila_hor.get("hora")) != nueva_hora_h:
                                                    st.error(
                                                        "⚠️ Se ejecutó el guardado pero el horario en la "
                                                        f"base sigue distinto: `{fila_hor}`. Revisar RLS/triggers."
                                                    )
                                                    st.stop()

                                            _invalidar_cache_resultados(incluir_puntos=False)  # el horario no afecta puntos
                                            st.session_state[_exp_fecha_key] = True
                                            st.session_state[_exp_horario_key] = True
                                            st.toast(
                                                f"Horario actualizado: {nueva_fecha_h.strftime('%d/%m/%Y')} "
                                                f"{nueva_hora_h.strftime('%H:%M')}",
                                                icon="🕒",
                                            )
                                            st.rerun(scope="fragment")
                                        except Exception as e:
                                            st.error(f"Error al actualizar el horario: {e}")
                                            st.exception(e)

                            st.markdown("<hr style='opacity:0.08;'>", unsafe_allow_html=True)



_tab_resultados_fragment()

# ── Tab 2: administrar jugadores ──────────────────────────────────────────
@st.fragment
def _tab_jugadores_fragment():
    """
    Igual que `_tab_resultados_fragment`: aislar toda la pestaña 'Jugadores'
    en un @st.fragment hace que tocar algo acá (pagar, pausar, eliminar,
    etc.) sólo vuelva a correr esta pestaña y no toda la página/las otras
    pestañas del panel admin.
    """
    with tab_jugadores:

        # ── Crear jugador ────────────────────────────────────────────────────
        st.subheader("➕ Crear jugador manualmente")
        with st.form("form_nuevo_jugador"):
            nombre_adm = st.text_input("Nombre")
            user_adm   = st.text_input("Usuario")
            crear_adm  = st.form_submit_button("Crear jugador (contraseña autogenerada)")
            if crear_adm:
                if not (nombre_adm.strip() and user_adm.strip()):
                    st.warning("Completá nombre y usuario.")
                else:
                    try:
                        existe = sb.table("jugadores").select("id").eq("username", user_adm.strip().lower()).execute()
                        if existe.data:
                            st.error("Ese usuario ya existe.")
                        else:
                            pwd_gen = _generar_password(8)
                            sb.table("jugadores").insert({
                                "nombre":         nombre_adm.strip(),
                                "username":       user_adm.strip().lower(),
                                "password_hash":  _hash_pwd(pwd_gen),
                                "password_plano": pwd_gen,
                            }).execute()
                            st.success(
                                f"Jugador creado. Usuario: `{user_adm.strip().lower()}` · "
                                f"Contraseña: `{pwd_gen}` (copiala ahora)."
                            )
                    except Exception as e:
                        st.error(f"Error al crear jugador: {e}")

        st.divider()

        # ── Reset total ───────────────────────────────────────────────────────
        st.subheader("🔴 Resetear lista completa de participantes")
        st.warning(
            "⚠️ Esto **elimina TODOS los jugadores y sus pronósticos**. "
            "La acción es irreversible."
        )

        if not st.session_state.confirmar_reset_all:
            if st.button("🗑️ Eliminar TODOS los participantes", type="secondary"):
                st.session_state.confirmar_reset_all = True
                st.rerun(scope="fragment")
        else:
            st.error("¿Estás seguro? Esta acción no se puede deshacer.")
            col_si, col_no = st.columns(2)
            with col_si:
                if st.button("✅ Sí, eliminar todo", type="primary"):
                    try:
                        # Borrar pronósticos primero (FK), luego jugadores
                        sb.table("pronosticos").delete().neq("id", 0).execute()
                        sb.table("jugadores").delete().neq("id", 0).execute()

                        # Verificación real con SELECT fresco (no confiar solo en
                        # que no haya habido excepción, por el mismo motivo que
                        # con los resultados: Supabase puede no tirar error aunque
                        # no borre nada, p.ej. por RLS o por FKs).
                        quedan = sb.table("jugadores").select("id").execute().data or []
                        if quedan:
                            st.error(
                                f"⚠️ Se ejecutó el borrado pero todavía quedan {len(quedan)} "
                                "jugadores en la base. Revisar RLS (policy de DELETE) o "
                                "restricciones de foreign key."
                            )
                        else:
                            st.session_state.confirmar_reset_all = False
                            st.toast("✅ Lista de participantes reseteada.", icon="🗑️")
                            st.rerun(scope="fragment")
                    except Exception as e:
                        st.error(f"Error al resetear: {e}")
                        st.exception(e)
            with col_no:
                if st.button("❌ Cancelar"):
                    st.session_state.confirmar_reset_all = False
                    st.rerun(scope="fragment")

        st.divider()

        # ── Marcar a TODOS como NO pagada la inscripción (masivo) ─────────────
        st.subheader("💸 Marcar a todos como NO pagada la inscripción")
        st.caption(
            "Pone `pagado = No` a **todos** los jugadores de una sola vez, en vez "
            "de tener que desmarcarlos uno por uno. Útil para arrancar una nueva "
            "instancia/mes del Prode desde cero en materia de pagos. No toca el "
            "estado de pausado/activo de nadie. Los pagos de Mercado Pago ya registrados "
            "quedan como \"usados\": no vuelven a habilitar a nadie automáticamente."
        )

        if not st.session_state.confirmar_marcar_no_pagado_todos:
            if st.button("💸 Marcar TODOS como NO pagado", type="secondary"):
                st.session_state.confirmar_marcar_no_pagado_todos = True
                st.rerun(scope="fragment")
        else:
            st.error(
                "¿Confirmás marcar a **todos** los jugadores como NO pagada la "
                "inscripción? Van a dejar de poder cargar boleta hasta que "
                "vuelvan a pagar (o hasta que los marques pagados de nuevo)."
            )
            col_mp_si, col_mp_no = st.columns(2)
            with col_mp_si:
                if st.button("✅ Sí, marcar a todos como NO pagado", type="primary"):
                    try:
                        sb.table("jugadores").update({"pagado": False}).neq("id", "00000000-0000-0000-0000-000000000000").execute()

                        # Verificación real con SELECT fresco
                        verif_pago = sb.table("jugadores").select("id, pagado").execute().data or []
                        aun_pagados = [f["id"] for f in verif_pago if f.get("pagado")]
                        if aun_pagados:
                            st.error(
                                "⚠️ Se ejecutó la acción pero los jugadores "
                                f"{aun_pagados} siguen marcados como pagados en la "
                                "base. Revisar RLS/triggers."
                            )
                        else:
                            st.session_state.confirmar_marcar_no_pagado_todos = False
                            st.toast("✅ Todos los jugadores quedaron como NO pagado.", icon="💸")
                            st.rerun(scope="fragment")
                    except Exception as e:
                        st.error(f"Error al actualizar los pagos: {e}")
                        st.exception(e)
            with col_mp_no:
                if st.button("❌ Cancelar", key="cancelar_marcar_no_pagado_todos"):
                    st.session_state.confirmar_marcar_no_pagado_todos = False
                    st.rerun(scope="fragment")

        st.divider()

        # ── Lista jugadores: editar nombre/usuario, ver/modificar contraseña, eliminar ──
        # Todo lo de acá abajo vive dentro de `tab_jugadores`, que a su vez está
        # dentro del bloque `if st.session_state.es_admin:` de la página → solo
        # el admin puede ver y usar estos controles.
        st.subheader("👥 Jugadores registrados")
        _foto_col_disponible = True
        try:
            jugadores_resp = (
                sb.table("jugadores")
                .select("id, nombre, username, password_plano, pagado, activo, alias_cbu, foto_base64")
                .order("nombre")
                .execute()
            )
            jugadores = jugadores_resp.data or []
        except Exception:
            # Fallback si todavía no se corrió el ALTER TABLE de foto_base64
            # (ver docstring al principio del archivo): no rompe la pestaña,
            # solo deshabilita la carga de foto hasta que se agregue la columna.
            _foto_col_disponible = False
            try:
                jugadores_resp = (
                    sb.table("jugadores")
                    .select("id, nombre, username, password_plano, pagado, activo, alias_cbu")
                    .order("nombre")
                    .execute()
                )
                jugadores = jugadores_resp.data or []
            except Exception as e:
                st.error(f"No se pudo listar jugadores: {e}")
                jugadores = []

        if not _foto_col_disponible:
            st.info(
                "📷 Para poder cargarle una foto a cada participante, corré una vez en "
                "Supabase: `ALTER TABLE jugadores ADD COLUMN foto_base64 text;`"
            )

        if not jugadores:
            st.info("Todavía no hay jugadores registrados.")
        else:
            _n_activos_pagos = sum(1 for j in jugadores if j.get("pagado") and j.get("activo", True))
            st.caption(f"🏆 Participantes habilitados para el pozo: **{_n_activos_pagos}** de {len(jugadores)} registrados")

            # ── Cálculo único (no por jugador) de ranking y aciertos por zona/fecha ──
            # Todo esto se calcula UNA sola vez acá afuera del loop, en memoria,
            # a partir de datos ya cargados/cacheados, para que abrir cada card
            # sea instantáneo (nada de golpear la base de nuevo por jugador).
            try:
                _todos_puntos = cargar_todos_los_puntos()
            except Exception as e:
                st.warning(f"No se pudieron cargar los puntos para el ranking: {e}")
                _todos_puntos = []

            _mes_lbl_adm = _mes_actual_boleta()[1]
            _fechas_mes = set(_fechas_del_mes(_mes_lbl_adm))

            st.caption(
                f"📊 **Datos de {_mes_lbl_adm.upper()}** (no del ranking general). Puntos = suma de lo "
                "ganado en cada partido de las fechas asignadas a este mes en la pestaña «Meses» "
                "(1 por acertar el signo, 3 por el marcador exacto). Solo entran jugadores con "
                "inscripción paga y activos. Mismos puntos = misma posición (1°, 2°, 2°, 4°…)."
            )
            if not _fechas_mes:
                st.warning(
                    f"No hay fechas asignadas a {_mes_lbl_adm} en la pestaña «Meses (Ranking)». "
                    "Asignalas ahí para que las cards muestren datos del mes."
                )

            _rk = _calcular_ranking(jugadores, _todos_puntos, _ids_partidos_de_fechas(partidos_db, _fechas_mes))
            _rk["mes"] = _mes_lbl_adm
            _rk["sin_fechas"] = not _fechas_mes

            _pron_por_jugador = {}  # jugador_id -> {partido_id: puntos}
            for _row in _todos_puntos:
                _pron_por_jugador.setdefault(_row.get("jugador_id"), {})[_row.get("partido_id")] = _row.get("puntos")

            # Partidos ya jugados por ZONA y por Fecha. Antes se agrupaba solo por
            # número de fecha mezclando zonas; en la Ligue 1 hay una sola
            # zona, así que el resumen es uno solo.
            _por_zona_adm, _zonas_orden_adm = agrupar_por_zona_fecha(partidos_db)
            _jugados_zf = {}  # zona -> fecha -> [partido_id jugados]
            for _z in _zonas_orden_adm:
                for _f in sorted(_por_zona_adm[_z].keys(), key=int):
                    if int(_f) not in _fechas_mes:
                        continue
                    _ids = [
                        p["id"] for p in _por_zona_adm[_z][_f]
                        if p.get("goles_local") is not None and p.get("goles_visitante") is not None
                    ]
                    if _ids:
                        _jugados_zf.setdefault(_z, {})[_f] = _ids

            for j in jugadores:
                _pago_ok = j.get("pagado")
                _esta_activo = j.get("activo", True)
                if not _esta_activo:
                    _icono_pago = "⏸️"
                elif _pago_ok:
                    _icono_pago = "✅"
                else:
                    _icono_pago = "🔴"
                # Igual que con las Fechas en "Cargar Resultados": se guarda en
                # session_state si este jugador estaba con el acordeón abierto,
                # para que no se cierre solo después de pagar/pausar/eliminar/etc.
                _exp_jugador_key = f"exp_open_jugador_{j['id']}"
                with st.expander(
                    f"{_icono_pago} {j['nombre']}  ·  @{j.get('username', '—')}",
                    expanded=st.session_state.get(_exp_jugador_key, False),
                    key=_exp_jugador_key,
                ):

                    # ── Card del MES: foto + posición + stats + resumen por zona ──
                    _foto_actual = (j.get("foto_base64") or "").strip() if _foto_col_disponible else ""
                    if not _esta_activo:
                        _tags_adm = '<span class="pc-tag">⏸️ Pausado</span>'
                    elif _pago_ok:
                        _tags_adm = '<span class="pc-tag pc-ok">💰 Inscripción paga</span>'
                    else:
                        _tags_adm = '<span class="pc-tag pc-bad">🔴 Sin pagar</span>'
                    if (j.get("alias_cbu") or "").strip():
                        _tags_adm += '<span class="pc-tag pc-ok">💸 Alias/CBU cargado</span>'
                    else:
                        _tags_adm += '<span class="pc-tag pc-warn">💸 Sin Alias/CBU</span>'

                    # Contenedor con key: permite pegar el ícono de subir foto
                    # al lado del círculo del avatar (CSS "st-key-cardbox_/fotoup_/fotodel_").
                    with st.container(key=f"cardbox_{j['id']}"):
                        st.markdown(
                            _card_participante_html(
                                nombre=j["nombre"],
                                username=j.get("username", "—"),
                                foto=_foto_actual,
                                rk=_rk,
                                jid=j["id"],
                                tags_html=_tags_adm,
                                zonas_html=_resumen_zonas_html(
                                    _pron_por_jugador.get(j["id"], {}), _jugados_zf, _zonas_orden_adm, _mes_lbl_adm
                                ),
                            ),
                            unsafe_allow_html=True,
                        )

                        if _foto_col_disponible:
                            # Contador para renovar la key del uploader después de
                            # guardar y no re-procesar el mismo archivo en bucle.
                            _foto_ctr_key = f"foto_up_ctr_{j['id']}"
                            _foto_ctr = st.session_state.get(_foto_ctr_key, 0)
                            _foto_nueva = st.file_uploader(
                                "Cambiar foto",
                                type=["png", "jpg", "jpeg"],
                                key=f"fotoup_{j['id']}_{_foto_ctr}",
                                label_visibility="collapsed",
                            )
                            if _foto_nueva is not None:
                                try:
                                    if _guardar_foto_jugador(j["id"], _procesar_foto_subida(_foto_nueva)):
                                        st.session_state[_foto_ctr_key] = _foto_ctr + 1
                                        st.toast(f"Foto de {j['nombre']} actualizada.", icon="📷")
                                        st.session_state[_exp_jugador_key] = True
                                        st.rerun(scope="fragment")
                                    else:
                                        st.error("⚠️ La foto no quedó guardada en la base. Revisar RLS (policy de UPDATE).")
                                except Exception as e:
                                    st.error(f"No se pudo guardar la foto: {e}")
                            if _foto_actual and st.button("✕", key=f"fotodel_{j['id']}", help="Quitar foto"):
                                _guardar_foto_jugador(j["id"], None)
                                st.session_state[_exp_jugador_key] = True
                                st.rerun(scope="fragment")

                    st.markdown("<hr style='opacity:0.08;margin:10px 0;'>", unsafe_allow_html=True)

                    # ── Estado de pago (marcar manual, ej. pagó en efectivo) ──
                    if _pago_ok:
                        st.success("💰 Inscripción pagada")
                        if st.button("↩️ Marcar como NO pagada", key=f"despagar_{j['id']}"):
                            sb.table("jugadores").update({"pagado": False}).eq("id", j["id"]).execute()
                            st.session_state[_exp_jugador_key] = True
                            st.rerun(scope="fragment")
                    else:
                        st.error("💰 Inscripción NO pagada")

                        if st.button("✅ Marcar como pagada (manual)", key=f"pagar_{j['id']}"):
                            sb.table("jugadores").update({"pagado": True}).eq("id", j["id"]).execute()
                            st.session_state[_exp_jugador_key] = True
                            st.rerun(scope="fragment")

                    # ── Alias/CBU para transferir el premio si gana ───────────
                    st.caption("💸 Alias / CBU para transferir el premio")
                    _alias_admin_actual = (j.get("alias_cbu") or "").strip()
                    if _alias_admin_actual:
                        st.code(_alias_admin_actual, language=None)
                    else:
                        st.caption("Todavía no cargó Alias/CBU.")
                    with st.form(f"form_alias_admin_{j['id']}"):
                        _nuevo_alias_admin = st.text_input(
                            "Corregir Alias/CBU", value=_alias_admin_actual,
                            key=f"alias_admin_{j['id']}",
                        )
                        if st.form_submit_button("💾 Guardar Alias/CBU"):
                            sb.table("jugadores").update(
                                {"alias_cbu": _nuevo_alias_admin.strip()}
                            ).eq("id", j["id"]).execute()
                            st.toast(f"Alias/CBU de {j['nombre']} actualizado.", icon="💾")
                            st.session_state[_exp_jugador_key] = True
                            st.rerun(scope="fragment")

                    # ── Ocultar/pausar manualmente (sin eliminar) ─────────────
                    # Útil si una fecha el jugador decide no participar: lo saca
                    # del pozo y del listado activo sin borrar su cuenta ni su
                    # historial.
                    if _esta_activo:
                        st.info("👁️ Visible y habilitado para participar")
                        if st.button("⏸️ Ocultar / pausar participante", key=f"pausar_{j['id']}"):
                            sb.table("jugadores").update({"activo": False}).eq("id", j["id"]).execute()
                            st.session_state[_exp_jugador_key] = True
                            st.rerun(scope="fragment")
                    else:
                        st.warning("⏸️ Oculto / pausado (no cuenta para el pozo, no puede jugar)")
                        if st.button("▶️ Reactivar participante", key=f"reactivar_{j['id']}"):
                            sb.table("jugadores").update({"activo": True}).eq("id", j["id"]).execute()
                            st.session_state[_exp_jugador_key] = True
                            st.rerun(scope="fragment")

                    st.markdown("<hr style='opacity:0.08;margin:10px 0;'>", unsafe_allow_html=True)

                    # ── Editar nombre y usuario ───────────────────────────────
                    with st.form(f"form_editar_{j['id']}"):
                        nuevo_nombre = st.text_input("Nombre", value=j["nombre"], key=f"nombre_{j['id']}")
                        nuevo_user   = st.text_input("Usuario", value=j.get("username", ""), key=f"user_{j['id']}")
                        guardar = st.form_submit_button("💾 Guardar cambios")
                        if guardar:
                            if not (nuevo_nombre.strip() and nuevo_user.strip()):
                                st.warning("Nombre y usuario no pueden quedar vacíos.")
                            else:
                                nuevo_user_norm = nuevo_user.strip().lower()
                                try:
                                    # Chequear que el usuario no esté en uso por OTRO jugador
                                    choque = (
                                        sb.table("jugadores")
                                        .select("id")
                                        .eq("username", nuevo_user_norm)
                                        .neq("id", j["id"])
                                        .execute()
                                    )
                                    if choque.data:
                                        st.error("Ese usuario ya lo está usando otro jugador.")
                                    else:
                                        sb.table("jugadores").update({
                                            "nombre":   nuevo_nombre.strip(),
                                            "username": nuevo_user_norm,
                                        }).eq("id", j["id"]).execute()
                                        st.cache_data.clear()
                                        st.toast("Datos actualizados.", icon="✅")
                                        st.session_state[_exp_jugador_key] = True
                                        st.rerun(scope="fragment")
                                except Exception as e:
                                    st.error(f"Error al actualizar: {e}")
                                    st.exception(e)

                    st.markdown("<hr style='opacity:0.08;margin:10px 0;'>", unsafe_allow_html=True)

                    # ── Ver contraseña actual ─────────────────────────────────
                    st.caption("🔑 Contraseña actual")
                    pwd_actual = j.get("password_plano")
                    if pwd_actual:
                        st.code(pwd_actual, language=None)
                    else:
                        st.caption(
                            "No disponible (se creó/reseteó antes de guardar la contraseña "
                            "en texto plano). Establecé una nueva abajo para poder verla."
                        )

                    # ── Modificar contraseña a una elegida por el admin ───────
                    with st.form(f"form_pwd_manual_{j['id']}"):
                        pwd_manual = st.text_input(
                            "Nueva contraseña (a elección)", key=f"pwd_manual_{j['id']}"
                        )
                        fijar = st.form_submit_button("✏️ Establecer esta contraseña")
                        if fijar:
                            if not pwd_manual.strip():
                                st.warning("Escribí una contraseña.")
                            else:
                                sb.table("jugadores").update({
                                    "password_hash":  _hash_pwd(pwd_manual.strip()),
                                    "password_plano": pwd_manual.strip(),
                                }).eq("id", j["id"]).execute()
                                st.toast(f"Contraseña de {j['nombre']} actualizada.", icon="🔑")
                                st.session_state[_exp_jugador_key] = True
                                st.rerun(scope="fragment")

                    # ── Resetear contraseña (autogenerada) ────────────────────
                    if st.button("🎲 Generar contraseña aleatoria", key=f"reset_{j['id']}"):
                        nueva_pwd = _generar_password(8)
                        sb.table("jugadores").update({
                            "password_hash":  _hash_pwd(nueva_pwd),
                            "password_plano": nueva_pwd,
                        }).eq("id", j["id"]).execute()
                        st.success(f"Nueva contraseña para **{j['nombre']}**: `{nueva_pwd}`")
                        st.session_state[_exp_jugador_key] = True
                        st.rerun(scope="fragment")

                    st.markdown("<hr style='opacity:0.08;margin:10px 0;'>", unsafe_allow_html=True)

                    # ── Eliminar jugador con confirmación inline ──────────────
                    if st.session_state.confirmar_eliminar_id == j["id"]:
                        st.markdown(f"**¿Eliminar {j['nombre']}?**")
                        col_si2, col_no2 = st.columns(2)
                        with col_si2:
                            if st.button("✅ Sí, eliminar", key=f"del_si_{j['id']}", use_container_width=True):
                                try:
                                    # Borrar pronósticos del jugador primero
                                    sb.table("pronosticos").delete().eq("jugador_id", j["id"]).execute()
                                    sb.table("jugadores").delete().eq("id", j["id"]).execute()

                                    # Verificación real con SELECT fresco
                                    sigue = (
                                        sb.table("jugadores")
                                        .select("id")
                                        .eq("id", j["id"])
                                        .execute()
                                        .data
                                    )
                                    if sigue:
                                        st.error(
                                            f"⚠️ Se ejecutó el borrado pero {j['nombre']} sigue "
                                            "en la base. Revisar RLS (policy de DELETE) o FKs."
                                        )
                                    else:
                                        st.session_state.confirmar_eliminar_id = None
                                        st.toast(f"Jugador {j['nombre']} eliminado.", icon="🗑️")
                                        st.session_state[_exp_jugador_key] = True
                                        st.rerun(scope="fragment")
                                except Exception as e:
                                    st.error(f"Error al eliminar: {e}")
                                    st.exception(e)
                        with col_no2:
                            if st.button("❌ No", key=f"del_no_{j['id']}", use_container_width=True):
                                st.session_state.confirmar_eliminar_id = None
                                st.session_state[_exp_jugador_key] = True
                                st.rerun(scope="fragment")
                    else:
                        if st.button("🗑️ Eliminar jugador", key=f"del_{j['id']}"):
                            st.session_state.confirmar_eliminar_id = j["id"]
                            st.session_state[_exp_jugador_key] = True
                            st.rerun(scope="fragment")


_tab_jugadores_fragment()

# ── Tab 3: ver/editar boleta de cualquier jugador ─────────────────────────
with tab_boletas:
    try:
        jugadores_resp2 = sb.table("jugadores").select("id, nombre").order("nombre").execute()
        jugadores2 = jugadores_resp2.data or []
    except Exception as e:
        st.error(f"No se pudo listar jugadores: {e}")
        jugadores2 = []

    if not jugadores2:
        st.info("Todavía no hay jugadores registrados.")
    else:
        nombres_map  = {j["nombre"]: j["id"] for j in jugadores2}
        nombre_sel   = st.selectbox("Ver boleta de:", list(nombres_map.keys()), key="sel_jugador_admin")
        jid_sel      = nombres_map[nombre_sel]
        editar_admin = st.checkbox("Permitir editar esta boleta como admin", value=False, key="chk_editar_admin")
        mostrar_boleta(jid_sel, nombre_sel, editable=editar_admin, key_ns=f"admin_{jid_sel}")


# ── Tab 4: asignar cada Fecha a un mes (para el ranking mensual) ───────────
with tab_meses:
    st.caption(
        "Asigná cada Fecha (jornada) al mes que corresponda. Esto se usa para "
        "mostrar un ranking separado por mes en la página de Ranking, además "
        "del ranking general."
    )

    _fechas_todas = sorted({p["fecha_numero"] for p in partidos_db if p.get("fecha_numero") is not None})

    if not _fechas_todas:
        st.info("Todavía no hay partidos/fechas cargados en el fixture.")
    else:
        try:
            _map_actual = sb.table("fecha_mes_map").select("fecha_numero, mes").execute().data or []
        except Exception as e:
            st.error(
                f"No se pudo leer la tabla `fecha_mes_map`: {e}\n\n"
                "¿Corriste el SQL que la crea? Revisá `supabase_prode.sql`."
            )
            _map_actual = []

        _mes_por_fecha = {r["fecha_numero"]: r["mes"] for r in _map_actual}
        _meses_existentes = sorted({m for m in _mes_por_fecha.values() if m})

        st.write("**Meses ya usados:**", ", ".join(_meses_existentes) if _meses_existentes else "—")
        st.markdown("<hr style='opacity:0.08;margin:10px 0;'>", unsafe_allow_html=True)

        with st.form("form_asignar_meses"):
            _nuevas_asignaciones = {}
            for _f in _fechas_todas:
                _valor_actual = _mes_por_fecha.get(_f, "")
                _nuevas_asignaciones[_f] = st.text_input(
                    f"Fecha {_f} → mes",
                    value=_valor_actual,
                    placeholder="Ej: Agosto 2026",
                    key=f"mes_fecha_{_f}",
                )
            _guardar_meses = st.form_submit_button("💾 Guardar asignación de meses", use_container_width=True)

        if _guardar_meses:
            try:
                for _f, _mes_val in _nuevas_asignaciones.items():
                    _mes_val = (_mes_val or "").strip()
                    if _mes_val:
                        sb.table("fecha_mes_map").upsert(
                            {"fecha_numero": _f, "mes": _mes_val}, on_conflict="fecha_numero"
                        ).execute()
                    else:
                        sb.table("fecha_mes_map").delete().eq("fecha_numero", _f).execute()
                st.success("✅ Asignación de meses guardada.")
                st.rerun()
            except Exception as e:
                st.error(f"No se pudo guardar: {e}")

