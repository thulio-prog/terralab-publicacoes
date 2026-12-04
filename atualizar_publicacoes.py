#!/usr/bin/env python3
"""
Busca no OpenAlex trabalhos que mencionam TerraME / TerraPlanner e os adiciona
em publicacoes.json com status "pendente". Só usa a biblioteca padrão do Python.

Fluxo de curadoria (edite o campo "status" no JSON):
  pendente  -> encontrado automaticamente, ainda não aparece no site
  aprovado  -> aparece no site
  rejeitado -> nunca mais volta a ser sugerido (falso positivo)
"""
import json
import os
import re
import time
import unicodedata
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

ARQ = Path(__file__).with_name("publicacoes.json")
EMAIL = "contato@terralab.ufop.br"  # só vai no User-Agent, para identificar o robô
CHAVE = os.environ.get("OPENALEX_API_KEY", "")  # chave gratuita do OpenAlex (segredo do GitHub)
API = "https://api.openalex.org/works"
BUSCAS = {"TerraME": "terrame", "TerraPlanner": "terraplanner"}
MAX_PAGINAS = 5  # 5 x 100 = até 500 resultados por termo, já ordenados por relevância

TIPOS = {
    "article": "Artigo em periódico",
    "book-chapter": "Capítulo de livro",
    "book": "Livro",
    "dissertation": "Dissertação / tese",
    "preprint": "Preprint",
    "report": "Relatório",
    "dataset": "Conjunto de dados",
}


def norm(s):
    s = unicodedata.normalize("NFD", (s or "").lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def chave_doi(doi):
    return (doi or "").lower().replace("https://doi.org/", "").strip()


def get_json(url, tentativas=3):
    req = urllib.request.Request(url, headers={"User-Agent": f"terralab-publicacoes ({EMAIL})"})
    for i in range(tentativas):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except Exception as e:  # rede instável, 429 etc.
            if i == tentativas - 1:
                raise
            time.sleep(3 * (i + 1))


def buscar(termo):
    """Percorre todas as páginas de resultados (paginação por cursor)."""
    cursor = "*"
    for pagina in range(1, MAX_PAGINAS + 1):
        if not cursor:
            break
        qs = urllib.parse.urlencode({
            "search": termo, "per-page": 100, "cursor": cursor, "api_key": CHAVE,
        })
        d = get_json(f"{API}?{qs}")
        total = d.get("meta", {}).get("count", "?")
        print(f"  '{termo}': página {pagina} (total no OpenAlex: {total})", flush=True)
        yield from d.get("results", [])
        cursor = d.get("meta", {}).get("next_cursor")


def autor_abnt(nome):
    p = nome.split()
    if len(p) < 2:
        return nome.upper()
    return f"{p[-1].upper()}, " + " ".join(x[0].upper() + "." for x in p[:-1])


def montar(w, plat):
    autores = [a["author"]["display_name"] for a in w.get("authorships", []) if a.get("author")]
    loc = w.get("primary_location") or {}
    fonte = (loc.get("source") or {}).get("display_name") or ""
    bib = w.get("biblio") or {}
    veiculo = fonte
    if bib.get("volume"):
        veiculo += f", vol. {bib['volume']}"
    if bib.get("first_page"):
        pg = bib["first_page"] + (f"–{bib['last_page']}" if bib.get("last_page") else "")
        veiculo += f", p. {pg}"
    doi = w.get("doi") or ""
    ano = w.get("publication_year")
    titulo = (w.get("title") or "").strip()

    # citação ABNT simplificada (até 3 autores; acima disso, "et al.")
    if len(autores) > 3:
        aut_abnt = autor_abnt(autores[0]) + " et al."
    else:
        aut_abnt = "; ".join(autor_abnt(a) for a in autores)
    citacao = f"{aut_abnt}. {titulo}. {veiculo}, {ano}." if aut_abnt else f"{titulo}. {veiculo}, {ano}."
    if doi:
        citacao += f" DOI: {doi}."

    return {
        "plat": plat,
        "tipo": TIPOS.get(w.get("type"), "Outro"),
        "ano": ano,
        "titulo": titulo,
        "autores": ", ".join(autores[:6]) + (" et al." if len(autores) > 6 else ""),
        "veiculo": veiculo,
        "link": doi or loc.get("landing_page_url") or w.get("id"),
        "doi": doi,
        "citacao": citacao,
        "status": "pendente",
        "encontrado_em": date.today().isoformat(),
    }


def main():
    if not CHAVE:
        raise SystemExit("Falta a variável OPENALEX_API_KEY (veja o segredo do GitHub).")
    lista = json.loads(ARQ.read_text(encoding="utf-8")) if ARQ.exists() else []
    vistos = set()
    for t in lista:  # inclui os rejeitados, para não voltarem
        vistos.add(norm(t.get("titulo")))
        if t.get("doi"):
            vistos.add(chave_doi(t["doi"]))

    novos = []
    for plat, termo in BUSCAS.items():
        print(f"Buscando {plat}...", flush=True)
        for w in buscar(termo):
            if not w.get("title"):
                continue
            ks = {norm(w["title"])}
            if w.get("doi"):
                ks.add(chave_doi(w["doi"]))
            if ks & vistos:
                continue
            vistos |= ks
            novos.append(montar(w, plat))

    lista.extend(novos)
    ARQ.write_text(json.dumps(lista, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{len(novos)} novo(s) pendente(s) de revisão; total no arquivo: {len(lista)}")
    for n in novos:
        print(f" - [{n['plat']}] {n['ano']} {n['titulo']}")


if __name__ == "__main__":
    main()
