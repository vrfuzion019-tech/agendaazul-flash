# Magnata 4.6 — versão para validação

Base 4.5. Mudanças em server/agent.py, server/delivery.py e tests/test_closed_hint.py. A 4.6 não altera o banco, as modalidades abertas, o cadastro, a retenção de sessões ou o cálculo de reembolso. Instale API e worker juntos se aprovada, fora dos horários de envio. A verificação de saúde compara as versões dos dois.

## Fechado

A abertura de rascunho antes da hora não libera o envio. Entre 90 e 15 segundos antes da hora marcada, o primeiro texto OK (ignorando espaços nas extremidades e maiúsculas) ou figurinha recente, recebidos no grupo certo sem encaminhamento, solicita uma consulta das permissões. O modo Fechado em geral não salva o ID da guia. Nesse caso qualquer remetente pode provocar a consulta, uma vez por escuta. Não há reconhecimento do desenho da figurinha. Quando existe ID de guia na regra, o remetente precisa corresponder. O aviso não é uma autorização.

A consulta pode recuperar o estado fechado se o evento de fechamento após o rascunho foi perdido. Um resultado aberto nunca dispara pelo aviso. Se o fechamento ainda não estiver registrado, há uma leitura auxiliar perto de seis segundos antes do horário, mesmo sem aviso. Ambas têm limite de dois segundos e são independentes da escuta normal. Interrupções e atrasos podem impedir essas verificações. Se a abertura for anterior ao horário e o grupo continuar aberto, vale a regra de aguardar uma nova reabertura. Não troque Fechado por Aberto com OK para usar essa função.

Na abertura, mantém-se o controle de concorrência no PostgreSQL. Um novo aviso genérico durante a consulta de permissões permite uma leitura extra por rodada, sem autorizar uma mensagem pelo próprio aviso. Duas escutas no mesmo worker, grupo e horário podem alternar as consultas auxiliares no início da janela. Apenas uma delas adianta a primeira espera de 1 para 0,5 segundo. Não há repetição adicional do disparo.

## Diagnóstico

No Render, verifique as linhas FLASH verificação aviso e FLASH verificação final, com estado e duração da leitura ou tipo de erro. FLASH confirmado informa aviso, origem e abertura_local_ate_envio_ms. O valor mede da confirmação local da permissão ao início da chamada, excluindo o trânsito anterior do evento e a resposta do Telegram. -1 significa que a medição não se aplica. aviso=True significa que uma mensagem compatível foi vista. Não comprova a identidade da guia nem a posição.

## Teste

Em Python 3.12 com requirements-dev.txt, execute python -m pytest -q tests/test_closed_hint.py. São sete casos com relógio e Telegram simulados. A bateria completa requer bancos PostgreSQL locais descartáveis separados em TEST_DATABASE_URL e LOAD_DATABASE_URL, com nomes terminados em _test. Nunca use banco de produção. Veja resultados em laboratorio46. A bateria geral mantém falhas anteriores nas expectativas de remoção de sessão e de destino.
