import React, {useEffect,useState,useRef} from "react";
import {CalendarDays, ChevronLeft, ChevronRight, Clock3, Check, CheckCircle2, ShieldCheck, Send, Copy, ExternalLink, MessageCircle, ClipboardList, RefreshCw, Users} from "lucide-react";
import {api,Logo,ErrorText,CopyText,dateKey,plus,full,time,money,modes,explain,fmt,phone} from "./common";
import "./intake.css";

const publicUrl=()=>location.origin+"/solicitar";
const contact="5511976469685";
const digits=(v)=>{
  const value=v.replace(/\D/g,"");
  return "+"+(!v.trim().startsWith("+")&&[10,11].includes(value.length)?"55":"")+value;
};
const dateLabel=d=>full(d+"T12:00:00-03:00");
const weekdays=["Dom","Seg","Ter","Qua","Qui","Sex","Sáb"];

function Calendar({selected,onChange,today,limit=14,maxDays=90}){
  const [month,setMonth]=useState(today.slice(0,7));
  useEffect(()=>setMonth(today.slice(0,7)),[today]);
  const [year,m]=month.split("-").map(Number);
  const first=new Date(Date.UTC(year,m-1,1));
  const last=new Date(Date.UTC(year,m,0)).getUTCDate();
  const next=(n)=>new Date(Date.UTC(year,m-1+n,1)).toISOString().slice(0,7);
  const maxDate=plus(today,maxDays);
  const title=new Intl.DateTimeFormat("pt-BR",{month:"long",year:"numeric",timeZone:"UTC"}).format(first);
  function toggle(day){
    if(selected.includes(day))onChange(selected.filter(d=>d!==day));
    else if(selected.length<limit)onChange([...selected,day].sort());
  }
  return <div className="intake-calendar">
    <div className="intake-calendar-head">
      <button type="button" className="secondary" aria-label="Mês anterior" disabled={month<=today.slice(0,7)} onClick={()=>setMonth(next(-1))}><ChevronLeft/></button>
      <b>{title}</b>
      <button type="button" className="secondary" aria-label="Próximo mês" disabled={month>=maxDate.slice(0,7)} onClick={()=>setMonth(next(1))}><ChevronRight/></button>
    </div>
    <div className="intake-calendar-grid">
      {weekdays.map(d=><span className="calendar-weekday" key={d}>{d}</span>)}
      {Array.from({length:first.getUTCDay()},(_,i)=><span key={"pad"+i}/>)}
      {Array.from({length:last},(_,i)=>{
        const day=month+"-"+String(i+1).padStart(2,"0"),checked=selected.includes(day);
        return <button key={day} type="button" aria-label={dateLabel(day)} aria-pressed={checked}
          disabled={day<today||day>maxDate||(!checked&&selected.length>=limit)}
          className={checked?"calendar-day selected":"calendar-day"} onClick={()=>toggle(day)}>{i+1}</button>;
      })}
    </div>
    <div className="intake-calendar-foot"><small>{selected.length} de {limit} datas selecionadas</small><button className="link" type="button" onClick={()=>onChange([])} disabled={!selected.length}>Limpar datas</button></div>
    {!!selected.length&&<div className="intake-dates">{selected.map(d=><span key={d}>{d.slice(8)}/{d.slice(5,7)} <button type="button" aria-label={"Remover "+dateLabel(d)} onClick={()=>toggle(d)}>×</button></span>)}</div>}
  </div>;
}

