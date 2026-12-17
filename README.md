# Agenda Azul

Painel de agendamento de senhas para visitas pelo Telegram. Cobrança por serviço. O administrador confirma o Pix, faz o login da conta do cliente (código + 2FA via atendimento no WhatsApp), programa o envio e acompanha o resultado. A sessão do cliente é **temporária** e é apagada após o envio.

## Minhas contas Telegram (novo)

1. Abra **Sessões → Adicionar sessão** no painel administrativo.
2. Digite seu telefone completo, com DDI (ex.: +5511999999999).
3. Confirme o código recebido no Telegram/SMS. Se a conta tiver verificação em duas etapas, digite sua senha 2FA (não é o PIN local do aplicativo).
4. A conexão fica salva no PostgreSQL, cifrada com SESSION_KEY. A janela para programar a mensagem aparece automaticamente após o login.
5. Escolha um grupo real listado pela sua conta, data e hora de Brasília, modalidade (Aberto sem OK / Aberto com OK / Fechado) e texto da mensagem. Para Aberto com OK, informe o ID numérico do remetente autorizado e texto de autorização.
6. Clique em **Agendar envio**. A fila pessoal aparece em **Sessões** e **Programadas**, sem afetar clientes, valores ou pagamentos.
7. Para outro envio, entre em **Sessões → Programar mensagem** na conta salva. Atualize os grupos se necessário.
8. Para cancelar um envio pendente, use o botão na lista. Para remover a conta, clique em **Remover** (apaga a sessão local e cancela os pendentes). Para encerrar a autorização também no Telegram, acesse Configurações → Dispositivos no aplicativo Telegram.

A conta pessoal não é apagada após um disparo. O sistema permite várias contas e vários envios futuros, mas não aceita janelas de envio/preparação sobrepostas para a mesma conta. Isso evita o uso simultâneo da mesma autorização Telegram por conexões diferentes. A listagem de grupos usa cache e pode ser atualizada quando o worker não está usando a conta. Use somente contas e grupos em que possui autorização.

### Como atualizar uma implantação existente no Render

- Substitua os arquivos de código no repositório GitHub e faça commit; mantenha suas variáveis de ambiente e banco de dados existentes.
- Faça o deploy da nova versão do Web Service e do Background Worker (ambos precisam usar o código atualizado).
- A migração é automática no startup do Web Service: cria tabelas novas sem apagar reservas existentes. Não apague o banco.
- Confira TG_API_ID, TG_API_HASH e a **mesma** SESSION_KEY no Web Service e no Background Worker. Não troque uma chave válida existente, pois sessões cifradas com ela se tornariam inacessíveis.
- Se ainda não criou a chave, execute localmente `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` e coloque o resultado nas variáveis do Render, nunca no GitHub.
- Mantenha uma única instância do Web Service (login interativo em memória), HTTPS e o Background Worker ativo.
- Em execução demo, login real fica desabilitado.
- O painel não envia mensagens diretamente: o worker é indispensável e deve apontar para o mesmo PostgreSQL. Os envios dependem de conexão, permissões e limites do Telegram; não há garantia de latência exata.

## Fluxo operacional (produção)

1. **Admin** cria o agendamento (cliente + data/hora da visita).
2. Cliente recebe o link do formulário, preenche os dados da visita.
3. Cliente é orientado a falar no WhatsApp **(11) 97646-9685** para efetuar o Pix com o atendimento.
4. Atendimento confirma o pagamento no painel (`Confirmar recebimento`).
5. No detalhe do agendamento, admin clica em **Logar conta Telegram**:
   - Informa o telefone (ou usa o cadastrado)
   - Código chega no dispositivo do cliente → cliente envia no WhatsApp → admin cola
   - Se houver 2FA, o mesmo processo com a senha de verificação em duas etapas
