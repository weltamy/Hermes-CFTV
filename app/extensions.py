# -*- coding: utf-8 -*-
"""
extensions.py

Instancias das extensoes Flask criadas sem app vinculado (application factory
pattern).  Cada blueprint importa daqui o que precisar; ninguem importa de
__init__.py para evitar importacao circular.
"""
from flask_wtf.csrf import CSRFProtect
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_login import LoginManager

csrf          = CSRFProtect()
limiter       = Limiter(get_remote_address, default_limits=[], storage_uri="memory://")
login_manager = LoginManager()

login_manager.login_view             = "auth.login"
login_manager.login_message          = "Faca login para continuar."
login_manager.login_message_category = "warning"
