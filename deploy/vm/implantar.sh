#!/usr/bin/env bash
# implantar.sh -- instala ou atualiza o Hermes numa VM ou servidor Linux.
#
#   sudo bash implantar.sh --codigo codigo.tar [--dados dados.tar] [--modo teste|producao]
#
# Pode rodar quantas vezes quiser. O deploy_vm.ps1 (Windows) envia os arquivos
# e chama este script; docs/VM_LINUX.md tem o passo a passo.
#
#   teste     painel e worker. Bot so com um BOT_TOKEN proprio da VM. (padrao)
#   producao  painel, worker, bot, backup diario e agente (se ativo no hermes.toml). Use so com o Hermes antigo parado.
#
# O modo fica gravado em /etc/hermes-modo e vale para as proximas atualizacoes.
set -euo pipefail

DESTINO=/opt/hermes
USUARIO=hermes
ARQ_MODO=/etc/hermes-modo
BACKUPS=/var/backups/hermes
AQUI="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

codigo="" dados="" modo=""
while [ $# -gt 0 ]; do
  case "$1" in
    --codigo) codigo="$2"; shift 2 ;;
    --dados)  dados="$2";  shift 2 ;;
    --modo)   modo="$2";   shift 2 ;;
    *) echo "Opcao desconhecida: $1" >&2; exit 2 ;;
  esac
done

passo() { printf '\n== %s\n' "$*"; }
erro()  { echo "ERRO: $*" >&2; exit 1; }
como_hermes() { runuser -u "$USUARIO" -- "$@"; }

[ "$(id -u)" = 0 ] || erro "rode com sudo."
[ -n "$modo" ] || modo="$(cat "$ARQ_MODO" 2>/dev/null || echo teste)"
case "$modo" in teste|producao) ;; *) erro "modo invalido: $modo" ;; esac
[ -z "$codigo" ] || [ -f "$codigo" ] || erro "nao achei $codigo"
[ -z "$dados" ]  || [ -f "$dados" ]  || erro "nao achei $dados"
# Caminhos completos: o script muda de pasta mais adiante.
[ -z "$codigo" ] || codigo="$(realpath "$codigo")"
[ -z "$dados" ]  || dados="$(realpath "$dados")"
[ -n "$codigo" ] || [ -f "$DESTINO/wsgi.py" ] || erro "primeira instalacao: informe --codigo"
if [ -n "$codigo" ]; then
  tar -tf "$codigo" | grep -x 'hermes_config/__init__.py' >/dev/null \
    || erro "este codigo nao tem hermes_config/: e anterior ao suporte a Linux. Use o repositorio publico."
fi

# Dois deploys juntos apagariam os arquivos um do outro (ex.: janela fechada no meio e aberta de novo).
exec 9>/run/hermes-deploy.lock
flock -n 9 || erro "ja ha um deploy em andamento nesta maquina. Espere terminar e tente de novo."

passo "Pacotes do sistema"
faltam=()
for p in python3 python3-venv ffmpeg iputils-ping fonts-dejavu-core tzdata curl ca-certificates; do
  dpkg-query -W -f='${Status}' "$p" 2>/dev/null | grep -q 'ok installed' || faltam+=("$p")
