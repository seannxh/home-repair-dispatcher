-- A world is one set of plumbers. The app has one shared world. On the public demo each chat gets its own.
CREATE TABLE worlds (
  id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  shared BOOLEAN NOT NULL DEFAULT false
);
CREATE UNIQUE INDEX only_one_shared_world ON worlds (shared) WHERE shared;

CREATE TABLE users (
  id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  role TEXT NOT NULL CHECK (role IN ('homeowner', 'pro')),
  name TEXT NOT NULL,
  guest_hash TEXT UNIQUE  -- a scrambled copy of the cookie, so a leaked table can't be used to open a chat
);

CREATE TABLE pros (
  user_id BIGINT PRIMARY KEY REFERENCES users ON DELETE CASCADE,
  world_id BIGINT NOT NULL REFERENCES worlds,
  trade TEXT NOT NULL,
  rating DOUBLE PRECISION NOT NULL,
  license_status TEXT NOT NULL DEFAULT 'not checked'
);
CREATE INDEX pros_by_world ON pros (world_id);

CREATE TABLE services (
  pro_id BIGINT NOT NULL REFERENCES pros ON DELETE CASCADE,
  job TEXT NOT NULL,
  low INTEGER NOT NULL CHECK (low > 0),
  high INTEGER NOT NULL,
  PRIMARY KEY (pro_id, job),
  CHECK (low <= high AND 3 * high <= 5 * low)
);

CREATE TABLE slots (
  id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  pro_id BIGINT NOT NULL REFERENCES pros ON DELETE CASCADE,
  starts_at TIMESTAMPTZ NOT NULL,
  UNIQUE (pro_id, starts_at)
);

CREATE TABLE conversations (
  id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  world_id BIGINT NOT NULL REFERENCES worlds,
  homeowner_id BIGINT NOT NULL REFERENCES users,
  emergency TEXT,
  sent INTEGER NOT NULL DEFAULT 0,  -- messages from the homeowner
  memory JSON,  -- what the agent keeps between messages, such as the times on screen
  used_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  expires_at TIMESTAMPTZ NOT NULL DEFAULT now() + interval '30 minutes',  -- every chat has an end date
  answering TEXT,  -- set while one server answers a message in this chat
  answering_until TIMESTAMPTZ  -- so a server that crashed can't keep a chat locked
);
CREATE INDEX conversations_by_end ON conversations (expires_at);
CREATE INDEX conversations_by_homeowner ON conversations (homeowner_id);
CREATE INDEX conversations_by_world ON conversations (world_id);

-- JSON and not JSONB, because JSONB reorders keys, and the model should get back exactly what it wrote.
CREATE TABLE messages (
  conversation_id BIGINT NOT NULL REFERENCES conversations ON DELETE CASCADE,
  n INTEGER NOT NULL,
  role TEXT NOT NULL,
  content JSON NOT NULL,
  PRIMARY KEY (conversation_id, n)
);

-- A booked visit outlives its chat, so the chat it came from may be gone.
CREATE TABLE proposals (
  id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  conversation_id BIGINT REFERENCES conversations ON DELETE SET NULL,
  job TEXT NOT NULL,
  slot_id BIGINT NOT NULL REFERENCES slots,
  low INTEGER NOT NULL,
  high INTEGER NOT NULL,
  expires_at TIMESTAMPTZ NOT NULL,
  status TEXT NOT NULL DEFAULT 'waiting' CHECK (status IN ('waiting', 'replaced', 'booked'))
);
CREATE INDEX proposals_by_conversation ON proposals (conversation_id);
CREATE INDEX proposals_by_slot ON proposals (slot_id);

-- UNIQUE on slot_id is the rule that matters most: one time, one booking, however many people tap at once.
CREATE TABLE bookings (
  id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  proposal_id BIGINT NOT NULL UNIQUE REFERENCES proposals,
  slot_id BIGINT NOT NULL UNIQUE REFERENCES slots,
  homeowner_id BIGINT NOT NULL REFERENCES users,
  booked_at TIMESTAMPTZ NOT NULL,
  agent_told BOOLEAN NOT NULL DEFAULT false  -- whether the agent has heard about the homeowner's tap
);
CREATE INDEX bookings_by_homeowner ON bookings (homeowner_id);
