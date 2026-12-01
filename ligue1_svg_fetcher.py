# Script para descargar automáticamente los escudos oficiales en formato SVG vectorizado
# de la Ligue 1 McDonald's y sus 18 clubes en tu repositorio local.

import os
import urllib.request

LIGUE1_SVG_LOGOS = {
    "Ligue_1_McDonalds": "https://upload.wikimedia.org/wikipedia/commons/4/44/Ligue_1_logo_2024.svg",
    "Paris_Saint_Germain": "https://upload.wikimedia.org/wikipedia/en/a/a7/Paris_Saint-Germain_F.C..svg",
    "Olympique_de_Marseille": "https://upload.wikimedia.org/wikipedia/commons/d/d8/Olympique_Marseille_logo.svg",
    "Olympique_Lyonnais": "https://upload.wikimedia.org/wikipedia/en/c/c6/Olympique_Lyonnais.svg",
    "AS_Monaco": "https://upload.wikimedia.org/wikipedia/en/b/ba/AS_Monaco_FC.svg",
    "Lille_OSC": "https://upload.wikimedia.org/wikipedia/fr/6/62/Logo_LOSC_Lille_2018.svg",
    "OGC_Nice": "https://upload.wikimedia.org/wikipedia/en/2/26/OGC_Nice_logo.svg",
    "RC_Lens": "https://upload.wikimedia.org/wikipedia/en/c/cc/RC_Lens_logo.svg",
    "Stade_Rennais": "https://upload.wikimedia.org/wikipedia/en/9/9e/Stade_Rennais_FC.svg",
    "Stade_Brestois_29": "https://upload.wikimedia.org/wikipedia/fr/1/14/Logo_Stade_Brestois_29_2010.svg",
    "Toulouse_FC": "https://upload.wikimedia.org/wikipedia/en/8/8b/Toulouse_FC_logo.svg",
    "RC_Strasbourg": "https://upload.wikimedia.org/wikipedia/commons/8/80/Racing_Club_de_Strasbourg_Alsace_logo.svg",
    "AJ_Auxerre": "https://upload.wikimedia.org/wikipedia/commons/2/20/Logo_AJ_Auxerre.svg",
    "Angers_SCO": "https://upload.wikimedia.org/wikipedia/commons/d/d4/Logo_Angers_SCO_2021.svg",
    "Le_Havre_AC": "https://upload.wikimedia.org/wikipedia/en/7/7b/Le_Havre_AC_logo.svg",
    "FC_Lorient": "https://upload.wikimedia.org/wikipedia/en/1/1a/FC_Lorient_logo.svg",
    "Paris_FC": "https://upload.wikimedia.org/wikipedia/fr/5/52/Logo_Paris_FC_2011.svg",
    "ES_Troyes_AC": "https://upload.wikimedia.org/wikipedia/commons/b/bf/ESTAC_Troyes_Logo.svg",
    "Le_Mans_FC": "https://upload.wikimedia.org/wikipedia/fr/5/5b/Logo_Le_Mans_FC_2010.svg"
}

def download_logos(output_dir="svg_logos"):
    os.makedirs(output_dir, exist_ok=True)
    headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'}
    
    print(f"Descargando escudos vectoriales SVG en '{output_dir}/'...")
    for name, url in LIGUE1_SVG_LOGOS.items():
        file_path = os.path.join(output_dir, f"{name}.svg")
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req) as response, open(file_path, 'wb') as out_file:
                out_file.write(response.read())
            print(f" [✓] {name}.svg")
        except Exception as e:
            print(f" [X] Error al descargar {name}: {e}")

if __name__ == "__main__":
    download_logos()
