import {BookingStatus, BookingNote, destinationLabel, SessionCheck, useSavedNumbers} from "./bookingStatus";
import React, { useEffect, useState, useRef } from "react";
import { Smartphone, Plus, RefreshCw, Send, Trash2, Users, Zap, AlertTriangle, CheckCircle2 } from "lucide-react";
import { api, Badge, Pager, ErrorText, dateKey, time, full, modes, explain, fmt } from "./common";

export function AddSession({ done, close }) {
  const [stage, setStage] = useState("phone");
  const [phone, setPhone] = useState("+55");
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, fail] = useState("");
  const token = useRef("");
  const ended = useRef(false);
  useEffect(() => () => {
    ended.current = true;
    if (token.current) api("telegram-sessions/login/cancel", { token: token.current }).catch(() => {});
  }, []);
  async function submit(e) {
    e.preventDefault();
    fail(""); setBusy(true);
    try {
      const path = stage === "phone" ? "start" : stage;
      const payload = stage === "phone"
        ? {phone: phone.replace(/[\s()-]/g, "")}
        : {token: token.current, [stage === "code" ? "code" : "password"]: value};
      const result = await api("telegram-sessions/login/" + path, payload);
      if (ended.current) {
        if (result.token) api("telegram-sessions/login/cancel", {token: result.token}).catch(() => {});
        return;
      }
      if (result.token) token.current = result.token;
      setValue("");
      if (result.stage === "done") {
        token.current = "";
        done(result.account);
      } else setStage(result.stage);
    } catch (e) { if (!ended.current) fail(e.message); }
    finally { if (!ended.current) setBusy(false); }
  }
  async function restart() {
    setBusy(true); fail("");
    try {
      if (token.current) await api("telegram-sessions/login/cancel", {token: token.current});
      token.current = ""; setValue(""); setStage("phone");
    } catch (e) { fail(e.message); }
    finally { setBusy(false); }
  }
  return <form className="flow" onSubmit={submit}>
    <div className="personal-login-head">
      <span className="personal-icon"><Smartphone /></span>
      <div><b>Conectar minha conta Telegram</b><p>Use apenas uma conta que você controla.</p></div>
    </div>
    <div className="login-steps" aria-label="Etapa de login">
      {["Telefone", "Código", "2FA"].map((label,i) => <span key={label} className={i === ["phone","code","password"].indexOf(stage) ? "current" : ""}>{label}</span>)}
    </div>
    <ErrorText msg={error} />
    {stage === "phone" ? <>
      <label>Número de telefone com DDI
        <input type="tel" autoComplete="tel" required placeholder="+5511999999999" value={phone} onChange={e=>setPhone(e.target.value)} disabled={busy} />
      </label>
      <p className="hint">O Telegram enviará um código de acesso para confirmar sua identidade. Se a conta tiver 2FA, a senha será solicitada depois.</p>
    </> : <>
      <label>{stage === "code" ? "Código de confirmação" : "Senha de verificação em duas etapas (2FA)"}
        <input key={stage} autoFocus required disabled={busy} type={stage === "password" ? "password" : "text"} autoComplete={stage === "code" ? "one-time-code" : "off"} inputMode={stage === "code" ? "numeric" : "text"} maxLength={stage === "code" ? 12 : 128} value={value} onChange={e=>setValue(e.target.value)} />
      </label>
      <p className="hint">{stage === "code" ? "Confira o código recebido no seu Telegram ou por SMS. O fluxo expira em 10 minutos." : "Digite a senha 2FA configurada no Telegram. Não é o código de desbloqueio do aplicativo."}</p>
    </>}
    <button className="primary" disabled={busy} type="submit">{busy ? "Aguarde…" : stage === "phone" ? "Enviar código" : stage === "code" ? "Confirmar código" : "Conectar conta"}</button>
    {stage !== "phone" && <button type="button" className="secondary" disabled={busy} onClick={restart}>Recomeçar login</button>}
    <button type="button" className="ghost" disabled={busy} onClick={close}>Cancelar</button>
  </form>;
}

