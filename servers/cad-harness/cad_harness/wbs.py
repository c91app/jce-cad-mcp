"""Pure-Python optional JCE WBS naming validator (zero SQLite / naming_db side effects).

Grammar (from fusion-db Constitution Principle IV):
  <Maquina>_<Zona><000>_<Tipo>[_<Liga>][_<Texto>]
Example:
  M1_A100_CH_INOX_Base
  JCE_Z010_TB_GALV_Poste
"""
from __future__ import annotations

import re

VALID_TIPOS = {
    "CH", "TB", "BR", "CT", "VG", "CL", "PC", "MONT", "VC", "VR", "CMP", "SUP", "PL", "BL",
}
VALID_LIGAS = {"ACO", "INOX", "GALV", "ALU", "ALUMINIO", "S235", "S275", "S355"}

_WBS_RE = re.compile(
    r"^(?P<maquina>[A-Za-z0-9]{1,12})_"
    r"(?P<zona>[A-Za-z]{1,4})(?P<num>\d{3})_"
    r"(?P<tipo>[A-Za-z]{2,5})"
    r"(?:_(?P<rest>[A-Za-z0-9_]+))?$"
)


def validate_wbs_name(name: str) -> tuple[bool, str]:
    """Validate an optional JCE WBS component name. Returns (is_valid, reason)."""
    s = (name or "").strip()
    m = _WBS_RE.match(s)
    if not m:
        return (
            False,
            f"'{s}' does not match JCE WBS grammar <Maquina>_<Zona><000>_<Tipo>[_<Liga>][_<Texto>]",
        )
    tipo = m.group("tipo").upper()
    if tipo not in VALID_TIPOS:
        return False, f"'{s}' has unknown WBS <Tipo> '{tipo}' (expected one of {sorted(VALID_TIPOS)})"
    return True, "ok"