export function PublicIntake(){
  const [verification,setVerification]=useState(null),[error,fail]=useState(""),[busy,setBusy]=useState(false),[loading,setLoading]=useState(false);
  const [dates,setDates]=useState([]),[mode,setMode]=useState(""),[hour,setHour]=useState(""),[body,setBody]=useState(""),[answer,setAnswer]=useState(""),[receipt,setReceipt]=useState(null);
  const [showHelp,setHelp]=useState(false);
  const live=useRef(true), errorRef=useRef(null), calendarRef=useRef(null), reviewRef=useRef(null);
  useEffect(()=>{if(error) errorRef.current?.focus();},[error]);
  const today=dateKey(verification?.now||new Date());
  async function newChallenge(){
    setLoading(true);
    try{
      const r=await api("intake/challenge");
      if(live.current){setVerification(r);setAnswer("");}
    }catch(e){if(live.current)fail(e.message);}
    finally{if(live.current)setLoading(false);}
  }
  useEffect(()=>{
    live.current=true;document.title="Solicitar agendamento • Agenda Azul";
    newChallenge();
    return()=>{live.current=false;};
  },[]);
  const estimate=dates.reduce((sum,d)=>sum+(d>today?6000:time(verification?.now||new Date())<="15:00"?7000:7500),0);
  async function submit(e){
    e.preventDefault();fail("");
    if(busy||!verification)return;
    if(!dates.length){fail("Selecione pelo menos uma data no calendário.");return;}
    const f=new FormData(e.currentTarget);
    const payload={
      name:f.get("name").trim(),telegram:digits(f.get("telegram")),whatsapp:digits(f.get("whatsapp")),
      unit:f.get("unit").trim(),group:f.get("group").trim(),mode,
      guide_name:mode==="ok"?(f.get("guide_name")||"").trim():null,
      trigger_text:mode==="ok"?(f.get("trigger_text")||"OK").trim():null,body:body.trim(),
      dates,hour,consent:f.has("consent"),challenge:verification.token,answer:Number(answer),website:f.get("website")||""
    };
    if(!/^\+[1-9]\d{7,14}$/.test(payload.telegram)||!/^\+[1-9]\d{7,14}$/.test(payload.whatsapp)){fail("Confira os dois números de telefone, incluindo DDD.");return;}
    setBusy(true);
    try{
      const r=await api("intake",payload);
      setReceipt(r);window.scrollTo({top:0,behavior:"smooth"});
    }catch(e){fail(e.message);if(e.message.includes("Verificação")||e.message.includes("expirada"))newChallenge();}
    finally{setBusy(false);}
  }
  return <main className="intake-page">
    <header className="intake-brand"><Logo/><span><ShieldCheck size={15}/> Formulário de solicitação</span></header>
    {receipt?<section className="intake-success card">
      <div className="intake-success-icon"><CheckCircle2 size={44}/></div>
      <h1>Solicitação recebida!</h1>
      <p>O atendimento irá conferir as informações e confirmar a disponibilidade. Nenhum disparo foi ativado e nenhum pagamento foi registrado.</p>
      <div className="intake-receipt"><span>Protocolo</span><strong>{receipt.receipt}</strong><div><span>{receipt.count} agendamento(s) solicitado(s)</span><b>{money(receipt.total)}</b></div></div>
      <a className="primary intake-submit" href={"https://wa.me/"+contact+"?text="+encodeURIComponent("Olá! Enviei uma solicitação ao Agenda Azul. Protocolo: "+receipt.receipt)} target="_blank" rel="noreferrer"><MessageCircle/> Falar com o atendimento</a>
      <button className="secondary" onClick={()=>location.reload()}>Fazer outra solicitação</button>
    </section>:<>
    <section className="intake-hero"><div className="intake-hero-icon"><CalendarDays/></div><div><h1>Solicitar agendamento</h1><p>Informe os dados do seu disparo no Telegram. Envie sua solicitação para nossa equipe conferir.</p></div></section>
    <form className="intake-layout" onSubmit={submit}>
      <div className="intake-fields card">
        <section className="intake-section">
          <div className="intake-section-heading"><Users/><div><h2>Seus dados</h2><p>Informações para identificação e contato.</p></div></div>
          <label>Nome completo<input name="name" required minLength={2} maxLength={100} autoComplete="name" placeholder="Seu nome completo"/></label>
          <div className="intake-pair">
            <label>Número do Telegram<input name="telegram" type="tel" required minLength={10} maxLength={22} placeholder="(11) 99999-9999" autoComplete="tel"/></label>
            <label>Número do WhatsApp<input name="whatsapp" type="tel" required minLength={10} maxLength={22} placeholder="(11) 99999-9999"/></label>
          </div>
          <small>O WhatsApp pode ser o mesmo número do Telegram.</small>
        </section>
        <section className="intake-section">
          <div className="intake-section-heading"><Send/><div><h2>Informações do grupo</h2><p>Descreva exatamente onde deseja enviar a mensagem.</p></div></div>
          <div className="intake-pair"><label>Nome do grupo<input name="group" required minLength={2} maxLength={100} placeholder="Nome como aparece no Telegram"/></label>
          <label>Unidade<input name="unit" required minLength={2} maxLength={100} placeholder="Nome da unidade"/></label></div>
          <label>Plataforma<input value="Telegram" readOnly/></label>
          <div className="intake-mode-label"><b>Modalidade do grupo</b><button type="button" className="link" onClick={()=>setHelp(!showHelp)}>{showHelp?"Fechar ajuda":"Como identificar?"}</button></div>
          {showHelp&&<div className="intake-help">{Object.entries(modes).map(([key,label])=><div key={key}><b>{label}</b><p>{explain[key]}</p></div>)}</div>}
          <div className="intake-mode-options">
            {Object.entries(modes).map(([key,label])=><label key={key} className={"intake-mode "+(mode===key?"active":"")}><input type="radio" name="mode" required value={key} checked={mode===key} onChange={()=>setMode(key)}/><div><b>{label}</b><small>{key==="clock"?"Envio no horário":key==="ok"?"Aguarda autorização":"Aguarda reabertura"}</small></div></label>)}
          </div>
          {mode==="ok"&&<><div className="intake-pair"><label>Nome da guia (se souber)<input name="guide_name" maxLength={100} placeholder="Nome ou @usuário"/></label><label>Palavra de autorização<input name="trigger_text" maxLength={96} defaultValue="OK" placeholder="OK"/></label></div><small>A equipe irá conferir o remetente autorizado antes de programar.</small></>}
          <label>Mensagem completa (rascunho)<textarea name="body" rows={5} required maxLength={1000} value={body} onChange={e=>setBody(e.target.value)} placeholder="Digite aqui a mensagem exatamente como deverá ser enviada."/></label>
          <small className="intake-counter">{body.length}/1000 caracteres</small>
        </section>
        <section className="intake-section">
          <div className="intake-section-heading"><CalendarDays/><div><h2>Data e horário</h2><p>Selecione um ou mais dias com o mesmo horário e rascunho.</p></div></div>
          <label>Horário do disparo (Brasília)<input type="time" required value={hour} onChange={e=>setHour(e.target.value)}/></label>
          <div ref={calendarRef}><Calendar selected={dates} onChange={setDates} today={today} limit={verification?.max_dates||14} maxDays={verification?.max_days||90}/></div>
          <button type="button" className="primary intake-review-link" onClick={()=>{reviewRef.current?.scrollIntoView({block:"start"});reviewRef.current?.focus({preventScroll:true});}}>Continuar para o resumo <ChevronRight size={18}/></button>
        </section>
      </div>
      <section className="intake-sidebar" aria-labelledby="resumo-heading" ref={reviewRef} tabIndex={-1}>
        <section className="intake-review card">
          <div className="intake-section-heading"><ClipboardList/><div><h2 id="resumo-heading">Resumo</h2><p>Confira antes de solicitar.</p></div></div>
          <div className="intake-summary"><div><span>Modalidade</span><b>{modes[mode]||"Não selecionada"}</b></div><div><span>Horário</span><b>{hour?hour+" · Brasília":"A definir"}</b></div><div><span>Datas</span><b>{dates.length||"Nenhuma"}</b></div>{dates.length>0&&<div className="intake-estimate"><span>Valor estimado</span><strong>{money(estimate)}</strong></div>}</div>
          <div className="intake-verify">
            <label>Verificação: quanto é {verification?.question||"…"}?<input required type="number" inputMode="numeric" min="0" max="100" value={answer} onChange={e=>setAnswer(e.target.value)} placeholder="Resposta"/></label>
            <button type="button" className="link" disabled={loading||busy} onClick={newChallenge}><RefreshCw size={14}/> {loading?"Atualizando…":"Nova pergunta"}</button>
          </div>
          <div className="intake-honeypot" aria-hidden="true"><input name="website" tabIndex={-1} autoComplete="off"/></div>
          <label className="consent intake-consent"><input required type="checkbox" name="consent"/><span>Solicito este serviço e autorizo o uso dos dados para atendimento e organização. Autorizo o envio do rascunho no grupo e datas informados somente após confirmação do pagamento e vínculo autorizado por mim.</span></label>
          {error&&<div tabIndex={-1} ref={errorRef} className="intake-error"><ErrorText msg={error}/>{!dates.length&&<button type="button" className="link" onClick={()=>{calendarRef.current?.scrollIntoView({block:"center"});calendarRef.current?.querySelector("button.calendar-day:not(:disabled)")?.focus({preventScroll:true});}}>Voltar ao calendário</button>}</div>}
          <button className="primary intake-submit" type="submit" disabled={busy||loading||!verification}>{busy?"Enviando…":"Enviar solicitação"}<Send size={18}/></button>
          <small className="intake-safe"><ShieldCheck size={15}/> Não informe códigos de login ou senhas neste formulário.</small>
        </section>
      </section>
    </form>
    </>}
    <footer className="intake-footer">Agenda Azul · Atendimento de agendamentos</footer>
  </main>;
}

