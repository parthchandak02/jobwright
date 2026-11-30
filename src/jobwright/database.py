"""jobwright database layer: schema, migrations, stats, and connection helpers.

Single source of truth for the jobs table schema. All columns from every
pipeline stage are created up front so any stage can run independently.
Schema changes are numbered steps in MIGRATIONS, applied by init_db (see
run_migrations and src/jobwright/AGENTS.md "Database migrations").
"""

import hashlib
import logging
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

import jobwright.config as config

log = logging.getLogger(__name__)

# Thread-local connection storage — each thread gets its own connection
# (required for SQLite thread safety with parallel workers)
_local = threading.local()


class _ConnectionCache:
    """One thread's open connections, closed when that thread ends.

    Short-lived threads (the dashboard's request pool, pipeline workers) drop
    their thread-local values on exit; closing the connections here keeps a
    finished thread from leaving the SQLite file open until the collector
    happens to run.
    """

    def __init__(self) -> None:
        self.connections: dict[str, tuple[sqlite3.Connection, int]] = {}

    def __del__(self) -> None:
        # Runs as the thread goes away: there is nothing to do with a failure here.
        for conn, _generation in list(self.connections.values()):
            try:
                conn.close()
            except Exception:
                pass


def _thread_connections(create: bool = True) -> dict[str, tuple[sqlite3.Connection, int]]:
    """This thread's cached connections by path."""
    cache = getattr(_local, "cache", None)
    if cache is None:
        if not create:
            return {}
        cache = _ConnectionCache()
        _local.cache = cache
    return cache.connections


# Bumped by invalidate_connections() when a DB file is deleted or replaced
# (e.g. an admin deletes a profile). Every thread compares its cached
# connection's generation on the next get_connection() and reopens, so no
# thread keeps reading a deleted (still-open) file.
_generation_lock = threading.Lock()
_path_generation: dict[str, int] = {}


def _enable_wal(conn: sqlite3.Connection, attempts: int = 20) -> None:
    """Switch the DB to WAL, retrying while another connection holds the lock.

    Converting a brand-new file to WAL needs an exclusive lock and SQLite does
    not always call the busy handler for it, so two processes opening a new
    profile at the same moment could get "database is locked". Existing DBs
    are already WAL, so this returns on the first try for them.
    """
    import time

    for attempt in range(attempts):
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            return
        except sqlite3.OperationalError as e:
            if "locked" not in str(e).lower() or attempt == attempts - 1:
                raise
            time.sleep(0.05 * (attempt + 1))


def get_connection(db_path: Path | str | None = None) -> sqlite3.Connection:
    """Get a thread-local cached SQLite connection with WAL mode enabled.

    Each thread gets its own connection (required for SQLite thread safety).
    Connections are cached and reused within the same thread until the path
    is invalidated (see invalidate_connections).

    Args:
        db_path: Override the default DB_PATH. Useful for testing.

    Returns:
        sqlite3.Connection configured with WAL mode and row factory.
    """
    path = str(db_path or config.DB_PATH)

    connections = _thread_connections()
    generation = _path_generation.get(path, 0)
    entry = connections.get(path)
    if entry is not None:
        conn, conn_generation = entry
        if conn_generation == generation:
            try:
                conn.execute("SELECT 1")
                return conn
            except sqlite3.ProgrammingError:
                pass
        else:
            try:
                conn.close()
            except sqlite3.Error:
                pass
        connections.pop(path, None)

    conn = sqlite3.connect(path, timeout=30)
    conn.execute("PRAGMA busy_timeout=10000")
    _enable_wal(conn)
    conn.row_factory = sqlite3.Row
    connections[path] = (conn, generation)
    return conn


def invalidate_connections(db_path: Path | str) -> None:
    """Make every thread drop its cached connection to ``db_path``.

    This thread's connection closes now; other threads close theirs on their
    next get_connection() for the path (sqlite3 objects can't be closed from
    another thread).
    """
    path = str(db_path)
    with _generation_lock:
        _path_generation[path] = _path_generation.get(path, 0) + 1
    close_connection(path)


def rollback_open_transactions() -> int:
    """Roll back any transaction left open on this thread's cached connections.

    Called at the end of every dashboard request (in the thread that ran the
    handler), so an error path that did DML and then raised can never leave a
    reused connection holding the write lock. Returns how many were rolled back.
    """
    conns = _thread_connections(create=False)
    rolled = 0
    for path, entry in list(conns.items()):
        conn = entry[0]
        try:
            if conn.in_transaction:
                conn.rollback()
                rolled += 1
                log.warning("rolled back a transaction left open on %s", path)
        except sqlite3.ProgrammingError:
            conns.pop(path, None)
    return rolled


def close_connection(db_path: Path | str | None = None) -> None:
    """Close the cached connection for the current thread."""
    path = str(db_path or config.DB_PATH)
    entry = _thread_connections(create=False).pop(path, None)
    if entry is not None:
        entry[0].close()


def compact_database(db_path: Path | str | None = None) -> tuple[int, int]:
    """VACUUM the database (caller holds the pipeline lock). Returns (bytes before, bytes after),
    counting the file and its WAL."""
    path = Path(db_path or config.DB_PATH)

    def size() -> int:
        return sum(p.stat().st_size for p in (path, Path(f"{path}-wal")) if p.exists())

    before = size()
    conn = get_connection(path)
    if conn.in_transaction:
        conn.commit()
    conn.execute("VACUUM")
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return before, size()


def init_db(db_path: Path | str | None = None) -> sqlite3.Connection:
    """Create the full jobs table with all columns from every pipeline stage.

    This is idempotent -- safe to call on every startup. Applies any pending
    numbered migrations (run_migrations), then the per-start row backfills.

    Schema columns by stage:
      - Discovery:  url, title, salary, description, location, site, strategy, discovered_at
      - Enrichment: full_description, application_url, detail_scraped_at, detail_error
      - Scoring:    fit_score, score_reasoning, scored_at
      - Tailoring:  tailored_resume_path, tailored_at, tailor_attempts
      - Cover:      cover_letter_path, cover_letter_at, cover_attempts
      - Apply:      applied_at, apply_status, apply_error, apply_attempts,
                   agent_id, last_attempted_at, apply_duration_ms, apply_task_id,
                   verification_confidence

    Args:
        db_path: Override the default DB_PATH.

    Returns:
        sqlite3.Connection with the schema initialized.
    """
    path = db_path or config.DB_PATH

    # Ensure parent directory exists
    Path(path).parent.mkdir(parents=True, exist_ok=True)

    conn = get_connection(path)
    # Commit anything the caller left pending on this cached connection (the
    # old init_db always committed here too), so BEGIN IMMEDIATE can start.
    if conn.in_transaction:
        conn.commit()

    # Numbered schema migrations (see MIGRATIONS); a no-op once current.
    run_migrations(conn)

    # Row repairs, not schema: rows written by code paths that skip these
    # fields (e.g. discovery inserts have no job_id) are fixed on every start.
    backfill_job_ids(conn)
    backfill_sponsorship_status(conn)
    backfill_funnel_stages(conn)

    return conn


