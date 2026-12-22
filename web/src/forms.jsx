import {BookingStatus, BookingNote, useSavedNumbers, SessionCheck, GroupDetails} from "./bookingStatus";
import React, { useEffect, useState } from "react";
import { Check, ExternalLink, RefreshCw } from "lucide-react";
import {
  api,
  Badge,
  CopyText,
  dateKey,
  ErrorText,
  fmt,
  Logo,
  money,
  modes,
  Person,
  phone,
  short,
  time,
} from "./common";
function personData(f) {
  const number = f.get("phone").replace(/\D/g, "");
  return {
    name: f.get("name").trim(),
    phone: "+" + ([10, 11].includes(number.length) ? "55" : "") + number,
  };
}
function PersonFields() {
  return (
    <>
      <label>
        Nome completo
        <input
          name="name"
          autoComplete="off"
          minLength={2}
          maxLength={100}
          placeholder="Nome do cliente"
          required
        />
      </label>
      <label>
        Telefone do Telegram
        <input
          name="phone"
          type="tel"
          minLength={10}
          maxLength={22}
          placeholder="(11) 99999-9999"
          required
        />
      </label>
    </>
  );
}
export function New({ personOnly, initial, day, done, stamp }) {
  const [who, setWho] = useState(initial || null),
    [existing, setExisting] = useState(!!initial);
  const [q, search] = useState(""),
    [list, setList] = useState([]),
    [error, fail] = useState(""),
    [saving, busy] = useState(false);
  const today = dateKey(stamp),
    [date, setDate] = useState(day >= today ? day : today);
  const amount =
    date > today
      ? 6000
      : Date.parse(stamp) <= Date.parse(today+"T15:00:00-03:00")
        ? 7000
        : 7500;
  useEffect(() => {
    if (!existing) return;
    let alive = true;
    const timer = setTimeout(
      () =>
        api("customers?q=" + encodeURIComponent(q))
          .then((r) => alive && setList(r))
          .catch((e) => fail(e.message)),
      150,
    );
    return () => {
      alive = false;
      clearTimeout(timer);
    };
  }, [q, existing]);
  async function submit(e) {
    e.preventDefault();
    fail("");
    if (saving) return;
    busy(true);
    const f = new FormData(e.currentTarget);
    try {
      if (personOnly) {
        const row = await api("customers", personData(f));
        done({ person: row });
        return;
      }
      if (existing && !who) throw Error("Escolha um cliente na lista.");
      const data = await api("bookings", {
        customer: who?.id || null,
        new: existing ? null : personData(f),
        scheduled: date + "T" + f.get("when") + ":00-03:00",
        group_name: f.get("group"),
        paid: !!f.get("paid"),
      });
      done({ ...data, day: date });
    } catch (e) {
      fail(e.message);
    } finally {
      busy(false);
    }
  }
  return (
    <form className="flow" onSubmit={submit}>
      {!personOnly && (
        <div className="switch">
          <button
            type="button"
            className={!existing ? "chosen" : ""}
            onClick={() => {
              setWho(null);
              setExisting(false);
            }}
          >
            Novo cliente
          </button>
          <button
            type="button"
            className={existing ? "chosen" : ""}
            onClick={() => setExisting(true)}
          >
            Cliente cadastrado
          </button>
        </div>
      )}
      {!existing ? (
        <PersonFields />
      ) : who ? (
        <div className="line choice">
          <Person row={who} />
          <button type="button" className="link" onClick={() => setWho(null)}>
            Trocar
          </button>
        </div>
      ) : (
        <div className="selection">
          <input
            placeholder="Buscar por nome ou telefone"
            value={q}
            onChange={(e) => search(e.target.value)}
          />
          <div>
            {list.map((r) => (
              <button key={r.id} type="button" onClick={() => setWho(r)}>
                <Person row={r} />
              </button>
            ))}
            {!list.length && <p>Nenhum resultado.</p>}
          </div>
        </div>
      )}
      {!personOnly && (
        <>
          <div className="pair">
            <label>
              Data da visita
              <input
                type="date"
                required
                min={today}
                value={date}
                onChange={(e) => setDate(e.target.value)}
              />
            </label>
            <label>
              Horário de Brasília
              <input type="time" name="when" required />
            </label>
          </div>
          <label>
            Grupo do Telegram <small>Opcional</small>
            <input
              name="group"
              maxLength={100}
              placeholder="O cliente pode preencher depois"
            />
          </label>
          <div className="quote">
            <div className="line">
              <b>Valor por serviço</b>
              <strong>{money(amount)}</strong>
            </div>
            <small>
              {date > today
                ? "Agendamento antecipado"
                : "Solicitação no mesmo dia"}{" "}
              · Pagamento único
            </small>
          </div>
          <label className="consent">
            <input type="checkbox" name="paid" />
            <span>
              Já conferi o recebimento do Pix.
              <small>Marque para reservar e gerar o link de cadastro.</small>
            </span>
          </label>
        </>
      )}
      <ErrorText msg={error} />
      <button className="primary big" disabled={saving}>
        {saving
          ? "Salvando…"
          : personOnly
            ? "Salvar cliente"
            : "Criar agendamento"}
      </button>
    </form>
  );
}
const actionNames = {
  create: "Solicitação registrada",
  pay: "Recebimento confirmado",
  consent: "Cadastro e autorização recebidos",
  verified: "Telefone confirmado pelo Telegram",
  manual_sent: "Envio conferido no grupo",
  link: "Novo link gerado",
  link_agent: "Conta vinculada",
  claim: "Envio autorizado",
  sent: "Mensagem enviada",
  failed: "Envio falhou",
  uncertain: "Verificar entrega",
  refund: "Pix devolvido",
  position: "Posição informada",
  cancel: "Reserva cancelada",
  full_refund: "Devolução integral liberada",
  resolve_sent: "Entrega confirmada",
  resolve_failed: "Falha confirmada",
  edit: "Agendamento editado",
  login_ok:"Conta vinculada",group_set:"Grupo definido",session_revoked:"Sessão revogada",
};
const reasons = {
  telegram_denied: "O Telegram recusou a operação.",
  flood_wait: "Limite temporário do Telegram. Nenhum reenvio automático.",
  network: "Falha de comunicação. Confira o grupo.",
  session: "Sessão indisponível.",
  no_trigger: "O gatilho não chegou a tempo.",
  permission: "Grupo indisponível.",
  late: "Janela de envio encerrada.",
};
export function Details({ id, formKey, onChange, close, initialEdit=false }) {
  const numbers=useSavedNumbers(true,id);
  const [r, set] = useState(null),
    [key, setKey] = useState(formKey),
    [pos, position] = useState(""),
    [error, fail] = useState(""),
    [busy, saving] = useState(false),
    [confirm, ask] = useState(null),
    [editing, setEditing] = useState(initialEdit),
    [editBody, setEditBody] = useState(""),
    [editDate, setEditDate] = useState(""),
    [editTime, setEditTime] = useState(""),
    [editGroup, setEditGroup] = useState(""),
    [editMode, setEditMode] = useState("clock"),
    [editGuide, setEditGuide] = useState(""),
    [editTrigger, setEditTrigger] = useState("OK");
  function get() {
    return api("bookings/" + id)
      .then((b) => {
        set(b);
        position(b.position || (b.detected_position ? String(b.detected_position) : ""));
        setEditBody(b.body || "");
        setEditGroup(b.group_name || "");
        setEditMode(b.mode || "clock");
        setEditGuide(b.guide?String(b.guide):"");
        setEditTrigger(b.trigger_text||"OK");
        if (b.scheduled) {
          const d = new Date(b.scheduled);
          // Formata em horário de Brasília (UTC-3)
          const brt = new Date(d.getTime() - 3 * 60 * 60 * 1000);
          setEditDate(brt.toISOString().slice(0, 10));
          setEditTime(brt.toISOString().slice(11, 16));
        }
      })
      .catch((e) => fail(e.message));
  }
  useEffect(() => {
    get();
  }, [id]);
  useEffect(()=>{
    if (initialEdit && r && editing) {
      document.querySelector("dialog .booking-editor")?.scrollIntoView({block:"start"});
    }
  },[initialEdit,r,editing]);
  async function act(action, extra = {}) {
    fail("");
    saving(true);
    try {
      const data = await api("bookings/" + id, {
        action,
        position: action === "position" ? Number(pos) : null,
        ...extra,
      });
      setKey(data.key);
      ask(null);
      setEditing(false);
      await get();
      onChange(actionNames[action] || "Atualizado");
    } catch (e) {
      fail(e.message);
    } finally {
      saving(false);
    }
  }
  async function saveEdit(e) {
    e.preventDefault();
    if (busy) return;
    const payload = {};
    if (editDate && editTime) {
      payload.scheduled = editDate + "T" + editTime + ":00-03:00";
    }
    if (editBody && editBody !== (r.body || "")) payload.body = editBody;
    if (!r.chat_id && editGroup && editGroup !== (r.group_name || ""))
      payload.group_name = editGroup;
    if (r.consent && editMode && editMode !== (r.mode || "")) payload.mode = editMode;
    if(editMode==="ok"&&r.consent&&r.delivery!=="manual"){
      if(!/^\d+$/.test(editGuide)||!editTrigger.trim()){fail("Informe o ID numérico e o texto da guia.");return;}
      payload.guide=Number(editGuide);payload.trigger_text=editTrigger;
    }
    if (!Object.keys(payload).length) {
      setEditing(false);
      return;
    }
    await act("edit", payload);
  }
  async function revokeSession() {
    if (!window.confirm("Remover a sessão do sistema? Um envio já iniciado pode ser concluído. Para encerrar o acesso no Telegram, use Dispositivos no aplicativo.")) return;
    saving(true);
    try {
      const result = await api("bookings/" + id + "/session/revoke", {});
      await get();
      onChange(result.state === "sending" ? "Sessão removida. Já havia um envio em andamento. Confira o resultado antes de repetir." : "Sessão removida do sistema.");
    } catch (e) {
      fail(e.message);
    } finally {
      saving(false);
    }
  }
  async function recheckPosition() {
    saving(true);
    fail("");
    try {
      const result = await api("bookings/" + id + "/position/recheck", {});
      await get();
      onChange("Posição reconferida: " + result.position + ". Confira no grupo antes de salvar.");
    } catch (e) {
      fail(e.message);
    } finally {
      saving(false);
    }
  }
  if (!r) return <p>{error || "Carregando…"}</p>;
  const link = key
    ? location.origin + location.pathname + "#cadastro/" + key
    : null;
  const canCancel = ["unpaid", "form", "ready", "linked"].includes(r.state);
  const preview = pos > 37 ? r.price : pos > 32 ? r.price / 2 : 0;
  const confirmButton = (text, action, msg, css = "primary") => (
    <button
      className={css}
      disabled={busy}
      onClick={() => ask({ text, action, msg })}
    >
      {text}
    </button>
  );
  return (
    <div className="flow">
      <div className="line identity">
        <Person row={r} />
        <BookingStatus row={r} numbers={numbers}/>
      </div>
      <BookingNote row={r} numbers={numbers}/>
      <SessionCheck row={r}/>
      
      {(r.delivery === "managed" || !r.delivery) && r.consent && r.paid && ["ready", "linked"].includes(r.state) && (
        <div className="managed-login-block">
          {(!r.session_phone || !r.chat_id) && (
            <LoginWizard
              bookingId={id}
              phone={r.phone}
              resume={!!r.session_phone}

              onDone={() => {get();onChange("Grupo definido.");}}
            />
          )}
          {r.session_phone && (
            <div className="line">
              <span>Sessão</span>
              <b>
                {r.session_phone} · {r.chat_id ? "grupo definido" : "escolha o grupo"}
              </b>
              <button
                className="ghost"
                disabled={busy}
                title="Verificar acesso aos grupos sem iniciar outro login"
                onClick={async () => {

                  saving(true);
                  try {
                    const result = r.chat_id ? await api("bookings/" + id + "/check-destination", {}) : await api("bookings/" + id + "/groups");
                    if (r.chat_id && !result.target_present) throw Error("O grupo vinculado não foi encontrado. Confira o destino.");
                    await get();
                    onChange("Sessão verificada. A lista de grupos está acessível.");
                  } catch (e) {
                    fail(e.message);
                  } finally {
                    saving(false);
                  }
                }}
              >
                <RefreshCw /> Verificar sessão
              </button>
              <button className="ghost" disabled={busy} onClick={revokeSession}>
                Revogar sessão
              </button>
            </div>
          )}
        </div>
      )}

      {(r.delivery === "managed" || !r.delivery) && r.session_phone && !["ready", "linked"].includes(r.state) && (
        <div className="line">
          <span>Sessão</span>
          <b>{r.session_phone} · sessão mantida</b>
          <button className="ghost" disabled={busy} onClick={revokeSession}>Revogar sessão</button>
        </div>
      )}

      {r.intake_id&&<p className="quote">Recebido pelo formulário público · Protocolo {r.intake_id.slice(0,8).toUpperCase()}</p>}
      <div className="summary">
        <div className="line">
          <span>Visita</span>
          <b>
            {short(r.scheduled)} às {time(r.scheduled)} · Brasília
          </b>
        </div>
        <GroupDetails row={r}/>
        {r.identity_at && (
          <div className="line">
            <span>Identificação</span>
            <b>
              {r.simulated ? "Simulada" : "Telegram confirmado"} ·{" "}
              {short(r.identity_at)} às {time(r.identity_at)}
            </b>
          </div>
        )}
        {r.visitor_name && (
          <div className="line">
            <span>Nome informado</span>
            <b>{r.visitor_name}</b>
          </div>
        )}
        {r.whatsapp && (
          <div className="line">
            <span>WhatsApp</span>
            <b>{phone(r.whatsapp)}</b>
          </div>
        )}
        {r.unit_name && (
          <div className="line">
            <span>Unidade</span>
            <b>{r.unit_name}</b>
          </div>
        )}
        {r.delivery && r.consent && (
          <div className="line">
            <span>Envio</span>
            <b>
              {r.delivery === "manual" ? "Pelo cliente" : r.delivery === "managed" ? "Servidor" : "Agente do titular"}
            </b>
          </div>
        )}
        {r.mode && (
          <div className="line">
            <span>Tipo</span>
            <b>{modes[r.mode]}</b>
          </div>
        )}
        {r.guide && (
          <div className="line">
            <span>Gatilho</span>
            <b>
              {r.trigger_text} · Guia {r.guide}
            </b>
          </div>
        )}
        <div className="line">
          <span>{r.paid ? "Pix confirmado" : "A receber"}</span>
          <b>{money(r.price)}</b>
        </div>
        {r.state === "linked" && (
          <div className="line">
            <span>Sessão</span>
            <Badge state={r.delivery==="managed"?(r.chat_id?"configured":"pending"):r.online ? "online" : "offline"} />
          </div>
        )}
        {r.body && (
          <details>
            <summary>Mensagem do cliente</summary>
            <p className="wrap">{r.body}</p>
          </details>
        )}
      </div>
      {(r.prepared_at||r.triggered_at||r.attempted_at||r.confirmed_at)&&(
        <div className="delivery-trace">
          {[[r.prepared_at,"Preparação"],[r.triggered_at,"Gatilho"],[r.attempted_at,"Tentativa"],[r.confirmed_at,"Confirmação"]].filter(([v])=>v).map(([v,label])=>(
            <div key={label}><span>{label}</span><b>{fmt(v,{hour:"2-digit",minute:"2-digit",second:"2-digit",fractionalSecondDigits:3})}</b></div>
          ))}
          {r.mode==="clock"&&r.attempted_at&&<div><span>Horário → tentativa</span><b>{Math.max(0,new Date(r.attempted_at)-new Date(r.scheduled))} ms</b></div>}
          {r.dispatch_ms!=null&&<div><span>Gatilho → tentativa local</span><b>{r.dispatch_ms.toFixed(2)} ms</b></div>}
          {r.telegram_ms!=null&&<div><span>Resposta do Telegram</span><b>{r.telegram_ms.toFixed(2)} ms</b></div>}
        </div>
      )}
      {["unpaid", "form", "ready", "linked"].includes(r.state) && (
        <div className="flow quote">
          {!editing ? (
            <button
              className="secondary"
              disabled={busy}
              onClick={() => setEditing(true)}
            >
              Editar horário / mensagem
            </button>
          ) : (
            <form className="flow booking-editor" onSubmit={saveEdit}>
              <b>Editar agendamento</b>
              <div className="row2">
                <label>
                  Data
                  <input
                    type="date"
                    required
                    value={editDate}
                    onChange={(e) => setEditDate(e.target.value)}
                  />
                </label>
                <label>
                  Horário (Brasília)
                  <input
                    type="time"
                    required
                    value={editTime}
                    onChange={(e) => setEditTime(e.target.value)}
                  />
                </label>
              </div>
              <label>
                Grupo informado
                <input
                  value={editGroup}
                  readOnly={!!r.chat_id}
                  maxLength={100}
                  onChange={(e) => setEditGroup(e.target.value)}
                  placeholder="Nome do grupo"
                />
              </label>
              {(r.consent || ["ready", "linked"].includes(r.state)) && (
                <>
                  <label>
                    Tipo de envio
                    <select
                      value={editMode}
                      onChange={(e) => setEditMode(e.target.value)}
                    >
                      <option value="clock">Aberto sem OK</option>
                      <option value="ok">Aberto com OK</option>
                      <option value="closed">Fechado</option>
                    </select>
                  </label>
                  {editMode==="ok"&&r.delivery!=="manual"&&<div className="row2"><label>ID da guia<input required inputMode="numeric" pattern="[0-9]+" value={editGuide} onChange={e=>setEditGuide(e.target.value)}/></label><label>Gatilho<input required maxLength={96} value={editTrigger} onChange={e=>setEditTrigger(e.target.value)}/></label></div>}
                  <label>
                    Mensagem
                    <textarea
                      rows={4}
                      maxLength={1000}
                      value={editBody}
                      onChange={(e) => setEditBody(e.target.value)}
                      placeholder="Texto que será enviado"
                      required={!!r.body}
                    />
                  </label>
                </>
              )}
              <div className="actions">
                <button
                  type="button"
                  className="secondary"
                  disabled={busy}
                  onClick={() => setEditing(false)}
                >
                  Cancelar
                </button>
                <button type="submit" className="primary" disabled={busy}>
                  Salvar alterações
                </button>
              </div>
            </form>
          )}
        </div>
      )}
      {r.reason && <p>{reasons[r.reason]||"Confira o resultado do envio no grupo."}</p>}
      {confirm ? (
        <div className="flow quote">
          <p>{confirm.msg}</p>
          <div className="actions">
            <button
              disabled={busy}
              className="secondary"
              onClick={() => ask(null)}
            >
              Voltar
            </button>
            <button
              disabled={busy}
              className="primary"
              onClick={() => act(confirm.action)}
            >
              {confirm.text}
            </button>
          </div>
        </div>
      ) : (
        <>
          {r.state === "unpaid" &&
            confirmButton(
              "Confirmar recebimento",
              "pay",
              "Já conferiu no extrato o Pix de " +
                money(r.price) +
                (r.intake_id?"? Os dados do formulário serão mantidos; a confirmação libera o vínculo da conta.":"? A confirmação reserva o serviço e libera o cadastro."),
            )}
          {r.state === "form" && link && (
            <div className="flow quote">
              <b>Link individual de cadastro</b>
              <p>
                Envie ao cliente agora. O link só pode ser usado uma vez e não
                será exibido novamente.
              </p>
              <CopyText value={link} />
              <a className="link" href={link} target="_blank" rel="noreferrer">
                Abrir formulário <ExternalLink />
              </a>
            </div>
          )}
          {["form", "ready"].includes(r.state) && !link && !r.intake_id && (
            <>
              <p>
                {r.state === "form"
                  ? "Aguardando o preenchimento pelo cliente."
                  : r.delivery === "manual"
                    ? "O cliente fará o envio no próprio Telegram. Confira a mensagem no grupo antes de registrar a entrega."
                    : "O titular deve vincular sua conta no próprio dispositivo no dia da visita."}
              </p>
              {confirmButton(
                "Gerar novo link",
                "link",
                "O link anterior e o cadastro pendente serão invalidados. O cliente precisará preencher os dados novamente.",
                "secondary",
              )}
            </>
          )}
          {r.delivery === "manual" &&
            r.state === "ready" &&
            new Date(r.scheduled) <= new Date() &&
            confirmButton(
              "Confirmar envio no grupo",
              "manual_sent",
              "Você conferiu a mensagem do cliente no grupo? Esta ação registra a entrega e libera o cálculo de garantia.",
            )}
          {r.state === "sent" && !r.returned && (
            <form
              className="flow"
              onSubmit={(e) => {
                e.preventDefault();
                act("position");
              }}
            >
              <label>
                Posição no grupo do Telegram
                <input
                  type="number"
                  placeholder="Ex. 35"
                  required
                  min="1"
                  max="1000000"
                  value={pos}
                  onChange={(e) => position(e.target.value)}
                />
              </label>
              <small>
                Use a ordem das mensagens no grupo. Desconsidere o caderno da
                guia.
              </small>
              {r.detected_position && !r.position && (
                <small className="quote">
                  Posição detectada automaticamente: <b>{r.detected_position}</b>
                  {r.position_checked_at ? " · " + fmt(r.position_checked_at,{hour:"2-digit",minute:"2-digit"}) : ""}.
                  Contada 1 minuto após o envio, entre todas as mensagens do grupo a partir do gatilho. Confira no grupo antes de salvar.
                </small>
              )}
              {r.sent_message_id && r.has_session && (
                <button type="button" className="ghost" disabled={busy} onClick={recheckPosition}>
                  <RefreshCw /> Reconferir posição
                </button>
              )}
              {pos > 0 && (
                <div className="line">
                  <b>Devolução calculada</b>
                  <strong>{money(preview)}</strong>
                </div>
              )}
              <button
                className="secondary"
                disabled={busy || Number(pos) === r.position}
              >
                Salvar posição
              </button>
            </form>
          )}
          {r.state === "uncertain" && (
            <>
              <p>
                Confira no Telegram antes de conciliar. O sistema não repetirá a
                mensagem.
              </p>
              {confirmButton(
                "Chegou ao grupo",
                "resolve_sent",
                "Confirma a entrega verificada no grupo?",
              )}
              {confirmButton(
                "Não foi enviada",
                "resolve_failed",
                "Confirma que a mensagem não consta no grupo?",
                "secondary",
              )}
            </>
          )}
          {["expired", "cancelled", "failed"].includes(r.state) &&
            r.paid &&
            !r.refund &&
            confirmButton(
              "Liberar devolução integral",
              "full_refund",
              "Registrar o valor integral como pendente de devolução?",
              "secondary",
            )}
          {r.refund > 0 &&
            (r.returned ? (
              <p className="quote">
                Pix de {money(r.refund)} devolvido em {short(r.returned)} às{" "}
                {time(r.returned)}.
              </p>
            ) : (
              confirmButton(
                "Registrar Pix devolvido",
                "refund",
                "Confirma que já devolveu " +
                  money(r.refund) +
                  " por Pix? O painel registra a operação manual.",
              )
            ))}
          {canCancel &&
            confirmButton(
              "Cancelar agendamento",
              "cancel",
              "O vínculo será revogado e o envio bloqueado. Qualquer devolução deverá ser conferida manualmente.",
              "danger",
            )}
        </>
      )}
      <ErrorText msg={error} />
      {r.history.length > 0 && (
        <details>
          <summary>Histórico do serviço</summary>
          {r.history.map((x, i) => (
            <div key={i} className="line">
              <span>{actionNames[x.action]}</span>
              <small>
                {short(x.at)} às {time(x.at)}
              </small>
            </div>
          ))}
        </details>
      )}
      <button className="secondary" onClick={close}>
        Fechar
      </button>
    </div>
  );
}