done
if [ ${#faltam[@]} -gt 0 ]; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -q
  apt-get install -y -q --no-install-recommends "${faltam[@]}"
else
  echo "Nada a instalar."
fi
python3 -c 'import sys; sys.exit(sys.version_info < (3, 13))' \
  || erro "o Hermes precisa do Python 3.13 ou mais novo. Use Ubuntu 26.04 ou Debian 13."

# Um usuario comum chamado "hermes" (ex.: criado na instalacao do Ubuntu, com sudo) daria
# poder de administrador ao painel.
if [ "$(id -u "$USUARIO" 2>/dev/null || echo 0)" -ge 1000 ]; then
  erro "ja existe um usuario comum chamado $USUARIO. Use outro nome para o seu usuario na VM."
fi
id "$USUARIO" >/dev/null 2>&1 || useradd --system --home-dir "$DESTINO" --shell /usr/sbin/nologin "$USUARIO"
install -d -o "$USUARIO" -g "$USUARIO" -m 750 "$DESTINO" "$BACKUPS"
cd "$DESTINO"

passo "Parando os servicos"
ativos=()
for s in hermes-painel hermes-worker hermes-bot; do
  if systemctl is-active -q "$s"; then ativos+=("$s"); fi
done
# Se algo falhar daqui em diante (ex.: sem internet), religa o que estava rodando.
religar() {
  local cod=$?
  if [ $cod != 0 ] && [ ${#ativos[@]} -gt 0 ]; then
    echo "O deploy falhou no meio. Religando: ${ativos[*]}" >&2
    systemctl start "${ativos[@]}" || true
  fi
}
trap religar EXIT
systemctl stop hermes-bot hermes-worker hermes-painel 2>/dev/null || true

# De volta de producao para teste: o token que ficou na VM e o do bot de verdade.
if [ "$modo" = teste ] && [ "$(cat "$ARQ_MODO" 2>/dev/null)" = producao ] && [ -f .env ]; then
  sed -i 's/^BOT_TOKEN=.*/BOT_TOKEN=/' .env
fi

if [ -n "$codigo" ]; then
  passo "Codigo"
  tar -tf "$codigo" | grep -v '/$' | LC_ALL=C sort > .deploy-arquivos.novo
  # Apaga so o que um deploy anterior trouxe e que saiu do codigo. Dados nunca entram na lista.
  if [ -f .deploy-arquivos ]; then
    LC_ALL=C comm -23 .deploy-arquivos .deploy-arquivos.novo | while IFS= read -r f; do
      rm -f -- "/opt/hermes/${f:?}"
    done
  fi
  tar -xf "$codigo" --no-same-owner
  mv .deploy-arquivos.novo .deploy-arquivos
fi

if [ -n "$dados" ]; then
  passo "Dados"
  python3 -I "$AQUI/dados.py" restaurar --raiz "$DESTINO" --pacote "$dados" --modo "$modo"
fi

passo "Configuracao"
if [ ! -f .env ]; then
  python3 -I - <<'PY'
import re, secrets, shutil
texto = open(".env.example", encoding="utf-8").read()
novos = {"FLASK_SECRET_KEY": secrets.token_urlsafe(48), "PANEL_API_TOKEN": secrets.token_urlsafe(48),
         "HERMES_THREADS": "worker"}
for chave, valor in novos.items():
    texto = re.sub(rf"(?m)^{chave}=.*$", f"{chave}={valor}", texto)
open(".env", "w", encoding="utf-8").write(texto + f"\nFFMPEG_BIN={shutil.which('ffmpeg')}\n")
PY
  echo ".env criado com chaves novas."
fi
[ -f credentials.json ] || cp credentials.example.json credentials.json
if [ ! -f hermes.toml ]; then
  cp hermes.example.toml hermes.toml
  echo "ATENCAO: hermes.toml criado do exemplo. Confira fuso, portas e NTP em $DESTINO/hermes.toml."
fi
mkdir -p instance logs storage
chown -R "$USUARIO:$USUARIO" "$DESTINO"
chmod 600 .env credentials.json

ler_toml() {   # secao chave padrao
  python3 -I -c '
import sys, tomllib
with open("hermes.toml", "rb") as f:
    print(tomllib.load(f).get(sys.argv[1], {}).get(sys.argv[2], sys.argv[3]))' "$@"
}
# O Hermes grava horarios com o relogio do servidor: a VM precisa estar no fuso das unidades.
fuso="$(ler_toml instalacao fuso "")"
[ -z "$fuso" ] || timedatectl set-timezone "$fuso"
echo "Fuso: $(timedatectl show -p Timezone --value)"
porta="$(ler_toml servidor porta 5000)"

passo "Bibliotecas Python"
# O venv para de funcionar quando o Python do sistema muda de versao: refaz.
if .venv/bin/python -c 'import pip' 2>/dev/null; then :; else
  como_hermes python3 -m venv --clear .venv
fi
como_hermes .venv/bin/python -m pip install -q --no-cache-dir --disable-pip-version-check -r requirements.txt

passo "Servicos (modo $modo)"
for u in "$AQUI"/../systemd/hermes-*.service "$AQUI"/../systemd/hermes-*.timer; do
  install -m 644 "$u" /etc/systemd/system/
done
systemctl daemon-reload
echo "$modo" > "$ARQ_MODO"

# Com a FLASK_SECRET_KEY errada as senhas dos DVRs nao decifram, e o worker tentaria senhas
# erradas na frota inteira, o que pode bloquear o usuario nos equipamentos.
chave_ok=1
if [ -f instance/dvrs.db ]; then
  como_hermes .venv/bin/python - <<'PY' || chave_ok=0
import base64, hashlib, sqlite3, sys
from cryptography.fernet import Fernet, InvalidToken
from dotenv import dotenv_values
chave = dotenv_values(".env").get("FLASK_SECRET_KEY") or ""
con = sqlite3.connect("instance/dvrs.db")
if not con.execute("SELECT 1 FROM sqlite_master WHERE name='dvrs'").fetchone():
    sys.exit(0)
f = Fernet(base64.urlsafe_b64encode(hashlib.sha256(chave.encode()).digest()))
for (s,) in con.execute("SELECT senha_principal FROM dvrs WHERE senha_principal LIKE 'gAAAAA%' LIMIT 20"):
    try:
        f.decrypt(s.encode())
    except InvalidToken:
        sys.exit(1)
PY
fi
[ $chave_ok = 1 ] || ativos=()   # nem numa falha o worker pode voltar com a chave errada

systemctl enable -q hermes-painel
systemctl restart hermes-painel
ok=""
for _ in $(seq 90); do
  if curl -fsS -o /dev/null --noproxy 127.0.0.1 "http://127.0.0.1:$porta/login" 2>/dev/null; then ok=1; break; fi
  sleep 1
done
[ -n "$ok" ] || { journalctl -u hermes-painel -n 30 --no-pager >&2; erro "o painel nao respondeu na porta $porta."; }

if [ $chave_ok = 1 ]; then
  systemctl enable -q hermes-worker
  systemctl restart hermes-worker
else
  systemctl disable -q hermes-worker 2>/dev/null || true
  echo "ATENCAO: a FLASK_SECRET_KEY do .env nao abre as senhas deste banco."
  echo "  O worker ficou DESLIGADO para nao tentar senhas erradas nos DVRs."
  echo "  Ponha em $DESTINO/.env a chave do Hermes de origem e rode este script de novo."
fi
if [ $chave_ok = 1 ] && grep -q '^BOT_TOKEN=..*' .env; then
  systemctl enable -q hermes-bot
  systemctl restart hermes-bot
else
  systemctl disable -q hermes-bot 2>/dev/null || true
  echo "Bot desligado."
fi
timers="hermes-backup-completo.timer hermes-backup-incremental.timer"
if [ "$modo" = producao ]; then
  systemctl enable -q --now $timers
else
  systemctl disable -q --now $timers 2>/dev/null || true
fi
if [ "$modo" = producao ] && [ "$(ler_toml agente ativo False)" = True ]; then
  systemctl enable -q --now hermes-agente.timer
else
  systemctl disable -q --now hermes-agente.timer 2>/dev/null || true
fi

passo "Pronto"
sleep 3
for s in painel worker bot; do printf '  hermes-%-7s %s\n' "$s" "$(systemctl is-active "hermes-$s" || true)"; done
for ip in $(hostname -I); do case "$ip" in *:*) ;; *) echo "  http://$ip:$porta" ;; esac; done
if journalctl -u hermes-painel --since "-5min" --no-pager | grep -q 'Login: admin'; then
  echo "  Senha do primeiro acesso: sudo journalctl -u hermes-painel | grep -A1 'Login: admin'"
fi
