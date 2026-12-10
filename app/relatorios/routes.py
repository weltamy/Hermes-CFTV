# -*- coding: utf-8 -*-
"""
relatorios/routes.py -- registra as paginas de /relatorios no blueprint.

Dividido em 27/11/2026 (era um arquivo de 1.641 linhas). Onde fica cada coisa:
  comum.py           bp, helpers pandas/_conn, _rota_segura
  disponibilidade.py /relatorios/disponibilidade
  manutencao.py      /relatorios/manutencao, /manutencao/agendar/<id>
  equipamentos.py    /relatorios/equipamentos
  cameras.py         /relatorios/cameras_gravacao, _dados_gravacao, GRAV_*, redirects
  interferencia.py   /relatorios/interferencia_legado
  busca.py           /relatorios/busca
  erros.py           /relatorios/erros
  exportacao.py      /relatorios/exportar/<tipo>  (planilhas em exportar.py)
"""
from .comum import bp  # noqa: F401
from . import (disponibilidade, manutencao, equipamentos, cameras,  # noqa: F401
               interferencia, busca, erros, exportacao)