export function Login({ onSuccess }) {
  const [error, fail] = useState("");
  async function login(e) {
    e.preventDefault();
    try {
      await api("login", { password: e.currentTarget.password.value });
      onSuccess();
    } catch (e) {
      fail(e.message);
    }
  }
  return (
    <main className="public login-page">
      <form className="card flow" onSubmit={login}>
        <div className="login-banner"><Logo /></div>
        <h1>Acesso administrativo</h1>
        <label>
          Senha do painel
          <input
            type="password"
            name="password"
            autoComplete="current-password"
            required
          />
        </label>
        <ErrorText msg={error} />
        <button className="primary big">Entrar</button>
      </form>
    </main>
  );
}

export { ClientForm } from "./visit";



/* ------------------------------------------------------------------ */
/* Login gerenciado da conta Telegram (painel)                         */
/* ------------------------------------------------------------------ */
export function LoginWizard({ bookingId, phone, onDone, resume=false }) {
  const [stage, setStage] = useState(resume?"retry":"idle"); // idle | code | password | groups | done
  const [token, setToken] = useState("");
  const [code, setCode] = useState("");
  const [password, setPassword] = useState("");
  const [groups, setGroups] = useState([]);
  const [msg, setMsg] = useState("");
  const [error, fail] = useState("");
  const [busy, setBusy] = useState(false);
  const [phoneInput, setPhone] = useState(phone || "");

  async function start() {
    fail("");
    setBusy(true);
    try {
      const r = await api("bookings/" + bookingId + "/login/start", {
        phone: phoneInput,
      });
      setToken(r.token);
      setStage(r.stage);
      setMsg(r.message || "");
    } catch (e) {
      fail(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function sendCode() {
    fail("");
    setBusy(true);
    try {
      const r = await api("bookings/" + bookingId + "/login/code", {
        token,
        code,
      });
      setStage(r.stage);
      setMsg(r.message || "");
      if (r.stage === "done") {
        await loadGroups();
      }
    } catch (e) {
      fail(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function sendPassword() {
    fail("");
    setBusy(true);
    try {
      const r = await api("bookings/" + bookingId + "/login/password", {
        token,
        password,
      });
      setStage(r.stage);
      setMsg(r.message || "");
      if (r.stage === "done") {
        await loadGroups();
      }
    } catch (e) {
      fail(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function loadGroups() {
    fail("");setBusy(true);setStage("loading");
    try {
      const r = await api("bookings/" + bookingId + "/groups");
      setGroups(r.groups || []);
      setStage("groups");
    } catch (e) {
      fail(e.message);
      setStage("retry");
    } finally { setBusy(false); }
  }

  async function chooseGroup(g) {
    fail("");
    setBusy(true);
    try {
      await api("bookings/" + bookingId + "/group", {
        chat_id: g.id,
      });
      setStage("done");
      setMsg("Grupo definido. O worker enviará no horário programado.");
      onDone && onDone();
    } catch (e) {
      fail(e.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="login-wizard card">
      <h3>{resume?"Escolher grupo de destino":"Conectar conta Telegram da cliente"}</h3>
      {stage==="loading"&&<p role="status">Consultando os grupos…</p>}
      {["groups","retry"].includes(stage)&&<button className="secondary" disabled={busy} onClick={loadGroups}>{stage==="retry"?"Carregar grupos":"Atualizar grupos"}</button>}
      <p className="hint">
        A autorização do Telegram é uma etapa separada. Vincule somente uma conta com
        consentimento do titular. Não solicite códigos ou senhas pelo WhatsApp.
        A verificação usa a sessão vinculada sem solicitar um novo código.
      </p>
      <ErrorText msg={error}/>
      {msg && <p className="ok-msg">{msg}</p>}

      {stage === "idle" && (
        <div className="stack">
          <label>
            Telefone (com DDI)
            <input
              value={phoneInput}
              onChange={(e) => setPhone(e.target.value)}
              placeholder="+5511999999999"
            />
          </label>
          <button className="primary" disabled={busy} onClick={start}>
            Enviar código
          </button>
        </div>
      )}

      {stage === "code" && (
        <div className="stack">
          <label>
            Código recebido pelo cliente
            <input
              value={code}
              onChange={(e) => setCode(e.target.value)}
              placeholder="12345"
              autoFocus
            />
          </label>
          <button className="primary" disabled={busy || !code} onClick={sendCode}>
            Confirmar código
          </button>
        </div>
      )}

      {stage === "password" && (
        <div className="stack">
          <label>
            Senha de verificação em duas etapas (2FA)
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoFocus
            />
          </label>
          <button
            className="primary"
            disabled={busy || !password}
            onClick={sendPassword}
          >
            Confirmar senha 2FA
          </button>
        </div>
      )}

      {stage === "groups" && (
        <div className="stack">
          <p>Selecione o grupo de destino:</p>
          <ul className="group-list">
            {groups.map((g) => (
              <li key={g.id}>
                <button disabled={busy} onClick={() => chooseGroup(g)}>
                  {g.name || g.id}
                </button>
              </li>
            ))}
          </ul>
          {!groups.length && <p>Nenhum grupo encontrado nesta conta.</p>}
        </div>
      )}

      {stage === "done" && (
        <p className="ok-msg">
          Conta pronta. O envio ocorrerá no horário programado pelo worker.
        </p>
      )}
    </div>
  );
}
