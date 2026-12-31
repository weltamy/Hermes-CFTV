# -*- coding: utf-8 -*-
import logging
from flask import Blueprint, render_template, request, redirect, url_for, flash
from flask_login import login_required, current_user

bp = Blueprint("dvrs", __name__)
from ..database import get_db
import hermes_config as _hc
from dvr_core.config import PORTA_HTTP_PADRAO
from ..crypto import dec as _dec
from ..utils import (texto_limpo, upper_limpo, to_int_seguro, obter_config, validar_dvr_form,
                      validar_hora_hhmm, exportar_json, dvr_online, obter_next_padrao,
                      _audit, ITENS_POR_PAGINA)

logger = logging.getLogger("hermes")

# Valor do filtro para cadastros sem tipo de stream.
TIPO_STREAM_VAZIO = "__vazio__"


@bp.route("/")
@login_required
def index():
    busca       = request.args.get("q", "").strip()
    campo_vazio = request.args.get("campo_vazio", "").strip()
    situacao    = request.args.get("situacao", "").strip()
    tipo_stream = request.args.get("tipo_stream", "").strip()
    pagina     = max(1, to_int_seguro(request.args.get("page"), 1))
    db          = get_db()
    offset      = (pagina - 1) * ITENS_POR_PAGINA

    _CAMPOS_VAZIOS = {
        "nome_local":      "(nome_local IS NULL OR nome_local = '')",
        "zona":            "(zona IS NULL OR zona = '')",
        "bairro":          "(bairro IS NULL OR bairro = '')",
        "modelo":          "(modelo IS NULL OR modelo = '')",
        "senha":           "(ultima_senha_valida IS NULL OR ultima_senha_valida = '')",
        "tipo_stream_det": "(tipo_stream_detectado IS NULL OR tipo_stream_detectado = '')",
        "numero_serie":    "(numero_serie IS NULL OR numero_serie = '')",
        "cliente":         "(cliente IS NULL OR cliente = '')",
        "local_zona_bairro": ("(nome_local IS NULL OR nome_local = '')"
                              " OR (zona IS NULL OR zona = '')"
                              " OR (bairro IS NULL OR bairro = '')"),
    }

    where_parts, params = [], []
    if busca:
        filtro = f"%{busca}%"
        where_parts.append("(codigo LIKE ? OR ip LIKE ? OR modelo LIKE ?)")
        params += [filtro, filtro, filtro]
    if campo_vazio and campo_vazio in _CAMPOS_VAZIOS:
        where_parts.append(f"({_CAMPOS_VAZIOS[campo_vazio]})")
    if situacao == "ativos":
        where_parts.append("ativo = 1")
    elif situacao == "desativados":
        where_parts.append("ativo = 0")
    else:
        situacao = ""

    # Opcoes do filtro de tipo de stream: valores reais do cadastro, com contagem.
    tipos_stream = [
        (r[0] or "", r[1]) for r in db.execute(
            "SELECT COALESCE(tipo_stream, ''), COUNT(*) FROM dvrs"
            " GROUP BY 1 ORDER BY 2 DESC"
        ).fetchall()
    ]
    tipos_validos = {t for t, _ in tipos_stream}
    if tipo_stream == TIPO_STREAM_VAZIO and "" in tipos_validos:
        where_parts.append("(tipo_stream IS NULL OR tipo_stream = '')")
    elif tipo_stream and tipo_stream in tipos_validos:
        where_parts.append("tipo_stream = ?")
        params.append(tipo_stream)
    else:
        tipo_stream = ""

    where_sql = ("WHERE " + " AND ".join(where_parts)) if where_parts else ""
    order_sql = "ORDER BY id DESC"

    total = db.execute(f"SELECT COUNT(*) FROM dvrs {where_sql}", params).fetchone()[0]
    rows  = db.execute(
        f"SELECT * FROM dvrs {where_sql} {order_sql} LIMIT ? OFFSET ?",
        params + [ITENS_POR_PAGINA, offset],
    ).fetchall()

    total_paginas      = max(1, (total + ITENS_POR_PAGINA - 1) // ITENS_POR_PAGINA)
    total_solicitacoes = db.execute(
        "SELECT COUNT(*) FROM access_requests WHERE status='pendente'"
    ).fetchone()[0]

    campos_stats = {}
    for campo, cond in _CAMPOS_VAZIOS.items():
        if campo == "local_zona_bairro":
            continue
        campos_stats[campo] = db.execute(f"SELECT COUNT(*) FROM dvrs WHERE {cond}").fetchone()[0]
    campos_stats["local_zona_bairro"] = db.execute(
        f"SELECT COUNT(*) FROM dvrs WHERE {_CAMPOS_VAZIOS['local_zona_bairro']}"
    ).fetchone()[0]
    total_desativados = db.execute("SELECT COUNT(*) FROM dvrs WHERE ativo = 0").fetchone()[0]

    # Descriptografar ultima_senha_valida para exibição na listagem (não monitor)
    if not current_user.is_monitor:
        rows = [dict(r) | {"ultima_senha_valida": _dec(r["ultima_senha_valida"] or "")}
                for r in rows]

    return render_template(
        "index.html", dvrs=rows, busca=busca, campo_vazio=campo_vazio,
        situacao=situacao, tipo_stream=tipo_stream, tipos_stream=tipos_stream,
        tipo_stream_vazio=TIPO_STREAM_VAZIO, total_desativados=total_desativados,
        campos_stats=campos_stats, pagina=pagina,
        total_paginas=total_paginas, total_registros=total,
        inicio_registros=(0 if total == 0 else offset + 1),
        fim_registros=min(offset + ITENS_POR_PAGINA, total),
        total_solicitacoes=total_solicitacoes,
    )


@bp.route("/novo", methods=["GET", "POST"])
@login_required
def novo_dvr():
    retorno = obter_next_padrao()
    db = get_db()
    clientes = db.execute("SELECT id, nome FROM clientes ORDER BY nome").fetchall()

    if request.method == "POST":
        erros, dados = validar_dvr_form(request.form)
        if erros:
            for e in erros:
                flash(e)
            return render_template("form.html", dvr=request.form, next_url=retorno, clientes=clientes)
        try:
            cliente_id = request.form.get("cliente_id") or None
            if cliente_id:
                try: cliente_id = int(cliente_id)
                except: cliente_id = None
            # Sincroniza campo TEXT cliente com o nome da tabela clientes
            cliente_nome = ""
            if cliente_id:
                row = db.execute("SELECT nome FROM clientes WHERE id=?", (cliente_id,)).fetchone()
                if row:
                    cliente_nome = row["nome"]
            db.execute(
                """INSERT INTO dvrs (
                    codigo, ip, rtsp_port, modelo, canais, tipo_stream, ativo,
                    usuario_login, senha_principal, senhas_fallback,
                    nome_local, zona, bairro, numero_serie, cliente_id, cliente,
                    tipo_equipamento, http_port, gateway
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (dados["codigo"], dados["ip"], dados["rtsp_port"], dados["modelo"],
                 dados["canais"], dados["tipo_stream"], dados["ativo"],
                 dados["usuario_login"], dados["senha_principal"], dados["senhas_fallback"],
                 texto_limpo(request.form.get("nome_local")),
                 texto_limpo(request.form.get("zona")),
                 texto_limpo(request.form.get("bairro")),
                 dados["numero_serie"], cliente_id, cliente_nome,
                 dados["tipo_equipamento"], dados["http_port"], dados["gateway"]),
            )
            db.commit()
            exportar_json(adiar=True)
            flash("DVR cadastrado com sucesso.")
            return redirect(retorno)
        except Exception as e:
            logger.exception("Erro ao cadastrar DVR")
            flash(f"Erro ao cadastrar: {e}")
    return render_template("form.html", dvr=None, next_url=retorno, clientes=clientes)


@bp.route("/editar/<int:id>", methods=["GET", "POST"])
@login_required
def editar_dvr(id):
    db    = get_db()
    dvr   = db.execute("SELECT * FROM dvrs WHERE id = ?", (id,)).fetchone()
    if not dvr:
        flash("Registro nao encontrado.")
        return redirect(url_for("dvrs.index"))
    retorno  = obter_next_padrao()
    clientes = db.execute("SELECT id, nome FROM clientes ORDER BY nome").fetchall()
    modal    = bool(request.values.get("modal"))

    if request.method == "POST":
        erros, dados = validar_dvr_form(request.form)
        if erros:
            for e in erros:
                flash(e)
            return render_template("form.html", dvr=request.form, next_url=retorno,
                                   clientes=clientes, modal=modal)
        try:
            cliente_id = request.form.get("cliente_id") or None
            if cliente_id:
                try: cliente_id = int(cliente_id)
                except: cliente_id = None
            # Sincroniza campo TEXT cliente com o nome da tabela clientes
            cliente_nome = ""
            if cliente_id:
                row = db.execute("SELECT nome FROM clientes WHERE id=?", (cliente_id,)).fetchone()
                if row:
                    cliente_nome = row["nome"]
            db.execute(
                """UPDATE dvrs SET
                    codigo=?, ip=?, rtsp_port=?, modelo=?, canais=?, tipo_stream=?, ativo=?,
                    usuario_login=?, senha_principal=?, senhas_fallback=?,
                    nome_local=?, zona=?, bairro=?, numero_serie=?, cliente_id=?, cliente=?,
                    tipo_equipamento=?, http_port=?, gateway=?
                WHERE id=?""",
                (dados["codigo"], dados["ip"], dados["rtsp_port"], dados["modelo"],
                 dados["canais"], dados["tipo_stream"], dados["ativo"],
                 dados["usuario_login"], dados["senha_principal"], dados["senhas_fallback"],
                 texto_limpo(request.form.get("nome_local")),
                 texto_limpo(request.form.get("zona")),
                 texto_limpo(request.form.get("bairro")),
                 dados["numero_serie"], cliente_id, cliente_nome,
                 dados["tipo_equipamento"], dados["http_port"], dados["gateway"], id),
            )
            # Senha principal trocada: a ultima_senha_valida (1a da fila de
            # tentativas) ainda e a antiga -> cada consulta comecava com 401 ate o
            # serial_auto reaprender (ate 24 h), arriscando bloquear o admin
            # do DVR. A senha nova passa a ser a 1a tentativa.
            nova = _dec(dados["senha_principal"] or "")
            if nova and nova != _dec(dvr["senha_principal"] or ""):
                db.execute("UPDATE dvrs SET ultima_senha_valida=? WHERE id=?",
                           (dados["senha_principal"], id))
                logger.info("DVR %s: senha principal alterada -> ultima_senha_valida atualizada",
                            dados["codigo"])
            db.commit()
            exportar_json(adiar=True)
            if modal:
                return render_template("form_modal_done.html",
                                       message="DVR atualizado com sucesso.")
            flash("DVR atualizado com sucesso.")
            return redirect(retorno)
        except Exception as e:
            logger.exception("Erro ao atualizar DVR")
            flash(f"Erro ao atualizar: {e}")
    # Descriptografar senhas para admin/operador (não monitor)
    dvr_ctx = dict(dvr)
    if not current_user.is_monitor:
        dvr_ctx["senha_principal"]    = _dec(dvr_ctx.get("senha_principal")    or "")
        dvr_ctx["senhas_fallback"]    = _dec(dvr_ctx.get("senhas_fallback")    or "")
        dvr_ctx["ultima_senha_valida"] = _dec(dvr_ctx.get("ultima_senha_valida") or "")
    return render_template("form.html", dvr=dvr_ctx, next_url=retorno,
                           clientes=clientes, modal=modal)


@bp.route("/excluir/<int:id>", methods=["POST"])
@login_required
def excluir_dvr(id):
    db      = get_db()
    retorno = obter_next_padrao()
    try:
        row = db.execute("SELECT codigo FROM dvrs WHERE id = ?", (id,)).fetchone()
        cod = row["codigo"] if row else str(id)
        db.execute("DELETE FROM dvrs WHERE id = ?", (id,))
        # Estado operacional do DVR excluido (as FKs nao sao aplicadas). O
        # historico (camera_hist, retencao_hist, aprendizado, imagens) e mantido.
        db.execute("DELETE FROM dvr_monitor WHERE dvr_id = ?", (id,))
        db.execute("DELETE FROM dvr_offline_relacao WHERE dvr_id = ?", (id,))
        db.commit()
        _audit("excluir_dvr", f"id={id} codigo={cod}")
        exportar_json(adiar=True)
        flash("DVR excluido com sucesso.")
    except Exception as e:
        logger.exception("Erro ao excluir DVR")
        flash(f"Erro ao excluir: {e}")
    return redirect(retorno)


@bp.route("/alternar-ativo/<int:id>", methods=["POST"])
@login_required
def alternar_ativo(id):
    db      = get_db()
    retorno = obter_next_padrao()
    dvr = db.execute("SELECT id, codigo, ativo FROM dvrs WHERE id = ?", (id,)).fetchone()
    if not dvr:
        flash("Registro nao encontrado.")
        return redirect(retorno)
    novo = 0 if dvr["ativo"] else 1
    db.execute("UPDATE dvrs SET ativo = ? WHERE id = ?", (novo, id))
    db.commit()
    exportar_json(adiar=True)
    flash(f"{dvr['codigo']} {'ativado' if novo else 'desativado'} com sucesso.")
    return redirect(retorno)


@bp.route("/testar-online/<int:id>", methods=["POST"])
@login_required
def testar_online(id):
    db      = get_db()
    retorno = obter_next_padrao()
    dvr = db.execute("SELECT codigo, ip, rtsp_port FROM dvrs WHERE id = ?", (id,)).fetchone()
    if not dvr:
        flash("Registro nao encontrado.")
        return redirect(retorno)
    online = dvr_online(dvr["ip"], int(dvr["rtsp_port"]))
    flash(f"{dvr['codigo']} {'esta online' if online else 'nao respondeu'} na porta {dvr['rtsp_port']}.")
    return redirect(retorno)


@bp.route("/clonar/<int:id>", methods=["POST"])
@login_required
def clonar_dvr(id):
    db      = get_db()
    retorno = obter_next_padrao()
    dvr = db.execute("SELECT * FROM dvrs WHERE id = ?", (id,)).fetchone()
    if not dvr:
        flash("Registro nao encontrado.")
        return redirect(retorno)
    db.execute(
        """INSERT INTO dvrs (
            codigo, ip, rtsp_port, modelo, canais, tipo_stream, ativo,
            usuario_login, senha_principal, senhas_fallback, http_port
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (f"{dvr['codigo']} - COPY", dvr["ip"], dvr["rtsp_port"], dvr["modelo"],
         dvr["canais"], dvr["tipo_stream"], 0,
         dvr["usuario_login"], dvr["senha_principal"], dvr["senhas_fallback"],
         dvr["http_port"] or PORTA_HTTP_PADRAO),
    )
    db.commit()
    exportar_json(adiar=True)
    novo = db.execute("SELECT last_insert_rowid() AS id").fetchone()
    flash("DVR clonado com sucesso. Ajuste os dados antes de ativar.")
    return redirect(url_for("dvrs.editar_dvr", id=novo["id"], next=retorno))


@bp.route("/config", methods=["GET", "POST"])
@login_required
def config():
    db = get_db()
    if request.method == "POST":
        global_user          = texto_limpo(request.form.get("global_user"))
        global_passwords     = texto_limpo(request.form.get("global_passwords"))
        _ac                  = _hc.acesso_bot_padrao()
        access_timezone      = texto_limpo(request.form.get("access_timezone"), _ac["access_timezone"])
        access_weekdays_only = "1" if request.form.get("access_weekdays_only") == "1" else "0"
        access_start_time    = texto_limpo(request.form.get("access_start_time"), _ac["access_start_time"])
        access_end_time      = texto_limpo(request.form.get("access_end_time"), _ac["access_end_time"])
        stream_habilitado    = "1" if request.form.get("stream_habilitado") == "1" else "0"
        stream_max_conexoes  = texto_limpo(request.form.get("stream_max_conexoes"), "4")

        if not global_user:
            flash("Usuario global e obrigatorio.")
            return render_template("config.html", cfg=request.form)
        if not validar_hora_hhmm(access_start_time) or not validar_hora_hhmm(access_end_time):
            flash("Hora invalida. Use HH:MM.")
            return render_template("config.html", cfg=request.form)

        for chave, valor in [
            ("global_user", global_user), ("global_passwords", global_passwords),
            ("access_timezone", access_timezone),
            ("access_weekdays_only", access_weekdays_only),
            ("access_start_time", access_start_time),
            ("access_end_time", access_end_time),
            ("stream_habilitado", stream_habilitado),
            ("stream_max_conexoes", stream_max_conexoes),
        ]:
            db.execute(
                "INSERT INTO config (chave, valor) VALUES (?, ?)"
                " ON CONFLICT(chave) DO UPDATE SET valor=excluded.valor",
                (chave, valor),
            )
        db.commit()
        exportar_json(adiar=True)
        _audit("salvar_config", "global_user=" + global_user)
        flash("Configuracoes salvas com sucesso.")
        return redirect(url_for("dvrs.config"))
    return render_template("config.html", cfg=obter_config())


# ── Clientes ──────────────────────────────────────────────────────────────────

@bp.route("/clientes")
@login_required
def clientes_lista():
    db = get_db()
    clientes = db.execute(
        """
        SELECT c.id, c.nome,
               COUNT(d.id) AS total_dvrs
        FROM clientes c
        LEFT JOIN dvrs d ON d.cliente_id = c.id AND d.ativo = 1
        GROUP BY c.id
        ORDER BY c.nome COLLATE NOCASE
        """
    ).fetchall()
    return render_template("clientes.html", clientes=clientes)


@bp.route("/clientes/novo", methods=["POST"])
@login_required
def cliente_novo():
    nome = texto_limpo(request.form.get("nome", "")).upper()
    if not nome:
        flash("Nome do cliente e obrigatorio.")
        return redirect(url_for("dvrs.clientes_lista"))
    db = get_db()
    try:
        db.execute("INSERT INTO clientes (nome) VALUES (?)", (nome,))
        db.commit()
        _audit("cliente_novo", nome)
        flash(f"Cliente '{nome}' cadastrado com sucesso.")
    except Exception:
        flash(f"Cliente '{nome}' ja existe.")
    return redirect(url_for("dvrs.clientes_lista"))


@bp.route("/clientes/editar/<int:id>", methods=["POST"])
@login_required
def cliente_editar(id):
    nome = texto_limpo(request.form.get("nome", "")).upper()
    if not nome:
        flash("Nome nao pode ser vazio.")
        return redirect(url_for("dvrs.clientes_lista"))
    db = get_db()
    db.execute("UPDATE clientes SET nome = ? WHERE id = ?", (nome, id))
    db.commit()
    _audit("cliente_editar", f"id={id} nome={nome}")
    flash("Cliente atualizado.")
    return redirect(url_for("dvrs.clientes_lista"))


@bp.route("/clientes/excluir/<int:id>", methods=["POST"])
@login_required
def cliente_excluir(id):
    db = get_db()
    em_uso = db.execute(
        "SELECT COUNT(*) FROM dvrs WHERE cliente_id = ? AND ativo = 1", (id,)
    ).fetchone()[0]
    if em_uso:
        flash(f"Cliente em uso por {em_uso} DVR(s) ativo(s). Desative os DVRs antes de excluir.", "danger")
        return redirect(url_for("dvrs.clientes_lista"))
    db.execute("DELETE FROM clientes WHERE id = ?", (id,))
    db.commit()
    _audit("cliente_excluir", f"id={id}")
    flash("Cliente excluído com sucesso.", "success")
    return redirect(url_for("dvrs.clientes_lista"))
