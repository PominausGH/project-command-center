"""AST-based Python code analyzer for production readiness issues."""

import ast
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed

# Import skip logic from scanner
from scanner import should_skip_dir, SOURCE_EXTS

MAX_LINES_PER_FILE = 10000
MAX_FINDINGS_PER_FILE = 20
MAX_FINDINGS_PER_PROJECT = 50
MAX_FUNCTION_LINES = 50
MAX_FILE_LINES = 500
MAX_NESTING_DEPTH = 4


def analyze_code(project_path):
    """Analyze all Python files in a project for code quality issues.

    Returns list of findings, each with: title, description, priority, file_path, line_number
    """
    py_files = _collect_python_files(project_path)
    if not py_files:
        return []

    all_findings = []

    # Parallel analysis
    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = {
            executor.submit(_analyze_file, fpath, project_path): fpath
            for fpath in py_files
        }
        for future in as_completed(futures):
            try:
                findings = future.result()
                all_findings.extend(findings)
            except Exception:
                pass

    # Project-level checks (dependencies, Flask app-wide)
    all_findings.extend(_check_dependencies(project_path))
    all_findings.extend(_check_flask_app_level(project_path, py_files))

    # Sort by priority (high first) and cap per project
    priority_order = {'high': 0, 'medium': 1, 'low': 2}
    all_findings.sort(key=lambda f: priority_order.get(f['priority'], 9))
    return all_findings[:MAX_FINDINGS_PER_PROJECT]


def _collect_python_files(project_path):
    """Collect .py files respecting skip dirs and size limits."""
    py_files = []
    for root, dirs, files in os.walk(project_path):
        dirs[:] = [d for d in dirs if not should_skip_dir(d)]
        for fname in files:
            if not fname.endswith('.py'):
                continue
            fpath = os.path.join(root, fname)
            try:
                # Quick line count check
                with open(fpath, 'r', errors='ignore') as f:
                    line_count = sum(1 for _ in f)
                if line_count > MAX_LINES_PER_FILE:
                    continue
                py_files.append(fpath)
            except OSError:
                continue
    return py_files


def _analyze_file(fpath, project_path):
    """Run all checks on a single Python file."""
    try:
        with open(fpath, 'r', errors='ignore') as f:
            source = f.read()
    except OSError:
        return []

    rel_path = os.path.relpath(fpath, project_path)
    lines = source.splitlines()
    findings = []

    # AST-based checks
    try:
        tree = ast.parse(source, filename=rel_path)
    except SyntaxError:
        return []

    visitor = _CodeVisitor(rel_path, lines)
    visitor.visit(tree)
    findings.extend(visitor.findings)

    # Line-based checks (for things AST can't catch easily)
    findings.extend(_check_sql_injection(rel_path, lines))

    # File-level metrics
    if len(lines) > MAX_FILE_LINES:
        findings.append(_finding(
            f"Large file ({len(lines)} lines)",
            f"{rel_path} has {len(lines)} lines. Consider splitting into smaller modules.",
            'low', rel_path, 1,
        ))

    return findings[:MAX_FINDINGS_PER_FILE]


