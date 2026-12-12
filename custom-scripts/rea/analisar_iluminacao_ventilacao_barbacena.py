"""Analisador de Iluminacao e Ventilacao - SEMOP Barbacena/MG (Tapir + Archicad 29)
Baseado na Lei Municipal n. 3.247/1995 (Codigo de Obras) e Decreto n. 4.441/1999 (Art. 2o):
- Permanencia Prolongada (salas, quartos, escritorios, etc.): minimo 1/6 da area do piso.
- Utilizacao Transitoria (banheiros, cozinhas, areas de servico, circulacoes, etc.): minimo 1/8 da area do piso.
- Minimo absoluto para qualquer abertura de ventilacao/iluminacao: 0,48 m2.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import sys
import unicodedata
import urllib.error
import urllib.request
from typing import Any

DEFAULT_PORT = int(os.environ.get("ARCHICAD_PORT", "19723"))
MIN_ABSOLUTE_AREA = 0.48  # Decreto 4.441/99, Art. 2o, paragrafo unico

PROLONGED_KEYWORDS = (
    "sala", "quarto", "dorm", "suite", "escritorio", "home office",
    "studio", "estudio", "estar", "jantar", "tv", "biblioteca", "atelier",
    "consultorio", "loja", "salao", "copa",
)
TRANSITORY_KEYWORDS = (
    "banheiro", "bwc", "wc", "lavabo", "sanitario", "cozinha", "servico",
    "lavanderia", "despensa", "deposito", "circulacao", "corredor", "hall",
    "garagem", "closet", "vestibulo", "escada", "abrigo",
)
EXEMPT_KEYWORDS = (
    "externo", "jardim", "quintal", "terreno", "lote", "varanda aberta",
    "sacada", "terraco", "beiral", "vazio", "shaft", "tecnico",
)


def _post_json(url: str, payload: dict[str, Any], timeout: float = 30.0) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def find_active_port(preferred_port: int | None = None) -> int:
    candidates = [p for p in ([preferred_port, DEFAULT_PORT] + list(range(19723, 19731))) if p is not None]
    for port in dict.fromkeys(candidates):
        try:
            if _post_json(f"http://127.0.0.1:{port}", {"command": "API.IsAlive"}, timeout=1.0).get("succeeded"):
                return port
        except Exception:
            continue
    return preferred_port or DEFAULT_PORT


def run_tapir(command_name: str, parameters: dict[str, Any] | None = None, port: int | None = None) -> dict[str, Any]:
    url = f"http://127.0.0.1:{port if port is not None else find_active_port()}"
    payload = {
        "command": "API.ExecuteAddOnCommand",
        "parameters": {
            "addOnCommandId": {"commandNamespace": "TapirCommand", "commandName": command_name},
            "addOnCommandParameters": parameters or {},
        },
    }
    try:
        body = _post_json(url, payload, timeout=30.0)
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Nao foi possivel conectar ao Archicad/Tapir em {url}. ({exc})") from exc
    if not body.get("succeeded", False):
        err = body.get("error", {})
        raise RuntimeError(f"Erro no Tapir ({command_name}): {err.get('message', body)}")
    result = body.get("result", {})
    return result.get("addOnCommandResponse", result)


def get_guid(item: Any) -> str:
    if not isinstance(item, dict):
        return ""
    if isinstance(item.get("guid"), str):
        return item["guid"]
    eid = item.get("elementId")
    if isinstance(eid, dict):
        if isinstance(eid.get("guid"), str):
            return eid["guid"]
        inner = eid.get("elementId")
        if isinstance(inner, dict) and isinstance(inner.get("guid"), str):
            return inner["guid"]
    return ""


def make_element_id(guid: str) -> dict[str, dict[str, str]]:
    return {"elementId": {"guid": guid}}


def get_details(elements: list[dict[str, Any]] | None, fields: list[str] | None = None) -> list[dict[str, Any]]:
    clean = [make_element_id(get_guid(el)) for el in (elements or []) if get_guid(el)]
    if not clean:
        return []
    params = {"elements": clean, "fields": fields or ["elementId", "type", "id", "floorIndex", "details"]}
    return run_tapir("GetDetailsOfElements", params).get("detailsOfElements") or []


def get_details_by_type(element_type: str, fields: list[str] | None = None) -> list[dict[str, Any]]:
    params = {"filter": {"types": [element_type]}, "fields": fields or ["elementId", "type", "id", "floorIndex", "details"]}
    return run_tapir("GetDetailsOfElements", params).get("detailsOfElements") or []


def get_selected_zones() -> list[dict[str, Any]]:
    elements = run_tapir("GetSelectedElements", {}).get("elements") or []
    if not elements:
        return []
    return [
        make_element_id(get_guid(it))
        for it in get_details(elements, fields=["elementId", "type"])
        if it.get("type") == "Zone" and get_guid(it)
    ]


def _normalize_text(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in nfkd if not unicodedata.combining(c)).lower().strip()


def classify_zone(zone_name: str) -> str:
    """Classifica o ambiente em 'Prolongada (1/6)', 'Transitoria (1/8)' ou 'Isento'."""
    norm = _normalize_text(zone_name)
    if any(k in norm for k in EXEMPT_KEYWORDS):
        return "Isento"
    if any(k in norm for k in TRANSITORY_KEYWORDS):
        return "Transitoria (1/8)"
    if any(k in norm for k in PROLONGED_KEYWORDS):
        return "Prolongada (1/6)"
    # Padrao conservador para ambientes nao reconhecidos: 1/6
    return "Prolongada (1/6)"


def _polygon_area_2d(coords: list[dict[str, Any]]) -> float:
    if len(coords) < 3:
        return 0.0
    area = 0.0
    n = len(coords)
    for i in range(n):
        x1, y1 = float(coords[i]["x"]), float(coords[i]["y"])
        x2, y2 = float(coords[(i + 1) % n]["x"]), float(coords[(i + 1) % n]["y"])
        area += x1 * y2 - x2 * y1
    return abs(area) * 0.5


def _point_to_polygon_dist(px: float, py: float, poly: list[tuple[float, float]]) -> float:
    if len(poly) < 3:
        return 1e9
    # Verifica se esta dentro primeiro
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > py) != (y2 > py):
            x_int = (x2 - x1) * (py - y1) / (y2 - y1 + 1e-18) + x1
            if px < x_int:
                inside = not inside
    if inside:
        return 0.0

    min_d = 1e9
    for i in range(n):
        ax, ay = poly[i]
        bx, by = poly[(i + 1) % n]
        vx, vy = bx - ax, by - ay
        l2 = vx * vx + vy * vy
        t = 0.0 if l2 < 1e-12 else max(0.0, min(1.0, ((px - ax) * vx + (py - ay) * vy) / l2))
        d = math.hypot(px - (ax + t * vx), py - (ay + t * vy))
        if d < min_d:
            min_d = d
    return min_d


def _get_zone_areas(zone_ids: list[dict[str, Any]], zone_details: list[dict[str, Any]]) -> dict[str, float]:
    areas: dict[str, float] = {}
    try:
        q_res = run_tapir("GetQuantitiesOfElements", {"elements": zone_ids, "calculateInOneCall": True})
        for z_id, q_item in zip(zone_ids, q_res.get("quantitiesOfElements") or []):
            guid = get_guid(z_id)
            if not guid or not isinstance(q_item, dict):
                continue
            for key in ("area", "measuredArea", "calculatedArea", "netArea"):
                val = q_item.get(key)
                if val is not None and float(val) > 0:
                    areas[guid] = float(val)
                    break
    except Exception:
        pass

    for item in zone_details:
        guid = get_guid(item)
        if not guid or guid in areas:
            continue
        d = item.get("details", {})
        for key in ("area", "measuredArea", "calculatedArea"):
            if d.get(key) is not None and float(d[key]) > 0:
                areas[guid] = float(d[key])
                break
        if guid not in areas:
            coords = d.get("polygonOutline") or d.get("polygonCoordinates") or []
            areas[guid] = _polygon_area_2d(coords)
    return areas


def _compute_opening_positions(openings: list[dict[str, Any]]) -> dict[str, tuple[float, float, int]]:
    """Calcula a posicao 2D (x, y, floorIndex) de cada janela/porta a partir da parede dona."""
    wall_ids = []
    seen = set()
    for op in openings:
        owner_guid = (op.get("details", {}).get("ownerElementId") or {}).get("guid")
        if owner_guid and owner_guid not in seen:
            seen.add(owner_guid)
            wall_ids.append(make_element_id(owner_guid))

    wall_map = {get_guid(w): w for w in get_details(wall_ids) if get_guid(w)}
    positions: dict[str, tuple[float, float, int]] = {}
    for op in openings:
        guid = get_guid(op)
        d = op.get("details", {})
        owner_guid = (d.get("ownerElementId") or {}).get("guid")
        w_item = wall_map.get(owner_guid)
        if not guid or not w_item:
            continue
        wd = w_item.get("details", {})
        beg, end = wd.get("begCoordinate"), wd.get("endCoordinate")
        if not beg or not end:
            continue
        w_len = math.hypot(end["x"] - beg["x"], end["y"] - beg["y"])
        if w_len < 1e-4:
            continue
        ux = (end["x"] - beg["x"]) / w_len
        uy = (end["y"] - beg["y"]) / w_len
        off = float(d.get("centerOffset", 0.0))
        positions[guid] = (beg["x"] + ux * off, beg["y"] + uy * off, int(w_item.get("floorIndex", 0)))
    return positions


def evaluate_zone_record(rec: dict[str, Any], effective_pct: float, include_doors: bool) -> dict[str, Any]:
    """Calcula conformidade e sugestoes de ajuste para um ambiente."""
    area = rec["area"]
    cls = rec["classification"]
    factor = 6.0 if cls == "Prolongada (1/6)" else (8.0 if cls == "Transitoria (1/8)" else 0.0)
    required = max(area / factor, MIN_ABSOLUTE_AREA) if factor > 0 else 0.0

    used_openings = [
        op for op in rec["openings"]
        if op["type"] == "Window" or (include_doors and op["type"] == "Door")
    ]
    eff_factor = max(0.01, min(1.0, effective_pct / 100.0))
    provided = sum(op["width"] * op["height"] * eff_factor for op in used_openings)
    diff = provided - required

    if factor == 0.0:
        status = "ISENTO"
    elif not used_openings:
        status = "SEM VAOS"
    elif diff >= -1e-4:
        status = "OK"
    else:
        status = "INSUFICIENTE"

    suggestions: list[str] = []
    if status in ("INSUFICIENTE", "SEM VAOS"):
        missing = max(0.0, required - provided)
        missing_gross = missing / eff_factor
        suggestions.append(
            f"Faltam {missing:.2f} m2 de area efetiva (vao bruto adicional: {missing_gross:.2f} m2)."
        )
        for op in used_openings:
            if op["width"] > 1e-4 and op["height"] > 1e-4:
                new_w = op["width"] + (missing_gross / op["height"])
                new_h = op["height"] + (missing_gross / op["width"])
                suggestions.append(
                    f"- Ajustar {op['label']} ({op['width']:.2f} x {op['height']:.2f} m): "
                    f"largura para {new_w:.2f} m (+{new_w - op['width']:.2f} m) "
                    f"OU altura para {new_h:.2f} m (+{new_h - op['height']:.2f} m)."
                )
        side_eq = math.sqrt(missing_gross)
        w_sug = max(0.60, round(missing_gross / 1.20, 2))
        h_sug = round(missing_gross / w_sug, 2)
        suggestions.append(
            f"- Ou adicionar nova abertura de {missing_gross:.2f} m2 "
            f"(ex.: {w_sug:.2f} x {h_sug:.2f} m ou {side_eq:.2f} x {side_eq:.2f} m)."
        )
    elif status == "OK":
        suggestions.append(
            f"Atende ao Decreto 4.441/99 (folga de +{diff:.2f} m2 alem do minimo de {required:.2f} m2)."
        )
    else:
        suggestions.append("Ambiente marcado como isento de calculo.")

    rec.update({
        "required": required,
        "provided": provided,
        "diff": diff,
        "status": status,
        "used_openings": used_openings,
        "suggestions": suggestions,
    })
    return rec


def analyze_zones(
    only_selected: bool = False,
    effective_pct: float = 100.0,
    include_doors: bool = False,
) -> list[dict[str, Any]]:
    if only_selected:
        sel = get_selected_zones()
        if not sel:
            raise RuntimeError("Nenhuma Zona selecionada no Archicad.")
        zone_details = get_details(sel)
    else:
        zone_details = get_details_by_type("Zone")

    if not zone_details:
        raise RuntimeError("Nenhuma Zona encontrada no projeto. Crie ou atualize as Zonas primeiro.")

    zone_ids = [make_element_id(get_guid(z)) for z in zone_details if get_guid(z)]
    areas = _get_zone_areas(zone_ids, zone_details)

    all_windows = get_details_by_type("Window")
    all_doors = get_details_by_type("Door")
    opening_by_guid: dict[str, dict[str, Any]] = {}
    for op in all_windows + all_doors:
        g = get_guid(op)
        if not g:
            continue
        d = op.get("details", {})
        w = float(d.get("width", 0.0))
        h = float(d.get("height", 0.0))
        opening_by_guid[g] = {
            "guid": g,
            "type": op.get("type", "Window"),
            "label": op.get("id") or d.get("libPart", {}).get("name") or op.get("type", "Vao"),
            "width": w,
            "height": h,
            "area": w * h,
        }

    related_by_zone: dict[str, list[str]] = {}
    try:
        rel_res = run_tapir("GetElementsRelatedToZones", {
            "zones": zone_ids,
            "elementTypes": ["Window", "Door"],
        })
        for z_id, rel_item in zip(zone_ids, rel_res.get("elementsRelatedToZones") or []):
            zg = get_guid(z_id)
            if not zg or not isinstance(rel_item, dict):
                continue
            g_list = []
            for el in rel_item.get("elements") or []:
                og = get_guid(el)
                if og:
                    g_list.append(og)
            related_by_zone[zg] = g_list
    except Exception:
        related_by_zone = {}

    op_positions = _compute_opening_positions(all_windows + all_doors)
    records: list[dict[str, Any]] = []

    for z in zone_details:
        zg = get_guid(z)
        if not zg:
            continue
        zd = z.get("details", {})
        z_num = str(zd.get("numberStr", "")).strip()
        z_name = str(zd.get("name", "Sem Nome")).strip()
        display_name = f"{z_num} - {z_name}" if z_num else z_name
        z_floor = int(z.get("floorIndex", 0))

        op_guids = related_by_zone.get(zg, [])
        if not op_guids:
            coords = zd.get("polygonOutline") or zd.get("polygonCoordinates") or []
            poly = [(float(p["x"]), float(p["y"])) for p in coords]
            if poly:
                for og, (ox, oy, ofloor) in op_positions.items():
                    if ofloor == z_floor and _point_to_polygon_dist(ox, oy, poly) <= 0.35:
                        op_guids.append(og)

        openings = [opening_by_guid[og] for og in dict.fromkeys(op_guids) if og in opening_by_guid]
        rec = {
            "guid": zg,
            "name": display_name,
            "raw_name": z_name,
            "floorIndex": z_floor,
            "area": areas.get(zg, 0.0),
            "classification": classify_zone(z_name),
            "openings": openings,
        }
        evaluate_zone_record(rec, effective_pct=effective_pct, include_doors=include_doors)
        records.append(rec)

    records.sort(key=lambda r: (r["status"] == "OK", r["diff"]))
    return records


def open_ui() -> None:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    root = tk.Tk()
    root.title("Analise de Iluminacao e Ventilacao - Barbacena (SEMOP)")
    root.minsize(920, 560)
    style = ttk.Style(root)
    for t in ("vista", "clam", "default"):
        if t in style.theme_names():
            style.theme_use(t)
            break

    top = ttk.Frame(root, padding=12)
    top.pack(fill="both", expand=True)

    ttk.Label(
        top,
        text="Analisador de Iluminacao e Ventilacao — SEMOP Barbacena/MG",
        font=("Segoe UI", 12, "bold"),
    ).pack(anchor="w")
    ttk.Label(
        top,
        text="Lei n. 3.247/95 e Decreto n. 4.441/99 (Art. 2o): Permanencia Prolongada >= 1/6 | Transitoria >= 1/8 | Minimo absoluto >= 0,48 m2.",
        foreground="#555555",
    ).pack(anchor="w", pady=(2, 8))

    ctrl = ttk.Frame(top)
    ctrl.pack(fill="x", pady=(0, 8))

    v_only_sel = tk.BooleanVar(value=False)
    v_eff_pct = tk.StringVar(value="100")
    v_inc_doors = tk.BooleanVar(value=False)

    ttk.Checkbutton(ctrl, text="Apenas Zonas selecionadas", variable=v_only_sel).pack(side="left", padx=(0, 14))
    ttk.Label(ctrl, text="Abertura efetiva (%):").pack(side="left")
    ttk.Combobox(ctrl, textvariable=v_eff_pct, values=["100", "80", "50"], width=5, state="readonly").pack(side="left", padx=(4, 14))
    ttk.Checkbutton(ctrl, text="Incluir portas no calculo", variable=v_inc_doors).pack(side="left", padx=(0, 14))

    records_state: list[dict[str, Any]] = []
    record_by_iid: dict[str, dict[str, Any]] = {}

    cols = ("ambiente", "area", "classif", "minimo", "atual", "dif", "status")
    tree_frame = ttk.Frame(top)
    tree_frame.pack(fill="both", expand=True)

    tree = ttk.Treeview(tree_frame, columns=cols, show="headings", height=11)
    headings = [
        ("ambiente", "Ambiente (Zona)", 230),
        ("area", "Area (m2)", 85),
        ("classif", "Classificacao", 135),
        ("minimo", "Min. Norma (m2)", 105),
        ("atual", "Vaos Atuais (m2)", 105),
        ("dif", "Diferenca (m2)", 95),
        ("status", "Status", 110),
    ]
    for cid, title, w in headings:
        tree.heading(cid, text=title)
        tree.column(cid, width=w, anchor="w" if cid in ("ambiente", "classif") else "center")

    vsb = ttk.Scrollbar(tree_frame, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=vsb.set)
    tree.pack(side="left", fill="both", expand=True)
    vsb.pack(side="right", fill="y")

    tree.tag_configure("ok", foreground="#1b5e20")
    tree.tag_configure("bad", foreground="#b71c1c")
    tree.tag_configure("exempt", foreground="#616161")

    detail_box = ttk.LabelFrame(top, text="Detalhes e Sugestoes de Ajuste", padding=8)
    detail_box.pack(fill="x", pady=(8, 6))
    detail_txt = tk.Text(detail_box, height=7, wrap="word", font=("Segoe UI", 9), state="disabled", bg="#f9f9f9")
    detail_txt.pack(fill="x")

    summary_var = tk.StringVar(value="Clique em 'Analisar Projeto' para iniciar.")
    ttk.Label(top, textvariable=summary_var, foreground="#0b5394").pack(anchor="w", pady=(2, 6))

    def set_detail_text(text: str) -> None:
        detail_txt.configure(state="normal")
        detail_txt.delete("1.0", "end")
        detail_txt.insert("1.0", text)
        detail_txt.configure(state="disabled")

    def populate_tree() -> None:
        tree.delete(*tree.get_children())
        record_by_iid.clear()
        ok_cnt = bad_cnt = 0
        for rec in records_state:
            tag = "ok" if rec["status"] == "OK" else ("exempt" if rec["status"] == "ISENTO" else "bad")
            if rec["status"] == "OK":
                ok_cnt += 1
            elif rec["status"] in ("INSUFICIENTE", "SEM VAOS"):
                bad_cnt += 1
            iid = tree.insert("", "end", values=(
                rec["name"],
                f"{rec['area']:.2f}",
                rec["classification"],
                f"{rec['required']:.2f}",
                f"{rec['provided']:.2f}",
                f"{rec['diff']:+.2f}",
                rec["status"],
            ), tags=(tag,))
            record_by_iid[iid] = rec
        summary_var.set(f"Total: {len(records_state)} ambiente(s) | Conformes: {ok_cnt} | Nao conformes: {bad_cnt}")

    def on_select(_evt: Any = None) -> None:
        sel = tree.selection()
        if not sel:
            return
        rec = record_by_iid.get(sel[0])
        if not rec:
            return
        lines = [f"Ambiente: {rec['name']} ({rec['area']:.2f} m2) — {rec['classification']}"]
        if rec["openings"]:
            op_str = ", ".join(
                f"{op['label']} ({op['width']:.2f}x{op['height']:.2f}m = {op['area']:.2f}m2)"
                for op in rec["openings"]
            )
            lines.append(f"Aberturas encontradas: {op_str}")
        else:
            lines.append("Aberturas encontradas: nenhuma janela/porta vinculada a esta Zona.")
        lines.append("")
        lines.extend(rec["suggestions"])
        set_detail_text("\n".join(lines))

    tree.bind("<<TreeviewSelect>>", on_select)

    def run_analysis() -> None:
        try:
            eff = float(v_eff_pct.get())
            res = analyze_zones(
                only_selected=bool(v_only_sel.get()),
                effective_pct=eff,
                include_doors=bool(v_inc_doors.get()),
            )
            records_state.clear()
            records_state.extend(res)
            populate_tree()
            if records_state:
                first_iid = tree.get_children()[0]
                tree.selection_set(first_iid)
                on_select()
            else:
                set_detail_text("Nenhum ambiente encontrado.")
        except Exception as exc:
            messagebox.showerror("Erro na Analise", str(exc))

    def cycle_classification() -> None:
        sel = tree.selection()
        if not sel:
            return
        rec = record_by_iid.get(sel[0])
        if not rec:
            return
        order = ["Prolongada (1/6)", "Transitoria (1/8)", "Isento"]
        nxt = order[(order.index(rec["classification"]) + 1) % len(order)]
        rec["classification"] = nxt
        evaluate_zone_record(rec, effective_pct=float(v_eff_pct.get()), include_doors=bool(v_inc_doors.get()))
        populate_tree()
        for iid, r in record_by_iid.items():
            if r["guid"] == rec["guid"]:
                tree.selection_set(iid)
                on_select()
                break

    def highlight_selected_in_archicad() -> None:
        sel = tree.selection()
        if not sel:
            return
        rec = record_by_iid.get(sel[0])
        if not rec:
            return
        try:
            targets = [make_element_id(rec["guid"])] + [make_element_id(op["guid"]) for op in rec["openings"]]
            cur_sel = [make_element_id(get_guid(e)) for e in (run_tapir("GetSelectedElements", {}).get("elements") or []) if get_guid(e)]
            run_tapir("ChangeSelectionOfElements", {
                "addElementsToSelection": targets,
                "removeElementsFromSelection": cur_sel,
            })
            color = [255, 50, 50, 255] if rec["status"] != "OK" else [40, 180, 70, 255]
            run_tapir("HighlightElements", {
                "elements": targets,
                "highlightedColors": [color] * len(targets),
                "nonHighlightedColor": [190, 190, 190, 100],
            })
        except Exception as exc:
            messagebox.showerror("Erro", str(exc))

    def export_csv() -> None:
        if not records_state:
            messagebox.showinfo("Exportar", "Execute a analise antes de exportar.")
            return
        path = filedialog.asksaveasfilename(
            defaultextension=".csv",
            filetypes=[("CSV (Excel)", "*.csv")],
            initialfile="analise_iluminacao_ventilacao_barbacena.csv",
        )
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f, delimiter=";")
            writer.writerow(["Ambiente", "Area (m2)", "Classificacao", "Min. Norma (m2)", "Vaos Atuais (m2)", "Diferenca (m2)", "Status", "Sugestao"])
            for r in records_state:
                writer.writerow([
                    r["name"], f"{r['area']:.2f}", r["classification"],
                    f"{r['required']:.2f}", f"{r['provided']:.2f}", f"{r['diff']:+.2f}",
                    r["status"], " | ".join(r["suggestions"]),
                ])
        messagebox.showinfo("Exportado", f"Relatorio salvo em:\n{path}")

    ttk.Button(ctrl, text="Analisar Projeto", command=run_analysis).pack(side="right")

    bottom = ttk.Frame(top)
    bottom.pack(fill="x", pady=(4, 0))
    ttk.Button(bottom, text="Alternar 1/6 <-> 1/8 <-> Isento", command=cycle_classification).pack(side="left", padx=(0, 8))
    ttk.Button(bottom, text="Selecionar/Destacar no Archicad", command=highlight_selected_in_archicad).pack(side="left", padx=(0, 8))
    ttk.Button(bottom, text="Exportar CSV", command=export_csv).pack(side="left")
    ttk.Button(bottom, text="Fechar", command=root.destroy).pack(side="right")

    root.update_idletasks()
    root.geometry(f"+{(root.winfo_screenwidth() - root.winfo_width()) // 2}+{(root.winfo_screenheight() - root.winfo_height()) // 2}")
    root.mainloop()


def main() -> None:
    parser = argparse.ArgumentParser(description="Analisa iluminacao e ventilacao conforme SEMOP Barbacena.")
    parser.add_argument("--only-selected", action="store_true")
    parser.add_argument("--effective-pct", type=float, default=100.0)
    parser.add_argument("--include-doors", action="store_true")
    parser.add_argument("--no-ui", action="store_true")
    args, _ = parser.parse_known_args()

    action_flags = {"--only-selected", "--effective-pct", "--include-doors"}
    if not args.no_ui and not any(a.split("=")[0] in action_flags for a in sys.argv[1:]):
        open_ui()
        return

    try:
        res = analyze_zones(
            only_selected=args.only_selected,
            effective_pct=args.effective_pct,
            include_doors=args.include_doors,
        )
        for r in res:
            print(f"[{r['status']}] {r['name']} ({r['area']:.2f} m2) | Min: {r['required']:.2f} m2 | Atual: {r['provided']:.2f} m2")
    except RuntimeError as exc:
        print(exc)


if __name__ == "__main__":
    main()
