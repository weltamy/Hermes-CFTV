# Segurança

## Como relatar uma vulnerabilidade

Não abra issue pública. Use **Security > Report a vulnerability** neste repositório
(GitHub Private Vulnerability Reporting). Responderei assim que possível.

## Cuidados ao implantar

- O painel foi feito para rede interna. Não exponha a porta 5000 na internet sem
  um proxy reverso com HTTPS.
- `.env`, `credentials.json`, `saida_bot.json`, `instance/` e `configs/*.bin` têm
  segredos ou dados de produção e já estão no `.gitignore`. Nunca os versione.
- As senhas dos DVRs ficam cifradas (Fernet) com chave derivada de `FLASK_SECRET_KEY`.
- No primeiro start o sistema cria o usuário `admin` com senha aleatória, mostrada
  no log. Troque-a em `/painel-usuarios`.
- Troque as senhas padrão de fábrica dos DVRs. O Hermes não substitui essa prática.
