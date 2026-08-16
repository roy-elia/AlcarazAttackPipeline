"""Static integrity checks over services/renderer.py itself.

A function nothing calls is never imported, never executed and never covered, so
a name it references can be deleted out from under it and every test still
passes. That is exactly how ``_watermark_grown_boundary`` came to sit in the
class for months calling a ``_watermark_best_offset`` that no longer existed:
the commit that replaced the scoring model deleted the helper and both call
sites of the method, but left the method body behind.

Pyflakes catches this as F821, and CI runs ruff - but only once the branch
reaches a remote that runs CI. This module makes the same guarantee a test, so
the tree fails locally on the next `pytest` rather than on a push that may be
weeks away.
"""

from __future__ import annotations

import builtins
import dis
import inspect
import types
from collections.abc import Iterator

import services.renderer as renderer_module

# The walk currently reaches 66 functions. A floor well under that still catches
# the failure mode where it stops finding anything - a refactor to a different
# container, say - and the test starts passing vacuously.
_MINIMUM_FUNCTIONS_INSPECTED = 40


def _code_objects(code: types.CodeType) -> Iterator[types.CodeType]:
    """Yield ``code`` and every code object nested inside it.

    Comprehensions, generator expressions, lambdas and closures each compile to
    their own code object, so a bad global reference inside one is invisible
    unless the walk recurses.
    """

    yield code
    for const in code.co_consts:
        if isinstance(const, types.CodeType):
            yield from _code_objects(const)


def _defined_functions(
    namespace: dict[str, object], prefix: str = ""
) -> Iterator[tuple[str, types.FunctionType]]:
    """Yield ``(label, function)`` for functions reachable from ``namespace``.

    Unwraps ``staticmethod``/``classmethod`` descriptors and ``functools.wraps``
    decorators so a decorated method is inspected as the function the author
    actually wrote, and descends one level into classes defined in the module.
    """

    for name, value in namespace.items():
        if isinstance(value, (staticmethod, classmethod)):
            value = value.__func__
        if isinstance(value, types.FunctionType):
            yield f"{prefix}{name}", inspect.unwrap(value)
        elif isinstance(value, property):
            for accessor in (value.fget, value.fset, value.fdel):
                if isinstance(accessor, types.FunctionType):
                    yield f"{prefix}{name}", inspect.unwrap(accessor)
        elif (
            not prefix
            and isinstance(value, type)
            and value.__module__ == renderer_module.__name__
        ):
            yield from _defined_functions(dict(vars(value)), f"{name}.")


def test_every_global_the_renderer_references_is_actually_defined() -> None:
    """No function in the module may call a name the module does not define.

    This runs over every function, not just the ones some test happens to
    exercise, so an unreachable body cannot hide a deleted dependency. The check
    reads ``LOAD_GLOBAL`` off the compiled bytecode rather than the source, so
    locals, parameters, closures and attribute access cannot be mistaken for a
    module-level lookup, and ``from __future__ import annotations`` means type
    annotations are strings that never emit a load at all.
    """

    undefined: list[str] = []
    inspected = 0

    for label, function in _defined_functions(dict(vars(renderer_module))):
        # Decorators from the standard library (``@asynccontextmanager``) and
        # methods the compiler synthesises (``@dataclass`` __repr__) resolve
        # their globals in another module's namespace, where names this module
        # has never heard of are perfectly legitimate.
        if function.__globals__ is not renderer_module.__dict__:
            continue
        inspected += 1
        for code in _code_objects(function.__code__):
            for instruction in dis.get_instructions(code):
                if instruction.opname != "LOAD_GLOBAL":
                    continue
                name = instruction.argval
                if name in function.__globals__ or hasattr(builtins, name):
                    continue
                undefined.append(f"{label} references undefined {name!r}")

    assert not undefined, "\n".join(sorted(set(undefined)))
    assert inspected >= _MINIMUM_FUNCTIONS_INSPECTED, (
        f"only inspected {inspected} functions; the walk is missing whole "
        "categories and would pass without checking anything"
    )
