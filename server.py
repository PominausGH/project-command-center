"""Flask API server for Project Command Center."""

import os
from flask import Flask, request, jsonify, send_file
import database as db
import scanner

app = Flask(__name__)
BASE_DIR = os.path.dirname(os.path.abspath(__file__))


@app.route('/')
def index():
    return send_file(os.path.join(BASE_DIR, 'index.html'))


# --- Projects ---

@app.route('/api/projects')
def list_projects():
    status = request.args.get('status')
    return jsonify(db.get_projects(status))


@app.route('/api/projects/<int:pid>')
def get_project(pid):
    project = db.get_project(pid)
    if not project:
        return jsonify({'error': 'Not found'}), 404
    project['tasks'] = db.get_tasks(project_id=pid)
    if project['path'] and os.path.isdir(project['path']):
        project['files'] = scanner.get_project_files(project['path'])
    else:
        project['files'] = []
    return jsonify(project)


@app.route('/api/projects/<int:pid>', methods=['PUT'])
def update_project(pid):
    data = request.get_json()
    db.update_project(pid, **data)
    return jsonify({'ok': True})


@app.route('/api/projects/<int:pid>/scan', methods=['POST'])
def scan_project(pid):
    result = scanner.scan_project(pid)
    return jsonify(result)


@app.route('/api/scan-all', methods=['POST'])
def scan_all():
    result = scanner.scan_all()
    return jsonify(result)


# --- Tasks ---

@app.route('/api/tasks')
def list_tasks():
    return jsonify(db.get_tasks(
        project_id=request.args.get('project_id', type=int),
        status=request.args.get('status'),
        priority=request.args.get('priority'),
        source=request.args.get('source'),
    ))


@app.route('/api/tasks', methods=['POST'])
def create_task():
    data = request.get_json()
    if not data or not data.get('title'):
        return jsonify({'error': 'title required'}), 400
    task_id = db.create_task(
        data.get('project_id'),
        data['title'],
        description=data.get('description', ''),
        priority=data.get('priority', 'medium'),
        source='manual',
        category=data.get('category', 'custom'),
    )
    return jsonify({'id': task_id}), 201


@app.route('/api/tasks/<int:tid>', methods=['PUT'])
def update_task(tid):
    data = request.get_json()
    allowed = {'title', 'description', 'priority', 'status', 'category'}
    updates = {k: v for k, v in data.items() if k in allowed}
    db.update_task(tid, **updates)
    return jsonify({'ok': True})


@app.route('/api/tasks/<int:tid>', methods=['DELETE'])
def delete_task(tid):
    db.delete_task(tid)
    return jsonify({'ok': True})


# --- Domains ---

@app.route('/api/domains')
def list_domains():
    return jsonify(db.get_domains())


@app.route('/api/domains', methods=['POST'])
def create_domain():
    data = request.get_json()
    if not data or not data.get('domain'):
        return jsonify({'error': 'domain required'}), 400
    did = db.upsert_domain(
        data['domain'],
        project_id=data.get('project_id'),
        ssl_status=data.get('ssl_status', 'unknown'),
        notes=data.get('notes', ''),
    )
    return jsonify({'id': did}), 201


# --- Pomodoro ---

@app.route('/api/pomodoro', methods=['POST'])
def pomodoro_action():
    data = request.get_json()
    action = data.get('action', 'start')
    if action == 'start':
        sid = db.start_pomodoro(
            project_id=data.get('project_id'),
            task_id=data.get('task_id'),
            duration=data.get('duration', 25),
        )
        return jsonify({'id': sid}), 201
    elif action == 'complete':
        db.complete_pomodoro(data['id'])
        return jsonify({'ok': True})
    return jsonify({'error': 'invalid action'}), 400


@app.route('/api/pomodoro')
def list_pomodoros():
    return jsonify(db.get_pomodoro_sessions(
        project_id=request.args.get('project_id', type=int),
        limit=request.args.get('limit', 50, type=int),
    ))


# --- Stats ---

@app.route('/api/stats')
def stats():
    return jsonify(db.get_stats())


if __name__ == '__main__':
    db.init_db()
    # Run initial scan if DB is empty
    if not db.get_projects():
        print("First run - scanning all projects...")
        result = scanner.scan_all()
        print(f"Found {result['discovered']} projects")
    print("Starting Project Command Center on http://localhost:5555")
    app.run(host='0.0.0.0', port=5555, debug=True)