function RequestCard({row,onChange,openBooking}){
  const [expanded,setExpanded]=useState(false),[guide,setGuide]=useState(""),[trigger,setTrigger]=useState(row.trigger_text||"OK"),[busy,setBusy]=useState(false),[error,fail]=useState("");
  async function review(action){
    if(!window.confirm(action==="approve"?"Criar os agendamentos com pagamento pendente?":"Recusar esta solicitação?"))return;
    setBusy(true);fail("");
    try{
      await api("intake/requests/"+row.id,{action,...(action==="approve"&&row.mode==="ok"?{guide:Number(guide),trigger_text:trigger}:{})});
      onChange(action==="approve"?"Agendamentos criados. Confirme o Pix quando recebido.":"Solicitação recusada.");
    }catch(e){fail(e.message);}finally{setBusy(false);}
  }
  return <article className="card intake-admin-card">
    <div className="intake-admin-top"><div><strong>{row.name}</strong><p>{row.group_name} · {row.unit_name}</p><small>Protocolo {row.id.slice(0,8).toUpperCase()} · {fmt(row.created,{day:"2-digit",month:"2-digit",hour:"2-digit",minute:"2-digit"})}</small></div><span className={"intake-admin-status "+row.status}>{({pending:"Pendente",approved:"Aprovada",rejected:"Recusada"})[row.status]}</span></div>
    <div className="intake-admin-summary"><span>{modes[row.mode]}</span><span>{row.scheduled.length} data(s) · {time(row.scheduled[0])}</span><b>{money(row.prices.reduce((a,b)=>a+b,0))}</b></div>
    <div className="intake-admin-actions"><button className="secondary" onClick={()=>setExpanded(!expanded)}>{expanded?"Ocultar detalhes":"Ver detalhes"}</button><a className="secondary" target="_blank" rel="noreferrer" href={"https://wa.me/"+row.whatsapp.replace(/\D/g,"")}>WhatsApp <ExternalLink size={14}/></a></div>
    {expanded&&<div className="intake-admin-detail">
      <div className="intake-pair"><div><small>Telegram</small><b>{row.telegram_phone}</b></div><div><small>WhatsApp</small><b>{row.whatsapp}</b></div></div>
      <div><small>Datas e valores</small>{row.scheduled.map((d,i)=><div className="intake-admin-date" key={d}><span>{full(d)} às {time(d)}</span><b>{money(row.prices[i])}</b></div>)}</div>
      <div><small>Rascunho</small><p className="draftText">{row.body}</p></div>
      {row.mode==="ok"&&<div><small>Guia indicada</small><b>{row.guide_name||"Não informada"}</b></div>}
      {row.status==="pending"&&<>
        {row.mode==="ok"&&<div className="intake-pair"><label>ID numérico da guia (obrigatório)<input type="text" inputMode="numeric" pattern="[0-9]+" value={guide} onChange={e=>setGuide(e.target.value)}/></label><label>Gatilho de texto<input maxLength={96} value={trigger} onChange={e=>setTrigger(e.target.value)}/></label></div>}
        <ErrorText msg={error}/>
        <div className="intake-admin-actions"><button className="primary" onClick={()=>review("approve")} disabled={busy||(row.mode==="ok"&&(!/^\d+$/.test(guide)||!trigger.trim()))}><Check/> Aprovar e criar agendamentos</button><button className="secondary" onClick={()=>review("reject")} disabled={busy}>Recusar</button></div>
      </>}
      {row.status==="approved"&&row.bookings?.map((id,i)=><button className="secondary" key={id} onClick={()=>openBooking(id)}>Abrir agendamento {i+1}</button>)}
    </div>}
  </article>;
}

