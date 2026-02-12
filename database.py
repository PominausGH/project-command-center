"""SQLite database layer for Project Command Center."""

import sqlite3
import json
import os
from datetime import datetime
from contextlib import contextmanager

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "command-center.db")


@contextmanager
def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db():
    with get_db() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS projects (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                description TEXT DEFAULT '',
                path TEXT UNIQUE,
                vps_path TEXT,
                tech_stack TEXT DEFAULT '[]',
                domains TEXT DEFAULT '[]',
                category TEXT DEFAULT 'other',
                status TEXT DEFAULT 'active',
                last_scanned TEXT
            );

            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE,
                title TEXT NOT NULL,
                description TEXT DEFAULT '',
                priority TEXT DEFAULT 'medium' CHECK(priority IN ('high','medium','low')),
                status TEXT DEFAULT 'pending' CHECK(status IN ('pending','in_progress','done')),
                source TEXT DEFAULT 'manual' CHECK(source IN ('auto-scan','manual')),
                category TEXT DEFAULT 'custom',
                file_path TEXT,
                line_number INTEGER,
                created_at TEXT DEFAULT (datetime('now')),
                completed_at TEXT
            );

            CREATE TABLE IF NOT EXISTS pomodoro_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
                task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
                started_at TEXT DEFAULT (datetime('now')),
                duration_minutes INTEGER DEFAULT 25,
                completed INTEGER DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS domains (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
                domain TEXT NOT NULL,
                ssl_status TEXT DEFAULT 'unknown',
                notes TEXT DEFAULT ''
            );

            CREATE INDEX IF NOT EXISTS idx_tasks_project ON tasks(project_id);
            CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
            CREATE INDEX IF NOT EXISTS idx_domains_project ON domains(project_id);
        """)


def row_to_dict(row):
    if row is None:
        return None
    d = dict(row)
    for key in ('tech_stack', 'domains'):
        if key in d and isinstance(d[key], str):
            try:
                d[key] = json.loads(d[key])
            except (json.JSONDecodeError, TypeError):
                d[key] = []
    return d


# --- Projects ---

def get_projects(status=None):
    with get_db() as db:
        query = """
            SELECT p.*,
                   COUNT(CASE WHEN t.status='pending' THEN 1 END) as pending_tasks,
                   COUNT(CASE WHEN t.status='in_progress' THEN 1 END) as active_tasks,
                   COUNT(CASE WHEN t.status='done' THEN 1 END) as done_tasks
            FROM projects p
            LEFT JOIN tasks t ON t.project_id = p.id
        """
        params = []
        if status:
            query += " WHERE p.status = ?"
            params.append(status)
        query += " GROUP BY p.id ORDER BY p.name"
        rows = db.execute(query, params).fetchall()
        return [row_to_dict(r) for r in rows]


def get_project(project_id):
    with get_db() as db:
        row = db.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        return row_to_dict(row)


def upsert_project(name, path, **kwargs):
    with get_db() as db:
        existing = db.execute("SELECT id FROM projects WHERE path = ?", (path,)).fetchone()
        if existing:
            sets = []
            params = []
            for k, v in kwargs.items():
                if k in ('tech_stack', 'domains') and isinstance(v, (list, dict)):
                    v = json.dumps(v)
                sets.append(f"{k} = ?")
                params.append(v)
            if sets:
                params.append(existing['id'])
                db.execute(f"UPDATE projects SET {', '.join(sets)} WHERE id = ?", params)
            return existing['id']
        else:
            tech_stack = json.dumps(kwargs.get('tech_stack', []))
            domains_list = json.dumps(kwargs.get('domains', []))
            cur = db.execute(
                """INSERT INTO projects (name, path, description, vps_path, tech_stack, domains, category, status)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (name, path,
                 kwargs.get('description', ''),
                 kwargs.get('vps_path', ''),
                 tech_stack, domains_list,
                 kwargs.get('category', 'other'),
                 kwargs.get('status', 'active'))
            )
            return cur.lastrowid


def update_project(project_id, **kwargs):
    with get_db() as db:
        sets = []
        params = []
        for k, v in kwargs.items():
            if k in ('tech_stack', 'domains') and isinstance(v, (list, dict)):
                v = json.dumps(v)
            sets.append(f"{k} = ?")
            params.append(v)
        if sets:
            params.append(project_id)
            db.execute(f"UPDATE projects SET {', '.join(sets)} WHERE id = ?", params)


# --- Tasks ---

def get_tasks(project_id=None, status=None, priority=None, source=None):
    with get_db() as db:
        query = "SELECT t.*, p.name as project_name FROM tasks t LEFT JOIN projects p ON t.project_id = p.id WHERE 1=1"
        params = []
        if project_id:
            query += " AND t.project_id = ?"
            params.append(project_id)
        if status:
            query += " AND t.status = ?"
            params.append(status)
        if priority:
            query += " AND t.priority = ?"
            params.append(priority)
        if source:
            query += " AND t.source = ?"
            params.append(source)
        query += " ORDER BY CASE t.priority WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END, t.created_at DESC"
        return [dict(r) for r in db.execute(query, params).fetchall()]


