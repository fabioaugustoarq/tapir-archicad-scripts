#!/usr/bin/env python3
"""
Script Tapir para Archicad: Cria uma Laje de Base CONTÍNUA em TODOS os pavimentos
considerando as Zonas para preencher a Laje.

Regras:
1. Em cada pavimento com Zonas, une todas as Zonas não selecionadas (incluindo
   os trechos de paredes internas entre elas) em uma única Laje de Base contínua.
2. Qualquer Zona que estiver SELECIONADA no momento da execução é considerada
   espaço vazio (sem laje): não é preenchida e, se estiver dentro da área da
   laje contínua, é subtraída como furo (hole).
3. A Laje de Base é aplicada em TODOS os pavimentos do projeto (GetStories).
   Se um pavimento não possuir Zonas próprias, utiliza o contorno contínuo do
   pavimento de referência mais próximo (ex.: Térreo).

Uso:
    python criar_laje_base_por_zonas.py
    python criar_laje_base_por_zonas.py --espessura 0.15 --deslocamento 0.0
    python criar_laje_base_por_zonas.py --dry-run
"""

import argparse
import json
import math
import urllib.error
import urllib.request
from collections import defaultdict


# ==============================================================================
# Cliente Tapir JSON API
# ==============================================================================

class TapirClient:
    def __init__(self, host: str = "127.0.0.1", port: int = 19723):
        self.url = f"http://{host}:{port}"

    def execute(self, command_name: str, parameters: dict | None = None) -> dict:
        payload = {
            "command": "API.ExecuteAddOnCommand",
            "parameters": {
                "addOnCommandId": {
                    "commandNamespace": "TapirCommand",
                    "commandName": command_name,
                },
                "addOnCommandParameters": parameters or {},
            },
        }
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except urllib.error.URLError as exc:
            raise RuntimeError(
                f"Não foi possível conectar ao Archicad/Tapir em {self.url}. "
                f"Verifique se o Archicad está aberto com o Tapir Add-On ativo. ({exc})"
            ) from exc

        if not body.get("succeeded", False):
            err = body.get("error", {})
            raise RuntimeError(
                f"Erro na API do Archicad ({command_name}): {err.get('message', body)}"
            )

        result = body.get("result", {})
        if "addOnCommandResponse" in result:
            return result["addOnCommandResponse"]
        return result


# ==============================================================================
# Utilitários Geométricos 2D
# ==============================================================================

def dist(p1: tuple[float, float], p2: tuple[float, float]) -> float:
    return math.hypot(p1[0] - p2[0], p1[1] - p2[1])


def polygon_signed_area(poly: list[tuple[float, float]]) -> float:
    area = 0.0
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        area += x1 * y2 - x2 * y1
    return 0.5 * area


def ensure_ccw(poly: list[tuple[float, float]]) -> list[tuple[float, float]]:
    if len(poly) >= 3 and polygon_signed_area(poly) < 0:
        return list(reversed(poly))
    return poly


def point_in_polygon(pt: tuple[float, float], poly: list[tuple[float, float]]) -> bool:
    x, y = pt
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > y) != (y2 > y):
            x_inter = (x2 - x1) * (y - y1) / (y2 - y1 + 1e-18) + x1
            if x < x_inter:
                inside = not inside
    return inside


def point_in_any_polygon(pt: tuple[float, float], polys: list[list[tuple[float, float]]]) -> bool:
    return any(point_in_polygon(pt, p) for p in polys)


def find_interior_point(poly: list[tuple[float, float]]) -> tuple[float, float] | None:
    n = len(poly)
    if n < 3:
        return None
    cx = sum(p[0] for p in poly) / n
    cy = sum(p[1] for p in poly) / n
    if point_in_polygon((cx, cy), poly):
        return (cx, cy)

    ccw = polygon_signed_area(poly) > 0
    for i in range(n):
        p0 = poly[(i - 1) % n]
        p1 = poly[i]
        p2 = poly[(i + 1) % n]
        cross = (p1[0] - p0[0]) * (p2[1] - p1[1]) - (p1[1] - p0[1]) * (p2[0] - p1[0])
        is_convex = cross > 1e-9 if ccw else cross < -1e-9
        if is_convex:
            cand = ((p0[0] + p1[0] + p2[0]) / 3.0, (p0[1] + p1[1] + p2[1]) / 3.0)
            if point_in_polygon(cand, poly):
                return cand
    return None