export function AccountSessions({rows, demo, open, onAdd, onProgram, onChange, onRefresh, offset, skip, more, children}) {
  const [error, fail] = useState("");
  const [busy, setBusy] = useState("");
  async function run(a, action) {
    const saved = a.source === "saved";
    const label = (a.name || "Conta") + " · " + (a.session_phone || a.phone);
    if (action === "remove") {
      const prompt = saved
        ? "Remover " + label + " do painel e cancelar as mensagens pendentes desta conta? Para encerrar a autorização no Telegram, use Dispositivos no aplicativo."
        : "Remover a sessão de " + label + " apenas da reserva de " + full(a.scheduled) + " às " + time(a.scheduled) + " (" + destinationLabel(a) + ")? O pagamento será mantido. Será preciso vincular a conta novamente para enviar.";
      if (!window.confirm(prompt)) return;
    }
    const route = saved ? "telegram-sessions/"+a.id : "bookings/"+a.id;
    setBusy(action+a.id);
    fail("");
    try {
      if (action === "remove") {
        const result = await api(route+(saved?"/remove":"/session/revoke"),{});
        onChange(saved ? "Sessão removida do painel." : result.state==="sending"
          ? "Envio já iniciado. Confira o resultado antes de repetir."
          : "Sessão removida desta reserva. Vínculo pendente.");
      } else if (saved) {
        const result = await api(route+"/groups/refresh",{});
        onChange("Sessão verificada. Grupos disponíveis — "+result.groups.length);
      } else if (a.delivery==="local") {
        const current = await api(route);
        onChange(current.online ? "Agente online." : "Agente sem sinal recente.");
      } else if (a.chat_id) {
        await api(route+"/check-destination",{});
        onChange("Sessão verificada e destino confirmado.");
      } else {
        const result = await api(route+"/groups");
        onChange("Sessão verificada. Selecione o grupo de destino entre os "+result.groups.length+" disponíveis.");
      }
    } catch(e) {fail(label+" — "+e.message);}
    finally {setBusy("");}
  }
  return <section className="card personal-panel unified-sessions">
    <div className="sectionhead">
      <div><p className="hint">As datas filtram os agendamentos. As contas salvas ficam disponíveis em qualquer período.</p></div>
      <button className="secondary" disabled={!!busy} onClick={()=>{fail("");onRefresh();}}><RefreshCw/> Atualizar</button>
    </div>
    {children}
    <ErrorText msg={error} />
    {demo && <p className="quote">A demonstração não permite conectar contas reais.</p>}
    {!rows ? <p className="hint">Carregando sessões…</p> : !rows.length ? <div className="personal-empty">
      <span className="personal-icon"><Smartphone /></span>
      <b>Nenhuma sessão encontrada</b>
      <button className="primary" disabled={demo} onClick={onAdd}><Plus /> Adicionar sessão</button>
    </div> : <div className="personal-accounts">
      {rows.map(a=>{
        const saved = a.source==="saved";
        const local = a.delivery==="local";
        const linked = saved || (a.state==="linked" && (local || a.has_session));
        const state = local && linked ? (a.online?"online":"offline") : linked && a.chat_id ? "configured" : "pending";
        const info = <><b>{a.name||"Conta Telegram"}</b><small>{a.session_phone || a.phone}</small>
          {!saved && <small>{full(a.scheduled)} às {time(a.scheduled)} · {destinationLabel(a)}</small>}
          {!saved && a.destination_name && a.destination_id && <small>ID {a.destination_id}</small>}
        </>;
        return <article className="personal-account" key={(saved?"account":"booking")+a.id}>
          <span className="personal-icon"><Smartphone/></span>
          {saved ? <div className="personal-account-name">{info}</div> :
            <button type="button" className="personal-account-name session-details" title="Ver dados do agendamento" onClick={()=>open(a)}>{info}</button>}
          {saved ? <span className="personal-saved">Sessão salva</span> : <Badge state={state}/>}
          <div className="personal-account-actions">
            <button className="primary" disabled={!!busy || (saved && demo)} onClick={()=>linked && (saved || local || a.chat_id) ? onProgram(a) : open(a)}>
              <Send/> {linked ? "Programar mensagem" : "Concluir vínculo"}
            </button>
            {linked && <>
              <button className="secondary" disabled={!!busy || demo} onClick={()=>run(a,"check")}>
                <RefreshCw/> {busy==="check"+a.id ? "Verificando…" : "Verificar sessão"}
              </button>
              <button className="secondary" disabled={!!busy || demo} onClick={()=>run(a,"remove")}>
                <Trash2/> {busy==="remove"+a.id ? "Removendo…" : "Remover"}
              </button>
            </>}
          </div>
        </article>;
      })}
    </div>}
    <Pager n={more?50:0} page={offset} setPage={skip}/>
  </section>;
}