def create_task(project_id, title, **kwargs):
    with get_db() as db:
        cur = db.execute(
            """INSERT INTO tasks (project_id, title, description, priority, status, source, category, file_path, line_number)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (project_id, title,
             kwargs.get('description', ''),
             kwargs.get('priority', 'medium'),
             kwargs.get('status', 'pending'),
             kwargs.get('source', 'manual'),
             kwargs.get('category', 'custom'),
             kwargs.get('file_path', None),
             kwargs.get('line_number', None))
        )
        return cur.lastrowid


def update_task(task_id, **kwargs):
    with get_db() as db:
        sets = []
        params = []
        for k, v in kwargs.items():
            sets.append(f"{k} = ?")
            params.append(v)
        if 'status' in kwargs and kwargs['status'] == 'done':
            sets.append("completed_at = ?")
            params.append(datetime.now().isoformat())
        if sets:
            params.append(task_id)
            db.execute(f"UPDATE tasks SET {', '.join(sets)} WHERE id = ?", params)


def delete_task(task_id):
    with get_db() as db:
        db.execute("DELETE FROM tasks WHERE id = ?", (task_id,))


def clear_auto_tasks(project_id):
    """Remove auto-scanned tasks for a project before re-scanning."""
    with get_db() as db:
        db.execute("DELETE FROM tasks WHERE project_id = ? AND source = 'auto-scan'", (project_id,))


# --- Domains ---

def get_domains():
    with get_db() as db:
        return [dict(r) for r in db.execute(
            "SELECT d.*, p.name as project_name FROM domains d LEFT JOIN projects p ON d.project_id = p.id ORDER BY d.domain"
        ).fetchall()]


def upsert_domain(domain, project_id=None, ssl_status='unknown', notes=''):
    with get_db() as db:
        existing = db.execute("SELECT id FROM domains WHERE domain = ?", (domain,)).fetchone()
        if existing:
            db.execute("UPDATE domains SET project_id=?, ssl_status=?, notes=? WHERE id=?",
                        (project_id, ssl_status, notes, existing['id']))
            return existing['id']
        else:
            cur = db.execute("INSERT INTO domains (domain, project_id, ssl_status, notes) VALUES (?,?,?,?)",
                              (domain, project_id, ssl_status, notes))
            return cur.lastrowid


# --- Pomodoro ---

def start_pomodoro(project_id=None, task_id=None, duration=25):
    with get_db() as db:
        cur = db.execute(
            "INSERT INTO pomodoro_sessions (project_id, task_id, duration_minutes) VALUES (?,?,?)",
            (project_id, task_id, duration)
        )
        return cur.lastrowid


def complete_pomodoro(session_id):
    with get_db() as db:
        db.execute("UPDATE pomodoro_sessions SET completed = 1 WHERE id = ?", (session_id,))


def get_pomodoro_sessions(project_id=None, limit=50):
    with get_db() as db:
        query = "SELECT ps.*, p.name as project_name, t.title as task_title FROM pomodoro_sessions ps LEFT JOIN projects p ON ps.project_id = p.id LEFT JOIN tasks t ON ps.task_id = t.id"
        params = []
        if project_id:
            query += " WHERE ps.project_id = ?"
            params.append(project_id)
        query += " ORDER BY ps.started_at DESC LIMIT ?"
        params.append(limit)
        return [dict(r) for r in db.execute(query, params).fetchall()]


# --- Stats ---

def get_stats():
    with get_db() as db:
        projects = db.execute("SELECT COUNT(*) as c FROM projects").fetchone()['c']
        tasks_pending = db.execute("SELECT COUNT(*) as c FROM tasks WHERE status='pending'").fetchone()['c']
        tasks_active = db.execute("SELECT COUNT(*) as c FROM tasks WHERE status='in_progress'").fetchone()['c']
        tasks_done_today = db.execute(
            "SELECT COUNT(*) as c FROM tasks WHERE status='done' AND completed_at >= date('now')"
        ).fetchone()['c']
        tasks_done_total = db.execute("SELECT COUNT(*) as c FROM tasks WHERE status='done'").fetchone()['c']
        pomodoros_today = db.execute(
            "SELECT COUNT(*) as c FROM pomodoro_sessions WHERE completed=1 AND started_at >= date('now')"
        ).fetchone()['c']
        domains_count = db.execute("SELECT COUNT(*) as c FROM domains").fetchone()['c']
        return {
            'total_projects': projects,
            'pending_tasks': tasks_pending,
            'active_tasks': tasks_active,
            'done_today': tasks_done_today,
            'done_total': tasks_done_total,
            'pomodoros_today': pomodoros_today,
            'total_domains': domains_count,
        }
