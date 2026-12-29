"""Static guard: a caller-owned SQLAlchemy Session must not reach another thread.

A session name is recognised by annotation (``Session``), by the conventional names
below, by construction (``SessionLocal()``, ``next(get_db())``), and by aliasing any
of these. It is followed to every thread boundary in ``BOUNDARIES``, to closures and
helper functions that run there, and through same-module helpers that forward to a
boundary. ``call=`` of ``run_external_step`` is checked too: it must not use the
session, because nothing may be open during external work.

This is a heuristic over one module at a time, not a proof. It does not see:
forwarding through another module; a session kept in a container or an attribute
other than ``self.db``/``self.session``; one returned by a function whose name says
nothing; dynamic calls; ORM objects still attached to a session. Runtime checks
cover part of that: ``run_unit_of_work`` rejects Session arguments, and
test_db_closure_checks.py records the threads that use the request session.
"""

import ast
import os

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
SCANNED = [os.path.join(ROOT, "backend", "app"), os.path.join(ROOT, "workers")]

SESSION_NAMES = {"db", "session", "db_session", "dbsession"}
SESSION_ATTRS = {"db", "session", "_db", "_session"}  # self.<attr>
SESSION_FACTORIES = {"SessionLocal", "Session", "get_db", "session_scope"}
SAFE_ATTRS = {"bind", "get_bind"}  # yields the engine, not the session
# name: (index of the callable, index of its first forwarded argument)
BOUNDARIES = {
    "run_in_threadpool": (0, 1),
    "to_thread": (0, 1),
    "run_in_executor": (1, 2),
    "submit": (0, 1),
    "run_unit_of_work": (1, 2),
}
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


def _call_name(node):
    func = node.func
    return getattr(func, "id", None) or getattr(func, "attr", None)


def _params(fn):
    a = fn.args
    return [*a.posonlyargs, *a.args, *a.kwonlyargs, *filter(None, [a.vararg, a.kwarg])]


def _own_nodes(scope):
    """Nodes of a scope, not descending into nested functions or classes."""
    body = scope.body if isinstance(scope.body, list) else [scope.body]
    stack = list(body)
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, (*FUNCTIONS, ast.ClassDef)):
            stack.extend(ast.iter_child_nodes(node))


def is_session_type(note):
    """True for Session, "Session", orm.Session, Optional/Union/Annotated of it.

    A type that only mentions Session, such as ``Callable[[Session], Any]``, is not.
    """
    if isinstance(note, ast.Constant) and isinstance(note.value, str):
        note = ast.parse(note.value, mode="eval").body
    if isinstance(note, (ast.Name, ast.Attribute)):
        return (getattr(note, "id", None) or note.attr) in ("Session", "scoped_session")
    if isinstance(note, ast.BinOp):
        return is_session_type(note.left) or is_session_type(note.right)
    if isinstance(note, ast.Subscript):
        outer = getattr(note.value, "id", None) or getattr(note.value, "attr", None)
        if outer in ("Optional", "Union", "Annotated"):
            inner = note.slice
            items = inner.elts if isinstance(inner, ast.Tuple) else [inner]
            return any(is_session_type(item) for item in items)
    return False


