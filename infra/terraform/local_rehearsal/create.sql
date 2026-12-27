BEGIN;
CREATE ROLE fit LOGIN;
CREATE ROLE evidence LOGIN;
CREATE ROLE backend LOGIN;
CREATE ROLE approver LOGIN;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE CREATE ON DATABASE postgres FROM PUBLIC;
CREATE SCHEMA lab;
GRANT USAGE ON SCHEMA lab TO fit, evidence, backend, approver;

CREATE TABLE lab.state (key text PRIMARY KEY, body text NOT NULL);
CREATE TABLE lab.lock (key text PRIMARY KEY, holder text NOT NULL);
GRANT SELECT, INSERT, UPDATE ON lab.state TO backend;
GRANT SELECT, INSERT, DELETE ON lab.lock TO backend;

CREATE TABLE lab.sources (key text, version int, body text NOT NULL, PRIMARY KEY (key, version));
INSERT INTO lab.sources VALUES ('ratings', 1, 'sample');
CREATE TABLE lab.candidates (key text PRIMARY KEY, body text NOT NULL);
GRANT SELECT ON lab.sources TO fit;
GRANT INSERT ON lab.candidates TO fit;
GRANT SELECT ON lab.candidates TO approver;
CREATE TABLE lab.head (key text PRIMARY KEY, chosen text REFERENCES lab.candidates(key));
GRANT SELECT, INSERT, UPDATE ON lab.head TO approver;

-- Owner-controlled timestamp. The publisher can append once per key.
CREATE TABLE lab.evidence (
  key text PRIMARY KEY,
  body text NOT NULL,
  retain_until timestamptz NOT NULL DEFAULT statement_timestamp() + INTERVAL '1 day'
);
GRANT INSERT (key, body), SELECT ON lab.evidence TO evidence;
GRANT SELECT ON lab.evidence TO approver;
COMMIT;
