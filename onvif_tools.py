# -*- coding: utf-8 -*-
"""
onvif_tools.py -- COMPATIBILIDADE. O codigo mora em dvr_core/onvif.py (Fase 3).

`import onvif_tools` devolve o PROPRIO modulo dvr_core.onvif (alias em
sys.modules), entao `onvif_tools.x = ...` (ex.: os testes que dublam
_lapi_get) altera o modulo real. Uso manual continua igual:
    python onvif_tools.py <ip> [usuario] [senha] [porta]
"""
import os
import sys

_aqui = os.path.dirname(os.path.abspath(__file__))
if _aqui not in sys.path:
    sys.path.insert(0, _aqui)

if __name__ == "__main__":
    import runpy
    runpy.run_module("dvr_core.onvif", run_name="__main__", alter_sys=True)
else:
    from dvr_core import onvif as _onvif
    sys.modules[__name__] = _onvif