# ---------------------------------------------------------------------------
# Numbered migrations
# ---------------------------------------------------------------------------
# schema_meta['schema_version'] holds the last applied version (missing = 0).
# Each step runs in its own BEGIN IMMEDIATE transaction that re-reads the
# version first, so the API and the pipeline can migrate the same file at the
# same time: the second process waits for the lock, sees the step is done and
# skips it. Steps must not commit, and must be idempotent (CREATE ... IF NOT
# EXISTS, _add_column) in case a DB already has the change.
# How to add one: src/jobwright/AGENTS.md ("Database migrations").

SCHEMA_VERSION_KEY = "schema_version"

_JOBS_BASE_DDL = """
    CREATE TABLE IF NOT EXISTS stage_history (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        job_url    TEXT NOT NULL,
        from_stage TEXT,
        to_stage   TEXT NOT NULL,
        actor      TEXT NOT NULL,
        at         TEXT NOT NULL,
        note       TEXT,
        FOREIGN KEY (job_url) REFERENCES jobs(url)
    )
"""

# Per-brief notify history (scoreboard; read and written by briefstats.py).
BRIEF_ITEMS_DDL = """
CREATE TABLE IF NOT EXISTS brief_items (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    brief_date TEXT NOT NULL,          -- YYYY-MM-DD of the notify run
    job_url    TEXT NOT NULL,
    job_id     TEXT,                   -- dashboard deep-link id (blake2 hash)
    fit_score  INTEGER,                -- effective score shown/sorted by
    jev_score  REAL,                   -- nullable: Jev fast-path score (D3)
    cap_rank   INTEGER,                -- 1..N within a given brief's cap; NULL if not shown
    shown      INTEGER NOT NULL DEFAULT 0  -- 1 if this item was in the notify list
);
"""


def _add_column(conn: sqlite3.Connection, table: str, column: str, dtype: str) -> bool:
    """ALTER TABLE ... ADD COLUMN unless the column exists. Returns True if added."""
    have = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column in have:
        return False
    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {dtype}")
    return True


def _migrate_v1_baseline(conn: sqlite3.Connection) -> None:
    """Bring any DB (empty or written by any older version) to the 2026-11 schema.

    This is what init_db used to run on every start: the jobs table with every
    column in _ALL_COLUMNS (missing ones added), stage_history, the aux tables,
    indexes and triggers, and the two one-off data steps guarded by their
    legacy schema_meta markers. On a production DB that is already current it
    changes nothing.
    """
    column_sql = ",\n            ".join(f"{col} {dtype}" for col, dtype in _ALL_COLUMNS.items())
    conn.execute(f"CREATE TABLE IF NOT EXISTS jobs (\n            {column_sql}\n        )")
    conn.execute(_JOBS_BASE_DDL)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_stage_history_job_at ON stage_history(job_url, at)")
    _add_missing_columns(conn)
    for ddl in _AUX_DDL:
        conn.execute(ddl)
    _once(conn, "seed_tombstones_from_history_v1", _seed_tombstones_from_history)
    _once(conn, "import_user_scores_v1", _import_user_scores)


def _migrate_v2_brief_items(conn: sqlite3.Connection) -> None:
    """brief_items (was created lazily by briefstats.ensure_brief_items)."""
    conn.execute(BRIEF_ITEMS_DDL)


def _migrate_v3_application_url_source(conn: sqlite3.Connection) -> None:
    """Where application_url came from, its ATS family, and when resolution last ran.

    Also clears junk application URLs: the literal strings 'None' / 'nan' an
    older JobSpy insert stored for a missing job_url_direct, and LinkedIn
    signup / cold-join login walls (neither is an application page).
    """
    for col in ("application_url_source", "application_ats", "application_url_checked_at"):
        _add_column(conn, "jobs", col, _ALL_COLUMNS[col])
    conn.execute(
        "UPDATE jobs SET application_url = NULL WHERE application_url IN ('None', 'none', 'nan', 'NaN', '') "
        "OR (application_url LIKE '%linkedin.com/%' AND (application_url LIKE '%/signup%' "
        "OR application_url LIKE '%cold-join%' OR application_url LIKE '%/authwall%'))"
    )


