#!/usr/bin/env python3
"""Modelador de Terreno 3D a partir de DWG/DXF de Topografia para Archicad.

Fluxo completo em interface gráfica (Tkinter):
  1. Importa DWG (com conversão automática via ODA File Converter / LibreDWG ou guia ODA) ou DXF.
  2. Permite selecionar área de recorte na planta (excluindo prancha, carimbo e desenhos externos).
  3. Exibe o levantamento em Planta 2D e em 3D interativo (órbita + zoom + malha TIN).
  4. Permite ocultar linhas/layers indesejados e classificar curvas em categorias
     (ex.: "Terreno Principal", "Calçada", "Rua / Via", etc.).
  5. Define uma Curva Mestre vinculada ao Nível Zero (0,00 m) do projeto.
  6. Aplica afastamento vertical (offset Z) por categoria (ex.: -0,50 m na Calçada).
  7. Gera o terreno 3D (TIN) e exporta para o Archicad em:
     - Envio direto ao Archicad via Tapir Add-On (CreateMeshes)
     - .OBJ (Malha 3D triangulada por categoria)
     - .TXT XYZ (Dados de Levantamento nativos do Archicad)
     - .DXF 3D (Curvas 3D limpas por layer/categoria)

Salvo em: C:\\Users\\FlaPavani\\Documents\\Tapir\\custom-scripts\\modelar_terreno_dwg.py
"""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
from dataclasses import dataclass, field
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Any
import urllib.error
import urllib.request

# Garante acesso ao ezdxf mesmo quando executado pelo Python global do Tapir
_EXTRA_SITE_PACKAGES = [
    r"D:\ARCHICAD\TAPIR\.venv\Lib\site-packages",
]
for _sp in _EXTRA_SITE_PACKAGES:
    if os.path.isdir(_sp) and _sp not in sys.path:
        sys.path.append(_sp)

try:
    import ezdxf  # type: ignore
except ImportError:
    ezdxf = None


# ---------------------------------------------------------------------------
# Conversão DWG -> DXF (ODA File Converter / LibreDWG)
# ---------------------------------------------------------------------------

ODA_SEARCH_PATHS = [
    Path(r"C:\Program Files\ODA"),
    Path(r"C:\Program Files (x86)\ODA"),
]
LIBREDWG_EXE = Path(r"D:\ARCHICAD\TAPIR\tools\libredwg\dwg2dxf.exe")


def find_oda_converter() -> Path | None:
    """Procura o executável ODAFileConverter.exe nas pastas padrão."""
    env_path = os.environ.get("ODA_FILE_CONVERTER")
    if env_path and Path(env_path).is_file():
        return Path(env_path)
    for base in ODA_SEARCH_PATHS:
        if base.is_dir():
            for exe in sorted(base.rglob("ODAFileConverter.exe"), reverse=True):
                return exe
    which = shutil.which("ODAFileConverter")
    return Path(which) if which else None


def find_libredwg() -> Path | None:
    if LIBREDWG_EXE.is_file():
        return LIBREDWG_EXE
    which = shutil.which("dwg2dxf")
    return Path(which) if which else None


def convert_dwg_to_dxf(dwg_path: Path, oda_custom_path: Path | None = None) -> tuple[Path, str]:
    """Converte um arquivo .DWG para .DXF temporário usando ODA ou LibreDWG.

    Retorna (caminho_dxf, nome_conversor_usado).
    """
    tmp_dir = Path(tempfile.mkdtemp(prefix="topo_dwg_"))
    in_dir = tmp_dir / "in"
    out_dir = tmp_dir / "out"
    in_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. Tenta ODA File Converter (mais fiel a versões recentes de AutoCAD)
    oda = oda_custom_path if (oda_custom_path and oda_custom_path.is_file()) else find_oda_converter()
    if oda is not None:
        in_copy = in_dir / dwg_path.name
        shutil.copy2(dwg_path, in_copy)
        # Sintaxe CLI: ODAFileConverter <InputDir> <OutputDir> <Version> <Format> <Recurse> <Audit>
        cmd = [str(oda), str(in_dir), str(out_dir), "ACAD2018", "DXF", "0", "1"]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        dxf_candidate = out_dir / (dwg_path.stem + ".dxf")
        if dxf_candidate.is_file():
            return dxf_candidate, f"ODA File Converter ({oda.name})"
        # Procura qualquer .dxf gerado
        dxfs = list(out_dir.glob("*.dxf"))
        if dxfs:
            return dxfs[0], f"ODA File Converter ({oda.name})"

    # 2. Tenta LibreDWG (dwg2dxf.exe)
    ldwg = find_libredwg()
    if ldwg is not None:
        dxf_out = out_dir / (dwg_path.stem + ".dxf")
        cmd = [str(ldwg), "-o", str(dxf_out), str(dwg_path)]
        subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if dxf_out.is_file() and dxf_out.stat().st_size > 100:
            return dxf_out, "LibreDWG (dwg2dxf)"

    raise RuntimeError(
        "Não foi possível converter o arquivo DWG automaticamente.\n\n"
        "Instale o ODA File Converter (gratuito) ou converta o DWG para DXF manualmente:\n"
        "1. Baixe o ODA File Converter em opendesign.com/guestfiles/oda_file_converter\n"
        "2. Escolha a pasta de entrada com o DWG e a pasta de saída\n"
        "3. Selecione versão '2018 ASCII DXF' e clique em Start\n"
        "4. Abra o arquivo .DXF gerado neste script."
    )


# ---------------------------------------------------------------------------
# Modelos de Dados (Curvas, Categorias e Malha 3D)
# ---------------------------------------------------------------------------

Pt2 = tuple[float, float]
Pt3 = tuple[float, float, float]


@dataclass
class Category:
    name: str
    color: str
    z_offset: float = 0.0
    visible: bool = True


DEFAULT_CATEGORIES: list[Category] = [
    Category(name="Terreno Principal", color="#2ec4b6", z_offset=0.00, visible=True),
    Category(name="Calçada", color="#ff9f1c", z_offset=-0.50, visible=True),
    Category(name="Rua / Via", color="#4cc9f0", z_offset=-0.65, visible=True),
    Category(name="Talude / Outros", color="#c77dff", z_offset=0.00, visible=True),
]


@dataclass
class TopoCurve:
    cid: int
    layer: str
    entity_type: str
    points: list[Pt3]          # Em metros, coordenadas originais do DXF
    closed: bool = False
    visible: bool = True
    category: str = "Terreno Principal"
    clipped_out: bool = False  # True quando excluída pela área de recorte

    @property
    def z_mean(self) -> float:
        if not self.points:
            return 0.0
        return sum(p[2] for p in self.points) / len(self.points)

    @property
    def z_min(self) -> float:
        return min((p[2] for p in self.points), default=0.0)

    @property
    def z_max(self) -> float:
        return max((p[2] for p in self.points), default=0.0)

    @property
    def bbox_2d(self) -> tuple[float, float, float, float]:
        xs = [p[0] for p in self.points]
        ys = [p[1] for p in self.points]
        return (min(xs), min(ys), max(xs), max(ys))


@dataclass
class GeneratedMesh3D:
    category: str
    color: str
    vertices: list[Pt3]                      # Já com Z nivelado + offset (e XY centralizado se escolhido)
    triangles: list[tuple[int, int, int]]
    hull_2d: list[Pt2]
    sublines: list[list[Pt3]]                # Curvas originais ajustadas para Tapir CreateMeshes


# ---------------------------------------------------------------------------
# Leitura de DXF (via ezdxf)
# ---------------------------------------------------------------------------

UNIT_SCALES = {
    "Metros (m)": 1.0,
    "Centímetros (cm)": 0.01,
    "Milímetros (mm)": 0.001,
}


def detect_dxf_unit(doc: Any) -> str:
    """Detecta a unidade provável do DXF via $INSUNITS."""
    try:
        ins = int(doc.header.get("$INSUNITS", 6))
    except Exception:
        ins = 6
    if ins == 4:
        return "Milímetros (mm)"
    if ins == 5:
        return "Centímetros (cm)"
    return "Metros (m)"


def _sample_bulge_arc(p1: Pt2, p2: Pt2, bulge: float, z: float, segments: int = 8) -> list[Pt3]:
    if abs(bulge) < 1e-6:
        return [(p1[0], p1[1], z)]
    dx = p2[0] - p1[0]
    dy = p2[1] - p1[1]
    chord = math.hypot(dx, dy)
    if chord < 1e-9:
        return [(p1[0], p1[1], z)]
    theta = 4.0 * math.atan(bulge)
    radius = chord / (2.0 * math.sin(abs(theta) / 2.0))
    # Centro do arco
    mx, my = 0.5 * (p1[0] + p2[0]), 0.5 * (p1[1] + p2[1])
    nx, ny = -dy / chord, dx / chord
    h = radius * math.cos(abs(theta) / 2.0)
    sign = 1.0 if bulge > 0 else -1.0
    if abs(theta) > math.pi:
        sign = -sign
    cx, cy = mx + sign * h * nx, my + sign * h * ny
    a1 = math.atan2(p1[1] - cy, p1[0] - cx)
    steps = max(2, int(math.ceil(abs(theta) / (math.pi / segments))))
    out: list[Pt3] = []
    for s in range(steps):
        ang = a1 + theta * (s / steps)
        out.append((cx + radius * math.cos(ang), cy + radius * math.sin(ang), z))
    return out


