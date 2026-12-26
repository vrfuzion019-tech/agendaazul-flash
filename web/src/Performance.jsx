import React, { useEffect, useState } from "react";
import { Target, Timer, Radio, Send, RefreshCw } from "lucide-react";
import { api, short, time, modes, Badge } from "./common";
import "./performance.css";

const ms = (v) =>
  v == null
    ? "—"
    : v.toLocaleString("pt-BR", { maximumFractionDigits: 2 }) + " ms";
const when = (d) => (d ? short(d) + " · " + time(d) : "—");
const issue = {
  session: "Sessão inválida",
  network: "Falha de rede",
  error: "Erro ao medir",
};
function Stat({ icon: Icon, label, value, children }) {
  return (
    <div className="pf-box">
      <span>
        <Icon size={17} /> {label}
      </span>
      <strong>{value}</strong>
      <small>{children}</small>
    </div>
  );
}
function History({ r, open }) {
  const m = r.metrics || {},
    rank = r.position ?? r.detected_position;
  return (
    <article>
      <div className="pf-line">
        <div>
          <b>{r.name}</b>
          <small>
            {when(r.scheduled)} · {modes[r.mode]}
          </small>
          <small>{r.destination || "Destino indisponível"}</small>
        </div>
        <div>
          <b>{rank ? rank + "º" : "—"}</b>
          <small>
            {r.position ? "Confirmada" : rank ? "Estimada" : "Sem posição"}
          </small>
        </div>
        <div>
          <b>{ms(r.dispatch_ms)}</b>
          <small>Reação local</small>
        </div>
        <div>
          <b>{ms(r.telegram_ms)}</b>
          <small>Resposta</small>
        </div>
        <div>
          <Badge state={r.state} />
        </div>
        <button className="secondary" onClick={() => open(r)}>
          Ver detalhes
        </button>
      </div>
      <details>
        <summary>Tempos do disparo</summary>
        <div className="pf-grid">
          {[
            ["Evento até tentativa", m.reaction_ms],
            ["Leitura da abertura", m.opening_read_ms],
            ["Banco de dados", m.db_ms],
            ["Consulta na preparação", m.latency_ms],
            ["Tentativa até resposta", m.rpc_ms],
            ["Total observado", m.observed_ms],
          ].map(([k, v]) => (
            <div key={k}>
              <small>{k}</small>
              {ms(v)}
            </div>
          ))}
        </div>
        <small>
          {[m.region, m.dc && "DC " + m.dc, m.source, m.build]
            .filter(Boolean)
            .join(" · ") || "Sem diagnóstico detalhado nesta versão."}{" "}
          Esses intervalos podem se sobrepor.
        </small>
      </details>
    </article>
  );
}
export function Performance({ open }) {
  const [filter, set] = useState({ days: 30, mode: "", q: "", offset: 0 }),
    [search, type] = useState(""),
    [d, show] = useState(null),
    [est, toggle] = useState(false),
    [version, refresh] = useState(0),
    [error, warn] = useState(""),
    [busy, measure] = useState(""),
    [note, say] = useState(""),
    [stamp, stampAt] = useState(null);
  const reload = () => refresh((x) => x + 1);
  function change(patch) {
    set((f) => ({ ...f, offset: 0, ...patch }));
    show(null);
  }
  useEffect(() => {
    let active = true,
      t;
    async function load() {
      try {
        const result = await api("performance?" + new URLSearchParams(filter));
        if (active) {
          show(result);
          warn("");
          stampAt(new Date());
        }
      } catch (e) {
        if (active) warn(e.message);
      } finally {
        if (active) t = setTimeout(load, 30000);
      }
    }
    load();
    return () => {
      active = false;
      clearTimeout(t);
    };
  }, [filter, version]);
  async function probe(s) {
    measure(s.id);
    say("");
    try {
      const x = await api(
        "performance/" + s.origin + "/" + s.id + "/probe",
        {},
      );
      say(s.name + " · " + (issue[x.status] || ms(x.latency_ms)));
      reload();
    } catch (e) {
      say(e.message);
    } finally {
      measure("");
    }
  }
  const n = est ? d?.ranked : d?.verified,
    hits = est ? d?.projected : d?.hits;
  return (
    <div className="pf">
      <form
        onSubmit={(e) => {
          e.preventDefault();
          change({ q: search.trim() });
        }}
      >
        <select
          aria-label="Período"
          value={filter.days}
          onChange={(e) => change({ days: e.target.value })}
        >
          {[1, 7, 30, 90, 365].map((x) => (
            <option key={x} value={x}>
              {x === 1 ? "Hoje" : "Últimos " + x + " dias"}
            </option>
          ))}
        </select>
        <select
          aria-label="Modalidade"
          value={filter.mode}
          onChange={(e) => change({ mode: e.target.value })}
        >
          <option value="">Todas as modalidades</option>
          {Object.entries(modes).map(([k, v]) => (
            <option value={k} key={k}>
              {v}
            </option>
          ))}
        </select>
        <input
          type="search"
          maxLength={100}
          aria-label="Cliente ou grupo"
          placeholder="Cliente ou grupo"
          value={search}
          onChange={(e) => {
            type(e.target.value);
            if (!e.target.value) change({ q: "" });
          }}
        />
        <button className="primary">Filtrar</button>
        <button type="button" className="secondary" onClick={reload}>
          <RefreshCw size={16} /> Atualizar
        </button>
      </form>
      {error && <div role="alert">Falha ao atualizar. {error}</div>}
      {!d ? (
        !error && "Carregando indicadores…"
      ) : (
        <>
          <div className="pf-stats">
            <Stat
              icon={Target}
              label="Entre as 25 primeiras"
              value={n ? Math.round((hits / n) * 1000) / 10 + "%" : "—"}
            >
              {hits} de {n} clientes · {d.clients - n} sem{" "}
              {est ? "posição" : "confirmação"}
            </Stat>
            <Stat icon={Send} label="Enviados" value={d.sent + " / " + d.total}>
              {d.uncertain} a conferir · {d.total - d.sent - d.uncertain} falhas
              ou expirados
            </Stat>
            <Stat icon={Timer} label="Reação local" value={ms(d.local_ms)}>
              Mediana do gatilho até a tentativa
            </Stat>
            <Stat
              icon={Radio}
              label="Resposta do Telegram"
              value={ms(d.rpc_ms)}
            >
              Mediana · P95 {ms(d.p95)} · {d.samples} medições
            </Stat>
          </div>
          <div className="pf-note">
            <label>
              <input
                type="checkbox"
                checked={est}
                onChange={(e) => toggle(e.target.checked)}
              />{" "}
              Incluir estimativas
            </label>
            <small>
              Último envio de cada cliente no filtro. Posições confirmadas têm
              prioridade. P95 é o tempo em que 95% das respostas chegaram.
            </small>
          </div>
          <section className="pf-box">
            <h2>Conexão das sessões</h2>
            <small>
              Todas as sessões vinculadas · API em{" "}
              {d.region || "região desconhecida"} · Atualizado às {time(stamp)}{" "}
              de Brasília
            </small>
            <small>
              Tempo de consulta ao Telegram após conectar. Referência interna
              por amostra — rápida abaixo de 150 ms, regular até 300 ms e lenta
              acima disso. A medição manual usa a API e a preparação usa o
              worker.
            </small>
            <div role="status">{note}</div>
            {!d.sessions.length && <p>Nenhuma sessão vinculada.</p>}
            {d.sessions.map((s) => {
              const v = s.latency_ms,
                quality =
                  v == null
                    ? issue[s.status] || "Sem medição"
                    : v < 150
                      ? "Rápida"
                      : v <= 300
                        ? "Regular"
                        : "Lenta";
              return (
                <div key={s.origin + s.id} className="pf-line pf-session">
                  <div>
                    <b>{s.name}</b>
                    <small>
                      {s.origin === "saved" ? "Conta salva" : "Agendamento"} ·{" "}
                      {s.dc ? "DC " + s.dc : "DC desconhecido"}
                    </small>
                  </div>
                  <div>
                    <b>{ms(v)}</b>
                    <small data-rate={quality}>{quality}</small>
                  </div>
                  <div>
                    {when(s.measured_at)}
                    <small>
                      {[s.via === "api" ? "API" : s.via, s.region]
                        .filter(Boolean)
                        .join(" · ")}
                    </small>
                  </div>
                  <button
                    className="secondary"
                    disabled={!!busy || d.demo}
                    onClick={() => probe(s)}
                  >
                    {busy === s.id ? "Medindo…" : "Medir"}
                  </button>
                </div>
              );
            })}
          </section>
          <section className="pf-box">
            <h2>Histórico de disparos</h2>
            <small>
              {d.total} resultados · Horário de Brasília
              {filter.q && " · Busca por " + filter.q}
            </small>
            {d.rows.map((r) => (
              <History key={r.delivery + r.id} r={r} open={open} />
            ))}
            {!d.rows.length && (
              <p>Nenhum disparo concluído com esses filtros.</p>
            )}
            {(filter.offset > 0 || d.total > 20) && (
              <div className="pager">
                <button
                  className="secondary"
                  disabled={!filter.offset}
                  onClick={() => change({ offset: filter.offset - 20 })}
                >
                  Anterior
                </button>
                {1 + filter.offset / 20}
                <button
                  className="secondary"
                  disabled={filter.offset + 20 >= d.total}
                  onClick={() => change({ offset: filter.offset + 20 })}
                >
                  Próxima
                </button>
              </div>
            )}
          </section>
        </>
      )}
    </div>
  );
}