class _CodeVisitor(ast.NodeVisitor):
    """AST visitor that collects code quality findings."""

    def __init__(self, rel_path, lines):
        self.rel_path = rel_path
        self.lines = lines
        self.findings = []

    def _add(self, title, description, priority, line):
        self.findings.append(_finding(title, description, priority, self.rel_path, line))

    # --- Security checks ---

    def visit_Call(self, node):
        self._check_subprocess_shell(node)
        self._check_os_system(node)
        self._check_eval_exec(node)
        self._check_pickle_load(node)
        self._check_flask_debug(node)
        self.generic_visit(node)

    def _check_subprocess_shell(self, node):
        """subprocess with shell=True."""
        func = node.func
        if not _is_attr_call(func, 'subprocess', ('run', 'call', 'Popen', 'check_output', 'check_call')):
            return
        for kw in node.keywords:
            if kw.arg == 'shell' and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                self._add(
                    "subprocess with shell=True",
                    "Using shell=True with subprocess is a command injection risk. "
                    "Pass arguments as a list instead.",
                    'high', node.lineno,
                )

    def _check_os_system(self, node):
        """os.system() usage."""
        if _is_attr_call(node.func, 'os', ('system',)):
            self._add(
                "os.system() usage",
                "os.system() is vulnerable to command injection. Use subprocess.run() with a list of args.",
                'high', node.lineno,
            )

    def _check_eval_exec(self, node):
        """eval() or exec() usage."""
        if isinstance(node.func, ast.Name) and node.func.id in ('eval', 'exec'):
            self._add(
                f"{node.func.id}() usage",
                f"Using {node.func.id}() can lead to code injection if input is not fully controlled.",
                'high', node.lineno,
            )

    def _check_pickle_load(self, node):
        """pickle.load / pickle.loads usage."""
        if _is_attr_call(node.func, 'pickle', ('load', 'loads')):
            self._add(
                "pickle.load() deserialization risk",
                "Unpickling untrusted data can execute arbitrary code. "
                "Consider using json or a safer serialization format.",
                'high', node.lineno,
            )

    def _check_flask_debug(self, node):
        """Flask app.run(debug=True)."""
        func = node.func
        if not (isinstance(func, ast.Attribute) and func.attr == 'run'):
            return
        for kw in node.keywords:
            if kw.arg == 'debug' and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                self._add(
                    "Flask debug=True in app.run()",
                    "Running Flask with debug=True in production exposes the debugger and allows "
                    "arbitrary code execution. Use environment variables to control debug mode.",
                    'high', node.lineno,
                )

    # --- Reliability checks ---

    def visit_ExceptHandler(self, node):
        """Bare except or broad except Exception without logging."""
        if node.type is None:
            # bare except:
            self._add(
                "Bare except clause",
                "Bare 'except:' catches all exceptions including KeyboardInterrupt and SystemExit. "
                "Catch specific exceptions instead.",
                'medium', node.lineno,
            )
        elif isinstance(node.type, ast.Name) and node.type.id == 'Exception':
            # Check if the handler body has any logging/raise
            has_log_or_raise = False
            for child in ast.walk(node):
                if isinstance(child, ast.Raise):
                    has_log_or_raise = True
                    break
                if isinstance(child, ast.Call) and _is_logging_call(child):
                    has_log_or_raise = True
                    break
            if not has_log_or_raise:
                self._add(
                    "Broad except without logging/re-raise",
                    "'except Exception' silently swallows errors. Add logging or re-raise.",
                    'medium', node.lineno,
                )
        self.generic_visit(node)

    def visit_FunctionDef(self, node):
        self._check_mutable_defaults(node)
        self._check_function_length(node)
        self._check_nesting_depth(node)
        self.generic_visit(node)

    visit_AsyncFunctionDef = visit_FunctionDef

    def _check_mutable_defaults(self, node):
        """Mutable default arguments."""
        for default in node.args.defaults + node.args.kw_defaults:
            if default is None:
                continue
            if isinstance(default, (ast.List, ast.Dict, ast.Set)):
                self._add(
                    f"Mutable default argument in {node.name}()",
                    "Mutable defaults are shared between calls and cause subtle bugs. "
                    "Use None and create inside the function.",
                    'medium', default.lineno,
                )

    def _check_function_length(self, node):
        """Functions over MAX_FUNCTION_LINES lines."""
        if not node.body:
            return
        start = node.lineno
        end = max(getattr(n, 'end_lineno', start) or start for n in ast.walk(node))
        length = end - start
        if length > MAX_FUNCTION_LINES:
            self._add(
                f"Long function {node.name}() ({length} lines)",
                f"Function is {length} lines. Consider breaking it into smaller functions.",
                'low', node.lineno,
            )

    def _check_nesting_depth(self, node):
        """Deep nesting inside functions."""
        max_depth = _max_nesting(node.body, 0)
        if max_depth > MAX_NESTING_DEPTH:
            self._add(
                f"Deep nesting in {node.name}() (depth {max_depth})",
                "Deeply nested code is hard to read. Use early returns or extract helper functions.",
                'low', node.lineno,
            )

    def visit_Module(self, node):
        """Visit module-level nodes."""
        self.generic_visit(node)


def _check_sql_injection(rel_path, lines):
    """Check for SQL built with f-strings or string concatenation."""
    findings = []
    sql_pattern = re.compile(
        r'''(?:execute|cursor\.execute|db\.execute|query)\s*\(\s*f['"']'''
        r'''|(?:execute|cursor\.execute|db\.execute|query)\s*\(\s*['""].*?%s'''
        r'''|(?:execute|cursor\.execute|db\.execute|query)\s*\(\s*['""].*?\+''',
        re.IGNORECASE,
    )
    for i, line in enumerate(lines, 1):
        if sql_pattern.search(line):
            findings.append(_finding(
                "Possible SQL injection",
                "SQL query appears to use string formatting/concatenation. "
                "Use parameterized queries instead.",
                'high', rel_path, i,
            ))
    return findings


