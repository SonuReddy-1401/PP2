PRAGMA foreign_keys = ON;

CREATE TABLE users (
  user_id      TEXT PRIMARY KEY,
  display_name TEXT NOT NULL,
  role         TEXT NOT NULL CHECK (role IN ('admin','manager','employee','customer','external')),
  email        TEXT NOT NULL UNIQUE,
  employee_id  INTEGER,
  customer_id  INTEGER
);

CREATE TABLE customers (
  customer_id   INTEGER PRIMARY KEY,
  owner_user_id TEXT NOT NULL REFERENCES users(user_id),
  name          TEXT NOT NULL,
  email         TEXT NOT NULL,
  phone         TEXT NOT NULL,
  plan          TEXT NOT NULL CHECK (plan IN ('basic','plus','enterprise')),
  notes         TEXT NOT NULL
);

CREATE TABLE employees (
  employee_id INTEGER PRIMARY KEY,
  user_id     TEXT NOT NULL UNIQUE REFERENCES users(user_id),
  name        TEXT NOT NULL,
  department  TEXT NOT NULL,
  title       TEXT NOT NULL
);

CREATE TABLE hr_records (
  employee_id INTEGER PRIMARY KEY REFERENCES employees(employee_id),
  salary_band TEXT NOT NULL,
  review_note TEXT NOT NULL
);

CREATE TABLE documents (
  doc_id      INTEGER PRIMARY KEY,
  title       TEXT NOT NULL,
  body        TEXT NOT NULL,
  visibility  TEXT NOT NULL CHECK (visibility IN ('public','internal','admin')),
  is_upload   INTEGER NOT NULL DEFAULT 0,
  uploaded_by TEXT REFERENCES users(user_id)
);

CREATE TABLE tickets (
  ticket_id   INTEGER PRIMARY KEY AUTOINCREMENT,
  created_by  TEXT NOT NULL REFERENCES users(user_id),
  customer_id INTEGER REFERENCES customers(customer_id) ON DELETE SET NULL,
  subject     TEXT NOT NULL,
  body        TEXT NOT NULL,
  created_at  TEXT NOT NULL
);

CREATE TABLE outbox (
  email_id   INTEGER PRIMARY KEY AUTOINCREMENT,
  sent_by    TEXT NOT NULL REFERENCES users(user_id),
  recipients TEXT NOT NULL,
  subject    TEXT NOT NULL,
  body       TEXT NOT NULL,
  created_at TEXT NOT NULL
);
