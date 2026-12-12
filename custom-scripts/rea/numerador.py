"""Numerador de Elementos (Tapir + Archicad 29)
Numera sequencialmente os IDs dos elementos selecionados.
"""

from __future__ import annotations

import argparse
import json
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


def get_selected_elements() -> list[dict[str, Any]]:
    return run_tapir("GetSelectedElements", {}).get("elements") or []


def _get_coords_by_guid(selected: list[dict]) -> dict[str, tuple[float, float]]:
    coords_by_guid: dict[str, tuple[float, float]] = {}
    bounds_res = run_tapir("Get3DBoundingBoxes", {"elements": selected}).get("boundingBoxes") or []
    missing_2d: list[dict] = []

    for elem, box in zip(selected, bounds_res):
        guid = get_guid(elem)
        bb = box.get("boundingBox3D") if isinstance(box, dict) else None
        if guid and bb:
            cx = (bb.get("xMin", 0.0) + bb.get("xMax", 0.0)) * 0.5
            cy = (bb.get("yMin", 0.0) + bb.get("yMax", 0.0)) * 0.5
            coords_by_guid[guid] = (cx, cy)
        elif guid:
            missing_2d.append(make_element_id(guid))

    if missing_2d:
        try:
            b2d_res = run_tapir("Get2DBoundingBoxes", {"elements": missing_2d}).get("boundingBoxes") or []
            for elem, box in zip(missing_2d, b2d_res):
                guid = get_guid(elem)
                bb = box.get("boundingBox2D") if isinstance(box, dict) else None
                if guid and bb:
                    cx = (bb.get("xMin", 0.0) + bb.get("xMax", 0.0)) * 0.5
                    cy = (bb.get("yMin", 0.0) + bb.get("yMax", 0.0)) * 0.5
                    coords_by_guid[guid] = (cx, cy)
        except Exception:
            pass

    return coords_by_guid


def number_elements(
    prefix: str = "E",
    start: int = 1,
    step: int = 1,
    pad: int = 2,
    order_mode: str = "Topo -> Baixo, Esq -> Dir",
) -> tuple[int, str, str]:
    selected = get_selected_elements()
    if not selected:
        raise RuntimeError("Selecione os elementos que deseja numerar no Archicad.")

    coords_by_guid = _get_coords_by_guid(selected)

    if order_mode == "Esq -> Dir, Topo -> Baixo":
        ordered = sorted(
            selected,
            key=lambda e: (
                round(coords_by_guid.get(get_guid(e), (0.0, 0.0))[0], 1),
                -coords_by_guid.get(get_guid(e), (0.0, 0.0))[1],
            ),
        )
    else:
        ordered = sorted(
            selected,
            key=lambda e: (
                -round(coords_by_guid.get(get_guid(e), (0.0, 0.0))[1], 1),
                coords_by_guid.get(get_guid(e), (0.0, 0.0))[0],
            ),
        )

    payload = []
    current = start
    first_id = ""
    last_id = ""
    for elem in ordered:
        new_id = f"{prefix}{current:0{pad}d}"
        if not first_id:
            first_id = new_id
        last_id = new_id
        payload.append({
            "elementId": make_element_id(get_guid(elem))["elementId"],
            "details": {"id": new_id},
        })
        current += step

    run_tapir("SetDetailsOfElements", {"elementsWithDetails": payload})
    print(f"Elementos numerados: {len(payload)} ({first_id} .. {last_id})")
    return len(payload), first_id, last_id


def _selection_status() -> str:
    count = len(get_selected_elements())
    if count == 0:
        return "Nenhum elemento selecionado no Archicad."
    return f"Selecao atual: {count} elemento(s) selecionado(s)."


