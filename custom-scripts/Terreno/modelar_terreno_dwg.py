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
import unicodedata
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

    # 2. Tenta LibreDWG (dwg2dxf.exe) usando cópia ASCII (evita erro com acentos no caminho)
    ldwg = find_libredwg()
    if ldwg is not None:
        in_ascii = in_dir / "input_dwg.dwg"
        shutil.copy2(dwg_path, in_ascii)
        dxf_out = out_dir / "output_dxf.dxf"
        cmd = [str(ldwg), "-y", "-o", str(dxf_out), str(in_ascii)]
        subprocess.run(cmd, capture_output=True, text=True, timeout=180)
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
    include_in_mesh: bool = True


DEFAULT_CATEGORIES: list[Category] = [
    Category(name="Terreno Principal", color="#2ec4b6", z_offset=0.00, visible=True, include_in_mesh=True),
    Category(name="Via Pav. c/ Meio-Fio", color="#3b82f6", z_offset=0.15, visible=True, include_in_mesh=True),
    Category(name="Via Pav. s/ Meio-Fio", color="#ef4444", z_offset=0.04, visible=True, include_in_mesh=True),
    Category(name="Via N.Pav. c/ Meio-Fio", color="#10b981", z_offset=0.15, visible=True, include_in_mesh=True),
    Category(name="Via N.Pav. s/ Meio-Fio", color="#f59e0b", z_offset=0.02, visible=True, include_in_mesh=True),
    Category(name="Calçada", color="#ff9f1c", z_offset=0.22, visible=True, include_in_mesh=True),
    Category(name="Rua / Via", color="#4cc9f0", z_offset=0.08, visible=True, include_in_mesh=True),
    Category(name="Lago / Água", color="#06b6d4", z_offset=0.00, visible=True, include_in_mesh=True),
    Category(name="Praça", color="#a855f7", z_offset=0.10, visible=True, include_in_mesh=True),
    Category(name="Divisa / Lote", color="#facc15", z_offset=0.00, visible=True, include_in_mesh=False),
    Category(name="Vegetação", color="#22c55e", z_offset=0.00, visible=True, include_in_mesh=False),
    Category(name="Edificações", color="#94a3b8", z_offset=0.00, visible=True, include_in_mesh=False),
    Category(name="Talude / Outros", color="#c77dff", z_offset=0.00, visible=True, include_in_mesh=True),
]


def _normalize_layer_key(name: str) -> str:
    nfkd = unicodedata.normalize("NFKD", name or "")
    ascii_str = "".join(ch for ch in nfkd if not unicodedata.combining(ch)).lower()
    for ch in ("_", "-", "/", "."):
        ascii_str = ascii_str.replace(ch, " ")
    return " ".join(ascii_str.split())


def classify_layer_name(layer: str) -> str:
    """Identifica a categoria semântica a partir do nome do layer do DWG/DXF."""
    key = _normalize_layer_key(layer)
    tokens = set(key.split())

    if any(tok in key for tok in ("calcada", "passeio", "pedestre", "sidewalk")):
        return "Calçada"

    is_road = bool(
        tokens & {"via", "vias", "rua", "ruas", "av", "rod", "est", "road", "street", "lane"}
        or any(
            tok in key
            for tok in (
                "avenida", "alameda", "travessa", "estrada", "rodovia", "logradouro",
                "leito", "meio fio", "meiofio", "sarjeta", "guia", "pista", "asfalto",
                "paviment", "acostamento", "rotatoria", "retorno", "circulacao",
                "caminho", "trilha", "acesso", "highway", "driveway", "viario", "sistema viario",
            )
        )
    )
    if is_road:
        is_unpaved = any(tok in key for tok in ("npav", "nao pav", "sem pav", "terra", "cascalho"))
        is_paved = (not is_unpaved) and any(tok in key for tok in ("pav", "asfalto", "bloquete", "intertravado", "paralelepipedo"))
        has_curb = any(tok in key for tok in ("cmeio", "com meio", "c meio"))
        no_curb = any(tok in key for tok in ("smeio", "sem meio", "s meio"))

        if is_unpaved:
            if has_curb:
                return "Via N.Pav. c/ Meio-Fio"
            if no_curb:
                return "Via N.Pav. s/ Meio-Fio"
            return "Via N.Pav. s/ Meio-Fio"
        if is_paved:
            if has_curb:
                return "Via Pav. c/ Meio-Fio"
            if no_curb:
                return "Via Pav. s/ Meio-Fio"
            return "Via Pav. c/ Meio-Fio"
        return "Rua / Via"

    if any(tok in key for tok in ("lago", "lagoa", "agua", "dagua", "hidro", "rio", "corrego")):
        return "Lago / Água"
    if any(tok in key for tok in ("praca", "jardim")):
        return "Praça"
    if any(tok in key for tok in ("edif", "casa", "construcao", "galpao")):
        return "Edificações"
    if any(tok in key for tok in ("divisa", "lote", "perimetro", "limite")):
        return "Divisa / Lote"
    if any(tok in key for tok in ("veget", "arvore", "arvores", "mata", "arbusto", "palmeira", "coqueiro")):
        return "Vegetação"
    if any(tok in key for tok in ("talude", "plato", "aterro", "corte")):
        return "Talude / Outros"
    # Curva de nível / topografia / padrão
    return "Terreno Principal"


@dataclass
class TopoCurve:
    cid: int
    layer: str
    entity_type: str
    points: list[Pt3]          # Em metros, coordenadas ativas (podem estar recortadas)
    closed: bool = False
    visible: bool = True
    category: str = "Terreno Principal"
    clipped_out: bool = False  # True quando excluída pela área de recorte
    full_points: list[Pt3] = field(default_factory=list)
    segments: list[list[Pt3]] | None = None  # Sub-segmentos após recorte geométrico

    def __post_init__(self) -> None:
        if not self.full_points:
            self.full_points = list(self.points)

    def active_segments(self) -> list[list[Pt3]]:
        if self.segments is not None:
            return self.segments
        return [self.points] if self.points else []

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


def _parse_elevation_text(raw: str) -> float | None:
    """Extrai um valor numérico de cota de um texto CAD (ex: '123.45', 'COTA 12,50')."""
    import re
    cleaned = raw.strip().replace(",", ".")
    # Remove códigos de formatação MTEXT comuns (\P, {\...;}, etc.)
    cleaned = re.sub(r"\\[A-Za-z][^;]*;", " ", cleaned)
    cleaned = cleaned.replace("{", " ").replace("}", " ").replace("\\P", " ")
    m = re.search(r"[-+]?\d+(?:\.\d+)?", cleaned)
    if not m:
        return None
    try:
        val = float(m.group(0))
        if math.isfinite(val) and -1000.0 <= val <= 10000.0:
            return val
    except ValueError:
        return None
    return None


