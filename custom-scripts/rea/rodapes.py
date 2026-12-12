"""Rodapes (Tapir + Archicad 29)
Gera rodapes ao longo das paredes selecionadas, com escolha de favorito, preview e desconto de portas.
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
MANUAL_OPTION = "(Parede Basica - Manual)"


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


def get_favorites_by_type(element_type: str) -> list[str]:
    res = run_tapir("GetFavoritesByType", {"elementType": element_type})
    return [str(name) for name in (res.get("favorites") or []) if name]


def get_favorite_preview_b64(favorite_name: str, size: int = 160) -> str:
    res = run_tapir("GetFavoritePreviewImage", {
        "favorite": favorite_name,
        "imageType": "Section",
        "format": "png",
        "width": size,
        "height": size,
    })
    return str(res.get("previewImage") or "")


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


def subtract_intervals(wall_len: float, openings: list[tuple[float, float]]) -> list[tuple[float, float]]:
    openings = sorted(openings, key=lambda iv: iv[0])
    segments: list[tuple[float, float]] = []
    cursor = 0.0
    for start, end in openings:
        s = max(0.0, min(wall_len, start))
        e = max(0.0, min(wall_len, end))
        if s > cursor + 1e-4:
            segments.append((cursor, s))
        cursor = max(cursor, e)
    if wall_len > cursor + 1e-4:
        segments.append((cursor, wall_len))
    return segments


def _get_rodape_favorites() -> list[str]:
    try:
        all_favs = get_favorites_by_type("Wall")
    except Exception:
        return [MANUAL_OPTION]
    rodape_favs = [f for f in all_favs if "rodap" in f.lower()]
    return (rodape_favs if rodape_favs else all_favs) + [MANUAL_OPTION]


def create_baseboards(
    favorite_name: str = MANUAL_OPTION,
    thickness: float = 0.015,
    height: float = 0.100,
    bottom_offset: float = 0.0,
    side: str = "Esquerdo",
    subtract_doors: bool = True,
) -> int:
    selected_walls = get_selected_elements("Wall")
    if not selected_walls:
        raise RuntimeError("Selecione ao menos uma parede no Archicad.")

    wall_details = get_details(selected_walls)
    doors_by_wall: dict[str, list[tuple[float, float]]] = {}
    if subtract_doors:
        for d_item in get_details_by_type("Door"):
            d = d_item.get("details", {})
            owner = (d.get("ownerElementId") or {}).get("guid")
            if not owner:
                continue
            loc = float(d.get("centerOffset", 0.0))
            half_w = float(d.get("width", 0.8)) * 0.5
            doors_by_wall.setdefault(owner, []).append((loc - half_w, loc + half_w))

    use_favorite = bool(favorite_name and favorite_name != MANUAL_OPTION)
    sides = [-1.0, 1.0] if side == "Ambos" else ([-1.0] if side == "Direito" else [1.0])
    walls_data = []

    for item in wall_details:
        guid = get_guid(item)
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
        z_coord = float(d.get("bottomOffset", 0.0)) + bottom_offset
        floor_idx = int(item.get("floorIndex", 0))

        segments = subtract_intervals(wall_len, doors_by_wall.get(guid, []))
        for s in sides:
            face_offset = c_shift + s * (wt * 0.5 if use_favorite else (wt * 0.5) + (thickness * 0.5))
            for seg_start, seg_end in segments:
                if seg_end - seg_start < 1e-4:
                    continue
                wall_payload: dict[str, Any] = {
                    "begCoordinate": {
                        "x": beg["x"] + ux * seg_start + nx * face_offset,
                        "y": beg["y"] + uy * seg_start + ny * face_offset,
                    },
                    "endCoordinate": {
                        "x": beg["x"] + ux * seg_end + nx * face_offset,
                        "y": beg["y"] + uy * seg_end + ny * face_offset,
                    },
                    "zCoordinate": z_coord,
                    "floorIndex": floor_idx,
                }
                if use_favorite:
                    wall_payload["favoriteName"] = favorite_name
                    if height > 1e-4:
                        wall_payload["height"] = height
                else:
                    wall_payload["height"] = height if height > 1e-4 else 0.100
                    wall_payload["thickness"] = thickness
                    wall_payload["structureType"] = "Basic"
                    wall_payload["referenceLineLocation"] = "Center"
                walls_data.append(wall_payload)

    if not walls_data:
        raise RuntimeError("Nenhum trecho de rodape foi gerado.")

    run_tapir("CreateWalls", {"wallsData": walls_data})
    print(f"Trechos de rodape criados: {len(walls_data)}")
    return len(walls_data)


def _selection_status() -> str:
    walls = len(get_selected_elements("Wall"))
    if walls == 0:
        return "Nenhuma parede selecionada no Archicad."
    return f"Selecao atual: {walls} parede(s) selecionada(s)."


def open_ui() -> None:
    import tkinter as tk
    from tkinter import ttk

    favorites = _get_rodape_favorites()

    root = tk.Tk()
    root.title("Gerador de Rodapes")
    root.resizable(False, False)
    style = ttk.Style(root)
    for t in ("vista", "clam", "default"):
        if t in style.theme_names():
            style.theme_use(t)
            break

    frame = ttk.Frame(root, padding=16)
    frame.grid(row=0, column=0, sticky="nsew")
    ttk.Label(frame, text="Gerador de Rodapes", font=("Segoe UI", 12, "bold")).grid(row=0, column=0, columnspan=3, sticky="w")
    ttk.Label(frame, text="Escolha um favorito de rodape, visualize o preview e gere os trechos nas paredes.", foreground="#555555", wraplength=580).grid(row=1, column=0, columnspan=3, sticky="w", pady=(2, 10))

    status_var = tk.StringVar(value="")
    sel_frame = ttk.Frame(frame)
    sel_frame.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(0, 10))
    sel_frame.columnconfigure(0, weight=1)
    ttk.Label(sel_frame, textvariable=status_var, foreground="#0b5394").grid(row=0, column=0, sticky="w")

    def refresh() -> None:
        try:
            status_var.set(_selection_status())
        except Exception as exc:
            status_var.set(f"Aviso: {exc}")

    ttk.Button(sel_frame, text="Atualizar", width=10, command=refresh).grid(row=0, column=1, sticky="e", padx=(8, 0))
    refresh()
    ttk.Separator(frame, orient="horizontal").grid(row=3, column=0, columnspan=3, sticky="ew", pady=(0, 10))

    v_fav = tk.StringVar(value=favorites[0])
    v_thick = tk.StringVar(value="0.015")
    v_height = tk.StringVar(value="0.0")
    v_bottom = tk.StringVar(value="0.0")
    v_side = tk.StringVar(value="Esquerdo")
    v_doors = tk.BooleanVar(value=True)

    ttk.Label(frame, text="Favorito de rodape:").grid(row=4, column=0, sticky="w", padx=(0, 12), pady=4)
    fav_cb = ttk.Combobox(frame, textvariable=v_fav, values=favorites, state="readonly", width=44)
    fav_cb.grid(row=4, column=1, sticky="ew", pady=4)

    for r, (lbl, var) in enumerate([
        ("Espessura manual (m, se basica):", v_thick),
        ("Altura (m, 0 = usar do favorito):", v_height),
        ("Deslocamento da base (m):", v_bottom),
    ], start=5):
        ttk.Label(frame, text=lbl).grid(row=r, column=0, sticky="w", padx=(0, 12), pady=4)
        ttk.Entry(frame, textvariable=var, width=26).grid(row=r, column=1, sticky="ew", pady=4)

    ttk.Label(frame, text="Lado da parede:").grid(row=8, column=0, sticky="w", padx=(0, 12), pady=4)
    ttk.Combobox(frame, textvariable=v_side, values=["Esquerdo", "Direito", "Ambos"], state="readonly", width=24).grid(row=8, column=1, sticky="ew", pady=4)
    ttk.Checkbutton(frame, text="Descontar vaos de portas automaticamente", variable=v_doors).grid(row=9, column=0, columnspan=2, sticky="w", pady=4)

    preview_box = ttk.LabelFrame(frame, text="Perfil 2D (Secao)", padding=6)
    preview_box.grid(row=4, column=2, rowspan=6, padx=(14, 0), pady=4, sticky="n")
    preview_lbl = ttk.Label(preview_box, text="Sem preview", width=22, anchor="center", justify="center")
    preview_lbl.pack()

    def update_preview(_event: Any = None) -> None:
        fav = v_fav.get()
        if not fav or fav == MANUAL_OPTION:
            preview_lbl.configure(image="", text="Modo manual\n(sem perfil 2D)")
            preview_lbl.image = None
            return
        try:
            b64 = get_favorite_preview_b64(fav, size=160)
            if b64:
                img = tk.PhotoImage(data=b64)
                preview_lbl.configure(image=img, text="")
                preview_lbl.image = img
            else:
                preview_lbl.configure(image="", text="Preview\nindisponivel")
                preview_lbl.image = None
        except Exception:
            preview_lbl.configure(image="", text="Preview\nindisponivel")
            preview_lbl.image = None

    fav_cb.bind("<<ComboboxSelected>>", update_preview)
    update_preview()

    res_var = tk.StringVar(value="")
    res_lbl = ttk.Label(frame, textvariable=res_var, foreground="#1b5e20", wraplength=580)
    res_lbl.grid(row=10, column=0, columnspan=3, sticky="w", pady=(10, 4))

    def on_exec() -> None:
        try:
            count = create_baseboards(
                favorite_name=v_fav.get(),
                thickness=float(v_thick.get().replace(",", ".")),
                height=float(v_height.get().replace(",", ".")),
                bottom_offset=float(v_bottom.get().replace(",", ".")),
                side=v_side.get(),
                subtract_doors=bool(v_doors.get()),
            )
            res_lbl.configure(foreground="#1b5e20")
            res_var.set(f"Sucesso: {count} trecho(s) de rodape criado(s).")
            refresh()
        except Exception as exc:
            res_lbl.configure(foreground="#b71c1c")
            res_var.set(f"Erro: {exc}")

    btns = ttk.Frame(frame)
    btns.grid(row=11, column=0, columnspan=3, sticky="e", pady=(8, 0))
    ttk.Button(btns, text="Fechar", command=root.destroy).grid(row=0, column=0, padx=(0, 8))
    ttk.Button(btns, text="Gerar Rodapes", command=on_exec).grid(row=0, column=1)
    root.bind("<Return>", lambda _e: on_exec())
    root.bind("<Escape>", lambda _e: root.destroy())
    root.update_idletasks()
    root.geometry(f"+{(root.winfo_screenwidth() - root.winfo_width()) // 2}+{(root.winfo_screenheight() - root.winfo_height()) // 2}")
    root.mainloop()


def main() -> None:
    parser = argparse.ArgumentParser(description="Gera rodapes descontando vaos de portas.")
    parser.add_argument("--favorite", type=str, default=MANUAL_OPTION)
    parser.add_argument("--thickness", type=float, default=0.015)
    parser.add_argument("--height", type=float, default=0.0)
    parser.add_argument("--bottom-offset", type=float, default=0.0)
    parser.add_argument("--side", type=str, default="Esquerdo")
    parser.add_argument("--no-doors", action="store_true")
    parser.add_argument("--no-ui", action="store_true")
    args, _ = parser.parse_known_args()

    action_flags = {"--favorite", "--thickness", "--height", "--bottom-offset", "--side", "--no-doors"}
    if not args.no_ui and not any(a.split("=")[0] in action_flags for a in sys.argv[1:]):
        open_ui()
        return

    try:
        create_baseboards(
            favorite_name=args.favorite,
            thickness=args.thickness,
            height=args.height,
            bottom_offset=args.bottom_offset,
            side=args.side,
            subtract_doors=not args.no_doors,
        )
    except RuntimeError as exc:
        print(exc)


if __name__ == "__main__":
    main()
