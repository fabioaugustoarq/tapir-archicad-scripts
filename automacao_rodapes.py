"""Automação para criar Perfis Complexos e Favoritos de Rodapés no Archicad via Tapir MCP."""

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

from dxf_profile_extractor import extract_profile_from_dxf

UVX_PATH = shutil.which("uvx") or str(Path.home() / ".local" / "bin" / "uvx.exe")

# IDs do Template BPA 29.tpl
TEMPLATE_BASE_FAVORITE = "Rodapé 3533 branco de poliestireno com 150mm de altura Santa Luzia"
FAVORITE_FOLDER = ["20 - Rodapé"]
LAYER_INDEX_RODAPE = 41  # ARQ - Rodapé

BUILDING_MATERIAL_PLASTICO = "803B4032-2F2B-4D97-B452-129F78E58555"

CLASSIFICATION_SYSTEM_ID = "30268347-4BB9-42C3-B312-A3789E4F40A2"
CLASSIFICATION_ITEM_ID = "ECCBAAC7-9E13-4B31-814D-61F9E37B34D3"

PROP_ESPECIFICACAO = "EB959ACA-0260-43D1-99CC-60593CB6B0DE"
PROP_MODELO = "DFBE4E94-0A80-4F43-94ED-D235D16BD13E"
PROP_FABRICANTE = "5405D1CE-660A-4C6F-A6D3-40878FA5E0A8"

SURFACES_BY_COLOR = {
    "branco": "C83743EF-C6E7-45A4-94D8-9CF80FA1ABE1",  # Pintura - Branco Polido
    "preto": "8529BDE4-40D4-4E81-93A8-7394E910694A",   # Pintura - Preto Marfim
    "cinza": "9654FAD1-7970-40B1-A2E2-D111BC933161",   # Pintura - Cinza Escuro
}


class TapirClient:
    """Cliente JSON-RPC stdio para o servidor Archicad Tapir MCP."""

    def __init__(self) -> None:
        self._req_id = 0
        self.proc = subprocess.Popen(
            [UVX_PATH, "--native-tls", "--from", "tapir-archicad-mcp", "archicad-server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
        )
        self._initialize()

    def _send(self, msg: dict) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()

    def _read(self) -> dict:
        assert self.proc.stdout is not None
        while True:
            line = self.proc.stdout.readline()
            if not line:
                raise RuntimeError("Conexão com archicad-server encerrada inesperadamente.")
            line = line.strip()
            if line:
                return json.loads(line)

    def _initialize(self) -> None:
        self._req_id += 1
        self._send(
            {
                "jsonrpc": "2.0",
                "id": self._req_id,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "automacao-rodapes", "version": "1.0.0"},
                },
            }
        )
        self._read()
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def call_raw(self, tool_name: str, arguments: dict) -> dict:
        self._req_id += 1
        self._send(
            {
                "jsonrpc": "2.0",
                "id": self._req_id,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": arguments},
            }
        )
        resp = self._read()
        if "error" in resp:
            raise RuntimeError(f"Erro MCP em {tool_name}: {resp['error']}")
        result = resp.get("result", {})
        if result.get("isError"):
            raise RuntimeError(f"Erro da ferramenta {tool_name}: {result}")
        if "structuredContent" in result:
            return result["structuredContent"]
        text = result.get("content", [{}])[0].get("text", "{}")
        return json.loads(text)

    def call_archicad(self, command_name: str, port: int, params: dict | None = None) -> dict:
        args = {"port": port}
        if params is not None:
            args["params"] = params
        return self.call_raw("archicad_call_tool", {"name": command_name, "arguments": args})

    def close(self) -> None:
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()


def resolve_surface_guid(cor: str) -> str | None:
    cor_lower = cor.lower()
    if "branco" in cor_lower:
        return SURFACES_BY_COLOR["branco"]
    if "preto" in cor_lower:
        return SURFACES_BY_COLOR["preto"]
    if "cinza" in cor_lower:
        return SURFACES_BY_COLOR["cinza"]
    return None


