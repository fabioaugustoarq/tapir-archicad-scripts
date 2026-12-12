#!/usr/bin/env python3
"""Simplificador de Malhas (Mesh) para Archicad via Tapir Add-On.

Interface gráfica interativa (Tkinter) com pré-visualização em tempo real
para reduzir a quantidade de pontos de Malhas no Archicad controlando a
tolerância geométrica (Douglas-Peucker 3D/2D + distância mínima).

Uso:
    python simplificar_malha.py
"""

from __future__ import annotations

import json
import math
import threading
import tkinter as tk
from dataclasses import dataclass
from tkinter import messagebox, ttk
from typing import Any
import urllib.error
import urllib.request


# ---------------------------------------------------------------------------
# Cliente HTTP direto para Archicad JSON API + Tapir Add-On
# ---------------------------------------------------------------------------

PORT_RANGE = range(19723, 19744)


class TapirError(RuntimeError):
    """Erro retornado pelo Archicad ou pelo Tapir Add-On."""


class ArchicadTapirHTTPClient:
    """Comunicação direta via HTTP JSON com o Archicad + Tapir Add-On."""

    def __init__(self, port: int = 19723, timeout: float = 30.0) -> None:
        self.port = port
        self.timeout = timeout

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def _post(self, payload: dict[str, Any], timeout: float | None = None) -> dict[str, Any]:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw)
        except urllib.error.URLError as exc:
            raise TapirError(f"Não foi possível conectar ao Archicad na porta {self.port}: {exc}") from exc
        except Exception as exc:
            raise TapirError(f"Erro na comunicação com Archicad (porta {self.port}): {exc}") from exc

    def is_alive(self, timeout: float = 0.6) -> bool:
        try:
            res = self._post({"command": "API.IsAlive"}, timeout=timeout)
            return bool(res.get("succeeded") and res.get("result", {}).get("isAlive"))
        except Exception:
            return False

    def execute_tapir(self, command_name: str, parameters: dict[str, Any] | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "command": "API.ExecuteAddOnCommand",
            "parameters": {
                "addOnCommandId": {
                    "commandNamespace": "TapirCommand",
                    "commandName": command_name,
                },
                "addOnCommandParameters": parameters or {},
            },
        }
        res = self._post(payload)
        if not res.get("succeeded", False):
            err = res.get("error", {})
            msg = err.get("message") if isinstance(err, dict) else str(err)
            raise TapirError(f"Falha em TapirCommand.{command_name}: {msg or res}")
        add_on_res = res.get("result", {}).get("addOnCommandResponse", {})
        if isinstance(add_on_res, dict) and "error" in add_on_res:
            err = add_on_res["error"]
            msg = err.get("message") if isinstance(err, dict) else str(err)
            raise TapirError(f"Erro em {command_name}: {msg}")
        return add_on_res

    def get_project_info(self) -> dict[str, Any]:
        return self.execute_tapir("GetProjectInfo")

    def get_selected_elements(self) -> list[str]:
        res = self.execute_tapir("GetSelectedElements")
        guids: list[str] = []
        for item in res.get("elements", []):
            guid = extract_guid(item)
            if guid:
                guids.append(guid)
        return guids

    def get_mesh_details(self, guids: list[str] | None = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "fields": ["elementId", "type", "id", "floorIndex", "layerIndex", "details"],
            "filter": {"types": ["Mesh"]},
        }
        if guids is not None:
            if not guids:
                return []
            params["elements"] = [{"elementId": {"guid": g}} for g in guids]
        res = self.execute_tapir("GetDetailsOfElements", params)
        meshes: list[dict[str, Any]] = []
        for elem in res.get("detailsOfElements", []):
            if elem.get("type") == "Mesh" and isinstance(elem.get("details"), dict):
                meshes.append(elem)
        return meshes

    def modify_meshes(self, meshes_data: list[dict[str, Any]]) -> dict[str, Any]:
        return self.execute_tapir("ModifyMeshes", {"meshesData": meshes_data})

    def create_meshes(self, meshes_data: list[dict[str, Any]]) -> dict[str, Any]:
        return self.execute_tapir("CreateMeshes", {"meshesData": meshes_data})


def discover_archicads() -> list[dict[str, Any]]:
    """Descobre instâncias ativas do Archicad com o Tapir Add-On."""
    found: list[dict[str, Any]] = []
    for port in PORT_RANGE:
        client = ArchicadTapirHTTPClient(port=port, timeout=1.5)
        if not client.is_alive(timeout=0.35):
            continue
        try:
            info = client.get_project_info()
            name = info.get("projectName") or info.get("projectPath") or f"Archicad :{port}"
            found.append({"port": port, "name": name, "info": info})
        except Exception:
            found.append({"port": port, "name": f"Archicad :{port} (sem Tapir?)", "info": {}})
    return found


def extract_guid(obj: Any) -> str | None:
    """Extrai o GUID independente do aninhamento retornado pelo Tapir."""
    if not isinstance(obj, dict):
        return None
    if isinstance(obj.get("guid"), str):
        return obj["guid"]
    inner = obj.get("elementId")
    if isinstance(inner, dict):
        return extract_guid(inner)
    return None


# ---------------------------------------------------------------------------
# Algoritmos de simplificação geométrica (3D / 2D)
# ---------------------------------------------------------------------------

Point3D = dict[str, float]


def _dist_sq(a: Point3D, b: Point3D, use_z: bool) -> float:
    dx = a["x"] - b["x"]
    dy = a["y"] - b["y"]
    if use_z:
        dz = a.get("z", 0.0) - b.get("z", 0.0)
        return dx * dx + dy * dy + dz * dz
    return dx * dx + dy * dy


