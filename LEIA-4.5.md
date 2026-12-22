# Magnata 4.5 — fila e abertura

Versão candidata baseada no ZIP enviado. Não foi publicada. Antes de atualizar os dois serviços, confira a fila, faça backup do banco e use um ambiente de homologação com grupo e contas próprios. A API e o worker devem usar a mesma versão. A inicialização aplica alterações aditivas em server/schema.sql. O build do painel é feito pelo Dockerfile.

## Uso

Em Agendamentos, abra uma mensagem enviada. O símbolo ≈ indica uma estimativa. A posição registrada manualmente, se existir, tem prioridade na lista. O painel mostra a estimativa separada nos detalhes. A conferência não confirma posição financeira nem altera reembolsos. O worker procura o ID enviado em ordem decrescente, conta a própria mensagem e as anteriores visíveis, sem somar mensagens de serviço nem preencher buracos nos IDs. A contagem é por mensagem, não por participante.

- Fechado — tenta obter o último ID visível antes do horário enquanto o grupo está fechado. Conta a partir do segundo agendado e depois desse ID. Não existe aqui um ID garantido do instante da mudança de permissão. Conversas de administradores, exclusões, atrasos na abertura, histórico restrito e relógios divergentes podem afetar a estimativa.
- Com OK — exclui o ID do sinal da guia e mensagens anteriores quando o sinal foi registrado.
- Sem OK — usa o segundo agendado. Empates de horário são ordenados pelo histórico do grupo.
- A mensagem precisa estar presente e o histórico analisado não pode ultrapassar o limite de 5.000 itens sem uma fronteira. Resultado inconclusivo não substitui uma estimativa anterior. Reconfira no grupo antes de qualquer decisão de garantia.

A espera inicial padrão é de 8 segundos, configurável por POSITION_DELAY_SECONDS. Reservas reutilizam a conexão. Sessões salvas usam a rotina de conferência em segundo plano a cada 10 segundos, com proteção contra concorrência e envios próximos. A recuperação automática considera as últimas duas horas e até seis leituras. Não há como recuperar automaticamente um envio antigo sem ID salvo.

## Envio

O worker compartilha a abertura apenas entre escutas preparadas no mesmo processo, mesmo grupo e mesmo horário, com estado anterior fechado. A consulta auxiliar de permissões não bloqueia o evento. Na ausência do sinal, a consulta passa a ter intervalo de um segundo nos primeiros dez segundos e cinco segundos depois, além do tempo de rede. O log de confirmação indica a origem do gatilho. O pedido de envio continua protegido por uma operação atômica no banco. O worker desativa a repetição de chamadas RPC pela configuração request_retries. Reconexões anteriores ao disparo continuam possíveis. Falhas após o início podem ser inconclusivas. Verifique o grupo antes de qualquer ação manual.

## Verificação local

- Python 3.12, PostgreSQL isolado, Telegram simulado. 74 testes passaram e 7 falharam. As sete falhas anteriores continuam em tests/test_reliability.py. Três cenários de test_delivery, dois de test_stale, test_claim_race e test_legacy_history esperam limpeza de sessão ou destino que a versão recebida mantém. A política de retenção não foi alterada.
- tests/test_queue.py simula duas origens, uma abertura, duas mensagens em posições diferentes, conferência posterior e consulta lenta concorrente. tests/test_position.py cobre o limite e a ausência da mensagem.
- Build do painel e testes de navegador tests/queue_smoke.py e tests/unified_smoke.py em Chromium, larguras 1440, 390 e 320 px, com dados fictícios.
- Antes da produção, compare em um grupo de teste a ordem visível com a estimativa. Abra para rascunho, feche e reabra após o horário. Confira que cada conta envia uma única vez e que a consulta continua funcionando se uma mensagem for apagada. Verifique também OK e horário fixo. A latência e a classificação reais dependem do Telegram.