class Module:
    def __init__(self, source):
        self.tree = ast.parse(source)
        self.parent = {}
        self.bound = {}  # scope -> names bound in it
        self.tainted = {}  # scope -> names holding a session
        self.defs = {}  # scope -> {name: function}
        self.aliases = {}  # local name -> imported boundary name
        for node in ast.walk(self.tree):
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.asname and alias.name in BOUNDARIES:
                        self.aliases[alias.asname] = alias.name
        self._index(self.tree, None)
        self._propagate()

    def _index(self, scope, parent):
        self.parent[scope] = parent
        bound, tainted, defs = set(), set(), {}
        if isinstance(scope, FUNCTIONS):
            for arg in _params(scope):
                bound.add(arg.arg)
                if arg.arg in SESSION_NAMES or is_session_type(arg.annotation):
                    tainted.add(arg.arg)
        for node in _own_nodes(scope):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                bound.add(node.id)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                bound.add(node.name)
                defs[node.name] = node
        self.bound[scope], self.tainted[scope], self.defs[scope] = bound, tainted, defs
        stack = list(ast.iter_child_nodes(scope))
        while stack:
            node = stack.pop()
            if isinstance(node, FUNCTIONS):
                self._index(node, scope)
            else:
                stack.extend(ast.iter_child_nodes(node))

    def owner(self, name, scope):
        while scope is not None and name not in self.bound[scope]:
            scope = self.parent[scope]
        return scope

    def is_session_name(self, name, scope):
        owner = self.owner(name, scope)
        if owner is None:
            return name in SESSION_NAMES
        return name in self.tainted[owner]

    def is_session(self, expr, scope):
        """Does evaluating ``expr`` yield a session, or something holding one?"""
        if isinstance(expr, ast.Name):
            return self.is_session_name(expr.id, scope)
        if isinstance(expr, ast.Attribute):
            if getattr(expr.value, "id", None) == "self":
                return expr.attr in SESSION_ATTRS
            # a bound method such as db.query carries the session with it
            return expr.attr not in SAFE_ATTRS and self.is_session(expr.value, scope)
        if isinstance(expr, ast.Call):
            name = _call_name(expr)
            if name in SESSION_FACTORIES:
                return True
            if name in ("partial", "next"):
                values = [*expr.args, *[k.value for k in expr.keywords]]
                return any(self.is_session(v, scope) for v in values)
            return False
        if isinstance(expr, (ast.Tuple, ast.List, ast.Set)):
            return any(self.is_session(v, scope) for v in expr.elts)
        if isinstance(expr, ast.Dict):
            return any(self.is_session(v, scope) for v in expr.values)
        if isinstance(expr, (ast.Starred, ast.Await, ast.NamedExpr)):
            return self.is_session(expr.value, scope)
        if isinstance(expr, ast.BoolOp):
            return any(self.is_session(v, scope) for v in expr.values)
        if isinstance(expr, ast.IfExp):
            return any(self.is_session(v, scope) for v in (expr.body, expr.orelse))
        return False

    def _propagate(self):
        changed = True
        while changed:
            changed = False
            for scope in self.tainted:
                for node in _own_nodes(scope):
                    pairs = []
                    if isinstance(node, ast.Assign):
                        pairs = [(t, node.value) for t in node.targets]
                    elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)):
                        pairs = [(node.target, node.value)]
                    elif isinstance(node, ast.withitem) and node.optional_vars:
                        pairs = [(node.optional_vars, node.context_expr)]
                    for target, value in pairs:
                        if (
                            isinstance(target, ast.Name)
                            and value is not None
                            and target.id not in self.tainted[scope]
                            and self.is_session(value, scope)
                        ):
                            self.tainted[scope].add(target.id)
                            changed = True

    def resolve(self, name, scope):
        while scope is not None:
            if name in self.defs[scope]:
                return self.defs[scope][name]
            scope = self.parent[scope]
        return None

    def captures(self, fn, seen=None):
        """Session names ``fn`` takes from outside itself, directly or via helpers."""
        seen = seen if seen is not None else set()
        if fn in seen:
            return set()
        seen.add(fn)
        inside = {fn}
        inside.update(n for n in ast.walk(fn) if isinstance(n, FUNCTIONS))
        found = set()
        for scope in inside:
            safe = {
                id(n.value)
                for n in _own_nodes(scope)
                if isinstance(n, ast.Attribute) and n.attr in SAFE_ATTRS
            }
            for node in _own_nodes(scope):
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                    owner = self.owner(node.id, scope)
                    if (
                        owner not in inside
                        and id(node) not in safe
                        and self.is_session_name(node.id, scope)
                    ):
                        found.add(node.id)
                elif isinstance(node, ast.Attribute) and self.is_self_session(node):
                    found.add(f"self.{node.attr}")
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    helper = self.resolve(node.func.id, scope)
                    if helper is not None and helper not in inside:
                        found |= self.captures(helper, seen)
        for arg in [*fn.args.defaults, *filter(None, fn.args.kw_defaults)]:
            if self.is_session(arg, self.parent[fn]):
                found.add("<default>")
        return found

    @staticmethod
    def is_self_session(node):
        return getattr(node.value, "id", None) == "self" and node.attr in SESSION_ATTRS

    def worker_captures(self, expr, scope):
        """What a callable handed to a thread would take with it."""
        if isinstance(expr, ast.Lambda):
            return self.captures(expr)
        if isinstance(expr, ast.Name):
            fn = self.resolve(expr.id, scope)
            return self.captures(fn) if fn is not None else set()
        if isinstance(expr, ast.Call) and _call_name(expr) == "partial" and expr.args:
            return self.worker_captures(expr.args[0], scope)
        return set()

    def boundary(self, call, forwards):
        """(callables run elsewhere, values handed over, external callables)."""
        name = _call_name(call)
        name = self.aliases.get(name, name)
        keywords = {k.arg: k.value for k in call.keywords}
        if name in BOUNDARIES:
            at, first = BOUNDARIES[name]
            workers = call.args[at : at + 1]
            values = [*call.args[first:], *keywords.values()]
            return workers, values, []
        if name == "run_external_step":
            workers = [keywords[k] for k in ("read", "write") if k in keywords]
            return workers, [], [keywords["call"]] if "call" in keywords else []
        if name == "Thread":
            args = keywords.get("args")
            values = [args] if args is not None else []
            return [v for k, v in keywords.items() if k == "target"], values, []
        passed = dict(enumerate(call.args))
        passed.update(keywords)
        workers, values = [], []
        for key, is_callable in forwards.get(name, ()):
            if key in passed:
                (workers if is_callable else values).append(passed[key])
        return workers, values, []

    def calls(self):
        for scope in self.tainted:
            for node in _own_nodes(scope):
                if isinstance(node, ast.Call):
                    yield scope, node

    def forwarding(self):
        """Parameters of local functions that end up at a thread boundary."""
        forwards: dict = {}
        changed = True
        while changed:
            changed = False
            for scope, call in self.calls():
                if not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                workers, values, _ = self.boundary(call, forwards)
                positions = [a.arg for a in _params(scope)]
                for expr, is_callable in [(w, True) for w in workers] + [
                    (v, False) for v in values
                ]:
                    expr = expr.value if isinstance(expr, ast.Starred) else expr
                    name = getattr(expr, "id", None)
                    if name not in positions:
                        continue
                    entry = forwards.setdefault(scope.name, set())
                    for key in (name, positions.index(name)):
                        if (key, is_callable) not in entry:
                            entry.add((key, is_callable))
                            changed = True
        return forwards