def _dedup_pts3(pts: list[Pt3], eps: float = 1e-5) -> list[Pt3]:
    if len(pts) <= 1:
        return pts
    out = [pts[0]]
    for p in pts[1:]:
        if math.hypot(p[0] - out[-1][0], p[1] - out[-1][1]) > eps or abs(p[2] - out[-1][2]) > eps:
            out.append(p)
    return out


def load_curves_from_dxf(dxf_path: Path, scale_to_m: float | None = None) -> tuple[list[TopoCurve], str, float]:
    """Lê curvas de nível e entidades 2D/3D de um arquivo DXF.

    Retorna (lista_de_curvas, unidade_detectada, escala_aplicada).
    """
    if ezdxf is None:
        raise RuntimeError(
            "Biblioteca 'ezdxf' não encontrada.\n"
            "Instale com: pip install ezdxf"
        )

    doc = ezdxf.readfile(str(dxf_path))
    detected_unit = detect_dxf_unit(doc)
    scale = scale_to_m if scale_to_m is not None else UNIT_SCALES[detected_unit]

    msp = doc.modelspace()
    curves: list[TopoCurve] = []
    cid_counter = 0

    def add_curve(layer: str, etype: str, raw_pts: list[Pt3], closed: bool = False) -> None:
        nonlocal cid_counter
        pts = _dedup_pts3([(p[0] * scale, p[1] * scale, p[2] * scale) for p in raw_pts])
        if not pts:
            return
        if etype != "POINT" and len(pts) < 2:
            return
        curves.append(
            TopoCurve(
                cid=cid_counter,
                layer=layer or "0",
                entity_type=etype,
                points=pts,
                closed=closed,
            )
        )
        cid_counter += 1

    def process_entity(ent: Any, depth: int = 0) -> None:
        etype = ent.dxftype()
        layer = str(ent.dxf.layer) if ent.dxf.hasattr("layer") else "0"

        if etype == "INSERT" and depth < 3:
            try:
                for sub in ent.virtual_entities():
                    process_entity(sub, depth + 1)
            except Exception:
                pass
            return

        if etype == "LWPOLYLINE":
            elev = float(ent.dxf.elevation) if ent.dxf.hasattr("elevation") else 0.0
            raw = list(ent.get_points("xyb"))
            if not raw:
                return
            pts: list[Pt3] = []
            closed = bool(ent.closed)
            n = len(raw)
            for i in range(n):
                x1, y1, bulge = raw[i]
                if i < n - 1:
                    x2, y2, _ = raw[i + 1]
                    pts.extend(_sample_bulge_arc((x1, y1), (x2, y2), bulge, elev))
                elif closed and n >= 2:
                    x2, y2, _ = raw[0]
                    pts.extend(_sample_bulge_arc((x1, y1), (x2, y2), bulge, elev))
                    pts.append((x2, y2, elev))
                else:
                    pts.append((x1, y1, elev))
            add_curve(layer, etype, pts, closed=closed)

        elif etype == "POLYLINE":
            pts = []
            closed = bool(ent.is_closed)
            elev = 0.0
            if ent.dxf.hasattr("elevation"):
                try:
                    elev = float(ent.dxf.elevation.z)
                except Exception:
                    elev = 0.0
            for v in ent.vertices:
                loc = v.dxf.location
                z = float(loc.z) if abs(float(loc.z)) > 1e-9 else elev
                pts.append((float(loc.x), float(loc.y), z))
            if closed and len(pts) >= 3:
                pts.append(pts[0])
            add_curve(layer, etype, pts, closed=closed)

        elif etype == "SPLINE":
            try:
                pts = [(float(v.x), float(v.y), float(v.z)) for v in ent.flattening(0.25 / max(scale, 1e-6))]
                add_curve(layer, etype, pts, closed=bool(ent.closed))
            except Exception:
                pass

        elif etype == "LINE":
            s = ent.dxf.start
            e = ent.dxf.end
            add_curve(layer, etype, [(float(s.x), float(s.y), float(s.z)), (float(e.x), float(e.y), float(e.z))])

        elif etype == "ARC":
            c = ent.dxf.center
            r = float(ent.dxf.radius)
            a1 = math.radians(float(ent.dxf.start_angle))
            a2 = math.radians(float(ent.dxf.end_angle))
            if a2 <= a1:
                a2 += 2.0 * math.pi
            steps = max(6, int(math.ceil((a2 - a1) / (math.pi / 12.0))))
            pts = [
                (float(c.x) + r * math.cos(a1 + (a2 - a1) * i / steps),
                 float(c.y) + r * math.sin(a1 + (a2 - a1) * i / steps),
                 float(c.z))
                for i in range(steps + 1)
            ]
            add_curve(layer, etype, pts, closed=False)

        elif etype == "CIRCLE":
            c = ent.dxf.center
            r = float(ent.dxf.radius)
            steps = 24
            pts = [
                (float(c.x) + r * math.cos(2.0 * math.pi * i / steps),
                 float(c.y) + r * math.sin(2.0 * math.pi * i / steps),
                 float(c.z))
                for i in range(steps + 1)
            ]
            add_curve(layer, etype, pts, closed=True)

        elif etype == "POINT":
            loc = ent.dxf.location
            add_curve(layer, etype, [(float(loc.x), float(loc.y), float(loc.z))], closed=False)

    for entity in msp:
        process_entity(entity)

    return curves, detected_unit, scale


# ---------------------------------------------------------------------------
# Geometria 3D: Fecho Convexo, Triangulação Delaunay (TIN) e Exportadores
# ---------------------------------------------------------------------------

def convex_hull_2d(points: list[Pt2]) -> list[Pt2]:
    """Algoritmo Monotone Chain de Andrew para contorno externo 2D (CCW)."""
    pts = sorted(set((round(p[0], 5), round(p[1], 5)) for p in points))
    if len(pts) <= 2:
        return pts

    def cross(o: Pt2, a: Pt2, b: Pt2) -> float:
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower: list[Pt2] = []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)

    upper: list[Pt2] = []
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)

    return lower[:-1] + upper[:-1]


def _thin_points_3d(points: list[Pt3], max_points: int = 1200) -> list[Pt3]:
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


def delaunay_triangulate_2d(points: list[Pt3]) -> list[tuple[int, int, int]]:
    """Bowyer-Watson 2D para gerar malha TIN a partir de pontos 3D."""
    n = len(points)
    if n < 3:
        return []
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    dmax = max(max_x - min_x, max_y - min_y, 1.0)
    mid_x, mid_y = 0.5 * (min_x + max_x), 0.5 * (min_y + max_y)

    all_pts: list[Pt2] = [(p[0], p[1]) for p in points]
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

    ux, uy, r2 = circumcircle(n, n + 1, n + 2)
    tris: list[tuple[int, int, int, float, float, float]] = [(n, n + 1, n + 2, ux, uy, r2)]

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
        edges: dict[tuple[int, int], int] = {}
        for a, b, c, *_ in bad:
            for u, v in ((a, b), (b, c), (c, a)):
                key = (u, v) if u < v else (v, u)
                edges[key] = edges.get(key, 0) + 1
        for (u, v), cnt in edges.items():
            if cnt == 1:
                ux, uy, r2 = circumcircle(u, v, p_idx)
                if r2 >= 0.0:
                    good.append((u, v, p_idx, ux, uy, r2))
        tris = good

    return [(a, b, c) for a, b, c, *_ in tris if a < n and b < n and c < n]


def _rdp_3d(points: list[Pt3], tol_m: float = 0.05) -> list[Pt3]:
    """Simplificação leve 3D para evitar excesso de pontos ao enviar ao Archicad."""
    n = len(points)
    if n <= 2 or tol_m <= 0.0:
        return points
    tol_sq = tol_m * tol_m
    keep = [False] * n
    keep[0] = True
    keep[n - 1] = True
    stack = [(0, n - 1)]
    while stack:
        s, e = stack.pop()
        if e - s <= 1:
            continue
        ax, ay, az = points[s]
        bx, by, bz = points[e]
        vx, vy, vz = bx - ax, by - ay, bz - az
        seg_sq = vx * vx + vy * vy + vz * vz
        max_d = -1.0
        max_i = -1
        for i in range(s + 1, e):
            px, py, pz = points[i]
            wx, wy, wz = px - ax, py - ay, pz - az
            if seg_sq <= 1e-18:
                d = wx * wx + wy * wy + wz * wz
            else:
                t = max(0.0, min(1.0, (wx * vx + wy * vy + wz * vz) / seg_sq))
                d = (ax + t * vx - px) ** 2 + (ay + t * vy - py) ** 2 + (az + t * vz - pz) ** 2
            if d > max_d:
                max_d = d
                max_i = i
        if max_d > tol_sq and max_i != -1:
            keep[max_i] = True
            stack.append((s, max_i))
            stack.append((max_i, e))
    return [points[i] for i, k in enumerate(keep) if k]


