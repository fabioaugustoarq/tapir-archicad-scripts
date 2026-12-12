"""Baixa os arquivos DWG do catálogo Santa Luzia e converte para DXF via LibreDWG."""

import argparse
import json
import re
import subprocess
from pathlib import Path
from urllib.parse import urljoin

import requests
import truststore
from bs4 import BeautifulSoup

truststore.inject_into_ssl()

DWG2DXF_EXE = Path(__file__).parent / "tools" / "libredwg" / "dwg2dxf.exe"


def find_dwg_url(page_url: str, session: requests.Session) -> str | None:
    resp = session.get(page_url, timeout=30)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if ".dwg" in href.lower():
            return urljoin(page_url, href)
    match = re.search(r"https?://[^\s\"'<>]+\.dwg(?:\?[^\s\"'<>]*)?", resp.text, re.IGNORECASE)
    return match.group(0) if match else None


def main() -> None:
    parser = argparse.ArgumentParser(description="Baixa DWGs da Santa Luzia e converte para DXF.")
    parser.add_argument("--catalogo", default="catalogos/santa_luzia_rodapes.json")
    parser.add_argument("--colecao", default="Coleção Moderna", help="Coleção ou ALL.")
    parser.add_argument("--force", action="store_true", help="Rebaixa e reconverte arquivos existentes.")
    args = parser.parse_args()

    base_dir = Path(__file__).parent
    catalog_path = base_dir / args.catalogo
    data = json.loads(catalog_path.read_text(encoding="utf-8"))
    produtos = data["produtos"]
    if args.colecao.upper() != "ALL":
        produtos = [p for p in produtos if p["colecao"].lower() == args.colecao.lower()]

    dwg_dir = base_dir / "dwgs"
    dxf_dir = base_dir / "dxfs"
    dwg_dir.mkdir(exist_ok=True)
    dxf_dir.mkdir(exist_ok=True)

    session = requests.Session()
    session.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})

    ok_count = 0
    for item in produtos:
        sku = item["sku"]
        dwg_path = dwg_dir / f"{sku}.dwg"
        dxf_path = dxf_dir / f"{sku}.dxf"
        page_url = urljoin(data["base_url"], item["url"])

        if not dwg_path.exists() or args.force:
            dwg_url = find_dwg_url(page_url, session)
            if not dwg_url:
                print(f"[SEM DWG] {sku} ({item['codigo']}): {page_url}")
                continue
            r = session.get(dwg_url, timeout=60)
            r.raise_for_status()
            dwg_path.write_bytes(r.content)
            print(f"[OK DWG] {sku} ({item['codigo']}) <- {dwg_url}")
        else:
            print(f"[CACHE DWG] {sku} ({item['codigo']})")

        if not dxf_path.exists() or args.force:
            res = subprocess.run(
                [str(DWG2DXF_EXE), "-y", "-o", str(dxf_path), str(dwg_path)],
                capture_output=True,
                text=True,
            )
            if not dxf_path.exists():
                print(f"  [ERRO DXF] {sku}: rc={res.returncode} {res.stderr.strip()}")
                continue
            print(f"  [OK DXF] {dxf_path.name} (rc={res.returncode})")
        ok_count += 1

    print(f"\nConcluído: {ok_count}/{len(produtos)} DWGs/DXFs prontos.")


if __name__ == "__main__":
    main()