def violations(source):
    """(line, kind, detail) for every way a caller's session leaves its thread."""
    module = Module(source)
    forwards = module.forwarding()
    found = []
    for scope, call in module.calls():
        workers, values, external = module.boundary(call, forwards)
        for value in values:
            if module.is_session(value, scope):
                found.append((call.lineno, "argument", ast.unparse(value)))
        for worker in workers:
            if module.is_session(worker, scope):
                found.append((call.lineno, "callable", ast.unparse(worker)))
            for name in sorted(module.worker_captures(worker, scope)):
                found.append((call.lineno, "captured", name))
        for worker in external:
            for name in sorted(module.worker_captures(worker, scope)):
                found.append((call.lineno, "external-call", name))
    return found


def test_no_caller_session_reaches_a_thread_or_an_external_call():
    offenders = []
    scanned = 0
    for base in SCANNED:
        for folder, _, names in os.walk(base):
            for name in names:
                if name.endswith(".py"):
                    path = os.path.join(folder, name)
                    with open(path, encoding="utf-8-sig") as handle:
                        source = handle.read()
                    scanned += 1
                    offenders += [(path, *v) for v in violations(source)]
    assert scanned > 200
    assert offenders == []


BAD = {
    "captured db": """
async def f(db):
    def write(session, r):
        db.add(r)
    await run_unit_of_work(bind, write)
""",
    "other parameter name": """
async def f(conn: Session):
    def write(s):
        conn.commit()
    await run_unit_of_work(bind, write)
""",
    "optional annotation": """
async def f(store: Optional[Session]):
    await run_in_threadpool(load, store)
""",
    "alias chain": """
async def f(db):
    first = db
    second = first
    await run_in_threadpool(lambda: second.query(X))
""",
    "constructed session": """
async def f():
    holder = SessionLocal()
    await asyncio.to_thread(load, holder)
""",
    "with block": """
async def f():
    with SessionLocal() as s:
        await run_in_threadpool(load, s)
""",
    "bound method": """
async def f(db):
    await run_in_threadpool(db.commit)
""",
    "keyword argument": """
async def f(orm: Session):
    await run_in_threadpool(load, source=orm)
""",
    "inside a container": """
async def f(db):
    await run_unit_of_work(bind, load, {"s": db})
""",
    "partial": """
async def f(db):
    await run_unit_of_work(bind, partial(load, db))
""",
    "lambda default": """
async def f(db):
    await run_in_threadpool(lambda s=db: s.query(X))
""",
    "self attribute": """
class S:
    async def f(self):
        await run_in_threadpool(lambda: self.db.query(X))
""",
    "nested helper": """
async def f(db):
    def load():
        return db.query(X)
    def work(session):
        return load()
    await run_unit_of_work(bind, work)
""",
    "forwarding helper": """
async def offload(value):
    return await run_in_threadpool(load, value)
async def f(db):
    await offload(db)
""",
    "two-step forwarding": """
async def inner(fn):
    return await run_in_threadpool(fn)
async def outer(job):
    return await inner(job)
async def f(db):
    await outer(lambda: db.query(X))
""",
    "renamed boundary": """
from fastapi.concurrency import run_in_threadpool as offload
async def f(db):
    await offload(load, db)
""",
    "raw thread": """
def f(db):
    threading.Thread(target=load, args=(db,)).start()
""",
    "external step write": """
async def f(db):
    def write(s, r):
        db.add(r)
    await run_external_step(db, read=read, call=call, lock=key, write=write)
""",
    "external call uses session": """
async def f(db):
    async def call(data):
        return db.query(X)
    await run_external_step(db, read=read, call=call, lock=key, write=write)
""",
}