export function ProgramMessage({account, done, close}) {
  const [groups, setGroups] = useState([]);
  const [query, setQuery] = useState("");
  const [selected, select] = useState("");
  const [day, setDay] = useState(dateKey(new Date(Date.now()+5*60000)));
  const [hour, setHour] = useState(time(new Date(Date.now()+5*60000)));
  const [body, setBody] = useState("");
  const [mode, setMode] = useState("clock");
  const [guide, setGuide] = useState("");
  const [trigger, setTrigger] = useState("OK");
  const [busy, setBusy] = useState(true);
  const [error, fail] = useState("");
  const live = useRef(true);
  const route = "telegram-sessions/"+account.id;
  async function load(refresh=false) {
    setBusy(true); fail("");
    try {
      let r = await api(route+"/groups", undefined);
      if (live.current) setGroups(r.groups);
      if (refresh || !r.groups.length) {
        r = await api(route+"/groups/refresh", {});
        if (live.current) setGroups(r.groups);
      }
      if (live.current) select(s=>r.groups.some(g=>g.id===s)?s:"");
    } catch(e){if(live.current)fail(e.message);}
    finally{if(live.current)setBusy(false);}
  }
  useEffect(()=>{live.current=true;load();return()=>{live.current=false;};},[account.id]);
  async function submit(e) {
    e.preventDefault(); fail(""); setBusy(true);
    try {
      await api(route+"/messages", {chat_id:selected,scheduled:day+"T"+hour+":00-03:00",body,mode,
        ...(mode==="ok"?{guide:Number(guide),trigger_text:trigger}:{})});
      done();
    }catch(e){fail(e.message);}finally{setBusy(false);}
  }
  const visible=groups.filter(g=>g.name.toLowerCase().includes(query.toLowerCase()) || g.id===selected);
  return <form className="flow" onSubmit={submit}>
    <div className="personal-login-head"><span className="personal-icon"><Smartphone/></span><div><b>{account.name||"Conta Telegram"}</b><p>{account.phone}</p></div></div>
    <ErrorText msg={error}/>
    <div className="personal-groups-head"><b>Grupo de destino</b><button type="button" className="secondary" disabled={busy} onClick={()=>load(true)}><RefreshCw/> Atualizar grupos</button></div>
    <label>Buscar grupo<input placeholder="Digite o nome do grupo" value={query} onChange={e=>setQuery(e.target.value)}/></label>
    <label>Selecione o grupo
      <select required value={selected} onChange={e=>select(e.target.value)} disabled={busy}>
        <option value="">{busy ? "Consultando Telegram…" : "Escolha um grupo"}</option>
        {visible.map(g=><option key={g.id} value={g.id}>{g.name} ({g.id})</option>)}
      </select>
    </label>
    {!busy&&!groups.length && <p className="hint">Nenhum grupo disponível. Confira sua conta e atualize a lista.</p>}
    <div className="row2">
      <label>Data<input type="date" min={dateKey()} required value={day} onChange={e=>setDay(e.target.value)}/></label>
      <label>Horário (Brasília)<input type="time" required value={hour} onChange={e=>setHour(e.target.value)}/></label>
    </div>
    <label>Modalidade de envio<select value={mode} onChange={e=>setMode(e.target.value)}>{Object.entries(modes).map(([key,label])=><option key={key} value={key}>{label}</option>)}</select></label>
    <p className="hint">{explain[mode]}</p>
    {mode==="ok" && <div className="row2">
      <label>ID numérico da guia<input type="text" inputMode="numeric" pattern="[0-9]+" required value={guide} onChange={e=>setGuide(e.target.value)}/></label>
      <label>Texto de autorização<input required maxLength={96} value={trigger} onChange={e=>setTrigger(e.target.value)}/></label>
    </div>}
    <label>Mensagem<textarea required maxLength={1000} rows={4} placeholder="Digite a mensagem que será enviada" value={body} onChange={e=>setBody(e.target.value)}/></label>
    <p className="hint">O worker pré-conecta a conta e prepara a mensagem antes do gatilho. Use um horário com pelo menos 1 minuto de antecedência para testar; a precisão depende da rede e do Telegram.</p>
    <div className="actions"><button type="button" className="secondary" onClick={close} disabled={busy}>Cancelar</button><button type="submit" className="primary" disabled={busy||!selected||!body.trim()}><Send/> Agendar envio</button></div>
  </form>;
}