def _point_segment_dist_sq(p: Point3D, a: Point3D, b: Point3D, use_z: bool) -> float:
    """Distância ao quadrado do ponto P ao segmento AB (em 3D ou 2D)."""
    vx = b["x"] - a["x"]
    vy = b["y"] - a["y"]
    wx = p["x"] - a["x"]
    wy = p["y"] - a["y"]

    if use_z:
        vz = b.get("z", 0.0) - a.get("z", 0.0)
        wz = p.get("z", 0.0) - a.get("z", 0.0)
        seg_len_sq = vx * vx + vy * vy + vz * vz
        if seg_len_sq <= 1e-18:
            return wx * wx + wy * wy + wz * wz
        t = (wx * vx + wy * vy + wz * vz) / seg_len_sq
        if t <= 0.0:
            return wx * wx + wy * wy + wz * wz
        if t >= 1.0:
            dx = p["x"] - b["x"]
            dy = p["y"] - b["y"]
            dz = p.get("z", 0.0) - b.get("z", 0.0)
            return dx * dx + dy * dy + dz * dz
        px = a["x"] + t * vx - p["x"]
        py = a["y"] + t * vy - p["y"]
        pz = a.get("z", 0.0) + t * vz - p.get("z", 0.0)
        return px * px + py * py + pz * pz

    seg_len_sq = vx * vx + vy * vy
    if seg_len_sq <= 1e-18:
        return wx * wx + wy * wy
    t = (wx * vx + wy * vy) / seg_len_sq
    if t <= 0.0:
        return wx * wx + wy * wy
    if t >= 1.0:
        dx = p["x"] - b["x"]
        dy = p["y"] - b["y"]
        return dx * dx + dy * dy
    px = a["x"] + t * vx - p["x"]
    py = a["y"] + t * vy - p["y"]
    return px * px + py * py


def _rdp_indices(points: list[Point3D], tolerance: float, use_z: bool) -> list[int]:
    """Ramer-Douglas-Peucker iterativo que retorna os índices mantidos."""
    n = len(points)
    if n <= 2 or tolerance <= 0.0:
        return list(range(n))

    tol_sq = tolerance * tolerance
    keep = [False] * n
    keep[0] = True
    keep[n - 1] = True

    stack: list[tuple[int, int]] = [(0, n - 1)]
    while stack:
        start, end = stack.pop()
        if end - start <= 1:
            continue
        a = points[start]
        b = points[end]
        max_d_sq = -1.0
        max_idx = -1
        for i in range(start + 1, end):
            d_sq = _point_segment_dist_sq(points[i], a, b, use_z)
            if d_sq > max_d_sq:
                max_d_sq = d_sq
                max_idx = i
        if max_d_sq > tol_sq and max_idx != -1:
            keep[max_idx] = True
            stack.append((start, max_idx))
            stack.append((max_idx, end))

    return [i for i, k in enumerate(keep) if k]


def _is_closed(points: list[Point3D], eps: float = 1e-6) -> bool:
    if len(points) < 3:
        return False
    a, b = points[0], points[-1]
    return (
        abs(a["x"] - b["x"]) <= eps
        and abs(a["y"] - b["y"]) <= eps
        and abs(a.get("z", 0.0) - b.get("z", 0.0)) <= eps
    )


def _filter_min_distance(
    points: list[Point3D],
    indices: list[int],
    min_dist: float,
    use_z: bool,
    pinned: set[int],
) -> list[int]:
    """Remove pontos consecutivos mais próximos que min_dist, preservando extremos e pinados."""
    if min_dist <= 0.0 or len(indices) <= 2:
        return indices
    min_d_sq = min_dist * min_dist
    result = [indices[0]]
    last_pt = points[indices[0]]
    for pos in range(1, len(indices) - 1):
        idx = indices[pos]
        if idx in pinned or _dist_sq(points[idx], last_pt, use_z) >= min_d_sq:
            result.append(idx)
            last_pt = points[idx]
    result.append(indices[-1])
    return result


def simplify_polyline(
    points: list[Point3D],
    tolerance_m: float,
    min_dist_m: float = 0.0,
    use_z: bool = True,
    pinned_indices: set[int] | None = None,
    min_vertices_if_closed: int = 3,
) -> tuple[list[Point3D], list[int]]:
    """Simplifica uma polilinha aberta ou fechada preservando índices pinados.

    Retorna (novos_pontos, indices_originais_mantidos).
    """
    n = len(points)
    if n <= 2:
        return [dict(p) for p in points], list(range(n))

    closed = _is_closed(points)
    pinned = set(pinned_indices or ())
    pinned.add(0)
    pinned.add(n - 1)

    # Se fechada sem pontos pinados internos, ancora o ponto mais distante de p[0]
    # para que o RDP divida o laço em dois arcos sem colapsar a geometria.
    if closed and len(pinned) == 2 and n > 3:
        far_idx = max(range(1, n - 1), key=lambda i: _dist_sq(points[0], points[i], use_z))
        pinned.add(far_idx)

    sorted_pins = sorted(i for i in pinned if 0 <= i < n)

    kept_indices: list[int] = []
    for seg_i in range(len(sorted_pins) - 1):
        a_idx = sorted_pins[seg_i]
        b_idx = sorted_pins[seg_i + 1]
        sub_pts = points[a_idx : b_idx + 1]
        local_kept = _rdp_indices(sub_pts, tolerance_m, use_z)
        global_kept = [a_idx + k for k in local_kept]
        if kept_indices and global_kept and kept_indices[-1] == global_kept[0]:
            kept_indices.extend(global_kept[1:])
        else:
            kept_indices.extend(global_kept)

    if min_dist_m > 0.0:
        kept_indices = _filter_min_distance(points, kept_indices, min_dist_m, use_z, pinned)

    # Garante que polígonos / curvas fechadas mantenham pelo menos 3 vértices distintos
    if closed:
        distinct = len(kept_indices) - 1
        if distinct < min_vertices_if_closed:
            # Fallback: pega o vértice mais distante da corda entre os dois atuais
            best_set = set(kept_indices)
            while len(best_set) - 1 < min_vertices_if_closed and len(best_set) < n:
                candidates = [i for i in range(1, n - 1) if i not in best_set]
                if not candidates:
                    break
                cur = sorted(best_set)
                best_i = max(
                    candidates,
                    key=lambda idx: min(_dist_sq(points[idx], points[c], use_z) for c in cur),
                )
                best_set.add(best_i)
            kept_indices = sorted(best_set)

    new_points = [dict(points[i]) for i in kept_indices]
    return new_points, kept_indices