def segment_intersection_params(
    a1: tuple[float, float],
    a2: tuple[float, float],
    b1: tuple[float, float],
    b2: tuple[float, float],
) -> tuple[float, float] | None:
    x1, y1 = a1
    x2, y2 = a2
    x3, y3 = b1
    x4, y4 = b2
    denom = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
    if abs(denom) < 1e-10:
        return None
    t = ((x1 - x3) * (y3 - y4) - (y1 - y3) * (x3 - x4)) / denom
    u = -((x1 - x2) * (y1 - y3) - (y1 - y2) * (x1 - x3)) / denom
    if -1e-6 <= t <= 1.0 + 1e-6 and -1e-6 <= u <= 1.0 + 1e-6:
        return (max(0.0, min(1.0, t)), max(0.0, min(1.0, u)))
    return None


def point_on_segment_t(
    p: tuple[float, float],
    a: tuple[float, float],
    b: tuple[float, float],
    tol: float = 1e-5,
) -> float | None:
    vx, vy = b[0] - a[0], b[1] - a[1]
    len2 = vx * vx + vy * vy
    if len2 < 1e-12:
        return None
    t = ((p[0] - a[0]) * vx + (p[1] - a[1]) * vy) / len2
    if t < -1e-6 or t > 1.0 + 1e-6:
        return None
    proj = (a[0] + t * vx, a[1] + t * vy)
    if dist(p, proj) <= tol:
        return max(0.0, min(1.0, t))
    return None


# ==============================================================================
# União de Polígonos 2D para Formar Laje Contínua
# ==============================================================================

