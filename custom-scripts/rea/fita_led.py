"""Fita de LED (Tapir + Archicad 29)
Gera perfis lineares (vigas) ao longo do contorno de lajes/forros ou topo de paredes selecionadas,
com escolha de favorito de viga/perfil e preview em tempo real.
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
MANUAL_OPTION = "(Viga Basica - Manual)"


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


def get_selected_elements(element_type: str | None = None) -> list[dict[str, Any]]:
    elements = run_tapir("GetSelectedElements", {}).get("elements") or []
    if not elements or not element_type:
        return elements
    return [make_element_id(get_guid(it)) for it in get_details(elements, fields=["elementId", "type"]) if it.get("type") == element_type and get_guid(it)]


def get_story_levels() -> dict[int, float]:
    res = run_tapir("GetStories", {})
    return {int(st["index"]): float(st["level"]) for st in (res.get("stories") or []) if "index" in st and "level" in st}


def get_favorites_by_type(element_type: str) -> list[str]:
    res = run_tapir("GetFavoritesByType", {"elementType": element_type})
    return [str(name) for name in (res.get("favorites") or []) if name]


def get_favorite_preview_b64(favorite_name: str, size: int = 140) -> str:
    res = run_tapir("GetFavoritePreviewImage", {
        "favorite": favorite_name,
        "imageType": "3D",
        "format": "png",
        "width": size,
        "height": size,
    })
    return str(res.get("previewImage") or "")


def _get_led_favorites() -> list[str]:
    try:
        all_favs = get_favorites_by_type("Beam")
    except Exception:
        return [MANUAL_OPTION]
    keywords = ("led", "ilumina", "rasgo", "sanca", "tabica", "cortineiro")
    prio = [f for f in all_favs if any(k in f.lower() for k in keywords)]
    rest = [f for f in all_favs if f not in prio]
    return prio + rest + [MANUAL_OPTION]


def distance_2d(p1: dict[str, float], p2: dict[str, float]) -> float:
    return math.hypot(float(p2["x"]) - float(p1["x"]), float(p2["y"]) - float(p1["y"]))


def create_led_strips(
    favorite_name: str = MANUAL_OPTION,
    width: float = 0.020,
    height: float = 0.015,
    z_offset: float = 0.0,
    anchor_point: str = "TopCenter",
) -> int:
    slabs = get_selected_elements("Slab")
    walls = get_selected_elements("Wall")

    if not slabs and not walls:
        raise RuntimeError("Selecione ao menos uma laje/forro ou parede no Archicad.")

    use_favorite = bool(favorite_name and favorite_name != MANUAL_OPTION)
    story_levels = get_story_levels()
    beams_data = []

    def _build_beam(p1: dict[str, float], p2: dict[str, float], z_val: float) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "begCoordinate": {"x": p1["x"], "y": p1["y"]},
            "endCoordinate": {"x": p2["x"], "y": p2["y"]},
            "zCoordinate": z_val,
            "anchorPoint": anchor_point,
        }
        if use_favorite:
            payload["favoriteName"] = favorite_name
        else:
            payload["width"] = width
            payload["height"] = height
            payload["isWidthAndHeightLinked"] = False
        return payload

    for item in get_details(slabs):
        d = item.get("details", {})
        coords = d.get("polygonOutline") or d.get("polygonCoordinates") or []
        story_z = story_levels.get(int(item.get("floorIndex", 0)), 0.0)
        level = story_z + float(d.get("level", 0.0)) + z_offset
        if len(coords) < 2:
            continue
        for i in range(len(coords)):
            p1 = coords[i]
            p2 = coords[(i + 1) % len(coords)]
            if distance_2d(p1, p2) < 1e-4:
                continue
            beams_data.append(_build_beam(p1, p2, level))

    for item in get_details(walls):
        d = item.get("details", {})
        beg = d.get("begCoordinate")
        end = d.get("endCoordinate")
        if not beg or not end or distance_2d(beg, end) < 1e-4:
            continue
        story_z = story_levels.get(int(item.get("floorIndex", 0)), 0.0)
        z = story_z + float(d.get("bottomOffset", 0.0)) + float(d.get("height", 3.0)) + z_offset
        beams_data.append(_build_beam(beg, end, z))

    if not beams_data:
        raise RuntimeError("Nenhum segmento valido de fita de LED foi gerado.")

    run_tapir("CreateBeams", {"beamsData": beams_data})
    print(f"Segmentos de fita de LED criados: {len(beams_data)}")
    return len(beams_data)


def _selection_status() -> str:
    slabs = len(get_selected_elements("Slab"))
    walls = len(get_selected_elements("Wall"))
    if slabs == 0 and walls == 0:
        return "Nenhuma laje ou parede selecionada no Archicad."
    return f"Selecao atual: {slabs} laje(s), {walls} parede(s)."


def open_ui() -> None:
    import tkinter as tk
    from tkinter import ttk

    favorites = _get_led_favorites()

    root = tk.Tk()
    root.title("Fita de LED")
    root.resizable(False, False)
    style = ttk.Style(root)
    for t in ("vista", "clam", "default"):
        if t in style.theme_names():
            style.theme_use(t)
            break

    frame = ttk.Frame(root, padding=16)
    frame.grid(row=0, column=0, sticky="nsew")
    ttk.Label(frame, text="Fita de LED", font=("Segoe UI", 12, "bold")).grid(row=0, column=0, columnspan=3, sticky="w")
    ttk.Label(frame, text="Escolha o favorito/perfil e gere ao longo do contorno de lajes ou topo de paredes.", foreground="#555555", wraplength=540).grid(row=1, column=0, columnspan=3, sticky="w", pady=(2, 10))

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
    v_width = tk.StringVar(value="0.020")
    v_height = tk.StringVar(value="0.015")
    v_z = tk.StringVar(value="0.0")
    v_anchor = tk.StringVar(value="TopCenter")

    ttk.Label(frame, text="Favorito / Perfil:").grid(row=4, column=0, sticky="w", padx=(0, 12), pady=4)
    fav_cb = ttk.Combobox(frame, textvariable=v_fav, values=favorites, state="readonly", width=40)
    fav_cb.grid(row=4, column=1, sticky="ew", pady=4)

    for r, (lbl, var) in enumerate([
        ("Largura manual (m):", v_width),
        ("Altura manual (m):", v_height),
        ("Deslocamento vertical Z (m):", v_z),
    ], start=5):
        ttk.Label(frame, text=lbl).grid(row=r, column=0, sticky="w", padx=(0, 12), pady=4)
        ttk.Entry(frame, textvariable=var, width=26).grid(row=r, column=1, sticky="ew", pady=4)

    ttk.Label(frame, text="Ponto de ancoragem:").grid(row=8, column=0, sticky="w", padx=(0, 12), pady=4)
    ttk.Combobox(frame, textvariable=v_anchor, values=["TopCenter", "Center", "BottomCenter"], state="readonly", width=24).grid(row=8, column=1, sticky="ew", pady=4)

    preview_box = ttk.LabelFrame(frame, text="Preview", padding=6)
    preview_box.grid(row=4, column=2, rowspan=5, padx=(14, 0), pady=4, sticky="n")
    preview_lbl = ttk.Label(preview_box, text="Sem preview", width=20, anchor="center", justify="center")
    preview_lbl.pack()

    def update_preview(_event: Any = None) -> None:
        fav = v_fav.get()
        if not fav or fav == MANUAL_OPTION:
            preview_lbl.configure(image="", text="Modo manual\n(sem preview)")
            preview_lbl.image = None
            return
        try:
            b64 = get_favorite_preview_b64(fav, size=140)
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
    res_lbl = ttk.Label(frame, textvariable=res_var, foreground="#1b5e20", wraplength=540)
    res_lbl.grid(row=9, column=0, columnspan=3, sticky="w", pady=(10, 4))

    def on_exec() -> None:
        try:
            count = create_led_strips(
                favorite_name=v_fav.get(),
                width=float(v_width.get().replace(",", ".")),
                height=float(v_height.get().replace(",", ".")),
                z_offset=float(v_z.get().replace(",", ".")),
                anchor_point=v_anchor.get(),
            )
            res_lbl.configure(foreground="#1b5e20")
            res_var.set(f"Sucesso: {count} segmento(s) de fita de LED criado(s).")
            refresh()
        except Exception as exc:
            res_lbl.configure(foreground="#b71c1c")
            res_var.set(f"Erro: {exc}")

    btns = ttk.Frame(frame)
    btns.grid(row=10, column=0, columnspan=3, sticky="e", pady=(8, 0))
    ttk.Button(btns, text="Fechar", command=root.destroy).grid(row=0, column=0, padx=(0, 8))
    ttk.Button(btns, text="Gerar Fita de LED", command=on_exec).grid(row=0, column=1)
    root.bind("<Return>", lambda _e: on_exec())
    root.bind("<Escape>", lambda _e: root.destroy())
    root.update_idletasks()
    root.geometry(f"+{(root.winfo_screenwidth() - root.winfo_width()) // 2}+{(root.winfo_screenheight() - root.winfo_height()) // 2}")
    root.mainloop()


def main() -> None:
    parser = argparse.ArgumentParser(description="Gera perfis lineares de fita de LED.")
    parser.add_argument("--favorite", type=str, default=MANUAL_OPTION)
    parser.add_argument("--width", type=float, default=0.020)
    parser.add_argument("--height", type=float, default=0.015)
    parser.add_argument("--z-offset", type=float, default=0.0)
    parser.add_argument("--anchor", type=str, default="TopCenter")
    parser.add_argument("--no-ui", action="store_true")
    args, _ = parser.parse_known_args()

    action_flags = {"--favorite", "--width", "--height", "--z-offset", "--anchor"}
    if not args.no_ui and not any(a.split("=")[0] in action_flags for a in sys.argv[1:]):
        open_ui()
        return

    try:
        create_led_strips(
            favorite_name=args.favorite,
            width=args.width,
            height=args.height,
            z_offset=args.z_offset,
            anchor_point=args.anchor,
        )
    except RuntimeError as exc:
        print(exc)


if __name__ == "__main__":
    main()