6. Admin seleciona o **grupo** de destino na lista da conta.
7. O **worker** (Background Worker) pré-conecta a sessão minutos antes do horário, aguarda o gatilho (horário / OK / reabertura) e envia **uma única vez**.
8. Após envio (ou falha definitiva) a sessão é **apagada** automaticamente.

### Edição de mensagens programadas

- Aba **Programadas**: lista os envios futuros (`ready` / `linked` / `sending`).
- No detalhe de qualquer agendamento ainda não enviado, use **Editar horário / mensagem** para alterar data/hora, grupo, tipo de envio e texto da mensagem.

## Demonstração local

```sh
docker compose -f compose.demo.yaml up --build -d
```

Abra http://localhost:3000. Dados fictícios, sem Telegram real.

## Produção com Docker (VPS ou máquina própria)

```sh
python3 setup_env.py
# Preencha PUBLIC_ORIGIN=https://seu-dominio.com.br no .env
docker compose up -d --build --wait
```

Serviços:
- `api` – painel + API (porta 3000 no host)
- `worker` – envio programado
- `db` – PostgreSQL

Coloque um proxy reverso HTTPS (Caddy/Nginx) na frente da porta 3000.

## Produção no Render (recomendado se você já usa a plataforma)

1. Suba o repositório no GitHub.
2. No Render, use o arquivo `render.yaml` (Blueprint) ou crie manualmente:
   - **PostgreSQL** (pago)
   - **Web Service** (Docker, comando: `uvicorn server.api:app --host 0.0.0.0 --port $PORT`)
   - **Background Worker** (Docker, comando: `python -m server.agent`)
3. Variáveis de ambiente obrigatórias (Web + Worker):
   - `DATABASE_URL` (do Postgres do Render)
   - `ADMIN_HASH` (gerado por `setup_env.py`)
   - `SESSION_KEY` (Fernet key – 32 bytes url-safe base64)
   - `TG_API_ID` e `TG_API_HASH` (my.telegram.org)
   - `PUBLIC_ORIGIN` = URL HTTPS do Web Service
4. Opcional: `TELEGRAM_CLIENT_ID` / `TELEGRAM_CLIENT_SECRET` se usar login oficial OIDC do Telegram no formulário do cliente.

O worker fica sempre ligado no plano pago e pré-conecta a sessão antes do horário, mantendo o envio o mais próximo possível do instante programado.

## Segurança

- Sessões StringSession são cifradas com Fernet (`SESSION_KEY`) e guardadas no PostgreSQL.
- Após `sent` / `failed` / `uncertain` definitivo a sessão temporária de cliente é apagada. Sessões pessoais são mantidas até remoção manual.
- Código e senha de 2FA nunca são logados nem armazenados.
- Login interativo usa estado em memória com TTL de 10 minutos.
- O painel admin usa cookie HttpOnly + senha scrypt.

## Formas de envio (gatilhos)

| Modalidade | Código | Gatilho de disparo |
|------------|--------|--------------------|
| Aberto sem OK | `clock` | Horário exato em Brasília (tolerância 15 s). Grupo permanece aberto. |
| Aberto com OK | `ok` | Autorização da guia após o horário: texto configurado **ou** figurinha/imagem. |
| Fechado | `closed` | Primeira **reabertura** da permissão de envio a partir do horário (ignora abertura para rascunhos e OK com grupo fechado). |

## Estrutura

```
AgendaAzul/
  server/
    api.py          # FastAPI – painel e endpoints de login
    agent.py        # Worker de envio (managed)
    telelogin.py    # Fluxo telefone → código → 2FA
    personal.py     # Contas pessoais e fila de mensagens
    identity.py     # OIDC Telegram (formulário do cliente)
    domain.py       # Regras de preço, janela, normalização
    schema.sql
  web/              # Interface React
  Dockerfile
  compose.yaml
  render.yaml
  setup_env.py
```

