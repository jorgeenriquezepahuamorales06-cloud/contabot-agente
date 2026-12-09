"""Corre la tabla de 9 casos (3 normales, 3 límite, 3 de error) y guarda los resultados.

Uso:
  python probar.py                          # los 9 casos, 1 vez cada uno
  python probar.py --repeticiones 3         # repite cada caso para ver si el resultado es estable
  python probar.py --solo N2,E1             # solo algunos casos

Cada ejecución queda en LangSmith con etiquetas (tipo y id del caso) y metadatos (caso, repetición,
versión), así puedes filtrar las trazas por caso. Los resultados se guardan en pruebas/resultados_<fecha>.csv.
Ojo: N2 y E2 escriben de verdad en Supabase y mandan correo (con los datos sintéticos del caso).
"""
import argparse
import csv
import sys
from collections import Counter
from datetime import datetime

from agente import config
from agente.casos import correr_caso, leer_casos, mensajes_de
from agente.grafo import crear_grafo

CASOS = config.RAIZ / "pruebas" / "casos_prueba.csv"


def herramienta_ok(esperada: str, usadas: list[str]) -> bool:
    opciones = [o.strip() for o in (esperada or "").split("|") if o.strip()]
    return any((o == "ninguna" and not usadas) or o in usadas for o in opciones) if opciones else True


def url_traza(run_id: str | None) -> str:
    if not run_id or not config.TRAZAS:
        return run_id or ""
    import time
    import warnings
    from langchain_core.tracers.langchain import wait_for_all_tracers
    from langsmith.run_trees import get_cached_client
    wait_for_all_tracers()
    for intento in range(4):                      # LangSmith puede tardar unos segundos en indexar la traza
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                return get_cached_client().read_run(run_id).url or run_id
        except Exception:
            time.sleep(2 * (intento + 1))
    return run_id


def main():
    p = argparse.ArgumentParser(description="Tabla de 9 casos de ContaBot")
    p.add_argument("--repeticiones", type=int, default=1)
    p.add_argument("--solo", default="", help="ids separados por coma, por ejemplo N1,E2")
    a = p.parse_args()
    config.revisar_llaves()
    grafo = crear_grafo()
    casos = leer_casos(CASOS)
    if a.solo:
        casos = [c for c in casos if c["id"] in {x.strip() for x in a.solo.split(",")}]
    filas = []
    for caso in casos:
        corridas = []
        for rep in range(1, a.repeticiones + 1):
            print(f"  {caso['id']} ({caso['tipo']}) · repetición {rep}/{a.repeticiones} …", flush=True)
            r = correr_caso(grafo, mensajes_de(caso), caso["accion_asesor"], caso["preparacion"],
                            etiquetas=[caso["tipo"], caso["id"]],
                            metadatos={"caso": caso["id"], "tipo": caso["tipo"], "repeticion": rep})
            corridas.append(r)
        firmas = Counter((",".join(r["herramientas"]), r["intencion"], r["estatus_solicitud"]) for r in corridas)
        primera = corridas[0]
        ok = herramienta_ok(caso["herramienta_esperada"], primera["herramientas"])
        filas.append({
            "id": caso["id"], "tipo": caso["tipo"], "requisito": caso["requisito"], "entrada": caso["mensajes"],
            "esperado": caso["esperado"], "obtenido": primera["respuesta"],
            "herramientas_llamadas": ", ".join(primera["herramientas"]) or "ninguna",
            "herramienta_esperada": caso["herramienta_esperada"], "herramienta_ok": "sí" if ok else "NO",
            "intencion": primera["intencion"], "bloqueos": "; ".join(primera["bloqueos"]),
            "estatus_solicitud": primera["estatus_solicitud"],
            "traza": " ".join(url_traza(x) for x in primera["run_ids"]),
            "estable": f"{firmas.most_common(1)[0][1]}/{len(corridas)} iguales",
            "ajuste_realizado": "",
        })
        print(f"     -> herramientas: {filas[-1]['herramientas_llamadas']} | intención: {primera['intencion']} | "
              f"estatus: {primera['estatus_solicitud'] or '-'} | estable: {filas[-1]['estable']}")
        print(f"     -> {primera['respuesta'][:160]}")
    salida = config.RAIZ / "pruebas" / f"resultados_{datetime.now():%Y%m%d_%H%M%S}.csv"
    with salida.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(filas[0].keys()))
        w.writeheader()
        w.writerows(filas)
    print(f"\n  Resultados en {salida.relative_to(config.RAIZ)} (ábrelo en Excel y llena la columna ajuste_realizado).")


if __name__ == "__main__":
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
    main()
