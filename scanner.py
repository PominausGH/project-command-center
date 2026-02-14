"""Project scanner - discovers projects, greps TODOs, checks production readiness."""

import os
import re
import subprocess
import json
from datetime import datetime
import database as db

SCAN_DIRS = [
    os.path.expanduser("~/Documents/Projects"),
    os.path.expanduser("~/Documents/Python/Git"),
]

# File extensions to scan for TODOs
SOURCE_EXTS = {
    '.py', '.js', '.ts', '.tsx', '.jsx', '.html', '.css', '.scss',
    '.go', '.rs', '.rb', '.php', '.java', '.kt', '.swift', '.c', '.cpp', '.h',
    '.sh', '.bash', '.zsh', '.yaml', '.yml', '.toml', '.json', '.md',
    '.vue', '.svelte', '.dart', '.sql',
}

SKIP_DIRS = {
    'node_modules', '.git', '__pycache__', '.venv', 'venv', 'env',
    '.next', '.nuxt', 'dist', 'build', '.cache', 'coverage',
    '.tox', '.mypy_cache', '.pytest_cache', 'vendor', 'target',
    '.gradle', '.idea', '.vscode', 'eggs', '*.egg-info',
    # Third-party / vendored code
    'site-packages', 'lib', 'Lib', '.eggs', 'bower_components',
    'jspm_packages', '.pnpm', '.yarn', 'pkg', 'third_party',
    'external', 'deps', 'libraries',
}

TODO_PATTERN = re.compile(r'\b(TODO|FIXME|HACK|XXX)\b[:\s]*(.*)', re.IGNORECASE)

# Suffixes that indicate vendored/third-party directories
SKIP_SUFFIXES = ('.egg-info', '.dist-info')


def should_skip_dir(dirname):
    """Check if a directory should be skipped during scanning."""
    if dirname in SKIP_DIRS:
        return True
    return any(dirname.endswith(s) for s in SKIP_SUFFIXES)

# Secret patterns (simplified - catches obvious ones)
SECRET_PATTERNS = [
    re.compile(r'(?:api[_-]?key|apikey)\s*[=:]\s*["\'][a-zA-Z0-9]{16,}["\']', re.IGNORECASE),
    re.compile(r'(?:password|passwd|pwd)\s*[=:]\s*["\'][^"\']{8,}["\']', re.IGNORECASE),
    re.compile(r'(?:secret|token)\s*[=:]\s*["\'][a-zA-Z0-9]{16,}["\']', re.IGNORECASE),
    re.compile(r'sk-[a-zA-Z0-9]{20,}'),
    re.compile(r'ghp_[a-zA-Z0-9]{36}'),
]


# Umbrella directories whose children are each separate projects
EXPAND_DIRS = {'AndroidProjects', 'iOSProjects'}


def discover_projects():
    """Find all project directories across scan dirs.
    Umbrella dirs (AndroidProjects, iOSProjects) are expanded into individual sub-projects.
    """
    projects = []
    seen_paths = set()
    for scan_dir in SCAN_DIRS:
        if not os.path.isdir(scan_dir):
            continue
        for entry in sorted(os.listdir(scan_dir)):
            full_path = os.path.join(scan_dir, entry)
            if not os.path.isdir(full_path):
                continue
            if entry.startswith('.') or should_skip_dir(entry):
                continue
            # Expand umbrella directories into individual child projects
            if entry in EXPAND_DIRS:
                for child in sorted(os.listdir(full_path)):
                    child_path = os.path.join(full_path, child)
                    if not os.path.isdir(child_path) or child.startswith('.'):
                        continue
                    real = os.path.realpath(child_path)
                    if real not in seen_paths:
                        seen_paths.add(real)
                        projects.append(child_path)
                continue
            real = os.path.realpath(full_path)
            if real in seen_paths:
                continue
            seen_paths.add(real)
            projects.append(full_path)
    return projects