def simplify_polygon_with_arcs(
    points: list[Point3D],
    arcs: list[dict[str, Any]] | None,
    tolerance_m: float,
    min_dist_m: float,
    use_z: bool,
) -> tuple[list[Point3D], list[dict[str, Any]]]:
    """Simplifica um polígono (contorno ou furo) preservando e remapeando arcos."""
    arcs = arcs or []
    pinned: set[int] = set()
    for arc in arcs:
        beg = arc.get("begIndex")
        end = arc.get("endIndex")
        if isinstance(beg, int):
            pinned.add(beg)
        if isinstance(end, int):
            pinned.add(end)

    new_pts, kept_indices = simplify_polyline(
        points=points,
        tolerance_m=tolerance_m,
        min_dist_m=min_dist_m,
        use_z=use_z,
        pinned_indices=pinned,
        min_vertices_if_closed=3,
    )

    index_map = {old_i: new_i for new_i, old_i in enumerate(kept_indices)}
    new_arcs: list[dict[str, Any]] = []
    for arc in arcs:
        beg = arc.get("begIndex")
        end = arc.get("endIndex")
        if beg in index_map and end in index_map:
            new_arcs.append(
                {
                    "begIndex": index_map[beg],
                    "endIndex": index_map[end],
                    "arcAngle": arc["arcAngle"],
                }
            )
    return new_pts, new_arcs


@dataclass
class SimplificationOptions:
    tolerance_cm: float = 5.0
    min_dist_cm: float = 0.0
    use_z: bool = True
    simplify_sublines: bool = True
    simplify_outline: bool = False
    simplify_holes: bool = False


@dataclass
class MeshStats:
    outline_pts: int
    hole_pts: int
    subline_count: int
    subline_pts: int

    @property
    def total_pts(self) -> int:
        return self.outline_pts + self.hole_pts + self.subline_pts


def compute_mesh_stats(details: dict[str, Any]) -> MeshStats:
    outline = details.get("polygonCoordinates") or []
    holes = details.get("holes") or []
    sublines = details.get("sublines") or []
    hole_pts = sum(len(h.get("polygonCoordinates") or []) for h in holes)
    sub_pts = sum(len(s.get("coordinates") or []) for s in sublines)
    return MeshStats(
        outline_pts=len(outline),
        hole_pts=hole_pts,
        subline_count=len(sublines),
        subline_pts=sub_pts,
    )


def simplify_mesh_details(
    details: dict[str, Any],
    opts: SimplificationOptions,
) -> dict[str, Any]:
    """Retorna uma cópia de `details` com a geometria simplificada segundo `opts`."""
    tol_m = max(0.0, opts.tolerance_cm) / 100.0
    min_d_m = max(0.0, opts.min_dist_cm) / 100.0

    new_details = dict(details)

    # 1. Contorno externo
    orig_outline = details.get("polygonCoordinates") or []
    orig_arcs = details.get("polygonArcs") or []
    if opts.simplify_outline and len(orig_outline) > 3:
        new_outline, new_arcs = simplify_polygon_with_arcs(
            orig_outline, orig_arcs, tol_m, min_d_m, opts.use_z
        )
        new_details["polygonCoordinates"] = new_outline
        new_details["polygonArcs"] = new_arcs
    else:
        new_details["polygonCoordinates"] = [dict(p) for p in orig_outline]
        new_details["polygonArcs"] = [dict(a) for a in orig_arcs]

    # 2. Furos
    orig_holes = details.get("holes") or []
    new_holes: list[dict[str, Any]] = []
    for hole in orig_holes:
        h_pts = hole.get("polygonCoordinates") or []
        h_arcs = hole.get("polygonArcs") or []
        if opts.simplify_holes and len(h_pts) > 3:
            s_pts, s_arcs = simplify_polygon_with_arcs(h_pts, h_arcs, tol_m, min_d_m, opts.use_z)
            entry: dict[str, Any] = {"polygonCoordinates": s_pts}
            if s_arcs:
                entry["polygonArcs"] = s_arcs
            new_holes.append(entry)
        else:
            entry = {"polygonCoordinates": [dict(p) for p in h_pts]}
            if h_arcs:
                entry["polygonArcs"] = [dict(a) for a in h_arcs]
            new_holes.append(entry)
    new_details["holes"] = new_holes

    # 3. Linhas de nível (sublines)
    orig_sublines = details.get("sublines") or []
    new_sublines: list[dict[str, Any]] = []
    for sub in orig_sublines:
        coords = sub.get("coordinates") or []
        if opts.simplify_sublines and len(coords) > 2:
            s_coords, _ = simplify_polyline(
                coords,
                tolerance_m=tol_m,
                min_dist_m=min_d_m,
                use_z=opts.use_z,
                min_vertices_if_closed=3,
            )
            new_sublines.append({"coordinates": s_coords})
        else:
            new_sublines.append({"coordinates": [dict(p) for p in coords]})
    new_details["sublines"] = new_sublines

    return new_details


def build_modify_payload(guid: str, simplified: dict[str, Any], opts: SimplificationOptions) -> dict[str, Any]:
    """Monta o item de `meshesData` para TapirCommand.ModifyMeshes."""
    mesh_data: dict[str, Any] = {}
    if opts.simplify_outline:
        mesh_data["polygonCoordinates"] = simplified["polygonCoordinates"]
        if simplified.get("polygonArcs"):
            mesh_data["polygonArcs"] = simplified["polygonArcs"]
    if opts.simplify_holes and simplified.get("holes") is not None:
        mesh_data["holes"] = simplified["holes"]
    if opts.simplify_sublines:
        mesh_data["sublines"] = simplified["sublines"]
    return {
        "elementId": {"guid": guid},
        "meshData": mesh_data,
    }


def build_create_payload(mesh_elem: dict[str, Any], simplified: dict[str, Any]) -> dict[str, Any]:
    """Monta o item de `meshesData` para TapirCommand.CreateMeshes (cópia)."""
    orig_id = mesh_elem.get("id") or "Malha"
    det = mesh_elem.get("details", {})

    data: dict[str, Any] = {
        "id": f"{orig_id}-SIMP",
        "polygonCoordinates": simplified["polygonCoordinates"],
    }
    if simplified.get("polygonArcs"):
        data["polygonArcs"] = simplified["polygonArcs"]
    if simplified.get("holes"):
        data["holes"] = simplified["holes"]
    if simplified.get("sublines"):
        data["sublines"] = simplified["sublines"]

    # Preserva atributos básicos da malha original
    for key in (
        "floorIndex",
        "level",
        "skirtType",
        "skirtLevel",
        "buildingMaterialId",
        "topMaterial",
        "sideMaterial",
        "bottomMaterial",
        "materialsChained",
        "visibility",
        "fillVisibility",
        "cutFillPen",
        "cutFillBackgroundPen",
        "sectionContourPen",
        "floorFill",
        "ridges",
        "showLines",
        "contourPen",
        "levelPen",
        "lineTypeIndex",
    ):
        val = det.get(key)
        if val is not None:
            data[key] = val

    if mesh_elem.get("layerIndex") is not None:
        data["layerIndex"] = mesh_elem["layerIndex"]

    return data