APPLY_DDL = (
    # Human-in-the-loop requests raised by an apply run (apply/hitl.py).
    # Codes are never stored: resolved_value stays NULL for email_code and
    # captcha; value_hash proves what was provided.
    """
    CREATE TABLE IF NOT EXISTS pending_inputs (
        id             TEXT PRIMARY KEY,
        job_url        TEXT,
        job_id         TEXT,
        run_id         TEXT,
        company        TEXT,
        kind           TEXT NOT NULL,
        prompt         TEXT NOT NULL,
        question_key   TEXT,
        status         TEXT NOT NULL DEFAULT 'open',
        created_at     TEXT NOT NULL,
        expires_at     TEXT,
        notified_at    TEXT,
        resolved_at    TEXT,
        resolved_by    TEXT,
        resolved_value TEXT,
        value_hash     TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_pending_inputs_status ON pending_inputs(status, created_at)",
    # One row per apply attempt with its evidence (apply/evidence.py).
    """
    CREATE TABLE IF NOT EXISTS submissions (
        id                      INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id                  TEXT NOT NULL,
        job_url                 TEXT NOT NULL,
        job_id                  TEXT,
        company                 TEXT,
        title                   TEXT,
        dedupe_key              TEXT,
        ats                     TEXT,
        provider                TEXT,
        model                   TEXT,
        dry_run                 INTEGER NOT NULL DEFAULT 1,
        outcome                 TEXT,
        verification_confidence TEXT,
        verification_evidence   TEXT,
        fields_json             TEXT,
        needs_json              TEXT,
        screenshots_json        TEXT,
        transcript_path         TEXT,
        run_dir                 TEXT,
        steps                   INTEGER,
        input_tokens            INTEGER,
        output_tokens           INTEGER,
        cost_usd                REAL,
        error                   TEXT,
        started_at              TEXT NOT NULL,
        finished_at             TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_submissions_started ON submissions(started_at)",
    "CREATE INDEX IF NOT EXISTS idx_submissions_job ON submissions(job_url)",
    # Daily automatic picks with a veto window (apply/auto.py).
    """
    CREATE TABLE IF NOT EXISTS apply_picks (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        batch         TEXT NOT NULL,
        number        INTEGER NOT NULL,
        job_url       TEXT NOT NULL,
        job_id        TEXT,
        title         TEXT,
        company       TEXT,
        score         INTEGER,
        picked_at     TEXT NOT NULL,
        apply_after   TEXT NOT NULL,
        status        TEXT NOT NULL DEFAULT 'planned',
        vetoed_by     TEXT,
        vetoed_at     TEXT,
        outcome       TEXT,
        submission_id INTEGER,
        note          TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_apply_picks_status ON apply_picks(status, apply_after)",
    "CREATE INDEX IF NOT EXISTS idx_apply_picks_job ON apply_picks(job_url)",
)


def _migrate_v4_apply_evidence(conn: sqlite3.Connection) -> None:
    """pending_inputs (human-in-the-loop), submissions (apply evidence), apply_picks (veto window)."""
    for ddl in APPLY_DDL:
        conn.execute(ddl)


def _migrate_v5_connector_claims(conn: sqlite3.Connection) -> None:
    """submissions.client_id: which Claude connector client claimed / recorded an application."""
    _add_column(conn, "submissions", "client_id", "TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_submissions_job_outcome ON submissions(job_url, outcome)")


def _migrate_v6_pending_questions(conn: sqlite3.Connection) -> None:
    """pending_inputs.meta_json / asked_by: questions the person's Claude asks (connector ask_person)."""
    _add_column(conn, "pending_inputs", "meta_json", "TEXT")
    _add_column(conn, "pending_inputs", "asked_by", "TEXT")


def _migrate_v7_prepare_auto_started(conn: sqlite3.Connection) -> None:
    """jobs.prepare_auto_started_at: drawer auto-Prepare once per job per UTC day."""
    _add_column(conn, "jobs", "prepare_auto_started_at", "TEXT")


def _migrate_v8_checkins_and_intros(conn: sqlite3.Connection) -> None:
    """Outcome check-ins (followups.py) and the warm intro "Messaged" tap (network/warm.py)."""
    for col in ("checkin_asked_at", "checkin_answered_at", "checkin_answer", "contact_messaged_at"):
        _add_column(conn, "jobs", col, _ALL_COLUMNS[col])


# (version, name, fn). Append only: never renumber, edit or remove a shipped step.
MIGRATIONS: list[tuple[int, str, object]] = [
    (1, "baseline", _migrate_v1_baseline),
    (2, "brief_items", _migrate_v2_brief_items),
    (3, "application_url_source", _migrate_v3_application_url_source),
    (4, "apply_evidence", _migrate_v4_apply_evidence),
    (5, "connector_claims", _migrate_v5_connector_claims),
    (6, "pending_questions", _migrate_v6_pending_questions),
    (7, "prepare_auto_started", _migrate_v7_prepare_auto_started),
    (8, "checkins_and_intros", _migrate_v8_checkins_and_intros),
]
LATEST_SCHEMA_VERSION = MIGRATIONS[-1][0]


def get_schema_version(conn: sqlite3.Connection) -> int:
    """Last applied migration (0 for a new DB or one from before migrations)."""
    try:
        row = conn.execute(
            "SELECT value FROM schema_meta WHERE key = ?", (SCHEMA_VERSION_KEY,)
        ).fetchone()
    except sqlite3.OperationalError:  # no schema_meta table yet
        return 0
    try:
        return int(row[0]) if row else 0
    except (TypeError, ValueError):
        return 0


def run_migrations(conn: sqlite3.Connection | None = None) -> list[int]:
    """Apply every migration newer than the DB's schema_version. Returns the versions applied.

    Safe to call concurrently from several processes and repeatedly (a current
    DB costs one SELECT). A failing step rolls back and raises; earlier steps
    stay applied.
    """
    if conn is None:
        conn = get_connection()
    current = get_schema_version(conn)
    if current >= LATEST_SCHEMA_VERSION:
        if current > LATEST_SCHEMA_VERSION:
            log.warning("DB schema_version %d is newer than this code (%d)", current, LATEST_SCHEMA_VERSION)
        return []
    if conn.in_transaction:
        conn.commit()
    applied: list[int] = []
    for version, name, fn in MIGRATIONS:
        if version <= current:
            continue
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("CREATE TABLE IF NOT EXISTS schema_meta (key TEXT PRIMARY KEY, value TEXT)")
            current = get_schema_version(conn)  # another process may have migrated meanwhile
            if version <= current:
                conn.commit()
                continue
            fn(conn)
            conn.execute(
                "INSERT OR REPLACE INTO schema_meta (key, value) VALUES (?, ?)",
                (SCHEMA_VERSION_KEY, str(version)),
            )
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        current = version
        applied.append(version)
        log.debug("DB migration %d (%s) applied", version, name)
    return applied


_AUX_DDL = (
    # Every URL ever removed from jobs (pruned, deduped, resolved away). Discovery
    # never re-inserts these, so filtered jobs are not re-scored every day.
    """
    CREATE TABLE IF NOT EXISTS job_tombstones (
        url         TEXT PRIMARY KEY,
        title       TEXT,
        company     TEXT,
        location    TEXT,
        site        TEXT,
        fit_score   INTEGER,
        dedupe_key  TEXT,
        reason      TEXT,
        removed_at  TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_tombstones_dedupe ON job_tombstones(dedupe_key, removed_at)",
    """
    CREATE TRIGGER IF NOT EXISTS trg_jobs_block_tombstoned
    BEFORE INSERT ON jobs
    WHEN EXISTS (SELECT 1 FROM job_tombstones WHERE url = NEW.url)
    BEGIN
        SELECT RAISE(ABORT, 'job url is tombstoned');
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_jobs_tombstone_on_delete
    AFTER DELETE ON jobs
    BEGIN
        INSERT OR IGNORE INTO job_tombstones
            (url, title, company, location, site, fit_score, dedupe_key, reason, removed_at)
        VALUES (OLD.url, OLD.title, OLD.company, OLD.location, OLD.site, OLD.fit_score,
                OLD.dedupe_key, 'deleted', strftime('%Y-%m-%dT%H:%M:%fZ', 'now'));
    END
    """,
    # Human relevance labels: append-only history. jobs.user_fit_score mirrors the
    # latest label; this table keeps every rescore plus a snapshot of the job so
    # labels survive pruning and can drive few-shot scoring and offline evals.
    """
    CREATE TABLE IF NOT EXISTS score_labels (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        job_url         TEXT NOT NULL,
        job_id          TEXT,
        label_score     INTEGER NOT NULL,
        verdict         TEXT,
        reasons         TEXT,
        rationale       TEXT,
        source          TEXT NOT NULL,
        actor           TEXT,
        model_score     INTEGER,
        title           TEXT,
        company         TEXT,
        location        TEXT,
        description     TEXT,
        created_at      TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_score_labels_job ON score_labels(job_url, created_at)",
    # Every machine score ever produced (live runs, rescoring, evals).
    """
    CREATE TABLE IF NOT EXISTS score_history (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        job_url         TEXT NOT NULL,
        score           INTEGER NOT NULL,
        confidence      REAL,
        gates           TEXT,
        reasoning       TEXT,
        model           TEXT,
        prompt_version  TEXT,
        tier            TEXT,
        run_kind        TEXT,
        run_id          TEXT,
        created_at      TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_score_history_job ON score_history(job_url, created_at)",
    # LLM spend ledger (tokens per call, grouped by run / purpose).
    """
    CREATE TABLE IF NOT EXISTS llm_usage (
        id                INTEGER PRIMARY KEY AUTOINCREMENT,
        at                TEXT NOT NULL,
        run_id            TEXT,
        purpose           TEXT,
        provider          TEXT,
        model             TEXT,
        prompt_tokens     INTEGER,
        completion_tokens INTEGER,
        cached_tokens     INTEGER,
        cost_usd          REAL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_llm_usage_at ON llm_usage(at)",
    "CREATE TABLE IF NOT EXISTS schema_meta (key TEXT PRIMARY KEY, value TEXT)",
    "CREATE INDEX IF NOT EXISTS idx_jobs_job_id ON jobs(job_id)",
    "CREATE INDEX IF NOT EXISTS idx_jobs_dedupe ON jobs(dedupe_key)",
    "CREATE INDEX IF NOT EXISTS idx_jobs_fit_score ON jobs(fit_score)",
    "CREATE INDEX IF NOT EXISTS idx_jobs_funnel ON jobs(funnel_stage)",
    "CREATE INDEX IF NOT EXISTS idx_jobs_discovered ON jobs(discovered_at)",
)


def ensure_aux_schema(conn: sqlite3.Connection | None = None) -> None:
    """Create side tables, indexes and triggers (idempotent)."""
    if conn is None:
        conn = get_connection()
    for ddl in _AUX_DDL:
        conn.execute(ddl)
    conn.commit()
    _run_once(conn, "seed_tombstones_from_history_v1", _seed_tombstones_from_history)
    _run_once(conn, "import_user_scores_v1", _import_user_scores)


def _import_user_scores(conn: sqlite3.Connection) -> None:
    from jobwright.labels import import_existing_user_scores

    import_existing_user_scores(conn)


def _once(conn: sqlite3.Connection, key: str, fn) -> None:
    """Run fn once per DB, recorded under schema_meta[key]; does not commit."""
    if conn.execute("SELECT 1 FROM schema_meta WHERE key = ?", (key,)).fetchone():
        return
    fn(conn)
    conn.execute(
        "INSERT OR REPLACE INTO schema_meta (key, value) VALUES (?, ?)",
        (key, datetime.now(timezone.utc).isoformat()),
    )


def _run_once(conn: sqlite3.Connection, key: str, fn) -> None:
    _once(conn, key, fn)
    conn.commit()


def _seed_tombstones_from_history(conn: sqlite3.Connection) -> None:
    """URLs pruned before tombstones existed only survive in stage_history."""
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "INSERT OR IGNORE INTO job_tombstones (url, reason, removed_at) "
        "SELECT DISTINCT h.job_url, 'historical_prune', ? FROM stage_history h "
        "WHERE NOT EXISTS (SELECT 1 FROM jobs j WHERE j.url = h.job_url)",
        (now,),
    )


def backfill_job_ids(conn: sqlite3.Connection | None = None) -> int:
    """Store job_id for rows that lack it (deep links use an indexed lookup)."""
    if conn is None:
        conn = get_connection()
    rows = conn.execute("SELECT url FROM jobs WHERE job_id IS NULL").fetchall()
    if not rows:
        return 0
    conn.executemany(
        "UPDATE jobs SET job_id = ? WHERE url = ?",
        [(job_id_for_url(r[0]), r[0]) for r in rows if r[0]],
    )
    conn.commit()
    return len(rows)


def tombstone_jobs(
    conn: sqlite3.Connection,
    items: list[tuple[str, str]],
    *,
    commit: bool = True,
) -> int:
    """Remove jobs by url, recording (url, reason) so they are never re-discovered."""
    if not items:
        return 0
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(_AUX_DDL[0])
    have = {r[1] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
    fields = ("url", "title", "company", "location", "site", "fit_score", "dedupe_key")
    select = ", ".join(f if f in have else "NULL" for f in fields)
    removed = 0
    for url, reason in items:
        row = conn.execute(f"SELECT {select} FROM jobs WHERE url = ?", (url,)).fetchone()
        if row is None:
            continue
        conn.execute(
            "INSERT OR REPLACE INTO job_tombstones "
            "(url, title, company, location, site, fit_score, dedupe_key, reason, removed_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (*tuple(row), reason, now),
        )
        conn.execute("DELETE FROM jobs WHERE url = ?", (url,))
        removed += 1
    if commit:
        conn.commit()
    return removed


def untombstone(conn: sqlite3.Connection, url: str) -> None:
    """Allow a previously removed url back in (e.g. the user adds it manually)."""
    conn.execute("DELETE FROM job_tombstones WHERE url = ?", (url,))


def is_tombstoned(conn: sqlite3.Connection, url: str) -> bool:
    return conn.execute("SELECT 1 FROM job_tombstones WHERE url = ?", (url,)).fetchone() is not None


# Complete column registry: column_name -> SQL type with optional default.
# New databases get every column here from migration 1's CREATE TABLE. A column
# added later must ALSO get a numbered migration (``_add_column``) so databases
# already past migration 1 receive it; tests/test_migrations.py fails otherwise.
_ALL_COLUMNS: dict[str, str] = {
    # Discovery
    "url": "TEXT PRIMARY KEY",
    "title": "TEXT",
    "salary": "TEXT",
    "description": "TEXT",
    "location": "TEXT",
    "site": "TEXT",
    "company": "TEXT",
    "strategy": "TEXT",
    "discovered_at": "TEXT",
    # Enrichment
    "full_description": "TEXT",
    "application_url": "TEXT",
    # enrichment.apply_url: how application_url was found (detail_page, linkedin_offsite,
    # redirect, ats_board, ...), its ATS family (apply.ats.detect.ats_family), last attempt
    "application_url_source": "TEXT",
    "application_ats": "TEXT",
    "application_url_checked_at": "TEXT",
    "detail_scraped_at": "TEXT",
    "detail_error": "TEXT",
    "sponsorship_status": "TEXT",
    # Scoring
    "fit_score": "INTEGER",
    "score_reasoning": "TEXT",
    "scored_at": "TEXT",
    "user_fit_score": "INTEGER",
    "user_score_rationale": "TEXT",
    "user_score_at": "TEXT",
    "portfolio_project_ids": "TEXT",
    # Jev fast-path hybrid (TypeSafe scoring; optional shadow/hybrid routing)
    "jev_score": "REAL",
    "jev_confidence": "REAL",
    "jev_routed": "TEXT",
    # Tailoring
    "tailored_resume_path": "TEXT",
    "tailored_resume_docx_path": "TEXT",
    "tailored_at": "TEXT",
    "tailor_attempts": "INTEGER DEFAULT 0",
    # Cover letter
    "cover_letter_path": "TEXT",
    "cover_letter_docx_path": "TEXT",
    "cover_letter_at": "TEXT",
    "cover_attempts": "INTEGER DEFAULT 0",
    # Application
    "applied_at": "TEXT",
    "apply_status": "TEXT",
    "apply_error": "TEXT",
    "apply_attempts": "INTEGER DEFAULT 0",
    "agent_id": "TEXT",
    "last_attempted_at": "TEXT",
    "apply_duration_ms": "INTEGER",
    "apply_task_id": "TEXT",
    "verification_confidence": "TEXT",
    # Kanban board
    "funnel_stage": "TEXT DEFAULT 'backlog'",
    "outcome": "TEXT",
    "source": "TEXT DEFAULT 'discovered'",
    "applied_manually": "INTEGER DEFAULT 0",
    # Apply stamps set aside when a human moves a job out of Applied, so moving
    # it straight back (Undo, drag back) restores the original date and flag.
    "undone_applied_at": "TEXT",
    "undone_applied_manually": "INTEGER",
    "notes": "TEXT",
    "follow_up_at": "TEXT",
    "followed_up_at": "TEXT",
    "first_response_at": "TEXT",
    # Outcome check-in (followups.py): last time WhatsApp asked "Heard back?", the
    # last answer and when (interview / rejected / nothing_yet / no_response)
    "checkin_asked_at": "TEXT",
    "checkin_answered_at": "TEXT",
    "checkin_answer": "TEXT",
    # Warm intro: when the person tapped "Messaged" for this job's contact
    "contact_messaged_at": "TEXT",
    "board_updated_by": "TEXT",
    "board_updated_at": "TEXT",
    # Human card order within a lane (0 = top). NULL = not placed by hand: those
    # cards sit above placed ones in the default order. Cleared on lane change.
    "board_position": "INTEGER",
    # WhatsApp daily notify
    "whatsapp_notified_at": "TEXT",
    # Drawer auto-Prepare claim (once per job per UTC day; see materials tailor auto=true)
    "prepare_auto_started_at": "TEXT",
    # Identity / dedupe (indexed; see backfill_job_ids and discovery.dedupe)
    "job_id": "TEXT",
    "dedupe_key": "TEXT",
    # Structured scoring output (gates JSON, 0-1 confidence, scoring tier)
    "score_confidence": "REAL",
    "score_gates": "TEXT",
    "score_tier": "TEXT",
    "score_model": "TEXT",
    # Close reason captured from the board (why the human rejected / closed)
    "close_reason": "TEXT",
    # job_id of the card this one was closed as a duplicate of (discovery.dedupe)
    "duplicate_of": "TEXT",
    # Posting date from the board (YYYY-MM-DD) when it gives one; shown in the WhatsApp list
    "date_posted": "TEXT",
}

# Canonical Kanban lanes (single shared axis).
FUNNEL_STAGES = (
    "backlog",
    "prepare",
    "applied",
    "in_progress",
    "offer",
    "closed",
)
AGENT_MAX_STAGE = "prepare"
HUMAN_HELD_STAGES = ("applied", "in_progress", "offer", "closed")
CLOSED_OUTCOMES = (
    "not_interested",
    "accepted",
    "rejected",
    "withdrawn",
    "ghosted",
    "cancelled",
    "duplicate",
    "expired",  # untouched in Backlog past discovery.expiry.EXPIRE_DAYS (system close, restorable)
)

# Skip agent pipeline work on human-held cards and post-handoff stages.
# Also excludes manual source from digest/auto-apply (added separately where needed).
ANTI_CLOBBER_SQL = (
    " AND (board_updated_by IS NULL OR board_updated_by != 'human')"
    " AND COALESCE(funnel_stage, 'backlog') NOT IN "
    "('applied', 'in_progress', 'offer', 'closed')"
)
MANUAL_SOURCE_EXCLUSION_SQL = " AND COALESCE(source, 'discovered') != 'manual'"


def backfill_funnel_stages(conn: sqlite3.Connection | None = None) -> int:
    """One-time backfill of funnel_stage + seed stage_history for existing rows.

    Idempotent: only updates rows where funnel_stage is NULL (pre-migration) or
    seeds history when a job has no stage_history rows yet after a stage was set
    by DEFAULT without history.

    Returns:
        Number of jobs whose funnel_stage was set by this backfill.
    """
    if conn is None:
        conn = get_connection()

    # Rows that still have NULL funnel_stage (column added without default applied)
    # or that need inferred stage from pipeline timestamps.
    updated = conn.execute("""
        UPDATE jobs SET funnel_stage = CASE
            WHEN applied_at IS NOT NULL THEN 'applied'
            WHEN tailored_resume_path IS NOT NULL THEN 'prepare'
            ELSE 'backlog'
        END
        WHERE funnel_stage IS NULL
           OR (
                funnel_stage = 'backlog'
                AND board_updated_at IS NULL
                AND (
                    applied_at IS NOT NULL
                    OR tailored_resume_path IS NOT NULL
                )
           )
    """).rowcount

    # Seed one history row per job that has none yet.
    conn.execute("""
        INSERT INTO stage_history (job_url, from_stage, to_stage, actor, at, note)
        SELECT
            j.url,
            NULL,
            COALESCE(j.funnel_stage, 'backlog'),
            'system',
            COALESCE(
                j.applied_at, j.tailored_at, j.scored_at, j.discovered_at,
                datetime('now')
            ),
            'backfill'
        FROM jobs j
        WHERE NOT EXISTS (
            SELECT 1 FROM stage_history h WHERE h.job_url = j.url
        )
    """)
    conn.commit()
    return max(updated, 0)


def advance_funnel(
    url: str,
    to_stage: str,
    actor: str,
    note: str | None = None,
    *,
    conn: sqlite3.Connection | None = None,
    applied_manually: bool | None = None,
    outcome: str | None = None,
) -> str | None:
    """Atomically move a job's funnel_stage and append stage_history.

    This is the only supported way to change funnel_stage. Agent callers must
    not advance past AGENT_MAX_STAGE ('prepare'). Human/system may move freely.

    Args:
        url: Job primary key.
        to_stage: Target lane in FUNNEL_STAGES.
        actor: 'agent', 'human', or 'system'.
        note: Optional freeform note for history.
        conn: Optional open connection (uses get_connection if None).
        applied_manually: If set, updates the applied_manually flag.
        outcome: If set (typically on closed), stores outcome enum.

    Returns:
        Previous funnel_stage, or None if the job was not found / no-op same stage.

    Raises:
        ValueError: Invalid stage or agent attempting to cross the handoff.
    """
    if to_stage not in FUNNEL_STAGES:
        raise ValueError(f"Invalid funnel_stage: {to_stage!r}")
    if actor == "agent" and to_stage not in ("backlog", "prepare"):
        raise ValueError(
            f"Agent cannot advance past '{AGENT_MAX_STAGE}' (tried {to_stage!r})"
        )
    if outcome is not None and outcome not in CLOSED_OUTCOMES:
        raise ValueError(f"Invalid outcome: {outcome!r}")

    owns_conn = conn is None
    if owns_conn:
        conn = get_connection()

    row = conn.execute(
        "SELECT funnel_stage FROM jobs WHERE url = ?", (url,)
    ).fetchone()
    if row is None:
        return None

    from_stage = row["funnel_stage"] if row["funnel_stage"] is not None else "backlog"
    if from_stage == to_stage and applied_manually is None and outcome is None:
        return from_stage

    now = datetime.now(timezone.utc).isoformat()
    sets = [
        "funnel_stage = ?",
        "board_updated_by = ?",
        "board_updated_at = ?",
    ]
    params: list = [to_stage, actor, now]
    if from_stage != to_stage:
        # A hand-placed position only means something inside its old lane.
        sets.append("board_position = NULL")
    if applied_manually is not None:
        sets.append("applied_manually = ?")
        params.append(1 if applied_manually else 0)
    if outcome is not None:
        sets.append("outcome = ?")
        params.append(outcome)
    elif to_stage != "closed":
        # Clear stale outcome when moving out of Closed.
        sets.append("outcome = NULL")
    if from_stage == "closed" and to_stage != "closed":
        # ...and the close reason, so a later close without reasons isn't stale.
        sets.append("close_reason = NULL")

    params.append(url)
    conn.execute(
        f"UPDATE jobs SET {', '.join(sets)} WHERE url = ?",
        params,
    )
    if from_stage != to_stage:
        conn.execute(
            "INSERT INTO stage_history (job_url, from_stage, to_stage, actor, at, note) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (url, from_stage, to_stage, actor, now, note),
        )
    if owns_conn:
        conn.commit()
    return from_stage


def maybe_agent_advance_to_prepare(url: str, *, conn: sqlite3.Connection | None = None) -> bool:
    """Advance to prepare when materials are ready, if the agent still owns the card.

    Caps at prepare. Skips human-held cards and post-handoff stages.
    Returns True if a transition was made.
    """
    owns_conn = conn is None
    if owns_conn:
        conn = get_connection()

    row = conn.execute(
        "SELECT funnel_stage, board_updated_by, tailored_resume_path, cover_letter_path "
        "FROM jobs WHERE url = ?",
        (url,),
    ).fetchone()
    if row is None:
        return False

    stage = row["funnel_stage"] or "backlog"
    if row["board_updated_by"] == "human":
        return False
    if stage in HUMAN_HELD_STAGES:
        return False
    if stage == "prepare":
        return False
    if not row["tailored_resume_path"]:
        return False
    # Prefer cover letter ready, but allow prepare once tailored (cover may lag).
    advance_funnel(url, "prepare", "agent", note="materials ready", conn=conn)
    if owns_conn:
        conn.commit()
    return True


def insert_manual_job(
    url: str,
    *,
    title: str | None = None,
    company: str | None = None,
    location: str | None = None,
    description: str | None = None,
    application_url: str | None = None,
    funnel_stage: str = "backlog",
    notes: str | None = None,
    conn: sqlite3.Connection | None = None,
) -> dict:
    """Insert a human-added job with manual source sentinels.

    Isolated from digest and auto-apply via source='manual'.

    Raises:
        ValueError: Missing url, invalid stage, or duplicate url.
    """
    if not url:
        raise ValueError("url is required")
    if funnel_stage not in FUNNEL_STAGES:
        raise ValueError(f"Invalid funnel_stage: {funnel_stage!r}")

    owns_conn = conn is None
    if owns_conn:
        conn = get_connection()

    now = datetime.now(timezone.utc).isoformat()
    full_description = description
    from jobwright.enrichment.sponsorship import classify_sponsorship

    sponsorship_status = classify_sponsorship(full_description)
    applied_at = now if funnel_stage == "applied" else None
    applied_manually = 1 if funnel_stage == "applied" else 0
    apply_status = "applied" if funnel_stage == "applied" else None
    untombstone(conn, url)
    try:
        conn.execute(
            """
            INSERT INTO jobs (
                url, title, company, location, description, application_url,
                site, strategy, source, discovered_at, funnel_stage,
                board_updated_by, board_updated_at, notes, full_description,
                sponsorship_status, job_id, applied_at, applied_manually,
                apply_status
            ) VALUES (?, ?, ?, ?, ?, ?, 'manual', 'manual', 'manual', ?, ?, 'human', ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                url,
                title,
                company,
                location,
                description,
                application_url or url,
                now,
                funnel_stage,
                now,
                notes,
                description,
                sponsorship_status,
                job_id_for_url(url),
                applied_at,
                applied_manually,
                apply_status,
            ),
        )
        conn.execute(
            "INSERT INTO stage_history (job_url, from_stage, to_stage, actor, at, note) "
            "VALUES (?, NULL, ?, 'human', ?, ?)",
            (url, funnel_stage, now, "manual add"),
        )
    except sqlite3.IntegrityError as exc:
        # untombstone() already opened a write transaction: release it, or this
        # thread's cached connection keeps the DB write lock.
        if owns_conn:
            conn.rollback()
        raise ValueError(f"Job already exists: {url}") from exc
    except BaseException:
        if owns_conn:
            conn.rollback()
        raise
    if owns_conn:
        conn.commit()

    row = conn.execute("SELECT * FROM jobs WHERE url = ?", (url,)).fetchone()
    return dict(row) if row else {"url": url}


def ensure_columns(conn: sqlite3.Connection | None = None) -> list[str]:
    """Add any missing columns to the jobs table (forward migration).

    Reads the current table schema via PRAGMA table_info and compares against
    the full column registry. Any missing columns are added with ALTER TABLE.

    This makes it safe to upgrade the database from any previous version --
    columns are only added, never removed or renamed.

    Args:
        conn: Database connection. Uses get_connection() if None.

    Returns:
        List of column names that were added (empty if schema was already current).
    """
    if conn is None:
        conn = get_connection()
    added = _add_missing_columns(conn)
    if added:
        conn.commit()
    return added


def _add_missing_columns(conn: sqlite3.Connection) -> list[str]:
    """ensure_columns without the commit (used inside migration transactions)."""
    existing = {row[1] for row in conn.execute("PRAGMA table_info(jobs)").fetchall()}
    added = []

    for col, dtype in _ALL_COLUMNS.items():
        if col not in existing:
            # PRIMARY KEY columns can't be added via ALTER TABLE, but url
            # is always created with the table itself so this is safe
            if "PRIMARY KEY" in dtype:
                continue
            conn.execute(f"ALTER TABLE jobs ADD COLUMN {col} {dtype}")
            added.append(col)
    return added


def backfill_sponsorship_status(conn: sqlite3.Connection | None = None) -> int:
    """Populate sponsorship_status for rows missing a stored value."""
    from jobwright.enrichment.sponsorship import backfill_sponsorship_status as _backfill

    if conn is None:
        conn = get_connection()
    return _backfill(conn)


def get_stats(conn: sqlite3.Connection | None = None) -> dict:
    """Return job counts by pipeline stage.

    Provides a snapshot of how many jobs are at each stage, useful for
    dashboard display and pipeline progress tracking.

    Args:
        conn: Database connection. Uses get_connection() if None.

    Returns:
        Dictionary with keys:
            total, by_site, pending_detail, with_description,
            scored, unscored, tailored, untailored_eligible,
            with_cover_letter, applied, score_distribution
    """
    if conn is None:
        conn = get_connection()

    stats: dict = {}

    # Total jobs
    stats["total"] = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]

    # By site breakdown
    rows = conn.execute(
        "SELECT site, COUNT(*) as cnt FROM jobs GROUP BY site ORDER BY cnt DESC"
    ).fetchall()
    stats["by_site"] = [(row[0], row[1]) for row in rows]

    # Enrichment stage
    stats["pending_detail"] = conn.execute(
        "SELECT COUNT(*) FROM jobs WHERE detail_scraped_at IS NULL"
    ).fetchone()[0]

    stats["with_description"] = conn.execute(
        "SELECT COUNT(*) FROM jobs WHERE full_description IS NOT NULL"
    ).fetchone()[0]

    stats["detail_errors"] = conn.execute(
        "SELECT COUNT(*) FROM jobs WHERE detail_error IS NOT NULL"
    ).fetchone()[0]

    # Scoring stage
    stats["scored"] = conn.execute(
        "SELECT COUNT(*) FROM jobs WHERE fit_score IS NOT NULL"
    ).fetchone()[0]

    stats["unscored"] = conn.execute(
        "SELECT COUNT(*) FROM jobs "
        "WHERE full_description IS NOT NULL AND fit_score IS NULL"
    ).fetchone()[0]

    # Score distribution
    dist_rows = conn.execute(
        "SELECT fit_score, COUNT(*) as cnt FROM jobs "
        "WHERE fit_score IS NOT NULL "
        "GROUP BY fit_score ORDER BY fit_score DESC"
    ).fetchall()
    stats["score_distribution"] = [(row[0], row[1]) for row in dist_rows]

    # Tailoring stage
    stats["tailored"] = conn.execute(
        "SELECT COUNT(*) FROM jobs WHERE tailored_resume_path IS NOT NULL"
    ).fetchone()[0]

    stats["untailored_eligible"] = conn.execute(
        "SELECT COUNT(*) FROM jobs "
        "WHERE fit_score >= 7 AND full_description IS NOT NULL "
        "AND tailored_resume_path IS NULL"
    ).fetchone()[0]

    stats["tailor_exhausted"] = conn.execute(
        "SELECT COUNT(*) FROM jobs "
        "WHERE COALESCE(tailor_attempts, 0) >= 5 "
        "AND tailored_resume_path IS NULL"
    ).fetchone()[0]

    # Cover letter stage
    stats["with_cover_letter"] = conn.execute(
        "SELECT COUNT(*) FROM jobs WHERE cover_letter_path IS NOT NULL"
    ).fetchone()[0]

    stats["cover_exhausted"] = conn.execute(
        "SELECT COUNT(*) FROM jobs "
        "WHERE COALESCE(cover_attempts, 0) >= 5 "
        "AND (cover_letter_path IS NULL OR cover_letter_path = '')"
    ).fetchone()[0]

    # Application stage
    stats["applied"] = conn.execute(
        "SELECT COUNT(*) FROM jobs WHERE applied_at IS NOT NULL"
    ).fetchone()[0]

    stats["apply_errors"] = conn.execute(
        "SELECT COUNT(*) FROM jobs WHERE apply_error IS NOT NULL"
    ).fetchone()[0]

    stats["ready_to_apply"] = conn.execute(
        "SELECT COUNT(*) FROM jobs "
        "WHERE tailored_resume_path IS NOT NULL "
        "AND applied_at IS NULL "
        "AND application_url IS NOT NULL"
    ).fetchone()[0]

    stats["with_portfolio"] = conn.execute(
        "SELECT COUNT(*) FROM jobs WHERE portfolio_project_ids IS NOT NULL"
    ).fetchone()[0]

    return stats


def store_jobs(conn: sqlite3.Connection, jobs: list[dict],
               site: str, strategy: str) -> tuple[int, int]:
    """Store discovered jobs, skipping duplicates by URL.

    Args:
        conn: Database connection.
        jobs: List of job dicts with keys: url, title, salary, description, location.
        site: Source site name (e.g. "RemoteOK", "Dice").
        strategy: Extraction strategy used (e.g. "json_ld", "api_response", "css_selectors").

    Returns:
        Tuple of (new_count, duplicate_count).
    """
    now = datetime.now(timezone.utc).isoformat()
    new = 0
    existing = 0

    for job in jobs:
        url = job.get("url")
        if not url:
            continue
        try:
            conn.execute(
                "INSERT INTO jobs (url, title, salary, description, location, site, strategy, "
                "discovered_at, source, funnel_stage) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'discovered', 'backlog')",
                (url, job.get("title"), job.get("salary"), job.get("description"),
                 job.get("location"), site, strategy, now),
            )
            new += 1
        except sqlite3.IntegrityError:
            existing += 1

    conn.commit()
    return new, existing


def get_jobs_by_stage(conn: sqlite3.Connection | None = None,
                      stage: str = "discovered",
                      min_score: int | None = None,
                      limit: int = 100) -> list[dict]:
    """Fetch jobs filtered by pipeline stage.

    Args:
        conn: Database connection. Uses get_connection() if None.
        stage: One of "discovered", "enriched", "scored", "tailored", "applied".
        min_score: Minimum fit_score filter (only relevant for scored+ stages).
        limit: Maximum number of rows to return.

    Returns:
        List of job dicts.
    """
    if conn is None:
        conn = get_connection()

    conditions = {
        "discovered": "1=1",
        "pending_detail": f"detail_scraped_at IS NULL{ANTI_CLOBBER_SQL}",
        "enriched": "full_description IS NOT NULL",
        "pending_score": (
            f"full_description IS NOT NULL AND fit_score IS NULL{ANTI_CLOBBER_SQL}"
        ),
        "scored": "fit_score IS NOT NULL",
        "pending_tailor": (
            "fit_score >= ? AND full_description IS NOT NULL "
            "AND tailored_resume_path IS NULL AND COALESCE(tailor_attempts, 0) < 5 "
            f"{ANTI_CLOBBER_SQL}"
        ),
        "tailored": "tailored_resume_path IS NOT NULL",
        "pending_apply": (
            "tailored_resume_path IS NOT NULL AND applied_at IS NULL "
            "AND application_url IS NOT NULL"
            f"{ANTI_CLOBBER_SQL}{MANUAL_SOURCE_EXCLUSION_SQL}"
        ),
        "applied": "applied_at IS NOT NULL",
    }

    where = conditions.get(stage, "1=1")
    params: list = []

    if "?" in where and min_score is not None:
        params.append(min_score)
    elif "?" in where:
        params.append(7)  # default min_score

    if min_score is not None and "fit_score" not in where and stage in ("scored", "tailored", "applied"):
        where += " AND fit_score >= ?"
        params.append(min_score)

    query = f"SELECT * FROM jobs WHERE {where} ORDER BY fit_score DESC NULLS LAST, discovered_at DESC"
    if limit > 0:
        query += " LIMIT ?"
        params.append(limit)

    rows = conn.execute(query, params).fetchall()

    # Convert sqlite3.Row objects to dicts
    if rows:
        columns = rows[0].keys()
        return [dict(zip(columns, row)) for row in rows]
    return []


def job_id_for_url(url: str) -> str:
    """Deterministic short id for a job URL (12 hex chars, no storage needed)."""
    return hashlib.blake2b(url.encode("utf-8"), digest_size=6).hexdigest()


def get_unnotified_prepare_jobs(conn: sqlite3.Connection | None = None) -> list[dict]:
    """Return prepare-stage jobs that have not been WhatsApp-notified yet.

    Ordered by effective fit score (user override preferred) descending.
    """
    if conn is None:
        conn = get_connection()

    rows = conn.execute(
        "SELECT * FROM jobs "
        "WHERE funnel_stage = 'prepare' AND whatsapp_notified_at IS NULL "
        "ORDER BY COALESCE(user_fit_score, fit_score) DESC NULLS LAST, discovered_at DESC"
    ).fetchall()

    out: list[dict] = []
    for row in rows:
        d = dict(row)
        effective = d.get("user_fit_score")
        if effective is None:
            effective = d.get("fit_score")
        out.append(
            {
                "url": d.get("url"),
                "title": d.get("title"),
                "company": d.get("company") or d.get("site"),
                "location": d.get("location"),
                "salary": d.get("salary"),
                "fit_score": int(effective) if effective is not None else None,
                "funnel_stage": d.get("funnel_stage") or "prepare",
                "date_posted": d.get("date_posted"),
                "discovered_at": d.get("discovered_at"),
            }
        )
    return out


def mark_whatsapp_notified(urls: list[str], conn: sqlite3.Connection | None = None) -> int:
    """Stamp whatsapp_notified_at for the given urls (only where currently NULL).

    Returns the number of rows updated (idempotent: re-marking returns 0).
    """
    if not urls:
        return 0

    owns_conn = conn is None
    if owns_conn:
        conn = get_connection()

    now = datetime.now(timezone.utc).isoformat()
    placeholders = ", ".join("?" for _ in urls)
    updated = conn.execute(
        f"UPDATE jobs SET whatsapp_notified_at = ? "
        f"WHERE url IN ({placeholders}) AND whatsapp_notified_at IS NULL",
        [now, *urls],
    ).rowcount
    if owns_conn:
        conn.commit()
    return max(updated, 0)


def claim_prepare_auto_start(url: str, conn: sqlite3.Connection | None = None) -> bool:
    """Stamp prepare_auto_started_at once per UTC day for this job.

    Returns True when this call claimed the day (caller may start auto-Prepare).
    False when already stamped today, so a refresh or StrictMode remount does not
    start a second LLM run.
    """
    owns_conn = conn is None
    if owns_conn:
        conn = get_connection()
    assert conn is not None

    now = datetime.now(timezone.utc)
    stamp = now.isoformat()
    today = now.date().isoformat()  # YYYY-MM-DD
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute(
            "SELECT prepare_auto_started_at FROM jobs WHERE url = ?",
            (url,),
        ).fetchone()
        if row is None:
            conn.commit()
            return False
        prior = (row[0] or "")[:10]
        if prior == today:
            conn.commit()
            return False
        conn.execute(
            "UPDATE jobs SET prepare_auto_started_at = ? WHERE url = ?",
            (stamp, url),
        )
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise


def get_job_by_id(job_id: str, conn: sqlite3.Connection | None = None) -> dict | None:
    """Return the full job row whose url hashes to job_id, or None."""
    if conn is None:
        conn = get_connection()

    row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
    if row is not None:
        return dict(row)
    # Rows inserted since the last backfill: hash on the fly and store.
    if backfill_job_ids(conn):
        row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        if row is not None:
            return dict(row)
    return None