def load_curves_from_dxf(
    dxf_path: Path,
    scale_to_m: float | None = None,
    include_text_points: bool = False,
    only_active_layers: bool = False,
) -> tuple[list[TopoCurve], str, float]:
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
    active_layers: set[str] | None = None
    if only_active_layers:
        active_layers = {l.dxf.name for l in doc.layers if l.is_on() and not l.is_frozen()}

    msp = doc.modelspace()
    curves: list[TopoCurve] = []
    cid_counter = 0
    text_elevs_by_layer: dict[str, list[tuple[float, float, float]]] = {}

    def add_curve(layer: str, etype: str, raw_pts: list[Pt3], closed: bool = False) -> None:
        nonlocal cid_counter
        pts = _dedup_pts3([(p[0] * scale, p[1] * scale, p[2] * scale) for p in raw_pts])
        if not pts:
            return
        if etype != "POINT" and len(pts) < 2:
            return
        lay = layer or "0"
        curves.append(
            TopoCurve(
                cid=cid_counter,
                layer=lay,
                entity_type=etype,
                points=pts,
                closed=closed,
                category=classify_layer_name(lay),
            )
        )
        cid_counter += 1

    def process_entity(ent: Any, depth: int = 0) -> None:
        etype = ent.dxftype()
        layer = str(ent.dxf.layer) if ent.dxf.hasattr("layer") else "0"
        if active_layers is not None and layer not in active_layers:
            return

        if etype == "INSERT" and depth < 3:
            if classify_layer_name(layer) == "Vegetação":
                try:
                    ins = ent.dxf.insert
                    add_curve(layer, "POINT", [(float(ins.x), float(ins.y), float(ins.z))], closed=False)
                    return
                except Exception:
                    pass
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

        elif etype == "ELLIPSE":
            try:
                pts = [(float(v.x), float(v.y), float(v.z)) for v in ent.flattening(0.25 / max(scale, 1e-6))]
                add_curve(layer, etype, pts, closed=bool(ent.closed))
            except Exception:
                pass

        elif etype == "3DFACE":
            pts = []
            for attr in ("vtx0", "vtx1", "vtx2", "vtx3"):
                if ent.dxf.hasattr(attr):
                    v = getattr(ent.dxf, attr)
                    pts.append((float(v.x), float(v.y), float(v.z)))
            if len(pts) >= 3:
                pts.append(pts[0])
                add_curve(layer, etype, pts, closed=True)

        elif etype in ("TEXT", "MTEXT"):
            try:
                raw_txt = ent.plain_text() if etype == "MTEXT" else str(ent.dxf.text)
                z_val = _parse_elevation_text(raw_txt)
                if z_val is not None:
                    ins = ent.dxf.insert
                    tx_m = float(ins.x) * scale
                    ty_m = float(ins.y) * scale
                    text_elevs_by_layer.setdefault(layer or "0", []).append((tx_m, ty_m, z_val))
                    if include_text_points:
                        # z_val já costuma estar em metros no texto da cota
                        add_curve(
                            f"{layer} [COTA TXT]",
                            etype,
                            [(float(ins.x), float(ins.y), z_val / max(scale, 1e-9))],
                            closed=False,
                        )
            except Exception:
                pass

    for entity in msp:
        process_entity(entity)

    # Associa cotas numéricas de TEXT/MTEXT às curvas de nível com Z=0 no mesmo layer
    for cv in curves:
        if cv.category == "Terreno Principal" and abs(cv.z_min) < 1e-4 and abs(cv.z_max) < 1e-4:
            candidates = text_elevs_by_layer.get(cv.layer)
            if not candidates:
                continue
            best_z: float | None = None
            best_d2 = float("inf")
            for tx, ty, tz in candidates:
                for px, py, _ in cv.points:
                    d2 = (px - tx) ** 2 + (py - ty) ** 2
                    if d2 < best_d2:
                        best_d2 = d2
                        best_z = tz
            if best_z is not None:
                cv.points = [(p[0], p[1], best_z) for p in cv.points]
                cv.full_points = list(cv.points)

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


def _clip_segment_rect_3d(
    p1: Pt3, p2: Pt3, rx0: float, ry0: float, rx1: float, ry1: float
) -> tuple[Pt3, Pt3] | None:
    """Recorte Liang-Barsky de segmento 2D com interpolação linear de Z."""
    dx = p2[0] - p1[0]
    dy = p2[1] - p1[1]
    dz = p2[2] - p1[2]
    t0, t1 = 0.0, 1.0
    for p, q in (
        (-dx, p1[0] - rx0),
        (dx, rx1 - p1[0]),
        (-dy, p1[1] - ry0),
        (dy, ry1 - p1[1]),
    ):
        if abs(p) < 1e-12:
            if q < 0.0:
                return None
        else:
            r = q / p
            if p < 0.0:
                if r > t1:
                    return None
                if r > t0:
                    t0 = r
            else:
                if r < t0:
                    return None
                if r < t1:
                    t1 = r
    q1 = (p1[0] + t0 * dx, p1[1] + t0 * dy, p1[2] + t0 * dz)
    q2 = (p1[0] + t1 * dx, p1[1] + t1 * dy, p1[2] + t1 * dz)
    return q1, q2


def clip_polyline_to_rect(
    pts: list[Pt3], rx0: float, ry0: float, rx1: float, ry1: float
) -> list[list[Pt3]]:
    """Recorta uma polilinha/ponto 3D ao retângulo [rx0..rx1, ry0..ry1]."""
    if not pts:
        return []
    if len(pts) == 1:
        p = pts[0]
        return [[p]] if (rx0 <= p[0] <= rx1 and ry0 <= p[1] <= ry1) else []

    out: list[list[Pt3]] = []
    cur: list[Pt3] = []
    for i in range(len(pts) - 1):
        clipped = _clip_segment_rect_3d(pts[i], pts[i + 1], rx0, ry0, rx1, ry1)
        if clipped is None:
            if len(cur) >= 2:
                out.append(cur)
            cur = []
            continue
        a, b = clipped
        if not cur:
            cur = [a, b]
        else:
            last = cur[-1]
            if math.hypot(a[0] - last[0], a[1] - last[1]) < 1e-5:
                cur.append(b)
            else:
                if len(cur) >= 2:
                    out.append(cur)
                cur = [a, b]
    if len(cur) >= 2:
        out.append(cur)
    return out


def concave_hull_and_filter_tris(
    points: list[Pt3],
    tris: list[tuple[int, int, int]],
    alpha_factor: float = 2.6,
) -> tuple[list[tuple[int, int, int]], list[Pt2]]:
    """Remove triângulos externos alongados (alpha-peeling) e extrai contorno côncavo 2D."""
    if len(tris) < 4:
        return tris, convex_hull_2d([(p[0], p[1]) for p in points])

    def edge_len(u: int, v: int) -> float:
        return math.hypot(points[u][0] - points[v][0], points[u][1] - points[v][1])

    edge_tris: dict[tuple[int, int], set[int]] = {}
    all_lengths: list[float] = []
    for ti, (a, b, c) in enumerate(tris):
        for u, v in ((a, b), (b, c), (c, a)):
            key = (u, v) if u < v else (v, u)
            if key not in edge_tris:
                edge_tris[key] = set()
                all_lengths.append(edge_len(u, v))
            edge_tris[key].add(ti)

    if not all_lengths:
        return tris, convex_hull_2d([(p[0], p[1]) for p in points])

    all_lengths.sort()
    p75 = all_lengths[min(len(all_lengths) - 1, int(0.75 * len(all_lengths)))]
    threshold = max(p75 * alpha_factor, 1e-4)

    active = [True] * len(tris)
    active_count = len(tris)
    queue: list[int] = []
    in_queue: set[int] = set()

    def is_peelable(ti: int) -> bool:
        a, b, c = tris[ti]
        for u, v in ((a, b), (b, c), (c, a)):
            key = (u, v) if u < v else (v, u)
            if len(edge_tris[key]) == 1 and edge_len(u, v) > threshold:
                return True
        return False

    for ti in range(len(tris)):
        if is_peelable(ti):
            queue.append(ti)
            in_queue.add(ti)

    while queue and active_count > 1:
        ti = queue.pop()
        in_queue.discard(ti)
        if not active[ti] or not is_peelable(ti):
            continue
        active[ti] = False
        active_count -= 1
        a, b, c = tris[ti]
        for u, v in ((a, b), (b, c), (c, a)):
            key = (u, v) if u < v else (v, u)
            edge_tris[key].discard(ti)
            if len(edge_tris[key]) == 1:
                nbr = next(iter(edge_tris[key]))
                if active[nbr] and nbr not in in_queue and is_peelable(nbr):
                    queue.append(nbr)
                    in_queue.add(nbr)

    kept_tris = [tris[i] for i in range(len(tris)) if active[i]]
    # Extrai arestas de contorno orientadas
    adj: dict[int, list[int]] = {}
    for a, b, c in kept_tris:
        for u, v in ((a, b), (b, c), (c, a)):
            key = (u, v) if u < v else (v, u)
            if len(edge_tris.get(key, ())) == 1:
                adj.setdefault(u, []).append(v)

    # Encadeia loops fechados e escolhe o maior por área
    best_loop: list[Pt2] = []
    best_area = 0.0
    visited_edges: set[tuple[int, int]] = set()
    for start_u, nexts in adj.items():
        for start_v in nexts:
            if (start_u, start_v) in visited_edges:
                continue
            loop_idx = [start_u, start_v]
            visited_edges.add((start_u, start_v))
            cur = start_v
            guard = 0
            while cur != start_u and guard < len(points) + 10:
                guard += 1
                cand = [nv for nv in adj.get(cur, []) if (cur, nv) not in visited_edges]
                if not cand:
                    break
                nxt = cand[0]
                visited_edges.add((cur, nxt))
                cur = nxt
                if cur != start_u:
                    loop_idx.append(cur)
            if cur == start_u and len(loop_idx) >= 3:
                poly = [(points[idx][0], points[idx][1]) for idx in loop_idx]
                area = abs(sum(
                    poly[i][0] * poly[(i + 1) % len(poly)][1] - poly[(i + 1) % len(poly)][0] * poly[i][1]
                    for i in range(len(poly))
                )) * 0.5
                if area > best_area:
                    best_area = area
                    best_loop = poly

    if len(best_loop) < 3:
        return kept_tris, convex_hull_2d([(p[0], p[1]) for p in points])
    return kept_tris, best_loop