## Testes

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
export TEST_DATABASE_URL=postgresql://...
pytest -q
```

## Notas importantes

- Contas com 2FA exigem que o cliente forneça a senha de verificação em duas etapas ao atendimento.
- O envio é feito **pelo perfil do cliente** (userbot). Respeite os Termos de Serviço do Telegram.
- Não compartilhe `SESSION_KEY`, `ADMIN_HASH` nem dumps do banco contendo `session_enc`.

## FLASH — diagnóstico e disparo otimizado

**Atualize os dois serviços.** O Web Service e o Background Worker precisam
usar o mesmo commit e apontar para o mesmo banco PostgreSQL. O painel exibe
“FLASH · Worker online” apenas depois de confirmar o heartbeat do worker
atual (`flash-2`). Se não houver confirmação, verifique a implantação e
o comando **`python -m server.agent`** do Background Worker. Não troque a
`SESSION_KEY` nem apague as sessões existentes.

Logs esperados em Render → agenda-worker → Logs:
- `FLASH Worker de envio iniciado. build=flash-2`
- `FLASH heartbeat ONLINE`
- `FLASH fila recebida <id>`
- `FLASH preparado <id> ...`
- `FLASH confirmado <id> local_ms=... telegram_ms=...` ou resultado/motivo.

O sistema usa notificações PostgreSQL para acordar ao programar/cancelar uma
mensagem, polling de fallback de 0,5 s (configure `WORKER_POLL=0.5` no
worker se o Render preservar o valor anterior), sessão pré-conectada e
requisição MTProto construída antes do gatilho. O temporizador é monotônico;
a confirmação do agendamento é atômica para não enviar em duplicidade nem
ignorar cancelamentos. Os modos com OK e Fechado escutam eventos e o modo
Fechado tem consulta periódica limitada como fallback. As medidas em ms
mostram o tempo local após o gatilho, inclusive a confirmação no banco,
e o tempo da chamada ao Telegram. Não medem o tempo até outro aparelho
exibir a mensagem.

Mensagens cujo prazo terminou sem processamento são marcadas como falha,
inclusive se o worker estiver offline; elas não são reenviadas
automaticamente. Mensagens em resultado incerto devem ser verificadas no
grupo antes de tentar novamente. Depois do deploy, confirme o indicador
online e programe um **novo** envio de teste para daqui a 2 minutos, em
Aberto sem OK, num grupo de teste onde sua conta possa escrever.
A latência real depende do sistema operacional, do banco, da rede e do
Telegram. Não é possível garantir picosegundos, uma posição na fila,
nem que a mensagem seja a primeira de todas.

## Formulário público de clientes

O formulário público fica em `https://SEU-WEB-SERVICE.onrender.com/solicitar`.
No painel, abra **Solicitações** para copiar o link real e abrir a página. A cliente
pode informar nome, Telegram, WhatsApp, grupo, unidade, modalidade, horário
de Brasília, rascunho e até 14 datas nos próximos 90 dias. O formulário é
exclusivo para grupos do Telegram e não solicita códigos, senhas ou Pix.

1. A cliente envia o pedido e recebe um protocolo para comunicar ao atendimento.
2. Em **Solicitações**, abra os detalhes e aprove ou recuse. Para Aberto com OK,
   informe o ID numérico da guia e confirme o texto de autorização antes de aprovar.
3. Aprovar cria uma reserva por data em **Agendamentos**, com os dados já preenchidos
   e pagamento pendente. Uma reserva duplicada bloqueia toda a aprovação.
4. Após conferir o Pix, confirme o recebimento na reserva. Os dados do formulário
   são preservados, e a sessão Telegram ainda deve ser vinculada separadamente,
   com autorização do titular. O formulário por si só não vincula contas nem dispara mensagens.
5. A fila pessoal e o motor FLASH permanecem separados do recebimento do formulário
   e continuam funcionando conforme a versão anterior.