def union_polygons(
    polys: list[list[tuple[float, float]]],
    snap_tol: float = 1e-3,
) -> list[tuple[list[tuple[float, float]], list[list[tuple[float, float]]]]]:
    """
    Faz a união booleana 2D de uma lista de polígonos.
    Retorna uma lista de ilhas: [(contorno_externo_ccw, [furos_internos]), ...].
    """
    clean_polys = [ensure_ccw(p) for p in polys if len(p) >= 3 and abs(polygon_signed_area(p)) > 1e-4]
    if not clean_polys:
        return []
    if len(clean_polys) == 1:
        return [(clean_polys[0], [])]

    # Coleta todos os segmentos de todos os polígonos
    all_segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for p in clean_polys:
        n = len(p)
        for i in range(n):
            a, b = p[i], p[(i + 1) % n]
            if dist(a, b) > snap_tol:
                all_segs.append((a, b))

    # Divide cada segmento em todas as interseções e vértices colineares
    split_ts: list[list[float]] = [[0.0, 1.0] for _ in all_segs]
    for i in range(len(all_segs)):
        a1, a2 = all_segs[i]
        for j in range(i + 1, len(all_segs)):
            b1, b2 = all_segs[j]
            res = segment_intersection_params(a1, a2, b1, b2)
            if res is not None:
                t, u = res
                split_ts[i].append(t)
                split_ts[j].append(u)
            else:
                # Verifica sobreposição colinear (extremidades sobre o outro segmento)
                for pt in (b1, b2):
                    t = point_on_segment_t(pt, a1, a2, tol=snap_tol)
                    if t is not None:
                        split_ts[i].append(t)
                for pt in (a1, a2):
                    u = point_on_segment_t(pt, b1, b2, tol=snap_tol)
                    if u is not None:
                        split_ts[j].append(u)

    # Faz snap de nós e filtra apenas arestas de fronteira externa/interna da união
    nodes: list[tuple[float, float]] = []

    def get_node(pt: tuple[float, float]) -> int:
        for idx, npt in enumerate(nodes):
            if dist(pt, npt) <= snap_tol:
                return idx
        nodes.append(pt)
        return len(nodes) - 1

    directed_boundary_edges: set[tuple[int, int]] = set()
    seen_undirected: set[tuple[int, int]] = set()

    for i, (a1, a2) in enumerate(all_segs):
        ts = sorted(split_ts[i])
        dx, dy = a2[0] - a1[0], a2[1] - a1[1]
        for k in range(len(ts) - 1):
            t0, t1 = ts[k], ts[k + 1]
            if t1 - t0 < 1e-6:
                continue
            p0 = (a1[0] + t0 * dx, a1[1] + t0 * dy)
            p1 = (a1[0] + t1 * dx, a1[1] + t1 * dy)
            if dist(p0, p1) <= snap_tol:
                continue

            u = get_node(p0)
            v = get_node(p1)
            if u == v:
                continue
            undir = (min(u, v), max(u, v))
            if undir in seen_undirected:
                continue
            seen_undirected.add(undir)

            # Testa lado esquerdo e lado direito do ponto médio
            mx = 0.5 * (nodes[u][0] + nodes[v][0])
            my = 0.5 * (nodes[u][1] + nodes[v][1])
            ex = nodes[v][0] - nodes[u][0]
            ey = nodes[v][1] - nodes[u][1]
            elen = math.hypot(ex, ey)
            if elen < 1e-9:
                continue
            # Normal à esquerda (-ey, ex) e à direita (ey, -ex)
            eps = min(0.005, elen * 0.1)
            nx, ny = -ey / elen, ex / elen
            left_in = point_in_any_polygon((mx + eps * nx, my + eps * ny), clean_polys)
            right_in = point_in_any_polygon((mx - eps * nx, my - eps * ny), clean_polys)

            if left_in and not right_in:
                directed_boundary_edges.add((u, v))
            elif right_in and not left_in:
                directed_boundary_edges.add((v, u))

    # Reconstrói os ciclos fechados seguindo as arestas direcionadas
    out_adj: dict[int, list[int]] = defaultdict(list)
    for u, v in directed_boundary_edges:
        out_adj[u].append(v)

    used_edges: set[tuple[int, int]] = set()
    outer_loops: list[list[tuple[float, float]]] = []
    hole_loops: list[list[tuple[float, float]]] = []

    for u, v in sorted(directed_boundary_edges):
        if (u, v) in used_edges:
            continue
        loop_ids = [u]
        curr_u, curr_v = u, v
        while True:
            used_edges.add((curr_u, curr_v))
            if curr_v == u:
                break
            loop_ids.append(curr_v)
            candidates = [w for w in out_adj.get(curr_v, []) if (curr_v, w) not in used_edges]
            if not candidates:
                break
            if len(candidates) == 1:
                next_w = candidates[0]
            else:
                # Escolhe a curva mais à direita (para manter o interior sempre à esquerda)
                ang_in = math.atan2(nodes[curr_u][1] - nodes[curr_v][1], nodes[curr_u][0] - nodes[curr_v][0])
                next_w = min(
                    candidates,
                    key=lambda w: (math.atan2(nodes[w][1] - nodes[curr_v][1], nodes[w][0] - nodes[curr_v][0]) - ang_in) % (2 * math.pi),
                )
            curr_u, curr_v = curr_v, next_w
            if len(loop_ids) > len(nodes) + 5:
                break

        if len(loop_ids) >= 3:
            poly = [nodes[idx] for idx in loop_ids]
            area = polygon_signed_area(poly)
            if area > 1e-4:
                outer_loops.append(poly)
            elif area < -1e-4:
                hole_loops.append(list(reversed(poly)))

    # Associa cada furo ao contorno externo que o contém
    result: list[tuple[list[tuple[float, float]], list[list[tuple[float, float]]]]] = [
        (ol, []) for ol in outer_loops
    ]
    for hl in hole_loops:
        h_pt = find_interior_point(hl)
        if not h_pt:
            continue
        for ol, holes_list in result:
            if point_in_polygon(h_pt, ol):
                holes_list.append(hl)
                break

    return result


