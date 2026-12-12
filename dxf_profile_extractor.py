"""Extrai o contorno exato (coordenadas + arcos) de rodapés a partir de arquivos DXF."""

import math
from pathlib import Path

import ezdxf


def _pt_key(p: tuple[float, float], tol: float = 0.02) -> tuple[float, float]:
    return (round(p[0] / tol) * tol, round(p[1] / tol) * tol)


def _arc_angle_from_dxf_arc(e) -> tuple[tuple[float, float], tuple[float, float], float]:
    """Retorna (start_pt, end_pt, arc_angle_rad) para uma entidade ARC do DXF.

    No DXF, ARC sempre vai no sentido anti-horário de start_angle até end_angle.
    """
    p1 = (float(e.start_point.x), float(e.start_point.y))
    p2 = (float(e.end_point.x), float(e.end_point.y))
    sa = math.radians(float(e.dxf.start_angle))
    ea = math.radians(float(e.dxf.end_angle))
    sweep = (ea - sa) % (2.0 * math.pi)
    if sweep == 0:
        sweep = 2.0 * math.pi
    return p1, p2, sweep


def _collect_segments(doc: ezdxf.document.Drawing) -> list[dict]:
    msp = doc.modelspace()
    segs: list[dict] = []

    for e in msp:
        etype = e.dxftype()
        layer = e.dxf.layer
        if etype == "LINE":
            p1 = (float(e.dxf.start.x), float(e.dxf.start.y))
            p2 = (float(e.dxf.end.x), float(e.dxf.end.y))
            if math.hypot(p1[0] - p2[0], p1[1] - p2[1]) > 1e-4:
                segs.append({"p1": p1, "p2": p2, "arc": 0.0, "layer": layer})
        elif etype == "ARC":
            p1, p2, sweep = _arc_angle_from_dxf_arc(e)
            if math.hypot(p1[0] - p2[0], p1[1] - p2[1]) > 1e-4:
                # Se percorrido de p1 -> p2, ângulo CCW é +sweep; no Archicad PolyArc,
                # arcAngle positivo curva para a direita do segmento p1->p2 (ou seja, -CCW).
                segs.append({"p1": p1, "p2": p2, "arc": -sweep, "layer": layer})
        elif etype == "LWPOLYLINE":
            pts = list(e.get_points("xyb"))
            n = len(pts)
            limit = n if e.closed else n - 1
            for i in range(limit):
                x1, y1, b1 = pts[i]
                x2, y2, _ = pts[(i + 1) % n]
                p1, p2 = (float(x1), float(y1)), (float(x2), float(y2))
                if math.hypot(p1[0] - p2[0], p1[1] - p2[1]) > 1e-4:
                    arc = -4.0 * math.atan(float(b1)) if abs(b1) > 1e-6 else 0.0
                    segs.append({"p1": p1, "p2": p2, "arc": arc, "layer": layer})
        elif etype == "POLYLINE" and not e.is_3d_polyline:
            verts = list(e.vertices)
            n = len(verts)
            limit = n if e.is_closed else n - 1
            for i in range(limit):
                v1, v2 = verts[i], verts[(i + 1) % n]
                p1 = (float(v1.dxf.location.x), float(v1.dxf.location.y))
                p2 = (float(v2.dxf.location.x), float(v2.dxf.location.y))
                b1 = float(getattr(v1.dxf, "bulge", 0.0) or 0.0)
                if math.hypot(p1[0] - p2[0], p1[1] - p2[1]) > 1e-4:
                    arc = -4.0 * math.atan(b1) if abs(b1) > 1e-6 else 0.0
                    segs.append({"p1": p1, "p2": p2, "arc": arc, "layer": layer})
        elif etype == "SPLINE":
            pts = [(float(p.x), float(p.y)) for p in e.flattening(0.1)]
            for i in range(len(pts) - 1):
                if math.hypot(pts[i][0] - pts[i + 1][0], pts[i][1] - pts[i + 1][1]) > 1e-4:
                    segs.append({"p1": pts[i], "p2": pts[i + 1], "arc": 0.0, "layer": layer})

    return segs


