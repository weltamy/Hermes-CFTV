"""
dvr_core -- nucleo de acesso aos DVRs, extraido do dvr_tools.py (Fase 3).

Modulos (camadas de baixo para cima):
  saida   -- proxy de stdout por thread (_set_thread_stdout)
  http    -- cliente requests keep-alive por thread (_http)
  config  -- constantes, familias de protocolo, porta HTTP por equipamento
  onvif   -- INPEX/Uniview (ONVIF + LAPI) -- era onvif_tools.py

O dvr_tools.py continua sendo a API publica: reimporta tudo daqui, entao
nenhum `import dvr_tools` / `dvr_tools.xxx` existente muda.
"""