# ==============================================================================
# Ponte das Paredes Internas entre Zonas Preenchidas
# ==============================================================================

def build_bridging_wall_polygons(
    floor_walls: list[dict],
    fill_polys: list[list[tuple[float, float]]],
) -> list[list[tuple[float, float]]]:
    """
    Retorna retângulos para paredes internas que separam duas Zonas a preencher,
    garantindo que a Laje de Base seja contínua por baixo das paredes divisórias,
    sem invadir Zonas selecionadas (vazios) nem o exterior.
    """
    bridges = []
    for w in floor_walls:
        beg = w["beg"]
        end = w["end"]
        thk = max(0.05, float(w.get("thickness", 0.15)))
        dx, dy = end[0] - beg[0], end[1] - beg[1]
        length = math.hypot(dx, dy)
        if length < 0.05:
            continue

        ux, uy = dx / length, dy / length
        nx, ny = -uy, ux

        # Testa múltiplos pontos ao longo da parede: se houver zona preenchida
        # nos dois lados da parede, inclui a ponte da parede para unir as zonas.
        half_w = thk * 0.5 + 0.04
        sample_ts = (0.25, 0.5, 0.75)
        is_internal_bridge = False
        for t in sample_ts:
            px = beg[0] + t * dx
            py = beg[1] + t * dy
            side1 = point_in_any_polygon((px + half_w * nx, py + half_w * ny), fill_polys)
            side2 = point_in_any_polygon((px - half_w * nx, py - half_w * ny), fill_polys)
            if side1 and side2:
                is_internal_bridge = True
                break

        if is_internal_bridge:
            # Pequeno prolongamento longitudinal (+0.02m) para garantir sobreposição nos cantos
            ext = 0.02
            b0 = (beg[0] - ext * ux, beg[1] - ext * uy)
            e0 = (end[0] + ext * ux, end[1] + ext * uy)
            rect = [
                (b0[0] - half_w * nx, b0[1] - half_w * ny),
                (e0[0] - half_w * nx, e0[1] - half_w * ny),
                (e0[0] + half_w * nx, e0[1] + half_w * ny),
                (b0[0] + half_w * nx, b0[1] + half_w * ny),
            ]
            bridges.append(rect)
    return bridges


# ==============================================================================
# Extração de Dados das Zonas e Construção das Lajes Contínuas
# ==============================================================================

def get_zone_outline(zone_detail: dict) -> tuple[list[dict], list[dict], list[dict]]:
    det = zone_detail.get("details", {})
    coords = det.get("polygonCoordinates") or det.get("polygonOutline") or []
    arcs = det.get("polygonArcs") or []
    holes = det.get("holes") or []
    return coords, arcs, holes


def coords_to_tuples(coords: list[dict]) -> list[tuple[float, float]]:
    return [(float(c["x"]), float(c["y"])) for c in coords]


def tuples_to_coords(poly: list[tuple[float, float]]) -> list[dict]:
    return [{"x": round(p[0], 5), "y": round(p[1], 5)} for p in poly]


def normalize_hole_tuples(hole: dict) -> list[tuple[float, float]] | None:
    coords = hole.get("polygonOutline") or hole.get("polygonCoordinates")
    if not coords or len(coords) < 3:
        return None
    return coords_to_tuples(coords)


