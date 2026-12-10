# Hermes CFTV -- imagem unica para painel, worker e bot (docker-compose.yml).
FROM python:3.13-slim

# ffmpeg: stream ao vivo, prints e checagem de camera P/B
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

ARG EXTRAS="requirements-bot.txt"
COPY requirements*.txt ./
RUN pip install --no-cache-dir -r requirements-base.txt \
 && for r in $EXTRAS; do pip install --no-cache-dir -r "$r"; done

COPY . .

# Dados e configuracao vem de volumes (docker-compose.yml):
#   instance/ logs/ storage/  .env  credentials.json  hermes.toml
# O usuario do processo e definido no compose (HERMES_UID/HERMES_GID), para
# gravar nas pastas montadas com o mesmo dono do servidor.
RUN mkdir -p instance logs storage

EXPOSE 5000
CMD ["python", "wsgi.py"]
