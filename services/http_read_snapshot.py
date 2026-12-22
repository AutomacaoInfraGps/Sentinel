"""Private read snapshots limited to one actual HTTP request, never a TTL cache."""


def read_once(name, source, loader, *, fresh=False):
    from flask import g, has_request_context, request
    if not has_request_context():
        return loader()
    identity = request._get_current_object()
    cached = getattr(g, name, None)
    if fresh or cached is None or cached[0] is not identity or cached[1] != source:
        # Failed reads are never cached and never replaced with old evidence.
        g.pop(name, None)
        value = loader()
        setattr(g, name, (identity, source, value))
        return value
    return cached[2]


def invalidate(name):
    from flask import g, has_request_context
    if has_request_context():
        g.pop(name, None)