def build_profile_payload(item: dict, dxf_dir: Path) -> dict:
    """Monta o payload de criação de perfil complexo a partir do DXF exato (ou fallback)."""
    profile_name = f"SL - {item['codigo']} ({item['altura_mm']}x{item['espessura_mm']}mm)"
    dxf_path = dxf_dir / f"{item['sku']}.dxf"

    if item.get("sourceProfileGuid"):
        base_h = item.get("sourceBaseHeightMm", item["altura_mm"]) / 1000.0
        h = round(item["altura_mm"] / 1000.0, 4)
        payload = {
            "name": profile_name,
            "wallType": True,
            "beamType": False,
            "coluType": False,
            "handrailType": False,
            "otherGDLObjectType": False,
            "sourceAttributeId": {"attributeId": {"guid": item["sourceProfileGuid"]}},
        }
        delta_y = round(h - base_h, 4)
        if abs(delta_y) > 1e-5:
            payload["moveVertices"] = [
                {"region": {"yMin": round(base_h * 0.5, 4)}, "vector": {"x": 0.0, "y": delta_y}}
            ]
        return payload

    if dxf_path.exists():
        geom = extract_profile_from_dxf(dxf_path, item["altura_mm"], item["espessura_mm"])
        contour: dict = {"polygonCoordinates": geom["polygonCoordinates"]}
        if geom.get("polygonArcs"):
            contour["polygonArcs"] = geom["polygonArcs"]
        w = round(geom["width_mm"] / 1000.0, 5)
        h = round(geom["height_mm"] / 1000.0, 5)
    else:
        w = round(item["espessura_mm"] / 1000.0, 4)
        h = round(item["altura_mm"] / 1000.0, 4)
        contour = {
            "polygonCoordinates": [
                {"x": 0.0, "y": 0.0},
                {"x": w, "y": 0.0},
                {"x": w, "y": h},
                {"x": 0.0, "y": h},
            ]
        }

    return {
        "name": profile_name,
        "wallType": True,
        "beamType": False,
        "coluType": False,
        "handrailType": False,
        "otherGDLObjectType": False,
        "replaceSkins": True,
        "newSkins": [
            {
                "contours": [contour],
                "buildingMaterialId": {"attributeId": {"guid": BUILDING_MATERIAL_PLASTICO}},
                "isCore": False,
                "isFinish": True,
            }
        ],
        "stretchZones": {
            "horizontal": {"min": 0.0, "max": w},
            "vertical": {"min": 0.0, "max": round(max(h - 0.005, h * 0.5), 4)},
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Automatiza perfis complexos e favoritos de rodapés no Archicad.")
    parser.add_argument("--catalogo", default="catalogos/santa_luzia_rodapes.json", help="Caminho do catálogo JSON.")
    parser.add_argument("--colecao", default="Coleção Moderna", help="Filtrar por coleção (ou 'ALL' para todas).")
    parser.add_argument("--overwrite", action="store_true", help="Sobrescreve favoritos já existentes com mesmo nome.")
    parser.add_argument("--port", type=int, default=None, help="Porta do Archicad (opcional; detecta automaticamente se omitido).")
    parser.add_argument("--dry-run", action="store_true", help="Apenas simula e imprime os itens sem alterar o Archicad.")
    args = parser.parse_args()

    catalog_path = Path(args.catalogo)
    if not catalog_path.is_absolute():
        catalog_path = Path(__file__).parent / catalog_path

    data = json.loads(catalog_path.read_text(encoding="utf-8"))
    produtos = data["produtos"]
    if args.colecao.upper() != "ALL":
        produtos = [p for p in produtos if p["colecao"].lower() == args.colecao.lower()]

    if not produtos:
        print(f"Nenhum produto encontrado para coleção: {args.colecao}")
        sys.exit(1)

    print(f"Produtos selecionados ({args.colecao}): {len(produtos)}")
    if args.dry_run:
        for p in produtos:
            spec = f"Rodapé Poliestireno Santa Luzia {p['codigo']} {p['cor']} - {p['altura_mm']}x{p['espessura_mm']}mm"
            print(f"  [DRY-RUN] {p['nome']} Santa Luzia | Perfil: SL - {p['codigo']} | Espec: {spec}")
        return

    client = TapirClient()
    created_wall_guids: list[str] = []
    try:
        if args.port is not None:
            port = args.port
            print(f"Usando porta Archicad informada: {port}", flush=True)
        else:
            disc = client.call_raw("discovery_list_active_archicads", {})
            active = disc.get("activeInstances", [])
            if not active:
                raise RuntimeError("Nenhuma instância ativa do Archicad encontrada.")
            port = active[0]["port"]
            print(f"Conectado ao Archicad porta {port}: {active[0].get('projectName')}", flush=True)

        # 1. Criar/atualizar todos os perfis complexos em lote
        dxf_dir = Path(__file__).parent / "dxfs"
        profile_payloads = [build_profile_payload(p, dxf_dir) for p in produtos]
        prof_res = client.call_archicad(
            "attributes_create_profiles",
            port,
            {"profileDataArray": profile_payloads, "overwriteExisting": True},
        )
        profile_ids = [r["attributeId"]["guid"] for r in prof_res["attributeIds"]]
        print(f"Perfis complexos criados/atualizados: {len(profile_ids)}", flush=True)

        # 2. Verificar favoritos existentes para idempotência
        fav_res = client.call_archicad("favorites_get_all_favorites", port, {"elementType": "Wall"})
        existing_favs = {f["name"] for f in fav_res.get("favorites", [])}

        # 3. Criar paredes temporárias (fora da área de desenho) herdando o padrão do template
        walls_data = []
        fav_specs = []
        for idx, (item, prof_guid) in enumerate(zip(produtos, profile_ids)):
            fav_name = f"{item['nome']} {data['fabricante']}"
            if fav_name in existing_favs and not args.overwrite:
                print(f"  [SKIP] Favorito já existe: {fav_name}")
                continue

            y_pos = 1000.0 + idx * 2.0
            wall_entry = {
                "favoriteName": TEMPLATE_BASE_FAVORITE,
                "layerIndex": LAYER_INDEX_RODAPE,
                "begCoordinate": {"x": 1000.0, "y": y_pos},
                "endCoordinate": {"x": 1001.0, "y": y_pos},
                "height": round(item["altura_mm"] / 1000.0, 4),
                "structureType": "Profile",
                "profileId": {"guid": prof_guid},
            }
            surf_guid = resolve_surface_guid(item["cor"])
            if surf_guid:
                override = {"overridden": True, "attributeId": {"guid": surf_guid}}
                wall_entry["referenceMaterial"] = override
                wall_entry["oppositeMaterial"] = override
                wall_entry["sideMaterial"] = override

            walls_data.append(wall_entry)
            fav_specs.append((fav_name, item))

        if not walls_data:
            print("Nenhum favorito novo para criar.")
            return

        if args.overwrite:
            to_delete = [name for name, _ in fav_specs if name in existing_favs]
            if to_delete:
                client.call_archicad("favorites_delete_favorites", port, {"favorites": to_delete})
                print(f"Favoritos antigos removidos para sobrescrita: {len(to_delete)}")

        wall_res = client.call_archicad("elements_create_walls", port, {"wallsData": walls_data})
        created_wall_guids = [w["elementId"]["guid"] for w in wall_res["elements"]]

        # 4. Aplicar classificação e propriedades (Especificação, Modelo, Fabricante)
        classifications = [
            {
                "elementId": {"guid": guid},
                "classificationId": {
                    "classificationSystemId": {"guid": CLASSIFICATION_SYSTEM_ID},
                    "classificationItemId": {"guid": CLASSIFICATION_ITEM_ID},
                },
            }
            for guid in created_wall_guids
        ]
        client.call_archicad(
            "classifications_set_classifications_of_elements",
            port,
            {"elementClassifications": classifications},
        )

        prop_values = []
        for guid, (fav_name, item) in zip(created_wall_guids, fav_specs):
            especificacao = (
                f"Rodapé Poliestireno {data['fabricante']} {item['codigo']} {item['cor']} "
                f"- {item['altura_mm']}x{item['espessura_mm']}mm"
            )
            prop_values.extend(
                [
                    {"elementId": {"guid": guid}, "propertyId": {"guid": PROP_ESPECIFICACAO}, "propertyValue": {"value": especificacao}},
                    {"elementId": {"guid": guid}, "propertyId": {"guid": PROP_MODELO}, "propertyValue": {"value": fav_name}},
                    {"elementId": {"guid": guid}, "propertyId": {"guid": PROP_FABRICANTE}, "propertyValue": {"value": data["fabricante"]}},
                ]
            )
        client.call_archicad(
            "properties_set_property_values_of_elements",
            port,
            {"elementPropertyValues": prop_values},
        )

        # 5. Salvar como Favoritos na pasta "20 - Rodapé"
        fav_payload = [
            {
                "elementId": {"guid": guid},
                "favorite": fav_name,
                "folder": FAVORITE_FOLDER,
            }
            for guid, (fav_name, _) in zip(created_wall_guids, fav_specs)
        ]
        client.call_archicad(
            "favorites_create_favorites_from_elements",
            port,
            {"favoritesFromElements": fav_payload},
        )
        print(f"Favoritos criados com sucesso na pasta {FAVORITE_FOLDER}: {len(fav_payload)}")

    finally:
        if created_wall_guids:
            client.call_archicad(
                "elements_delete_elements",
                port,
                {"elements": [{"elementId": {"guid": g}} for g in created_wall_guids]},
            )
            print(f"Paredes temporárias removidas: {len(created_wall_guids)}")
        client.close()


if __name__ == "__main__":
    main()
