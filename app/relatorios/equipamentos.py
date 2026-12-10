# -*- coding: utf-8 -*-
"""
relatorios/equipamentos.py -- /relatorios/equipamentos
(dividido do antigo relatorios/routes.py em 27/11/2026; codigo sem alteracao)
"""
import io
import logging
from datetime import datetime, timedelta
from flask import render_template, request, send_file, abort
from flask_login import login_required, current_user

from ..database import get_db
from ..utils import texto_limpo, to_int
from ..extensions import csrf
from .comum import (bp, logger, _pd, _df_from_sql, _conn, _safe_pct,  # noqa: F401
                    _sanitize_rows, _esc_html, _rota_segura)


# ---------------------------------------------------------------------------
# /relatorios/equipamentos
# ---------------------------------------------------------------------------

@bp.route("/equipamentos")
@login_required
@_rota_segura
def equipamentos():
    pd  = _pd()
    con = _conn()
    now = datetime.now()

    # Padrao esperado por faixa de canais
    HD_PADRAO = {4: 1000.0, 8: 2000.0, 16: 2000.0}

    rows_eq = []
    alertas_hd = []
    if pd:
        df = _df_from_sql("""
            SELECT d.codigo, d.nome_local, d.zona, d.bairro,
                   d.canais, d.tipo_stream, d.modelo,
                   COALESCE(d.tipo_equipamento, 'dvr') AS tipo_equipamento,
                   ds.firmware, ds.build_fw, ds.serial,
                   ds.hd_capacidade_gb, ds.hd_livre_gb,
                   ds.hd_uso_pct, ds.hd_status, ds.verificado_em,
                   ds.hd_evento, ds.hd_evento_em, ds.hd_cap_anterior,
                   COALESCE(m.status, '') AS mon_status
            FROM dvrs d
            LEFT JOIN dvr_diagnostico_struct ds ON ds.dvr_id = d.id
            LEFT JOIN dvr_monitor m ON m.dvr_id = d.id
            WHERE d.ativo=1
            ORDER BY d.zona, d.codigo
        """, con)
        if df is not None and not df.empty:
            def cap_padrao(canais):
                c = int(canais or 0)
                if c <= 4:   return HD_PADRAO[4]
                if c <= 8:   return HD_PADRAO[8]
                return HD_PADRAO[16]

            df["hd_padrao_gb"]    = df["canais"].apply(cap_padrao)
            # Alertas reais de HD:
            # 1. HD com erro fisico (status != ok/normal)
            # 2. Sem HD detectado (capacidade = 0)
            # 3. Capacidade abaixo do padrao para o numero de canais
            STATUS_OFFLINE_SET = {
                "OFFLINE", "PING ALTO", "DESCONFIGURADO",
                "ERRO DE HD+OFFLINE", "ERRO DE HD+DESCONFIGURADO",
            }
            df["mon_status"]  = df["mon_status"].fillna("").astype(str)
            df["dvr_offline"] = df["mon_status"].isin(STATUS_OFFLINE_SET)

            # Speed dome / camera IP nao tem HD por projeto: hd_status vem
            # "n/d (sem armazenamento)" e capacidade 0 -- nunca e alerta.
            df["sem_hd_esperado"] = (
                df["tipo_equipamento"].fillna("dvr").astype(str)
                  .str.lower().eq("speed_dome")
            )

            # Todos os alertas de HD só são reais se o DVR está ONLINE.
            # DVR offline pode ter hd_status desatualizado ou sem leitura — ignorar.
            df["hd_erro_fisico"] = (
                df["hd_status"].apply(
                    lambda s: bool(s) and str(s).lower() not in ("ok", "normal", "")
                ) & ~df["dvr_offline"] & ~df["sem_hd_esperado"]
            )
            df["hd_sem_disco"]  = (
                (df["hd_capacidade_gb"].fillna(0) == 0) & ~df["sem_hd_esperado"]
            )
            # hd_pendente_offline: sem disco E DVR offline — aguardando verificação
            df["hd_pendente_offline"] = df["hd_sem_disco"] & df["dvr_offline"]
            # hd_sem_disco_real: sem disco E DVR online — alerta real
            df["hd_sem_disco_real"]   = df["hd_sem_disco"] & ~df["dvr_offline"]
            df["hd_subdim"] = (
                (df["hd_capacidade_gb"].fillna(0) > 0) &
                (df["hd_capacidade_gb"] < df["hd_padrao_gb"] * 0.8) &
                ~df["dvr_offline"]
            )
            df["hd_alerta"] = df["hd_erro_fisico"] | df["hd_sem_disco_real"] | df["hd_subdim"]
            df["sem_diag"]        = df["firmware"].isna() | (df["firmware"] == "")

            # Normalizar NaN -> None/'' para evitar TypeError no Jinja
            # (pandas retorna float('nan') para campos NULL do SQLite)
            CAMPOS_TEXT = ["codigo","nome_local","zona","bairro","modelo",
                           "tipo_stream","firmware","build_fw","serial",
                           "hd_status","verificado_em","hd_evento","hd_evento_em"]
            CAMPOS_BOOL = ["hd_erro_fisico","hd_sem_disco","hd_sem_disco_real",
                           "hd_pendente_offline","dvr_offline",
                           "hd_subdim","hd_alerta","sem_diag"]
            for col in CAMPOS_TEXT:
                if col in df.columns:
                    df[col] = df[col].where(df[col].notna(), "").astype(str)
                    df[col] = df[col].replace("nan", "")
            for col in CAMPOS_BOOL:
                if col in df.columns:
                    df[col] = df[col].fillna(False).astype(bool)
            for col in ["hd_capacidade_gb","hd_livre_gb","hd_uso_pct",
                        "hd_padrao_gb","hd_cap_anterior","canais"]:
                if col in df.columns:
                    df[col] = df[col].fillna(0)

            rows_eq    = _sanitize_rows(df.to_dict("records"))
            alertas_hd = _sanitize_rows(df[df["hd_alerta"] == True].to_dict("records"))
            # DVRs com HD pendente de verificação (offline, sem dado de HD ainda)
            pendentes_offline = _sanitize_rows(
                df[df["hd_pendente_offline"] == True].to_dict("records")
            )

        # Resumo por firmware — agrupado por fabricante e versão base (Vx.xx...)
        df_fw = _df_from_sql("""
            SELECT ds.firmware, COUNT(*) as qtd, d.tipo_stream
            FROM dvr_diagnostico_struct ds
            JOIN dvrs d ON d.id = ds.dvr_id
            WHERE d.ativo=1 AND ds.firmware != ''
            GROUP BY ds.firmware, d.tipo_stream ORDER BY d.tipo_stream, ds.firmware
        """, con)
        if df_fw is not None and not df_fw.empty:
            import re as _re
            def _versao_base(fw):
                """Extrai prefixo de versão: V4.30.203 -> V4.30, V5.1.2 -> V5.1"""
                m = _re.match(r"(V?[\d]+\.[\d]+)", str(fw), _re.IGNORECASE)
                return m.group(1) if m else str(fw)[:6]
            df_fw["versao_base"] = df_fw["firmware"].apply(_versao_base)
            # Agrupa: fabricante + versão base -> lista de versões exatas + total
            from collections import defaultdict as _dd
            grupos = _dd(lambda: {"fabricante": "", "versao_base": "", "versoes": {}, "total": 0})
            for _, row in df_fw.iterrows():
                fab  = str(row.get("tipo_stream", "") or "")
                vb   = row["versao_base"]
                fw   = str(row["firmware"])
                qtd  = int(row["qtd"])
                key  = f"{fab}|{vb}"
                grupos[key]["fabricante"]  = fab
                grupos[key]["versao_base"] = vb
                grupos[key]["versoes"][fw] = grupos[key]["versoes"].get(fw, 0) + qtd
                grupos[key]["total"]      += qtd
            fw_resumo = sorted(grupos.values(), key=lambda g: (-g["total"], g["fabricante"]))
        else:
            fw_resumo = []

        # Resumo por modelo — agrupado por fabricante + modelo base (sem sufixo de revisão)
        # Canais extraídos do MODELO (não do campo canais) — imune a erros de cadastro.
        df_mod = _df_from_sql("""
            SELECT
                COALESCE(NULLIF(d.modelo,''), '(sem modelo)') AS modelo,
                d.tipo_stream,
                COUNT(*) as qtd
            FROM dvrs d
            WHERE d.ativo=1
            GROUP BY d.modelo, d.tipo_stream
            ORDER BY d.tipo_stream, qtd DESC
        """, con)
        if df_mod is not None and not df_mod.empty:
            import re as _rem

            def _modelo_base(m):
                """
                Remove sufixo de interface (" / CVBS", " / S") e sufixo de
                revisão de hardware (-K1, -M1) para agrupar variantes do mesmo
                modelo base. Preserva letras que fazem parte do nome (DHD-2208N).
                """
                s = str(m).strip()
                s = _rem.split(r"\s*/\s*", s)[0].strip()
                s = _rem.sub(r"-[A-Z]+\d+$", "", s).strip()
                return s if s else str(m).strip()

            def _canais_do_modelo(modelo):
                """
                Extrai número de canais a partir do nome do modelo.
                Independe do campo canais do cadastro — usa o modelo como fonte
                de verdade, evitando erros de digitação (ex: 3ch, 15ch).

                Padrões suportados:
                  DS-7204, iDS-7208, DS-7616 -> 2º par de dígitos em grupo de 4
                  DHD-2104N, DHD-2208N       -> idem
                  iNVD 3008, iMHDX 3004      -> últimos 2 dígitos do número
                  WD-4204, WD-4208           -> idem
                """
                if not modelo:
                    return 0
                s = str(modelo).upper().strip()
                s = _rem.split(r"\s*/\s*", s)[0].strip()
                # Grupo de 4 dígitos: pega os 2 últimos (DS-7204 -> 04 -> 4)
                m = _rem.search(r"\d{2}(\d{2})", s)
                if m:
                    return int(m.group(1))
                # Fallback: últimos 2 dígitos de qualquer número
                m = _rem.search(r"(\d{2,4})(?:-|$|\s)", s)
                if m:
                    return int(m.group(1)[-2:])
                return 0

            from collections import defaultdict as _ddm

            grupos_mod = _ddm(lambda: {
                "fabricante": "", "modelo_base": "", "modelos": {},
                "total": 0, "canais_dist": {}
            })
            fab_canais = _ddm(lambda: {"total": 0, "canais_dist": {}})

            for _, row in df_mod.iterrows():
                fab  = str(row.get("tipo_stream", "") or "")
                mod  = str(row["modelo"])
                mb   = _modelo_base(mod)
                qtd  = int(row["qtd"])
                ch   = _canais_do_modelo(mod)
                key  = f"{fab}|{mb}"

                grupos_mod[key]["fabricante"]   = fab
                grupos_mod[key]["modelo_base"]  = mb
                grupos_mod[key]["modelos"][mod] = grupos_mod[key]["modelos"].get(mod, 0) + qtd
                grupos_mod[key]["total"]       += qtd
                grupos_mod[key]["canais_dist"][ch] = grupos_mod[key]["canais_dist"].get(ch, 0) + qtd

                fab_canais[fab]["total"]       += qtd
                fab_canais[fab]["canais_dist"][ch] = fab_canais[fab]["canais_dist"].get(ch, 0) + qtd

            modelo_resumo = sorted(grupos_mod.values(),
                                   key=lambda g: (-g["total"], g["fabricante"]))
            fab_canais_resumo = {
                fab: {
                    "total": v["total"],
                    "canais_dist": dict(sorted(v["canais_dist"].items()))
                }
                for fab, v in fab_canais.items()
            }
        else:
            modelo_resumo     = []
            fab_canais_resumo = {}
    else:
        raw = con.execute("""
            SELECT d.codigo, d.nome_local, d.zona, d.canais, d.tipo_stream, d.modelo,
                   ds.firmware, ds.hd_capacidade_gb, ds.hd_uso_pct, ds.hd_status
            FROM dvrs d
            LEFT JOIN dvr_diagnostico_struct ds ON ds.dvr_id = d.id
            WHERE d.ativo=1 ORDER BY d.zona, d.codigo
        """).fetchall()
        rows_eq   = [dict(r) for r in raw]
        fw_resumo = []

    # Totais
    total_ativos  = con.execute("SELECT COUNT(*) FROM dvrs WHERE ativo=1").fetchone()[0]
    sem_diag_cnt  = con.execute("""
        SELECT COUNT(*) FROM dvrs d
        LEFT JOIN dvr_diagnostico_struct ds ON ds.dvr_id = d.id
        WHERE d.ativo=1 AND (ds.dvr_id IS NULL OR ds.firmware='')
    """).fetchone()[0]

    con.close()
    return render_template("relatorios/equipamentos.html",
        rows_eq=rows_eq, alertas_hd=alertas_hd,
        pendentes_offline=pendentes_offline if pd else [],
        fw_resumo=fw_resumo if pd else [],
        modelo_resumo=modelo_resumo if pd else [],
        fab_canais_resumo=fab_canais_resumo if pd else {},
        total_ativos=total_ativos, sem_diag_cnt=sem_diag_cnt,
        now=now.strftime("%d/%m/%Y %H:%M"),
    )
