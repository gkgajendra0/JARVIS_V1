"""Keep comtypes' generated wrappers out of the installed Python environment."""

from __future__ import annotations

import os

COMTYPES_GEN_DIR_ENV = "JARVIS_COMTYPES_GEN_DIR"


def configure_comtypes_gen_dir() -> str | None:
    """Redirect comtypes' generated type-library wrappers to a lab directory.

    By default comtypes writes ``comtypes/gen/*.py`` inside the installed Python
    environment (observed 12 Dec: the lab's UIA prewarm modified the production
    interpreter's site-packages). When ``JARVIS_COMTYPES_GEN_DIR`` is set, the
    wrappers are generated and imported from that directory instead. Unset keeps
    the comtypes default (no production behaviour change).
    """

    target = os.environ.get(COMTYPES_GEN_DIR_ENV, "").strip()
    if not target:
        return None
    path = os.path.abspath(target)
    os.makedirs(path, exist_ok=True)
    init = os.path.join(path, "__init__.py")
    if not os.path.exists(init):
        with open(init, "w", encoding="utf-8") as handle:
            handle.write("# comtypes generated wrappers (JARVIS lab cache)\n")
    import comtypes.client
    import comtypes.gen

    comtypes.client.gen_dir = path
    if path not in comtypes.gen.__path__:
        comtypes.gen.__path__.insert(0, path)
    return path
