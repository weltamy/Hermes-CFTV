# -*- coding: utf-8 -*-
import os
import logging
from datetime import datetime
from flask import Blueprint, render_template, request, redirect, url_for, flash, send_file
from flask_login import login_required

bp = Blueprint("midia", __name__)
from ..database import get_db
from ..utils import (texto_limpo, to_int_seguro, salvar_imagem_indexada,
                      contar_imagens_ativas_por_codigo_categoria,
                      _validar_arquivo_imagem,
                      resolver_caminho_imagem,
                      CATEGORIAS_IMAGEM, EXTENSOES_IMAGEM_PERMITIDAS,
                      pasta_da_categoria, ITENS_POR_PAGINA, MAX_IMAGENS_POR_CODIGO_CATEGORIA)

logger = logging.getLogger("hermes")

# ── Filtro de pendencia ───────────────────────────────────────────────────────
# A listagem normal parte de image_bank e por isso so enxerga imagens que
# EXISTEM -- um DVR sem nenhuma imagem nunca aparece, com nenhum filtro. Para
# responder "quem esta faltando" a consulta tem de partir de dvrs e usar
# NOT EXISTS sobre image_bank. Quando um destes filtros esta ativo, a tabela
# passa a listar DVRs em vez de imagens.
PENDENCIAS = {
    "sem_print":   "DVRs sem print_antigo",
    "sem_noturna": "DVRs sem imagem_noturna",
    "sem_ambas":   "DVRs sem nenhuma das duas",
}

_FALTA_PRINT = ("NOT EXISTS (SELECT 1 FROM image_bank ib WHERE ib.codigo = d.codigo"
                " AND ib.categoria = 'print_antigo' AND ib.ativo = 1)")
_FALTA_NOTURNA = ("NOT EXISTS (SELECT 1 FROM image_bank ib WHERE ib.codigo = d.codigo"
                  " AND ib.categoria = 'imagem_noturna' AND ib.ativo = 1)")
# dvrs pode ter mais de uma linha por codigo; mantem so a de menor id, mesmo
# critterio do "ORDER BY id LIMIT 1" usado no resto do projeto.
_UMA_LINHA_POR_CODIGO = ("d.id = (SELECT MIN(x.id) FROM dvrs x"
                         " WHERE x.codigo = d.codigo AND x.ativo = 1)")


def _consultar_pendentes(db, pendencia, busca, pagina):
    if pendencia == "sem_print":
        cond = _FALTA_PRINT
    elif pendencia == "sem_noturna":
        cond = _FALTA_NOTURNA
    else:
        cond = f"{_FALTA_PRINT} AND {_FALTA_NOTURNA}"

    where = f"WHERE d.ativo = 1 AND {_UMA_LINHA_POR_CODIGO} AND {cond}"
    params = []
    if busca:
        where += " AND d.codigo LIKE ?"
        params.append(f"%{busca}%")

    total = db.execute(f"SELECT COUNT(*) FROM dvrs d {where}", params).fetchone()[0] or 0
    offset = (pagina - 1) * ITENS_POR_PAGINA
    rows = db.execute(
        f"SELECT d.id, d.codigo, d.ip, d.nome_local, d.cliente, d.modelo,"
        f" {_FALTA_PRINT} AS falta_print, {_FALTA_NOTURNA} AS falta_noturna"
        f" FROM dvrs d {where} ORDER BY d.codigo LIMIT ? OFFSET ?",
        params + [ITENS_POR_PAGINA, offset],
    ).fetchall()
    return rows, total


