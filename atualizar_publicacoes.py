#!/usr/bin/env python3
"""
Busca no OpenAlex trabalhos que usam ou citam TerraME / TerraPlanner e os adiciona em
publicacoes.json com status "pendente". Só usa a biblioteca padrão do Python.

Como reduzimos os falsos positivos:
  1. Trabalhos que CITAM os artigos de referência (REFERENCIAS)  -> confiança "alta"
  2. Trabalhos com o termo EXATO no título ou no resumo           -> confiança "alta"
  3. Trabalhos em que o termo só aparece no texto completo        -> confiança "baixa"
     (ficam de fora, a menos que INCLUIR_BAIXA = True)
  4. Cada trabalho recebe uma "secao": "proprio" (o Prof. Carneiro é autor) ou "citacao"
     (outros grupos que citam/usam as plataformas).
  5. Tipos irrelevantes (errata, parecer, etc.), anos antigos e títulos em EXCLUIR_TITULO
     são descartados.

Curadoria (campo "status" no JSON):  pendente -> aprovado | rejeitado
Rejeitados nunca voltam. O arquivo pendentes.md lista o que falta revisar.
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

PASTA = Path(__file__).parent
ARQ = PASTA / "publicacoes.json"
REVISAO = PASTA / "pendentes.md"
EMAIL = "contato@terralab.ufop.br"  # só vai no User-Agent, para identificar o robô
CHAVE = os.environ.get("OPENALEX_API_KEY", "")  # chave gratuita do OpenAlex (segredo do GitHub)
API = "https://api.openalex.org/works"

# ======================= REGRAS (ajuste à vontade) =======================
BUSCAS = {"TerraME": "terrame", "TerraPlanner": "terraplanner"}
# Palavra exata que precisa aparecer no título/resumo para valer como "alta":
TERMOS = {"TerraME": r"\bterrame\b", "TerraPlanner": r"\bterra\s?planner\b"}
# DOIs dos artigos de referência: quem os cita entra como "alta" (sem DOI? deixe a lista vazia)
REFERENCIAS = {
    "TerraME": ["10.1016/j.envsoft.2013.03.002"],
    "TerraPlanner": [],
}
AUTOR_NOME = "Tiago Garcia de Senna Carneiro"   # busca os trabalhos dele sobre as plataformas
AUTOR_ID = ""                  # opcional: fixe aqui o ID do OpenAlex (ex.: "A5012345678") se o robô escolher a pessoa errada
INCLUIR_BAIXA = False          # True = também traz quem só menciona o termo no texto completo
ANO_MIN = 2000                 # ignora trabalhos anteriores a este ano
TIPOS_IGNORADOS = {"peer-review", "paratext", "erratum", "retraction"}
EXCLUIR_TITULO = []            # ex.: [r"\bterra me\b", r"horoscope"]  (regex, sem diferenciar maiúsculas)
MAX_PAGINAS = 5                # 5 x 100 = até 500 resultados por busca
# =========================================================================

ORDEM = {"alta": 2, "baixa": 1}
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
        except Exception:  # rede instável, 429 etc.
            if i == tentativas - 1:
                raise
            time.sleep(3 * (i + 1))


def paginar(params, rotulo):
    """Percorre as páginas de resultados (paginação por cursor)."""
    cursor = "*"
    for pagina in range(1, MAX_PAGINAS + 1):
        if not cursor:
            break
        qs = urllib.parse.urlencode({**params, "per-page": 100, "cursor": cursor, "api_key": CHAVE})
        d = get_json(f"{API}?{qs}")
        total = d.get("meta", {}).get("count", "?")
        print(f"  {rotulo}: página {pagina} (total no OpenAlex: {total})", flush=True)
        yield from d.get("results", [])
        cursor = d.get("meta", {}).get("next_cursor")


def id_openalex(doi):
    try:
        d = get_json(f"{API}/doi:{doi}?" + urllib.parse.urlencode({"api_key": CHAVE}))
        return d["id"].rsplit("/", 1)[-1]
    except Exception as e:
        print(f"  aviso: não achei o artigo de referência {doi} ({e})")
        return None


def resolver_autor():
    """Descobre o ID do Prof. Carneiro no OpenAlex e mostra quem foi escolhido (confira no log!)."""
    if AUTOR_ID:
        return AUTOR_ID
    try:
        d = get_json("https://api.openalex.org/authors?" +
                     urllib.parse.urlencode({"search": AUTOR_NOME, "api_key": CHAVE}))
        r = d["results"][0]
        inst = ", ".join(i["display_name"] for i in (r.get("last_known_institutions") or [])) or "sem instituição"
        print(f"  autor escolhido: {r['display_name']} ({inst}), {r.get('works_count')} trabalhos, id {r['id']}")
        return r["id"].rsplit("/", 1)[-1]
    except Exception as e:
        print(f"  aviso: não consegui identificar o autor ({e}); tudo será classificado como citação")
        return None


def ids_autores(w):
    return {((a.get("author") or {}).get("id") or "").rsplit("/", 1)[-1] for a in w.get("authorships", [])}


def resumo(w):
    """O OpenAlex entrega o resumo como índice invertido; aqui remontamos o texto."""
    pos = {}
    for palavra, ps in (w.get("abstract_inverted_index") or {}).items():
        for p in ps:
            pos[p] = palavra
    return " ".join(pos[k] for k in sorted(pos))


def classificar_texto(w, plat):
    padrao = re.compile(TERMOS[plat], re.I)
    if padrao.search(w.get("title") or ""):
        return "alta", "termo no título"
    if padrao.search(resumo(w)):
        return "alta", "termo no resumo"
    return "baixa", "só aparece no texto completo (não confirmado no título/resumo)"


def aceitar(w):
    if not (w.get("title") or "").strip():
        return False
    if w.get("type") in TIPOS_IGNORADOS:
        return False
    ano = w.get("publication_year")
    if ano and ano < ANO_MIN:
        return False
    return not any(re.search(p, w["title"], re.I) for p in EXCLUIR_TITULO)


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


def escrever_revisao(lista):
    pend = [t for t in lista if t.get("status") == "pendente"]
    pend.sort(key=lambda t: (-ORDEM.get(t.get("confianca", "baixa"), 1), -(t.get("ano") or 0)))
    linhas = [
        f"# Pendentes de revisão ({len(pend)})", "",
        'Edite o campo `status` em `publicacoes.json`: `"aprovado"` ou `"rejeitado"`. '
        "Os de confiança **alta** vêm primeiro.", "",
    ]
    for t in pend:
        linhas.append(
            f"- **[{t.get('confianca', '?')}]** {t.get('ano')} · {t['plat']} · {t.get('secao', '?')} · "
            f"[{t['titulo']}]({t.get('link', '')}) — {t.get('motivo', '')}"
        )
    REVISAO.write_text("\n".join(linhas) + "\n", encoding="utf-8")


def main():
    if not CHAVE:
        raise SystemExit("Falta a variável OPENALEX_API_KEY (veja o segredo do GitHub).")
    lista = json.loads(ARQ.read_text(encoding="utf-8")) if ARQ.exists() else []

    cands = {}  # título normalizado -> melhor candidato desta rodada
    print("Identificando o autor...", flush=True)
    autor = resolver_autor()

    def registrar(w, plat, conf, motivo):
        it = montar(w, plat)
        it["confianca"], it["motivo"] = conf, motivo
        it["secao"] = "proprio" if autor and autor in ids_autores(w) else "citacao"
        k = norm(it["titulo"])
        if k not in cands or ORDEM[conf] > ORDEM[cands[k]["confianca"]]:
            cands[k] = it

    descartados_baixa = 0
    for plat, termo in BUSCAS.items():
        # 1) quem cita os artigos de referência
        for doi in REFERENCIAS.get(plat, []):
            print(f"Buscando citações de {doi}...", flush=True)
            wid = id_openalex(doi)
            if wid:
                for w in paginar({"filter": f"cites:{wid}"}, "citações"):
                    if aceitar(w):
                        registrar(w, plat, "alta", f"cita o artigo de referência do {plat}")
        # 2) trabalhos do próprio Prof. Carneiro que mencionam a plataforma
        if autor:
            print(f"Buscando trabalhos de {AUTOR_NOME} sobre {plat}...", flush=True)
            for w in paginar({"filter": f"authorships.author.id:{autor}", "search": termo}, f"autor/{termo}"):
                if aceitar(w):
                    conf, motivo = classificar_texto(w, plat)
                    if conf == "alta":
                        registrar(w, plat, conf, motivo)
        # 3) busca por texto, com checagem do termo exato
        print(f"Buscando '{termo}' no texto...", flush=True)
        for w in paginar({"search": termo}, termo):
            if not aceitar(w):
                continue
            conf, motivo = classificar_texto(w, plat)
            if conf == "baixa" and not INCLUIR_BAIXA:
                descartados_baixa += 1
                continue
            registrar(w, plat, conf, motivo)

    indice = {}
    for t in lista:  # inclui rejeitados, para não voltarem
        indice[norm(t.get("titulo"))] = t
        if t.get("doi"):
            indice[chave_doi(t["doi"])] = t

    novos, atualizados = [], 0
    reconfirmados = set()
    for it in cands.values():
        ex = indice.get(norm(it["titulo"])) or (indice.get(chave_doi(it["doi"])) if it["doi"] else None)
        if ex:
            reconfirmados.add(id(ex))
            if "secao" not in ex:
                ex["secao"] = it["secao"]
            if ex.get("status") == "pendente" and ORDEM[it["confianca"]] > ORDEM.get(ex.get("confianca"), 0):
                ex["confianca"], ex["motivo"] = it["confianca"], it["motivo"]
                atualizados += 1
            continue
        novos.append(it)

    # itens antigos sem "secao": se o sobrenome Carneiro aparece nos autores, é trabalho do TerraLAB
    for t in lista:
        if "secao" not in t:
            t["secao"] = "proprio" if re.search(r"carneiro", t.get("autores", ""), re.I) else "citacao"

    # pendentes antigos (de antes das regras) que não foram reconfirmados ficam marcados como "baixa"
    for t in lista:
        if t.get("status") == "pendente" and "confianca" not in t and id(t) not in reconfirmados:
            t["confianca"] = "baixa"
            t["motivo"] = "não confirmado no título/resumo nem por citação"

    lista.extend(novos)
    ARQ.write_text(json.dumps(lista, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    escrever_revisao(lista)
    print(f"{len(novos)} novo(s) pendente(s); {atualizados} reclassificado(s); "
          f"{descartados_baixa} descartado(s) por baixa confiança; total no arquivo: {len(lista)}")
    for n in novos:
        print(f" - [{n['confianca']}] [{n['plat']}] {n['ano']} {n['titulo']}")


if __name__ == "__main__":
    main()
