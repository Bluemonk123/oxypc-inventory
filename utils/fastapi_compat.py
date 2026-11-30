"""Keep FastAPI's long-standing form behaviour across versions (2026-11-29,
Data Security Checklist B8 — FastAPI / Starlette upgrade).

Newer FastAPI treats an EMPTY form field ("") as if the field were not sent:
a required `x: str = Form(...)` then fails validation with a generic 422
page instead of reaching the route (which shows its own "X is required"
message), and `x: Optional[str] = Form(None)` becomes None instead of "".
This app has hundreds of form routes written for the old behaviour, so:

    an empty value for a text field (str / Optional[str]) is passed to the
    route as "" — exactly as FastAPI 0.115 did.

Everything else (numbers, dates, files, lists) keeps FastAPI's own handling,
which is the same in both versions. apply() is idempotent and safe on old
and new FastAPI.
"""
import types
import typing

_APPLIED = False


def _is_text_annotation(ann) -> bool:
    if ann is str:
        return True
    origin = typing.get_origin(ann)
    if origin is typing.Union or origin is getattr(types, "UnionType", None):
        args = [a for a in typing.get_args(ann) if a is not type(None)]
        return len(args) == 1 and args[0] is str
    return False


def apply() -> None:
    global _APPLIED
    if _APPLIED:
        return
    from fastapi.dependencies import utils as _u
    from starlette.datastructures import FormData

    original = _u._get_multidict_value

    def _get_multidict_value(field, values, *args, **kwargs):
        if isinstance(values, FormData):
            alias = (args[0] if args else kwargs.get("alias")) or getattr(field, "alias", None)
            try:
                ann = field.field_info.annotation
            except AttributeError:
                ann = None
            if alias and _is_text_annotation(ann):
                raw = values.get(alias)
                if isinstance(raw, str) and raw == "":
                    return ""
        return original(field, values, *args, **kwargs)

    _u._get_multidict_value = _get_multidict_value
    _APPLIED = True