GOOD = {
    "own unit session": """
async def f(db):
    bind = release_session(db)
    def write(session, r):
        session.add(r)
        session.commit()
    await run_unit_of_work(bind, write)
""",
    "session built in the worker": """
async def f(bind):
    def work():
        with Session(bind) as db:
            return db.query(X)
    await run_in_threadpool(work)
""",
    "engine only": """
async def f(db):
    await run_unit_of_work(db.get_bind(), load, lead_id)
""",
    "data read on the calling thread": """
async def f(db):
    row = Repo.get(db, 1)
    await run_in_threadpool(render, row.id)
""",
    "external step": """
async def f(db):
    async def call(data):
        return await agent.run(data)
    await run_external_step(
        db, read=partial(read, key=1), call=call, lock=(M, 1), write=write
    )
""",
    "local name is not the outer session": """
async def f(db):
    def work(session):
        db = session
        return db.query(X)
    await run_unit_of_work(bind, work)
""",
    "a type that only mentions Session": """
async def step(read: Callable[[Session], Any]):
    await run_unit_of_work(bind, read)
""",
    "plain call with a session": """
async def f(db):
    await Service.run(db, 1)
""",
}


@pytest.mark.parametrize("source", BAD.values(), ids=BAD.keys())
def test_guard_reports_session_leaving_its_thread(source):
    assert violations(source)


@pytest.mark.parametrize("source", GOOD.values(), ids=GOOD.keys())
def test_guard_accepts_isolated_workers(source):
    assert violations(source) == []


# Known blind spots, kept as tests so the documentation stays true.
UNSEEN = {
    "forwarded by another module": """
async def f(db):
    await helpers.offload(db)
""",
    "stored in a container first": """
async def f(db):
    box = {}
    box["s"] = db
    await run_in_threadpool(load, box)
""",
    "returned by an unnamed source": """
async def f():
    handle = make_handle()
    await run_in_threadpool(load, handle)
""",
}


@pytest.mark.parametrize("source", UNSEEN.values(), ids=UNSEEN.keys())
def test_guard_blind_spots_are_as_documented(source):
    assert violations(source) == []
