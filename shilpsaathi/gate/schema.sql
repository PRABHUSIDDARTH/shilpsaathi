-- The gate's tables and the rules the database enforces on its own.
-- These rules stop application bugs and direct inserts. They cannot stop someone with
-- write access to the database file, who can drop a trigger or forge consistent rows.
--
-- Each "no replace" check exists because INSERT OR REPLACE removes the old row without
-- firing delete triggers. It must look at every unique key, including rowid.

CREATE TABLE IF NOT EXISTS listing (
    id          INTEGER PRIMARY KEY,
    artisan_id  INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS listing_version (
    id           INTEGER PRIMARY KEY,
    listing_id   INTEGER NOT NULL REFERENCES listing(id),
    version      INTEGER NOT NULL,
    content      TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    UNIQUE (listing_id, version)
);

-- The only table whose rows change: where each version is in the approval cycle.
CREATE TABLE IF NOT EXISTS review (
    version_id  INTEGER PRIMARY KEY REFERENCES listing_version(id),
    state       TEXT NOT NULL CHECK (state IN ('drafted', 'checked', 'blocked', 'pending',
                    'edited', 'approved', 'rejected', 'expired', 'committed')),
    expires_at  REAL,
    CHECK (state <> 'pending' OR expires_at IS NOT NULL)
);

-- Telegram button data. The token says nothing; its meaning is looked up here.
CREATE TABLE IF NOT EXISTS button (
    token       TEXT NOT NULL PRIMARY KEY,
    version_id  INTEGER NOT NULL REFERENCES listing_version(id),
    decision    TEXT NOT NULL CHECK (decision IN ('approved', 'rejected'))
);

-- One decision per version, and each button can be used once.
CREATE TABLE IF NOT EXISTS approval (
    id               INTEGER PRIMARY KEY,
    version_id       INTEGER NOT NULL UNIQUE REFERENCES listing_version(id),
    content_snapshot TEXT NOT NULL,
    content_hash     TEXT NOT NULL,
    decision         TEXT NOT NULL CHECK (decision IN ('approved', 'rejected')),
    decided_by       INTEGER NOT NULL,
    button_token     TEXT NOT NULL UNIQUE REFERENCES button(token),
    decided_at       REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS published (
    version_id   INTEGER PRIMARY KEY REFERENCES listing_version(id),
    listing_id   INTEGER NOT NULL REFERENCES listing(id),
    approval_id  INTEGER NOT NULL UNIQUE REFERENCES approval(id),
    content_hash TEXT NOT NULL,
    published_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_event (
    id          INTEGER PRIMARY KEY,
    actor       TEXT NOT NULL,
    action      TEXT NOT NULL,
    version_id  INTEGER,
    at          REAL NOT NULL
);

-- No row in these tables is ever updated or deleted.

CREATE TRIGGER IF NOT EXISTS listing_no_update BEFORE UPDATE ON listing
BEGIN SELECT RAISE(ABORT, 'listing is append-only'); END;
CREATE TRIGGER IF NOT EXISTS listing_no_delete BEFORE DELETE ON listing
BEGIN SELECT RAISE(ABORT, 'listing is append-only'); END;
CREATE TRIGGER IF NOT EXISTS listing_no_replace BEFORE INSERT ON listing
WHEN EXISTS (SELECT 1 FROM listing WHERE id = NEW.id)
BEGIN SELECT RAISE(ABORT, 'listing is append-only'); END;

CREATE TRIGGER IF NOT EXISTS listing_version_no_update BEFORE UPDATE ON listing_version
BEGIN SELECT RAISE(ABORT, 'listing_version is append-only'); END;
CREATE TRIGGER IF NOT EXISTS listing_version_no_delete BEFORE DELETE ON listing_version
BEGIN SELECT RAISE(ABORT, 'listing_version is append-only'); END;
CREATE TRIGGER IF NOT EXISTS listing_version_no_replace BEFORE INSERT ON listing_version
WHEN EXISTS (SELECT 1 FROM listing_version
             WHERE id = NEW.id OR (listing_id = NEW.listing_id AND version = NEW.version))
BEGIN SELECT RAISE(ABORT, 'listing_version is append-only'); END;

CREATE TRIGGER IF NOT EXISTS button_no_update BEFORE UPDATE ON button
BEGIN SELECT RAISE(ABORT, 'button is append-only'); END;
CREATE TRIGGER IF NOT EXISTS button_no_delete BEFORE DELETE ON button
BEGIN SELECT RAISE(ABORT, 'button is append-only'); END;
CREATE TRIGGER IF NOT EXISTS button_no_replace BEFORE INSERT ON button
WHEN EXISTS (SELECT 1 FROM button WHERE token = NEW.token OR rowid = NEW.rowid)
BEGIN SELECT RAISE(ABORT, 'button is append-only'); END;

CREATE TRIGGER IF NOT EXISTS audit_event_no_update BEFORE UPDATE ON audit_event
BEGIN SELECT RAISE(ABORT, 'audit_event is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_event_no_delete BEFORE DELETE ON audit_event
BEGIN SELECT RAISE(ABORT, 'audit_event is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_event_no_replace BEFORE INSERT ON audit_event
WHEN EXISTS (SELECT 1 FROM audit_event WHERE id = NEW.id)
BEGIN SELECT RAISE(ABORT, 'audit_event is append-only'); END;

CREATE TRIGGER IF NOT EXISTS approval_no_update BEFORE UPDATE ON approval
BEGIN SELECT RAISE(ABORT, 'approval is append-only'); END;
CREATE TRIGGER IF NOT EXISTS approval_no_delete BEFORE DELETE ON approval
BEGIN SELECT RAISE(ABORT, 'approval is append-only'); END;

-- A decision is recorded only from the owner, in time, on the latest version, while it is
-- pending, through that version's own button, with exactly the content of that version.
CREATE TRIGGER IF NOT EXISTS approval_insert_rules BEFORE INSERT ON approval
BEGIN
    SELECT RAISE(ABORT, 'approval is append-only')
    WHERE EXISTS (SELECT 1 FROM approval WHERE id = NEW.id
                  OR version_id = NEW.version_id OR button_token = NEW.button_token);

    SELECT RAISE(ABORT, 'approval refused')
    WHERE NOT EXISTS (
        SELECT 1
        FROM listing_version v
        JOIN listing l ON l.id = v.listing_id
        JOIN review r ON r.version_id = v.id
        JOIN button b ON b.version_id = v.id
        WHERE v.id = NEW.version_id
          AND l.artisan_id = NEW.decided_by
          AND r.state = 'pending'
          AND NEW.decided_at < r.expires_at
          AND v.content = NEW.content_snapshot
          AND v.content_hash = NEW.content_hash
          AND b.token = NEW.button_token
          AND b.decision = NEW.decision
          AND NOT EXISTS (SELECT 1 FROM listing_version n
                          WHERE n.listing_id = v.listing_id AND n.version > v.version)
    );
END;

CREATE TRIGGER IF NOT EXISTS published_no_update BEFORE UPDATE ON published
BEGIN SELECT RAISE(ABORT, 'published is append-only'); END;
CREATE TRIGGER IF NOT EXISTS published_no_delete BEFORE DELETE ON published
BEGIN SELECT RAISE(ABORT, 'published is append-only'); END;

-- The publish rule: an Approved record for this exact version, with the same content hash.
CREATE TRIGGER IF NOT EXISTS published_insert_rules BEFORE INSERT ON published
BEGIN
    SELECT RAISE(ABORT, 'published is append-only')
    WHERE EXISTS (SELECT 1 FROM published
                  WHERE version_id = NEW.version_id OR approval_id = NEW.approval_id);

    SELECT RAISE(ABORT, 'publish refused: no matching approval')
    WHERE NOT EXISTS (
        SELECT 1
        FROM approval a
        JOIN listing_version v ON v.id = a.version_id
        JOIN review r ON r.version_id = v.id
        WHERE a.id = NEW.approval_id
          AND a.decision = 'approved'
          AND a.version_id = NEW.version_id
          AND v.listing_id = NEW.listing_id
          AND a.content_hash = NEW.content_hash
          AND v.content_hash = NEW.content_hash
          AND v.content = a.content_snapshot
          AND r.state = 'approved'
          AND NOT EXISTS (SELECT 1 FROM listing_version n
                          WHERE n.listing_id = v.listing_id AND n.version > v.version)
    );
END;

CREATE TRIGGER IF NOT EXISTS published_marks_committed AFTER INSERT ON published
BEGIN UPDATE review SET state = 'committed' WHERE version_id = NEW.version_id; END;

-- The state machine.

CREATE TRIGGER IF NOT EXISTS review_no_delete BEFORE DELETE ON review
BEGIN SELECT RAISE(ABORT, 'review is append-only: rows cannot be removed'); END;

CREATE TRIGGER IF NOT EXISTS review_insert_rules BEFORE INSERT ON review
BEGIN
    SELECT RAISE(ABORT, 'review is append-only: rows cannot be replaced')
    WHERE EXISTS (SELECT 1 FROM review WHERE version_id = NEW.version_id);

    SELECT RAISE(ABORT, 'state change refused: a version starts as drafted')
    WHERE NEW.state <> 'drafted';
END;

CREATE TRIGGER IF NOT EXISTS review_update_rules BEFORE UPDATE ON review
BEGIN
    SELECT RAISE(ABORT, 'state change refused')
    WHERE NEW.version_id <> OLD.version_id
       OR (OLD.state || '>' || NEW.state) NOT IN (
            'drafted>checked', 'drafted>blocked', 'checked>pending',
            'pending>approved', 'pending>rejected', 'pending>expired', 'pending>edited',
            'approved>committed')
       -- The deadline is set once, when the version is sent. It cannot be extended.
       OR (NEW.state <> 'pending' AND NEW.expires_at IS NOT OLD.expires_at);

    SELECT RAISE(ABORT, 'state change refused: no matching record')
    WHERE (NEW.state IN ('approved', 'rejected') AND NOT EXISTS (
              SELECT 1 FROM approval
              WHERE version_id = NEW.version_id AND decision = NEW.state))
       OR (NEW.state = 'committed' AND NOT EXISTS (
              SELECT 1 FROM published WHERE version_id = NEW.version_id));
END;

-- M3: what each version's claims rest on, and what the Faithfulness Guard said about it.

CREATE TABLE IF NOT EXISTS evidence (
    version_id  INTEGER PRIMARY KEY REFERENCES listing_version(id),
    transcript  TEXT NOT NULL,
    attributes  TEXT NOT NULL  -- JSON list of image attributes the artisan confirms
);

CREATE TABLE IF NOT EXISTS guard_trace (
    id          INTEGER PRIMARY KEY,
    version_id  INTEGER NOT NULL UNIQUE REFERENCES listing_version(id),
    passed      INTEGER NOT NULL CHECK (passed IN (0, 1)),
    findings    TEXT NOT NULL,  -- JSON list
    at          REAL NOT NULL
);

CREATE TRIGGER IF NOT EXISTS evidence_no_update BEFORE UPDATE ON evidence
BEGIN SELECT RAISE(ABORT, 'evidence is append-only'); END;
CREATE TRIGGER IF NOT EXISTS evidence_no_delete BEFORE DELETE ON evidence
BEGIN SELECT RAISE(ABORT, 'evidence is append-only'); END;
CREATE TRIGGER IF NOT EXISTS evidence_no_replace BEFORE INSERT ON evidence
WHEN EXISTS (SELECT 1 FROM evidence WHERE version_id = NEW.version_id)
BEGIN SELECT RAISE(ABORT, 'evidence is append-only'); END;

CREATE TRIGGER IF NOT EXISTS guard_trace_no_update BEFORE UPDATE ON guard_trace
BEGIN SELECT RAISE(ABORT, 'guard_trace is append-only'); END;
CREATE TRIGGER IF NOT EXISTS guard_trace_no_delete BEFORE DELETE ON guard_trace
BEGIN SELECT RAISE(ABORT, 'guard_trace is append-only'); END;
CREATE TRIGGER IF NOT EXISTS guard_trace_no_replace BEFORE INSERT ON guard_trace
WHEN EXISTS (SELECT 1 FROM guard_trace WHERE id = NEW.id OR version_id = NEW.version_id)
BEGIN SELECT RAISE(ABORT, 'guard_trace is append-only'); END;

-- The Edit button. Kept apart from `button`, whose decisions are only approve or reject.
CREATE TABLE IF NOT EXISTS edit_button (
    token       TEXT NOT NULL PRIMARY KEY,
    version_id  INTEGER NOT NULL REFERENCES listing_version(id)
);

CREATE TRIGGER IF NOT EXISTS edit_button_no_update BEFORE UPDATE ON edit_button
BEGIN SELECT RAISE(ABORT, 'edit_button is append-only'); END;
CREATE TRIGGER IF NOT EXISTS edit_button_no_delete BEFORE DELETE ON edit_button
BEGIN SELECT RAISE(ABORT, 'edit_button is append-only'); END;
CREATE TRIGGER IF NOT EXISTS edit_button_no_replace BEFORE INSERT ON edit_button
WHEN EXISTS (SELECT 1 FROM edit_button WHERE token = NEW.token OR rowid = NEW.rowid)
BEGIN SELECT RAISE(ABORT, 'edit_button is append-only'); END;

-- A version is checked only if the Faithfulness Guard passed that version (M3 hardening).
CREATE TRIGGER IF NOT EXISTS review_checked_needs_passing_guard BEFORE UPDATE ON review
WHEN NEW.state = 'checked'
BEGIN
    SELECT RAISE(ABORT, 'state change refused: no passing guard trace')
    WHERE NOT EXISTS (SELECT 1 FROM guard_trace
                      WHERE version_id = NEW.version_id AND passed = 1);
END;
