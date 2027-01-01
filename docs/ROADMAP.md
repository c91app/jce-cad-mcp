# Roadmap

Planned servers, ordered by readiness. Each one follows [MCP_SERVER_STANDARDS.md](MCP_SERVER_STANDARDS.md).

| Server | Purpose | Runtime |
| :--- | :--- | :--- |
| `cad-harness` | Fusion 3D build / verify / detail pipeline | Host (Fusion GUI add-in on `localhost:9100`) |
| `catalog-bom` | Read-only BOM, where-used, and steel-profile lookup over a SQLite catalog; guarded writes later (`dry_run` + backup) | Pure Python, Docker-ready |
| `dxf-nesting` | Flat-pattern DXF and 1D/2D nesting plans | Pure Python, Docker-ready |
| `drawing-harness` | 2D manufacturing drawings with balloons, BOM tables and gated PDF release | Host (SolidCraft or Fusion) |
| `headless-cad` | Build123d / CadQuery recipe runner and STEP/STL/DXF conversion | Docker (Linux) |

## Cross-server work
- One shared catalog file for the steel profile data used by several servers.
- A Docker MCP Gateway catalog so one client connection reaches every server.
- CI gate on every server: `py_compile`, unit tests, `doctor --offline`, and a packaging leak scan.