def _connected_components(segs: list[dict]) -> list[list[int]]:
    adj: dict[tuple[float, float], list[int]] = {}
    for i, s in enumerate(segs):
        adj.setdefault(_pt_key(s["p1"]), []).append(i)
        adj.setdefault(_pt_key(s["p2"]), []).append(i)

    visited: set[int] = set()
    comps: list[list[int]] = []
    for i in range(len(segs)):
        if i in visited:
            continue
        stack = [i]
        comp: list[int] = []
        while stack:
            cur = stack.pop()
            if cur in visited:
                continue
            visited.add(cur)
            comp.append(cur)
            for k in (_pt_key(segs[cur]["p1"]), _pt_key(segs[cur]["p2"])):
                for ni in adj.get(k, []):
                    if ni not in visited:
                        stack.append(ni)
        comps.append(comp)
    return comps


def _chain_component(segs: list[dict], comp: list[int]) -> tuple[list[tuple[float, float]], list[tuple[int, int, float]]]:
    """Extrai o contorno externo fechado de um componente usando regra de menor ângulo à direita (outer face walk)."""
    # Constrói grafo direcionado de meias-arestas entre vértices quantizados
    nodes: dict[tuple[float, float], tuple[float, float]] = {}
    adj: dict[tuple[float, float], list[tuple[tuple[float, float], float, tuple[float, float]]]] = {}
    for idx in comp:
        s = segs[idx]
        k1, k2 = _pt_key(s["p1"]), _pt_key(s["p2"])
        if k1 == k2:
            continue
        nodes.setdefault(k1, s["p1"])
        nodes.setdefault(k2, s["p2"])
        adj.setdefault(k1, []).append((k2, s["arc"], s["p2"]))
        adj.setdefault(k2, []).append((k1, -s["arc"], s["p1"]))

    if not nodes:
        return [], []

    # Vértice inicial extremo (menor x, depois menor y) pertence garantidamente ao contorno externo
    start_k = min(nodes.keys(), key=lambda k: (k[0], k[1]))
    # Escolhe a primeira aresta mais próxima do sentido anti-horário (maior ângulo a partir de -y)
    prev_angle = -math.pi / 2.0

    def edge_angle(k_from: tuple[float, float], k_to: tuple[float, float]) -> float:
        p1, p2 = nodes[k_from], nodes[k_to]
        return math.atan2(p2[1] - p1[1], p2[0] - p1[0])

    def turn_right_score(in_ang: float, out_ang: float) -> float:
        # Queremos o menor giro à esquerda (ou maior à direita) para manter o exterior à direita
        # Ângulo relativo no sentido horário a partir da direção reversa (in_ang + pi)
        rev = in_ang + math.pi
        diff = (rev - out_ang) % (2.0 * math.pi)
        if diff < 1e-6:
            diff = 2.0 * math.pi
        return diff

    coords: list[tuple[float, float]] = [nodes[start_k]]
    arcs: list[tuple[int, int, float]] = []
    cur_k = start_k
    visited_edges: set[tuple[tuple[float, float], tuple[float, float]]] = set()

    for _ in range(len(comp) * 2 + 10):
        candidates = adj.get(cur_k, [])
        if not candidates:
            break
        # Escolhe a próxima aresta pelo menor ângulo horário (mantém o exterior à direita -> contorno CCW)
        best = min(
            candidates,
            key=lambda c: (
                (cur_k, c[0]) in visited_edges,
                turn_right_score(prev_angle, edge_angle(cur_k, c[0])),
            ),
        )
        nxt_k, arc_val, _ = best
        if (cur_k, nxt_k) in visited_edges:
            break
        visited_edges.add((cur_k, nxt_k))
        prev_angle = edge_angle(cur_k, nxt_k)

        if nxt_k == start_k:
            if abs(arc_val) > 1e-5:
                arcs.append((len(coords) - 1, 0, arc_val))
            break

        beg_i = len(coords) - 1
        coords.append(nodes[nxt_k])
        end_i = len(coords) - 1
        if abs(arc_val) > 1e-5:
            arcs.append((beg_i, end_i, arc_val))
        cur_k = nxt_k

    return coords, arcs


def _edge_contact_length(coords: list[tuple[float, float]], axis: int, target_val: float, tol: float = 0.05) -> float:
    total = 0.0
    n = len(coords)
    for i in range(n):
        p1, p2 = coords[i], coords[(i + 1) % n]
        if abs(p1[axis] - target_val) <= tol and abs(p2[axis] - target_val) <= tol:
            total += math.hypot(p2[0] - p1[0], p2[1] - p1[1])
    return total