def build_meshes_3d(
    curves: list[TopoCurve],
    categories: dict[str, Category],
    master_z: float,
    center_xy: bool = True,
    max_tin_pts: int = 1000,
) -> tuple[list[GeneratedMesh3D], tuple[float, float]]:
    """Gera malhas 3D trianguladas (TIN) por categoria visível.

    Retorna (lista_de_malhas, (offset_x, offset_y) aplicado).
    """
    active_curves = [
        c for c in curves
        if c.visible and not c.clipped_out and categories.get(c.category, Category(c.category, "#2ec4b6")).visible
    ]
    if not active_curves:
        return [], (0.0, 0.0)

    all_x = [p[0] for c in active_curves for p in c.points]
    all_y = [p[1] for c in active_curves for p in c.points]
    ox = 0.5 * (min(all_x) + max(all_x)) if center_xy else 0.0
    oy = 0.5 * (min(all_y) + max(all_y)) if center_xy else 0.0

    by_cat: dict[str, list[TopoCurve]] = {}
    for c in active_curves:
        by_cat.setdefault(c.category, []).append(c)

    meshes: list[GeneratedMesh3D] = []
    for cat_name, cat_curves in by_cat.items():
        cat = categories.get(cat_name, Category(cat_name, "#2ec4b6"))
        z_shift = -master_z + cat.z_offset

        raw_pts: list[Pt3] = []
        sublines: list[list[Pt3]] = []
        for c in cat_curves:
            transformed = [(p[0] - ox, p[1] - oy, p[2] + z_shift) for p in c.points]
            raw_pts.extend(transformed)
            simp = _rdp_3d(transformed, tol_m=0.05) if len(transformed) > 2 else transformed
            sublines.append(simp)

        tin_pts = _thin_points_3d(raw_pts, max_points=max_tin_pts)
        tris = delaunay_triangulate_2d(tin_pts)
        hull = convex_hull_2d([(p[0], p[1]) for p in tin_pts])
        meshes.append(
            GeneratedMesh3D(
                category=cat_name,
                color=cat.color,
                vertices=tin_pts,
                triangles=tris,
                hull_2d=hull,
                sublines=sublines,
            )
        )

    return meshes, (ox, oy)


# ---------------------------------------------------------------------------
# Exportadores para Archicad (.OBJ, .TXT XYZ, .DXF 3D e Tapir CreateMeshes)
# ---------------------------------------------------------------------------

def export_obj(meshes: list[GeneratedMesh3D], path: Path) -> None:
    """Exporta malha 3D triangulada em Wavefront OBJ (grupos por categoria)."""
    lines = [
        "# Terreno 3D gerado por modelar_terreno_dwg.py (para importacao no Archicad)",
        "# Unidades: metros",
    ]
    v_offset = 1
    for m in meshes:
        safe_name = "".join(ch if ch.isalnum() or ch in "_-" else "_" for ch in m.category)
        lines.append(f"g {safe_name}")
        lines.append(f"o {safe_name}")
        for x, y, z in m.vertices:
            # OBJ padrão em Archicad: X, Y, Z (ou Y-up; Archicad permite escolher eixo ao importar)
            lines.append(f"v {x:.5f} {y:.5f} {z:.5f}")
        for a, b, c in m.triangles:
            lines.append(f"f {a + v_offset} {b + v_offset} {c + v_offset}")
        v_offset += len(m.vertices)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def export_xyz_survey(meshes: list[GeneratedMesh3D], path: Path) -> list[Path]:
    """Exporta arquivos .TXT (X Y Z) para 'Colocar Malha a partir de Dados de Levantamento' no Archicad."""
    written: list[Path] = []
    if len(meshes) == 1:
        m = meshes[0]
        content = "\n".join(f"{x:.4f} {y:.4f} {z:.4f}" for x, y, z in m.vertices) + "\n"
        path.write_text(content, encoding="utf-8")
        written.append(path)
    else:
        for m in meshes:
            safe = "".join(ch if ch.isalnum() or ch in "_-" else "_" for ch in m.category)
            p_cat = path.with_name(f"{path.stem}_{safe}{path.suffix}")
            content = "\n".join(f"{x:.4f} {y:.4f} {z:.4f}" for x, y, z in m.vertices) + "\n"
            p_cat.write_text(content, encoding="utf-8")
            written.append(p_cat)
    return written


def export_dxf_3d(meshes: list[GeneratedMesh3D], path: Path) -> None:
    """Exporta curvas 3D limpas + 3DFACEs em DXF organizado por layers (categorias)."""
    if ezdxf is None:
        raise RuntimeError("Biblioteca 'ezdxf' necessária para exportar DXF.")
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 6  # Metros
    msp = doc.modelspace()

    for m in meshes:
        layer_curves = f"TOPO_CURVAS_{m.category.upper().replace(' ', '_')}"
        layer_faces = f"TOPO_MALHA3D_{m.category.upper().replace(' ', '_')}"
        if layer_curves not in doc.layers:
            doc.layers.add(layer_curves)
        if layer_faces not in doc.layers:
            doc.layers.add(layer_faces)

        for sub in m.sublines:
            if len(sub) == 1:
                msp.add_point(sub[0], dxfattribs={"layer": layer_curves})
            elif len(sub) >= 2:
                msp.add_polyline3d(sub, dxfattribs={"layer": layer_curves})

        for a, b, c in m.triangles:
            pa, pb, pc = m.vertices[a], m.vertices[b], m.vertices[c]
            msp.add_3dface([pa, pb, pc, pc], dxfattribs={"layer": layer_faces})

    doc.saveas(str(path))


