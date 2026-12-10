# Como contribuir

1. Abra uma issue descrevendo o problema ou a ideia antes de um PR grande.
2. Crie um branch a partir de `main` e mantenha o PR focado em um assunto.
3. Rode os testes (não precisam de rede nem de DVR):

   ```
   python testar/test_status.py          # e os demais testar/test_*.py
   python testar/fixtures_dvr.py reproduzir
   ```

4. Leia as convenções em [docs/ARQUITETURA.md](docs/ARQUITETURA.md) antes de mexer em
   `dvr_core/` (cada família de protocolo fica separada).

## Dados reais

Nunca inclua em commits IPs, nomes de clientes ou locais, seriais, prints de câmeras
ou senhas. Fixtures novas gravadas com `fixtures_dvr.py gravar` precisam ser
anonimizadas antes do commit (IPs em `10.99.x.x`, nomes genéricos, senhas `senhaN`).