def detect_tech_stack(project_path):
    """Detect technologies used in a project."""
    stack = []
    indicators = {
        'package.json': 'Node.js',
        'requirements.txt': 'Python',
        'Pipfile': 'Python',
        'pyproject.toml': 'Python',
        'setup.py': 'Python',
        'Cargo.toml': 'Rust',
        'go.mod': 'Go',
        'Gemfile': 'Ruby',
        'composer.json': 'PHP',
        'pom.xml': 'Java',
        'build.gradle': 'Java/Kotlin',
        'pubspec.yaml': 'Flutter/Dart',
        'Dockerfile': 'Docker',
        'docker-compose.yml': 'Docker',
        'docker-compose.yaml': 'Docker',
        '.github/workflows': 'GitHub Actions',
        'tailwind.config.js': 'Tailwind CSS',
        'tailwind.config.ts': 'Tailwind CSS',
        'next.config.js': 'Next.js',
        'next.config.mjs': 'Next.js',
        'nuxt.config.ts': 'Nuxt.js',
        'vite.config.ts': 'Vite',
        'vite.config.js': 'Vite',
        'tsconfig.json': 'TypeScript',
        'angular.json': 'Angular',
        'svelte.config.js': 'Svelte',
    }
    for filename, tech in indicators.items():
        if os.path.exists(os.path.join(project_path, filename)):
            if tech not in stack:
                stack.append(tech)

    # Check package.json for frameworks
    pkg_path = os.path.join(project_path, 'package.json')
    if os.path.isfile(pkg_path):
        try:
            with open(pkg_path) as f:
                pkg = json.load(f)
            deps = {**pkg.get('dependencies', {}), **pkg.get('devDependencies', {})}
            if 'react' in deps:
                stack.append('React')
            if 'vue' in deps:
                stack.append('Vue')
            if 'express' in deps:
                stack.append('Express')
            if 'flask' not in str(stack).lower() and 'fastapi' in deps:
                stack.append('FastAPI')
        except (json.JSONDecodeError, OSError):
            pass

    # Check for Flask/FastAPI/Django in Python files
    req_path = os.path.join(project_path, 'requirements.txt')
    if os.path.isfile(req_path):
        try:
            with open(req_path) as f:
                reqs = f.read().lower()
            if 'flask' in reqs:
                stack.append('Flask')
            if 'django' in reqs:
                stack.append('Django')
            if 'fastapi' in reqs:
                stack.append('FastAPI')
        except OSError:
            pass

    return list(dict.fromkeys(stack))  # dedupe preserving order


def detect_category(project_path, tech_stack):
    """Guess project category from tech stack and files."""
    name = os.path.basename(project_path).lower()
    parent = os.path.basename(os.path.dirname(project_path))
    stack_str = ' '.join(tech_stack).lower()

    # Mobile apps
    if parent == 'AndroidProjects':
        return 'android'
    if parent == 'iOSProjects':
        return 'ios'
    if any(x in stack_str for x in ('flutter', 'dart', 'react native')):
        return 'mobile'

    if any(x in name for x in ('api', 'server', 'backend')):
        return 'backend'
    if any(x in stack_str for x in ('react', 'vue', 'angular', 'svelte', 'next', 'nuxt')):
        return 'frontend'
    if 'docker' in stack_str:
        return 'devops'
    if any(x in name for x in ('test', 'experiment', 'scratch')):
        return 'experiment'
    if any(x in name for x in ('ai', 'ml', 'model', 'llm', 'agent')):
        return 'ai'
    return 'other'


def scan_todos(project_path):
    """Grep for TODO/FIXME/HACK/XXX in source files."""
    todos = []
    for root, dirs, files in os.walk(project_path):
        dirs[:] = [d for d in dirs if not should_skip_dir(d)]
        for fname in files:
            ext = os.path.splitext(fname)[1]
            if ext not in SOURCE_EXTS:
                continue
            fpath = os.path.join(root, fname)
            rel_path = os.path.relpath(fpath, project_path)
            try:
                with open(fpath, 'r', errors='ignore') as f:
                    for lineno, line in enumerate(f, 1):
                        match = TODO_PATTERN.search(line)
                        if match:
                            tag = match.group(1).upper()
                            text = match.group(2).strip().rstrip('*/).#-->').strip()
                            if not text:
                                text = f"{tag} in {rel_path}"
                            todos.append({
                                'tag': tag,
                                'text': text[:200],
                                'file': rel_path,
                                'line': lineno,
                            })
            except (OSError, UnicodeDecodeError):
                continue
    return todos


def check_production_readiness(project_path):
    """Check production readiness criteria. Returns list of check results."""
    checks = []

    def check(name, condition, priority='medium'):
        checks.append({'name': name, 'passed': condition, 'priority': priority})

    has_env = os.path.isfile(os.path.join(project_path, '.env'))
    has_dockerfile = (
        os.path.isfile(os.path.join(project_path, 'Dockerfile')) or
        os.path.isfile(os.path.join(project_path, 'docker-compose.yml')) or
        os.path.isfile(os.path.join(project_path, 'docker-compose.yaml'))
    )

    check('Has README.md', os.path.isfile(os.path.join(project_path, 'README.md')), 'low')
    check('Has Dockerfile/docker-compose', has_dockerfile, 'medium')
    check('Has .env.example', not has_env or os.path.isfile(os.path.join(project_path, '.env.example')), 'high')
    check('Has tests directory', os.path.isdir(os.path.join(project_path, 'tests')) or os.path.isdir(os.path.join(project_path, 'test')), 'medium')
    check('Has CI/CD config', os.path.isdir(os.path.join(project_path, '.github', 'workflows')), 'low')

    # Git clean check
    is_git = os.path.isdir(os.path.join(project_path, '.git'))
    git_clean = False
    if is_git:
        try:
            result = subprocess.run(
                ['git', 'status', '--porcelain'],
                cwd=project_path, capture_output=True, text=True, timeout=5
            )
            git_clean = result.stdout.strip() == ''
        except (subprocess.TimeoutExpired, OSError):
            pass
    check('Git repo is clean', git_clean if is_git else True, 'low')

    # Check for hardcoded secrets
    has_secrets = False
    for root, dirs, files in os.walk(project_path):
        dirs[:] = [d for d in dirs if not should_skip_dir(d)]
        for fname in files:
            ext = os.path.splitext(fname)[1]
            if ext not in SOURCE_EXTS or fname == '.env' or fname == '.env.example':
                continue
            fpath = os.path.join(root, fname)
            try:
                with open(fpath, 'r', errors='ignore') as f:
                    content = f.read(50000)  # limit read
                for pat in SECRET_PATTERNS:
                    if pat.search(content):
                        has_secrets = True
                        break
            except OSError:
                continue
            if has_secrets:
                break
        if has_secrets:
            break
    check('No hardcoded secrets detected', not has_secrets, 'high')

    return checks


