"""Revestimentos (Tapir + Archicad 29)
Gera paredes finas de revestimento paralelas a face das paredes selecionadas,
criando aberturas automaticas nos locais de portas e janelas.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import urllib.error
import urllib.request
from typing import Any

DEFAULT_PORT = int(os.environ.get("ARCHICAD_PORT", "19723"))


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


def get_selected_elements(element_type: str | None = None) -> list[dict[str, Any]]:
    elements = run_tapir("GetSelectedElements", {}).get("elements") or []
    if not elements or not element_type:
        return elements
    return [make_element_id(get_guid(it)) for it in get_details(elements, fields=["elementId", "type"]) if it.get("type") == element_type and get_guid(it)]


def get_story_levels() -> dict[int, float]:
    res = run_tapir("GetStories", {})
    return {int(st["index"]): float(st["level"]) for st in (res.get("stories") or []) if "index" in st and "level" in st}


def distance_2d(p1: dict[str, float], p2: dict[str, float]) -> float:
    return math.hypot(float(p2["x"]) - float(p1["x"]), float(p2["y"]) - float(p1["y"]))


def left_normal_2d(beg: dict[str, float], end: dict[str, float]) -> tuple[float, float]:
    length = distance_2d(beg, end)
    if length < 1e-9:
        return (0.0, 0.0)
    return (-(float(end["y"]) - float(beg["y"])) / length, (float(end["x"]) - float(beg["x"])) / length)


def wall_thickness(details: dict[str, Any]) -> float:
    if details.get("begThickness") is not None:
        return float(details["begThickness"])
    if details.get("thickness") is not None:
        return float(details["thickness"])
    return 0.15


def wall_center_shift(details: dict[str, Any]) -> float:
    t = wall_thickness(details)
    loc = details.get("referenceLineLocation", "Center")
    flipped = bool(details.get("flipped", False))
    ref_offset = float(details.get("offset", 0.0))
    if loc in ("Outside", "CoreOutside"):
        shift = 0.5 * t if flipped else -0.5 * t
    elif loc in ("Inside", "CoreInside"):
        shift = -0.5 * t if flipped else 0.5 * t
    else:
        shift = 0.0
    return shift + ref_offset


def create_cladding(
    thickness: float = 0.015,
    gap: float = 0.002,
    override_height: float = 0.0,
    side: str = "Esquerdo",
    create_openings: bool = True,
) -> tuple[int, int]:
    selected = get_selected_elements("Wall")
    if not selected:
        raise RuntimeError("Selecione ao menos uma parede no Archicad.")

    details_list = get_details(selected)
    story_levels = get_story_levels()

    openings_by_wall: dict[str, list[dict[str, Any]]] = {}
    if create_openings:
        for op_type in ("Door", "Window"):
            for op_item in get_details_by_type(op_type):
                od = op_item.get("details", {})
                owner = (od.get("ownerElementId") or {}).get("guid")
                if owner:
                    openings_by_wall.setdefault(owner, []).append(od)

    walls_data = []
    pending_openings_per_wall: list[list[dict[str, Any]]] = []
    sides = [-1.0, 1.0] if side == "Ambos" else ([-1.0] if side == "Direito" else [1.0])

    for item in details_list:
        wall_guid = get_guid(item)
        d = item.get("details", {})
        beg = d.get("begCoordinate")
        end = d.get("endCoordinate")
        if not beg or not end:
            continue

        wall_len = distance_2d(beg, end)
        if wall_len < 1e-4:
            continue

        ux = (end["x"] - beg["x"]) / wall_len
        uy = (end["y"] - beg["y"]) / wall_len
        nx, ny = left_normal_2d(beg, end)
        wt = wall_thickness(d)
        c_shift = wall_center_shift(d)
        height = override_height if override_height > 1e-4 else float(d.get("height", 3.0))
        z_coord = float(d.get("bottomOffset", 0.0))
        floor_idx = int(item.get("floorIndex", 0))
        story_z = story_levels.get(floor_idx, 0.0)
        wall_abs_bottom = story_z + z_coord
        wall_ops = openings_by_wall.get(wall_guid, [])

        for s in sides:
            offset = c_shift + s * ((wt * 0.5) + gap + (thickness * 0.5))
            walls_data.append({
                "begCoordinate": {"x": beg["x"] + nx * offset, "y": beg["y"] + ny * offset},
                "endCoordinate": {"x": end["x"] + nx * offset, "y": end["y"] + ny * offset},
                "zCoordinate": z_coord,
                "height": height,
                "thickness": thickness,
                "structureType": "Basic",
                "referenceLineLocation": "Center",
                "floorIndex": floor_idx,
            })

            op_specs: list[dict[str, Any]] = []
            for od in wall_ops:
                op_w = float(od.get("width", 0.0))
                op_h = float(od.get("height", 0.0))
                if op_w < 1e-4 or op_h < 1e-4:
                    continue
                center_off = float(od.get("centerOffset", 0.0))
                sill_h = float(od.get("sillHeight", 0.0))
                op_abs_z = wall_abs_bottom + sill_h
                cx = beg["x"] + ux * center_off + nx * offset
                cy = beg["y"] + uy * center_off + ny * offset
                op_specs.append({
                    "point": {"x": cx, "y": cy, "z": op_abs_z},
                    "extrusionParameters": {
                        "shapeType": "Rectangular",
                        "linkedStatus": "NotLinked",
                        "width": op_w,
                        "height": op_h,
                        "anchor": "BottomCenter",
                        "anchorAltitude": op_abs_z,
                    },
                })
            pending_openings_per_wall.append(op_specs)

    if not walls_data:
        raise RuntimeError("Nenhuma parede valida encontrada na selecao.")

    create_res = run_tapir("CreateWalls", {"wallsData": walls_data})
    created_elements = create_res.get("elements") or []

    openings_payload: list[dict[str, Any]] = []
    for created_el, op_specs in zip(created_elements, pending_openings_per_wall):
        new_guid = get_guid(created_el)
        if not new_guid:
            continue
        for spec in op_specs:
            openings_payload.append({
                "parentElementId": {"guid": new_guid},
                "point": spec["point"],
                "extrusionParameters": spec["extrusionParameters"],
            })

    if openings_payload:
        run_tapir("PlaceOpenings", {"openingsData": openings_payload})

    print(f"Revestimentos criados: {len(walls_data)} | Aberturas criadas: {len(openings_payload)}")
    return len(walls_data), len(openings_payload)


def _selection_status() -> str:
    walls = len(get_selected_elements("Wall"))
    if walls == 0:
        return "Nenhuma parede selecionada no Archicad."
    return f"Selecao atual: {walls} parede(s) selecionada(s)."


def open_ui() -> None:
    import tkinter as tk
    from tkinter import ttk

    root = tk.Tk()
    root.title("Gerador de Revestimentos")
    root.resizable(False, False)
    style = ttk.Style(root)
    for t in ("vista", "clam", "default"):
        if t in style.theme_names():
            style.theme_use(t)
            break

    frame = ttk.Frame(root, padding=16)
    frame.grid(row=0, column=0, sticky="nsew")
    ttk.Label(frame, text="Gerador de Revestimentos", font=("Segoe UI", 12, "bold")).grid(row=0, column=0, columnspan=2, sticky="w")
    ttk.Label(frame, text="Gera revestimentos paralelos as paredes selecionadas, com aberturas automaticas para portas e janelas.", foreground="#555555", wraplength=420).grid(row=1, column=0, columnspan=2, sticky="w", pady=(2, 10))

    status_var = tk.StringVar(value="")
    sel_frame = ttk.Frame(frame)
    sel_frame.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(0, 10))
    sel_frame.columnconfigure(0, weight=1)
    ttk.Label(sel_frame, textvariable=status_var, foreground="#0b5394").grid(row=0, column=0, sticky="w")

    def refresh() -> None:
        try:
            status_var.set(_selection_status())
        except Exception as exc:
            status_var.set(f"Aviso: {exc}")

    ttk.Button(sel_frame, text="Atualizar", width=10, command=refresh).grid(row=0, column=1, sticky="e", padx=(8, 0))
    refresh()
    ttk.Separator(frame, orient="horizontal").grid(row=3, column=0, columnspan=2, sticky="ew", pady=(0, 10))

    v_thick = tk.StringVar(value="0.015")
    v_gap = tk.StringVar(value="0.002")
    v_height = tk.StringVar(value="0.0")
    v_side = tk.StringVar(value="Esquerdo")
    v_openings = tk.BooleanVar(value=True)

    for r, (lbl, var) in enumerate([
        ("Espessura do revestimento (m):", v_thick),
        ("Afastamento da face (m):", v_gap),
        ("Altura (m, 0 = igual a parede):", v_height),
    ], start=4):
        ttk.Label(frame, text=lbl).grid(row=r, column=0, sticky="w", padx=(0, 12), pady=4)
        ttk.Entry(frame, textvariable=var, width=24).grid(row=r, column=1, sticky="ew", pady=4)

    ttk.Label(frame, text="Lado da parede:").grid(row=7, column=0, sticky="w", padx=(0, 12), pady=4)
    ttk.Combobox(frame, textvariable=v_side, values=["Esquerdo", "Direito", "Ambos"], state="readonly", width=22).grid(row=7, column=1, sticky="ew", pady=4)
    ttk.Checkbutton(frame, text="Criar aberturas automaticas para portas e janelas", variable=v_openings).grid(row=8, column=0, columnspan=2, sticky="w", pady=4)

    res_var = tk.StringVar(value="")
    res_lbl = ttk.Label(frame, textvariable=res_var, foreground="#1b5e20", wraplength=420)
    res_lbl.grid(row=9, column=0, columnspan=2, sticky="w", pady=(10, 4))

    def on_exec() -> None:
        try:
            walls_cnt, ops_cnt = create_cladding(
                thickness=float(v_thick.get().replace(",", ".")),
                gap=float(v_gap.get().replace(",", ".")),
                override_height=float(v_height.get().replace(",", ".")),
                side=v_side.get(),
                create_openings=bool(v_openings.get()),
            )
            res_lbl.configure(foreground="#1b5e20")
            res_var.set(f"Sucesso: {walls_cnt} revestimento(s) e {ops_cnt} abertura(s) criado(s).")
            refresh()
        except Exception as exc:
            res_lbl.configure(foreground="#b71c1c")
            res_var.set(f"Erro: {exc}")

    btns = ttk.Frame(frame)
    btns.grid(row=10, column=0, columnspan=2, sticky="e", pady=(8, 0))
    ttk.Button(btns, text="Fechar", command=root.destroy).grid(row=0, column=0, padx=(0, 8))
    ttk.Button(btns, text="Gerar Revestimentos", command=on_exec).grid(row=0, column=1)
    root.bind("<Return>", lambda _e: on_exec())
    root.bind("<Escape>", lambda _e: root.destroy())
    root.update_idletasks()
    root.geometry(f"+{(root.winfo_screenwidth() - root.winfo_width()) // 2}+{(root.winfo_screenheight() - root.winfo_height()) // 2}")
    root.mainloop()


def main() -> None:
    parser = argparse.ArgumentParser(description="Gera revestimentos nas paredes selecionadas.")
    parser.add_argument("--thickness", type=float, default=0.015)
    parser.add_argument("--gap", type=float, default=0.002)
    parser.add_argument("--height", type=float, default=0.0)
    parser.add_argument("--side", type=str, default="Esquerdo")
    parser.add_argument("--no-openings", action="store_true")
    parser.add_argument("--no-ui", action="store_true")
    args, _ = parser.parse_known_args()

    action_flags = {"--thickness", "--gap", "--height", "--side", "--no-openings"}
    if not args.no_ui and not any(a.split("=")[0] in action_flags for a in sys.argv[1:]):
        open_ui()
        return

    try:
        create_cladding(
            thickness=args.thickness,
            gap=args.gap,
            override_height=args.height,
            side=args.side,
            create_openings=not args.no_openings,
        )
    except RuntimeError as exc:
        print(exc)


if __name__ == "__main__":
    main()
