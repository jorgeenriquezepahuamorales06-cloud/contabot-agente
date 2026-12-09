"""Genera el grafo DESDE EL CÓDIGO (captura obligatoria de la sección 2).

Uso: python ver_grafo.py
Crea docs/grafo.mmd (texto Mermaid: pégalo en https://mermaid.live) y, si hay internet, docs/grafo.png.
"""
import sys

from agente.config import RAIZ
from agente.grafo import construir

if __name__ == "__main__":
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
    dibujo = construir().compile().get_graph()
    mermaid = dibujo.draw_mermaid()
    destino = RAIZ / "docs"
    destino.mkdir(exist_ok=True)
    (destino / "grafo.mmd").write_text(mermaid, encoding="utf-8")
    print(mermaid)
    print("  Guardado en docs/grafo.mmd")
    try:
        (destino / "grafo.png").write_bytes(dibujo.draw_mermaid_png())
        print("  Imagen en docs/grafo.png")
    except Exception as e:
        print(f"  No pude crear el PNG ({type(e).__name__}); pega docs/grafo.mmd en https://mermaid.live")