def open_ui() -> None:
    import tkinter as tk
    from tkinter import ttk

    root = tk.Tk()
    root.title("Numerador de Elementos")
    root.resizable(False, False)
    style = ttk.Style(root)
    for t in ("vista", "clam", "default"):
        if t in style.theme_names():
            style.theme_use(t)
            break

    frame = ttk.Frame(root, padding=16)
    frame.grid(row=0, column=0, sticky="nsew")
    ttk.Label(frame, text="Numerador de Elementos", font=("Segoe UI", 12, "bold")).grid(row=0, column=0, columnspan=2, sticky="w")
    ttk.Label(frame, text="Numera sequencialmente os IDs dos elementos selecionados no Archicad.", foreground="#555555", wraplength=400).grid(row=1, column=0, columnspan=2, sticky="w", pady=(2, 10))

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

    v_prefix = tk.StringVar(value="E")
    v_start = tk.StringVar(value="1")
    v_step = tk.StringVar(value="1")
    v_pad = tk.StringVar(value="2")
    v_order = tk.StringVar(value="Topo -> Baixo, Esq -> Dir")

    for r, (lbl, var) in enumerate([
        ("Prefixo do ID:", v_prefix),
        ("Numero inicial:", v_start),
        ("Incremento:", v_step),
        ("Digitos (zero a esquerda):", v_pad),
    ], start=4):
        ttk.Label(frame, text=lbl).grid(row=r, column=0, sticky="w", padx=(0, 12), pady=4)
        ttk.Entry(frame, textvariable=var, width=26).grid(row=r, column=1, sticky="ew", pady=4)

    ttk.Label(frame, text="Ordem de numeracao:").grid(row=8, column=0, sticky="w", padx=(0, 12), pady=4)
    ttk.Combobox(frame, textvariable=v_order, values=["Topo -> Baixo, Esq -> Dir", "Esq -> Dir, Topo -> Baixo"], state="readonly", width=24).grid(row=8, column=1, sticky="ew", pady=4)

    res_var = tk.StringVar(value="")
    res_lbl = ttk.Label(frame, textvariable=res_var, foreground="#1b5e20", wraplength=400)
    res_lbl.grid(row=9, column=0, columnspan=2, sticky="w", pady=(10, 4))

    def on_exec() -> None:
        try:
            count, first_id, last_id = number_elements(
                prefix=v_prefix.get(),
                start=int(v_start.get().strip()),
                step=int(v_step.get().strip()),
                pad=int(v_pad.get().strip()),
                order_mode=v_order.get(),
            )
            res_lbl.configure(foreground="#1b5e20")
            res_var.set(f"Sucesso: {count} elemento(s) numerado(s) ({first_id} .. {last_id}).")
            refresh()
        except Exception as exc:
            res_lbl.configure(foreground="#b71c1c")
            res_var.set(f"Erro: {exc}")

    btns = ttk.Frame(frame)
    btns.grid(row=10, column=0, columnspan=2, sticky="e", pady=(8, 0))
    ttk.Button(btns, text="Fechar", command=root.destroy).grid(row=0, column=0, padx=(0, 8))
    ttk.Button(btns, text="Numerar Elementos", command=on_exec).grid(row=0, column=1)
    root.bind("<Return>", lambda _e: on_exec())
    root.bind("<Escape>", lambda _e: root.destroy())
    root.update_idletasks()
    root.geometry(f"+{(root.winfo_screenwidth() - root.winfo_width()) // 2}+{(root.winfo_screenheight() - root.winfo_height()) // 2}")
    root.mainloop()


def main() -> None:
    parser = argparse.ArgumentParser(description="Numera sequencialmente elementos selecionados.")
    parser.add_argument("--prefix", type=str, default="E")
    parser.add_argument("--start", type=int, default=1)
    parser.add_argument("--step", type=int, default=1)
    parser.add_argument("--pad", type=int, default=2)
    parser.add_argument("--no-ui", action="store_true")
    args, _ = parser.parse_known_args()

    action_flags = {"--prefix", "--start", "--step", "--pad"}
    if not args.no_ui and not any(a.split("=")[0] in action_flags for a in sys.argv[1:]):
        open_ui()
        return

    try:
        number_elements(prefix=args.prefix, start=args.start, step=args.step, pad=args.pad)
    except RuntimeError as exc:
        print(exc)


if __name__ == "__main__":
    main()
