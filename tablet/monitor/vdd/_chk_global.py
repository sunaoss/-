import ast, sys
path = sys.argv[1] if len(sys.argv) > 1 else "screen_bridge.py"
src = open(path, encoding="utf-8").read()
tree = ast.parse(src)
top = set()
for n in tree.body:
    if isinstance(n, (ast.FunctionDef, ast.ClassDef)):
        top.add(n.name)
    else:
        for x in ast.walk(n):
            if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Store):
                top.add(x.id)
bad = []
for fn in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]:
    declared = set()
    stores = set()
    loads = set()
    for node in ast.walk(fn):
        if isinstance(node, ast.Global):
            declared |= set(node.names)

    def walk(node):
        for ch in ast.iter_child_nodes(node):
            if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
                continue
            if isinstance(ch, ast.Name):
                if isinstance(ch.ctx, ast.Store):
                    stores.add(ch.id)
                elif isinstance(ch.ctx, ast.Load):
                    loads.add(ch.id)
            walk(ch)
    walk(fn)
    params = {a.arg for a in fn.args.args + fn.args.kwonlyargs + fn.args.posonlyargs}
    if fn.args.vararg:
        params.add(fn.args.vararg.arg)
    if fn.args.kwarg:
        params.add(fn.args.kwarg.arg)
    local_only = stores - declared - params
    for name in sorted(local_only & loads & top):
        bad.append((fn.name, name))
    # also: global declared but never assigned & never loaded is harmless; report declared names not in top
    for name in sorted(declared - top):
        bad.append((fn.name, "declared-not-top:" + name))
print("GLOBAL_CHECK", ("BAD=" + repr(bad)) if bad else "OK", "lines=%d" % len(src.splitlines()))
