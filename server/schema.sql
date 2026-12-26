CREATE TABLE IF NOT EXISTS customers (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name text NOT NULL,
  phone text UNIQUE NOT NULL,
  created timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS bookings (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  customer uuid NOT NULL REFERENCES customers(id),
  created timestamptz NOT NULL DEFAULT now(),
  scheduled timestamptz NOT NULL,
  price int NOT NULL CHECK (price in (6000,7000,7500)),
  paid timestamptz,
  state text NOT NULL CHECK (state IN
    ('unpaid','form','ready','linked','sending','sent','failed','uncertain','cancelled','expired')),
  form_hash text UNIQUE,
  pair_hash text UNIQUE,
  agent_hash text UNIQUE,
  group_name text,
  mode text CHECK (mode in ('closed','ok','clock')),
  guide bigint,
  trigger_text text,
  body text,
  consent timestamptz,
  pulse timestamptz,
  claimed timestamptz,
  finished timestamptz,
  reason text,
  position int CHECK (position > 0),
  refund int NOT NULL DEFAULT 0 CHECK (refund BETWEEN 0 AND price),
  returned timestamptz,
  CHECK(state IN ('unpaid','cancelled','expired') OR paid IS NOT NULL),
  CHECK(state NOT IN ('ready','linked','sending','sent') OR consent IS NOT NULL)
);

CREATE UNIQUE INDEX IF NOT EXISTS reserve_once ON bookings(customer,scheduled) WHERE state <> 'cancelled';
CREATE INDEX IF NOT EXISTS by_day ON bookings(scheduled);
CREATE INDEX IF NOT EXISTS by_phase ON bookings(state,scheduled);

CREATE TABLE IF NOT EXISTS admin_sessions (
  digest text PRIMARY KEY,
  expires timestamptz NOT NULL
);

CREATE TABLE IF NOT EXISTS attempts (at timestamptz NOT NULL DEFAULT now());

CREATE TABLE IF NOT EXISTS events (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  booking uuid REFERENCES bookings(id),
  at timestamptz NOT NULL DEFAULT now(),
  action text NOT NULL
);
CREATE INDEX IF NOT EXISTS by_booking ON events(booking,at);

ALTER TABLE bookings ADD COLUMN IF NOT EXISTS identity_at timestamptz;
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS visitor_name text;
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS whatsapp text;
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS unit_name text;

ALTER TABLE bookings ADD COLUMN IF NOT EXISTS delivery text NOT NULL DEFAULT 'managed'
  CHECK(delivery IN ('local','manual','managed'));

ALTER TABLE bookings ADD COLUMN IF NOT EXISTS session_enc text;
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS session_phone text;
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS session_at timestamptz;
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS chat_id bigint;
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS access_hash bigint;

CREATE TABLE IF NOT EXISTS visit_login (
  proof_hash text PRIMARY KEY,
  stage text NOT NULL CHECK(stage IN ('pending','confirmed')),
  booking uuid NOT NULL REFERENCES bookings(id) ON DELETE CASCADE,
  link_hash text NOT NULL,
  expires timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS login_expiration ON visit_login(expires);
CREATE INDEX IF NOT EXISTS login_reservation ON visit_login(booking);

-- Contas pessoais do administrador: independentes dos pagamentos e reservas.
CREATE TABLE IF NOT EXISTS telegram_accounts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  telegram_id bigint UNIQUE NOT NULL,
  phone text NOT NULL,
  name text NOT NULL,
  session_enc text,
  connected_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS personal_messages (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  account_id uuid NOT NULL REFERENCES telegram_accounts(id),
  scheduled timestamptz NOT NULL,
  chat_id bigint NOT NULL,
  access_hash bigint,
  group_name text NOT NULL,
  body text NOT NULL,
  mode text NOT NULL CHECK (mode IN ('clock','ok','closed')),
  guide bigint,
  trigger_text text,
  state text NOT NULL DEFAULT 'linked'
    CHECK(state IN ('linked','sending','sent','failed','uncertain','cancelled')),
  created timestamptz NOT NULL DEFAULT now(),
  claimed timestamptz,
  finished timestamptz,
  reason text,
  CHECK(mode <> 'ok' OR (guide IS NOT NULL AND trigger_text IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS personal_due ON personal_messages(state, scheduled);
CREATE INDEX IF NOT EXISTS personal_account ON personal_messages(account_id, scheduled);

CREATE TABLE IF NOT EXISTS telegram_groups (
  account_id uuid NOT NULL REFERENCES telegram_accounts(id) ON DELETE CASCADE,
  chat_id bigint NOT NULL,
  name text NOT NULL,
  access_hash bigint,
  PRIMARY KEY(account_id, chat_id)
);

-- Flash: telemetria de entrega e presença real do worker (migração sem apagar dados).
ALTER TABLE personal_messages ADD COLUMN IF NOT EXISTS prepared_at timestamptz;
ALTER TABLE personal_messages ADD COLUMN IF NOT EXISTS prepared_worker uuid;
ALTER TABLE personal_messages ADD COLUMN IF NOT EXISTS triggered_at timestamptz;
ALTER TABLE personal_messages ADD COLUMN IF NOT EXISTS attempted_at timestamptz;
ALTER TABLE personal_messages ADD COLUMN IF NOT EXISTS confirmed_at timestamptz;
ALTER TABLE personal_messages ADD COLUMN IF NOT EXISTS dispatch_ms double precision;
ALTER TABLE personal_messages ADD COLUMN IF NOT EXISTS telegram_ms double precision;

CREATE TABLE IF NOT EXISTS delivery_worker_status (
  worker_id uuid PRIMARY KEY,
  build text NOT NULL,
  started_at timestamptz NOT NULL DEFAULT now(),
  heartbeat_at timestamptz NOT NULL DEFAULT now(),
  status text NOT NULL CHECK(status IN ('starting','online','error','stopped')),
  last_error text,
  active_personal integer NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS delivery_worker_heartbeat ON delivery_worker_status(heartbeat_at DESC);

-- NOTIFY acorda o worker quando um novo envio entra ou é cancelado.
-- A notificação nunca contém telefone, sessão nem mensagem.
CREATE OR REPLACE FUNCTION notify_personal_queue() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    PERFORM pg_notify('agenda_personal_queue', 'insert');
  ELSIF NEW.state = 'cancelled' AND OLD.state IS DISTINCT FROM NEW.state THEN
    PERFORM pg_notify('agenda_personal_queue', 'cancel');
  END IF;
  RETURN NEW;
END;
$$;
DROP TRIGGER IF EXISTS personal_queue_wakeup ON personal_messages;
CREATE TRIGGER personal_queue_wakeup AFTER INSERT OR UPDATE OF state ON personal_messages
FOR EACH ROW EXECUTE FUNCTION notify_personal_queue();

-- Public client intake. Submissions are requests, not paid reservations.
CREATE TABLE IF NOT EXISTS intake_requests (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  created timestamptz NOT NULL DEFAULT now(),
  status text NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','rejected')),
  reviewed timestamptz,
  name text NOT NULL,
  telegram_phone text NOT NULL,
  whatsapp text NOT NULL,
  unit_name text NOT NULL,
  group_name text NOT NULL,
  mode text NOT NULL CHECK(mode IN ('clock','ok','closed')),
  guide_name text,
  trigger_text text,
  body text NOT NULL,
  scheduled timestamptz[] NOT NULL,
  prices integer[] NOT NULL,
  consent_at timestamptz NOT NULL,
  client_hash text NOT NULL,
  challenge_hash text UNIQUE NOT NULL
);
CREATE INDEX IF NOT EXISTS intake_status_created ON intake_requests(status,created DESC);
CREATE INDEX IF NOT EXISTS intake_rate_client ON intake_requests(client_hash,created);
CREATE INDEX IF NOT EXISTS intake_rate_phone ON intake_requests(telegram_phone,created);
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS intake_id uuid REFERENCES intake_requests(id);
CREATE INDEX IF NOT EXISTS bookings_intake ON bookings(intake_id);

CREATE TABLE IF NOT EXISTS intake_challenges (
  token_hash text PRIMARY KEY,
  client_hash text NOT NULL,
  answer int NOT NULL,
  created timestamptz NOT NULL DEFAULT now(),
  expires timestamptz NOT NULL,
  attempts int NOT NULL DEFAULT 0,
  used boolean NOT NULL DEFAULT false
);
CREATE INDEX IF NOT EXISTS intake_challenges_client ON intake_challenges(client_hash,created);

-- Kept separate: updating bookings would invalidate the worker's xmin claim.
CREATE TABLE IF NOT EXISTS session_checks (
    job uuid PRIMARY KEY,
    revision text NOT NULL,
    checked_at timestamptz NOT NULL DEFAULT now(),
    status text NOT NULL,
    next_check timestamptz NOT NULL
);

-- A sessão permanece após o envio; a finalização é exclusivamente manual (revogar sessão).

-- Admin-only destination snapshot, separate from the form and the send claim.
CREATE TABLE IF NOT EXISTS booking_destinations (
  booking uuid PRIMARY KEY REFERENCES bookings(id) ON DELETE CASCADE,
  target_id bigint NOT NULL,
  title text CHECK (length(trim(title)) > 0)
);
-- Preserve known IDs on upgrade. Never infer the title from customer input.
INSERT INTO booking_destinations(booking,target_id,title)
SELECT b.id,b.chat_id,NULL FROM bookings b
WHERE b.delivery='managed' AND b.chat_id<0 AND b.state IN ('linked','sending')
ON CONFLICT (booking) DO NOTHING;

-- Preparation signal for managed bookings. Kept off the bookings row so a status
-- write never bumps xmin and trips the edit-detection revision guard.
CREATE TABLE IF NOT EXISTS booking_preparation (
  booking uuid PRIMARY KEY REFERENCES bookings(id) ON DELETE CASCADE,
  prepared_at timestamptz,
  prepared_worker uuid
);
ALTER TABLE booking_preparation ADD COLUMN IF NOT EXISTS triggered_at timestamptz;
ALTER TABLE booking_preparation ADD COLUMN IF NOT EXISTS attempted_at timestamptz;
ALTER TABLE booking_preparation ADD COLUMN IF NOT EXISTS confirmed_at timestamptz;
ALTER TABLE booking_preparation ADD COLUMN IF NOT EXISTS dispatch_ms double precision;
ALTER TABLE booking_preparation ADD COLUMN IF NOT EXISTS telegram_ms double precision;

-- Auto-detected queue position (suggestion only; the admin confirms the refund).
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS sent_message_id bigint;
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS detected_position int CHECK (detected_position > 0);
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS position_checked_at timestamptz;
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS position_attempts int NOT NULL DEFAULT 0;

-- One customer per telephone. A saved-session send keeps its original job ID
-- and its own queue. Never copy a send into bookings or create a payment.
ALTER TABLE personal_messages ADD COLUMN IF NOT EXISTS customer uuid REFERENCES customers(id);
CREATE INDEX IF NOT EXISTS personal_customer_date ON personal_messages(customer,scheduled);

CREATE OR REPLACE FUNCTION link_saved_customer() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    tel text;
    display_name text;
BEGIN
    SELECT phone,coalesce(nullif(trim(name),''),phone)
    INTO STRICT tel,display_name FROM telegram_accounts WHERE id=NEW.account_id;
    INSERT INTO customers(name,phone) VALUES(display_name,tel) ON CONFLICT(phone) DO NOTHING;
    SELECT id INTO STRICT NEW.customer FROM customers WHERE phone=tel;
    RETURN NEW;
END;
$$;
DROP TRIGGER IF EXISTS personal_customer_link ON personal_messages;
CREATE TRIGGER personal_customer_link BEFORE INSERT ON personal_messages
FOR EACH ROW EXECUTE FUNCTION link_saved_customer();

INSERT INTO customers(name,phone)
SELECT DISTINCT ON (a.phone) coalesce(nullif(trim(a.name),''),a.phone),a.phone
FROM telegram_accounts a JOIN personal_messages p ON p.account_id=a.id
WHERE p.customer IS NULL ORDER BY a.phone,a.connected_at DESC,a.id
ON CONFLICT(phone) DO NOTHING;
UPDATE personal_messages p SET customer=c.id
FROM telegram_accounts a JOIN customers c ON c.phone=a.phone
WHERE p.account_id=a.id AND p.customer IS NULL;

-- Marcadores da fila. Nunca alteram posição e reembolso confirmados.
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS queue_anchor bigint;
ALTER TABLE personal_messages ADD COLUMN IF NOT EXISTS queue_anchor bigint;
ALTER TABLE personal_messages ADD COLUMN IF NOT EXISTS sent_message_id bigint;
ALTER TABLE personal_messages ADD COLUMN IF NOT EXISTS detected_position int CHECK (detected_position > 0);
ALTER TABLE personal_messages ADD COLUMN IF NOT EXISTS position_checked_at timestamptz;
ALTER TABLE personal_messages ADD COLUMN IF NOT EXISTS position_attempts int NOT NULL DEFAULT 0;

ALTER TABLE delivery_worker_status ADD COLUMN IF NOT EXISTS drafts jsonb NOT NULL DEFAULT '{}'::jsonb;

-- Telemetria de envios confirmados e última medição por vínculo.
CREATE TABLE IF NOT EXISTS performance_events (
    origin text NOT NULL, job uuid NOT NULL, owner_id uuid NOT NULL,
    measured_at timestamptz NOT NULL DEFAULT now(), metrics jsonb NOT NULL,
    PRIMARY KEY(origin, job)
);
CREATE INDEX IF NOT EXISTS perf_owner ON performance_events(origin,owner_id,measured_at DESC);
CREATE TABLE IF NOT EXISTS performance_probes (
    origin text NOT NULL, owner_id uuid NOT NULL, measured_at timestamptz NOT NULL DEFAULT now(),
    dc integer, latency_ms double precision, status text NOT NULL, region text,
    PRIMARY KEY(origin,owner_id)
);
