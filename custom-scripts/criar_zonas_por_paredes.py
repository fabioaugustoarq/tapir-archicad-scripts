#!/usr/bin/env python3
"""
Script Tapir para Archicad: Cria Zonas automaticamente a partir das Paredes.

Funcionalidades:
1. Lê todas as Paredes e Zonas existentes no projeto via Tapir JSON API.
2. Por pavimento, divide paredes em interseções (T e X) e faz snap de vértices próximos.
3. Extrai todos os ambientes fechados (faces mínimas do grafo planar).
4. Ignora ambientes que já possuem uma Zona.
5. Cria novas Zonas nos ambientes fechados sem Zona (usando posicionamento automático
   com allowOverlap=False para evitar diálogos modais).
6. Identifica e lista possíveis contornos abertos (pontas soltas e arestas fora de ciclos)
   para revisão no Archicad.

Uso:
    python criar_zonas_por_paredes.py
    python criar_zonas_por_paredes.py --port 19723 --tol 0.02 --prefixo "Amb"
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


def segment_intersection(
    a1: tuple[float, float],
    a2: tuple[float, float],
    b1: tuple[float, float],
    b2: tuple[float, float],
    eps: float = 1e-6,
) -> tuple[float, float] | None:
    """Retorna ponto de interseção entre os segmentos a1-a2 e b1-b2, ou None."""
    x1, y1 = a1
    x2, y2 = a2
    x3, y3 = b1
    x4, y4 = b2

    denom = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
    if abs(denom) < 1e-10:
        return None

    t = ((x1 - x3) * (y3 - y4) - (y1 - y3) * (x3 - x4)) / denom
    u = -((x1 - x2) * (y1 - y3) - (y1 - y2) * (x1 - x3)) / denom

    if -eps <= t <= 1.0 + eps and -eps <= u <= 1.0 + eps:
        t = max(0.0, min(1.0, t))
        return (x1 + t * (x2 - x1), y1 + t * (y2 - y1))
    return None


def point_to_segment_projection(
    p: tuple[float, float],
    a: tuple[float, float],
    b: tuple[float, float],
) -> tuple[float, tuple[float, float], float]:
    """Retorna (distância, ponto projetado, parâmetro t em [0,1])."""
    vx, vy = b[0] - a[0], b[1] - a[1]
    len2 = vx * vx + vy * vy
    if len2 < 1e-12:
        return dist(p, a), a, 0.0
    t = ((p[0] - a[0]) * vx + (p[1] - a[1]) * vy) / len2
    t_clamped = max(0.0, min(1.0, t))
    proj = (a[0] + t_clamped * vx, a[1] + t_clamped * vy)
    return dist(p, proj), proj, t_clamped


def polygon_signed_area(poly: list[tuple[float, float]]) -> float:
    area = 0.0
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        area += x1 * y2 - x2 * y1
    return 0.5 * area


def point_in_polygon(pt: tuple[float, float], poly: list[tuple[float, float]]) -> bool:
    """Teste Ray-Casting para ponto dentro de polígono."""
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


def find_interior_point(poly: list[tuple[float, float]]) -> tuple[float, float] | None:
    """
    Encontra um ponto garantidamente interno ao polígono (funciona inclusive
    para ambientes em L, U ou outros polígonos côncavos).
    """
    n = len(poly)
    if n < 3:
        return None

    # 1. Tenta o centroide simples primeiro (funciona para polígonos convexos)
    cx = sum(p[0] for p in poly) / n
    cy = sum(p[1] for p in poly) / n
    if point_in_polygon((cx, cy), poly):
        return (cx, cy)

    # 2. Fallback para polígonos côncavos: usa a normal interna da menor aresta ou centro de orelha
    area = polygon_signed_area(poly)
    ccw = area > 0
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

    # 3. Grade de varredura dentro do bounding box como último recurso
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    for gx in range(1, 10):
        for gy in range(1, 10):
            cand = (min_x + (max_x - min_x) * gx / 10.0, min_y + (max_y - min_y) * gy / 10.0)
            if point_in_polygon(cand, poly):
                return cand
    return None


# ==============================================================================
# Grafo Planar e Extração de Ambientes Fechados
# ==============================================================================

def build_planar_graph(
    walls: list[dict],
    snap_tol: float = 0.02,
):
    """
    Constrói um grafo planar a partir das paredes:
    - Divide segmentos em interseções (cruzamentos e encontros em T).
    - Faz snap de vértices dentro de `snap_tol`.
    Retorna:
      nodes: list[(x, y)]
      adj: dict[u -> list[v]]
      edge_walls: dict[(u, v) -> set[wall_label]]
    """
    raw_segments = []
    for w in walls:
        p1 = (float(w["beg"][0]), float(w["beg"][1]))
        p2 = (float(w["end"][0]), float(w["end"][1]))
        if dist(p1, p2) < snap_tol:
            continue
        raw_segments.append((p1, p2, w["label"]))

    # Coleta pontos de divisão (extremos + interseções + T-junctions)
    split_points: list[list[tuple[float, float]]] = [[] for _ in raw_segments]
    for i, (a1, a2, _) in enumerate(raw_segments):
        split_points[i].append(a1)
        split_points[i].append(a2)

    for i in range(len(raw_segments)):
        a1, a2, _ = raw_segments[i]
        for j in range(i + 1, len(raw_segments)):
            b1, b2, _ = raw_segments[j]
            inter = segment_intersection(a1, a2, b1, b2, eps=1e-4)
            if inter is not None:
                split_points[i].append(inter)
                split_points[j].append(inter)
            else:
                # Verifica encontros em T dentro de snap_tol
                for pt in (b1, b2):
                    d, proj, _ = point_to_segment_projection(pt, a1, a2)
                    if d <= snap_tol:
                        split_points[i].append(proj)
                for pt in (a1, a2):
                    d, proj, _ = point_to_segment_projection(pt, b1, b2)
                    if d <= snap_tol:
                        split_points[j].append(proj)

    # Faz snap global dos nós
    nodes: list[tuple[float, float]] = []

    def get_node_id(pt: tuple[float, float]) -> int:
        for idx, npt in enumerate(nodes):
            if dist(pt, npt) <= snap_tol:
                return idx
        nodes.append(pt)
        return len(nodes) - 1

    edges: set[tuple[int, int]] = set()
    edge_walls: dict[tuple[int, int], set[str]] = defaultdict(set)

    for i, (a1, a2, label) in enumerate(raw_segments):
        pts = split_points[i]
        # Ordena ao longo do segmento
        dx, dy = a2[0] - a1[0], a2[1] - a1[1]
        len2 = dx * dx + dy * dy
        pts_sorted = sorted(pts, key=lambda p: ((p[0] - a1[0]) * dx + (p[1] - a1[1]) * dy) / len2)

        node_seq = [get_node_id(p) for p in pts_sorted]
        for k in range(len(node_seq) - 1):
            u, v = node_seq[k], node_seq[k + 1]
            if u == v:
                continue
            key = (min(u, v), max(u, v))
            edges.add(key)
            edge_walls[key].add(label)

    adj: dict[int, list[int]] = defaultdict(list)
    for u, v in edges:
        adj[u].append(v)
        adj[v].append(u)

    return nodes, adj, edge_walls


def extract_closed_rooms_and_open_issues(
    nodes: list[tuple[float, float]],
    adj: dict[int, list[int]],
    edge_walls: dict[tuple[int, int], set[str]],
    min_area: float = 0.25,
):
    """
    Usa half-edge traversal no grafo planar para extrair:
    - rooms: lista de polígonos fechados [(x, y), ...] (apenas faces internas, área > min_area)
    - dangling_nodes: nós com grau == 1 (pontas soltas / contornos abertos)
    - open_edges: arestas que não fecham nenhum ambiente (pontes ou rabichos)
    """
    # Ordena vizinhos por ângulo em torno de cada nó (sentido anti-horário)
    sorted_neighbors: dict[int, list[int]] = {}
    for u, nbrs in adj.items():
        ux, uy = nodes[u]
        sorted_neighbors[u] = sorted(
            nbrs,
            key=lambda v: math.atan2(nodes[v][1] - uy, nodes[v][0] - ux),
        )

    visited_half_edges: set[tuple[int, int]] = set()
    rooms: list[list[tuple[float, float]]] = []
    edge_face_count: dict[tuple[int, int], int] = defaultdict(int)

    for u, nbrs in sorted_neighbors.items():
        for v in nbrs:
            if (u, v) in visited_half_edges:
                continue

            cycle_nodes: list[int] = []
            curr_u, curr_v = u, v
            valid_cycle = True

            while True:
                if (curr_u, curr_v) in visited_half_edges:
                    valid_cycle = False
                    break
                visited_half_edges.add((curr_u, curr_v))
                cycle_nodes.append(curr_u)

                # Próxima meia-aresta: ao chegar em curr_v vindo de curr_u,
                # pega a próxima aresta no sentido horário (índice anterior na lista CCW)
                v_nbrs = sorted_neighbors.get(curr_v, [])
                if not v_nbrs:
                    valid_cycle = False
                    break
                idx = v_nbrs.index(curr_u)
                next_w = v_nbrs[(idx - 1) % len(v_nbrs)]
                curr_u, curr_v = curr_v, next_w

                if curr_u == u and curr_v == v:
                    break
                if len(cycle_nodes) > len(nodes) * 2 + 5:
                    valid_cycle = False
                    break

            if not valid_cycle or len(cycle_nodes) < 3:
                continue

            # Verifica se não é um caminho degenerado (ida e volta na mesma aresta)
            if len(set(cycle_nodes)) < 3:
                continue

            poly = [nodes[nid] for nid in cycle_nodes]
            area = polygon_signed_area(poly)

            # Face interna tem área positiva (CCW) e >= min_area;
            # a face externa infinita tem área negativa.
            if area >= min_area:
                rooms.append(poly)
                for k in range(len(cycle_nodes)):
                    a = cycle_nodes[k]
                    b = cycle_nodes[(k + 1) % len(cycle_nodes)]
                    edge_face_count[(min(a, b), max(a, b))] += 1

    # Pontas soltas (grau 1) e arestas sem nenhuma face interna fechada
    dangling_nodes = []
    for u, nbrs in adj.items():
        if len(nbrs) == 1:
            v = nbrs[0]
            key = (min(u, v), max(u, v))
            dangling_nodes.append({
                "coord": nodes[u],
                "walls": sorted(edge_walls.get(key, set())),
            })

    open_edges = []
    for key, walls_set in edge_walls.items():
        if edge_face_count.get(key, 0) == 0:
            open_edges.append({
                "p1": nodes[key[0]],
                "p2": nodes[key[1]],
                "walls": sorted(walls_set),
            })

    return rooms, dangling_nodes, open_edges


# ==============================================================================
# Verificação de Zonas Existentes e Criação via Tapir
# ==============================================================================

def get_zone_polygon(zone_detail: dict) -> list[tuple[float, float]]:
    det = zone_detail.get("details", {})
    coords = det.get("polygonCoordinates") or det.get("polygonOutline") or []
    return [(float(c["x"]), float(c["y"])) for c in coords]


def point_belongs_to_existing_zone(
    pt: tuple[float, float],
    existing_zones_on_floor: list[dict],
) -> dict | None:
    """Retorna a Zona existente que contém `pt`, ou None."""
    for z in existing_zones_on_floor:
        poly = get_zone_polygon(z)
        if len(poly) >= 3 and point_in_polygon(pt, poly):
            return z
        stamp = z.get("details", {}).get("stampPosition")
        if stamp and dist(pt, (float(stamp["x"]), float(stamp["y"]))) < 0.2:
            return z
    return None


def main():
    parser = argparse.ArgumentParser(
        description="Cria Zonas no Archicad a partir de ambientes fechados por Paredes via Tapir."
    )
    parser.add_argument("--host", default="127.0.0.1", help="Host do Tapir (padrão: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=19723, help="Porta do Archicad/Tapir (padrão: 19723)")
    parser.add_argument("--tol", type=float, default=0.02, help="Tolerância de snap entre paredes em metros (padrão: 0.02)")
    parser.add_argument("--min-area", type=float, default=0.25, help="Área mínima de ambiente em m² (padrão: 0.25)")
    parser.add_argument("--prefixo", default="Ambiente", help="Prefixo do nome das Zonas criadas")
    parser.add_argument("--dry-run", action="store_true", help="Apenas analisa e lista, sem criar Zonas no Archicad")
    args = parser.parse_args()

    client = TapirClient(host=args.host, port=args.port)

    print("1. Buscando Paredes e Zonas existentes no Archicad...")
    walls_res = client.execute("GetElementsByType", {"elementType": "Wall"})
    wall_ids = walls_res.get("elements", [])

    zones_res = client.execute("GetElementsByType", {"elementType": "Zone"})
    zone_ids = zones_res.get("elements", [])

    if not wall_ids:
        print("Nenhuma parede encontrada no projeto.")
        return

    wall_details = client.execute(
        "GetDetailsOfElements",
        {"elements": wall_ids, "fields": ["elementId", "id", "floorIndex", "details"]},
    ).get("detailsOfElements", [])

    existing_zone_details = []
    if zone_ids:
        existing_zone_details = client.execute(
            "GetDetailsOfElements",
            {"elements": zone_ids, "fields": ["elementId", "id", "floorIndex", "details"]},
        ).get("detailsOfElements", [])

    # Agrupa paredes e zonas por pavimento (floorIndex)
    walls_by_floor: dict[int, list[dict]] = defaultdict(list)
    for wd in wall_details:
        det = wd.get("details", {})
        beg = det.get("begCoordinate")
        end = det.get("endCoordinate")
        if not beg or not end:
            continue
        floor_idx = int(wd.get("floorIndex", 0))
        guid = wd.get("elementId", {}).get("guid", "")
        elem_id = wd.get("id") or guid[:8]
        walls_by_floor[floor_idx].append({
            "guid": guid,
            "label": elem_id,
            "beg": (beg["x"], beg["y"]),
            "end": (end["x"], end["y"]),
        })

    zones_by_floor: dict[int, list[dict]] = defaultdict(list)
    for zd in existing_zone_details:
        floor_idx = int(zd.get("floorIndex", 0))
        zones_by_floor[floor_idx].append(zd)

    zones_to_create = []
    total_rooms = 0
    ignored_existing = 0
    all_open_issues = []

    print(f"2. Analisando {len(wall_details)} paredes em {len(walls_by_floor)} pavimento(s)...")
    for floor_idx in sorted(walls_by_floor.keys()):
        floor_walls = walls_by_floor[floor_idx]
        floor_zones = zones_by_floor.get(floor_idx, [])

        nodes, adj, edge_walls = build_planar_graph(floor_walls, snap_tol=args.tol)
        rooms, dangling_nodes, open_edges = extract_closed_rooms_and_open_issues(
            nodes, adj, edge_walls, min_area=args.min_area
        )

        total_rooms += len(rooms)
        if dangling_nodes or open_edges:
            all_open_issues.append((floor_idx, dangling_nodes, open_edges))

        room_counter = 1
        for poly in rooms:
            pt = find_interior_point(poly)
            if pt is None:
                continue

            existing = point_belongs_to_existing_zone(pt, floor_zones)
            if existing is not None:
                ignored_existing += 1
                continue

            area_est = polygon_signed_area(poly)
            zones_to_create.append({
                "floorIndex": floor_idx,
                "name": f"{args.prefixo} {room_counter:02d}",
                "numberStr": f"{floor_idx}.{room_counter:02d}",
                "stampPosition": {"x": round(pt[0], 4), "y": round(pt[1], 4)},
                "allowOverlap": False,
                "geometry": {
                    "referencePosition": {"x": round(pt[0], 4), "y": round(pt[1], 4)},
                },
                "_area_est": area_est,
            })
            room_counter += 1

    print("\n=== RESUMO DA ANÁLISE ===")
    print(f"- Ambientes fechados detectados : {total_rooms}")
    print(f"- Já possuíam Zona (ignorados)  : {ignored_existing}")
    print(f"- Novas Zonas a criar           : {len(zones_to_create)}")

    created_count = 0
    failed_zones = []
    if zones_to_create and not args.dry_run:
        payload_zones = [
            {k: v for k, v in z.items() if not k.startswith("_")}
            for z in zones_to_create
        ]
        res = client.execute("CreateZones", {"zonesData": payload_zones})
        for idx, item in enumerate(res.get("executionResults", [])):
            if item.get("success"):
                created_count += 1
            else:
                z = zones_to_create[idx]
                err_msg = item.get("error", {}).get("message", "Erro desconhecido")
                failed_zones.append((z["floorIndex"], z["geometry"]["referencePosition"], err_msg))

        print(f"- Zonas criadas com sucesso     : {created_count}")
        if failed_zones:
            print(f"- Falhas ao criar Zona          : {len(failed_zones)}")
            for fl, pos, msg in failed_zones:
                print(f"    [Pavimento {fl}] ({pos['x']:.2f}, {pos['y']:.2f}): {msg}")
    elif args.dry_run:
        print("(Modo --dry-run ativo: nenhuma Zona foi criada no Archicad)")

    # Relatório de possíveis contornos abertos para revisão
    print("\n=== POSSÍVEIS CONTORNOS ABERTOS PARA REVISÃO ===")
    if not all_open_issues:
        print("Nenhum contorno aberto ou ponta solta detectada.")
    else:
        for floor_idx, dangling, open_edges in all_open_issues:
            print(f"\nPavimento {floor_idx}:")
            if dangling:
                print(f"  Pontas soltas (vértices sem fechamento): {len(dangling)}")
                for d in dangling:
                    cx, cy = d["coord"]
                    w_list = ", ".join(d["walls"])
                    print(f"    - Ponto ({cx:.2f}, {cy:.2f}) | Parede(s): {w_list}")
            if open_edges:
                print(f"  Trechos de parede fora de ciclos fechados: {len(open_edges)}")
                for e in open_edges:
                    p1, p2 = e["p1"], e["p2"]
                    w_list = ", ".join(e["walls"])
                    print(
                        f"    - ({p1[0]:.2f}, {p1[1]:.2f}) -> ({p2[0]:.2f}, {p2[1]:.2f}) | Parede(s): {w_list}"
                    )


if __name__ == "__main__":
    main()
