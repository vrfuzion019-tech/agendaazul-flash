# Magnata Telegramas • 4.2 • Agenda de clientes

Versão de 22/12/2026. Pacote de código para os serviços já existentes. A instalação não foi feita em produção.

## Agenda de clientes

A versão 4.2 atualiza a API, o painel e o esquema do PostgreSQL. O código do worker continua na versão magnata-4.1. A migração de inicialização adiciona personal_messages.customer, um índice e o vínculo automático com customers. Usa o telefone da conta salva para localizar a cliente, preserva o nome existente e cria um cadastro quando necessário. Os envios anteriores recebem esse vínculo. Nenhum envio é copiado para outra fila.

Agendamentos e Programadas compartilham a consulta por período, busca e status, com 50 resultados por página. A Visão geral inclui os envios no calendário, nos totais e no próximo disparo. A lista de Clientes contabiliza ambos os tipos de atendimento. Ver detalhes mostra os dados disponíveis, o texto da mensagem, o horário de Brasília, o destino, o gatilho e o resultado, quando disponível. Os envios por sessão salva não geram lançamento financeiro. Remover uma sessão não apaga o histórico da cliente.

Para validar, confira duas clientes com o mesmo grupo e horário, uma por formulário e outra por sessão salva. Teste o botão Ver detalhes em ambas. O roteiro tests/unified_smoke.py reproduz esse cenário apenas em ambiente descartável. Não reprograme envios que já existem.

## Sessões unificadas

A atualização de 4.1 para 4.1.1 muda a API e o painel. O worker mantém o identificador magnata-4.1 e não houve alteração no esquema do banco em relação à versão 4.1. Para aplicar somente essa atualização, publique o agenda-api. Se os dois serviços estiverem com deploy automático, programe a publicação fora da janela de envios.

- Sessões reúne as contas salvas e os vínculos por reserva numa lista paginada. A busca inclui nome, telefone e grupo. As datas delimitam as reservas. Contas salvas não dependem de data.
- Programar mensagem inicia um novo envio na conta salva ou abre a edição do pedido na reserva. Se faltar o grupo, escolha primeiro o destino. Clique no nome da cliente para abrir os detalhes.
- Verificar sessão consulta os grupos da conta salva, confere o destino da reserva ou consulta o último sinal do agente local. As proteções contra consultas próximas do envio permanecem.
- Remover uma conta salva cancela suas mensagens pessoais pendentes. Remover o vínculo de uma reserva preserva o pagamento e exige nova autorização antes do envio. Confirme o grupo e o horário no aviso. Uma tentativa já iniciada pode ser concluída.
- Concluir vínculo abre as reservas que ainda não têm sessão. Uma conta salva e uma reserva podem ter o mesmo número. Cada linha mantém seu próprio vínculo e os limites da autorização original.

## Destino do disparo

Em Dados do agendamento, confira Grupo de destino no Telegram e o ID do grupo. Grupo informado no formulário mantém a referência enviada pela cliente. O painel usa o destino no próximo disparo, nas sessões, na agenda e nas programadas. É possível procurar pelo nome ou ID. Em contas pessoais, a lista mostra o grupo selecionado e seu ID.

A tabela booking_destinations guarda o nome e o ID de cada destino gerenciado, sem credenciais. O histórico das novas reservas mantém o destino após o encerramento. A remoção de uma sessão antes do disparo desfaz o vínculo e remove o destino ativo.

Nos pedidos antigos com ID, a migração preserva o identificador. Use Verificar sessão antes da janela de preparação para preencher o nome a partir do Telegram. A preparação também tenta recuperar nomes ausentes com os dados já consultados pelo worker. Não há troca automática de grupo nem necessidade de repetir o agendamento. Registros antigos que perderam o ID não permitem reconstrução confiável do destino. O nome do formulário público vem da solicitação original. Se um formulário individual antigo já tiver sido sobrescrito, o texto anterior pode não estar disponível.

A suíte inclui testes de recuperação de nomes, busca, preservação do destino no histórico e remoção do vínculo. O roteiro tests/destination_smoke.py usa um banco local descartável exclusivo e o painel em Chromium. Valida nome longo, ID e referência do formulário em 320, 390, 768 e 1440 px.

## Antes de publicar