Os preços já definidos no Agenda Azul são usados por data. O valor exibido
durante o preenchimento é estimado e o servidor calcula o total ao receber o pedido.
A verificação aritmética é simples, de uso único e tem limites de tentativas;
não substitui um CAPTCHA robusto se o link receber tráfego elevado. A solicitação
é moderada antes de criar reservas. Nenhum dado de outras clientes é exibido
no formulário público.

Para atualizar no Render, faça commit dos arquivos e deploy de **ambos** os serviços
`agenda-api` e `agenda-worker`. As tabelas de solicitações serão criadas pelo script
de migração idempotente, sem remover os agendamentos ou sessões salvas.

## Otimização para smartphone

O formulário público usa uma coluna em telas de até 850 px; a revisão permanece
no fluxo da página, depois do calendário, com verificação, consentimento e botão
**Enviar solicitação**. O botão **Continuar para o resumo** apenas desloca a tela,
sem recarregar o formulário nem apagar os campos preenchidos.

No painel, os atalhos inferiores dão acesso a Início, Agenda, Solicitações,
Sessões e Mais. O menu Mais (ou menu superior) mantém todas as oito seções,
incluindo Programadas, Clientes, Financeiro e Regras do serviço.

Esta atualização altera a interface e os testes, não o motor de disparos,
o banco ou as variáveis de ambiente. Se a versão de formulários anterior já
está instalada, basta publicar os arquivos no GitHub e fazer deploy do
`agenda-api`; mantenha o `agenda-worker` em execução com a versão FLASH
correta. Nenhuma sessão precisa ser desconectada.

### Teste de regressão da interface

`tests/mobile_smoke.py` é um teste opcional de navegador (Playwright) que exige
a API local com o frontend compilado e um banco **descartável**. Ele verifica
320, 390, 430, 768 e 1280 px nas oito seções do painel e no formulário público,
envia uma solicitação fictícia e a aprova somente no banco de teste.
Não abre sessão Telegram nem envia mensagens reais.

```bash
python -m pip install playwright
python -m playwright install chromium
# Com a API de teste local em execução e a senha definida para o teste:
MOBILE_TEST_URL=http://127.0.0.1:8700 MOBILE_TEST_PASSWORD='senha-local-de-teste' python tests/mobile_smoke.py
```

## Formulário resiliente (correção de envio e verificação)

- A pergunta de segurança mantém validade de duas horas e usa um token aleatório
  de uso único, independente do IP. Trocar de Wi-Fi para dados móveis não a
  invalida. A proteção de tentativas e os limites por IP e por telefone continuam
  ativos; a soma não é um CAPTCHA robusto contra automação.
- Uma resposta incorreta permite corrigir a mesma pergunta (até cinco tentativas).
  Se a pergunta expirar, a interface carrega outra, mantendo os campos, datas
  e autorização preenchidos. Quando a verificação não carregar, use **Carregar
  verificação**.
- Os campos obrigatórios são validados explicitamente e a tela exibe o motivo
  quando o envio for impedido. O botão **Corrigir campo** leva ao campo indicado.
- Se a conexão cair durante o envio, o formulário mantém os dados em memória.
  **Confirmar envio novamente** repete o mesmo pedido: o servidor retorna o
  protocolo já emitido, se houver, sem duplicar a solicitação. Não recarregue
  ou feche a página enquanto estiver confirmando o envio.
- O frontend informa falhas de conexão e encerra esperas de rede excessivas.
  Uma falha de resposta não é tratada como confirmação de envio.

Para instalar sobre a versão Mobile, substitua os arquivos no GitHub e faça
Manual Deploy de `agenda-api`. Não há alteração de schema, configuração,
motor FLASH ou worker. Confirme se o deploy terminou e abra o link público
em uma nova aba. Confira a aba Solicitações antes de pedir a clientes que
reenviem formulários da versão antiga.

Os testes de regressão incluem troca de IP, expiração, limite de respostas
incorretas, oito reenvios concorrentes (um único pedido), recuperação de conexão
depois do commit, validação dos campos no smartphone e aprovação no painel.