def send_meshes_to_archicad_tapir(meshes: list[GeneratedMesh3D], port: int = 19723) -> dict[str, Any]:
    """Cria Malhas (Mesh) nativas no Archicad aberto via Tapir CreateMeshes."""
    meshes_data: list[dict[str, Any]] = []

    for m in meshes:
        if len(m.hull_2d) < 3:
            continue
        # Atribui a cada vértice do fecho convexo o Z do ponto mais próximo na nuvem
        outline_coords: list[dict[str, float]] = []
        for hx, hy in m.hull_2d:
            nearest = min(m.vertices, key=lambda p: (p[0] - hx) ** 2 + (p[1] - hy) ** 2)
            outline_coords.append({"x": round(hx, 5), "y": round(hy, 5), "z": round(nearest[2], 5)})
        outline_coords.append(dict(outline_coords[0]))

        # Sublinhas como pontos cotados isolados (100% livres de cruzamentos no triangulador do Archicad!)
        # + evita pontos exatamente em cima do contorno externo
        hull_set = {(round(hx, 3), round(hy, 3)) for hx, hy in m.hull_2d}
        sublines_payload: list[dict[str, Any]] = []
        for vx, vy, vz in m.vertices:
            if (round(vx, 3), round(vy, 3)) in hull_set:
                continue
            sublines_payload.append({"coordinates": [{"x": round(vx, 5), "y": round(vy, 5), "z": round(vz, 5)}]})

        min_z = min(p[2] for p in m.vertices)
        skirt_lvl = max(1.0, abs(min_z) + 1.0) if min_z < 0 else 1.0

        mesh_item: dict[str, Any] = {
            "id": f"Terreno - {m.category}",
            "level": 0.0,
            "skirtType": "SolidBodyWithSkirt",
            "skirtLevel": round(skirt_lvl, 2),
            "polygonCoordinates": outline_coords,
        }
        if sublines_payload:
            mesh_item["sublines"] = sublines_payload
        meshes_data.append(mesh_item)

    if not meshes_data:
        raise RuntimeError("Nenhuma malha válida (com ao menos 3 pontos) para enviar ao Archicad.")

    payload = {
        "command": "API.ExecuteAddOnCommand",
        "parameters": {
            "addOnCommandId": {
                "commandNamespace": "TapirCommand",
                "commandName": "CreateMeshes",
            },
            "addOnCommandParameters": {"meshesData": meshes_data},
        },
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            res = json.loads(resp.read().decode("utf-8"))
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Archicad não encontrado na porta {port}: {exc}") from exc

    if not res.get("succeeded"):
        raise RuntimeError(f"Erro no Archicad: {res.get('error', res)}")
    return res


def discover_archicad_port() -> int | None:
    for port in range(19723, 19744):
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}",
                data=json.dumps({"command": "API.IsAlive"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=0.3) as resp:
                body = json.loads(resp.read().decode("utf-8"))
                if body.get("succeeded") and body.get("result", {}).get("isAlive"):
                    return port
        except Exception:
            continue
    return None


# ---------------------------------------------------------------------------
# Interface Gráfica Interativa (Tkinter)
# ---------------------------------------------------------------------------

class TopoModelerApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Modelador de Terreno DWG/DXF → Archicad 3D")
        self.geometry("1320x820")
        self.minsize(1040, 680)

        # Estado do projeto
        self.source_file: Path | None = None
        self.loaded_dxf: Path | None = None
        self.oda_custom_path: Path | None = None
        self.curves: list[TopoCurve] = []
        self.selected_cids: set[int] = set()
        self.categories: dict[str, Category] = {c.name: Category(c.name, c.color, c.z_offset, c.visible) for c in DEFAULT_CATEGORIES}
        self.master_cid: int | None = None
        self.master_z: float = 0.0
        self.crop_rect: tuple[float, float, float, float] | None = None  # (x0, y0, x1, y1) em mundo
        self.generated_meshes: list[GeneratedMesh3D] = []
        self.last_xy_offset: tuple[float, float] = (0.0, 0.0)

        # Estado do Canvas 2D
        self.tool_mode = tk.StringVar(value="select")  # "select" | "crop" | "pan"
        self._zoom_2d = 1.0
        self._pan_x = 0.0
        self._pan_y = 0.0
        self._drag_origin: tuple[int, int] | None = None
        self._rubber_rect_id: int | None = None
        self._world_bounds: tuple[float, float, float, float] = (0.0, 0.0, 100.0, 100.0)

        # Estado do Canvas 3D
        self._yaw = math.radians(-38.0)
        self._pitch = math.radians(32.0)
        self._zoom_3d = 1.0
        self._z_exag = tk.DoubleVar(value=1.0)
        self._drag_3d: tuple[int, int] | None = None
        self._show_tin_3d = tk.BooleanVar(value=True)
        self._show_curves_3d = tk.BooleanVar(value=True)

        # Controles de UI
        self.var_unit = tk.StringVar(value="Metros (m)")
        self.var_assign_cat = tk.StringVar(value="Terreno Principal")
        self.var_master_info = tk.StringVar(value="Curva Mestre: não definida (Z ref = 0,00 m)")
        self.var_center_xy = tk.BooleanVar(value=True)
        self.var_status = tk.StringVar(value="Passo 1: Clique em 'Abrir DWG / DXF' para carregar o levantamento topográfico.")

        self._style_ui()
        self._build_ui()

    def _style_ui(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("vista")
        except tk.TclError:
            pass
        style.configure("Header.TLabel", font=("Segoe UI", 9, "bold"))
        style.configure("Accent.TButton", font=("Segoe UI", 9, "bold"))

    def _build_ui(self) -> None:
        # Barra superior — Passo 1 (Importação e Unidade)
        top = ttk.Frame(self, padding=(10, 7))
        top.pack(fill=tk.X)

        ttk.Button(top, text="1. Abrir DWG / DXF...", style="Accent.TButton", command=self.open_file).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(top, text="Guia ODA (DWG → DXF)", command=self.show_oda_help).pack(side=tk.LEFT, padx=(0, 10))

        ttk.Label(top, text="Unidade do arquivo:").pack(side=tk.LEFT)
        cb_unit = ttk.Combobox(top, textvariable=self.var_unit, values=list(UNIT_SCALES.keys()), state="readonly", width=16)
        cb_unit.pack(side=tk.LEFT, padx=(4, 6))
        cb_unit.bind("<<ComboboxSelected>>", lambda _e: self._reload_with_unit())

        ttk.Separator(top, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=8)

        # Ferramentas do Canvas 2D — Passo 2 e 4
        ttk.Label(top, text="Ferramenta:").pack(side=tk.LEFT, padx=(0, 4))
        ttk.Radiobutton(top, text="Selecionar Curvas", value="select", variable=self.tool_mode).pack(side=tk.LEFT, padx=2)
        ttk.Radiobutton(top, text="Área de Recorte", value="crop", variable=self.tool_mode).pack(side=tk.LEFT, padx=2)
        ttk.Radiobutton(top, text="Mover (Pan)", value="pan", variable=self.tool_mode).pack(side=tk.LEFT, padx=2)
        ttk.Button(top, text="Resetar Recorte", command=self.reset_crop).pack(side=tk.LEFT, padx=(6, 2))
        ttk.Button(top, text="Enquadrar", command=self._reset_view_2d).pack(side=tk.LEFT, padx=2)

        ttk.Separator(self, orient=tk.HORIZONTAL).pack(fill=tk.X)

        # Corpo principal
        paned = ttk.PanedWindow(self, orient=tk.HORIZONTAL)
        paned.pack(fill=tk.BOTH, expand=True, padx=10, pady=8)

        left = ttk.Frame(paned, width=410)
        right = ttk.Frame(paned)
        paned.add(left, weight=0)
        paned.add(right, weight=1)

        # --- Painel Esquerdo: Categorias e Afastamento Vertical (Passos 4 e 6) ---
        lf_cat = ttk.LabelFrame(left, text="Categorias e Afastamento Vertical (Passos 4 e 6)", padding=6)
        lf_cat.pack(fill=tk.X, pady=(0, 6))

        self.tree_cat = ttk.Treeview(lf_cat, columns=("cat", "offset", "vis", "count"), show="headings", height=5)
        self.tree_cat.heading("cat", text="Categoria")
        self.tree_cat.heading("offset", text="Offset Z (m)")
        self.tree_cat.heading("vis", text="Visível")
        self.tree_cat.heading("count", text="Curvas")
        self.tree_cat.column("cat", width=155)
        self.tree_cat.column("offset", width=80, anchor=tk.E)
        self.tree_cat.column("vis", width=55, anchor=tk.CENTER)
        self.tree_cat.column("count", width=55, anchor=tk.E)
        self.tree_cat.pack(fill=tk.X)
        self.tree_cat.bind("<Double-1>", self._on_edit_category_offset)

        cat_btns = ttk.Frame(lf_cat)
        cat_btns.pack(fill=tk.X, pady=(4, 0))
        ttk.Button(cat_btns, text="+ Categoria", command=self.add_category).pack(side=tk.LEFT, padx=2)
        ttk.Button(cat_btns, text="Editar Offset Z", command=self._on_edit_category_offset).pack(side=tk.LEFT, padx=2)
        ttk.Button(cat_btns, text="Mostrar/Ocultar", command=self.toggle_category_visibility).pack(side=tk.LEFT, padx=2)

        # Atribuição rápida para curvas selecionadas
        row_assign = ttk.Frame(lf_cat)
        row_assign.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(row_assign, text="Selecionadas →").pack(side=tk.LEFT)
        self.combo_assign = ttk.Combobox(
            row_assign, textvariable=self.var_assign_cat, state="readonly", width=18,
            values=list(self.categories.keys()),
        )
        self.combo_assign.pack(side=tk.LEFT, padx=4)
        ttk.Button(row_assign, text="Classificar", command=self.assign_selected_to_category).pack(side=tk.LEFT, padx=2)
        ttk.Button(row_assign, text="Ocultar Sel.", command=self.hide_selected_curves).pack(side=tk.LEFT, padx=2)

        # --- Painel Esquerdo: Layers do DWG (Passo 4) ---
        lf_lay = ttk.LabelFrame(left, text="Layers do DWG/DXF (Ocultar / Classificar em lote)", padding=6)
        lf_lay.pack(fill=tk.BOTH, expand=True, pady=(0, 6))

        self.tree_lay = ttk.Treeview(lf_lay, columns=("layer", "count", "zrange", "vis"), show="headings", height=6)
        self.tree_lay.heading("layer", text="Layer")
        self.tree_lay.heading("count", text="Qtd")
        self.tree_lay.heading("zrange", text="Cotas Z (m)")
        self.tree_lay.heading("vis", text="Vis.")
        self.tree_lay.column("layer", width=165)
        self.tree_lay.column("count", width=45, anchor=tk.E)
        self.tree_lay.column("zrange", width=110, anchor=tk.E)
        self.tree_lay.column("vis", width=45, anchor=tk.CENTER)
        sy = ttk.Scrollbar(lf_lay, orient=tk.VERTICAL, command=self.tree_lay.yview)
        self.tree_lay.configure(yscrollcommand=sy.set)
        self.tree_lay.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sy.pack(side=tk.RIGHT, fill=tk.Y)

        lay_btns = ttk.Frame(left)
        lay_btns.pack(fill=tk.X, pady=(0, 6))
        ttk.Button(lay_btns, text="Ocultar/Exibir Layer", command=self.toggle_layer_visibility).pack(side=tk.LEFT, padx=2)
        ttk.Button(lay_btns, text="Layer → Categoria", command=self.assign_layer_to_category).pack(side=tk.LEFT, padx=2)
        ttk.Button(lay_btns, text="Ocultar Z=0", command=self.hide_zero_z_curves).pack(side=tk.LEFT, padx=2)
        ttk.Button(lay_btns, text="Exibir Tudo", command=self.show_all_curves).pack(side=tk.LEFT, padx=2)

        # --- Painel Esquerdo: Curva Mestre = Nível 0,00 (Passo 5) ---
        lf_master = ttk.LabelFrame(left, text="Curva Mestre — Nível Zero (Passo 5)", padding=6)
        lf_master.pack(fill=tk.X, pady=(0, 6))

        ttk.Label(lf_master, textvariable=self.var_master_info, foreground="#0f5132", font=("Segoe UI", 9, "bold")).pack(anchor=tk.W)
        m_btns = ttk.Frame(lf_master)
        m_btns.pack(fill=tk.X, pady=(4, 0))
        ttk.Button(m_btns, text="Usar Curva Selecionada = 0,00", command=self.set_selected_as_master).pack(side=tk.LEFT, padx=2)
        ttk.Button(m_btns, text="Digitar Cota 0,00...", command=self.set_manual_master_z).pack(side=tk.LEFT, padx=2)

        # --- Painel Esquerdo: Gerar 3D e Exportar para Archicad (Passo 7) ---
        lf_exp = ttk.LabelFrame(left, text="Gerar Terreno 3D e Exportar para Archicad (Passo 7)", padding=6)
        lf_exp.pack(fill=tk.X)

        ttk.Checkbutton(
            lf_exp,
            text="Centralizar XY na origem (0, 0) (recomendado para UTM)",
            variable=self.var_center_xy,
        ).pack(anchor=tk.W, pady=(0, 4))

        ttk.Button(
            lf_exp,
            text="Gerar Terreno 3D (TIN) e Visualizar em 3D",
            style="Accent.TButton",
            command=self.generate_3d_terrain,
        ).pack(fill=tk.X, pady=(0, 5))

        exp_row1 = ttk.Frame(lf_exp)
        exp_row1.pack(fill=tk.X, pady=2)
        ttk.Button(exp_row1, text="Enviar Direto p/ Archicad (Tapir)", style="Accent.TButton", command=self.export_to_archicad_tapir).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=2)

        exp_row2 = ttk.Frame(lf_exp)
        exp_row2.pack(fill=tk.X, pady=2)
        ttk.Button(exp_row2, text="Exportar .OBJ (3D)", command=self.do_export_obj).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=2)
        ttk.Button(exp_row2, text="Exportar .TXT (XYZ)", command=self.do_export_xyz).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=2)
        ttk.Button(exp_row2, text="Exportar .DXF 3D", command=self.do_export_dxf).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=2)

        # --- Painel Direito: Abas Planta 2D e Visualização 3D (Passo 3) ---
        self.notebook = ttk.Notebook(right)
        self.notebook.pack(fill=tk.BOTH, expand=True)

        tab_2d = ttk.Frame(self.notebook)
        tab_3d = ttk.Frame(self.notebook)
        self.notebook.add(tab_2d, text="  Planta 2D (Recorte e Classificação)  ")
        self.notebook.add(tab_3d, text="  Visualização 3D Interativa  ")
        self.notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed)

        # Canvas 2D
        self.canvas_2d = tk.Canvas(tab_2d, bg="#15181e", highlightthickness=0)
        self.canvas_2d.pack(fill=tk.BOTH, expand=True)
        self.canvas_2d.bind("<Configure>", lambda _e: self._draw_2d())
        self.canvas_2d.bind("<MouseWheel>", self._on_2d_wheel)
        self.canvas_2d.bind("<ButtonPress-1>", self._on_2d_press)
        self.canvas_2d.bind("<B1-Motion>", self._on_2d_drag)
        self.canvas_2d.bind("<ButtonRelease-1>", self._on_2d_release)
        self.canvas_2d.bind("<ButtonPress-3>", self._on_2d_pan_press)
        self.canvas_2d.bind("<B3-Motion>", self._on_2d_pan_drag)

        ttk.Label(
            tab_2d,
            text="Dica: Scroll = Zoom | Botão Direito = Mover | Modo 'Selecionar': clique ou Ctrl+clique nas curvas | Modo 'Área de Recorte': arraste um retângulo.",
            foreground="#555555",
            padding=(4, 2),
        ).pack(anchor=tk.W)

        # Controles + Canvas 3D
        bar_3d = ttk.Frame(tab_3d, padding=(6, 4))
        bar_3d.pack(fill=tk.X)
        ttk.Checkbutton(bar_3d, text="Mostrar Malha 3D (TIN)", variable=self._show_tin_3d, command=self._draw_3d).pack(side=tk.LEFT, padx=4)
        ttk.Checkbutton(bar_3d, text="Mostrar Curvas 3D", variable=self._show_curves_3d, command=self._draw_3d).pack(side=tk.LEFT, padx=4)
        ttk.Label(bar_3d, text="Exagero Z:").pack(side=tk.LEFT, padx=(12, 4))
        ttk.Scale(bar_3d, from_=0.5, to=5.0, variable=self._z_exag, length=120, command=lambda _v: self._draw_3d()).pack(side=tk.LEFT)
        ttk.Button(bar_3d, text="Resetar Câmera 3D", command=self._reset_view_3d).pack(side=tk.RIGHT, padx=4)

        self.canvas_3d = tk.Canvas(tab_3d, bg="#11141a", highlightthickness=0)
        self.canvas_3d.pack(fill=tk.BOTH, expand=True)
        self.canvas_3d.bind("<Configure>", lambda _e: self._draw_3d())
        self.canvas_3d.bind("<ButtonPress-1>", self._on_3d_press)
        self.canvas_3d.bind("<B1-Motion>", self._on_3d_drag)
        self.canvas_3d.bind("<MouseWheel>", self._on_3d_wheel)

        ttk.Label(
            tab_3d,
            text="Arraste com o botão esquerdo para rotacionar em 3D | Scroll = Zoom | Amarelo = Curva Mestre (Nível 0,00 m).",
            foreground="#555555",
            padding=(4, 2),
        ).pack(anchor=tk.W)

        # Barra de status
        ttk.Label(self, textvariable=self.var_status, relief=tk.SUNKEN, anchor=tk.W, padding=(8, 3)).pack(fill=tk.X, side=tk.BOTTOM)

        self._refresh_category_tree()

    # -----------------------------------------------------------------------
    # Passo 1: Abertura e Conversão DWG/DXF
    # -----------------------------------------------------------------------

    def show_oda_help(self) -> None:
        oda = find_oda_converter()
        ldwg = find_libredwg()
        msg = (
            "Como converter DWG para DXF (ODA File Converter):\n\n"
            "1. Baixe gratuitamente o ODA File Converter em:\n"
            "   https://www.opendesign.com/guestfiles/oda_file_converter\n"
            "2. Instale e abra o ODA File Converter.\n"
            "3. Em 'Input Folder', selecione a pasta do seu arquivo .DWG.\n"
            "4. Em 'Output Folder', selecione a pasta de destino.\n"
            "5. Em 'Output version', escolha '2018 ASCII DXF' e clique em 'Start'.\n\n"
            f"Status automático neste computador:\n"
            f"• ODA File Converter: {'ENCONTRADO (' + str(oda) + ')' if oda else 'Não encontrado'}\n"
            f"• LibreDWG (dwg2dxf): {'ENCONTRADO (' + str(ldwg) + ')' if ldwg else 'Não encontrado'}\n\n"
            "Quando qualquer um dos dois está instalado, basta abrir o .DWG diretamente "
            "que este script faz a conversão automática para DXF."
        )
        messagebox.showinfo("Conversão DWG → DXF", msg)

    def open_file(self) -> None:
        filepath = filedialog.askopenfilename(
            title="Selecionar levantamento topográfico (DWG ou DXF)",
            filetypes=[
                ("Desenhos CAD (DWG / DXF)", "*.dwg *.dxf"),
                ("AutoCAD DWG", "*.dwg"),
                ("AutoCAD DXF", "*.dxf"),
                ("Todos os arquivos", "*.*"),
            ],
        )
        if not filepath:
            return
        src = Path(filepath)
        self.source_file = src
        self.var_status.set(f"Carregando {src.name}...")

        def task():
            dxf_to_load = src
            conv_note = ""
            if src.suffix.lower() == ".dwg":
                dxf_to_load, conv_name = convert_dwg_to_dxf(src, self.oda_custom_path)
                conv_note = f" (convertido via {conv_name})"
            curves, unit_name, _scale = load_curves_from_dxf(dxf_to_load, None)
            return dxf_to_load, curves, unit_name, conv_note

        def done(res, err):
            if err:
                messagebox.showerror("Erro ao abrir arquivo", str(err))
                self.var_status.set(f"Erro: {err}")
                return
            dxf_path, curves, unit_name, conv_note = res
            self.loaded_dxf = dxf_path
            self.curves = curves
            self.selected_cids.clear()
            self.crop_rect = None
            self.master_cid = None
            self.master_z = 0.0
            self.generated_meshes = []
            self.var_unit.set(unit_name)
            self.var_master_info.set("Curva Mestre: não definida (Z ref = 0,00 m)")
            self._compute_world_bounds()
            self._reset_view_2d()
            self._refresh_category_tree()
            self._refresh_layer_tree()
            self._draw_3d()
            self.var_status.set(
                f"Carregado {src.name}{conv_note}: {len(curves)} entidades/curvas ({unit_name}). "
                "Use 'Área de Recorte' para remover prancha/carimbo."
            )

        self._run_bg(task, done)

    def _reload_with_unit(self) -> None:
        if not self.loaded_dxf or not self.loaded_dxf.is_file():
            return
        scale = UNIT_SCALES[self.var_unit.get()]
        try:
            curves, _, _ = load_curves_from_dxf(self.loaded_dxf, scale_to_m=scale)
            self.curves = curves
            self.selected_cids.clear()
            self.crop_rect = None
            self.master_cid = None
            self.master_z = 0.0
            self.generated_meshes = []
            self._compute_world_bounds()
            self._reset_view_2d()
            self._refresh_category_tree()
            self._refresh_layer_tree()
            self.var_status.set(f"Recarregado em {self.var_unit.get()}: {len(curves)} curvas.")
        except Exception as exc:
            messagebox.showerror("Erro ao recarregar", str(exc))

    def _run_bg(self, fn, on_done) -> None:
        def worker():
            try:
                res = fn()
                self.after(0, lambda: on_done(res, None))
            except Exception as exc:
                self.after(0, lambda: on_done(None, exc))

        threading.Thread(target=worker, daemon=True).start()

    # -----------------------------------------------------------------------
    # Passo 2: Área de Recorte
    # -----------------------------------------------------------------------

    def apply_crop_rect(self, x0: float, y0: float, x1: float, y1: float) -> None:
        rx0, rx1 = min(x0, x1), max(x0, x1)
        ry0, ry1 = min(y0, y1), max(y0, y1)
        if rx1 - rx0 < 1e-4 or ry1 - ry0 < 1e-4:
            return
        self.crop_rect = (rx0, ry0, rx1, ry1)
        kept = 0
        for c in self.curves:
            # Mantém a curva se ao menos metade dos pontos estiver dentro da área de recorte
            inside_cnt = sum(1 for p in c.points if rx0 <= p[0] <= rx1 and ry0 <= p[1] <= ry1)
            c.clipped_out = inside_cnt == 0
            if not c.clipped_out:
                kept += 1
        self.selected_cids = {cid for cid in self.selected_cids if not self.curves[cid].clipped_out}
        self._compute_world_bounds()
        self._reset_view_2d()
        self._refresh_category_tree()
        self._refresh_layer_tree()
        self._draw_3d()
        self.var_status.set(f"Recorte aplicado: {kept} curvas mantidas (prancha/carimbo fora da área excluídos).")

    def reset_crop(self) -> None:
        self.crop_rect = None
        for c in self.curves:
            c.clipped_out = False
        self._compute_world_bounds()
        self._reset_view_2d()
        self._refresh_category_tree()
        self._refresh_layer_tree()
        self._draw_3d()
        self.var_status.set("Recorte removido — exibindo todo o desenho.")

    # -----------------------------------------------------------------------
    # Passos 4, 5 e 6: Categorias, Layers, Visibilidade, Curva Mestre, Offset Z
    # -----------------------------------------------------------------------

    def _refresh_category_tree(self) -> None:
        self.tree_cat.delete(*self.tree_cat.get_children())
        counts: dict[str, int] = {k: 0 for k in self.categories}
        for c in self.curves:
            if not c.clipped_out and c.visible:
                counts[c.category] = counts.get(c.category, 0) + 1
        for name, cat in self.categories.items():
            self.tree_cat.insert(
                "", tk.END, iid=name,
                values=(name, f"{cat.z_offset:+.2f}", "Sim" if cat.visible else "Não", counts.get(name, 0)),
            )
        self.combo_assign["values"] = list(self.categories.keys())

    def _refresh_layer_tree(self) -> None:
        self.tree_lay.delete(*self.tree_lay.get_children())
        by_layer: dict[str, list[TopoCurve]] = {}
        for c in self.curves:
            if not c.clipped_out:
                by_layer.setdefault(c.layer, []).append(c)
        for layer in sorted(by_layer.keys()):
            lst = by_layer[layer]
            zmin = min(c.z_min for c in lst)
            zmax = max(c.z_max for c in lst)
            any_vis = any(c.visible for c in lst)
            self.tree_lay.insert(
                "", tk.END, iid=layer,
                values=(layer, len(lst), f"{zmin:.1f}..{zmax:.1f}", "Sim" if any_vis else "Não"),
            )

    def add_category(self) -> None:
        name = simpledialog.askstring("Nova Categoria", "Nome da categoria (ex.: Calçada, Platô, Rua):", parent=self)
        if not name or not name.strip():
            return
        name = name.strip()
        if name in self.categories:
            messagebox.showinfo("Já existe", f"A categoria '{name}' já existe.")
            return
        palette = ["#f72585", "#7209b7", "#3a86ff", "#8ac926", "#fb5607", "#00bbf9"]
        color = palette[len(self.categories) % len(palette)]
        offset = simpledialog.askfloat("Afastamento Vertical", f"Offset Z inicial para '{name}' (m):", initialvalue=0.0, parent=self)
        self.categories[name] = Category(name=name, color=color, z_offset=float(offset or 0.0))
        self.var_assign_cat.set(name)
        self._refresh_category_tree()

    def _on_edit_category_offset(self, _e=None) -> None:
        sel = self.tree_cat.selection()
        if not sel:
            return
        name = sel[0]
        cat = self.categories[name]
        val = simpledialog.askfloat(
            "Afastamento Vertical (Offset Z)",
            f"Digite o afastamento vertical para '{name}' em metros (ex.: -0.50 para 50 cm abaixo do 0,00):",
            initialvalue=cat.z_offset,
            parent=self,
        )
        if val is None:
            return
        cat.z_offset = float(val)
        self._refresh_category_tree()
        self._draw_3d()
        self.var_status.set(f"Categoria '{name}': afastamento vertical ajustado para {cat.z_offset:+.2f} m.")

    def toggle_category_visibility(self) -> None:
        sel = self.tree_cat.selection()
        if not sel:
            return
        for name in sel:
            self.categories[name].visible = not self.categories[name].visible
        self._refresh_category_tree()
        self._draw_2d()
        self._draw_3d()

    def assign_selected_to_category(self) -> None:
        if not self.selected_cids:
            messagebox.showinfo("Nenhuma curva", "Clique em uma ou mais curvas na Planta 2D primeiro.")
            return
        cat_name = self.var_assign_cat.get()
        for cid in self.selected_cids:
            self.curves[cid].category = cat_name
        self._refresh_category_tree()
        self._draw_2d()
        self._draw_3d()
        self.var_status.set(f"{len(self.selected_cids)} curva(s) classificada(s) em '{cat_name}'.")

    def hide_selected_curves(self) -> None:
        if not self.selected_cids:
            return
        for cid in self.selected_cids:
            self.curves[cid].visible = False
        n = len(self.selected_cids)
        self.selected_cids.clear()
        self._refresh_category_tree()
        self._refresh_layer_tree()
        self._draw_2d()
        self._draw_3d()
        self.var_status.set(f"{n} curva(s) ocultada(s).")

    def toggle_layer_visibility(self) -> None:
        sel = self.tree_lay.selection()
        if not sel:
            return
        for layer in sel:
            lst = [c for c in self.curves if not c.clipped_out and c.layer == layer]
            target = not any(c.visible for c in lst)
            for c in lst:
                c.visible = target
        self._refresh_category_tree()
        self._refresh_layer_tree()
        self._draw_2d()
        self._draw_3d()

    def assign_layer_to_category(self) -> None:
        sel = self.tree_lay.selection()
        if not sel:
            messagebox.showinfo("Selecione um Layer", "Selecione um ou mais layers na lista.")
            return
        cat_name = self.var_assign_cat.get()
        cnt = 0
        for layer in sel:
            for c in self.curves:
                if not c.clipped_out and c.layer == layer:
                    c.category = cat_name
                    cnt += 1
        self._refresh_category_tree()
        self._draw_2d()
        self._draw_3d()
        self.var_status.set(f"{cnt} curvas dos layers selecionados atribuídas a '{cat_name}'.")

    def hide_zero_z_curves(self) -> None:
        cnt = 0
        for c in self.curves:
            if not c.clipped_out and abs(c.z_min) < 1e-4 and abs(c.z_max) < 1e-4:
                c.visible = False
                cnt += 1
        self._refresh_category_tree()
        self._refresh_layer_tree()
        self._draw_2d()
        self._draw_3d()
        self.var_status.set(f"{cnt} linha(s) com Z = 0,00 ocultadas (pranchas/anotações 2D).")

    def show_all_curves(self) -> None:
        for c in self.curves:
            c.visible = True
        for cat in self.categories.values():
            cat.visible = True
        self._refresh_category_tree()
        self._refresh_layer_tree()
        self._draw_2d()
        self._draw_3d()
        self.var_status.set("Todas as curvas visíveis novamente.")

    def set_selected_as_master(self) -> None:
        if not self.selected_cids:
            messagebox.showinfo("Selecione uma curva", "Clique em uma curva na Planta 2D para defini-la como Curva Mestre (0,00 m).")
            return
        cid = next(iter(self.selected_cids))
        c = self.curves[cid]
        self.master_cid = cid
        self.master_z = c.z_mean
        self.var_master_info.set(f"Curva Mestre #{cid} ({c.layer}): Z orig = {self.master_z:.2f} m → Nível 0,00 m")
        self._draw_2d()
        self._draw_3d()
        self.var_status.set(f"Curva Mestre definida! Cota {self.master_z:.2f} m agora corresponde ao nível 0,00 m.")

    def set_manual_master_z(self) -> None:
        val = simpledialog.askfloat(
            "Cota de Referência (Nível 0,00)",
            "Digite a cota Z do levantamento que deve corresponder ao Nível 0,00 m:",
            initialvalue=self.master_z,
            parent=self,
        )
        if val is None:
            return
        self.master_cid = None
        self.master_z = float(val)
        self.var_master_info.set(f"Referência manual: Z orig = {self.master_z:.2f} m → Nível 0,00 m")
        self._draw_2d()
        self._draw_3d()

    # -----------------------------------------------------------------------
    # Passo 3: Canvas 2D (Planta)
    # -----------------------------------------------------------------------

    def _compute_world_bounds(self) -> None:
        vis = [c for c in self.curves if not c.clipped_out]
        if not vis:
            vis = self.curves
        if not vis:
            self._world_bounds = (0.0, 0.0, 100.0, 100.0)
            return
        xs = [p[0] for c in vis for p in c.points]
        ys = [p[1] for c in vis for p in c.points]
        self._world_bounds = (min(xs), min(ys), max(xs), max(ys))

    def _reset_view_2d(self) -> None:
        self._zoom_2d = 1.0
        self._pan_x = 0.0
        self._pan_y = 0.0
        self._draw_2d()

    def _world_to_2d(self, x: float, y: float) -> tuple[float, float]:
        w = max(self.canvas_2d.winfo_width(), 100)
        h = max(self.canvas_2d.winfo_height(), 100)
        x0, y0, x1, y1 = self._world_bounds
        span_x = max(x1 - x0, 1e-3)
        span_y = max(y1 - y0, 1e-3)
        pad = 26.0
        scale = min((w - 2 * pad) / span_x, (h - 2 * pad) / span_y) * self._zoom_2d
        cx, cy = 0.5 * (x0 + x1), 0.5 * (y0 + y1)
        return w * 0.5 + self._pan_x + (x - cx) * scale, h * 0.5 + self._pan_y - (y - cy) * scale

    def _screen_to_world_2d(self, sx: float, sy: float) -> tuple[float, float]:
        w = max(self.canvas_2d.winfo_width(), 100)
        h = max(self.canvas_2d.winfo_height(), 100)
        x0, y0, x1, y1 = self._world_bounds
        span_x = max(x1 - x0, 1e-3)
        span_y = max(y1 - y0, 1e-3)
        pad = 26.0
        scale = min((w - 2 * pad) / span_x, (h - 2 * pad) / span_y) * self._zoom_2d
        cx, cy = 0.5 * (x0 + x1), 0.5 * (y0 + y1)
        wx = cx + (sx - (w * 0.5 + self._pan_x)) / scale
        wy = cy - (sy - (h * 0.5 + self._pan_y)) / scale
        return wx, wy

    def _draw_2d(self) -> None:
        c = self.canvas_2d
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        if w < 20 or h < 20:
            return
        if not self.curves:
            c.create_text(w / 2, h / 2, text="Clique em '1. Abrir DWG / DXF...' para iniciar", fill="#8a93a2", font=("Segoe UI", 12))
            return

        for curve in self.curves:
            if curve.clipped_out or not curve.visible:
                continue
            cat = self.categories.get(curve.category)
            if cat and not cat.visible:
                continue
            is_sel = curve.cid in self.selected_cids
            is_master = curve.cid == self.master_cid
            color = "#ffd166" if is_master else ("#ffffff" if is_sel else (cat.color if cat else "#2ec4b6"))
            width = 3.2 if is_master else (2.4 if is_sel else 1.2)

            if len(curve.points) == 1:
                sx, sy = self._world_to_2d(curve.points[0][0], curve.points[0][1])
                r = 3.0 if is_sel else 2.0
                c.create_oval(sx - r, sy - r, sx + r, sy + r, fill=color, outline="")
            else:
                flat: list[float] = []
                for p in curve.points:
                    flat.extend(self._world_to_2d(p[0], p[1]))
                c.create_line(*flat, fill=color, width=width)

        if self.crop_rect:
            rx0, ry0, rx1, ry1 = self.crop_rect
            sx0, sy0 = self._world_to_2d(rx0, ry1)
            sx1, sy1 = self._world_to_2d(rx1, ry0)
            c.create_rectangle(sx0, sy0, sx1, sy1, outline="#ff595e", width=1.6, dash=(6, 4))

    def _on_2d_wheel(self, event) -> None:
        factor = 1.15 if event.delta > 0 else 1.0 / 1.15
        self._zoom_2d = max(0.15, min(60.0, self._zoom_2d * factor))
        self._draw_2d()

    def _on_2d_pan_press(self, event) -> None:
        self._drag_origin = (event.x, event.y)

    def _on_2d_pan_drag(self, event) -> None:
        if self._drag_origin is None:
            return
        self._pan_x += event.x - self._drag_origin[0]
        self._pan_y += event.y - self._drag_origin[1]
        self._drag_origin = (event.x, event.y)
        self._draw_2d()

    def _on_2d_press(self, event) -> None:
        mode = self.tool_mode.get()
        self._drag_origin = (event.x, event.y)
        if mode == "crop":
            if self._rubber_rect_id:
                self.canvas_2d.delete(self._rubber_rect_id)
            self._rubber_rect_id = self.canvas_2d.create_rectangle(
                event.x, event.y, event.x, event.y, outline="#ff595e", width=2.0, dash=(5, 3)
            )
        elif mode == "select":
            # Clique simples: encontra curva mais próxima
            self._pick_curve_at(event.x, event.y, additive=bool(event.state & 0x0004))

    def _on_2d_drag(self, event) -> None:
        if self._drag_origin is None:
            return
        mode = self.tool_mode.get()
        if mode == "pan":
            self._pan_x += event.x - self._drag_origin[0]
            self._pan_y += event.y - self._drag_origin[1]
            self._drag_origin = (event.x, event.y)
            self._draw_2d()
        elif mode == "crop" and self._rubber_rect_id:
            self.canvas_2d.coords(self._rubber_rect_id, self._drag_origin[0], self._drag_origin[1], event.x, event.y)

    def _on_2d_release(self, event) -> None:
        if self._drag_origin is None:
            return
        if self.tool_mode.get() == "crop" and self._rubber_rect_id:
            x0, y0 = self._screen_to_world_2d(self._drag_origin[0], self._drag_origin[1])
            x1, y1 = self._screen_to_world_2d(event.x, event.y)
            self.canvas_2d.delete(self._rubber_rect_id)
            self._rubber_rect_id = None
            if abs(event.x - self._drag_origin[0]) > 10 and abs(event.y - self._drag_origin[1]) > 10:
                self.apply_crop_rect(x0, y0, x1, y1)
                self.tool_mode.set("select")
        self._drag_origin = None

    def _pick_curve_at(self, sx: float, sy: float, additive: bool = False) -> None:
        best_cid: int | None = None
        best_d = 12.0  # pixels
        for curve in self.curves:
            if curve.clipped_out or not curve.visible:
                continue
            cat = self.categories.get(curve.category)
            if cat and not cat.visible:
                continue
            pts_2d = [self._world_to_2d(p[0], p[1]) for p in curve.points]
            if len(pts_2d) == 1:
                d = math.hypot(pts_2d[0][0] - sx, pts_2d[0][1] - sy)
                if d < best_d:
                    best_d = d
                    best_cid = curve.cid
            else:
                for i in range(len(pts_2d) - 1):
                    ax, ay = pts_2d[i]
                    bx, by = pts_2d[i + 1]
                    vx, vy = bx - ax, by - ay
                    seg = vx * vx + vy * vy
                    t = max(0.0, min(1.0, ((sx - ax) * vx + (sy - ay) * vy) / seg)) if seg > 1e-6 else 0.0
                    d = math.hypot(ax + t * vx - sx, ay + t * vy - sy)
                    if d < best_d:
                        best_d = d
                        best_cid = curve.cid

        if not additive:
            self.selected_cids.clear()
        if best_cid is not None:
            if additive and best_cid in self.selected_cids:
                self.selected_cids.remove(best_cid)
            else:
                self.selected_cids.add(best_cid)
            c = self.curves[best_cid]
            cat = self.categories.get(c.category)
            z_final = c.z_mean - self.master_z + (cat.z_offset if cat else 0.0)
            self.var_status.set(
                f"Curva #{c.cid} | Layer: {c.layer} | Categoria: {c.category} | "
                f"Z orig: {c.z_mean:.2f} m → Z projeto: {z_final:+.2f} m"
            )
        self._draw_2d()

    # -----------------------------------------------------------------------
    # Passo 3: Visualização 3D Interativa (Projeção + Painter's Algorithm)
    # -----------------------------------------------------------------------

    def _on_tab_changed(self, _e=None) -> None:
        if self.notebook.index("current") == 1:
            self._draw_3d()

    def _reset_view_3d(self) -> None:
        self._yaw = math.radians(-38.0)
        self._pitch = math.radians(32.0)
        self._zoom_3d = 1.0
        self._z_exag.set(1.0)
        self._draw_3d()

    def _on_3d_press(self, event) -> None:
        self._drag_3d = (event.x, event.y)

    def _on_3d_drag(self, event) -> None:
        if self._drag_3d is None:
            return
        dx = event.x - self._drag_3d[0]
        dy = event.y - self._drag_3d[1]
        self._drag_3d = (event.x, event.y)
        self._yaw += dx * 0.01
        self._pitch = max(-math.pi * 0.48, min(math.pi * 0.48, self._pitch + dy * 0.01))
        self._draw_3d()

    def _on_3d_wheel(self, event) -> None:
        factor = 1.12 if event.delta > 0 else 1.0 / 1.12
        self._zoom_3d = max(0.2, min(12.0, self._zoom_3d * factor))
        self._draw_3d()

    def _draw_3d(self) -> None:
        c = self.canvas_3d
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        if w < 30 or h < 30:
            return

        vis_curves = [
            cv for cv in self.curves
            if not cv.clipped_out and cv.visible and self.categories.get(cv.category, Category(cv.category, "#2ec4b6")).visible
        ]
        if not vis_curves:
            c.create_text(w / 2, h / 2, text="Sem curvas visíveis para visualização 3D", fill="#8a93a2", font=("Segoe UI", 11))
            return

        exag = float(self._z_exag.get())
        all_pts: list[Pt3] = []
        for cv in vis_curves:
            cat = self.categories.get(cv.category)
            z_shift = -self.master_z + (cat.z_offset if cat else 0.0)
            for p in cv.points:
                all_pts.append((p[0], p[1], (p[2] + z_shift) * exag))

        xs = [p[0] for p in all_pts]
        ys = [p[1] for p in all_pts]
        zs = [p[2] for p in all_pts]
        cx, cy, cz = 0.5 * (min(xs) + max(xs)), 0.5 * (min(ys) + max(ys)), 0.5 * (min(zs) + max(zs))
        span = max(max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs), 1.0)
        scale = min(w, h) * 0.72 / span * self._zoom_3d

        cyaw, syaw = math.cos(self._yaw), math.sin(self._yaw)
        cpit, spit = math.cos(self._pitch), math.sin(self._pitch)

        def proj(x: float, y: float, z: float) -> tuple[float, float, float]:
            rx = (x - cx) * cyaw - (y - cy) * syaw
            ry = (x - cx) * syaw + (y - cy) * cyaw
            rz = z - cz
            py = ry * cpit - rz * spit
            pz = ry * spit + rz * cpit
            return w * 0.5 + rx * scale, h * 0.5 - pz * scale, py

        # 1. Malhas 3D trianguladas (se geradas)
        if self._show_tin_3d.get() and self.generated_meshes:
            ox, oy = self.last_xy_offset
            faces: list[tuple[float, list[float], str]] = []
            for m in self.generated_meshes:
                for a, b, d in m.triangles:
                    pa = m.vertices[a]
                    pb = m.vertices[b]
                    pd = m.vertices[d]
                    x1, y1, dep1 = proj(pa[0] + ox, pa[1] + oy, pa[2] * exag)
                    x2, y2, dep2 = proj(pb[0] + ox, pb[1] + oy, pb[2] * exag)
                    x3, y3, dep3 = proj(pd[0] + ox, pd[1] + oy, pd[2] * exag)
                    faces.append(((dep1 + dep2 + dep3) / 3.0, [x1, y1, x2, y2, x3, y3], m.color))
            faces.sort(key=lambda item: item[0], reverse=True)
            for _dep, coords, col in faces:
                c.create_polygon(*coords, fill="#1f2937", outline=col, width=1.0)

        # 2. Curvas de nível 3D
        if self._show_curves_3d.get():
            for cv in vis_curves:
                cat = self.categories.get(cv.category)
                z_shift = -self.master_z + (cat.z_offset if cat else 0.0)
                is_master = cv.cid == self.master_cid
                col = "#ffd166" if is_master else (cat.color if cat else "#2ec4b6")
                wd = 2.8 if is_master else 1.2
                if len(cv.points) == 1:
                    sx, sy, _ = proj(cv.points[0][0], cv.points[0][1], (cv.points[0][2] + z_shift) * exag)
                    c.create_oval(sx - 2, sy - 2, sx + 2, sy + 2, fill=col, outline="")
                else:
                    flat: list[float] = []
                    for p in cv.points:
                        sx, sy, _ = proj(p[0], p[1], (p[2] + z_shift) * exag)
                        flat.extend((sx, sy))
                    c.create_line(*flat, fill=col, width=wd)

    # -----------------------------------------------------------------------
    # Passo 7: Gerar Terreno 3D e Exportar para Archicad
    # -----------------------------------------------------------------------

    def generate_3d_terrain(self) -> bool:
        if not self.curves:
            messagebox.showinfo("Sem dados", "Abra um arquivo DWG ou DXF primeiro.")
            return False
        self.var_status.set("Gerando malha 3D (TIN) por categoria...")
        self.update_idletasks()
        meshes, xy_off = build_meshes_3d(
            curves=self.curves,
            categories=self.categories,
            master_z=self.master_z,
            center_xy=bool(self.var_center_xy.get()),
        )
        if not meshes:
            messagebox.showwarning("Nada para gerar", "Nenhuma curva visível para gerar o terreno 3D.")
            return False
        self.generated_meshes = meshes
        self.last_xy_offset = xy_off
        tot_v = sum(len(m.vertices) for m in meshes)
        tot_t = sum(len(m.triangles) for m in meshes)
        self.notebook.select(1)
        self._draw_3d()
        self.var_status.set(
            f"Terreno 3D gerado: {len(meshes)} categoria(s), {tot_v} vértices, {tot_t} triângulos "
            f"(offset XY: {-xy_off[0]:.2f}, {-xy_off[1]:.2f} m)."
        )
        return True

    def _ensure_generated(self) -> bool:
        if not self.generated_meshes:
            return self.generate_3d_terrain()
        return True

    def export_to_archicad_tapir(self) -> None:
        if not self._ensure_generated():
            return
        port = discover_archicad_port()
        if port is None:
            messagebox.showwarning(
                "Archicad não detectado",
                "Nenhuma instância do Archicad com Tapir Add-On foi encontrada nas portas 19723–19743.\n"
                "Você também pode usar os botões 'Exportar .OBJ', '.TXT (XYZ)' ou '.DXF 3D'.",
            )
            return
        self.var_status.set(f"Enviando {len(self.generated_meshes)} malha(s) para o Archicad (porta {port})...")

        def done(_res, err):
            if err:
                messagebox.showerror("Erro ao enviar para o Archicad", str(err))
                self.var_status.set(f"Erro: {err}")
                return
            messagebox.showinfo(
                "Enviado ao Archicad!",
                f"{len(self.generated_meshes)} Malha(s) 3D criada(s) no Archicad com sucesso!\n"
                "Dica: Pressione Ctrl+0 ou F5 (3D) no Archicad para enquadrar o terreno.",
            )
            self.var_status.set("Terreno 3D enviado ao Archicad via Tapir com sucesso!")

        self._run_bg(lambda: send_meshes_to_archicad_tapir(self.generated_meshes, port=port), done)

    def do_export_obj(self) -> None:
        if not self._ensure_generated():
            return
        out = filedialog.asksaveasfilename(
            title="Exportar Terreno 3D (.OBJ)",
            defaultextension=".obj",
            initialfile="terreno_3d.obj",
            filetypes=[("Wavefront OBJ", "*.obj")],
        )
        if not out:
            return
        try:
            export_obj(self.generated_meshes, Path(out))
            self.var_status.set(f"Exportado OBJ: {out}")
            messagebox.showinfo("Exportado (.OBJ)", f"Arquivo salvo em:\n{out}\n\nNo Archicad: Arquivo > Interoperabilidade > Mesclar.")
        except Exception as exc:
            messagebox.showerror("Erro ao exportar OBJ", str(exc))

    def do_export_xyz(self) -> None:
        if not self._ensure_generated():
            return
        out = filedialog.asksaveasfilename(
            title="Exportar Dados de Levantamento (.TXT XYZ)",
            defaultextension=".txt",
            initialfile="terreno_levantamento.txt",
            filetypes=[("Dados de Levantamento XYZ", "*.txt")],
        )
        if not out:
            return
        try:
            files = export_xyz_survey(self.generated_meshes, Path(out))
            joined = "\n".join(str(p) for p in files)
            self.var_status.set(f"Exportado XYZ: {files[0]}")
            messagebox.showinfo(
                "Exportado (.TXT XYZ)",
                f"Arquivo(s) salvo(s):\n{joined}\n\n"
                "No Archicad: Arquivo > Interoperabilidade > Colocar Malha a partir de Dados de Levantamento...",
            )
        except Exception as exc:
            messagebox.showerror("Erro ao exportar XYZ", str(exc))

    def do_export_dxf(self) -> None:
        if not self._ensure_generated():
            return
        out = filedialog.asksaveasfilename(
            title="Exportar Curvas + Malha 3D (.DXF)",
            defaultextension=".dxf",
            initialfile="terreno_3d.dxf",
            filetypes=[("AutoCAD DXF 3D", "*.dxf")],
        )
        if not out:
            return
        try:
            export_dxf_3d(self.generated_meshes, Path(out))
            self.var_status.set(f"Exportado DXF 3D: {out}")
            messagebox.showinfo("Exportado (.DXF 3D)", f"Arquivo salvo em:\n{out}")
        except Exception as exc:
            messagebox.showerror("Erro ao exportar DXF", str(exc))


def main() -> None:
    app = TopoModelerApp()
    app.mainloop()


if __name__ == "__main__":
    main()