def build_meshes_3d(
    curves: list[TopoCurve],
    categories: dict[str, Category],
    master_z: float,
    center_xy: bool = True,
    max_tin_pts: int = 1500,
    rdp_tol_m: float = 0.05,
    hull_mode: str = "concave",  # "convex" | "concave" | "concave_tight"
) -> tuple[list[GeneratedMesh3D], tuple[float, float]]:
    """Gera malhas 3D trianguladas (TIN) por categoria visível.

    Retorna (lista_de_malhas, (offset_x, offset_y) aplicado).
    """
    active_curves = [
        c for c in curves
        if c.visible
        and not c.clipped_out
        and categories.get(c.category, Category(c.category, "#2ec4b6")).visible
        and categories.get(c.category, Category(c.category, "#2ec4b6")).include_in_mesh
    ]
    if not active_curves:
        return [], (0.0, 0.0)

    all_x = [p[0] for c in active_curves for p in c.points]
    all_y = [p[1] for c in active_curves for p in c.points]
    if not all_x or not all_y:
        return [], (0.0, 0.0)
    ox = 0.5 * (min(all_x) + max(all_x)) if center_xy else 0.0
    oy = 0.5 * (min(all_y) + max(all_y)) if center_xy else 0.0

    by_cat: dict[str, list[TopoCurve]] = {}
    for c in active_curves:
        by_cat.setdefault(c.category, []).append(c)

    # Nuvem 3D do terreno principal para interpolar Z de camadas 2D (vias, lagos, praças, calçadas)
    terrain_ref_pts: list[Pt3] = [
        p
        for c in by_cat.get("Terreno Principal", [])
        for p in c.points
        if abs(p[2]) > 1e-6
    ]
    if len(terrain_ref_pts) > 4000:
        step = max(1, len(terrain_ref_pts) // 4000)
        terrain_ref_pts = terrain_ref_pts[::step]

    def _interp_terrain_z(qx: float, qy: float, k: int = 8) -> float:
        if not terrain_ref_pts:
            return 0.0
        dists = sorted(((px - qx) ** 2 + (py - qy) ** 2, pz) for px, py, pz in terrain_ref_pts)
        top_k = dists[:k]
        if top_k[0][0] < 1e-6:
            return top_k[0][1]
        w_sum = 0.0
        wz_sum = 0.0
        for d2, pz in top_k:
            w = 1.0 / (d2 + 1e-6)
            w_sum += w
            wz_sum += w * pz
        return wz_sum / w_sum

    meshes: list[GeneratedMesh3D] = []
    for cat_name, cat_curves in by_cat.items():
        cat = categories.get(cat_name, Category(cat_name, "#2ec4b6"))
        z_shift = -master_z + cat.z_offset
        is_2d_cat = (
            cat_name != "Terreno Principal"
            and bool(terrain_ref_pts)
            and all(abs(p[2]) < 1e-6 for c in cat_curves for p in c.points)
        )

        raw_pts: list[Pt3] = []
        sublines: list[list[Pt3]] = []
        for c in cat_curves:
            for seg in c.active_segments():
                if is_2d_cat:
                    transformed = [(p[0] - ox, p[1] - oy, _interp_terrain_z(p[0], p[1]) + z_shift) for p in seg]
                else:
                    transformed = [(p[0] - ox, p[1] - oy, p[2] + z_shift) for p in seg]
                raw_pts.extend(transformed)
                simp = _rdp_3d(transformed, tol_m=rdp_tol_m) if len(transformed) > 2 else transformed
                if simp:
                    sublines.append(simp)

        if not raw_pts:
            continue

        tin_pts = _thin_points_3d(raw_pts, max_points=max_tin_pts)
        tris = delaunay_triangulate_2d(tin_pts)
        if hull_mode == "concave":
            tris, hull = concave_hull_and_filter_tris(tin_pts, tris, alpha_factor=2.8)
        elif hull_mode == "concave_tight":
            tris, hull = concave_hull_and_filter_tris(tin_pts, tris, alpha_factor=1.8)
        else:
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


def _point_in_poly_2d(x: float, y: float, poly: list[Pt2]) -> bool:
    """Teste ray-casting ponto-em-polígono 2D."""
    inside = False
    n = len(poly)
    if n < 3:
        return True
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def _tapir_post(port: int, command: str, params: dict[str, Any] | None = None, timeout: int = 180) -> dict[str, Any]:
    payload = {
        "command": "API.ExecuteAddOnCommand",
        "parameters": {
            "addOnCommandId": {"commandNamespace": "TapirCommand", "commandName": command},
            "addOnCommandParameters": params or {},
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
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            res = json.loads(resp.read().decode("utf-8"))
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Archicad não encontrado na porta {port}: {exc}") from exc
    if not res.get("succeeded"):
        raise RuntimeError(f"Erro no Archicad: {res.get('error', res)}")
    add_on_res = res.get("result", {}).get("addOnCommandResponse", {})
    if isinstance(add_on_res, dict) and "error" in add_on_res:
        err = add_on_res["error"]
        msg = err.get("message") if isinstance(err, dict) else str(err)
        raise RuntimeError(f"Erro em {command}: {msg}")
    return res


def _ensure_archicad_layers(port: int, layer_names: list[str]) -> dict[str, int]:
    """Garante que os layers existam no Archicad e retorna mapa nome -> attributeIndex."""
    unique_names = sorted(set(layer_names))
    if not unique_names:
        return {}
    try:
        _tapir_post(
            port,
            "CreateLayers",
            {"layerDataArray": [{"name": n} for n in unique_names], "overwriteExisting": False},
            timeout=30,
        )
        res = _tapir_post(
            port,
            "ResolveNames",
            {"names": [{"kind": "Layer", "name": n} for n in unique_names]},
            timeout=30,
        )
        out: dict[str, int] = {}
        for item in res.get("result", {}).get("addOnCommandResponse", {}).get("results", []):
            if item.get("status") == "found" and item.get("found"):
                out[item["name"]] = int(item["found"][0]["attributeIndex"])
        return out
    except Exception:
        return {}


def send_meshes_to_archicad_tapir(
    meshes: list[GeneratedMesh3D],
    port: int = 19723,
    subline_mode: str = "points",  # "points" | "polylines"
    skirt_type: str = "SolidBodyWithSkirt",
    mesh_prefix: str = "Terreno",
) -> dict[str, Any]:
    """Cria Malhas (Mesh) nativas no Archicad aberto via Tapir CreateMeshes."""
    valid_skirts = {"SurfaceOnlyWithoutSkirt", "WithSkirt", "SolidBodyWithSkirt"}
    if skirt_type not in valid_skirts:
        skirt_type = "SolidBodyWithSkirt"

    layer_map = _ensure_archicad_layers(port, [f"TOP - {m.category}" for m in meshes])
    meshes_data: list[dict[str, Any]] = []

    for m in meshes:
        if len(m.hull_2d) < 3:
            continue
        # Atribui a cada vértice do contorno o Z do ponto mais próximo na nuvem
        outline_coords: list[dict[str, float]] = []
        for hx, hy in m.hull_2d:
            nearest = min(m.vertices, key=lambda p: (p[0] - hx) ** 2 + (p[1] - hy) ** 2)
            outline_coords.append({"x": round(hx, 3), "y": round(hy, 3), "z": round(nearest[2], 3)})

        hull_set = {(round(hx, 3), round(hy, 3)) for hx, hy in m.hull_2d}
        sublines_payload: list[dict[str, Any]] = []

        if subline_mode == "polylines":
            # Envia curvas simplificadas como sublinhas contínuas (preserva cristas/vias)
            for sub in m.sublines:
                pts_clean = [
                    p for p in sub
                    if (round(p[0], 3), round(p[1], 3)) not in hull_set
                    and _point_in_poly_2d(p[0], p[1], m.hull_2d)
                ]
                if len(pts_clean) < 2:
                    continue
                sublines_payload.append({
                    "coordinates": [
                        {"x": round(px, 3), "y": round(py, 3), "z": round(pz, 3)}
                        for px, py, pz in pts_clean
                    ]
                })
        else:
            # Pontos cotados isolados (100% livres de cruzamentos no triangulador do Archicad)
            for vx, vy, vz in m.vertices:
                if (round(vx, 3), round(vy, 3)) in hull_set:
                    continue
                sublines_payload.append({"coordinates": [{"x": round(vx, 3), "y": round(vy, 3), "z": round(vz, 3)}]})

        min_z = min(p[2] for p in m.vertices)
        skirt_lvl = round(min_z - 5.0, 2)
        prefix = mesh_prefix.strip() or "Terreno"

        mesh_item: dict[str, Any] = {
            "id": f"{prefix} - {m.category}",
            "level": 0.0,
            "skirtType": skirt_type,
            "skirtLevel": skirt_lvl,
            "ridges": "AllSmooth",
            "showLines": False,
            "polygonCoordinates": outline_coords,
        }
        layer_idx = layer_map.get(f"TOP - {m.category}")
        if layer_idx:
            mesh_item["layerIndex"] = layer_idx
        if sublines_payload:
            mesh_item["sublines"] = sublines_payload
        meshes_data.append(mesh_item)

    if not meshes_data:
        raise RuntimeError("Nenhuma malha válida (com ao menos 3 pontos) para enviar ao Archicad.")

    last_res: dict[str, Any] = {}
    for i in range(0, len(meshes_data), 5):
        last_res = _tapir_post(port, "CreateMeshes", {"meshesData": meshes_data[i:i+5]}, timeout=180)
    return last_res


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


def _hypsometric_color(t: float) -> str:
    """Mapeia t in [0, 1] para gradiente hipsométrico (azul -> ciano -> verde -> amarelo -> vermelho)."""
    t = max(0.0, min(1.0, t))
    stops = [
        (0.00, (43, 108, 176)),   # Azul
        (0.25, (49, 151, 149)),   # Ciano
        (0.50, (72, 187, 120)),   # Verde
        (0.75, (236, 201, 75)),   # Amarelo
        (1.00, (229, 62, 62)),    # Vermelho
    ]
    for i in range(len(stops) - 1):
        t0, c0 = stops[i]
        t1, c1 = stops[i + 1]
        if t <= t1:
            u = (t - t0) / max(t1 - t0, 1e-9)
            r = int(c0[0] + u * (c1[0] - c0[0]))
            g = int(c0[1] + u * (c1[1] - c0[1]))
            b = int(c0[2] + u * (c1[2] - c0[2]))
            return f"#{r:02x}{g:02x}{b:02x}"
    return "#e53e3e"


def _shade_hex_color(hex_col: str, factor: float) -> str:
    """Aplica fator de iluminação (0.2..1.3) a uma cor #RRGGBB."""
    h = hex_col.lstrip("#")
    if len(h) != 6:
        return "#374151"
    r = max(0, min(255, int(int(h[0:2], 16) * factor)))
    g = max(0, min(255, int(int(h[2:4], 16) * factor)))
    b = max(0, min(255, int(int(h[4:6], 16) * factor)))
    return f"#{r:02x}{g:02x}{b:02x}"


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
        self.categories: dict[str, Category] = {
            c.name: Category(c.name, c.color, c.z_offset, c.visible, c.include_in_mesh)
            for c in DEFAULT_CATEGORIES
        }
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
        self._drag_moved = False
        self._rubber_rect_id: int | None = None
        self._world_bounds: tuple[float, float, float, float] = (0.0, 0.0, 100.0, 100.0)
        self._color_by_z_2d = tk.BooleanVar(value=False)

        # Estado do Canvas 3D
        self._yaw = math.radians(-38.0)
        self._pitch = math.radians(32.0)
        self._zoom_3d = 1.0
        self._z_exag = tk.DoubleVar(value=1.0)
        self._drag_3d: tuple[int, int] | None = None
        self._show_tin_3d = tk.BooleanVar(value=True)
        self._show_curves_3d = tk.BooleanVar(value=True)
        self._color_by_z_3d = tk.BooleanVar(value=True)

        # Controles de UI
        self.var_unit = tk.StringVar(value="Metros (m)")
        self.var_include_text = tk.BooleanVar(value=False)
        self.var_only_active_layers = tk.BooleanVar(value=True)
        self.var_layer_filter = tk.StringVar(value="")
        self.var_assign_cat = tk.StringVar(value="Terreno Principal")
        self.var_master_info = tk.StringVar(value="Curva Mestre: não definida (Z ref = 0,00 m)")
        self.var_center_xy = tk.BooleanVar(value=True)
        self.var_max_tin_pts = tk.IntVar(value=1500)
        self.var_hull_mode = tk.StringVar(value="Côncavo (Auto)")
        self.var_subline_mode = tk.StringVar(value="Pontos cotados (seguro)")
        self.var_skirt_type = tk.StringVar(value="SolidBodyWithSkirt")
        self.var_status = tk.StringVar(value="Passo 1: Clique em 'Abrir DWG / DXF' para carregar o levantamento topográfico.")

        self._style_ui()
        self._build_ui()
        self.bind("<Delete>", lambda _e: self.hide_selected_curves())
        self.bind("<Escape>", lambda _e: self._clear_selection())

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
        ttk.Button(top, text="Salvar Sessão", command=self.save_session).pack(side=tk.LEFT, padx=2)
        ttk.Button(top, text="Abrir Sessão", command=self.load_session).pack(side=tk.LEFT, padx=(2, 6))
        ttk.Button(top, text="Como Preparar DWG", command=self.show_dwg_prep_help).pack(side=tk.LEFT, padx=2)
        ttk.Button(top, text="Guia ODA", command=self.show_oda_help).pack(side=tk.LEFT, padx=(2, 8))

        ttk.Label(top, text="Unidade:").pack(side=tk.LEFT)
        cb_unit = ttk.Combobox(top, textvariable=self.var_unit, values=list(UNIT_SCALES.keys()), state="readonly", width=15)
        cb_unit.pack(side=tk.LEFT, padx=(4, 6))
        cb_unit.bind("<<ComboboxSelected>>", lambda _e: self._reload_with_unit())

        ttk.Checkbutton(
            top,
            text="Ler cotas TXT",
            variable=self.var_include_text,
            command=self._reload_with_unit,
        ).pack(side=tk.LEFT, padx=(2, 4))

        ttk.Checkbutton(
            top,
            text="Apenas layers ativos",
            variable=self.var_only_active_layers,
            command=self._reload_with_unit,
        ).pack(side=tk.LEFT, padx=(2, 4))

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

        self.tree_cat = ttk.Treeview(lf_cat, columns=("cat", "offset", "vis", "mesh", "count"), show="headings", height=6)
        self.tree_cat.heading("cat", text="Categoria")
        self.tree_cat.heading("offset", text="Offset Z")
        self.tree_cat.heading("vis", text="Vis.")
        self.tree_cat.heading("mesh", text="Malha")
        self.tree_cat.heading("count", text="Qtd")
        self.tree_cat.column("cat", width=135)
        self.tree_cat.column("offset", width=65, anchor=tk.E)
        self.tree_cat.column("vis", width=42, anchor=tk.CENTER)
        self.tree_cat.column("mesh", width=46, anchor=tk.CENTER)
        self.tree_cat.column("count", width=48, anchor=tk.E)
        self.tree_cat.pack(fill=tk.X)
        self.tree_cat.bind("<Double-1>", self._on_edit_category_offset)

        cat_btns = ttk.Frame(lf_cat)
        cat_btns.pack(fill=tk.X, pady=(4, 0))
        ttk.Button(cat_btns, text="+ Cat.", command=self.add_category).pack(side=tk.LEFT, padx=2)
        ttk.Button(cat_btns, text="Offset Z", command=self._on_edit_category_offset).pack(side=tk.LEFT, padx=2)
        ttk.Button(cat_btns, text="Visível", command=self.toggle_category_visibility).pack(side=tk.LEFT, padx=2)
        ttk.Button(cat_btns, text="Na Malha", command=self.toggle_category_in_mesh).pack(side=tk.LEFT, padx=2)
        ttk.Button(cat_btns, text="Auto-Layers", command=self.auto_classify_by_layers).pack(side=tk.LEFT, padx=2)

        # Atribuição rápida para curvas selecionadas
        row_assign = ttk.Frame(lf_cat)
        row_assign.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(row_assign, text="Sel. →").pack(side=tk.LEFT)
        self.combo_assign = ttk.Combobox(
            row_assign, textvariable=self.var_assign_cat, state="readonly", width=15,
            values=list(self.categories.keys()),
        )
        self.combo_assign.pack(side=tk.LEFT, padx=3)
        ttk.Button(row_assign, text="Classificar", command=self.assign_selected_to_category).pack(side=tk.LEFT, padx=2)
        ttk.Button(row_assign, text="Definir Z...", command=self.set_selected_z).pack(side=tk.LEFT, padx=2)
        ttk.Button(row_assign, text="Ocultar", command=self.hide_selected_curves).pack(side=tk.LEFT, padx=2)

        # --- Painel Esquerdo: Layers do DWG (Passo 4) ---
        lf_lay = ttk.LabelFrame(left, text="Layers do DWG/DXF (Ocultar / Classificar em lote)", padding=6)
        lf_lay.pack(fill=tk.BOTH, expand=True, pady=(0, 6))

        lay_filter_row = ttk.Frame(lf_lay)
        lay_filter_row.pack(fill=tk.X, pady=(0, 4))
        ttk.Label(lay_filter_row, text="Filtrar:").pack(side=tk.LEFT)
        ent_filter = ttk.Entry(lay_filter_row, textvariable=self.var_layer_filter)
        ent_filter.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(4, 2))
        self.var_layer_filter.trace_add("write", lambda *_a: self._refresh_layer_tree())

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
        self.tree_lay.bind("<Double-1>", lambda _e: self.toggle_layer_visibility())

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

        mesh_opts1 = ttk.Frame(lf_exp)
        mesh_opts1.pack(fill=tk.X, pady=(0, 3))
        ttk.Label(mesh_opts1, text="Contorno:").pack(side=tk.LEFT)
        ttk.Combobox(
            mesh_opts1,
            textvariable=self.var_hull_mode,
            values=["Côncavo (Auto)", "Côncavo (Justo)", "Fecho Convexo"],
            state="readonly",
            width=14,
        ).pack(side=tk.LEFT, padx=(4, 8))
        ttk.Label(mesh_opts1, text="Máx. pts:").pack(side=tk.LEFT)
        ttk.Combobox(
            mesh_opts1,
            textvariable=self.var_max_tin_pts,
            values=[600, 1000, 1500, 2500, 4000],
            state="readonly",
            width=6,
        ).pack(side=tk.LEFT, padx=(4, 0))

        mesh_opts2 = ttk.Frame(lf_exp)
        mesh_opts2.pack(fill=tk.X, pady=(0, 5))
        ttk.Label(mesh_opts2, text="Tapir:").pack(side=tk.LEFT)
        ttk.Combobox(
            mesh_opts2,
            textvariable=self.var_subline_mode,
            values=["Pontos cotados (seguro)", "Curvas + pontos (fiel)"],
            state="readonly",
            width=20,
        ).pack(side=tk.LEFT, padx=(4, 6))
        ttk.Combobox(
            mesh_opts2,
            textvariable=self.var_skirt_type,
            values=["SolidBodyWithSkirt", "SurfaceOnlyWithoutSkirt", "WithSkirt"],
            state="readonly",
            width=17,
        ).pack(side=tk.LEFT)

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

        # Barra de controles 2D + Canvas 2D
        bar_2d = ttk.Frame(tab_2d, padding=(6, 4))
        bar_2d.pack(fill=tk.X)
        ttk.Checkbutton(
            bar_2d,
            text="Colorir por Cota Z (Hipsometria)",
            variable=self._color_by_z_2d,
            command=self._draw_2d,
        ).pack(side=tk.LEFT, padx=4)
        self.lbl_stats_2d = ttk.Label(bar_2d, text="", foreground="#475569")
        self.lbl_stats_2d.pack(side=tk.RIGHT, padx=6)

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
            text="Dica: Scroll = Zoom | Botão Direito = Mover | Selecionar: clique, Ctrl+clique ou arraste caixa | Del = Ocultar | Esc = Limpar seleção.",
            foreground="#555555",
            padding=(4, 2),
        ).pack(anchor=tk.W)

        # Controles + Canvas 3D
        bar_3d = ttk.Frame(tab_3d, padding=(6, 4))
        bar_3d.pack(fill=tk.X)
        ttk.Checkbutton(bar_3d, text="Mostrar Malha 3D (TIN)", variable=self._show_tin_3d, command=self._draw_3d).pack(side=tk.LEFT, padx=4)
        ttk.Checkbutton(bar_3d, text="Mostrar Curvas 3D", variable=self._show_curves_3d, command=self._draw_3d).pack(side=tk.LEFT, padx=4)
        ttk.Checkbutton(bar_3d, text="Colorir por Cota Z", variable=self._color_by_z_3d, command=self._draw_3d).pack(side=tk.LEFT, padx=4)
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

    def show_dwg_prep_help(self) -> None:
        msg = (
            "Como preparar o arquivo DWG / DXF antes de importar:\n\n"
            "Separe cada elemento em um layer cujo nome contenha uma destas palavras:\n\n"
            "• Curva de nível  (palavras: curva, nivel, cota, topo)\n"
            "  Polilinhas com a cota no Z, OU em Z=0 com o número da cota\n"
            "  escrito ao lado (TEXT/MTEXT) no mesmo layer.\n\n"
            "• Rua  (palavras: rua, via, leito, meio-fio, pista, avenida)\n"
            "  As duas linhas do leito (meio-fio).\n\n"
            "• Calçada  (palavras: calcada, passeio)\n"
            "  A linha interna da calçada.\n\n"
            "• Divisa  (palavras: divisa, lote, perimetro, limite)\n"
            "  As divisas dos lotes (exibidas como referência; fora da malha por padrão).\n\n"
            "• Vegetação  (palavras: vegetacao, arvore, mata, arbusto)\n"
            "  O símbolo de cada árvore (círculo, polilinha ou bloco).\n\n"
            "• Unidade do desenho: mm, cm ou m (detectada pelo $INSUNITS ou\n"
            "  ajustável manualmente no seletor 'Unidade:' no topo)."
        )
        messagebox.showinfo("Como Preparar o Arquivo DWG / DXF", msg)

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
            curves, unit_name, _scale = load_curves_from_dxf(
                dxf_to_load,
                None,
                include_text_points=bool(self.var_include_text.get()),
                only_active_layers=bool(self.var_only_active_layers.get()),
            )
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
            curves, _, _ = load_curves_from_dxf(
                self.loaded_dxf,
                scale_to_m=scale,
                include_text_points=bool(self.var_include_text.get()),
                only_active_layers=bool(self.var_only_active_layers.get()),
            )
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
            clipped_segs = clip_polyline_to_rect(c.full_points, rx0, ry0, rx1, ry1)
            if not clipped_segs:
                c.clipped_out = True
                c.segments = None
                c.points = list(c.full_points)
            else:
                c.clipped_out = False
                c.segments = clipped_segs
                c.points = [p for seg in clipped_segs for p in seg]
                kept += 1
        self.selected_cids = {cid for cid in self.selected_cids if not self.curves[cid].clipped_out}
        self._compute_world_bounds()
        self._reset_view_2d()
        self._refresh_category_tree()
        self._refresh_layer_tree()
        self._draw_3d()
        self.var_status.set(f"Recorte geométrico aplicado: {kept} curvas mantidas e cortadas na borda.")

    def reset_crop(self) -> None:
        self.crop_rect = None
        for c in self.curves:
            c.clipped_out = False
            c.segments = None
            c.points = list(c.full_points)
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
                values=(
                    name,
                    f"{cat.z_offset:+.2f}",
                    "Sim" if cat.visible else "Não",
                    "Sim" if cat.include_in_mesh else "Não",
                    counts.get(name, 0),
                ),
            )
        self.combo_assign["values"] = list(self.categories.keys())

    def _refresh_layer_tree(self) -> None:
        self.tree_lay.delete(*self.tree_lay.get_children())
        flt = self.var_layer_filter.get().strip().lower()
        by_layer: dict[str, list[TopoCurve]] = {}
        for c in self.curves:
            if not c.clipped_out:
                by_layer.setdefault(c.layer, []).append(c)
        for layer in sorted(by_layer.keys()):
            if flt and flt not in layer.lower():
                continue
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

    def toggle_category_in_mesh(self) -> None:
        sel = self.tree_cat.selection()
        if not sel:
            return
        for name in sel:
            self.categories[name].include_in_mesh = not self.categories[name].include_in_mesh
        self._refresh_category_tree()
        self.var_status.set("Participação na malha 3D atualizada. Clique em 'Gerar Terreno 3D' para recalcular.")

    def auto_classify_by_layers(self) -> None:
        if not self.curves:
            return
        for cv in self.curves:
            cv.category = classify_layer_name(cv.layer)
        self._refresh_category_tree()
        self._draw_2d()
        self._draw_3d()
        self.var_status.set("Curvas reclassificadas automaticamente pelos nomes dos layers.")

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

    def _clear_selection(self) -> None:
        if self.selected_cids:
            self.selected_cids.clear()
            self._draw_2d()
            self.var_status.set("Seleção limpa.")

    def set_selected_z(self) -> None:
        if not self.selected_cids:
            messagebox.showinfo("Nenhuma curva", "Selecione uma ou mais curvas na Planta 2D primeiro.")
            return
        sample = self.curves[next(iter(self.selected_cids))]
        val = simpledialog.askfloat(
            "Definir Cota Z",
            f"Nova cota Z (em metros) para as {len(self.selected_cids)} curva(s) selecionada(s):",
            initialvalue=round(sample.z_mean, 3),
            parent=self,
        )
        if val is None:
            return
        z_new = float(val)
        for cid in self.selected_cids:
            cv = self.curves[cid]
            cv.full_points = [(p[0], p[1], z_new) for p in cv.full_points]
            cv.points = [(p[0], p[1], z_new) for p in cv.points]
            if cv.segments is not None:
                cv.segments = [[(p[0], p[1], z_new) for p in seg] for seg in cv.segments]
        self._refresh_layer_tree()
        self._draw_2d()
        self._draw_3d()
        self.var_status.set(f"Cota Z={z_new:.2f} m aplicada a {len(self.selected_cids)} curva(s).")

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
            cx, cy = w / 2, h / 2
            box_w, box_h = min(640, w - 40), min(340, h - 40)
            c.create_rectangle(
                cx - box_w / 2, cy - box_h / 2, cx + box_w / 2, cy + box_h / 2,
                fill="#1c212b", outline="#334155", width=1.5,
            )
            c.create_text(
                cx, cy - box_h / 2 + 28,
                text="Clique em '1. Abrir DWG / DXF...' para iniciar",
                fill="#f8fafc", font=("Segoe UI", 12, "bold"),
            )
            guide = (
                "Como preparar seu DWG (separe cada elemento em um layer com estas palavras):\n\n"
                "• Curva de nível: polilinhas com cota no Z, ou com o número da cota ao lado no mesmo layer\n"
                "• Rua: as duas linhas do leito (meio-fio)\n"
                "• Calçada: a linha interna da calçada\n"
                "• Divisa: as divisas dos lotes\n"
                "• Vegetação: o símbolo de cada árvore (círculo, polilinha ou bloco)\n\n"
                "Unidade: mm, cm ou m (ajuste no seletor 'Unidade:' acima se necessário)."
            )
            c.create_text(
                cx, cy + 16,
                text=guide,
                fill="#cbd5e1", font=("Segoe UI", 10), justify=tk.LEFT, width=box_w - 48,
            )
            if hasattr(self, "lbl_stats_2d"):
                self.lbl_stats_2d.config(text="")
            return

        vis_curves: list[TopoCurve] = []
        for curve in self.curves:
            if curve.clipped_out or not curve.visible:
                continue
            cat = self.categories.get(curve.category)
            if cat and not cat.visible:
                continue
            vis_curves.append(curve)

        use_z_col = bool(self._color_by_z_2d.get())
        z_min_all = min((cv.z_min for cv in vis_curves), default=0.0)
        z_max_all = max((cv.z_max for cv in vis_curves), default=1.0)
        z_span = max(z_max_all - z_min_all, 1e-6)

        if hasattr(self, "lbl_stats_2d"):
            self.lbl_stats_2d.config(
                text=f"Visíveis: {len(vis_curves)} | Z: {z_min_all:.2f} .. {z_max_all:.2f} m | Sel.: {len(self.selected_cids)}"
            )

        for curve in vis_curves:
            cat = self.categories.get(curve.category)
            is_sel = curve.cid in self.selected_cids
            is_master = curve.cid == self.master_cid
            if is_master:
                color = "#ffd166"
            elif is_sel:
                color = "#ffffff"
            elif use_z_col:
                color = _hypsometric_color((curve.z_mean - z_min_all) / z_span)
            else:
                color = cat.color if cat else "#2ec4b6"
            width = 3.2 if is_master else (2.4 if is_sel else 1.2)

            for seg in curve.active_segments():
                if len(seg) == 1:
                    sx, sy = self._world_to_2d(seg[0][0], seg[0][1])
                    r = 3.2 if is_sel else 2.2
                    c.create_oval(sx - r, sy - r, sx + r, sy + r, fill=color, outline="")
                elif len(seg) >= 2:
                    flat: list[float] = []
                    for p in seg:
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
        self._drag_moved = False
        if mode == "crop":
            if self._rubber_rect_id:
                self.canvas_2d.delete(self._rubber_rect_id)
            self._rubber_rect_id = self.canvas_2d.create_rectangle(
                event.x, event.y, event.x, event.y, outline="#ff595e", width=2.0, dash=(5, 3)
            )
        elif mode == "select":
            if self._rubber_rect_id:
                self.canvas_2d.delete(self._rubber_rect_id)
                self._rubber_rect_id = None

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
        elif mode == "select":
            if not self._drag_moved and (abs(event.x - self._drag_origin[0]) > 6 or abs(event.y - self._drag_origin[1]) > 6):
                self._drag_moved = True
                self._rubber_rect_id = self.canvas_2d.create_rectangle(
                    self._drag_origin[0], self._drag_origin[1], event.x, event.y,
                    outline="#38bdf8", width=1.6, dash=(4, 3),
                )
            elif self._rubber_rect_id:
                self.canvas_2d.coords(self._rubber_rect_id, self._drag_origin[0], self._drag_origin[1], event.x, event.y)

    def _on_2d_release(self, event) -> None:
        if self._drag_origin is None:
            return
        mode = self.tool_mode.get()
        additive = bool(event.state & 0x0004)
        if mode == "crop" and self._rubber_rect_id:
            x0, y0 = self._screen_to_world_2d(self._drag_origin[0], self._drag_origin[1])
            x1, y1 = self._screen_to_world_2d(event.x, event.y)
            self.canvas_2d.delete(self._rubber_rect_id)
            self._rubber_rect_id = None
            if abs(event.x - self._drag_origin[0]) > 10 and abs(event.y - self._drag_origin[1]) > 10:
                self.apply_crop_rect(x0, y0, x1, y1)
                self.tool_mode.set("select")
        elif mode == "select":
            if self._rubber_rect_id:
                x0, y0 = self._screen_to_world_2d(self._drag_origin[0], self._drag_origin[1])
                x1, y1 = self._screen_to_world_2d(event.x, event.y)
                self.canvas_2d.delete(self._rubber_rect_id)
                self._rubber_rect_id = None
                self._select_curves_in_box(x0, y0, x1, y1, additive=additive)
            else:
                self._pick_curve_at(event.x, event.y, additive=additive)
        self._drag_origin = None
        self._drag_moved = False

    def _select_curves_in_box(self, x0: float, y0: float, x1: float, y1: float, additive: bool = False) -> None:
        bx0, bx1 = min(x0, x1), max(x0, x1)
        by0, by1 = min(y0, y1), max(y0, y1)
        if not additive:
            self.selected_cids.clear()
        added = 0
        for curve in self.curves:
            if curve.clipped_out or not curve.visible:
                continue
            cat = self.categories.get(curve.category)
            if cat and not cat.visible:
                continue
            if any(bx0 <= p[0] <= bx1 and by0 <= p[1] <= by1 for p in curve.points):
                self.selected_cids.add(curve.cid)
                added += 1
        self._draw_2d()
        self.var_status.set(f"Seleção em caixa: {len(self.selected_cids)} curva(s) selecionada(s).")

    def _pick_curve_at(self, sx: float, sy: float, additive: bool = False) -> None:
        best_cid: int | None = None
        best_d = 12.0  # pixels
        # Pré-filtro rápido em coordenadas de mundo
        wx_m, wy_m = self._screen_to_world_2d(sx - best_d, sy + best_d)
        wx_p, wy_p = self._screen_to_world_2d(sx + best_d, sy - best_d)
        q_x0, q_x1 = min(wx_m, wx_p), max(wx_m, wx_p)
        q_y0, q_y1 = min(wy_m, wy_p), max(wy_m, wy_p)

        for curve in self.curves:
            if curve.clipped_out or not curve.visible or not curve.points:
                continue
            cat = self.categories.get(curve.category)
            if cat and not cat.visible:
                continue
            cx0, cy0, cx1, cy1 = curve.bbox_2d
            if cx1 < q_x0 or cx0 > q_x1 or cy1 < q_y0 or cy0 > q_y1:
                continue
            for seg in curve.active_segments():
                pts_2d = [self._world_to_2d(p[0], p[1]) for p in seg]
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
                        seg_sq = vx * vx + vy * vy
                        t = max(0.0, min(1.0, ((sx - ax) * vx + (sy - ay) * vy) / seg_sq)) if seg_sq > 1e-6 else 0.0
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

        # 1. Malhas 3D trianguladas (se geradas) com sombreamento Lambertiano
        if self._show_tin_3d.get() and self.generated_meshes:
            ox, oy = self.last_xy_offset
            use_z_3d = bool(self._color_by_z_3d.get())
            mesh_zs = [p[2] for m in self.generated_meshes for p in m.vertices]
            mz_min = min(mesh_zs, default=0.0)
            mz_span = max(max(mesh_zs, default=1.0) - mz_min, 1e-6)
            lx, ly, lz = 0.42, -0.52, 0.74
            faces: list[tuple[float, list[float], str, str]] = []

            for m in self.generated_meshes:
                for a, b, d in m.triangles:
                    pa = m.vertices[a]
                    pb = m.vertices[b]
                    pd = m.vertices[d]
                    # Normal do triângulo para sombreamento de relevo
                    ux, uy, uz = pb[0] - pa[0], pb[1] - pa[1], (pb[2] - pa[2]) * exag
                    vx, vy, vz = pd[0] - pa[0], pd[1] - pa[1], (pd[2] - pa[2]) * exag
                    nx = uy * vz - uz * vy
                    ny = uz * vx - ux * vz
                    nz = ux * vy - uy * vx
                    nlen = math.sqrt(nx * nx + ny * ny + nz * nz)
                    if nlen > 1e-9:
                        if nz < 0:
                            nx, ny, nz = -nx, -ny, -nz
                        ndotl = max(0.0, (nx * lx + ny * ly + nz * lz) / nlen)
                        shade = 0.45 + 0.65 * ndotl
                    else:
                        shade = 0.65

                    if use_z_3d:
                        z_avg = (pa[2] + pb[2] + pd[2]) / 3.0
                        base_col = _hypsometric_color((z_avg - mz_min) / mz_span)
                    else:
                        base_col = m.color
                    fill_col = _shade_hex_color(base_col, shade)
                    edge_col = _shade_hex_color(base_col, max(0.35, shade * 0.75))

                    x1, y1, dep1 = proj(pa[0] + ox, pa[1] + oy, pa[2] * exag)
                    x2, y2, dep2 = proj(pb[0] + ox, pb[1] + oy, pb[2] * exag)
                    x3, y3, dep3 = proj(pd[0] + ox, pd[1] + oy, pd[2] * exag)
                    faces.append(((dep1 + dep2 + dep3) / 3.0, [x1, y1, x2, y2, x3, y3], fill_col, edge_col))

            faces.sort(key=lambda item: item[0], reverse=True)
            for _dep, coords, fill_col, edge_col in faces:
                c.create_polygon(*coords, fill=fill_col, outline=edge_col, width=0.6)

            # Contorno externo (côncavo ou convexo) em destaque
            for m in self.generated_meshes:
                if len(m.hull_2d) >= 3:
                    hflat: list[float] = []
                    for hx, hy in m.hull_2d:
                        nearest = min(m.vertices, key=lambda p: (p[0] - hx) ** 2 + (p[1] - hy) ** 2)
                        sx, sy, _ = proj(hx + ox, hy + oy, nearest[2] * exag)
                        hflat.extend((sx, sy))
                    hflat.extend((hflat[0], hflat[1]))
                    c.create_line(*hflat, fill="#ffffff", width=1.6, dash=(4, 2))

        # 2. Curvas de nível 3D
        if self._show_curves_3d.get():
            for cv in vis_curves:
                cat = self.categories.get(cv.category)
                z_shift = -self.master_z + (cat.z_offset if cat else 0.0)
                is_master = cv.cid == self.master_cid
                col = "#ffd166" if is_master else (cat.color if cat else "#2ec4b6")
                wd = 2.8 if is_master else 1.2
                for seg in cv.active_segments():
                    if len(seg) == 1:
                        sx, sy, _ = proj(seg[0][0], seg[0][1], (seg[0][2] + z_shift) * exag)
                        c.create_oval(sx - 2, sy - 2, sx + 2, sy + 2, fill=col, outline="")
                    elif len(seg) >= 2:
                        flat: list[float] = []
                        for p in seg:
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
        hull_map = {
            "Côncavo (Auto)": "concave",
            "Côncavo (Justo)": "concave_tight",
            "Fecho Convexo": "convex",
        }
        hull_mode = hull_map.get(self.var_hull_mode.get(), "concave")
        max_pts = int(self.var_max_tin_pts.get() or 1500)
        meshes, xy_off = build_meshes_3d(
            curves=self.curves,
            categories=self.categories,
            master_z=self.master_z,
            center_xy=bool(self.var_center_xy.get()),
            max_tin_pts=max_pts,
            hull_mode=hull_mode,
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
            f"Terreno 3D gerado ({self.var_hull_mode.get()}): {len(meshes)} categoria(s), {tot_v} vértices, {tot_t} triângulos "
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
        sub_mode = "polylines" if "Curvas" in self.var_subline_mode.get() else "points"
        skirt_type = self.var_skirt_type.get() or "SolidBodyWithSkirt"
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

        self._run_bg(
            lambda: send_meshes_to_archicad_tapir(
                self.generated_meshes,
                port=port,
                subline_mode=sub_mode,
                skirt_type=skirt_type,
            ),
            done,
        )

    def save_session(self) -> None:
        if not self.source_file:
            messagebox.showinfo("Sem projeto", "Abra um DWG ou DXF antes de salvar a sessão.")
            return
        out = filedialog.asksaveasfilename(
            title="Salvar Sessão de Topografia (.json)",
            defaultextension=".json",
            initialfile=f"{self.source_file.stem}_sessao.json",
            filetypes=[("Sessão JSON", "*.json")],
        )
        if not out:
            return
        payload = {
            "source_file": str(self.source_file),
            "unit": self.var_unit.get(),
            "include_text": bool(self.var_include_text.get()),
            "master_cid": self.master_cid,
            "master_z": self.master_z,
            "crop_rect": list(self.crop_rect) if self.crop_rect else None,
            "center_xy": bool(self.var_center_xy.get()),
            "max_tin_pts": int(self.var_max_tin_pts.get()),
            "hull_mode": self.var_hull_mode.get(),
            "subline_mode": self.var_subline_mode.get(),
            "skirt_type": self.var_skirt_type.get(),
            "categories": {
                name: {
                    "color": c.color,
                    "z_offset": c.z_offset,
                    "visible": c.visible,
                    "include_in_mesh": c.include_in_mesh,
                }
                for name, c in self.categories.items()
            },
            "curve_overrides": {
                str(cv.cid): {"visible": cv.visible, "category": cv.category}
                for cv in self.curves
                if not cv.visible or cv.category != "Terreno Principal"
            },
        }
        Path(out).write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        self.var_status.set(f"Sessão salva em: {out}")

    def load_session(self) -> None:
        filepath = filedialog.askopenfilename(
            title="Abrir Sessão de Topografia (.json)",
            filetypes=[("Sessão JSON", "*.json")],
        )
        if not filepath:
            return
        try:
            data = json.loads(Path(filepath).read_text(encoding="utf-8"))
        except Exception as exc:
            messagebox.showerror("Erro ao ler sessão", str(exc))
            return

        src = Path(data.get("source_file", ""))
        if not src.is_file():
            messagebox.showerror("Arquivo não encontrado", f"Arquivo DWG/DXF original não encontrado:\n{src}")
            return

        self.source_file = src
        self.var_unit.set(data.get("unit", "Metros (m)"))
        self.var_include_text.set(bool(data.get("include_text", False)))
        self.var_center_xy.set(bool(data.get("center_xy", True)))
        self.var_max_tin_pts.set(int(data.get("max_tin_pts", 1500)))
        self.var_hull_mode.set(data.get("hull_mode", "Côncavo (Auto)"))
        self.var_subline_mode.set(data.get("subline_mode", "Pontos cotados (seguro)"))
        self.var_skirt_type.set(data.get("skirt_type", "SolidBodyWithSkirt"))

        scale = UNIT_SCALES.get(self.var_unit.get(), 1.0)
        self.var_status.set(f"Restaurando sessão para {src.name}...")

        def task():
            dxf_to_load = src
            if src.suffix.lower() == ".dwg":
                dxf_to_load, _ = convert_dwg_to_dxf(src, self.oda_custom_path)
            curves, _, _ = load_curves_from_dxf(
                dxf_to_load,
                scale_to_m=scale,
                include_text_points=bool(self.var_include_text.get()),
                only_active_layers=bool(self.var_only_active_layers.get()),
            )
            return dxf_to_load, curves

        def done(res, err):
            if err:
                messagebox.showerror("Erro ao restaurar sessão", str(err))
                return
            dxf_path, curves = res
            self.loaded_dxf = dxf_path
            self.curves = curves
            self.selected_cids.clear()
            self.generated_meshes = []

            cats_raw = data.get("categories", {})
            if cats_raw:
                self.categories = {
                    name: Category(
                        name=name,
                        color=cfg.get("color", "#2ec4b6"),
                        z_offset=float(cfg.get("z_offset", 0.0)),
                        visible=bool(cfg.get("visible", True)),
                        include_in_mesh=bool(cfg.get("include_in_mesh", name not in ("Divisa / Lote", "Vegetação"))),
                    )
                    for name, cfg in cats_raw.items()
                }
            for cid_str, ov in data.get("curve_overrides", {}).items():
                cid = int(cid_str)
                if 0 <= cid < len(self.curves):
                    self.curves[cid].visible = bool(ov.get("visible", True))
                    self.curves[cid].category = ov.get("category", "Terreno Principal")

            self.master_cid = data.get("master_cid")
            self.master_z = float(data.get("master_z", 0.0))
            if self.master_cid is not None and 0 <= self.master_cid < len(self.curves):
                mc = self.curves[self.master_cid]
                self.var_master_info.set(f"Curva Mestre #{mc.cid} ({mc.layer}): Z orig = {self.master_z:.2f} m → Nível 0,00 m")
            else:
                self.var_master_info.set(f"Referência: Z orig = {self.master_z:.2f} m → Nível 0,00 m")

            cr = data.get("crop_rect")
            if cr and len(cr) == 4:
                self.apply_crop_rect(cr[0], cr[1], cr[2], cr[3])
            else:
                self._compute_world_bounds()
                self._reset_view_2d()
                self._refresh_category_tree()
                self._refresh_layer_tree()
                self._draw_3d()
            self.var_status.set(f"Sessão restaurada: {src.name} ({len(curves)} curvas).")

        self._run_bg(task, done)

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