@bp.route("/imagens")
@login_required
def imagens():
    db        = get_db()
    busca     = texto_limpo(request.args.get("q"))
    categoria = texto_limpo(request.args.get("categoria"))
    pendencia = texto_limpo(request.args.get("pendencia"))
    if pendencia not in PENDENCIAS:
        pendencia = ""
    pagina    = max(1, to_int_seguro(request.args.get("page"), 1))
    offset    = (pagina - 1) * ITENS_POR_PAGINA

    total_dvrs_ativos = db.execute(
        "SELECT COUNT(DISTINCT codigo) FROM dvrs WHERE ativo = 1"
    ).fetchone()[0] or 0

    codigos_print = db.execute(
        "SELECT COUNT(DISTINCT ib.codigo) FROM image_bank ib"
        " INNER JOIN dvrs d ON d.codigo = ib.codigo AND d.ativo = 1"
        " WHERE ib.categoria = 'print_antigo' AND ib.ativo = 1"
    ).fetchone()[0] or 0

    codigos_noturna = db.execute(
        "SELECT COUNT(DISTINCT ib.codigo) FROM image_bank ib"
        " INNER JOIN dvrs d ON d.codigo = ib.codigo AND d.ativo = 1"
        " WHERE ib.categoria = 'imagem_noturna' AND ib.ativo = 1"
    ).fetchone()[0] or 0

    pct_print   = round(codigos_print   / total_dvrs_ativos * 100, 1) if total_dvrs_ativos else 0
    pct_noturna = round(codigos_noturna / total_dvrs_ativos * 100, 1) if total_dvrs_ativos else 0

    if pendencia:
        # Modo pendencia: a tabela lista DVRs faltantes, nao imagens
        rows, total_rows = _consultar_pendentes(db, pendencia, busca, pagina)
        imagens_rows, pendentes = [], rows
    else:
        where  = "WHERE ib.ativo = 1"
        params = []
        if busca:
            where += " AND ib.codigo LIKE ?"
            params.append(f"%{busca}%")
        if categoria in CATEGORIAS_IMAGEM:
            where += " AND ib.categoria = ?"
            params.append(categoria)

        total_rows = db.execute(f"SELECT COUNT(*) FROM image_bank ib {where}", params).fetchone()[0] or 0
        imagens_rows = db.execute(
            f"SELECT * FROM image_bank ib {where} ORDER BY ib.criado_em DESC LIMIT ? OFFSET ?",
            params + [ITENS_POR_PAGINA, offset],
        ).fetchall()
        pendentes = []

    total_paginas = max(1, (total_rows + ITENS_POR_PAGINA - 1) // ITENS_POR_PAGINA)

    return render_template(
        "imagens.html", imagens=imagens_rows, busca=busca, categoria=categoria,
        pendencia=pendencia, pendentes=pendentes,
        pendencia_titulo=PENDENCIAS.get(pendencia, ""),
        pagina=pagina, total_paginas=total_paginas, total_registros=total_rows,
        inicio_registros=(0 if total_rows == 0 else offset + 1),
        fim_registros=min(offset + ITENS_POR_PAGINA, total_rows),
        total_dvrs_ativos=total_dvrs_ativos,
        codigos_print=codigos_print, codigos_noturna=codigos_noturna,
        pct_print=pct_print, pct_noturna=pct_noturna,
        sem_print=total_dvrs_ativos - codigos_print,
        sem_noturna=total_dvrs_ativos - codigos_noturna,
    )


@bp.route("/imagens/arquivo/<int:id>")
@login_required
def imagem_arquivo(id):
    db  = get_db()
    row = db.execute("SELECT * FROM image_bank WHERE id = ?", (id,)).fetchone()
    if not row:
        flash("Imagem nao encontrada.")
        return redirect(url_for("midia.imagens"))
    caminho = resolver_caminho_imagem(row)
    if not caminho or not os.path.exists(caminho):
        flash("Arquivo da imagem nao encontrado no disco.")
        return redirect(url_for("midia.imagens"))
    ext = os.path.splitext(caminho)[1].lower()
    if ext not in EXTENSOES_IMAGEM_PERMITIDAS:
        return redirect(url_for("midia.imagens"))
    return send_file(os.path.abspath(caminho))


@bp.route("/imagens/excluir/<int:id>", methods=["POST"])
@login_required
def excluir_imagem(id):
    db  = get_db()
    # Preserva os filtros ativos para retornar à mesma pesquisa após excluir
    q         = texto_limpo(request.form.get("q"))
    categoria = texto_limpo(request.form.get("categoria"))
    pagina    = request.form.get("page", "1")

    def _redirect_com_filtro():
        kwargs = {}
        if q:
            kwargs["q"] = q
        if categoria:
            kwargs["categoria"] = categoria
        try:
            p = int(pagina)
            if p > 1:
                kwargs["page"] = p
        except (ValueError, TypeError):
            pass
        return redirect(url_for("midia.imagens", **kwargs))

    row = db.execute("SELECT * FROM image_bank WHERE id = ?", (id,)).fetchone()
    if not row:
        flash("Imagem nao encontrada.")
        return _redirect_com_filtro()
    caminho = resolver_caminho_imagem(row) if row["caminho_arquivo"] else None
    try:
        db.execute("DELETE FROM image_bank WHERE id = ?", (id,))
        db.commit()
        if caminho and os.path.exists(caminho):
            try:
                os.remove(caminho)
            except OSError as e:
                logger.warning("Nao foi possivel remover arquivo %s: %s", caminho, e)
        flash(f"Imagem #{id} excluida.")
    except Exception as e:
        logger.exception("Erro ao excluir imagem")
        flash(f"Erro ao excluir imagem: {e}")
    return _redirect_com_filtro()


@bp.route("/imagens/upload", methods=["GET", "POST"])
@login_required
def upload_imagem():
    db = get_db()
    if request.method == "POST":
        codigo     = texto_limpo(request.form.get("codigo"))
        categoria  = texto_limpo(request.form.get("categoria"))
        observacao = texto_limpo(request.form.get("observacao"))
        arquivo    = request.files.get("arquivo")

        ok_arq, nome_seguro, erro_arq = _validar_arquivo_imagem(arquivo)
        if not codigo or categoria not in CATEGORIAS_IMAGEM or not ok_arq:
            flash(erro_arq or "Dados invalidos.")
            dvrs = db.execute("SELECT codigo, ip FROM dvrs WHERE ativo = 1 ORDER BY codigo").fetchall()
            return render_template("upload_imagem.html", dvrs=dvrs)

        dvr = db.execute("SELECT * FROM dvrs WHERE codigo = ? ORDER BY id LIMIT 1", (codigo,)).fetchone()
        if not dvr:
            flash("DVR nao encontrado.")
            dvrs = db.execute("SELECT codigo, ip FROM dvrs WHERE ativo = 1 ORDER BY codigo").fetchall()
            return render_template("upload_imagem.html", dvrs=dvrs)

        total = contar_imagens_ativas_por_codigo_categoria(db, codigo, categoria)
        if total >= MAX_IMAGENS_POR_CODIGO_CATEGORIA:
            flash(f"Limite de {MAX_IMAGENS_POR_CODIGO_CATEGORIA} imagens atingido.")
            dvrs = db.execute("SELECT codigo, ip FROM dvrs WHERE ativo = 1 ORDER BY codigo").fetchall()
            return render_template("upload_imagem.html", dvrs=dvrs)

        base        = pasta_da_categoria(categoria)
        pasta       = os.path.join(base, codigo)
        os.makedirs(pasta, exist_ok=True)
        nome_arquivo = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{nome_seguro}"
        caminho_abs  = os.path.join(pasta, nome_arquivo)
        # Armazena caminho RELATIVO (<categoria>/<codigo>/<arquivo>) — portável entre máquinas/usuários
        caminho_rel  = os.path.join(categoria, codigo, nome_arquivo)

        if not os.path.abspath(caminho_abs).startswith(os.path.abspath(base) + os.sep):
            flash("Caminho de arquivo invalido.")
            return redirect(url_for("midia.imagens"))

        arquivo.save(caminho_abs)
        salvar_imagem_indexada(db, dvr["id"], codigo, categoria,
                               "indexacao_manual_admin", caminho_rel, nome_arquivo,
                               principal=1, observacao=observacao)
        db.commit()
        flash(f"Imagem indexada com sucesso para {codigo} / {categoria}.")
        return redirect(url_for("midia.imagens"))

    # Pre-preenchimento vindo do filtro de pendencia (/imagens?pendencia=...)
    dvrs = db.execute("SELECT codigo, ip FROM dvrs WHERE ativo = 1 ORDER BY codigo").fetchall()
    pre_codigo = texto_limpo(request.args.get("codigo"))
    pre_categoria = texto_limpo(request.args.get("categoria"))
    if pre_categoria not in CATEGORIAS_IMAGEM:
        pre_categoria = ""
    return render_template("upload_imagem.html", dvrs=dvrs,
                           pre_codigo=pre_codigo, pre_categoria=pre_categoria)
