import React, {useEffect, useState} from "react";
import {api, Badge} from "./common";

function numberOf(value) {
  const digits = String(value || "").replace(/[^0-9]/g, "");
  return /^[1-9]\d{7,14}$/.test(digits) ? digits : "";
}

// Apenas metadados de exibição. Não altera a autorização do pedido.
export function useSavedNumbers(enabled, version) {
  const [numbers, setNumbers] = useState(null);
  useEffect(() => {
    if (!enabled) { setNumbers(null); return; }
    let live=true, running=false;
    async function check() {
      if (running) return;
      running=true;
      try {
        const accounts=await api("telegram-sessions");
        const found=new Set(accounts.map(a=>numberOf(a.phone)).filter(Boolean));
        if(live) setNumbers(found);
      } catch {
        if(live) setNumbers(false);
      } finally { running=false; }
    }
    check();
    const id=setInterval(check, 30000);
    return ()=>{live=false; clearInterval(id);};
  }, [enabled, version]);
  return numbers;
}

export function pendingInfo(r, numbers) {
  if (!r || (r.delivery && r.delivery!=="managed") || !["ready","linked"].includes(r.state)) return null;
  if (r.state==="linked" && r.chat_id) return null;
  if (r.session_phone || r.has_session) {
    if (!r.chat_id) return ["Grupo pendente","Já há uma sessão neste agendamento. Falta confirmar o grupo de destino."];
    return null;
  }
  if (numbers===false) return ["Vínculo pendente","Não foi possível conferir as contas salvas. A consulta será repetida automaticamente."];
  if (numbers && numbers.has(numberOf(r.telegram_phone || r.phone))) {
    return ["Conta encontrada","Este número consta em Sessões. Confirme o vínculo desta reserva com a titular."];
  }
  return null;
}

export function BookingStatus({row, numbers}) {
  if(row.state==="sent" && (row.position || row.detected_position)) return <span className="badge green">Enviada · {row.position ? "" : "≈ "}{row.position || row.detected_position}ª</span>;
  const info=pendingInfo(row,numbers);
  if(info) return <span className="badge orange"><i/>{info[0]}</span>;
  return <Badge state={row.delivery==="managed" && row.state==="linked" && !row.chat_id ? "pending" :
    row.delivery==="manual" && row.state==="ready" ? "manual" : row.state}/>;
}

export function BookingNote({row,numbers}) {
  const info=pendingInfo(row,numbers);
  return info ? <small className="hint" role="status">{info[1]}</small> : null;
}
export function SessionCheck({row}) {
  if (!row.checked_at || row.state !== "linked") return null;
  const labels = {ok:"Conexão confirmada", session:"Confira o acesso com a titular", network:"Falha de rede", limit:"Limite temporário do Telegram"};
  return <p className="hint" role="status">Última verificação · {new Date(row.checked_at).toLocaleString("pt-BR",{timeZone:"America/Sao_Paulo"})} (Brasília) · {labels[row.check_status] || "Verifique a sessão"}</p>;
}

export function destinationLabel(r) {
  if (r.delivery !== "managed") return r.requested_group || r.group_name || "A definir";
  if (r.destination_name) return r.destination_name;
  if (r.destination_id || r.chat_id) return "ID " + (r.destination_id || r.chat_id);
  return ["sent","failed","cancelled","uncertain","expired"].includes(r.state)
    ? "Destino sem registro" : "Destino a selecionar";
}

export function GroupDetails({row:r}) {
  const id = r.destination_id || r.chat_id;
  return <>
    {["managed","saved"].includes(r.delivery) && <div className="destination-detail">
      <span>Grupo de destino no Telegram</span>
      <strong>{r.destination_name || (id ? "Nome não confirmado" : destinationLabel(r))}</strong>
      {id && <small>ID do grupo · {id}</small>}
      {id && !r.destination_name && r.state === "linked" &&
        <small>Use “Verificar sessão” antes da preparação para consultar o nome.</small>}
    </div>}
    {r.delivery!=="saved" && <div className="line requested-detail">
      <span>{r.intake_id || r.consent ? "Grupo informado no formulário" : "Grupo informado no cadastro"}</span>
      <b>{r.requested_group || r.group_name || "Não informado"}</b>
    </div>}
  </>;
}

export function QueuePosition({row}) {
  const [data,set]=useState(row);
  const [busy,save]=useState(false);
  const [error,fail]=useState("");
  const path=(row.delivery==="saved"?"personal-messages/":"bookings/")+row.id;
  const eligible=row.state==="sent" && ["saved","managed"].includes(row.delivery);
  useEffect(()=>{
    if(!eligible || !row.sent_message_id || data.detected_position || busy) return;
    let active=true, timer;
    async function refresh(){
      try {
        const next=await api(path);
        if(active){set(next);fail("");}
      } catch { if(active) fail("Não foi possível atualizar a posição."); }
      if(active && Date.now()-Date.parse(row.finished)<7200000)
        timer=setTimeout(refresh,10000);
    }
    timer=setTimeout(refresh,5000);
    return ()=>{active=false;clearTimeout(timer);};
  },[eligible,path,row.sent_message_id,data.detected_position,busy,row.finished]);
  if(!eligible) return null;
  async function recheck(){
    save(true);fail("");
    try{
      const result=await api(path+"/position/recheck",{});
      set({...data,detected_position:result.position});
    }catch(e){fail(e.message);}finally{save(false);}
  }
  return <div className="summary" aria-live="polite">
    <b>{data.detected_position ? "Posição estimada no grupo · "+data.detected_position+"ª" :
      !data.sent_message_id ? "Sem ID da mensagem · confira no grupo" :
      data.position_attempts || Date.now()-Date.parse(row.finished)>120000 ?
      "Posição inconclusiva · confira no grupo" : "Conferindo a fila…"}</b>
    {data.detected_position && <p className="hint">Ordem das mensagens visíveis {data.queue_anchor ?
      data.mode==="ok"?"após o OK":"após o registro do grupo fechado, a partir do horário" :
      "a partir do horário agendado, sem marcador de abertura"}. Exclusões e conversas podem alterar a contagem. Confira antes de registrar a garantia.</p>}
    {row.position && <p>Posição registrada · {row.position}ª</p>}
    {data.sent_message_id && data.has_session &&
      <button type="button" className="secondary" disabled={busy} onClick={recheck}>
        {busy?"Conferindo…":"Reconferir posição"}
      </button>}
    {error && <small role="alert">{error}</small>}
  </div>;
}