def build_continuous_slabs_for_floor(
    fill_zones: list[dict],
    void_zones: list[dict],
    floor_walls: list[dict],
) -> list[tuple[list[tuple[float, float]], list[list[tuple[float, float]]]]]:
    """
    Constrói os polígonos contínuos [(outer_poly, [holes]), ...] para um pavimento.
    """
    fill_polys = [coords_to_tuples(get_zone_outline(fz)[0]) for fz in fill_zones]
    bridge_polys = build_bridging_wall_polygons(floor_walls, fill_polys)
    islands = union_polygons(fill_polys + bridge_polys)

    # Furos originais das zonas preenchidas + zonas selecionadas (vazios)
    candidate_holes: list[list[tuple[float, float]]] = []
    for fz in fill_zones:
        _, _, f_holes = get_zone_outline(fz)
        for h in f_holes:
            ht = normalize_hole_tuples(h)
            if ht:
                candidate_holes.append(ht)

    for vz in void_zones:
        v_coords, _, _ = get_zone_outline(vz)
        v_poly = coords_to_tuples(v_coords)
        if len(v_poly) >= 3:
            candidate_holes.append(v_poly)

    # Associa cada furo à ilha contínua que o contém
    for h_poly in candidate_holes:
        h_pt = find_interior_point(h_poly)
        if not h_pt:
            continue
        for outer_poly, holes_list in islands:
            if point_in_polygon(h_pt, outer_poly):
                holes_list.append(h_poly)
                break

    return islands


