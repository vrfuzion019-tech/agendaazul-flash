# Resultado dos testes locais

Bateria completa com 81 aprovações e as mesmas sete falhas da 4.5. Os sete testes adicionais de aviso passaram. Comparação separada abaixo com PostgreSQL local e comunicação do supergrupo simulada. Cada linha traz a mediana até a segunda chamada de envio. Não inclui a latência real do Telegram. Estes cenários medem a escuta e não atribuem ganho ao OK prévio.

agent = 4.5. candidate e stagger = mesmo código da 4.6. direct = evento direto com 270 ms de diferença entre as duas contas. channel = aviso genérico. overlap = segundo aviso durante a consulta. silent = ausência de evento. A fase varia o momento da abertura em 20 pontos do primeiro segundo por versão.

| Lote | Cenário | Leitura simulada | Versão | Rodadas | Mediana até o último envio |
|---|---|---:|---|---:|---:|
| replay | channel | 100 ms | 4.5 | 3 | 100.91 ms |
| replay | channel | 100 ms | 4.6 | 3 | 101.82 ms |
| replay | channel | 270 ms | 4.5 | 3 | 273.28 ms |
| replay | channel | 270 ms | 4.6 | 3 | 271.59 ms |
| replay | channel | 550 ms | 4.5 | 3 | 552.45 ms |
| replay | channel | 550 ms | 4.6 | 3 | 552.25 ms |
| replay | direct | 0 ms | 4.5 | 5 | 1.18 ms |
| replay | direct | 0 ms | 4.6 | 5 | 1.15 ms |
| replay | overlap | 100 ms | 4.5 | 3 | 1102.99 ms |
| replay | overlap | 100 ms | 4.6 | 3 | 202.39 ms |
| replay | overlap | 270 ms | 4.5 | 3 | 1273.38 ms |
| replay | overlap | 270 ms | 4.6 | 3 | 543.11 ms |
| replay | overlap | 550 ms | 4.5 | 3 | 1557.85 ms |
| replay | overlap | 550 ms | 4.6 | 3 | 1058.93 ms |
| replay | silent | 40 ms | 4.5 | 4 | 683.40 ms |
| replay | silent | 40 ms | 4.6 | 4 | 211.12 ms |
| fase | silent | 40 ms | 4.5 | 20 | 540.28 ms |
| fase | silent | 40 ms | 4.6 | 20 | 291.77 ms |