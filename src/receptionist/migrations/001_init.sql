CREATE EXTENSION IF NOT EXISTS btree_gist;
CREATE EXTENSION IF NOT EXISTS vector;

-- Clinic reference data -------------------------------------------------------
CREATE TABLE clinic_info (
    key   text PRIMARY KEY,
    label text NOT NULL,
    value text NOT NULL
);

CREATE TABLE services (
    id           text PRIMARY KEY,
    name         text NOT NULL,
    description  text NOT NULL DEFAULT '',
    aliases      text[] NOT NULL DEFAULT '{}',
    duration_min integer NOT NULL CHECK (duration_min > 0),
    price_min    integer NOT NULL CHECK (price_min >= 0),
    price_max    integer NOT NULL CHECK (price_max >= price_min)
);

CREATE TABLE doctors (
    id        text PRIMARY KEY,
    full_name text NOT NULL,
    specialty text NOT NULL,
    is_active boolean NOT NULL DEFAULT true
);

CREATE TABLE doctor_services (
    doctor_id  text NOT NULL REFERENCES doctors ON DELETE CASCADE,
    service_id text NOT NULL REFERENCES services ON DELETE CASCADE,
    PRIMARY KEY (doctor_id, service_id)
);

CREATE TABLE working_hours (
    doctor_id  text NOT NULL REFERENCES doctors ON DELETE CASCADE,
    weekday    smallint NOT NULL CHECK (weekday BETWEEN 1 AND 7), -- ISO: 1 = Monday
    start_time time NOT NULL,
    end_time   time NOT NULL CHECK (end_time > start_time),
    PRIMARY KEY (doctor_id, weekday, start_time)
);

CREATE TABLE time_off (
    id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    doctor_id text NOT NULL REFERENCES doctors ON DELETE CASCADE,
    starts_at timestamptz NOT NULL,
    ends_at   timestamptz NOT NULL CHECK (ends_at > starts_at),
    reason    text NOT NULL DEFAULT ''
);

-- Conversations ---------------------------------------------------------------
CREATE TABLE conversations (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    channel    text NOT NULL CHECK (channel IN ('text', 'voice')),
    state      jsonb NOT NULL DEFAULT '{}',
    started_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE messages (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    conversation_id uuid NOT NULL REFERENCES conversations ON DELETE CASCADE,
    role            text NOT NULL CHECK (role IN ('user', 'assistant')),
    content         text NOT NULL,
    meta            jsonb NOT NULL DEFAULT '{}',
    created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX messages_conversation_idx ON messages (conversation_id, id);

CREATE TABLE voice_metrics (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    conversation_id uuid NOT NULL REFERENCES conversations ON DELETE CASCADE,
    data            jsonb NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now()
);

-- Appointments ----------------------------------------------------------------
CREATE TABLE patients (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    full_name  text NOT NULL,
    name_key   text NOT NULL,
    phone      text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (phone, name_key) -- family members may share one phone number
);

CREATE TABLE appointments (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    code            text NOT NULL UNIQUE CHECK (code ~ '^[0-9]{6}$'),
    idempotency_key uuid UNIQUE,
    doctor_id       text NOT NULL REFERENCES doctors,
    service_id      text NOT NULL REFERENCES services,
    patient_id      uuid NOT NULL REFERENCES patients,
    conversation_id uuid REFERENCES conversations ON DELETE SET NULL,
    starts_at       timestamptz NOT NULL,
    ends_at         timestamptz NOT NULL CHECK (ends_at > starts_at),
    status          text NOT NULL DEFAULT 'booked' CHECK (status IN ('booked', 'cancelled')),
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    -- The database itself refuses overlapping bookings, even for simultaneous calls.
    CONSTRAINT appointments_doctor_no_overlap
        EXCLUDE USING gist (doctor_id WITH =, tstzrange(starts_at, ends_at) WITH &&)
        WHERE (status = 'booked'),
    CONSTRAINT appointments_patient_no_overlap
        EXCLUDE USING gist (patient_id WITH =, tstzrange(starts_at, ends_at) WITH &&)
        WHERE (status = 'booked')
);
CREATE INDEX appointments_starts_idx ON appointments (starts_at);

CREATE TABLE appointment_events (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    appointment_id uuid NOT NULL REFERENCES appointments ON DELETE CASCADE,
    event          text NOT NULL CHECK (event IN ('booked', 'rescheduled', 'cancelled')),
    actor          text NOT NULL,
    details        jsonb NOT NULL DEFAULT '{}',
    created_at     timestamptz NOT NULL DEFAULT now()
);

-- Knowledge base --------------------------------------------------------------
CREATE TABLE faqs (
    id          text PRIMARY KEY,
    category    text NOT NULL,
    question    text NOT NULL,
    answer      text NOT NULL,
    reviewed_on date NOT NULL
);

-- One row per phrasing. A question matches its FAQ through its closest phrasing.
CREATE TABLE faq_phrasings (
    id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    faq_id    text NOT NULL REFERENCES faqs ON DELETE CASCADE,
    text      text NOT NULL,
    embedding vector(384)
);
CREATE INDEX faq_phrasings_faq_idx ON faq_phrasings (faq_id);

CREATE TABLE unanswered_questions (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    conversation_id uuid REFERENCES conversations ON DELETE SET NULL,
    question        text NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now()
);

-- Human handoff ---------------------------------------------------------------
CREATE TABLE handoffs (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    conversation_id uuid REFERENCES conversations ON DELETE SET NULL,
    kind            text NOT NULL CHECK (kind IN ('request', 'emergency', 'technical')),
    reason          text NOT NULL,
    patient_name    text,
    phone           text,
    status          text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'done')),
    created_at      timestamptz NOT NULL DEFAULT now()
);
