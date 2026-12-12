"""Verificar Angulo das Paredes (Tapir + Archicad 29)
Identifica, seleciona e destaca paredes fora de multiplos de 45 ou 90 graus.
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


def check_wall_angles(
    step_deg: float = 90.0,
    tolerance_deg: float = 0.05,
    only_selected: bool = False,
) -> tuple[list[dict], int]:
    selected_walls = get_selected_elements("Wall")
    if only_selected:
        if not selected_walls:
            raise RuntimeError("Nenhuma parede selecionada no Archicad.")
        wall_details = get_details(selected_walls)
    elif selected_walls:
        wall_details = get_details(selected_walls)
    else:
        wall_details = get_details_by_type("Wall")

    if not wall_details:
        raise RuntimeError("Nenhuma parede encontrada no projeto.")

    off_angle_items: list[dict] = []
    off_angle_ids: list[dict] = []
    checked = 0

    for item in wall_details:
        d = item.get("details", {})
        if abs(float(d.get("arcAngle", 0.0))) > 1e-6:
            continue
        beg = d.get("begCoordinate")
        end = d.get("endCoordinate")
        if not beg or not end:
            continue

        dx = end["x"] - beg["x"]
        dy = end["y"] - beg["y"]
        if math.hypot(dx, dy) < 1e-4:
            continue

        checked += 1
        angle_deg = math.degrees(math.atan2(dy, dx)) % 360.0
        rem = angle_deg % step_deg
        diff = min(rem, step_deg - rem)
        if diff > tolerance_deg:
            guid = get_guid(item)
            if guid:
                off_angle_ids.append(make_element_id(guid))
                off_angle_items.append({"id": item.get("id") or guid[:8], "angle": angle_deg, "diff": diff})

    all_selected = [make_element_id(get_guid(e)) for e in get_selected_elements() if get_guid(e)]
    run_tapir("ChangeSelectionOfElements", {
        "addElementsToSelection": off_angle_ids,
        "removeElementsFromSelection": all_selected,
    })

    try:
        if off_angle_ids:
            run_tapir("HighlightElements", {
                "elements": off_angle_ids,
                "highlightedColors": [[255, 40, 40, 255]] * len(off_angle_ids),
                "nonHighlightedColor": [190, 190, 190, 100],
            })
        else:
            run_tapir("HighlightElements", {"elements": [], "highlightedColors": []})
    except Exception:
        pass

    if off_angle_items:
        print(f"Paredes fora do esquadro selecionadas e destacadas: {len(off_angle_items)} de {checked}")
    else:
        print(f"OK! Todas as {checked} paredes verificadas estao alinhadas ao passo de {step_deg} graus.")
    return off_angle_items, checked


def _selection_status() -> str:
    walls = len(get_selected_elements("Wall"))
    if walls == 0:
        return "Nenhuma parede selecionada (verificara todas as paredes do projeto)."
    return f"Selecao atual: {walls} parede(s) selecionada(s)."


def open_ui() -> None:
    import tkinter as tk
    from tkinter import messagebox, ttk

    root = tk.Tk()
    root.title("Verificar Angulo das Paredes")
    root.resizable(False, False)
    style = ttk.Style(root)
    for t in ("vista", "clam", "default"):
        if t in style.theme_names():
            style.theme_use(t)
            break

    frame = ttk.Frame(root, padding=16)
    frame.grid(row=0, column=0, sticky="nsew")
    ttk.Label(frame, text="Verificar Angulo das Paredes", font=("Segoe UI", 12, "bold")).grid(row=0, column=0, columnspan=2, sticky="w")
    ttk.Label(frame, text="Verifica paredes fora de multiplos do angulo escolhido, seleciona e destaca no Archicad.", foreground="#555555", wraplength=400).grid(row=1, column=0, columnspan=2, sticky="w", pady=(2, 10))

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

    v_step = tk.StringVar(value="90")
    v_tol = tk.StringVar(value="0.05")
    v_only = tk.BooleanVar(value=False)

    ttk.Label(frame, text="Passo angular (graus):").grid(row=4, column=0, sticky="w", padx=(0, 12), pady=4)
    ttk.Combobox(frame, textvariable=v_step, values=["90", "45", "30", "15"], state="readonly", width=22).grid(row=4, column=1, sticky="ew", pady=4)
    ttk.Label(frame, text="Tolerancia (graus):").grid(row=5, column=0, sticky="w", padx=(0, 12), pady=4)
    ttk.Entry(frame, textvariable=v_tol, width=24).grid(row=5, column=1, sticky="ew", pady=4)
    ttk.Checkbutton(frame, text="Exigir paredes selecionadas", variable=v_only).grid(row=6, column=0, columnspan=2, sticky="w", pady=4)

    res_var = tk.StringVar(value="")
    res_lbl = ttk.Label(frame, textvariable=res_var, foreground="#1b5e20", wraplength=400)
    res_lbl.grid(row=7, column=0, columnspan=2, sticky="w", pady=(10, 4))

    def on_exec() -> None:
        try:
            step = float(v_step.get().replace(",", "."))
            tol = float(v_tol.get().replace(",", "."))
            off_items, checked = check_wall_angles(step_deg=step, tolerance_deg=tol, only_selected=bool(v_only.get()))
            if not off_items:
                msg = f"OK! Todas as {checked} parede(s) verificadas estao alinhadas a multiplos de {step:g} graus."
                res_lbl.configure(foreground="#1b5e20")
                res_var.set(msg)
                messagebox.showinfo("Verificacao de Angulos - OK", msg)
            else:
                preview = "\n".join(f"- {it['id']}: {it['angle']:.2f}° (desvio {it['diff']:.2f}°)" for it in off_items[:12])
                if len(off_items) > 12:
                    preview += f"\n... e mais {len(off_items) - 12} parede(s)."
                warn_msg = (
                    f"Encontradas {len(off_items)} de {checked} parede(s) fora de multiplos de {step:g}°.\n"
                    f"Elas foram selecionadas e destacadas em vermelho no Archicad:\n\n{preview}"
                )
                res_lbl.configure(foreground="#b71c1c")
                res_var.set(f"Atencao: {len(off_items)} de {checked} parede(s) selecionadas e destacadas.")
                messagebox.showwarning("Paredes Fora do Esquadro", warn_msg)
            refresh()
        except Exception as exc:
            res_lbl.configure(foreground="#b71c1c")
            res_var.set(f"Erro: {exc}")

    btns = ttk.Frame(frame)
    btns.grid(row=8, column=0, columnspan=2, sticky="e", pady=(8, 0))
    ttk.Button(btns, text="Fechar", command=root.destroy).grid(row=0, column=0, padx=(0, 8))
    ttk.Button(btns, text="Verificar Paredes", command=on_exec).grid(row=0, column=1)
    root.bind("<Return>", lambda _e: on_exec())
    root.bind("<Escape>", lambda _e: root.destroy())
    root.update_idletasks()
    root.geometry(f"+{(root.winfo_screenwidth() - root.winfo_width()) // 2}+{(root.winfo_screenheight() - root.winfo_height()) // 2}")
    root.mainloop()


def main() -> None:
    parser = argparse.ArgumentParser(description="Verifica paredes fora de angulos ortogonais/45 graus.")
    parser.add_argument("--step", type=float, default=90.0)
    parser.add_argument("--tolerance", type=float, default=0.05)
    parser.add_argument("--no-ui", action="store_true")
    args, _ = parser.parse_known_args()

    action_flags = {"--step", "--tolerance"}
    if not args.no_ui and not any(a.split("=")[0] in action_flags for a in sys.argv[1:]):
        open_ui()
        return

    try:
        check_wall_angles(step_deg=args.step, tolerance_deg=args.tolerance)
    except RuntimeError as exc:
        print(exc)


if __name__ == "__main__":
    main()
