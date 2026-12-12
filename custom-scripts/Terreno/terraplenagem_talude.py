#!/usr/bin/env python3
"""Terraplenagem com Taludes (Corte e Aterro) para Archicad via Tapir Add-On.

Interface gráfica interativa (Tkinter) que ajusta uma Malha (Mesh) do Archicad
para nivelar o terreno com uma Laje (Slab) selecionada, gerando platô, taludes
de corte/aterro e bermas intermediárias com base em parâmetros normativos:
  - ABNT NBR 11682 (Estabilidade de encostas)
  - ABNT NBR 9061  (Segurança de escavação a céu aberto)
  - DNIT 106/108-ES (Terraplenagem: Cortes e Aterros)

Salvo em: C:\\Users\\FlaPavani\\Documents\\Tapir\\custom-scripts\\terraplenagem_talude.py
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
# Presets Normativos (NBR 11682 / NBR 9061 / DNIT 106 & 108)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class NormativePreset:
    name: str
    cut_ratio_h: float        # 1V : H (ex.: 1.25 => 1:1,25)
    fill_ratio_h: float       # 1V : H (ex.: 1.50 => 1:1,5)
    plateau_margin_m: float   # Folga horizontal ao redor da laje (m)
    use_benches: bool         # Ativar bermas intermediárias
    bench_height_m: float     # Altura máxima de cada lance (m)
    bench_width_m: float      # Largura horizontal da berma (m)
    reference: str            # Descrição resumida da norma


NORMATIVE_PRESETS: list[NormativePreset] = [
    NormativePreset(
        name="NBR 11682 — Solo Areno-Argiloso / Médio (Padrão)",
        cut_ratio_h=1.25,
        fill_ratio_h=1.50,
        plateau_margin_m=1.0,
        use_benches=True,
        bench_height_m=4.0,
        bench_width_m=2.0,
        reference="NBR 11682 / NBR 9061: Corte 1:1,25 (38,7°), Aterro 1:1,5 (33,7°), bermas 2,0 m a cada 4,0 m, folga 1,0 m.",
    ),
    NormativePreset(
        name="NBR 11682 — Solo Argiloso / Coesivo Firme",
        cut_ratio_h=1.00,
        fill_ratio_h=1.50,
        plateau_margin_m=1.0,
        use_benches=True,
        bench_height_m=4.0,
        bench_width_m=2.0,
        reference="NBR 11682: Corte 1:1 (45,0°), Aterro 1:1,5 (33,7°), bermas 2,0 m a cada 4,0 m, folga 1,0 m.",
    ),
    NormativePreset(
        name="NBR 11682 — Solo Arenoso / Pouco Coesivo",
        cut_ratio_h=1.50,
        fill_ratio_h=2.00,
        plateau_margin_m=1.5,
        use_benches=True,
        bench_height_m=3.0,
        bench_width_m=2.0,
        reference="NBR 11682 / NBR 9061: Corte 1:1,5 (33,7°), Aterro 1:2 (26,6°), bermas 2,0 m a cada 3,0 m, folga 1,5 m.",
    ),
    NormativePreset(
        name="NBR 11682 / DNIT — Rocha Alterada (Corte) + Solo (Aterro)",
        cut_ratio_h=0.50,
        fill_ratio_h=1.50,
        plateau_margin_m=1.0,
        use_benches=True,
        bench_height_m=5.0,
        bench_width_m=2.0,
        reference="NBR 11682 / DNIT 106-ES: Corte em rocha alterada 1:0,5 (63,4°), Aterro em solo 1:1,5 (33,7°), bermas a cada 5,0 m.",
    ),
    NormativePreset(
        name="DNIT 106/108-ES — Terraplenagem Conservadora",
        cut_ratio_h=1.50,
        fill_ratio_h=2.00,
        plateau_margin_m=1.5,
        use_benches=True,
        bench_height_m=4.0,
        bench_width_m=2.5,
        reference="DNIT 106/108-ES: Corte 1:1,5 (33,7°), Aterro 1:2 (26,6°), bermas 2,5 m a cada 4,0 m, folga 1,5 m.",
    ),
    NormativePreset(
        name="Personalizado",
        cut_ratio_h=1.25,
        fill_ratio_h=1.50,
        plateau_margin_m=1.0,
        use_benches=True,
        bench_height_m=4.0,
        bench_width_m=2.0,
        reference="Parâmetros definidos manualmente pelo usuário.",
    ),
]


# ---------------------------------------------------------------------------
# Cliente HTTP direto para Archicad JSON API + Tapir Add-On
# ---------------------------------------------------------------------------

PORT_RANGE = range(19723, 19744)


class TapirError(RuntimeError):
    """Erro retornado pelo Archicad ou pelo Tapir Add-On."""


class ArchicadTapirHTTPClient:
    def __init__(self, port: int = 19723, timeout: float = 35.0) -> None:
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
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.URLError as exc:
            raise TapirError(f"Não foi possível conectar ao Archicad (porta {self.port}): {exc}") from exc
        except Exception as exc:
            raise TapirError(f"Erro na comunicação com Archicad (porta {self.port}): {exc}") from exc

    def is_alive(self, timeout: float = 0.4) -> bool:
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

    def get_stories(self) -> dict[int, float]:
        """Retorna mapa {floorIndex: elevation_m}."""
        res = self.execute_tapir("GetStories")
        stories: dict[int, float] = {}
        for st in res.get("stories", []):
            idx = st.get("index")
            lvl = st.get("level")
            if isinstance(idx, int) and isinstance(lvl, (int, float)):
                stories[idx] = float(lvl)
        return stories

    def get_selected_elements(self) -> list[str]:
        res = self.execute_tapir("GetSelectedElements")
        guids: list[str] = []
        for item in res.get("elements", []):
            guid = extract_guid(item)
            if guid:
                guids.append(guid)
        return guids

    def get_elements_details(
        self,
        types: list[str],
        guids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "fields": ["elementId", "type", "id", "floorIndex", "layerIndex", "details"],
            "filter": {"types": types},
        }
        if guids is not None:
            if not guids:
                return []
            params["elements"] = [{"elementId": {"guid": g}} for g in guids]
        res = self.execute_tapir("GetDetailsOfElements", params)
        out: list[dict[str, Any]] = []
        for elem in res.get("detailsOfElements", []):
            if elem.get("type") in types and isinstance(elem.get("details"), dict):
                out.append(elem)
        return out

    def modify_meshes(self, meshes_data: list[dict[str, Any]]) -> dict[str, Any]:
        return self.execute_tapir("ModifyMeshes", {"meshesData": meshes_data})

    def create_meshes(self, meshes_data: list[dict[str, Any]]) -> dict[str, Any]:
        return self.execute_tapir("CreateMeshes", {"meshesData": meshes_data})


def discover_archicads() -> list[dict[str, Any]]:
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
            found.append({"port": port, "name": f"Archicad :{port}", "info": {}})
    return found


def extract_guid(obj: Any) -> str | None:
    if not isinstance(obj, dict):
        return None
    if isinstance(obj.get("guid"), str):
        return obj["guid"]
    inner = obj.get("elementId")
    if isinstance(inner, dict):
        return extract_guid(inner)
    return None


# ---------------------------------------------------------------------------
# Geometria 2D / 2.5D (Polígonos, Offset, Distância, TIN Delaunay)
# ---------------------------------------------------------------------------

Pt2 = tuple[float, float]
Pt3 = tuple[float, float, float]


def _clean_ring(pts: list[Pt2], eps: float = 1e-6) -> list[Pt2]:
    """Remove vértices duplicados consecutivos e o vértice final repetido."""
    if not pts:
        return []
    out: list[Pt2] = [pts[0]]
    for p in pts[1:]:
        if math.hypot(p[0] - out[-1][0], p[1] - out[-1][1]) > eps:
            out.append(p)
    if len(out) > 1 and math.hypot(out[0][0] - out[-1][0], out[0][1] - out[-1][1]) <= eps:
        out.pop()
    return out


def polygon_signed_area(ring: list[Pt2]) -> float:
    n = len(ring)
    if n < 3:
        return 0.0
    area = 0.0
    for i in range(n):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % n]
        area += x1 * y2 - x2 * y1
    return 0.5 * area


def ensure_ccw(ring: list[Pt2]) -> list[Pt2]:
    ring = _clean_ring(ring)
    if polygon_signed_area(ring) < 0:
        ring = list(reversed(ring))
    return ring


def point_in_polygon(x: float, y: float, ring: list[Pt2]) -> bool:
    """Ray-casting padrão (ring sem fechamento repetido)."""
    inside = False
    n = len(ring)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / ((yj - yi) + 1e-30) + xi):
            inside = not inside
        j = i
    return inside


def _point_segment_dist(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    vx = bx - ax
    vy = by - ay
    wx = px - ax
    wy = py - ay
    seg_sq = vx * vx + vy * vy
    if seg_sq <= 1e-18:
        return math.hypot(wx, wy)
    t = (wx * vx + wy * vy) / seg_sq
    if t <= 0.0:
        return math.hypot(wx, wy)
    if t >= 1.0:
        return math.hypot(px - bx, py - by)
    return math.hypot(ax + t * vx - px, ay + t * vy - py)


def distance_to_polygon_boundary(px: float, py: float, ring: list[Pt2]) -> float:
    n = len(ring)
    best = float("inf")
    for i in range(n):
        ax, ay = ring[i]
        bx, by = ring[(i + 1) % n]
        d = _point_segment_dist(px, py, ax, ay, bx, by)
        if d < best:
            best = d
    return best


def signed_distance_to_polygon(px: float, py: float, ring: list[Pt2]) -> float:
    """Distância com sinal: < 0 dentro, 0 na borda, > 0 fora."""
    d = distance_to_polygon_boundary(px, py, ring)
    return -d if point_in_polygon(px, py, ring) else d


def offset_polygon_outward(ring_ccw: list[Pt2], margin: float, corner_segments: int = 3) -> list[Pt2]:
    """Expande um polígono CCW para fora em `margin` metros com cantos arredondados em vértices convexos."""
    ring = ensure_ccw(ring_ccw)
    n = len(ring)
    if n < 3 or margin <= 1e-6:
        return ring

    result: list[Pt2] = []
    for i in range(n):
        p_prev = ring[(i - 1) % n]
        p_curr = ring[i]
        p_next = ring[(i + 1) % n]

        e1x = p_curr[0] - p_prev[0]
        e1y = p_curr[1] - p_prev[1]
        l1 = math.hypot(e1x, e1y)
        e2x = p_next[0] - p_curr[0]
        e2y = p_next[1] - p_curr[1]
        l2 = math.hypot(e2x, e2y)
        if l1 <= 1e-9 or l2 <= 1e-9:
            continue

        # Em polígono CCW, a normal externa (à direita da aresta) é (ey, -ex)/l
        n1x, n1y = e1y / l1, -e1x / l1
        n2x, n2y = e2y / l2, -e2x / l2

        cross = (e1x * e2y - e1y * e2x) / (l1 * l2)
        if cross > 1e-4:
            # Canto convexo: arco suave de n1 até n2
            a1 = math.atan2(n1y, n1x)
            a2 = math.atan2(n2y, n2x)
            da = a2 - a1
            while da <= -math.pi:
                da += 2.0 * math.pi
            while da > math.pi:
                da -= 2.0 * math.pi
            steps = max(1, corner_segments)
            for s in range(steps + 1):
                ang = a1 + da * (s / steps)
                result.append((p_curr[0] + margin * math.cos(ang), p_curr[1] + margin * math.sin(ang)))
        else:
            # Canto côncavo ou colinear: interseção (miter limitado)
            a1x, a1y = p_curr[0] + margin * n1x, p_curr[1] + margin * n1y
            a2x, a2y = p_curr[0] + margin * n2x, p_curr[1] + margin * n2y
            denom = e1x * e2y - e1y * e2x
            if abs(denom) > 1e-9:
                t = ((a2x - a1x) * e2y - (a2y - a1y) * e2x) / denom
                ix = a1x + t * e1x
                iy = a1y + t * e1y
                if math.hypot(ix - p_curr[0], iy - p_curr[1]) <= margin * 3.0:
                    result.append((ix, iy))
                else:
                    result.append(((a1x + a2x) * 0.5, (a1y + a2y) * 0.5))
            else:
                result.append((a1x, a1y))

    return _clean_ring(result)


def subdivide_ring(ring: list[Pt2], max_step: float) -> list[Pt2]:
    """Subdivide arestas de um anel fechado para que nenhum segmento exceda `max_step`."""
    ring = _clean_ring(ring)
    n = len(ring)
    if n < 3 or max_step <= 1e-6:
        return ring
    out: list[Pt2] = []
    for i in range(n):
        a = ring[i]
        b = ring[(i + 1) % n]
        dist = math.hypot(b[0] - a[0], b[1] - a[1])
        steps = max(1, int(math.ceil(dist / max_step)))
        for s in range(steps):
            t = s / steps
            out.append((a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])))
    return out


# ---------------------------------------------------------------------------
# Superfície TIN 2.5D (Triangulação de Delaunay + Grade Espacial)
# ---------------------------------------------------------------------------

def _thin_points_for_tin(points: list[Pt3], max_points: int = 900) -> list[Pt3]:
    """Reduz pontos densos mantendo distribuição espacial uniforme para um TIN rápido."""
    if len(points) <= max_points:
        return points
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    area = max((max_x - min_x) * (max_y - min_y), 1e-6)
    cell = math.sqrt(area / max_points) * 0.85

    buckets: dict[tuple[int, int], Pt3] = {}
    for p in points:
        key = (int(math.floor((p[0] - min_x) / cell)), int(math.floor((p[1] - min_y) / cell)))
        if key not in buckets:
            buckets[key] = p
    return list(buckets.values())


class TerrainSurface:
    """Interpolador de terreno 2.5D usando Triangulação de Delaunay (Bowyer-Watson)."""

    def __init__(self, sample_points: list[Pt3]) -> None:
        pts = _thin_points_for_tin(sample_points, max_points=850)
        self.points: list[Pt3] = pts
        self.triangles: list[tuple[int, int, int]] = []
        self.grid: dict[tuple[int, int], list[int]] = {}
        self.cell_size = 1.0
        self.min_x = 0.0
        self.min_y = 0.0
        self.default_z = 0.0

        if not pts:
            return

        self.default_z = sum(p[2] for p in pts) / len(pts)
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        self.min_x, max_x = min(xs), max(xs)
        self.min_y, max_y = min(ys), max(ys)
        span = max(max_x - self.min_x, max_y - self.min_y, 1.0)
        self.cell_size = max(span / 24.0, 0.5)

        if len(pts) >= 3:
            self._build_delaunay(pts, self.min_x, max_x, self.min_y, max_y)
            self._build_spatial_index()

    def _build_delaunay(
        self,
        pts: list[Pt3],
        min_x: float,
        max_x: float,
        min_y: float,
        max_y: float,
    ) -> None:
        dx = max(max_x - min_x, 1.0)
        dy = max(max_y - min_y, 1.0)
        dmax = max(dx, dy)
        mid_x = 0.5 * (min_x + max_x)
        mid_y = 0.5 * (min_y + max_y)

        # Super-triângulo
        n = len(pts)
        all_pts: list[tuple[float, float]] = [(p[0], p[1]) for p in pts]
        all_pts.append((mid_x - 20.0 * dmax, mid_y - dmax))
        all_pts.append((mid_x, mid_y + 20.0 * dmax))
        all_pts.append((mid_x + 20.0 * dmax, mid_y - dmax))

        def circumcircle(i: int, j: int, k: int) -> tuple[float, float, float]:
            ax, ay = all_pts[i]
            bx, by = all_pts[j]
            cx, cy = all_pts[k]
            d = 2.0 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
            if abs(d) < 1e-12:
                return (0.0, 0.0, -1.0)
            a2 = ax * ax + ay * ay
            b2 = bx * bx + by * by
            c2 = cx * cx + cy * cy
            ux = (a2 * (by - cy) + b2 * (cy - ay) + c2 * (ay - by)) / d
            uy = (a2 * (cx - bx) + b2 * (ax - cx) + c2 * (bx - ax)) / d
            r2 = (ux - ax) ** 2 + (uy - ay) ** 2
            return (ux, uy, r2)

        # Lista de triângulos com circunferência em cache: (i, j, k, ux, uy, r2)
        tris: list[tuple[int, int, int, float, float, float]] = []
        ux, uy, r2 = circumcircle(n, n + 1, n + 2)
        tris.append((n, n + 1, n + 2, ux, uy, r2))

        for p_idx in range(n):
            px, py = all_pts[p_idx]
            bad: list[tuple[int, int, int, float, float, float]] = []
            good: list[tuple[int, int, int, float, float, float]] = []
            for tri in tris:
                _, _, _, cx, cy, cr2 = tri
                if cr2 >= 0.0 and ((px - cx) ** 2 + (py - cy) ** 2) <= cr2 * (1.0 + 1e-9):
                    bad.append(tri)
                else:
                    good.append(tri)

            edge_count: dict[tuple[int, int], int] = {}
            for a, b, c, *_ in bad:
                for u, v in ((a, b), (b, c), (c, a)):
                    key = (u, v) if u < v else (v, u)
                    edge_count[key] = edge_count.get(key, 0) + 1

            for (u, v), cnt in edge_count.items():
                if cnt == 1:
                    ux, uy, r2 = circumcircle(u, v, p_idx)
                    if r2 >= 0.0:
                        good.append((u, v, p_idx, ux, uy, r2))
            tris = good

        self.triangles = [
            (a, b, c) for a, b, c, *_ in tris if a < n and b < n and c < n
        ]

    def _build_spatial_index(self) -> None:
        cs = self.cell_size
        pts = self.points
        grid: dict[tuple[int, int], list[int]] = {}
        for t_idx, (a, b, c) in enumerate(self.triangles):
            pa, pb, pc = pts[a], pts[b], pts[c]
            ix0 = int(math.floor((min(pa[0], pb[0], pc[0]) - self.min_x) / cs))
            ix1 = int(math.floor((max(pa[0], pb[0], pc[0]) - self.min_x) / cs))
            iy0 = int(math.floor((min(pa[1], pb[1], pc[1]) - self.min_y) / cs))
            iy1 = int(math.floor((max(pa[1], pb[1], pc[1]) - self.min_y) / cs))
            for ix in range(ix0, ix1 + 1):
                for iy in range(iy0, iy1 + 1):
                    grid.setdefault((ix, iy), []).append(t_idx)
        self.grid = grid

    def z_at(self, x: float, y: float) -> float:
        """Interpola a cota Z do terreno natural no ponto (x, y)."""
        if not self.points:
            return 0.0

        ix = int(math.floor((x - self.min_x) / self.cell_size))
        iy = int(math.floor((y - self.min_y) / self.cell_size))
        candidates = self.grid.get((ix, iy), ())
        pts = self.points

        for t_idx in candidates:
            a, b, c = self.triangles[t_idx]
            ax, ay, az = pts[a]
            bx, by, bz = pts[b]
            cx, cy, cz = pts[c]
            det = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
            if abs(det) < 1e-12:
                continue
            w1 = ((by - cy) * (x - cx) + (cx - bx) * (y - cy)) / det
            w2 = ((cy - ay) * (x - cx) + (ax - cx) * (y - cy)) / det
            w3 = 1.0 - w1 - w2
            if w1 >= -1e-6 and w2 >= -1e-6 and w3 >= -1e-6:
                return w1 * az + w2 * bz + w3 * cz

        # Fallback fora do fecho convexo: média ponderada dos 3 pontos mais próximos
        nearest = sorted(
            self.points,
            key=lambda p: (p[0] - x) ** 2 + (p[1] - y) ** 2,
        )[:3]
        num = 0.0
        den = 0.0
        for px, py, pz in nearest:
            d2 = (px - x) ** 2 + (py - y) ** 2
            if d2 <= 1e-12:
                return pz
            w = 1.0 / d2
            num += w * pz
            den += w
        return num / den if den > 0 else self.default_z


# ---------------------------------------------------------------------------
# Motor de Terraplenagem (Corte, Aterro, Taludes e Bermas)
# ---------------------------------------------------------------------------

@dataclass
class GradingParams:
    target_z_abs: float          # Cota absoluta alvo do platô (m)
    cut_ratio_h: float = 1.25    # 1V : H no corte
    fill_ratio_h: float = 1.50   # 1V : H no aterro
    plateau_margin_m: float = 1.0
    use_benches: bool = True
    bench_height_m: float = 4.0
    bench_width_m: float = 2.0
    step_m: float = 1.25         # Passo de discretização ao longo do perímetro (m)


@dataclass
class GradingResult:
    new_details: dict[str, Any]
    plateau_ring: list[Pt2]
    daylight_ring: list[Pt3]          # (x, y, z_abs)
    daylight_kind: list[str]          # "cut" | "fill" | "zero"
    bench_segments: list[tuple[list[Pt3], str]]  # (coords_abs, "cut"|"fill")
    plateau_area_m2: float
    graded_area_m2: float
    cut_volume_m3: float
    fill_volume_m3: float
    max_cut_h_m: float
    max_fill_h_m: float
    profile_orig: list[tuple[float, float]]   # (s, z_abs) corte transversal
    profile_new: list[tuple[float, float]]    # (s, z_abs) corte transversal
    warnings: list[str]


def slope_delta_z(
    dist_h: float,
    ratio_h: float,
    use_benches: bool,
    bench_height: float,
    bench_width: float,
) -> float:
    """Retorna o desnível vertical positivo alcançado a uma distância horizontal `dist_h`."""
    if dist_h <= 0.0:
        return 0.0
    ratio_h = max(ratio_h, 0.05)
    if not use_benches or bench_height <= 0.05 or bench_width <= 0.0:
        return dist_h / ratio_h

    ramp_len = bench_height * ratio_h
    cycle_len = ramp_len + bench_width
    k = int(math.floor(dist_h / cycle_len))
    rem = dist_h - k * cycle_len
    if rem <= ramp_len:
        return k * bench_height + rem / ratio_h
    return (k + 1) * bench_height


def dist_for_delta_z(
    delta_z: float,
    ratio_h: float,
    use_benches: bool,
    bench_height: float,
    bench_width: float,
    outer_edge_of_bench: bool = False,
) -> float:
    """Inverso de slope_delta_z: distância horizontal para atingir `delta_z`."""
    if delta_z <= 0.0:
        return 0.0
    ratio_h = max(ratio_h, 0.05)
    if not use_benches or bench_height <= 0.05 or bench_width <= 0.0:
        return delta_z * ratio_h

    ramp_len = bench_height * ratio_h
    cycle_len = ramp_len + bench_width
    eps = 1e-9
    k = int(math.floor((delta_z - eps) / bench_height))
    rem_z = delta_z - k * bench_height
    if abs(rem_z - bench_height) <= 1e-6 and outer_edge_of_bench:
        return (k + 1) * cycle_len
    return k * cycle_len + rem_z * ratio_h


def graded_z_at(
    x: float,
    y: float,
    plateau_ring: list[Pt2],
    surface: TerrainSurface,
    params: GradingParams,
) -> tuple[float, float, str]:
    """Calcula (z_final, z_orig, tipo) no ponto (x, y). tipo: 'plateau' | 'cut' | 'fill' | 'natural'."""
    z_orig = surface.z_at(x, y)
    sd = signed_distance_to_polygon(x, y, plateau_ring)
    zp = params.target_z_abs
    if sd <= 0.0:
        kind = "cut" if z_orig > zp + 1e-4 else ("fill" if z_orig < zp - 1e-4 else "plateau")
        return zp, z_orig, kind

    z_cut = zp + slope_delta_z(
        sd, params.cut_ratio_h, params.use_benches, params.bench_height_m, params.bench_width_m
    )
    if z_orig > z_cut + 1e-4:
        return z_cut, z_orig, "cut"

    z_fill = zp - slope_delta_z(
        sd, params.fill_ratio_h, params.use_benches, params.bench_height_m, params.bench_width_m
    )
    if z_orig < z_fill - 1e-4:
        return z_fill, z_orig, "fill"

    return z_orig, z_orig, "natural"


def get_mesh_ref_z(mesh_elem: dict[str, Any], stories: dict[int, float]) -> float:
    det = mesh_elem.get("details", {})
    fl = mesh_elem.get("floorIndex", det.get("floorIndex", 0))
    story_z = stories.get(fl, 0.0)
    return story_z + float(det.get("level", 0.0))


def get_slab_elevations(slab_elem: dict[str, Any], stories: dict[int, float]) -> tuple[float, float]:
    """Retorna (z_bottom_abs, z_top_abs) da Laje."""
    det = slab_elem.get("details", {})
    fl = slab_elem.get("floorIndex", det.get("floorIndex", 0))
    story_z = stories.get(fl, 0.0)
    ref_z = story_z + float(det.get("level", 0.0))
    thick = float(det.get("thickness", 0.15))
    ref_loc = str(det.get("referencePlaneLocation", "Top"))
    if "Bottom" in ref_loc:
        return ref_z, ref_z + thick
    return ref_z - thick, ref_z


def build_terrain_surface_from_mesh(mesh_elem: dict[str, Any], mesh_ref_z: float) -> TerrainSurface:
    det = mesh_elem.get("details", {})
    pts: list[Pt3] = []
    # Coleta primeiro as sublinhas (curvas de nível — mais confiáveis)
    for sub in det.get("sublines") or []:
        for p in sub.get("coordinates") or []:
            pts.append((float(p["x"]), float(p["y"]), mesh_ref_z + float(p.get("z", 0.0))))
    # Coleta o contorno da malha (ignora vértices de contorno com z==0 se todas as sublinhas estiverem muito acima/abaixo?
    # Não: inclui o contorno para cobrir toda a área, mas só se houver poucos pontos ou sempre)
    for p in det.get("polygonCoordinates") or []:
        pts.append((float(p["x"]), float(p["y"]), mesh_ref_z + float(p.get("z", 0.0))))
    return TerrainSurface(pts)


def _outward_normals_for_ring(ring: list[Pt2]) -> list[Pt2]:
    """Normal externa média em cada vértice de um anel CCW."""
    n = len(ring)
    normals: list[Pt2] = []
    for i in range(n):
        p0 = ring[(i - 1) % n]
        p1 = ring[i]
        p2 = ring[(i + 1) % n]
        e1x, e1y = p1[0] - p0[0], p1[1] - p0[1]
        e2x, e2y = p2[0] - p1[0], p2[1] - p1[1]
        l1 = math.hypot(e1x, e1y) or 1.0
        l2 = math.hypot(e2x, e2y) or 1.0
        n1x, n1y = e1y / l1, -e1x / l1
        n2x, n2y = e2y / l2, -e2x / l2
        nx, ny = n1x + n2x, n1y + n2y
        ln = math.hypot(nx, ny)
        if ln <= 1e-9:
            normals.append((n1x, n1y))
        else:
            normals.append((nx / ln, ny / ln))
    return normals


def _find_daylight_along_ray(
    origin: Pt2,
    normal: Pt2,
    plateau_ring: list[Pt2],
    mesh_outline: list[Pt2],
    surface: TerrainSurface,
    params: GradingParams,
    max_search_dist: float = 80.0,
) -> tuple[float, Pt3, str]:
    """Encontra a distância onde o talude encontra o terreno natural ao longo de (origin + d*normal)."""
    ox, oy = origin
    nx, ny = normal
    zp = params.target_z_abs
    z0 = surface.z_at(ox, oy)
    diff0 = z0 - zp

    if abs(diff0) < 0.01:
        return 0.0, (ox, oy, zp), "zero"

    is_cut = diff0 > 0.0
    kind = "cut" if is_cut else "fill"
    ratio = params.cut_ratio_h if is_cut else params.fill_ratio_h

    def eval_gap(d: float) -> float:
        px = ox + d * nx
        py = oy + d * ny
        z_nat = surface.z_at(px, py)
        sd = max(0.0, signed_distance_to_polygon(px, py, plateau_ring))
        dz = slope_delta_z(sd, ratio, params.use_benches, params.bench_height_m, params.bench_width_m)
        z_slp = (zp + dz) if is_cut else (zp - dz)
        return (z_nat - z_slp) if is_cut else (z_slp - z_nat)

    # Marcha em passos crescentes até cruzar o terreno natural ou sair da malha
    step = 0.5
    d_prev = 0.0
    g_prev = eval_gap(0.0)
    d_curr = step
    found_d = 0.0
    while d_curr <= max_search_dist:
        px = ox + d_curr * nx
        py = oy + d_curr * ny
        if mesh_outline and (
            not point_in_polygon(px, py, mesh_outline)
            or distance_to_polygon_boundary(px, py, mesh_outline) < 0.08
        ):
            # Limita estritamente para dentro da borda da malha (folga de 8 cm)
            lo, hi = d_prev, d_curr
            for _ in range(12):
                mid = 0.5 * (lo + hi)
                mx, my = ox + mid * nx, oy + mid * ny
                if point_in_polygon(mx, my, mesh_outline) and distance_to_polygon_boundary(mx, my, mesh_outline) >= 0.08:
                    lo = mid
                else:
                    hi = mid
            found_d = lo
            break
        g_curr = eval_gap(d_curr)
        if g_curr <= 0.0:
            # Cruzou o terreno natural entre d_prev e d_curr -> bissecção
            lo, hi = d_prev, d_curr
            for _ in range(14):
                mid = 0.5 * (lo + hi)
                if eval_gap(mid) > 0.0:
                    lo = mid
                else:
                    hi = mid
            found_d = 0.5 * (lo + hi)
            break
        d_prev = d_curr
        g_prev = g_curr
        d_curr += step
        if d_curr > 12.0:
            step = 1.0
        if d_curr > 35.0:
            step = 2.0
    else:
        found_d = max_search_dist

    fx = ox + found_d * nx
    fy = oy + found_d * ny
    sd_f = max(0.0, signed_distance_to_polygon(fx, fy, plateau_ring))
    dz_f = slope_delta_z(sd_f, ratio, params.use_benches, params.bench_height_m, params.bench_width_m)
    fz = (zp + dz_f) if is_cut else (zp - dz_f)
    return found_d, (fx, fy, fz), kind


def _segments_intersect(a: Pt2, b: Pt2, c: Pt2, d: Pt2, eps: float = 1e-7) -> bool:
    """Retorna True se os segmentos AB e CD se cruzam ou se tocam (exceto extremidades compartilhadas)."""
    # Bounding box rápido
    if (
        max(a[0], b[0]) < min(c[0], d[0]) - eps
        or max(c[0], d[0]) < min(a[0], b[0]) - eps
        or max(a[1], b[1]) < min(c[1], d[1]) - eps
        or max(c[1], d[1]) < min(a[1], b[1]) - eps
    ):
        return False

    def orient(p: Pt2, q: Pt2, r: Pt2) -> float:
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    o1 = orient(a, b, c)
    o2 = orient(a, b, d)
    o3 = orient(c, d, a)
    o4 = orient(c, d, b)

    if ((o1 > eps and o2 < -eps) or (o1 < -eps and o2 > eps)) and (
        (o3 > eps and o4 < -eps) or (o3 < -eps and o4 > eps)
    ):
        return True
    # Verifica proximidade quase-tocante (evita degeneração no triangulador do Archicad)
    if (
        _point_segment_dist(a[0], a[1], c[0], c[1], d[0], d[1]) < 0.015
        or _point_segment_dist(b[0], b[1], c[0], c[1], d[0], d[1]) < 0.015
        or _point_segment_dist(c[0], c[1], a[0], a[1], b[0], b[1]) < 0.015
        or _point_segment_dist(d[0], d[1], a[0], a[1], b[0], b[1]) < 0.015
    ):
        return True
    return False


def _dedup_coords(coords: list[dict[str, float]], min_dist: float = 0.02) -> list[dict[str, float]]:
    """Remove pontos consecutivos muito próximos mantendo fechamento se houver."""
    if len(coords) <= 1:
        return coords
    closed = math.hypot(coords[0]["x"] - coords[-1]["x"], coords[0]["y"] - coords[-1]["y"]) < 1e-4
    out: list[dict[str, float]] = [coords[0]]
    for pt in coords[1 : (-1 if closed else len(coords))]:
        if math.hypot(pt["x"] - out[-1]["x"], pt["y"] - out[-1]["y"]) >= min_dist:
            out.append(pt)
    if closed:
        if len(out) >= 3:
            if math.hypot(out[0]["x"] - out[-1]["x"], out[0]["y"] - out[-1]["y"]) < min_dist:
                out.pop()
            if len(out) >= 3:
                out.append(dict(out[0]))
            else:
                return []
        else:
            return []
    return out


def _split_self_intersections(coords: list[dict[str, float]]) -> list[list[dict[str, float]]]:
    """Quebra uma polilinha caso possua auto-interseção (proibida no triangulador do Archicad)."""
    coords = _dedup_coords(coords)
    if len(coords) < 4:
        return [coords] if coords else []

    pts = [(p["x"], p["y"]) for p in coords]
    n_seg = len(pts) - 1
    bad_segs: set[int] = set()
    for i in range(n_seg):
        for j in range(i + 2, n_seg):
            if i == 0 and j == n_seg - 1 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) < 1e-4:
                continue
            if _segments_intersect(pts[i], pts[i + 1], pts[j], pts[j + 1]):
                bad_segs.add(j)

    if not bad_segs:
        return [coords]

    runs: list[list[dict[str, float]]] = []
    cur: list[dict[str, float]] = [coords[0]]
    for seg_i in range(n_seg):
        if seg_i in bad_segs:
            if len(cur) >= 2:
                runs.append(cur)
            cur = [coords[seg_i + 1]]
        else:
            cur.append(coords[seg_i + 1])
    if len(cur) >= 2:
        runs.append(cur)
    return runs


def _split_against_existing(
    coords: list[dict[str, float]],
    accepted_segments: list[tuple[Pt2, Pt2]],
) -> list[list[dict[str, float]]]:
    """Remove segmentos de `coords` que cruzam ou encostam em `accepted_segments`."""
    coords = _dedup_coords(coords)
    if len(coords) < 2 or not accepted_segments:
        return [coords] if coords else []

    runs: list[list[dict[str, float]]] = []
    cur: list[dict[str, float]] = [coords[0]]
    for i in range(len(coords) - 1):
        a = (coords[i]["x"], coords[i]["y"])
        b = (coords[i + 1]["x"], coords[i + 1]["y"])
        hits = False
        for c, d in accepted_segments:
            if _segments_intersect(a, b, c, d):
                hits = True
                break
        if hits:
            if len(cur) >= 2:
                runs.append(cur)
            cur = [coords[i + 1]]
        else:
            cur.append(coords[i + 1])
    if len(cur) >= 2:
        runs.append(cur)
    return runs


def _sanitize_sublines_for_archicad(
    priority_sublines: list[list[dict[str, float]]],
    secondary_sublines: list[list[dict[str, float]]],
) -> list[dict[str, Any]]:
    """Garante conjunto de sublinhas livre de auto-interseções e cruzamentos entre si.

    `priority_sublines` (platô, bermas, linha de off-set) têm prioridade sobre
    `secondary_sublines` (curvas de nível antigas).
    """
    final_subs: list[dict[str, Any]] = []
    accepted_segs: list[tuple[Pt2, Pt2]] = []

    def add_group(group: list[list[dict[str, float]]]) -> None:
        for raw_coords in group:
            if len(raw_coords) == 1:
                # Ponto isolado: mantém se não cair em cima de segmento aceito
                px, py = raw_coords[0]["x"], raw_coords[0]["y"]
                if all(_point_segment_dist(px, py, a[0], a[1], b[0], b[1]) >= 0.05 for a, b in accepted_segs):
                    final_subs.append({"coordinates": raw_coords})
                continue
            for clean_run in _split_self_intersections(raw_coords):
                for non_cross_run in _split_against_existing(clean_run, accepted_segs):
                    if len(non_cross_run) >= 2:
                        final_subs.append({"coordinates": non_cross_run})
                        for i in range(len(non_cross_run) - 1):
                            a = (non_cross_run[i]["x"], non_cross_run[i]["y"])
                            b = (non_cross_run[i + 1]["x"], non_cross_run[i + 1]["y"])
                            accepted_segs.append((a, b))

    add_group(priority_sublines)
    add_group(secondary_sublines)
    return final_subs


def _clip_subline_outside_graded(
    coords: list[dict[str, float]],
    mesh_ref_z: float,
    plateau_ring: list[Pt2],
    daylight_poly: list[Pt2],
    surface: TerrainSurface,
    params: GradingParams,
) -> list[list[dict[str, float]]]:
    """Remove os trechos de uma sublinha que caem dentro da zona de corte/aterro."""
    if not coords:
        return []

    kept_runs: list[list[dict[str, float]]] = []
    current_run: list[dict[str, float]] = []
    zp = params.target_z_abs

    for pt in coords:
        x = float(pt["x"])
        y = float(pt["y"])
        z_abs = mesh_ref_z + float(pt.get("z", 0.0))
        sd = signed_distance_to_polygon(x, y, plateau_ring)
        is_inside = False
        if sd <= 0.15:
            is_inside = True
        elif daylight_poly and (
            point_in_polygon(x, y, daylight_poly)
            or distance_to_polygon_boundary(x, y, daylight_poly) < 0.15
        ):
            is_inside = True
        else:
            z_cut = zp + slope_delta_z(
                sd, params.cut_ratio_h, params.use_benches, params.bench_height_m, params.bench_width_m
            )
            z_fill = zp - slope_delta_z(
                sd, params.fill_ratio_h, params.use_benches, params.bench_height_m, params.bench_width_m
            )
            if z_abs > z_cut - 0.05 or z_abs < z_fill + 0.05:
                is_inside = True

        if not is_inside:
            current_run.append(dict(pt))
        else:
            if len(current_run) >= 2:
                kept_runs.append(current_run)
            current_run = []

    if len(current_run) >= 2 or (len(coords) == 1 and len(current_run) == 1):
        kept_runs.append(current_run)

    return kept_runs


def compute_grading(
    mesh_elem: dict[str, Any],
    slab_elem: dict[str, Any],
    stories: dict[int, float],
    params: GradingParams,
) -> GradingResult:
    """Executa todo o cálculo de terraplenagem e gera a nova geometria da Malha."""
    mesh_det = mesh_elem["details"]
    slab_det = slab_elem["details"]
    mesh_ref_z = get_mesh_ref_z(mesh_elem, stories)

    slab_pts_raw = [(float(p["x"]), float(p["y"])) for p in (slab_det.get("polygonOutline") or [])]
    slab_ring = ensure_ccw(slab_pts_raw)
    if len(slab_ring) < 3:
        raise ValueError("A Laje selecionada não possui polígono válido.")

    mesh_outline_raw = [(float(p["x"]), float(p["y"])) for p in (mesh_det.get("polygonCoordinates") or [])]
    mesh_outline = ensure_ccw(mesh_outline_raw)

    # 1. Superfície TIN original
    surface = build_terrain_surface_from_mesh(mesh_elem, mesh_ref_z)

    # 2. Platô (Laje + folga normativa)
    plateau_base = offset_polygon_outward(slab_ring, params.plateau_margin_m, corner_segments=3)
    plateau_ring = subdivide_ring(plateau_base, max_step=max(0.4, params.step_m))
    normals = _outward_normals_for_ring(plateau_ring)

    # 3. Linha de Off-set / Crista e Pé do Talude (Daylight) + Bermas intermediárias
    daylight_dists: list[float] = []
    daylight_ring: list[Pt3] = []
    daylight_kind: list[str] = []

    for pt, norm in zip(plateau_ring, normals):
        d_out, p_day, kind = _find_daylight_along_ray(
            pt, norm, plateau_ring, mesh_outline, surface, params
        )
        daylight_dists.append(d_out)
        daylight_ring.append(p_day)
        daylight_kind.append(kind)

    # 4. Bermas intermediárias (NBR 11682): traça borda interna e externa de cada patamar ativo
    bench_segments: list[tuple[list[Pt3], str]] = []
    if params.use_benches and params.bench_height_m > 0.1 and params.bench_width_m > 0.05:
        for mode in ("cut", "fill"):
            ratio = params.cut_ratio_h if mode == "cut" else params.fill_ratio_h
            sign = 1.0 if mode == "cut" else -1.0
            max_k = 12
            for k in range(1, max_k + 1):
                z_bench = params.target_z_abs + sign * k * params.bench_height_m
                d_inner = dist_for_delta_z(
                    k * params.bench_height_m, ratio, True, params.bench_height_m, params.bench_width_m, False
                )
                d_outer = d_inner + params.bench_width_m

                for d_ring in (d_inner, d_outer):
                    if d_ring < 0.15:
                        continue
                    run: list[Pt3] = []
                    n_pts = len(plateau_ring)
                    for idx in range(n_pts + 1):
                        i = idx % n_pts
                        if daylight_kind[i] == mode and daylight_dists[i] > d_ring + 0.25:
                            ox, oy = plateau_ring[i]
                            nx, ny = normals[i]
                            bx, by = ox + d_ring * nx, oy + d_ring * ny
                            if not mesh_outline or (
                                point_in_polygon(bx, by, mesh_outline)
                                and distance_to_polygon_boundary(bx, by, mesh_outline) >= 0.10
                            ):
                                run.append((bx, by, z_bench))
                                continue
                        if len(run) >= 2:
                            bench_segments.append((run, mode))
                        run = []
                    if len(run) >= 2:
                        bench_segments.append((run, mode))

    # 5. Integração de Volumes (Corte / Aterro) e Áreas em grade regular
    all_x = [p[0] for p in plateau_ring] + [p[0] for p in daylight_ring]
    all_y = [p[1] for p in plateau_ring] + [p[1] for p in daylight_ring]
    bx0, bx1 = min(all_x) - 0.5, max(all_x) + 0.5
    by0, by1 = min(all_y) - 0.5, max(all_y) + 0.5
    grid_n = 55
    dx = max((bx1 - bx0) / grid_n, 0.1)
    dy = max((by1 - by0) / grid_n, 0.1)
    cell_area = dx * dy

    cut_vol = 0.0
    fill_vol = 0.0
    graded_area = 0.0
    max_cut_h = 0.0
    max_fill_h = 0.0

    for ix in range(grid_n):
        gx = bx0 + (ix + 0.5) * dx
        for iy in range(grid_n):
            gy = by0 + (iy + 0.5) * dy
            if mesh_outline and not point_in_polygon(gx, gy, mesh_outline):
                continue
            z_fin, z_orig, kind = graded_z_at(gx, gy, plateau_ring, surface, params)
            if kind != "natural":
                graded_area += cell_area
                diff = z_orig - z_fin
                if diff > 0.0:
                    cut_vol += diff * cell_area
                    if diff > max_cut_h:
                        max_cut_h = diff
                elif diff < 0.0:
                    fill_vol += (-diff) * cell_area
                    if -diff > max_fill_h:
                        max_fill_h = -diff

    plateau_area = abs(polygon_signed_area(plateau_ring))

    # 6. Perfil transversal (seção horizontal passando pelo centróide da laje)
    cx = sum(p[0] for p in slab_ring) / len(slab_ring)
    cy = sum(p[1] for p in slab_ring) / len(slab_ring)
    prof_orig: list[tuple[float, float]] = []
    prof_new: list[tuple[float, float]] = []
    p_x0 = bx0 - 2.0
    p_x1 = bx1 + 2.0
    for i in range(90):
        px = p_x0 + (p_x1 - p_x0) * (i / 89.0)
        z_fin, z_orig, _ = graded_z_at(px, cy, plateau_ring, surface, params)
        prof_orig.append((px - cx, z_orig))
        prof_new.append((px - cx, z_fin))

    # 7. Monta nova geometria da Malha para o Archicad
    new_details = json.loads(json.dumps(mesh_det))

    # 7a. Atualiza vértices do contorno da malha que caírem dentro da zona terraplenada
    new_outline: list[dict[str, float]] = []
    outline_changed = False
    for p in new_details.get("polygonCoordinates") or []:
        x, y = float(p["x"]), float(p["y"])
        z_fin, _, kind = graded_z_at(x, y, plateau_ring, surface, params)
        if kind != "natural":
            new_z = round(z_fin - mesh_ref_z, 5)
            if abs(new_z - float(p.get("z", 0.0))) > 1e-4:
                outline_changed = True
            new_outline.append({"x": x, "y": y, "z": new_z})
        else:
            new_outline.append(p)
    new_details["polygonCoordinates"] = new_outline
    new_details["_outlineChanged"] = outline_changed

    # 7b. Constrói sublinhas prioritárias de terraplenagem (sempre estritamente dentro do contorno)
    priority_subs: list[list[dict[str, float]]] = []

    # Platô
    z_plat_local = round(params.target_z_abs - mesh_ref_z, 5)
    plateau_coords = [
        {"x": round(p[0], 5), "y": round(p[1], 5), "z": z_plat_local}
        for p in plateau_ring
        if not mesh_outline or (
            point_in_polygon(p[0], p[1], mesh_outline)
            and distance_to_polygon_boundary(p[0], p[1], mesh_outline) >= 0.08
        )
    ]
    if len(plateau_coords) >= 3:
        if len(plateau_coords) == len(plateau_ring):
            plateau_coords.append(dict(plateau_coords[0]))
        priority_subs.append(plateau_coords)

    # Bermas intermediárias
    for seg_pts, _mode in bench_segments:
        coords = [
            {"x": round(p[0], 5), "y": round(p[1], 5), "z": round(p[2] - mesh_ref_z, 5)}
            for p in seg_pts
        ]
        if len(coords) >= 2:
            priority_subs.append(coords)

    # Linha de Off-set / Crista e Pé do Talude (Daylight) — apenas onde d_out >= 0.18 m
    # para nunca coincidir ou sobrepor com a linha do platô
    all_daylight_valid = all(
        d >= 0.18
        and (
            not mesh_outline
            or (
                point_in_polygon(p[0], p[1], mesh_outline)
                and distance_to_polygon_boundary(p[0], p[1], mesh_outline) >= 0.06
            )
        )
        for d, p in zip(daylight_dists, daylight_ring)
    )
    if all_daylight_valid and len(daylight_ring) >= 3:
        daylight_coords = [
            {"x": round(p[0], 5), "y": round(p[1], 5), "z": round(p[2] - mesh_ref_z, 5)}
            for p in daylight_ring
        ]
        daylight_coords.append(dict(daylight_coords[0]))
        priority_subs.append(daylight_coords)
    else:
        run_day: list[dict[str, float]] = []
        for d, p in zip(daylight_dists, daylight_ring):
            inside_mesh = not mesh_outline or (
                point_in_polygon(p[0], p[1], mesh_outline)
                and distance_to_polygon_boundary(p[0], p[1], mesh_outline) >= 0.06
            )
            if d >= 0.18 and inside_mesh:
                run_day.append({"x": round(p[0], 5), "y": round(p[1], 5), "z": round(p[2] - mesh_ref_z, 5)})
            else:
                if len(run_day) >= 2:
                    priority_subs.append(run_day)
                run_day = []
        if len(run_day) >= 2:
            priority_subs.append(run_day)

    # 7c. Recorta sublinhas antigas na região terraplenada
    daylight_poly_2d = _clean_ring([(p[0], p[1]) for p in daylight_ring])
    secondary_subs: list[list[dict[str, float]]] = []
    for sub in mesh_det.get("sublines") or []:
        clipped_runs = _clip_subline_outside_graded(
            sub.get("coordinates") or [],
            mesh_ref_z,
            plateau_ring,
            daylight_poly_2d,
            surface,
            params,
        )
        secondary_subs.extend(clipped_runs)

    # 7d. Sanitiza todas as sublinhas (zero cruzamentos, zero auto-interseções)
    new_details["sublines"] = _sanitize_sublines_for_archicad(priority_subs, secondary_subs)

    # 8. Alertas normativos automáticos
    warnings: list[str] = []
    if max_cut_h > 1.25:
        warnings.append(
            f"NBR 9061: Escavação máxima de {max_cut_h:.2f} m (> 1,25 m) exige taludamento ou contenção projetada."
        )
    if not params.use_benches and (max_cut_h > 4.0 or max_fill_h > 4.0):
        warnings.append(
            f"NBR 11682: Desnível > 4,0 m (Corte {max_cut_h:.1f} m / Aterro {max_fill_h:.1f} m) — recomenda-se habilitar bermas intermediárias com drenagem."
        )
    if params.cut_ratio_h < 0.75 and max_cut_h > 2.0:
        warnings.append(
            "NBR 11682: Talude de corte muito íngreme (H/V < 0,75) — admissível apenas em rocha ou com contenção."
        )

    return GradingResult(
        new_details=new_details,
        plateau_ring=plateau_ring,
        daylight_ring=daylight_ring,
        daylight_kind=daylight_kind,
        bench_segments=bench_segments,
        plateau_area_m2=plateau_area,
        graded_area_m2=graded_area,
        cut_volume_m3=cut_vol,
        fill_volume_m3=fill_vol,
        max_cut_h_m=max_cut_h,
        max_fill_h_m=max_fill_h,
        profile_orig=prof_orig,
        profile_new=prof_new,
        warnings=warnings,
    )


def build_create_mesh_payload(mesh_elem: dict[str, Any], new_details: dict[str, Any]) -> dict[str, Any]:
    orig_id = mesh_elem.get("id") or "Malha"
    det = mesh_elem.get("details", {})
    data: dict[str, Any] = {
        "id": f"{orig_id}-TERR",
        "polygonCoordinates": new_details["polygonCoordinates"],
    }
    if new_details.get("polygonArcs"):
        data["polygonArcs"] = new_details["polygonArcs"]
    if new_details.get("holes"):
        data["holes"] = new_details["holes"]
    if new_details.get("sublines"):
        data["sublines"] = new_details["sublines"]

    for key in (
        "floorIndex", "level", "skirtType", "skirtLevel", "buildingMaterialId",
        "topMaterial", "sideMaterial", "bottomMaterial", "materialsChained",
        "visibility", "fillVisibility", "cutFillPen", "cutFillBackgroundPen",
        "sectionContourPen", "floorFill", "ridges", "showLines",
        "contourPen", "levelPen", "lineTypeIndex",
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

class GradingApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Terraplenagem com Taludes (NBR 11682) — Archicad Tapir")
        self.geometry("1240x800")
        self.minsize(980, 680)

        self.instances: list[dict[str, Any]] = []
        self.client: ArchicadTapirHTTPClient | None = None
        self.stories: dict[int, float] = {}
        self.meshes: list[dict[str, Any]] = []
        self.slabs: list[dict[str, Any]] = []
        self.original_mesh_snapshots: dict[str, dict[str, Any]] = {}
        self.last_result: GradingResult | None = None

        # Variáveis de UI
        self.var_instance = tk.StringVar()
        self.var_mesh = tk.StringVar()
        self.var_slab = tk.StringVar()
        self.var_preset = tk.StringVar(value=NORMATIVE_PRESETS[0].name)
        self.var_z_mode = tk.StringVar(value="bottom")
        self.var_z_offset = tk.StringVar(value="0.00")
        self.var_cut_h = tk.StringVar(value="1.25")
        self.var_fill_h = tk.StringVar(value="1.50")
        self.var_margin = tk.StringVar(value="1.00")
        self.var_benches = tk.BooleanVar(value=True)
        self.var_bench_h = tk.StringVar(value="4.0")
        self.var_bench_w = tk.StringVar(value="2.0")
        self.var_step = tk.StringVar(value="1.25")
        self.var_status = tk.StringVar(value="Conectando ao Archicad...")

        self._style_ui()
        self._build_layout()
        self.after(150, self.refresh_archicads)

    def _style_ui(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("vista")
        except tk.TclError:
            pass
        style.configure("Header.TLabel", font=("Segoe UI", 9, "bold"))
        style.configure("Accent.TButton", font=("Segoe UI", 9, "bold"))
        style.configure("Warn.TLabel", foreground="#b45309", font=("Segoe UI", 8))

    def _build_layout(self) -> None:
        # Barra superior
        top = ttk.Frame(self, padding=(10, 8))
        top.pack(fill=tk.X)

        ttk.Label(top, text="Archicad:", style="Header.TLabel").pack(side=tk.LEFT, padx=(0, 6))
        self.combo_ac = ttk.Combobox(top, textvariable=self.var_instance, state="readonly", width=36)
        self.combo_ac.pack(side=tk.LEFT, padx=(0, 6))
        self.combo_ac.bind("<<ComboboxSelected>>", self._on_instance_selected)

        ttk.Button(top, text="Reconectar", command=self.refresh_archicads).pack(side=tk.LEFT, padx=3)
        ttk.Separator(top, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=10)
        ttk.Button(
            top,
            text="Carregar Seleção (Malha + Laje)",
            style="Accent.TButton",
            command=self.load_from_selection,
        ).pack(side=tk.LEFT, padx=3)
        ttk.Button(
            top, text="Listar Malhas e Lajes do Projeto", command=self.load_all_project
        ).pack(side=tk.LEFT, padx=3)

        ttk.Separator(self, orient=tk.HORIZONTAL).pack(fill=tk.X)

        # Corpo principal
        paned = ttk.PanedWindow(self, orient=tk.HORIZONTAL)
        paned.pack(fill=tk.BOTH, expand=True, padx=10, pady=8)

        left = ttk.Frame(paned, width=430)
        right = ttk.Frame(paned)
        paned.add(left, weight=0)
        paned.add(right, weight=1)

        # --- 1. Elementos Alvo ---
        lf_elem = ttk.LabelFrame(left, text="1. Elementos (Malha e Laje)", padding=8)
        lf_elem.pack(fill=tk.X, pady=(0, 6))

        ttk.Label(lf_elem, text="Malha (Terreno):").grid(row=0, column=0, sticky=tk.W, pady=2)
        self.combo_mesh = ttk.Combobox(lf_elem, textvariable=self.var_mesh, state="readonly", width=38)
        self.combo_mesh.grid(row=0, column=1, sticky=tk.EW, padx=(6, 0), pady=2)

        ttk.Label(lf_elem, text="Laje (Referência):").grid(row=1, column=0, sticky=tk.W, pady=2)
        self.combo_slab = ttk.Combobox(lf_elem, textvariable=self.var_slab, state="readonly", width=38)
        self.combo_slab.grid(row=1, column=1, sticky=tk.EW, padx=(6, 0), pady=2)

        lf_elem.columnconfigure(1, weight=1)

        # Referência de cota da laje
        row_z = ttk.Frame(lf_elem)
        row_z.grid(row=2, column=0, columnspan=2, sticky=tk.EW, pady=(6, 0))
        ttk.Label(row_z, text="Cota do Platô:").pack(side=tk.LEFT, padx=(0, 6))
        ttk.Radiobutton(row_z, text="Base da Laje", value="bottom", variable=self.var_z_mode).pack(side=tk.LEFT, padx=3)
        ttk.Radiobutton(row_z, text="Topo da Laje", value="top", variable=self.var_z_mode).pack(side=tk.LEFT, padx=3)
        ttk.Label(row_z, text="Ajuste (m):").pack(side=tk.LEFT, padx=(8, 3))
        ttk.Entry(row_z, textvariable=self.var_z_offset, width=6, justify=tk.RIGHT).pack(side=tk.LEFT)

        # --- 2. Normas e Parâmetros do Talude ---
        lf_norm = ttk.LabelFrame(left, text="2. Normas e Geometria do Talude", padding=8)
        lf_norm.pack(fill=tk.X, pady=(0, 6))

        ttk.Label(lf_norm, text="Preset Normativo:", style="Header.TLabel").pack(anchor=tk.W)
        self.combo_preset = ttk.Combobox(
            lf_norm,
            textvariable=self.var_preset,
            state="readonly",
            values=[p.name for p in NORMATIVE_PRESETS],
        )
        self.combo_preset.pack(fill=tk.X, pady=(2, 4))
        self.combo_preset.bind("<<ComboboxSelected>>", self._on_preset_selected)

        self.lbl_norm_info = ttk.Label(
            lf_norm,
            text=NORMATIVE_PRESETS[0].reference,
            wraplength=395,
            foreground="#3b4252",
            font=("Segoe UI", 8),
        )
        self.lbl_norm_info.pack(anchor=tk.W, pady=(0, 6))

        grid_p = ttk.Frame(lf_norm)
        grid_p.pack(fill=tk.X)

        def add_param_row(row: int, label: str, var: tk.StringVar, suffix: str) -> None:
            ttk.Label(grid_p, text=label).grid(row=row, column=0, sticky=tk.W, pady=2)
            ttk.Entry(grid_p, textvariable=var, width=8, justify=tk.RIGHT).grid(row=row, column=1, padx=6, pady=2)
            ttk.Label(grid_p, text=suffix, foreground="#555555").grid(row=row, column=2, sticky=tk.W, pady=2)

        add_param_row(0, "Talude de Corte (1V : H):", self.var_cut_h, "m horiz. / 1 m vert.")
        add_param_row(1, "Talude de Aterro (1V : H):", self.var_fill_h, "m horiz. / 1 m vert.")
        add_param_row(2, "Folga do Platô / Saia (NBR 9061):", self.var_margin, "m ao redor da laje")
        add_param_row(3, "Passo de discretização:", self.var_step, "m entre pontos")

        ttk.Separator(lf_norm, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=6)

        ttk.Checkbutton(
            lf_norm,
            text="Criar bermas (patamares) intermediárias — NBR 11682",
            variable=self.var_benches,
        ).pack(anchor=tk.W)

        row_b = ttk.Frame(lf_norm)
        row_b.pack(fill=tk.X, pady=(3, 0))
        ttk.Label(row_b, text="Altura máx. lance (m):").pack(side=tk.LEFT)
        ttk.Entry(row_b, textvariable=self.var_bench_h, width=6, justify=tk.RIGHT).pack(side=tk.LEFT, padx=(4, 12))
        ttk.Label(row_b, text="Largura berma (m):").pack(side=tk.LEFT)
        ttk.Entry(row_b, textvariable=self.var_bench_w, width=6, justify=tk.RIGHT).pack(side=tk.LEFT, padx=4)

        ttk.Button(
            lf_norm,
            text="Calcular / Atualizar Pré-visualização",
            style="Accent.TButton",
            command=self.run_preview_calculation,
        ).pack(fill=tk.X, pady=(8, 0))

        # --- 3. Quantitativos e Alertas ---
        lf_res = ttk.LabelFrame(left, text="3. Quantitativos de Terraplenagem", padding=8)
        lf_res.pack(fill=tk.BOTH, expand=True, pady=(0, 6))

        self.lbl_quant = ttk.Label(
            lf_res,
            text="Carregue uma Malha e uma Laje e clique em 'Calcular / Atualizar Pré-visualização'.",
            justify=tk.LEFT,
            wraplength=395,
        )
        self.lbl_quant.pack(anchor=tk.W)

        self.lbl_warnings = ttk.Label(lf_res, text="", style="Warn.TLabel", wraplength=395, justify=tk.LEFT)
        self.lbl_warnings.pack(anchor=tk.W, pady=(6, 0))

        ttk.Label(
            lf_res,
            text="Nota: Parâmetros normativos para modelagem BIM e estudo preliminar. Validar com sondagem SPT e projeto geotécnico.",
            foreground="#666666",
            font=("Segoe UI", 7),
            wraplength=395,
        ).pack(anchor=tk.W, side=tk.BOTTOM, pady=(4, 0))

        # --- 4. Ações no Archicad ---
        act = ttk.Frame(left)
        act.pack(fill=tk.X)

        self.btn_apply = ttk.Button(
            act,
            text="Aplicar na Malha Original (Archicad)",
            style="Accent.TButton",
            command=self.apply_to_archicad,
        )
        self.btn_apply.pack(fill=tk.X, pady=(0, 4))

        act2 = ttk.Frame(act)
        act2.pack(fill=tk.X)
        self.btn_copy = ttk.Button(
            act2, text="Criar Cópia Terraplenada", command=self.create_copy_in_archicad
        )
        self.btn_copy.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 3))
        self.btn_restore = ttk.Button(
            act2, text="Restaurar Original", command=self.restore_original
        )
        self.btn_restore.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(3, 0))

        # --- Painel Direito: Planta + Corte Transversal ---
        right_paned = ttk.PanedWindow(right, orient=tk.VERTICAL)
        right_paned.pack(fill=tk.BOTH, expand=True)

        plan_frame = ttk.Frame(right_paned)
        prof_frame = ttk.Frame(right_paned)
        right_paned.add(plan_frame, weight=3)
        right_paned.add(prof_frame, weight=1)

        ttk.Label(plan_frame, text="Pré-visualização em Planta (Corte = Vermelho | Aterro = Verde | Platô = Ciano | Laje = Amarelo)", style="Header.TLabel").pack(anchor=tk.W, pady=(0, 3))
        self.canvas_plan = tk.Canvas(plan_frame, bg="#16191f", highlightthickness=1, highlightbackground="#333842")
        self.canvas_plan.pack(fill=tk.BOTH, expand=True)
        self.canvas_plan.bind("<Configure>", lambda _e: self._draw_previews())

        ttk.Label(prof_frame, text="Perfil Transversal (Centro da Laje: Cinza = Terreno Natural | Ciano = Terraplenado)", style="Header.TLabel").pack(anchor=tk.W, pady=(4, 3))
        self.canvas_prof = tk.Canvas(prof_frame, bg="#16191f", height=175, highlightthickness=1, highlightbackground="#333842")
        self.canvas_prof.pack(fill=tk.BOTH, expand=True)
        self.canvas_prof.bind("<Configure>", lambda _e: self._draw_previews())

        # Status bar
        ttk.Label(self, textvariable=self.var_status, relief=tk.SUNKEN, anchor=tk.W, padding=(8, 3)).pack(fill=tk.X, side=tk.BOTTOM)

    # -----------------------------------------------------------------------
    # Conexão e Carregamento
    # -----------------------------------------------------------------------

    def _run_bg(self, fn, on_done) -> None:
        def worker() -> None:
            try:
                res = fn()
                self.after(0, lambda: on_done(res, None))
            except Exception as exc:
                self.after(0, lambda: on_done(None, exc))

        threading.Thread(target=worker, daemon=True).start()

    def refresh_archicads(self) -> None:
        self.var_status.set("Procurando instâncias ativas do Archicad...")

        def done(instances, err) -> None:
            if err:
                self.var_status.set(f"Erro: {err}")
                return
            self.instances = instances or []
            self.combo_ac["values"] = [f"{i['name']} (porta {i['port']})" for i in self.instances]
            if self.instances:
                self.combo_ac.current(0)
                self.client = ArchicadTapirHTTPClient(port=self.instances[0]["port"])
                self.var_status.set(
                    f"Conectado a {self.instances[0]['name']} (porta {self.instances[0]['port']}). "
                    "Selecione a Malha e a Laje no Archicad ou clique em 'Listar Malhas e Lajes'."
                )
            else:
                self.client = None
                self.var_status.set("Nenhum Archicad com Tapir encontrado nas portas 19723–19743.")

        self._run_bg(discover_archicads, done)

    def _on_instance_selected(self, _e=None) -> None:
        idx = self.combo_ac.current()
        if 0 <= idx < len(self.instances):
            self.client = ArchicadTapirHTTPClient(port=self.instances[idx]["port"])

    def _on_preset_selected(self, _e=None) -> None:
        name = self.var_preset.get()
        for p in NORMATIVE_PRESETS:
            if p.name == name:
                self.lbl_norm_info.config(text=p.reference)
                if p.name != "Personalizado":
                    self.var_cut_h.set(f"{p.cut_ratio_h:.2f}")
                    self.var_fill_h.set(f"{p.fill_ratio_h:.2f}")
                    self.var_margin.set(f"{p.plateau_margin_m:.2f}")
                    self.var_benches.set(p.use_benches)
                    self.var_bench_h.set(f"{p.bench_height_m:.1f}")
                    self.var_bench_w.set(f"{p.bench_width_m:.1f}")
                break

    def _ensure_client(self) -> ArchicadTapirHTTPClient | None:
        if not self.client:
            messagebox.showwarning("Archicad não conectado", "Conecte-se a uma instância do Archicad primeiro.")
            return None
        return self.client

    def load_from_selection(self) -> None:
        client = self._ensure_client()
        if not client:
            return
        self.var_status.set("Lendo seleção no Archicad...")

        def task():
            stories = client.get_stories()
            guids = client.get_selected_elements()
            sel_elems = client.get_elements_details(["Mesh", "Slab"], guids) if guids else []
            meshes = [e for e in sel_elems if e.get("type") == "Mesh"]
            slabs = [e for e in sel_elems if e.get("type") == "Slab"]
            # Se o usuário selecionou só a Laje, busca automaticamente todas as Malhas do projeto
            if not meshes:
                meshes = client.get_elements_details(["Mesh"], None)
            if not slabs:
                slabs = client.get_elements_details(["Slab"], None)
            return stories, meshes, slabs

        self._run_bg(task, self._on_elements_loaded)

    def load_all_project(self) -> None:
        client = self._ensure_client()
        if not client:
            return
        self.var_status.set("Carregando Malhas, Lajes e Pavimentos do projeto...")

        def task():
            stories = client.get_stories()
            meshes = client.get_elements_details(["Mesh"], None)
            slabs = client.get_elements_details(["Slab"], None)
            return stories, meshes, slabs

        self._run_bg(task, self._on_elements_loaded)

    def _on_elements_loaded(self, result, err) -> None:
        if err:
            messagebox.showerror("Erro ao carregar elementos", str(err))
            self.var_status.set(f"Erro: {err}")
            return
        stories, meshes, slabs = result
        self.stories = stories
        self.meshes = meshes
        self.slabs = slabs

        for m in meshes:
            g = extract_guid(m)
            if g and g not in self.original_mesh_snapshots:
                self.original_mesh_snapshots[g] = json.loads(json.dumps(m["details"]))

        mesh_labels = []
        for i, m in enumerate(meshes):
            det = m["details"]
            n_pts = len(det.get("polygonCoordinates") or []) + sum(
                len(s.get("coordinates") or []) for s in (det.get("sublines") or [])
            )
            mesh_labels.append(f"{m.get('id') or f'Malha {i+1}'}  ({n_pts} pts)")

        slab_labels = []
        for i, s in enumerate(slabs):
            zb, zt = get_slab_elevations(s, stories)
            slab_labels.append(f"{s.get('id') or f'Laje {i+1}'}  (Base {zb:+.2f}m / Topo {zt:+.2f}m)")

        self.combo_mesh["values"] = mesh_labels
        self.combo_slab["values"] = slab_labels

        if meshes:
            # Pré-seleciona a malha que contém a primeira laje (ou a primeira malha)
            best_m = 0
            if slabs:
                s0_pts = slabs[0]["details"].get("polygonOutline") or []
                if s0_pts:
                    sx, sy = s0_pts[0]["x"], s0_pts[0]["y"]
                    for idx, m in enumerate(meshes):
                        ring = ensure_ccw([(p["x"], p["y"]) for p in (m["details"].get("polygonCoordinates") or [])])
                        if point_in_polygon(sx, sy, ring):
                            best_m = idx
                            break
            self.combo_mesh.current(best_m)
        if slabs:
            self.combo_slab.current(0)

        self.var_status.set(f"Carregado: {len(meshes)} malha(s) e {len(slabs)} laje(s).")
        if meshes and slabs:
            self.run_preview_calculation()

    # -----------------------------------------------------------------------
    # Cálculo de Terraplenagem e Preview
    # -----------------------------------------------------------------------

    def _parse_float(self, var: tk.StringVar, default: float) -> float:
        try:
            return float(var.get().replace(",", ".").strip())
        except ValueError:
            return default

    def _get_active_pair(self) -> tuple[dict[str, Any], dict[str, Any]] | None:
        mi = self.combo_mesh.current()
        si = self.combo_slab.current()
        if mi < 0 or mi >= len(self.meshes) or si < 0 or si >= len(self.slabs):
            messagebox.showinfo("Seleção incompleta", "Selecione uma Malha e uma Laje primeiro.")
            return None
        return self.meshes[mi], self.slabs[si]

    def _build_params(self, slab: dict[str, Any]) -> GradingParams:
        zb, zt = get_slab_elevations(slab, self.stories)
        base_z = zb if self.var_z_mode.get() == "bottom" else zt
        offset = self._parse_float(self.var_z_offset, 0.0)
        return GradingParams(
            target_z_abs=base_z + offset,
            cut_ratio_h=max(0.1, self._parse_float(self.var_cut_h, 1.25)),
            fill_ratio_h=max(0.1, self._parse_float(self.var_fill_h, 1.50)),
            plateau_margin_m=max(0.0, self._parse_float(self.var_margin, 1.0)),
            use_benches=bool(self.var_benches.get()),
            bench_height_m=max(0.5, self._parse_float(self.var_bench_h, 4.0)),
            bench_width_m=max(0.2, self._parse_float(self.var_bench_w, 2.0)),
            step_m=max(0.4, self._parse_float(self.var_step, 1.25)),
        )

    def run_preview_calculation(self) -> None:
        pair = self._get_active_pair()
        if not pair:
            return
        mesh, slab = pair
        params = self._build_params(slab)
        self.var_status.set("Calculando superfície TIN, taludes e volumes de corte/aterro...")

        def task():
            return compute_grading(mesh, slab, self.stories, params)

        def done(res: GradingResult | None, err) -> None:
            if err:
                messagebox.showerror("Erro no cálculo", str(err))
                self.var_status.set(f"Erro: {err}")
                return
            assert res is not None
            self.last_result = res
            balance = res.cut_volume_m3 - res.fill_volume_m3
            bal_txt = (
                f"Bota-fora (sobra): {balance:,.1f} m³"
                if balance >= 0
                else f"Empréstimo (falta): {-balance:,.1f} m³"
            ).replace(",", ".")

            ang_cut = math.degrees(math.atan2(1.0, params.cut_ratio_h))
            ang_fill = math.degrees(math.atan2(1.0, params.fill_ratio_h))

            summary = (
                f"Cota do Platô (abs): {params.target_z_abs:+.2f} m\n"
                f"Inclinações: Corte 1:{params.cut_ratio_h:.2f} ({ang_cut:.1f}°)  |  Aterro 1:{params.fill_ratio_h:.2f} ({ang_fill:.1f}°)\n"
                f"Área do Platô: {res.plateau_area_m2:,.1f} m²   |   Área Terraplenada: {res.graded_area_m2:,.1f} m²\n"
                f"Volume de Corte: {res.cut_volume_m3:,.1f} m³  (H máx: {res.max_cut_h_m:.2f} m)\n"
                f"Volume de Aterro: {res.fill_volume_m3:,.1f} m³  (H máx: {res.max_fill_h_m:.2f} m)\n"
                f"Balanço: {bal_txt}"
            ).replace(",", ".")
            self.lbl_quant.config(text=summary)
            self.lbl_warnings.config(text="\n".join(f"⚠ {w}" for w in res.warnings))
            self._draw_previews()
            self.var_status.set("Pré-visualização pronta! Revise os taludes e clique em 'Aplicar' ou 'Criar Cópia'.")

        self._run_bg(task, done)

    # -----------------------------------------------------------------------
    # Renderização 2D (Planta + Perfil Transversal)
    # -----------------------------------------------------------------------

    def _draw_previews(self) -> None:
        self._draw_plan()
        self._draw_profile()

    def _draw_plan(self) -> None:
        c = self.canvas_plan
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        if w < 30 or h < 30:
            return
        mi = self.combo_mesh.current()
        si = self.combo_slab.current()
        if mi < 0 or mi >= len(self.meshes) or si < 0 or si >= len(self.slabs):
            c.create_text(w / 2, h / 2, text="Carregue Malha + Laje para visualizar", fill="#8a93a2", font=("Segoe UI", 11))
            return

        mesh_det = self.meshes[mi]["details"]
        slab_det = self.slabs[si]["details"]
        res = self.last_result

        xs = [p["x"] for p in (mesh_det.get("polygonCoordinates") or [])]
        ys = [p["y"] for p in (mesh_det.get("polygonCoordinates") or [])]
        if not xs or not ys:
            return
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        span_x = max(max_x - min_x, 1e-6)
        span_y = max(max_y - min_y, 1e-6)
        pad = 24.0
        scale = min((w - 2 * pad) / span_x, (h - 2 * pad) / span_y)
        cx_w, cy_w = 0.5 * (min_x + max_x), 0.5 * (min_y + max_y)

        def to_scr(x: float, y: float) -> tuple[float, float]:
            return w * 0.5 + (x - cx_w) * scale, h * 0.5 - (y - cy_w) * scale

        def draw_pts(pts: list[tuple[float, float]], color: str, width: float = 1.2, close: bool = False) -> None:
            if len(pts) < 2:
                return
            flat: list[float] = []
            for px, py in pts:
                sx, sy = to_scr(px, py)
                flat.extend((sx, sy))
            if close:
                sx, sy = to_scr(pts[0][0], pts[0][1])
                flat.extend((sx, sy))
            c.create_line(*flat, fill=color, width=width)

        # Curvas de nível originais (cinza)
        for sub in mesh_det.get("sublines") or []:
            pts = [(p["x"], p["y"]) for p in (sub.get("coordinates") or [])]
            draw_pts(pts, "#363c47", width=1.0)
        # Contorno da malha
        m_pts = [(p["x"], p["y"]) for p in (mesh_det.get("polygonCoordinates") or [])]
        draw_pts(m_pts, "#6c7587", width=1.5)

        if res is not None:
            # Raios de talude (corte vermelho, aterro verde)
            for p_in, p_out, kind in zip(res.plateau_ring, res.daylight_ring, res.daylight_kind):
                col = "#e63946" if kind == "cut" else ("#2ec4b6" if kind == "fill" else "#8a93a2")
                x1, y1 = to_scr(p_in[0], p_in[1])
                x2, y2 = to_scr(p_out[0], p_out[1])
                c.create_line(x1, y1, x2, y2, fill=col, width=1.0)

            # Bermas
            for seg, mode in res.bench_segments:
                col = "#ff9f1c" if mode == "cut" else "#80ed99"
                draw_pts([(p[0], p[1]) for p in seg], col, width=1.6)

            # Crista / Pé do talude (Daylight)
            n_d = len(res.daylight_ring)
            for i in range(n_d):
                a = res.daylight_ring[i]
                b = res.daylight_ring[(i + 1) % n_d]
                kind = res.daylight_kind[i]
                col = "#ff4d6d" if kind == "cut" else ("#38b000" if kind == "fill" else "#adb5bd")
                x1, y1 = to_scr(a[0], a[1])
                x2, y2 = to_scr(b[0], b[1])
                c.create_line(x1, y1, x2, y2, fill=col, width=2.2)

            # Platô
            draw_pts(res.plateau_ring, "#4cc9f0", width=2.0, close=True)

        # Laje selecionada (amarelo)
        s_pts = [(p["x"], p["y"]) for p in (slab_det.get("polygonOutline") or [])]
        draw_pts(s_pts, "#ffd166", width=2.4)

    def _draw_profile(self) -> None:
        c = self.canvas_prof
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        if w < 30 or h < 30 or not self.last_result:
            return
        orig = self.last_result.profile_orig
        new = self.last_result.profile_new
        if len(orig) < 2:
            return

        xs = [p[0] for p in orig]
        zs = [p[1] for p in orig] + [p[1] for p in new]
        min_x, max_x = min(xs), max(xs)
        min_z, max_z = min(zs), max(zs)
        span_x = max(max_x - min_x, 1e-3)
        span_z = max(max_z - min_z, 1.0)
        pad_x, pad_y = 36.0, 18.0

        def to_scr(x: float, z: float) -> tuple[float, float]:
            sx = pad_x + (x - min_x) / span_x * (w - 2 * pad_x)
            sy = (h - pad_y) - (z - min_z) / span_z * (h - 2 * pad_y)
            return sx, sy

        # Linha de referência Z min/max
        c.create_text(4, pad_y, text=f"{max_z:+.1f}m", fill="#8a93a2", anchor=tk.W, font=("Segoe UI", 8))
        c.create_text(4, h - pad_y, text=f"{min_z:+.1f}m", fill="#8a93a2", anchor=tk.W, font=("Segoe UI", 8))

        # Hachura de corte (vermelho) e aterro (verde) entre curvas
        for i in range(len(orig)):
            xo, zo = orig[i]
            _, zn = new[i]
            if abs(zo - zn) > 0.02:
                x1, y1 = to_scr(xo, zo)
                x2, y2 = to_scr(xo, zn)
                col = "#7f1d1d" if zo > zn else "#14532d"
                c.create_line(x1, y1, x2, y2, fill=col, width=2.0)

        flat_orig: list[float] = []
        for x, z in orig:
            flat_orig.extend(to_scr(x, z))
        c.create_line(*flat_orig, fill="#9ca3af", width=1.6, dash=(4, 3))

        flat_new: list[float] = []
        for x, z in new:
            flat_new.extend(to_scr(x, z))
        c.create_line(*flat_new, fill="#4cc9f0", width=2.4)

    # -----------------------------------------------------------------------
    # Aplicar / Criar Cópia / Restaurar no Archicad
    # -----------------------------------------------------------------------

    def apply_to_archicad(self) -> None:
        client = self._ensure_client()
        pair = self._get_active_pair()
        if not client or not pair:
            return
        if self.last_result is None:
            self.run_preview_calculation()
            return
        mesh, _ = pair
        guid = extract_guid(mesh)
        if not guid:
            return

        new_det = self.last_result.new_details
        mesh_data: dict[str, Any] = {
            "sublines": new_det["sublines"],
        }
        if new_det.get("_outlineChanged"):
            mesh_data["polygonCoordinates"] = new_det["polygonCoordinates"]
            if new_det.get("polygonArcs"):
                mesh_data["polygonArcs"] = new_det["polygonArcs"]

        self.var_status.set("Aplicando terraplenagem na Malha no Archicad...")
        self.btn_apply.config(state=tk.DISABLED)

        def done(_res, err) -> None:
            self.btn_apply.config(state=tk.NORMAL)
            if err:
                messagebox.showerror("Erro ao aplicar", str(err))
                self.var_status.set(f"Erro: {err}")
                return
            mesh["details"] = json.loads(json.dumps(new_det))
            self.var_status.set("Malha atualizada com sucesso no Archicad! (Use Ctrl+Z ou 'Restaurar Original' para desfazer.)")

        self._run_bg(
            lambda: client.modify_meshes([{"elementId": {"guid": guid}, "meshData": mesh_data}]),
            done,
        )

    def create_copy_in_archicad(self) -> None:
        client = self._ensure_client()
        pair = self._get_active_pair()
        if not client or not pair or self.last_result is None:
            messagebox.showinfo("Calcule primeiro", "Clique em 'Calcular / Atualizar Pré-visualização' antes de criar a cópia.")
            return
        mesh, _ = pair
        payload = build_create_mesh_payload(mesh, self.last_result.new_details)

        self.var_status.set("Criando cópia terraplenada no Archicad...")
        self.btn_copy.config(state=tk.DISABLED)

        def done(_res, err) -> None:
            self.btn_copy.config(state=tk.NORMAL)
            if err:
                messagebox.showerror("Erro ao criar cópia", str(err))
                self.var_status.set(f"Erro: {err}")
                return
            self.var_status.set("Cópia terraplenada criada no Archicad com sufixo '-TERR'!")

        self._run_bg(lambda: client.create_meshes([payload]), done)

    def restore_original(self) -> None:
        client = self._ensure_client()
        pair = self._get_active_pair()
        if not client or not pair:
            return
        mesh, _ = pair
        guid = extract_guid(mesh)
        if not guid or guid not in self.original_mesh_snapshots:
            return
        orig = json.loads(json.dumps(self.original_mesh_snapshots[guid]))
        mesh_data: dict[str, Any] = {
            "polygonCoordinates": orig.get("polygonCoordinates") or [],
            "sublines": orig.get("sublines") or [],
            "holes": orig.get("holes") or [],
        }
        if orig.get("polygonArcs"):
            mesh_data["polygonArcs"] = orig["polygonArcs"]

        self.var_status.set("Restaurando Malha original no Archicad...")
        self.btn_restore.config(state=tk.DISABLED)

        def done(_res, err) -> None:
            self.btn_restore.config(state=tk.NORMAL)
            if err:
                messagebox.showerror("Erro ao restaurar", str(err))
                self.var_status.set(f"Erro: {err}")
                return
            mesh["details"] = orig
            self.last_result = None
            self._draw_previews()
            self.var_status.set("Malha original restaurada no Archicad.")

        self._run_bg(
            lambda: client.modify_meshes([{"elementId": {"guid": guid}, "meshData": mesh_data}]),
            done,
        )


def main() -> None:
    app = GradingApp()
    app.mainloop()


if __name__ == "__main__":
    main()
