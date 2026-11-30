"""Route lookup that works on old and new FastAPI (2026-11-29, Data Security
Checklist B8 — FastAPI / Starlette upgrade).

FastAPI 0.115 copies every route of an included router into app.routes, so
code could loop over app.routes and read route.path ("/sales/{sale_id}/edit").
Newer FastAPI keeps each included router as ONE entry in app.routes; looping
over it no longer sees the real routes or their full paths. The permission
guard (auth/action_guard.py) and the route scan (_scan_action_coverage.py)
look routes up that way, so both use these helpers instead:

    iter_routes(app)      -> every real route, with its full path + methods
    match_route(request)  -> (route, path_params) for the current request
"""
try:                                    # newer FastAPI
    from fastapi.routing import iter_route_contexts as _iter_ctx
except ImportError:                     # FastAPI 0.115: routes are already flat
    _iter_ctx = None

try:
    from starlette.routing import get_route_path as _route_path
except ImportError:
    def _route_path(scope):
        return scope.get("path", "")


_CACHE = {}


def iter_routes(app):
    """Every real route (APIRoute, Route, Mount ...), with .path / .methods /
    .endpoint giving the FULL path as the browser sees it. Cached per app
    (routes don't change after startup; a route added later resets it)."""
    routes = getattr(app, "routes", app)
    if _iter_ctx is None:
        return list(routes)
    key = (id(app), len(routes))
    hit = _CACHE.get(id(app))
    if hit and hit[0] == key:
        return hit[1]
    flat = list(_iter_ctx(routes))
    _CACHE[id(app)] = (key, flat)
    return flat


def match_route(request):
    """The route that will handle this request, and its path parameters —
    the same first-match order the router uses. (None, {}) if nothing matches."""
    scope = request.scope
    path = _route_path(scope)
    method = scope.get("method", "GET")
    for r in iter_routes(request.app):
        regex = getattr(r, "path_regex", None)
        if regex is None:
            continue
        m = regex.match(path)
        if not m:
            continue
        convs = getattr(r, "param_convertors", {}) or {}
        params = {}
        try:
            for k, v in m.groupdict().items():
                params[k] = convs[k].convert(v) if k in convs else v
        except Exception:
            continue
        methods = getattr(r, "methods", None)
        if methods and method not in methods and not (method == "HEAD" and "GET" in methods):
            continue            # same path, other method — keep looking
        return r, params
    return None, {}
