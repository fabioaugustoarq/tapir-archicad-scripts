"""Espacador de Cotas (Tapir + Archicad 29)
Uniformiza o espacamento entre linhas de cotas selecionadas no Archicad.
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


def get_selected_dimensions() -> list[dict[str, Any]]:
    elements = run_tapir("GetSelectedElements", {}).get("elements") or []
    if not elements:
        return []
    return [
        make_element_id(get_guid(it))
        for it in get_details(elements, fields=["elementId", "type"])
        if it.get("type") == "Dimension" and get_guid(it)
    ]


def get_drawing_scale() -> float:
    try:
        res = run_tapir("GetCurrentWindowDrawingScale", {})
        for key in ("drawingScale", "scale", "value"):
            if key in res and float(res[key]) > 0:
                return float(res[key])
    except Exception:
        pass
    return 50.0


def _extract_dim_geom(item: dict[str, Any], fallback_data: dict[str, Any] | None = None) -> tuple[tuple[float, float], tuple[float, float]] | None:
    d = item.get("details", {}) if isinstance(item, dict) else {}
    src = d if (d.get("referencePoint") or d.get("refPoint")) else (fallback_data or d)

    ref = src.get("referencePoint") or src.get("refPoint")
    direction = src.get("direction")

    if isinstance(ref, dict) and isinstance(direction, dict):
        dx = float(direction.get("x", 0.0))
        dy = float(direction.get("y", 0.0))
        length = math.hypot(dx, dy)
        if length > 1e-9:
            return (float(ref["x"]), float(ref["y"])), (dx / length, dy / length)
    return None


def _group_parallel_dimensions(
    items: list[tuple[str, tuple[float, float], tuple[float, float]]],
    angle_tol_deg: float = 1.5,
) -> list[list[tuple[str, tuple[float, float], tuple[float, float]]]]:
    groups: list[tuple[tuple[float, float], list[tuple[str, tuple[float, float], tuple[float, float]]]]] = []
    cos_tol = math.cos(math.radians(angle_tol_deg))

    for guid, ref, u in items:
        placed = False
        for g_u, g_list in groups:
            dot = abs(u[0] * g_u[0] + u[1] * g_u[1])
            if dot >= cos_tol:
                # Alinha o vetor direcao ao mesmo sentido do grupo
                if (u[0] * g_u[0] + u[1] * g_u[1]) < 0:
                    u = (-u[0], -u[1])
                g_list.append((guid, ref, u))
                placed = True
                break
        if not placed:
            # Padroniza sentido canonico (primeiro eixo positivo)
            if abs(u[0]) > 1e-6:
                if u[0] < 0:
                    u = (-u[0], -u[1])
            elif u[1] < 0:
                u = (-u[0], -u[1])
            groups.append((u, [(guid, ref, u)]))

    return [g_list for _, g_list in groups if len(g_list) >= 2]


def space_dimensions(
    spacing: float = 7.0,
    unit: str = "mm no papel (escala atual)",
    anchor: str = "Manter primeira (esquerda/baixo)",
) -> tuple[int, int]:
    """Retorna (cotas_movidas, grupos_processados)."""
    if spacing <= 0:
        raise RuntimeError("O espacamento deve ser maior que zero.")

    selected = get_selected_dimensions()
    if len(selected) < 2:
        raise RuntimeError("Selecione ao menos 2 cotas lineares no Archicad.")

    details_list = get_details(selected)
    dim_data_list: list[dict[str, Any]] = []
    try:
        dim_data_list = run_tapir("GetDimensionData", {"elements": selected}).get("dimensions") or []
    except Exception:
        dim_data_list = []

    parsed: list[tuple[str, tuple[float, float], tuple[float, float]]] = []
    for idx, item in enumerate(details_list):
        guid = get_guid(item)
        if not guid:
            continue
        fb = dim_data_list[idx] if idx < len(dim_data_list) and isinstance(dim_data_list[idx], dict) else None
        geom = _extract_dim_geom(item, fb)
        if geom:
            parsed.append((guid, geom[0], geom[1]))

    groups = _group_parallel_dimensions(parsed)
    if not groups:
        raise RuntimeError("Nao foram encontradas ao menos 2 cotas paralelas na selecao.")

    if "mm" in unit.lower():
        scale = get_drawing_scale()
        model_spacing = (spacing / 1000.0) * scale
    else:
        model_spacing = spacing

    moves: list[dict[str, Any]] = []
    for grp in groups:
        ux, uy = grp[0][2]
        nx, ny = -uy, ux

        projected = []
        for guid, (rx, ry), _ in grp:
            pos = rx * nx + ry * ny
            projected.append((pos, guid))
        projected.sort(key=lambda t: t[0])

        n = len(projected)
        if "ultima" in anchor.lower():
            base_pos = projected[-1][0] - (n - 1) * model_spacing
        elif "centralizar" in anchor.lower():
            mid = (projected[0][0] + projected[-1][0]) * 0.5
            base_pos = mid - ((n - 1) * model_spacing) * 0.5
        else:
            base_pos = projected[0][0]

        for k, (cur_pos, guid) in enumerate(projected):
            target_pos = base_pos + k * model_spacing
            delta = target_pos - cur_pos
            if abs(delta) > 1e-5:
                moves.append({
                    "elementId": {"guid": guid},
                    "moveVector": {"x": nx * delta, "y": ny * delta, "z": 0.0},
                })

    if moves:
        run_tapir("MoveElements", {"elementsWithMoveVectors": moves})

    print(f"Cotas espacadas: {len(moves)} movida(s) em {len(groups)} grupo(s).")
    return len(moves), len(groups)


def _selection_status() -> str:
    dims = len(get_selected_dimensions())
    scale = get_drawing_scale()
    if dims == 0:
        return f"Nenhuma cota selecionada. (Escala atual: 1:{scale:g})"
    return f"Selecao atual: {dims} cota(s) linear(es) | Escala: 1:{scale:g}"


def open_ui() -> None:
    import tkinter as tk
    from tkinter import ttk

    root = tk.Tk()
    root.title("Espacador de Cotas")
    root.resizable(False, False)
    style = ttk.Style(root)
    for t in ("vista", "clam", "default"):
        if t in style.theme_names():
            style.theme_use(t)
            break

    frame = ttk.Frame(root, padding=16)
    frame.grid(row=0, column=0, sticky="nsew")
    ttk.Label(frame, text="Espacador de Cotas", font=("Segoe UI", 12, "bold")).grid(row=0, column=0, columnspan=2, sticky="w")
    ttk.Label(frame, text="Uniformiza a distancia entre linhas de cotas paralelas selecionadas.", foreground="#555555", wraplength=420).grid(row=1, column=0, columnspan=2, sticky="w", pady=(2, 10))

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

    v_spacing = tk.StringVar(value="7.0")
    v_unit = tk.StringVar(value="mm no papel (escala atual)")
    v_anchor = tk.StringVar(value="Manter primeira (esquerda/baixo)")

    ttk.Label(frame, text="Espacamento entre linhas:").grid(row=4, column=0, sticky="w", padx=(0, 12), pady=4)
    ttk.Entry(frame, textvariable=v_spacing, width=28).grid(row=4, column=1, sticky="ew", pady=4)

    ttk.Label(frame, text="Unidade:").grid(row=5, column=0, sticky="w", padx=(0, 12), pady=4)
    ttk.Combobox(
        frame,
        textvariable=v_unit,
        values=["mm no papel (escala atual)", "metros no modelo"],
        state="readonly",
        width=28,
    ).grid(row=5, column=1, sticky="ew", pady=4)

    ttk.Label(frame, text="Linha de referencia fixa:").grid(row=6, column=0, sticky="w", padx=(0, 12), pady=4)
    ttk.Combobox(
        frame,
        textvariable=v_anchor,
        values=[
            "Manter primeira (esquerda/baixo)",
            "Manter ultima (direita/cima)",
            "Centralizar no ponto medio",
        ],
        state="readonly",
        width=28,
    ).grid(row=6, column=1, sticky="ew", pady=4)

    res_var = tk.StringVar(value="")
    res_lbl = ttk.Label(frame, textvariable=res_var, foreground="#1b5e20", wraplength=420)
    res_lbl.grid(row=7, column=0, columnspan=2, sticky="w", pady=(10, 4))

    def on_exec() -> None:
        try:
            moved, grps = space_dimensions(
                spacing=float(v_spacing.get().replace(",", ".")),
                unit=v_unit.get(),
                anchor=v_anchor.get(),
            )
            res_lbl.configure(foreground="#1b5e20")
            if moved == 0:
                res_var.set(f"As cotas em {grps} grupo(s) ja estavam com esse espacamento.")
            else:
                res_var.set(f"Sucesso: {moved} linha(s) de cota ajustada(s) em {grps} grupo(s).")
            refresh()
        except Exception as exc:
            res_lbl.configure(foreground="#b71c1c")
            res_var.set(f"Erro: {exc}")

    btns = ttk.Frame(frame)
    btns.grid(row=8, column=0, columnspan=2, sticky="e", pady=(8, 0))
    ttk.Button(btns, text="Fechar", command=root.destroy).grid(row=0, column=0, padx=(0, 8))
    ttk.Button(btns, text="Espacar Cotas", command=on_exec).grid(row=0, column=1)
    root.bind("<Return>", lambda _e: on_exec())
    root.bind("<Escape>", lambda _e: root.destroy())
    root.update_idletasks()
    root.geometry(f"+{(root.winfo_screenwidth() - root.winfo_width()) // 2}+{(root.winfo_screenheight() - root.winfo_height()) // 2}")
    root.mainloop()


def main() -> None:
    parser = argparse.ArgumentParser(description="Uniformiza o espacamento entre linhas de cotas.")
    parser.add_argument("--spacing", type=float, default=7.0)
    parser.add_argument("--unit", type=str, default="mm no papel (escala atual)")
    parser.add_argument("--anchor", type=str, default="Manter primeira (esquerda/baixo)")
    parser.add_argument("--no-ui", action="store_true")
    args, _ = parser.parse_known_args()

    action_flags = {"--spacing", "--unit", "--anchor"}
    if not args.no_ui and not any(a.split("=")[0] in action_flags for a in sys.argv[1:]):
        open_ui()
        return

    try:
        space_dimensions(spacing=args.spacing, unit=args.unit, anchor=args.anchor)
    except RuntimeError as exc:
        print(exc)


if __name__ == "__main__":
    main()
