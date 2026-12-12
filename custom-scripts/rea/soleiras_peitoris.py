"""Soleiras e Peitoris (Tapir + Archicad 29)
Gera soleiras (portas) e peitoris (janelas) nos elementos selecionados ou nas paredes selecionadas,
com escolha de favorito e preview em tempo real.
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
MANUAL_OPTION = "(Laje Basica - Manual)"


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


def get_favorite_preview_b64(favorite_name: str, size: int = 140) -> str:
    res = run_tapir("GetFavoritePreviewImage", {
        "favorite": favorite_name,
        "imageType": "3D",
        "format": "png",
        "width": size,
        "height": size,
    })
    return str(res.get("previewImage") or "")


def _get_slab_favorites() -> list[str]:
    try:
        all_favs = get_favorites_by_type("Slab")
    except Exception:
        return [MANUAL_OPTION]
    keywords = ("pedra", "soleira", "peitoril", "marmore", "granito", "placa")
    prio = [f for f in all_favs if any(k in f.lower() for k in keywords)]
    rest = [f for f in all_favs if f not in prio]
    return prio + rest + [MANUAL_OPTION]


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


def create_sills_and_thresholds(
    favorite_name: str = MANUAL_OPTION,
    thickness: float = 0.020,
    projection: float = 0.025,
    z_offset: float = 0.0,
    target: str = "Portas e Janelas",
) -> int:
    include_doors = target in ("Portas e Janelas", "Somente Portas")
    include_windows = target in ("Portas e Janelas", "Somente Janelas")

    doors = get_selected_elements("Door") if include_doors else []
    windows = get_selected_elements("Window") if include_windows else []
    walls = get_selected_elements("Wall")

    if not doors and not windows and not walls:
        raise RuntimeError("Selecione portas, janelas ou paredes no Archicad.")

    use_favorite = bool(favorite_name and favorite_name != MANUAL_OPTION)
    selected_opening_guids = {get_guid(o) for o in doors + windows if get_guid(o)}
    wall_guids = {get_guid(w) for w in walls if get_guid(w)}

    opening_details_by_guid: dict[str, dict] = {}
    for item in get_details(doors + windows):
        g = get_guid(item)
        if g:
            opening_details_by_guid[g] = item

    if wall_guids:
        candidates: list[dict] = []
        if include_doors:
            candidates.extend(get_details_by_type("Door"))
        if include_windows:
            candidates.extend(get_details_by_type("Window"))
        for item in candidates:
            g = get_guid(item)
            owner_guid = (item.get("details", {}).get("ownerElementId") or {}).get("guid")
            if g and owner_guid in wall_guids:
                opening_details_by_guid[g] = item

    valid_openings: list[dict] = []
    owner_ids: list[dict] = []
    seen_owners: set[str] = set()

    for g, item in opening_details_by_guid.items():
        d = item.get("details", {})
        owner_guid = (d.get("ownerElementId") or {}).get("guid")
        if not owner_guid:
            continue
        if (g in selected_opening_guids) or (owner_guid in wall_guids):
            valid_openings.append(item)
            if owner_guid not in seen_owners:
                seen_owners.add(owner_guid)
                owner_ids.append(make_element_id(owner_guid))

    if not valid_openings:
        raise RuntimeError("Nenhuma porta ou janela valida encontrada.")

    owner_map = {get_guid(w): w for w in get_details(owner_ids) if get_guid(w)}

    slabs_data = []
    for item in valid_openings:
        d = item.get("details", {})
        owner_guid = (d.get("ownerElementId") or {}).get("guid")
        wall_item = owner_map.get(owner_guid)
        if not wall_item:
            continue

        wd = wall_item.get("details", {})
        beg = wd.get("begCoordinate")
        end = wd.get("endCoordinate")
        if not beg or not end:
            continue

        wall_len = distance_2d(beg, end)
        op_width = float(d.get("width", 0.0))
        if wall_len < 1e-4 or op_width < 1e-4:
            continue

        ux = (end["x"] - beg["x"]) / wall_len
        uy = (end["y"] - beg["y"]) / wall_len
        nx, ny = left_normal_2d(beg, end)
        c_shift = wall_center_shift(wd)

        obj_loc = float(d.get("centerOffset", 0.0))
        cx = beg["x"] + ux * obj_loc + nx * c_shift
        cy = beg["y"] + uy * obj_loc + ny * c_shift

        half_w = op_width * 0.5
        half_d = (wall_thickness(wd) * 0.5) + projection
        sill_h = float(d.get("sillHeight", 0.0))
        level = float(wd.get("bottomOffset", 0.0)) + sill_h + z_offset

        slab_payload: dict[str, Any] = {
            "level": level,
            "referencePlaneLocation": "Top",
            "floorIndex": int(wall_item.get("floorIndex", 0)),
            "polygonCoordinates": [
                {"x": cx - ux * half_w - nx * half_d, "y": cy - uy * half_w - ny * half_d},
                {"x": cx + ux * half_w - nx * half_d, "y": cy + uy * half_w - ny * half_d},
                {"x": cx + ux * half_w + nx * half_d, "y": cy + uy * half_w + ny * half_d},
                {"x": cx - ux * half_w + nx * half_d, "y": cy - uy * half_w + ny * half_d},
            ],
        }
        if use_favorite:
            slab_payload["favoriteName"] = favorite_name
            if thickness > 1e-4:
                slab_payload["thickness"] = thickness
        else:
            slab_payload["thickness"] = thickness if thickness > 1e-4 else 0.020
            slab_payload["structureType"] = "Basic"

        slabs_data.append(slab_payload)

    if not slabs_data:
        raise RuntimeError("Nenhuma soleira ou peitoril foi gerado.")

    run_tapir("CreateSlabs", {"slabsData": slabs_data})
    print(f"Soleiras/peitoris criados: {len(slabs_data)}")
    return len(slabs_data)


def _selection_status() -> str:
    doors = len(get_selected_elements("Door"))
    windows = len(get_selected_elements("Window"))
    walls = len(get_selected_elements("Wall"))
    if doors == 0 and windows == 0 and walls == 0:
        return "Nenhuma porta, janela ou parede selecionada."
    return f"Selecao atual: {doors} porta(s), {windows} janela(s), {walls} parede(s)."


def open_ui() -> None:
    import tkinter as tk
    from tkinter import ttk

    favorites = _get_slab_favorites()

    root = tk.Tk()
    root.title("Soleiras e Peitoris")
    root.resizable(False, False)
    style = ttk.Style(root)
    for t in ("vista", "clam", "default"):
        if t in style.theme_names():
            style.theme_use(t)
            break

    frame = ttk.Frame(root, padding=16)
    frame.grid(row=0, column=0, sticky="nsew")
    ttk.Label(frame, text="Soleiras e Peitoris", font=("Segoe UI", 12, "bold")).grid(row=0, column=0, columnspan=3, sticky="w")
    ttk.Label(frame, text="Escolha o favorito de laje, visualize o preview e gere soleiras/peitoris.", foreground="#555555", wraplength=560).grid(row=1, column=0, columnspan=3, sticky="w", pady=(2, 10))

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
    v_thick = tk.StringVar(value="0.020")
    v_proj = tk.StringVar(value="0.025")
    v_z = tk.StringVar(value="0.0")
    v_target = tk.StringVar(value="Portas e Janelas")

    ttk.Label(frame, text="Favorito / Material:").grid(row=4, column=0, sticky="w", padx=(0, 12), pady=4)
    fav_cb = ttk.Combobox(frame, textvariable=v_fav, values=favorites, state="readonly", width=40)
    fav_cb.grid(row=4, column=1, sticky="ew", pady=4)

    for r, (lbl, var) in enumerate([
        ("Espessura (m, 0 = do favorito):", v_thick),
        ("Aba alem da parede (m):", v_proj),
        ("Deslocamento vertical Z (m):", v_z),
    ], start=5):
        ttk.Label(frame, text=lbl).grid(row=r, column=0, sticky="w", padx=(0, 12), pady=4)
        ttk.Entry(frame, textvariable=var, width=26).grid(row=r, column=1, sticky="ew", pady=4)

    ttk.Label(frame, text="Aplicar em:").grid(row=8, column=0, sticky="w", padx=(0, 12), pady=4)
    ttk.Combobox(frame, textvariable=v_target, values=["Portas e Janelas", "Somente Portas", "Somente Janelas"], state="readonly", width=24).grid(row=8, column=1, sticky="ew", pady=4)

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
    res_lbl = ttk.Label(frame, textvariable=res_var, foreground="#1b5e20", wraplength=560)
    res_lbl.grid(row=9, column=0, columnspan=3, sticky="w", pady=(10, 4))

    def on_exec() -> None:
        try:
            count = create_sills_and_thresholds(
                favorite_name=v_fav.get(),
                thickness=float(v_thick.get().replace(",", ".")),
                projection=float(v_proj.get().replace(",", ".")),
                z_offset=float(v_z.get().replace(",", ".")),
                target=v_target.get(),
            )
            res_lbl.configure(foreground="#1b5e20")
            res_var.set(f"Sucesso: {count} soleira(s)/peitoril(is) criado(s).")
            refresh()
        except Exception as exc:
            res_lbl.configure(foreground="#b71c1c")
            res_var.set(f"Erro: {exc}")

    btns = ttk.Frame(frame)
    btns.grid(row=10, column=0, columnspan=3, sticky="e", pady=(8, 0))
    ttk.Button(btns, text="Fechar", command=root.destroy).grid(row=0, column=0, padx=(0, 8))
    ttk.Button(btns, text="Gerar Soleiras/Peitoris", command=on_exec).grid(row=0, column=1)
    root.bind("<Return>", lambda _e: on_exec())
    root.bind("<Escape>", lambda _e: root.destroy())
    root.update_idletasks()
    root.geometry(f"+{(root.winfo_screenwidth() - root.winfo_width()) // 2}+{(root.winfo_screenheight() - root.winfo_height()) // 2}")
    root.mainloop()


def main() -> None:
    parser = argparse.ArgumentParser(description="Gera soleiras e peitoris.")
    parser.add_argument("--favorite", type=str, default=MANUAL_OPTION)
    parser.add_argument("--thickness", type=float, default=0.020)
    parser.add_argument("--projection", type=float, default=0.025)
    parser.add_argument("--z-offset", type=float, default=0.0)
    parser.add_argument("--target", type=str, default="Portas e Janelas")
    parser.add_argument("--no-ui", action="store_true")
    args, _ = parser.parse_known_args()

    action_flags = {"--favorite", "--thickness", "--projection", "--z-offset", "--target"}
    if not args.no_ui and not any(a.split("=")[0] in action_flags for a in sys.argv[1:]):
        open_ui()
        return

    try:
        create_sills_and_thresholds(
            favorite_name=args.favorite,
            thickness=args.thickness,
            projection=args.projection,
            z_offset=args.z_offset,
            target=args.target,
        )
    except RuntimeError as exc:
        print(exc)


if __name__ == "__main__":
    main()