function mergeSchedules(bookings, messages, {day,end,q,status,now}) {
  const term=q.trim().toLowerCase();
  const manual=messages.filter(r=>{
    const date=dateKey(r.scheduled);
    return date>=day && date<=end &&
      (status && status!=="programadas" ? r.state===status :
        ["linked","sending"].includes(r.state) && Date.parse(r.scheduled)>=Date.parse(now)) &&
      [r.name,r.phone,r.group_name,r.destination_id,r.body].some(value=>String(value||"").toLowerCase().includes(term));
  });
  return [...bookings.map(row=>({row,booking:true})),...manual.map(row=>({row,booking:false}))]
    .sort((a,b)=>Date.parse(a.row.scheduled)-Date.parse(b.row.scheduled));
}

export function ScheduledMessages({version,onChange,bookings,open,day,end,q,status,offset,skip,now,children}) {
  const numbers=useSavedNumbers(true,version);
  const [rows,setRows]=useState(null);
  const [err,fail]=useState("");
  const [busy,setBusy]=useState("");
  const [worker,setWorker]=useState(null);
  useEffect(()=>{
    let active=true, inFlight=false;
    const get=async()=>{
      if(inFlight)return;
      inFlight=true;
      try {
        const [messages, health]=await Promise.all([api("personal-messages?scheduled_only=true"),api("delivery-worker")]);
        if(active){setRows(messages);setWorker(health);fail("");}
      } catch(e){if(active)fail(e.message);}
      finally{inFlight=false;}
    };
    get(); const interval=setInterval(get,3000);
    return()=>{active=false;clearInterval(interval);};
  },[version]);
  async function cancel(r) {
    if(!window.confirm("Cancelar esta mensagem programada?"))return;
    setBusy(r.id);fail("");
    try{await api("personal-messages/"+r.id+"/cancel",{});onChange("Mensagem cancelada.");}
    catch(e){fail(e.message);}finally{setBusy("");}
  }
  const all=mergeSchedules(bookings||[],rows||[],{day,end,q,status,now});
  const visible=all.slice(offset*50,offset*50+50);
  return <section className="card personal-panel">
    <div className="sectionhead"><h2>Disparos programados</h2></div>
    <div className={"delivery-health "+(worker?.online?"delivery-online":"delivery-offline")}>
      <div className="delivery-health-icon">{worker?.online?<CheckCircle2 size={22}/>:<AlertTriangle size={22}/>}</div>
      <div><b>{worker===null?"Verificando worker…":worker.online?"FLASH · Worker online":worker.status==="error"?"Worker com erro":"Worker sem confirmação"}</b>
        <p>{worker===null?"Consultando o banco de dados.":worker.online?"Fila conectada e aguardando os próximos envios.":worker.status==="error"?"Verifique o erro registrado nos logs do Background Worker.":"Atualize o Background Worker no Render e confira se aponta para o mesmo banco de dados."}</p>
        {worker?.heartbeat_at&&<small>Último sinal: {fmt(worker.heartbeat_at,{hour:"2-digit",minute:"2-digit",second:"2-digit"})} · Versão: {worker.build}{worker.last_error?" · "+worker.last_error:""}</small>}
      </div>
    </div>
    <ErrorText msg={err}/>
    {children}
    {(rows===null&&!err)||!bookings?<p className="hint">Carregando mensagens…</p>:!visible.length?<p className="hint">{err?"Não foi possível carregar todos os disparos.":"Nenhum disparo programado nesta página."}</p>:<div className="personal-accounts">{visible.map(({row:r,booking})=>booking?(
      <article key={"booking-"+r.id} className="personal-message">
        <div className="personal-message-top"><b><Users size={16}/> {destinationLabel(r)}</b>
          <BookingStatus row={r} numbers={numbers}/>
        </div>
        <small>{r.name} · {r.phone} · {full(r.scheduled)} às {time(r.scheduled)} · {modes[r.mode]||"Aguardando dados"}</small>
        {r.destination_name && r.destination_id && <small>ID do grupo · {r.destination_id}</small>}
        {r.requested_group && <small>Grupo informado · {r.requested_group}</small>}
        <BookingNote row={r} numbers={numbers}/>
        <button className="secondary" onClick={()=>open(r)}>Ver detalhes</button>
      </article>
    ):<article key={"manual-"+r.id} className="personal-message">
      <div className="personal-message-top"><b><Users size={16}/> {r.group_name}</b>{r.state==="linked"&&r.prepared_at&&worker?.online&&r.prepared_worker===worker.worker_id?<span className="delivery-ready"><Zap size={13}/> Preparado</span>:<Badge state={r.state}/>}</div>
      <small>{r.name||r.phone} · {r.phone} · {full(r.scheduled)} às {time(r.scheduled)} · {modes[r.mode]}</small>
      {r.destination_id && <small>ID do grupo · {r.destination_id}</small>}
      <SessionCheck row={r}/><p className="wrap">{r.body}</p>
      {r.reason && <small>Resultado: {({session:"Sessão inválida",session_config:"Não foi possível abrir a sessão. Confira as credenciais e a SESSION_KEY do worker.",permission:"Grupo indisponível",late:"Horário expirado",not_processed:"O prazo terminou sem preparação confirmada pelo worker. Confira o deploy e os logs.",no_trigger:"Gatilho não recebido no prazo",network:"Falha ou confirmação de rede pendente",telegram_denied:"Envio recusado pelo Telegram",flood_wait:"Limite do Telegram"})[r.reason]||r.reason}</small>}
      {(r.prepared_at||r.triggered_at||r.attempted_at||r.confirmed_at)&&<div className="delivery-trace">
        {[[r.prepared_at,"Preparação"],[r.triggered_at,"Gatilho"],[r.attempted_at,"Tentativa"],[r.confirmed_at,"Confirmação"]].filter(([v])=>v).map(([v,label])=><div key={label}><span>{label}</span><b>{fmt(v,{hour:"2-digit",minute:"2-digit",second:"2-digit",fractionalSecondDigits:3})}</b></div>)}
        {r.mode==="clock"&&r.attempted_at&&<div><span>Horário → tentativa</span><b>{Math.max(0,new Date(r.attempted_at)-new Date(r.scheduled))} ms</b></div>}
        {r.dispatch_ms!=null&&<div><span>Gatilho → tentativa local</span><b>{r.dispatch_ms.toFixed(2)} ms</b></div>}
        {r.telegram_ms!=null&&<div><span>Resposta do Telegram</span><b>{r.telegram_ms.toFixed(2)} ms</b></div>}
      </div>}
      {r.state==="linked"&&<button className="secondary" disabled={!!busy} onClick={()=>cancel(r)}>Cancelar envio</button>}
    </article>)}</div>}
    <Pager n={all.length>(offset+1)*50?50:0} page={offset} setPage={skip}/>
  </section>;
}