def main():
    parser = argparse.ArgumentParser(
        description="Cria Laje de Base CONTÍNUA em todos os pavimentos a partir das Zonas (Zonas selecionadas viram vazio)."
    )
    parser.add_argument("--host", default="127.0.0.1", help="Host do Tapir (padrão: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=19723, help="Porta do Archicad/Tapir (padrão: 19723)")
    parser.add_argument("--espessura", type=float, default=0.15, help="Espessura da Laje de Base em metros (padrão: 0.15)")
    parser.add_argument(
        "--deslocamento",
        type=float,
        default=0.0,
        help="Deslocamento vertical do topo da laje em relação ao nível do pavimento (padrão: 0.0)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Apenas simula e exibe o resumo sem criar lajes")
    args = parser.parse_args()

    client = TapirClient(host=args.host, port=args.port)

    print("1. Lendo pavimentos, seleção atual, Zonas e Paredes do projeto...")
    stories_res = client.execute("GetStories")
    stories_list = sorted(stories_res.get("stories", []), key=lambda s: int(s["index"]))
    if not stories_list:
        print("Nenhum pavimento encontrado no projeto.")
        return

    sel_res = client.execute("GetSelectedElements")
    selected_guids = {
        el.get("elementId", {}).get("guid")
        for el in sel_res.get("elements", [])
        if el.get("elementId", {}).get("guid")
    }

    zones_res = client.execute("GetElementsByType", {"elementType": "Zone"})
    zone_ids = zones_res.get("elements", [])
    if not zone_ids:
        print("Nenhuma Zona encontrada no projeto.")
        return

    zone_details = client.execute(
        "GetDetailsOfElements",
        {"elements": zone_ids, "fields": ["elementId", "id", "floorIndex", "details"]},
    ).get("detailsOfElements", [])

    walls_res = client.execute("GetElementsByType", {"elementType": "Wall"})
    wall_ids = walls_res.get("elements", [])
    wall_details = []
    if wall_ids:
        wall_details = client.execute(
            "GetDetailsOfElements",
            {"elements": wall_ids, "fields": ["elementId", "floorIndex", "details"]},
        ).get("detailsOfElements", [])

    fill_zones_by_floor: dict[int, list[dict]] = defaultdict(list)
    void_zones_by_floor: dict[int, list[dict]] = defaultdict(list)
    for zd in zone_details:
        guid = zd.get("elementId", {}).get("guid", "")
        floor_idx = int(zd.get("floorIndex", 0))
        coords, _, _ = get_zone_outline(zd)
        if len(coords) < 3:
            continue
        if guid in selected_guids:
            void_zones_by_floor[floor_idx].append(zd)
        else:
            fill_zones_by_floor[floor_idx].append(zd)

    walls_by_floor: dict[int, list[dict]] = defaultdict(list)
    for wd in wall_details:
        det = wd.get("details", {})
        beg, end = det.get("begCoordinate"), det.get("endCoordinate")
        if not beg or not end:
            continue
        floor_idx = int(wd.get("floorIndex", 0))
        walls_by_floor[floor_idx].append({
            "beg": (float(beg["x"]), float(beg["y"])),
            "end": (float(end["x"]), float(end["y"])),
            "thickness": float(det.get("thickness") or 0.15),
        })

    # Calcula geometria contínua para os pavimentos que têm Zonas
    islands_by_floor: dict[int, list] = {}
    for floor_idx in sorted(fill_zones_by_floor.keys()):
        islands_by_floor[floor_idx] = build_continuous_slabs_for_floor(
            fill_zones_by_floor[floor_idx],
            void_zones_by_floor.get(floor_idx, []),
            walls_by_floor.get(floor_idx, []),
        )

    if not islands_by_floor:
        print("Nenhuma Zona válida para preencher Laje de Base (todas selecionadas ou vazias).")
        return

    # Aplica em TODOS os pavimentos (se um pavimento não tiver Zonas próprias,
    # herda o contorno do pavimento com Zonas mais próximo abaixo dele ou o primeiro disponível)
    available_floors = sorted(islands_by_floor.keys())
    slabs_to_create = []

    print(f"2. Gerando Laje de Base contínua para todos os {len(stories_list)} pavimento(s)...")
    for st in stories_list:
        floor_idx = int(st["index"])
        story_name = st.get("name", f"Pavimento {floor_idx}")
        story_level = float(st.get("level", 0.0))
        slab_level = story_level + args.deslocamento

        if floor_idx in islands_by_floor:
            islands = islands_by_floor[floor_idx]
            src_info = f"{len(fill_zones_by_floor[floor_idx])} zona(s) próprias, {len(void_zones_by_floor.get(floor_idx, []))} vazio(s)"
        else:
            # Herda do pavimento mais próximo abaixo (ou do menor pavimento com zonas)
            below = [f for f in available_floors if f < floor_idx]
            ref_floor = below[-1] if below else available_floors[0]
            islands = islands_by_floor[ref_floor]
            src_info = f"sem zonas próprias -> usando contorno do pavimento {ref_floor}"

        print(f"  - [{floor_idx}] {story_name} (cota {story_level:.2f} m): {len(islands)} laje(s) contínua(s) ({src_info})")

        for idx, (outer_poly, holes_list) in enumerate(islands, start=1):
            slab_data = {
                "id": f"Laje-Base-P{floor_idx}" if len(islands) == 1 else f"Laje-Base-P{floor_idx}-{idx}",
                "floorIndex": floor_idx,
                "level": round(slab_level, 5),
                "thickness": args.espessura,
                "structureType": "Basic",
                "referencePlaneLocation": "Top",
                "polygonCoordinates": tuples_to_coords(outer_poly),
            }
            if holes_list:
                slab_data["holes"] = [
                    {"polygonOutline": tuples_to_coords(h)} for h in holes_list
                ]
            slabs_to_create.append(slab_data)

    print("\n=== RESUMO ===")
    print(f"- Pavimentos processados                       : {len(stories_list)}")
    print(f"- Zonas selecionadas (espaço vazio / sem laje) : {sum(len(v) for v in void_zones_by_floor.values())}")
    print(f"- Lajes de Base contínuas a criar              : {len(slabs_to_create)}")

    if args.dry_run:
        print("(Modo --dry-run ativo: nenhuma laje foi criada no Archicad)")
        return

    res = client.execute("CreateSlabs", {"slabsData": slabs_to_create})
    created_ok = 0
    errors = []
    for i, item in enumerate(res.get("executionResults", [])):
        if item.get("success"):
            created_ok += 1
        else:
            err_msg = item.get("error", {}).get("message", "Erro desconhecido")
            errors.append((slabs_to_create[i]["id"], err_msg))

    print(f"- Lajes criadas com sucesso                    : {created_ok}")
    if errors:
        print(f"- Falhas                                       : {len(errors)}")
        for sid, msg in errors:
            print(f"    [{sid}] {msg}")


if __name__ == "__main__":
    main()