def extract_profile_from_dxf(
    dxf_path: Path,
    expected_height_mm: float,
    expected_thickness_mm: float,
) -> dict:
    """Extrai polygonCoordinates e polygonArcs (em metros) do DXF para o Archicad."""
    doc = ezdxf.readfile(str(dxf_path))
    segs = _collect_segments(doc)
    comps = _connected_components(segs)

    best_comp = None
    best_score = float("inf")
    best_dims = (0.0, 0.0)

    for comp in comps:
        if len(comp) < 4:
            continue
        pts = [segs[i]["p1"] for i in comp] + [segs[i]["p2"] for i in comp]
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        w, h = max(xs) - min(xs), max(ys) - min(ys)
        if w < 1.0 or h < 1.0:
            continue

        # Compara dimensões independente da orientação (em pé ou deitado)
        d_min, d_max = min(w, h), max(w, h)
        exp_min, exp_max = min(expected_thickness_mm, expected_height_mm), max(expected_thickness_mm, expected_height_mm)
        err = abs(d_min - exp_min) + abs(d_max - exp_max)
        if err < best_score:
            best_score = err
            best_comp = comp
            best_dims = (w, h)

    if best_comp is None or best_score > 5.0:
        raise ValueError(
            f"Contorno compatível com {expected_thickness_mm}x{expected_height_mm}mm "
            f"não encontrado em {dxf_path.name} (melhor: {best_dims}, erro={best_score:.2f}mm)"
        )

    coords, arcs = _chain_component(segs, best_comp)
    if len(coords) < 3:
        raise ValueError(f"Contorno com menos de 3 vértices em {dxf_path.name}")

    # 1. Rotacionar 90 graus se o perfil estiver deitado (w > h quando altura > espessura)
    xs = [p[0] for p in coords]
    ys = [p[1] for p in coords]
    w, h = max(xs) - min(xs), max(ys) - min(ys)
    if expected_height_mm > expected_thickness_mm and w > h:
        # Rotação 90 graus anti-horária: (x, y) -> (-y, x) preserva orientação dos arcos
        coords = [(-y, x) for x, y in coords]

    # 2. Normalizar para [0, w] x [0, h]
    xs = [p[0] for p in coords]
    ys = [p[1] for p in coords]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    coords = [(x - min_x, y - min_y) for x, y in coords]
    w = max_x - min_x
    h = max_y - min_y

    # 3. Garantir face da parede (mais reta) em x = 0
    left_len = _edge_contact_length(coords, 0, 0.0)
    right_len = _edge_contact_length(coords, 0, w)
    if right_len > left_len + 0.5:
        coords = [(w - x, y) for x, y in coords]
        arcs = [(b, e, -a) for b, e, a in arcs]

    # 4. Garantir base reta apoiada no piso em y = 0
    bot_len = _edge_contact_length(coords, 1, 0.0)
    top_len = _edge_contact_length(coords, 1, h)
    if top_len > bot_len + 0.5:
        coords = [(x, h - y) for x, y in coords]
        arcs = [(b, e, -a) for b, e, a in arcs]

    # Converter mm -> metros
    coords_m = [{"x": round(x / 1000.0, 5), "y": round(y / 1000.0, 5)} for x, y in coords]
    arcs_out = [
        {"begIndex": b, "endIndex": e, "arcAngle": round(a, 6)}
        for b, e, a in arcs
    ]

    return {
        "polygonCoordinates": coords_m,
        "polygonArcs": arcs_out or None,
        "width_mm": round(w, 2),
        "height_mm": round(h, 2),
    }


if __name__ == "__main__":
    import json

    cat_path = Path(__file__).parent / "catalogos" / "santa_luzia_rodapes.json"
    dxf_dir = Path(__file__).parent / "dxfs"
    data = json.loads(cat_path.read_text(encoding="utf-8"))
    for p in data["produtos"]:
        dxf = dxf_dir / f"{p['sku']}.dxf"
        if not dxf.exists():
            continue
        try:
            res = extract_profile_from_dxf(dxf, p["altura_mm"], p["espessura_mm"])
            n_arcs = len(res["polygonArcs"] or [])
            print(f"[OK] {p['sku']} {p['codigo']}: {len(res['polygonCoordinates'])} pts, {n_arcs} arcs, {res['width_mm']}x{res['height_mm']}mm")
        except Exception as ex:
            print(f"[ERRO] {p['sku']} {p['codigo']}: {ex}")
