-- =============================================================================
-- Zero-Cost AI Student Support & Admissions Agent — PostgreSQL 16 + pgvector
-- =============================================================================
-- Extensions
CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE EXTENSION IF NOT EXISTS vector;

-- -----------------------------------------------------------------------------
-- 1. Contacts
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS contacts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  full_name text,
  phone_e164 text,
  phone_verified_at timestamptz,
  email text,
  wa_bsuid text UNIQUE,
  preferred_language text,
  marketing_opt_in boolean NOT NULL DEFAULT false,
  opted_out_at timestamptz,
  followup_count int NOT NULL DEFAULT 0,
  created_at timestamptz NOT NULL DEFAULT now()
);

-- Merge web and WhatsApp records only on a VERIFIED phone number
CREATE UNIQUE INDEX IF NOT EXISTS contacts_verified_phone
  ON contacts (phone_e164) WHERE phone_verified_at IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_contacts_phone_e164 ON contacts (phone_e164);

-- -----------------------------------------------------------------------------
-- 2. Conversations
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS conversations (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  contact_id uuid NOT NULL REFERENCES contacts(id),
  channel text NOT NULL CHECK (channel IN ('whatsapp','web')),
  chatwoot_conversation_id bigint UNIQUE,
  status text NOT NULL DEFAULT 'bot' CHECK (status IN ('bot','human','closed')),
  handoff_reason text,
  handoff_summary text,
  last_inbound_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_conversations_contact_id ON conversations (contact_id);
CREATE INDEX IF NOT EXISTS idx_conversations_status ON conversations (status);

-- -----------------------------------------------------------------------------
-- 3. Messages
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS messages (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  conversation_id uuid NOT NULL REFERENCES conversations(id),
  sender text NOT NULL CHECK (sender IN ('student','ai','staff','system')),
  external_id text UNIQUE,
  body text,
  model text,
  provider text,
  input_tokens int,
  output_tokens int,
  latency_ms int,
  is_private boolean NOT NULL DEFAULT false,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_messages_conversation_id ON messages (conversation_id);

-- -----------------------------------------------------------------------------
-- 4. Courses
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS courses (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  code text UNIQUE NOT NULL,
  name text NOT NULL,
  category text,
  description text,
  eligibility text,
  mode text NOT NULL CHECK (mode IN ('online','onsite','hybrid')),
  fee_amount numeric(10,2) NOT NULL,
  currency char(3) NOT NULL DEFAULT 'PKR',
  duration_weeks int,
  active boolean NOT NULL DEFAULT true
);

CREATE INDEX IF NOT EXISTS idx_courses_category ON courses (category);

-- -----------------------------------------------------------------------------
-- 5. Batches
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS batches (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  course_id uuid NOT NULL REFERENCES courses(id),
  name text,
  starts_on date NOT NULL,
  schedule text NOT NULL,
  class_link text,
  seats_total int NOT NULL CHECK (seats_total > 0),
  seats_taken int NOT NULL DEFAULT 0 CHECK (seats_taken BETWEEN 0 AND seats_total)
);

CREATE INDEX IF NOT EXISTS idx_batches_course_id ON batches (course_id);

-- -----------------------------------------------------------------------------
-- 6. Leads
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS leads (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  contact_id uuid NOT NULL REFERENCES contacts(id),
  course_id uuid REFERENCES courses(id),
  education_level text,
  preferred_time text,
  city text,
  source text,
  stage text NOT NULL DEFAULT 'new' CHECK (stage IN
    ('new','qualified','demo_booked','attended','enrolled','lost')),
  score text CHECK (score IN ('hot','warm','cold')),
  consent_at timestamptz,
  owner_staff text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE NULLS NOT DISTINCT (contact_id, course_id)
);

CREATE INDEX IF NOT EXISTS idx_leads_contact_id ON leads (contact_id);
CREATE INDEX IF NOT EXISTS idx_leads_course_id ON leads (course_id);

-- -----------------------------------------------------------------------------
-- 7. Demo Slots
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS demo_slots (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  course_id uuid NOT NULL REFERENCES courses(id),
  starts_at timestamptz NOT NULL,
  duration_min int NOT NULL DEFAULT 60,
  capacity int NOT NULL CHECK (capacity > 0),
  booked int NOT NULL DEFAULT 0 CHECK (booked BETWEEN 0 AND capacity),
  meet_link text,
  campus_address text
);

CREATE INDEX IF NOT EXISTS idx_demo_slots_course_id ON demo_slots (course_id);
CREATE INDEX IF NOT EXISTS idx_demo_slots_starts_at ON demo_slots (starts_at);

-- -----------------------------------------------------------------------------
-- 8. Bookings
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS bookings (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  slot_id uuid NOT NULL REFERENCES demo_slots(id),
  contact_id uuid NOT NULL REFERENCES contacts(id),
  attendee_name text NOT NULL,
  status text NOT NULL DEFAULT 'confirmed' CHECK (status IN
    ('confirmed','cancelled','attended','no_show')),
  reminder_24h_sent_at timestamptz,
  reminder_2h_sent_at timestamptz,
  noshow_followup_sent_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS one_active_booking
  ON bookings (slot_id, contact_id, lower(attendee_name))
  WHERE status = 'confirmed';

CREATE INDEX IF NOT EXISTS idx_bookings_slot_id ON bookings (slot_id);
CREATE INDEX IF NOT EXISTS idx_bookings_contact_id ON bookings (contact_id);

-- -----------------------------------------------------------------------------
-- 9. Enrolments
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS enrolments (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  contact_id uuid NOT NULL REFERENCES contacts(id),
  batch_id uuid NOT NULL REFERENCES batches(id),
  student_code text UNIQUE NOT NULL,
  fee_due numeric(10,2) NOT NULL DEFAULT 0,
  status text NOT NULL DEFAULT 'active',
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_enrolments_contact_id ON enrolments (contact_id);
CREATE INDEX IF NOT EXISTS idx_enrolments_batch_id ON enrolments (batch_id);

-- -----------------------------------------------------------------------------
-- 10. Tickets
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS tickets (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  conversation_id uuid NOT NULL REFERENCES conversations(id),
  category text NOT NULL,
  summary text NOT NULL,
  status text NOT NULL DEFAULT 'open',
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_tickets_conversation_id ON tickets (conversation_id);

-- -----------------------------------------------------------------------------
-- 11. Audit Log
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS audit_log (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  actor text NOT NULL,
  action text NOT NULL,
  entity text NOT NULL,
  entity_id text,
  data jsonb,
  created_at timestamptz NOT NULL DEFAULT now()
);

-- -----------------------------------------------------------------------------
-- 12. Knowledge Base Documents & Chunks (384-dim intfloat/multilingual-e5-small)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS kb_documents (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  title text NOT NULL,
  body text NOT NULL,
  owner text NOT NULL,
  version int NOT NULL DEFAULT 1,
  review_on date,
  active boolean NOT NULL DEFAULT true,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS kb_chunks (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  document_id uuid NOT NULL REFERENCES kb_documents(id) ON DELETE CASCADE,
  chunk_index int NOT NULL DEFAULT 0,
  content text NOT NULL,
  embedding vector(384),
  tsv tsvector GENERATED ALWAYS AS (to_tsvector('simple', content)) STORED
);

CREATE INDEX IF NOT EXISTS kb_chunks_document_id ON kb_chunks (document_id);
CREATE INDEX IF NOT EXISTS kb_chunks_tsv ON kb_chunks USING gin (tsv);
CREATE INDEX IF NOT EXISTS kb_chunks_embedding_hnsw
  ON kb_chunks USING hnsw (embedding vector_cosine_ops);

-- -----------------------------------------------------------------------------
-- 13. Verification Codes (Zero-Cost OTP)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS verification_codes (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  contact_id uuid NOT NULL REFERENCES contacts(id),
  phone_e164 text NOT NULL,
  code_hash text NOT NULL,
  expires_at timestamptz NOT NULL,
  attempts int NOT NULL DEFAULT 0,
  verified_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_verification_codes_contact_id ON verification_codes (contact_id);

-- =============================================================================
-- Atomic, Idempotent PL/pgSQL Booking Functions
-- =============================================================================

CREATE OR REPLACE FUNCTION book_demo(p_slot uuid, p_contact uuid, p_name text)
RETURNS uuid LANGUAGE plpgsql AS $$
DECLARE
  v_id uuid;
BEGIN
  -- Retry by the same person for the same slot returns the existing confirmed booking
  SELECT id INTO v_id FROM bookings
   WHERE slot_id = p_slot
     AND contact_id = p_contact
     AND lower(attendee_name) = lower(p_name)
     AND status = 'confirmed';
  IF FOUND THEN
    RETURN v_id;
  END IF;

  -- Take a seat only if one is free and slot is in the future (row lock prevents overbooking)
  UPDATE demo_slots
     SET booked = booked + 1
   WHERE id = p_slot
     AND booked < capacity
     AND starts_at > now();
  IF NOT FOUND THEN
    RETURN NULL;
  END IF;

  INSERT INTO bookings (slot_id, contact_id, attendee_name)
  VALUES (p_slot, p_contact, p_name)
  RETURNING id INTO v_id;

  RETURN v_id;
END $$;

CREATE OR REPLACE FUNCTION cancel_demo(p_booking uuid, p_contact uuid)
RETURNS boolean LANGUAGE plpgsql AS $$
DECLARE
  v_slot uuid;
BEGIN
  UPDATE bookings
     SET status = 'cancelled'
   WHERE id = p_booking
     AND contact_id = p_contact
     AND status = 'confirmed'
  RETURNING slot_id INTO v_slot;

  IF NOT FOUND THEN
    RETURN false;
  END IF;

  UPDATE demo_slots
     SET booked = GREATEST(0, booked - 1)
   WHERE id = v_slot;

  RETURN true;
END $$;

CREATE OR REPLACE FUNCTION reschedule_demo(p_booking uuid, p_contact uuid, p_new_slot uuid)
RETURNS uuid LANGUAGE plpgsql AS $$
DECLARE
  v_old_slot uuid;
  v_name text;
  v_new_id uuid;
BEGIN
  -- Lock and verify ownership of existing confirmed booking
  SELECT slot_id, attendee_name INTO v_old_slot, v_name
    FROM bookings
   WHERE id = p_booking
     AND contact_id = p_contact
     AND status = 'confirmed'
     FOR UPDATE;

  IF NOT FOUND THEN
    RETURN NULL;
  END IF;

  IF v_old_slot = p_new_slot THEN
    RETURN p_booking;
  END IF;

  -- Reserve a seat in the new slot first
  UPDATE demo_slots
     SET booked = booked + 1
   WHERE id = p_new_slot
     AND booked < capacity
     AND starts_at > now();

  IF NOT FOUND THEN
    RETURN NULL;
  END IF;

  -- Release the old seat and cancel old booking in the same transaction
  UPDATE bookings SET status = 'cancelled' WHERE id = p_booking;
  UPDATE demo_slots SET booked = GREATEST(0, booked - 1) WHERE id = v_old_slot;

  INSERT INTO bookings (slot_id, contact_id, attendee_name)
  VALUES (p_new_slot, p_contact, v_name)
  RETURNING id INTO v_new_id;

  RETURN v_new_id;
END $$;