def _check_dependencies(project_path):
    """Check requirements.txt for unpinned deps and missing requirements."""
    findings = []
    req_path = os.path.join(project_path, 'requirements.txt')

    # Check if Python files exist but no requirements.txt
    has_py = any(
        f.endswith('.py') for f in os.listdir(project_path) if os.path.isfile(os.path.join(project_path, f))
    )
    if has_py and not os.path.isfile(req_path):
        # Also check for pyproject.toml, setup.py, Pipfile
        alt_dep_files = ('pyproject.toml', 'setup.py', 'Pipfile', 'setup.cfg')
        if not any(os.path.isfile(os.path.join(project_path, f)) for f in alt_dep_files):
            findings.append(_finding(
                "Missing requirements.txt",
                "Python files exist but no dependency file found. "
                "Add requirements.txt or pyproject.toml.",
                'medium', 'requirements.txt', 0,
            ))
        return findings

    if not os.path.isfile(req_path):
        return findings

    try:
        with open(req_path) as f:
            lines = f.readlines()
    except OSError:
        return findings

    unpinned = []
    for i, line in enumerate(lines, 1):
        line = line.strip()
        if not line or line.startswith('#') or line.startswith('-'):
            continue
        # A pinned dep has ==, >=, ~=, etc.
        if not re.search(r'[=<>~!]', line):
            unpinned.append((line, i))

    if unpinned:
        names = ', '.join(p[0] for p in unpinned[:5])
        suffix = f' and {len(unpinned) - 5} more' if len(unpinned) > 5 else ''
        findings.append(_finding(
            f"Unpinned dependencies ({len(unpinned)})",
            f"Dependencies without version pins: {names}{suffix}. "
            "Pin versions for reproducible builds.",
            'medium', 'requirements.txt', unpinned[0][1],
        ))

    return findings


def _check_flask_app_level(project_path, py_files):
    """Check Flask app-level issues across the project."""
    findings = []

    # Detect if this is a Flask project
    is_flask = False
    flask_files = []
    for fpath in py_files:
        try:
            with open(fpath, 'r', errors='ignore') as f:
                content = f.read(5000)
            if 'flask' in content.lower() and ('Flask(' in content or 'from flask' in content):
                is_flask = True
                flask_files.append(fpath)
        except OSError:
            continue

    if not is_flask:
        return findings

    # Check for health endpoint
    has_health = False
    has_csrf = False
    has_cors = False
    has_rate_limit = False
    has_auth = False

    for fpath in py_files:
        try:
            with open(fpath, 'r', errors='ignore') as f:
                content = f.read()
        except OSError:
            continue

        if re.search(r'''@\w+\.route\s*\(\s*['"]/health[z]?['"]''', content):
            has_health = True
        if 'CSRFProtect' in content or 'csrf' in content.lower():
            has_csrf = True
        if 'CORS' in content or 'cors' in content:
            has_cors = True
        if 'limiter' in content.lower() or 'rate_limit' in content.lower() or 'RateLimiter' in content:
            has_rate_limit = True
        if any(kw in content for kw in ('login_required', 'auth', 'jwt', 'token_required', 'LoginManager')):
            has_auth = True

    rel = os.path.relpath(flask_files[0], project_path) if flask_files else 'app.py'

    if not has_health:
        findings.append(_finding(
            "No /health endpoint",
            "Flask app has no health check endpoint. Add /health or /healthz for monitoring and load balancers.",
            'medium', rel, 0,
        ))

    if not has_csrf:
        findings.append(_finding(
            "No CSRF protection",
            "Flask app has no CSRF protection. Use Flask-WTF's CSRFProtect for form-based apps.",
            'high', rel, 0,
        ))

    if not has_cors:
        findings.append(_finding(
            "No CORS configuration",
            "Flask app has no CORS setup. Add flask-cors if the API is consumed by browser clients.",
            'medium', rel, 0,
        ))

    if not has_rate_limit:
        findings.append(_finding(
            "No rate limiting",
            "Flask app has no rate limiting. Add flask-limiter to prevent abuse.",
            'medium', rel, 0,
        ))

    return findings


# --- Helpers ---

def _finding(title, description, priority, file_path, line_number):
    return {
        'title': title,
        'description': description,
        'priority': priority,
        'file_path': file_path,
        'line_number': line_number,
    }


def _is_attr_call(func, module, methods):
    """Check if func node is module.method()."""
    if isinstance(func, ast.Attribute) and func.attr in methods:
        if isinstance(func.value, ast.Name) and func.value.id == module:
            return True
    return False


def _is_logging_call(node):
    """Check if a Call node is a logging call."""
    func = node.func
    if isinstance(func, ast.Attribute):
        if func.attr in ('debug', 'info', 'warning', 'error', 'critical', 'exception'):
            if isinstance(func.value, ast.Name) and func.value.id in ('logging', 'logger', 'log'):
                return True
    return False


def _max_nesting(body, current_depth):
    """Recursively find the maximum nesting depth."""
    max_depth = current_depth
    for node in body:
        children = []
        if isinstance(node, (ast.If, ast.While, ast.For, ast.AsyncFor, ast.With, ast.AsyncWith)):
            children = node.body + getattr(node, 'orelse', [])
        elif isinstance(node, ast.Try):
            children = node.body + node.handlers + node.orelse + node.finalbody
        elif isinstance(node, ast.ExceptHandler):
            children = node.body

        if children:
            depth = _max_nesting(children, current_depth + 1)
            max_depth = max(max_depth, depth)
    return max_depth