export function IntakeRequests({version,onChange,openBooking,demo}){
  const [status,setStatus]=useState("pending"),[rows,setRows]=useState(null),[q,setQ]=useState(""),[offset,setOffset]=useState(0),[error,fail]=useState(""),[reload,refresh]=useState(0);
  useEffect(()=>{
    let live=true;
    const get=()=>api("intake/requests?"+new URLSearchParams({status,q,offset:offset*50})).then(r=>{if(live){setRows(r);fail("");}}).catch(e=>live&&fail(e.message));
    get();const timer=setInterval(get,10000);
    return()=>{live=false;clearInterval(timer);};
  },[status,q,offset,version,reload]);
  function changed(msg){refresh(v=>v+1);onChange(msg);}
  return <div className="intake-admin">
    <section className="card intake-admin-link"><div><h2>Link público para clientes</h2><p>Compartilhe este endereço para receber solicitações.</p></div><CopyText value={publicUrl()}/><a className="secondary" href={publicUrl()} target="_blank" rel="noreferrer">Abrir formulário <ExternalLink size={15}/></a>{demo&&<small>Solicitações reais desativadas na demonstração.</small>}</section>
    <section className="card intake-admin-filter"><label>Pesquisar<input value={q} placeholder="Nome, telefone, grupo ou protocolo" onChange={e=>{setQ(e.target.value);setOffset(0);}}/></label><label>Status<select value={status} onChange={e=>{setStatus(e.target.value);setOffset(0);}}><option value="pending">Pendentes</option><option value="approved">Aprovadas</option><option value="rejected">Recusadas</option><option value="all">Todas</option></select></label><button className="secondary" onClick={()=>refresh(v=>v+1)}><RefreshCw/> Atualizar</button></section>
    <ErrorText msg={error}/>
    {rows===null?<p>Carregando solicitações…</p>:rows.length===0?<section className="card intake-admin-empty"><ClipboardList size={30}/><b>Nenhuma solicitação encontrada</b><p>As novas solicitações aparecerão aqui.</p></section>:<div className="intake-admin-list">{rows.map(r=><RequestCard key={r.id} row={r} onChange={changed} openBooking={openBooking}/>)}</div>}
    {(offset>0||rows?.length===50)&&<div className="intake-admin-actions"><button className="secondary" disabled={!offset} onClick={()=>setOffset(v=>v-1)}>Anterior</button><button className="secondary" disabled={rows?.length!==50} onClick={()=>setOffset(v=>v+1)}>Próxima</button></div>}
  </div>;
}