# ---------------------------------------------------------------------------
# Interface Gráfica (Tkinter)
# ---------------------------------------------------------------------------


class MeshSimplifierApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Simplificador de Malhas — Archicad Tapir")
        self.geometry("1160x740")
        self.minsize(920, 620)

        self.instances: list[dict[str, Any]] = []
        self.client: ArchicadTapirHTTPClient | None = None

        # Lista de malhas carregadas e backup original em memória (para restaurar)
        self.meshes: list[dict[str, Any]] = []
        self.original_snapshots: dict[str, dict[str, Any]] = {}
        self.active_mesh_index: int | None = None
        self.preview_simplified: dict[str, Any] | None = None

        # Estado de visualização (zoom/pan no canvas)
        self._canvas_zoom = 1.0
        self._canvas_pan_x = 0.0
        self._canvas_pan_y = 0.0
        self._drag_start: tuple[int, int] | None = None

        # Variáveis de controle
        self.var_instance = tk.StringVar()
        self.var_tolerance = tk.DoubleVar(value=5.0)
        self.var_tolerance_text = tk.StringVar(value="5.0")
        self.var_min_dist = tk.DoubleVar(value=0.0)
        self.var_min_dist_text = tk.StringVar(value="0.0")
        self.var_mode = tk.StringVar(value="3D")
        self.var_sublines = tk.BooleanVar(value=True)
        self.var_outline = tk.BooleanVar(value=False)
        self.var_holes = tk.BooleanVar(value=False)
        self.var_show_original = tk.BooleanVar(value=True)
        self.var_show_points = tk.BooleanVar(value=True)
        self.var_status = tk.StringVar(value="Pronto. Conectando ao Archicad...")

        self._style_ui()
        self._build_layout()
        self.after(150, self.refresh_archicads)

    def _style_ui(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("vista")
        except tk.TclError:
            pass
        style.configure("Header.TLabel", font=("Segoe UI", 10, "bold"))
        style.configure("StatBig.TLabel", font=("Segoe UI", 12, "bold"))
        style.configure("Accent.TButton", font=("Segoe UI", 9, "bold"))

    def _build_layout(self) -> None:
        # Barra superior: conexão com Archicad
        top = ttk.Frame(self, padding=(10, 8))
        top.pack(fill=tk.X)

        ttk.Label(top, text="Archicad:", style="Header.TLabel").pack(side=tk.LEFT, padx=(0, 6))
        self.combo_archicad = ttk.Combobox(
            top, textvariable=self.var_instance, state="readonly", width=42
        )
        self.combo_archicad.pack(side=tk.LEFT, padx=(0, 6))
        self.combo_archicad.bind("<<ComboboxSelected>>", self._on_instance_selected)

        ttk.Button(top, text="Reconectar", command=self.refresh_archicads).pack(side=tk.LEFT, padx=3)
        ttk.Separator(top, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=10)
        ttk.Button(
            top,
            text="Carregar Selecionada(s)",
            command=self.load_selected_meshes,
            style="Accent.TButton",
        ).pack(side=tk.LEFT, padx=3)
        ttk.Button(
            top, text="Listar Todas as Malhas", command=self.load_all_meshes
        ).pack(side=tk.LEFT, padx=3)

        ttk.Separator(self, orient=tk.HORIZONTAL).pack(fill=tk.X)

        # Corpo principal: painel esquerdo (lista + controles) e direito (preview)
        paned = ttk.PanedWindow(self, orient=tk.HORIZONTAL)
        paned.pack(fill=tk.BOTH, expand=True, padx=10, pady=8)

        left = ttk.Frame(paned, width=400)
        right = ttk.Frame(paned)
        paned.add(left, weight=0)
        paned.add(right, weight=1)

        # --- Painel Esquerdo: Lista de Malhas ---
        lf_list = ttk.LabelFrame(left, text="Malhas Carregadas", padding=6)
        lf_list.pack(fill=tk.BOTH, expand=True, pady=(0, 8))

        cols = ("id", "contorno", "sublinhas", "total")
        self.tree = ttk.Treeview(lf_list, columns=cols, show="headings", height=7, selectmode="extended")
        self.tree.heading("id", text="ID")
        self.tree.heading("contorno", text="Contorno")
        self.tree.heading("sublinhas", text="Sublinhas (pts)")
        self.tree.heading("total", text="Total pts")
        self.tree.column("id", width=115, anchor=tk.W)
        self.tree.column("contorno", width=70, anchor=tk.E)
        self.tree.column("sublinhas", width=105, anchor=tk.E)
        self.tree.column("total", width=75, anchor=tk.E)

        scroll_y = ttk.Scrollbar(lf_list, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll_y.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll_y.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.bind("<<TreeviewSelect>>", self._on_mesh_tree_select)

        # --- Painel Esquerdo: Parâmetros de Simplificação ---
        lf_params = ttk.LabelFrame(left, text="Ajustes de Simplificação", padding=10)
        lf_params.pack(fill=tk.X, pady=(0, 8))

        # Tolerância Douglas-Peucker
        row_tol = ttk.Frame(lf_params)
        row_tol.pack(fill=tk.X, pady=(0, 2))
        ttk.Label(row_tol, text="Tolerância (cm):", style="Header.TLabel").pack(side=tk.LEFT)
        ent_tol = ttk.Entry(row_tol, textvariable=self.var_tolerance_text, width=9, justify=tk.RIGHT)
        ent_tol.pack(side=tk.RIGHT)
        ent_tol.bind("<Return>", self._on_tolerance_entry)
        ent_tol.bind("<FocusOut>", self._on_tolerance_entry)

        self.scale_tol = ttk.Scale(
            lf_params,
            from_=0.0,
            to=200.0,
            variable=self.var_tolerance,
            command=self._on_tolerance_slider,
        )
        self.scale_tol.pack(fill=tk.X, pady=(0, 4))

        # Atalhos rápidos de tolerância
        presets = ttk.Frame(lf_params)
        presets.pack(fill=tk.X, pady=(0, 8))
        ttk.Label(presets, text="Rápido:").pack(side=tk.LEFT, padx=(0, 4))
        for val in (1, 2, 5, 10, 25, 50, 100):
            ttk.Button(
                presets,
                text=f"{val}cm",
                width=5,
                command=lambda v=val: self._set_tolerance(float(v)),
            ).pack(side=tk.LEFT, padx=1)

        # Distância mínima opcional
        row_min = ttk.Frame(lf_params)
        row_min.pack(fill=tk.X, pady=(4, 2))
        ttk.Label(row_min, text="Distância mínima entre pontos (cm):").pack(side=tk.LEFT)
        ent_min = ttk.Entry(row_min, textvariable=self.var_min_dist_text, width=9, justify=tk.RIGHT)
        ent_min.pack(side=tk.RIGHT)
        ent_min.bind("<Return>", self._on_min_dist_entry)
        ent_min.bind("<FocusOut>", self._on_min_dist_entry)

        self.scale_min = ttk.Scale(
            lf_params,
            from_=0.0,
            to=300.0,
            variable=self.var_min_dist,
            command=self._on_min_dist_slider,
        )
        self.scale_min.pack(fill=tk.X, pady=(0, 8))

        # Modo 3D / 2D
        row_mode = ttk.Frame(lf_params)
        row_mode.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(row_mode, text="Cálculo de desvio:").pack(side=tk.LEFT, padx=(0, 8))
        ttk.Radiobutton(
            row_mode, text="3D (X, Y, Z)", value="3D", variable=self.var_mode, command=self._update_preview
        ).pack(side=tk.LEFT, padx=4)
        ttk.Radiobutton(
            row_mode, text="2D (apenas XY)", value="2D", variable=self.var_mode, command=self._update_preview
        ).pack(side=tk.LEFT, padx=4)

        # Checkboxes do que simplificar
        ttk.Checkbutton(
            lf_params,
            text="Simplificar linhas de nível (sublines)",
            variable=self.var_sublines,
            command=self._update_preview,
        ).pack(anchor=tk.W, pady=1)
        ttk.Checkbutton(
            lf_params,
            text="Simplificar contorno externo (preserva arcos)",
            variable=self.var_outline,
            command=self._update_preview,
        ).pack(anchor=tk.W, pady=1)
        ttk.Checkbutton(
            lf_params,
            text="Simplificar furos (preserva arcos)",
            variable=self.var_holes,
            command=self._update_preview,
        ).pack(anchor=tk.W, pady=1)

        # --- Painel Esquerdo: Estatísticas ---
        lf_stats = ttk.LabelFrame(left, text="Resultado Estimado (Malha Ativa)", padding=8)
        lf_stats.pack(fill=tk.X, pady=(0, 8))

        self.lbl_stat_orig = ttk.Label(lf_stats, text="Original: —")
        self.lbl_stat_orig.pack(anchor=tk.W)
        self.lbl_stat_new = ttk.Label(lf_stats, text="Simplificada: —")
        self.lbl_stat_new.pack(anchor=tk.W)
        self.lbl_stat_reduction = ttk.Label(lf_stats, text="Redução: —", style="StatBig.TLabel", foreground="#0a7a3d")
        self.lbl_stat_reduction.pack(anchor=tk.W, pady=(4, 0))

        # --- Painel Esquerdo: Ações ---
        actions = ttk.Frame(left)
        actions.pack(fill=tk.X)

        self.btn_apply = ttk.Button(
            actions,
            text="Aplicar na Malha (Archicad)",
            style="Accent.TButton",
            command=self.apply_to_archicad,
        )
        self.btn_apply.pack(fill=tk.X, pady=(0, 4))

        row_act2 = ttk.Frame(actions)
        row_act2.pack(fill=tk.X)
        self.btn_copy = ttk.Button(
            row_act2, text="Criar Cópia Simplificada", command=self.create_copy_in_archicad
        )
        self.btn_copy.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 3))
        self.btn_restore = ttk.Button(
            row_act2, text="Restaurar Original", command=self.restore_original
        )
        self.btn_restore.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(3, 0))

        # --- Painel Direito: Pré-visualização 2D ---
        prev_bar = ttk.Frame(right)
        prev_bar.pack(fill=tk.X, pady=(0, 4))
        ttk.Label(prev_bar, text="Pré-visualização em Planta", style="Header.TLabel").pack(side=tk.LEFT)
        ttk.Button(prev_bar, text="Enquadrar (Reset)", command=self._reset_view).pack(side=tk.RIGHT)
        ttk.Checkbutton(
            prev_bar, text="Mostrar pontos", variable=self.var_show_points, command=self._draw_canvas
        ).pack(side=tk.RIGHT, padx=6)
        ttk.Checkbutton(
            prev_bar, text="Mostrar original", variable=self.var_show_original, command=self._draw_canvas
        ).pack(side=tk.RIGHT, padx=6)

        self.canvas = tk.Canvas(right, bg="#181b20", highlightthickness=1, highlightbackground="#333842")
        self.canvas.pack(fill=tk.BOTH, expand=True)
        self.canvas.bind("<Configure>", lambda _e: self._draw_canvas())
        self.canvas.bind("<MouseWheel>", self._on_canvas_wheel)
        self.canvas.bind("<ButtonPress-1>", self._on_canvas_drag_start)
        self.canvas.bind("<B1-Motion>", self._on_canvas_drag_move)
        self.canvas.bind("<ButtonRelease-1>", self._on_canvas_drag_end)

        legend = ttk.Label(
            right,
            text="Legenda:  Cinza = Original   |   Ciano = Contorno simplificado   |   Verde = Linhas de nível simplificadas   |   Scroll = Zoom, Arrastar = Mover",
            foreground="#555555",
        )
        legend.pack(anchor=tk.W, pady=(4, 0))

        # Barra de status inferior
        status_bar = ttk.Label(self, textvariable=self.var_status, relief=tk.SUNKEN, anchor=tk.W, padding=(8, 3))
        status_bar.pack(fill=tk.X, side=tk.BOTTOM)

    # -----------------------------------------------------------------------
    # Conexão e carregamento de Malhas
    # -----------------------------------------------------------------------

    def _run_bg(self, fn, on_done) -> None:
        def worker() -> None:
            try:
                result = fn()
                self.after(0, lambda: on_done(result, None))
            except Exception as exc:
                self.after(0, lambda: on_done(None, exc))

        threading.Thread(target=worker, daemon=True).start()

    def refresh_archicads(self) -> None:
        self.var_status.set("Procurando instâncias ativas do Archicad...")

        def done(instances, err) -> None:
            if err:
                self.var_status.set(f"Erro ao procurar Archicad: {err}")
                return
            self.instances = instances or []
            labels = [f"{inst['name']} (porta {inst['port']})" for inst in self.instances]
            self.combo_archicad["values"] = labels
            if self.instances:
                self.combo_archicad.current(0)
                self.client = ArchicadTapirHTTPClient(port=self.instances[0]["port"])
                self.var_status.set(
                    f"Conectado a {self.instances[0]['name']} (porta {self.instances[0]['port']}). "
                    "Selecione uma Malha no Archicad e clique em 'Carregar Selecionada(s)' ou 'Listar Todas'."
                )
            else:
                self.client = None
                self.var_instance.set("")
                self.var_status.set(
                    "Nenhum Archicad com Tapir encontrado nas portas 19723–19743. Abra o Archicad e clique em Reconectar."
                )

        self._run_bg(discover_archicads, done)

    def _on_instance_selected(self, _event=None) -> None:
        idx = self.combo_archicad.current()
        if 0 <= idx < len(self.instances):
            port = self.instances[idx]["port"]
            self.client = ArchicadTapirHTTPClient(port=port)
            self.var_status.set(f"Conectado à porta {port} ({self.instances[idx]['name']}).")

    def _ensure_client(self) -> ArchicadTapirHTTPClient | None:
        if self.client is None:
            messagebox.showwarning("Archicad não conectado", "Nenhuma instância do Archicad conectada.")
            return None
        return self.client

    def load_selected_meshes(self) -> None:
        client = self._ensure_client()
        if not client:
            return
        self.var_status.set("Lendo elementos selecionados no Archicad...")

        def task():
            guids = client.get_selected_elements()
            if not guids:
                return []
            return client.get_mesh_details(guids)

        def done(meshes, err):
            if err:
                messagebox.showerror("Erro ao carregar seleção", str(err))
                self.var_status.set(f"Erro: {err}")
                return
            if not meshes:
                self.var_status.set("Nenhuma Malha selecionada no Archicad.")
                messagebox.showinfo(
                    "Nenhuma Malha selecionada",
                    "Selecione uma ou mais Malhas no Archicad (ou clique em 'Listar Todas as Malhas').",
                )
                return
            self._populate_meshes(meshes)

        self._run_bg(task, done)

    def load_all_meshes(self) -> None:
        client = self._ensure_client()
        if not client:
            return
        self.var_status.set("Carregando todas as Malhas do projeto...")

        def done(meshes, err):
            if err:
                messagebox.showerror("Erro ao listar Malhas", str(err))
                self.var_status.set(f"Erro: {err}")
                return
            if not meshes:
                self.var_status.set("Nenhuma Malha encontrada no projeto atual.")
                messagebox.showinfo("Sem Malhas", "Nenhuma Malha foi encontrada na vista/planta atual.")
                return
            self._populate_meshes(meshes)

        self._run_bg(lambda: client.get_mesh_details(None), done)

    def _populate_meshes(self, meshes: list[dict[str, Any]]) -> None:
        self.meshes = meshes
        for m in meshes:
            guid = extract_guid(m)
            if guid and guid not in self.original_snapshots:
                self.original_snapshots[guid] = json.loads(json.dumps(m["details"]))

        self.tree.delete(*self.tree.get_children())
        for i, m in enumerate(meshes):
            st = compute_mesh_stats(m["details"])
            self.tree.insert(
                "",
                tk.END,
                iid=str(i),
                values=(
                    m.get("id") or f"Malha {i+1}",
                    f"{st.outline_pts:,}".replace(",", "."),
                    f"{st.subline_count} ({st.subline_pts:,})".replace(",", "."),
                    f"{st.total_pts:,}".replace(",", "."),
                ),
            )

        if meshes:
            # Seleciona automaticamente a malha com mais pontos
            heaviest_idx = max(range(len(meshes)), key=lambda i: compute_mesh_stats(meshes[i]["details"]).total_pts)
            self.tree.selection_set(str(heaviest_idx))
            self.tree.see(str(heaviest_idx))
            self.active_mesh_index = heaviest_idx
            self._reset_view(redraw=False)
            self._update_preview()
            self.var_status.set(f"{len(meshes)} malha(s) carregada(s). Ajuste a tolerância e veja o preview.")

    def _on_mesh_tree_select(self, _event=None) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        idx = int(sel[0])
        if idx != self.active_mesh_index:
            self.active_mesh_index = idx
            self._reset_view(redraw=False)
            self._update_preview()

    # -----------------------------------------------------------------------
    # Controles de Tolerância e Preview
    # -----------------------------------------------------------------------

    def _current_options(self) -> SimplificationOptions:
        return SimplificationOptions(
            tolerance_cm=max(0.0, float(self.var_tolerance.get())),
            min_dist_cm=max(0.0, float(self.var_min_dist.get())),
            use_z=(self.var_mode.get() == "3D"),
            simplify_sublines=bool(self.var_sublines.get()),
            simplify_outline=bool(self.var_outline.get()),
            simplify_holes=bool(self.var_holes.get()),
        )

    def _set_tolerance(self, val: float) -> None:
        val = max(0.0, val)
        self.var_tolerance.set(min(val, 200.0))
        self.var_tolerance_text.set(f"{val:.2f}".rstrip("0").rstrip("."))
        # Permite digitar valores acima de 200cm mantendo o valor real
        self._effective_tol_cm = val
        self._update_preview()

    def _on_tolerance_slider(self, value_str: str) -> None:
        val = round(float(value_str), 2)
        self._effective_tol_cm = val
        self.var_tolerance_text.set(f"{val:.2f}".rstrip("0").rstrip("."))
        self._update_preview()

    def _on_tolerance_entry(self, _event=None) -> None:
        raw = self.var_tolerance_text.get().replace(",", ".").strip()
        try:
            val = max(0.0, float(raw))
        except ValueError:
            return
        self._effective_tol_cm = val
        self.var_tolerance.set(min(val, 200.0))
        self._update_preview()

    def _on_min_dist_slider(self, value_str: str) -> None:
        val = round(float(value_str), 1)
        self._effective_min_dist_cm = val
        self.var_min_dist_text.set(f"{val:.1f}".rstrip("0").rstrip("."))
        self._update_preview()

    def _on_min_dist_entry(self, _event=None) -> None:
        raw = self.var_min_dist_text.get().replace(",", ".").strip()
        try:
            val = max(0.0, float(raw))
        except ValueError:
            return
        self._effective_min_dist_cm = val
        self.var_min_dist.set(min(val, 300.0))
        self._update_preview()

    def _get_effective_options(self) -> SimplificationOptions:
        opts = self._current_options()
        if hasattr(self, "_effective_tol_cm"):
            opts.tolerance_cm = self._effective_tol_cm
        if hasattr(self, "_effective_min_dist_cm"):
            opts.min_dist_cm = self._effective_min_dist_cm
        return opts

    def _update_preview(self) -> None:
        if self.active_mesh_index is None or self.active_mesh_index >= len(self.meshes):
            self.preview_simplified = None
            self._draw_canvas()
            return

        mesh = self.meshes[self.active_mesh_index]
        orig = mesh["details"]
        opts = self._get_effective_options()
        simp = simplify_mesh_details(orig, opts)
        self.preview_simplified = simp

        st_orig = compute_mesh_stats(orig)
        st_new = compute_mesh_stats(simp)
        diff = st_orig.total_pts - st_new.total_pts
        pct = (diff / st_orig.total_pts * 100.0) if st_orig.total_pts > 0 else 0.0

        self.lbl_stat_orig.config(
            text=f"Original: {st_orig.total_pts:,} pts  (contorno: {st_orig.outline_pts}, sublinhas: {st_orig.subline_pts:,})".replace(",", ".")
        )
        self.lbl_stat_new.config(
            text=f"Simplificada: {st_new.total_pts:,} pts  (contorno: {st_new.outline_pts}, sublinhas: {st_new.subline_pts:,})".replace(",", ".")
        )
        self.lbl_stat_reduction.config(
            text=f"Redução: -{pct:.1f}%  (-{diff:,} pontos)".replace(",", ".")
        )

        self._draw_canvas()

    # -----------------------------------------------------------------------
    # Renderização no Canvas 2D (com zoom e pan)
    # -----------------------------------------------------------------------

    def _reset_view(self, redraw: bool = True) -> None:
        self._canvas_zoom = 1.0
        self._canvas_pan_x = 0.0
        self._canvas_pan_y = 0.0
        if redraw:
            self._draw_canvas()

    def _on_canvas_wheel(self, event) -> None:
        factor = 1.15 if event.delta > 0 else 1.0 / 1.15
        self._canvas_zoom = max(0.2, min(40.0, self._canvas_zoom * factor))
        self._draw_canvas()

    def _on_canvas_drag_start(self, event) -> None:
        self._drag_start = (event.x, event.y)

    def _on_canvas_drag_move(self, event) -> None:
        if self._drag_start is None:
            return
        dx = event.x - self._drag_start[0]
        dy = event.y - self._drag_start[1]
        self._drag_start = (event.x, event.y)
        self._canvas_pan_x += dx
        self._canvas_pan_y += dy
        self._draw_canvas()

    def _on_canvas_drag_end(self, _event) -> None:
        self._drag_start = None

    def _draw_canvas(self) -> None:
        c = self.canvas
        c.delete("all")
        w = c.winfo_width()
        h = c.winfo_height()
        if w < 20 or h < 20:
            return

        if self.active_mesh_index is None or self.active_mesh_index >= len(self.meshes):
            c.create_text(
                w / 2,
                h / 2,
                text="Carregue uma Malha do Archicad para visualizar",
                fill="#8a93a2",
                font=("Segoe UI", 11),
            )
            return

        orig = self.meshes[self.active_mesh_index]["details"]
        simp = self.preview_simplified or orig

        # Calcula bounding box da malha original
        xs: list[float] = []
        ys: list[float] = []
        for p in orig.get("polygonCoordinates") or []:
            xs.append(p["x"])
            ys.append(p["y"])
        for sub in orig.get("sublines") or []:
            for p in sub.get("coordinates") or []:
                xs.append(p["x"])
                ys.append(p["y"])

        if not xs or not ys:
            return

        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        span_x = max(max_x - min_x, 1e-6)
        span_y = max(max_y - min_y, 1e-6)

        pad = 28.0
        base_scale = min((w - 2 * pad) / span_x, (h - 2 * pad) / span_y)
        scale = base_scale * self._canvas_zoom
        cx_world = (min_x + max_x) / 2.0
        cy_world = (min_y + max_y) / 2.0
        cx_scr = w / 2.0 + self._canvas_pan_x
        cy_scr = h / 2.0 + self._canvas_pan_y

        def to_screen(p: Point3D) -> tuple[float, float]:
            sx = cx_scr + (p["x"] - cx_world) * scale
            sy = cy_scr - (p["y"] - cy_world) * scale
            return sx, sy

        def draw_poly(pts: list[Point3D], color: str, width: float = 1.0, show_nodes: bool = False, node_color: str = "#ffffff") -> None:
            if not pts:
                return
            if len(pts) == 1:
                x, y = to_screen(pts[0])
                c.create_oval(x - 2.5, y - 2.5, x + 2.5, y + 2.5, fill=node_color, outline="")
                return
            flat: list[float] = []
            for p in pts:
                x, y = to_screen(p)
                flat.append(x)
                flat.append(y)
            c.create_line(*flat, fill=color, width=width)
            if show_nodes:
                r = 2.0
                for i in range(0, len(flat), 2):
                    x, y = flat[i], flat[i + 1]
                    c.create_rectangle(x - r, y - r, x + r, y + r, fill=node_color, outline="")

        # 1. Camada original (cinza)
        if self.var_show_original.get():
            draw_poly(orig.get("polygonCoordinates") or [], "#555d6b", width=1.2)
            for hole in orig.get("holes") or []:
                draw_poly(hole.get("polygonCoordinates") or [], "#555d6b", width=1.0)
            for sub in orig.get("sublines") or []:
                draw_poly(sub.get("coordinates") or [], "#464d59", width=1.0)

        # 2. Camada simplificada
        show_pts = bool(self.var_show_points.get())
        draw_poly(simp.get("polygonCoordinates") or [], "#4cc9f0", width=1.8, show_nodes=show_pts, node_color="#90e0ef")
        for hole in simp.get("holes") or []:
            draw_poly(hole.get("polygonCoordinates") or [], "#f77f00", width=1.5, show_nodes=show_pts, node_color="#fcbf49")
        for sub in simp.get("sublines") or []:
            draw_poly(sub.get("coordinates") or [], "#2ec4b6", width=1.4, show_nodes=show_pts, node_color="#cbf3f0")

    # -----------------------------------------------------------------------
    # Escrita no Archicad (Aplicar / Criar Cópia / Restaurar)
    # -----------------------------------------------------------------------

    def _selected_mesh_indices(self) -> list[int]:
        sel = self.tree.selection()
        if sel:
            return [int(s) for s in sel]
        if self.active_mesh_index is not None:
            return [self.active_mesh_index]
        return []

    def apply_to_archicad(self) -> None:
        client = self._ensure_client()
        if not client:
            return
        indices = self._selected_mesh_indices()
        if not indices:
            messagebox.showinfo("Nenhuma Malha", "Selecione ao menos uma Malha na lista.")
            return

        opts = self._get_effective_options()
        if not (opts.simplify_sublines or opts.simplify_outline or opts.simplify_holes):
            messagebox.showwarning("Nada selecionado", "Marque ao menos uma opção de simplificação (sublinhas, contorno ou furos).")
            return

        payloads: list[dict[str, Any]] = []
        updated_details: dict[int, dict[str, Any]] = {}
        total_before = 0
        total_after = 0

        for idx in indices:
            mesh = self.meshes[idx]
            guid = extract_guid(mesh)
            if not guid:
                continue
            st_before = compute_mesh_stats(mesh["details"])
            simp = simplify_mesh_details(mesh["details"], opts)
            st_after = compute_mesh_stats(simp)
            total_before += st_before.total_pts
            total_after += st_after.total_pts
            payloads.append(build_modify_payload(guid, simp, opts))
            updated_details[idx] = simp

        if not payloads:
            return

        self.var_status.set(f"Aplicando simplificação em {len(payloads)} malha(s) no Archicad...")
        self.btn_apply.config(state=tk.DISABLED)

        def done(res, err):
            self.btn_apply.config(state=tk.NORMAL)
            if err:
                messagebox.showerror("Erro ao modificar Malha", str(err))
                self.var_status.set(f"Erro: {err}")
                return

            # Atualiza estado local e tabela
            for idx, simp in updated_details.items():
                self.meshes[idx]["details"] = simp
                st = compute_mesh_stats(simp)
                m = self.meshes[idx]
                self.tree.item(
                    str(idx),
                    values=(
                        m.get("id") or f"Malha {idx+1}",
                        f"{st.outline_pts:,}".replace(",", "."),
                        f"{st.subline_count} ({st.subline_pts:,})".replace(",", "."),
                        f"{st.total_pts:,}".replace(",", "."),
                    ),
                )
            self._update_preview()
            diff = total_before - total_after
            pct = (diff / total_before * 100.0) if total_before > 0 else 0.0
            self.var_status.set(
                f"Concluído! {len(payloads)} malha(s) atualizada(s): {total_before:,} → {total_after:,} pts (-{pct:.1f}%). Use Ctrl+Z no Archicad ou 'Restaurar Original' se desejar desfazer.".replace(",", ".")
            )

        self._run_bg(lambda: client.modify_meshes(payloads), done)

    def create_copy_in_archicad(self) -> None:
        client = self._ensure_client()
        if not client:
            return
        indices = self._selected_mesh_indices()
        if not indices:
            messagebox.showinfo("Nenhuma Malha", "Selecione ao menos uma Malha na lista.")
            return

        opts = self._get_effective_options()
        payloads: list[dict[str, Any]] = []
        for idx in indices:
            mesh = self.meshes[idx]
            simp = simplify_mesh_details(mesh["details"], opts)
            payloads.append(build_create_payload(mesh, simp))

        self.var_status.set(f"Criando {len(payloads)} cópia(s) simplificada(s) no Archicad...")
        self.btn_copy.config(state=tk.DISABLED)

        def done(res, err):
            self.btn_copy.config(state=tk.NORMAL)
            if err:
                messagebox.showerror("Erro ao criar cópia", str(err))
                self.var_status.set(f"Erro: {err}")
                return
            self.var_status.set(
                f"Cópia(s) criada(s) no Archicad com sufixo '-SIMP' ({len(payloads)} malha(s))."
            )

        self._run_bg(lambda: client.create_meshes(payloads), done)

    def restore_original(self) -> None:
        client = self._ensure_client()
        if not client:
            return
        indices = self._selected_mesh_indices()
        if not indices:
            return

        payloads: list[dict[str, Any]] = []
        restored_map: dict[int, dict[str, Any]] = {}
        for idx in indices:
            mesh = self.meshes[idx]
            guid = extract_guid(mesh)
            if not guid or guid not in self.original_snapshots:
                continue
            orig = json.loads(json.dumps(self.original_snapshots[guid]))
            mesh_data: dict[str, Any] = {
                "polygonCoordinates": orig.get("polygonCoordinates") or [],
                "sublines": orig.get("sublines") or [],
                "holes": orig.get("holes") or [],
            }
            if orig.get("polygonArcs"):
                mesh_data["polygonArcs"] = orig["polygonArcs"]
            payloads.append({"elementId": {"guid": guid}, "meshData": mesh_data})
            restored_map[idx] = orig

        if not payloads:
            return

        self.var_status.set("Restaurando geometria original no Archicad...")
        self.btn_restore.config(state=tk.DISABLED)

        def done(_res, err):
            self.btn_restore.config(state=tk.NORMAL)
            if err:
                messagebox.showerror("Erro ao restaurar", str(err))
                self.var_status.set(f"Erro: {err}")
                return
            for idx, orig in restored_map.items():
                self.meshes[idx]["details"] = orig
                st = compute_mesh_stats(orig)
                m = self.meshes[idx]
                self.tree.item(
                    str(idx),
                    values=(
                        m.get("id") or f"Malha {idx+1}",
                        f"{st.outline_pts:,}".replace(",", "."),
                        f"{st.subline_count} ({st.subline_pts:,})".replace(",", "."),
                        f"{st.total_pts:,}".replace(",", "."),
                    ),
                )
            self._update_preview()
            self.var_status.set(f"Geometria original restaurada para {len(payloads)} malha(s).")

        self._run_bg(lambda: client.modify_meshes(payloads), done)


def main() -> None:
    app = MeshSimplifierApp()
    app.mainloop()


if __name__ == "__main__":
    main()
