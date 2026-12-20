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
    return ["Conta encontrada","Este número já consta em Sessões. Abra os detalhes e use Conectar automaticamente para vincular este agendamento sem pedir código à cliente."];
  }
  return null;
}

export function BookingStatus({row, numbers}) {
  const info=pendingInfo(row,numbers);
  if(info) return <span className="badge orange"><i/>{info[0]}</span>;
  return <Badge state={row.delivery==="managed" && row.state==="linked" && !row.chat_id ? "pending" :
    row.delivery==="manual" && row.state==="ready" ? "manual" : row.state}/>;
}

export function BookingNote({row,numbers}) {
  const info=pendingInfo(row,numbers);
  return info ? <small className="hint" role="status">{info[1]}</small> : null;
}
