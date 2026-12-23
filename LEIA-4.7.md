# Magnata 4.7 — rascunho dinâmico no modo Fechado

Versão com diagnóstico de latência. Inclui as alterações locais da 4.6. O rascunho é a requisição montada com o texto do agendamento, preservada em memória. O sistema não grava nem apaga rascunhos no aplicativo Telegram e não encaminha o texto antes da liberação.

O worker reconhece qualquer abertura observada antes do horário enquanto estiver escutando, inclusive se encontrar o grupo aberto ao conectar. Não depende de OK ou de hora predeterminada para o rascunho. Se a abertura temporária ocorreu integralmente antes de iniciar a escuta, ela não é recuperada. A escuta começa após a conexão dentro da janela PRECONNECT_MINUTES + 2 minutos, seis por padrão, sujeita à disponibilidade de conexão e de vagas no worker. Se não houver rascunho observado, o pedido permanece preparado para uma abertura válida.

A aba Programadas mostra Preparado, Rascunho pronto com hora local da detecção e, depois do fechamento, Aguardando reabertura. Se o grupo já estava aberto ao conectar, a hora é a da leitura inicial. Uma nova abertura antes da hora atualiza o rascunho. Os indicadores acompanham o sinal periódico do worker e podem levar alguns segundos. São transitórios e somem ao encerrar a escuta. Só uma reabertura válida a partir da hora agendada pode liberar o envio. Se o grupo continuar aberto desde o rascunho, o relógio sozinho não dispara.

API e worker devem usar a mesma versão. O esquema adiciona delivery_worker_status.drafts sem textos de mensagens. Não é preciso alterar variáveis com a configuração padrão.

Validação com PostgreSQL local, Telegram simulado e navegador Chromium. 88 testes aprovados, sete falhas anteriores de retenção de sessão e destino em test_reliability.py. Novos casos em tests/test_dynamic_draft.py. O teste tests/draft_smoke.py usa banco descartável local, API local e dados fictícios. Não execute em produção.

## Diagnóstico de latência

Após cada envio confirmado, o worker grava uma linha FLASH_METRIC. Para consolidar os tempos, execute `python tools/comparar.py logs.txt > tempos.csv`. O arquivo de entrada deve conter as linhas de texto do worker. Não publique logs brutos no repositório. FLASH_REGION pode ser usado para rotular a região. Na ausência dessa variável e de RENDER_REGION, apenas o identificador do worker atual é reconhecido como Oregon.

- initial_ms mede a leitura inicial de permissões. opening_read_ms mede a consulta que detectou a abertura quando houve consulta. Um sinal compartilhado pode vir de outra sessão.
- db_ms mede a reserva atômica, incluindo eventual espera por conexão. reaction_ms vai da confirmação local da abertura ao início da chamada e inclui a reserva.
- rpc_ms termina na resposta da chamada de envio. observed_ms começa na leitura que identificou a abertura ou no sinal local direto e termina na resposta. Os tempos se sobrepõem.
- O DC é da sessão. Não permite inferir sozinho a localização do grupo nem o instante real da abertura. Confira também falhas e posições efetivas ao comparar regiões.