1. Escolha um horário sem envios em preparação ou em andamento. A reinicialização do worker rompe a escuta de eventos. Confira se há tempo para testar e voltar à versão anterior antes do próximo compromisso.
2. Anote o commit anterior, faça backup do PostgreSQL e preserve as variáveis atuais. Não troque a SESSION_KEY. Confira se agenda-api e agenda-worker usam o mesmo banco, a mesma chave de sessão e as mesmas credenciais do aplicativo Telegram.
3. Extraia a pasta Magnata-Telegramas. Atualize o conteúdo na raiz do projeto, com Dockerfile, server e web no mesmo nível. Mantenha o repositório e os serviços existentes. Não suba arquivos .env ou sessões pessoais.
4. Publique o mesmo commit no agenda-api e no agenda-worker. Se o deploy automático estiver habilitado, acompanhe ambos até o fim. O comando do worker continua sendo python -m server.agent. Use uma instância do worker. Mantenha PRECONNECT_MINUTES consistente nos dois serviços, com padrão 4.
5. A migração automática cria session_checks e limpa dados temporários de autorização de reservas gerenciadas já encerradas ou incertas. O histórico das reservas e as contas pessoais cadastradas permanecem. A limpeza é local e não encerra dispositivos no aplicativo Telegram. Para encerrar um dispositivo, a titular pode usar Configurações → Dispositivos.
6. Confira o log “FLASH Worker de envio iniciado. build=magnata-4.1”, o indicador de worker online e a ausência de erros das duas filas. Se a versão divergir, confira os commits antes de aceitar novas reservas.

## Validação em grupo privado

- Com uma conta própria, faça uma reserva de teste para mais de 65 minutos à frente. Confira a última verificação nos detalhes. As verificações são programadas para cerca de 65 e 15 minutos antes, se houver tempo e disponibilidade. Conferem a autorização naquele instante. A preparação começa por volta de seis minutos antes na configuração padrão.
- Em Fechado, simule a abertura para rascunhos, feche e reabra após a hora combinada. Confira uma única mensagem no destino e o resultado no painel. Em Aberto com OK, confira se o áudio não libera o envio e se o sinal correto da guia libera. Em Aberto sem OK, confira o disparo pelo horário de Brasília.
- Se o painel mostrar resultado incerto, confira o grupo antes de qualquer nova tentativa. Se faltarem confirmações, suspenda novos agendamentos e confira os logs sem expor credenciais. Para recuar, use uma versão anterior de confiança em ambos os serviços. Voltar o código não restaura dados temporários já apagados. Não restaure uma fila antiga sobre a atual sem reconciliar as entregas.

## Alterações e cobertura

- Rede instável durante a preparação ou escuta permite novas tentativas dentro do prazo com a sessão autorizada. Uma tentativa de envio sem confirmação não volta automaticamente à fila. Timeout de conexão e ausência do sinal têm diagnósticos distintos.
- O sinal da guia aceita texto configurado, foto ou figurinha. Documentos comuns e áudios não autorizam nem com a legenda correspondente.
- A remoção local de uma sessão preserva o resultado de um envio iniciado. A API e o worker recuperam tentativas travadas há mais de 90 segundos para conferência. A resolução manual limpa os dados temporários.
- A seleção de grupo usa o destino obtido do Telegram. Alterar o nome de um grupo vinculado fica bloqueado também no servidor. A confirmação para WhatsApp usa Magnata Telegramas.
- O botão Verificar sessão consulta grupos. O acesso automático por leitura de códigos e os nove testes referentes ao fluxo antigo foram retirados. Uma autorização inválida requer participação da titular. A consulta manual fica bloqueada perto do horário para evitar concorrência com a preparação.
- 69 testes passaram em PostgreSQL local. Inclusos três grupos fechados simultâneos, reconexão durante a escuta, cancelamento durante nova tentativa, disputa de 30 execuções pela mesma reserva e um ensaio de 2.000 reservas sintéticas no caminho local da API. O ensaio não mede 2.000 envios Telegram.
- Build de produção do front e verificação estática Ruff F/E9 concluídos. Chromium com larguras de 320 a 1440 px em diferentes cenários, incluindo formulário, recuperação de falhas, painel e edição. A simulação não substitui aparelhos físicos, Telegram real ou o ambiente Render. Um sinal que só ocorreu durante uma desconexão pode ser perdido. Nenhuma posição ou latência é garantida.

Os testes de integração precisam de bases PostgreSQL locais, descartáveis e separadas, com nomes terminados em _test. Aponte TEST_DATABASE_URL e LOAD_DATABASE_URL apenas para essas bases. Instale requirements-dev.txt, compile o front em web com npm ci e npm run build e rode python -m pytest -q na raiz. Os roteiros tests/mobile_smoke.py e tests/desktop_smoke.py usam uma API de teste separada e Chromium.