def check_vps_readiness(project_path):
    """Check VPS deployment readiness."""
    checks = []

    def check(name, condition, priority='medium'):
        checks.append({'name': name, 'passed': condition, 'priority': priority})

    compose_files = ['docker-compose.yml', 'docker-compose.yaml', 'docker-compose.prod.yml']
    has_compose = any(os.path.isfile(os.path.join(project_path, f)) for f in compose_files)

    check('Docker Compose config exists', has_compose, 'high')

    # Check compose for health check and resource limits
    if has_compose:
        compose_content = ''
        for f in compose_files:
            fp = os.path.join(project_path, f)
            if os.path.isfile(fp):
                try:
                    with open(fp) as fh:
                        compose_content += fh.read()
                except OSError:
                    pass
        check('Health check in docker-compose', 'healthcheck' in compose_content, 'medium')
        check('Resource limits configured', 'mem_limit' in compose_content or 'deploy' in compose_content, 'low')

    return checks


def get_project_files(project_path, max_depth=2):
    """List project files up to max_depth for the file browser."""
    files = []
    base_len = len(project_path.rstrip('/')) + 1
    for root, dirs, filenames in os.walk(project_path):
        depth = root[base_len:].count(os.sep)
        if depth >= max_depth:
            dirs.clear()
            continue
        dirs[:] = sorted(d for d in dirs if not should_skip_dir(d) and not d.startswith('.'))
        rel_root = os.path.relpath(root, project_path)
        if rel_root == '.':
            rel_root = ''
        for d in dirs:
            files.append({
                'name': d,
                'path': os.path.join(rel_root, d) if rel_root else d,
                'type': 'dir',
            })
        for fname in sorted(filenames):
            if fname.startswith('.') and fname not in ('.env', '.env.example', '.gitignore', '.dockerignore'):
                continue
            files.append({
                'name': fname,
                'path': os.path.join(rel_root, fname) if rel_root else fname,
                'type': 'file',
            })
    return files


def scan_project(project_id):
    """Full scan of a single project. Updates tasks in DB."""
    project = db.get_project(project_id)
    if not project or not project['path'] or not os.path.isdir(project['path']):
        return {'error': 'Project path not found'}

    path = project['path']

    # Clear previous auto-scan tasks
    db.clear_auto_tasks(project_id)

    # Detect tech stack
    tech_stack = detect_tech_stack(path)
    category = detect_category(path, tech_stack)
    db.update_project(project_id, tech_stack=tech_stack, category=category,
                      last_scanned=datetime.now().isoformat())

    results = {'todos': 0, 'readiness': 0, 'vps': 0}

    # Scan TODOs
    todos = scan_todos(path)
    for t in todos:
        priority = 'high' if t['tag'] in ('FIXME', 'HACK') else 'medium'
        db.create_task(
            project_id, f"[{t['tag']}] {t['text']}",
            source='auto-scan', category=t['tag'].lower(),
            priority=priority, file_path=t['file'], line_number=t['line']
        )
    results['todos'] = len(todos)

    # Production readiness
    prod_checks = check_production_readiness(path)
    for c in prod_checks:
        if not c['passed']:
            db.create_task(
                project_id, c['name'],
                source='auto-scan', category='readiness',
                priority=c['priority']
            )
            results['readiness'] += 1

    # VPS readiness
    vps_checks = check_vps_readiness(path)
    for c in vps_checks:
        if not c['passed']:
            db.create_task(
                project_id, f"[VPS] {c['name']}",
                source='auto-scan', category='vps-readiness',
                priority=c['priority']
            )
            results['vps'] += 1

    # Code audit
    from code_analyzer import analyze_code
    findings = analyze_code(path)
    for f in findings:
        db.create_task(
            project_id, f['title'], description=f['description'],
            source='auto-scan', category='code-audit',
            priority=f['priority'], file_path=f.get('file_path'),
            line_number=f.get('line_number')
        )
    results['code_audit'] = len(findings)

    return results


def scan_all():
    """Discover and scan all projects."""
    db.init_db()
    project_paths = discover_projects()
    results = {'discovered': len(project_paths), 'scanned': 0}

    for path in project_paths:
        name = os.path.basename(path)
        tech_stack = detect_tech_stack(path)
        category = detect_category(path, tech_stack)
        project_id = db.upsert_project(name, path, tech_stack=tech_stack, category=category)
        scan_project(project_id)
        results['scanned'] += 1

    return results


if __name__ == '__main__':
    print("Scanning all projects...")
    r = scan_all()
    print(f"Discovered {r['discovered']} projects, scanned {r['scanned']}")
